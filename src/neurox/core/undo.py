"""Dosya değişikliklerini geri alma deposu.

Her araç çağrısı bir kayıttır. Kayıt, değişiklikten *önce* ve beklenen son durumla birlikte
yazılır; program yarıda kapansa bile neyin geri alınabileceği bellidir.

    <kök>/<oturum>/000001.json   ne değişti
    <kök>/<oturum>/<sha256>      eski içerik
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

MAX_BLOB_BYTES = 50 * 1024 * 1024
MAX_AGE_SECONDS = 14 * 24 * 3600
MAX_TOTAL_BYTES = 2 * 1024**3

_REPLACEFILE_IGNORE_MERGE_ERRORS = 0x2

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.ReplaceFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.LPVOID,
]
_kernel32.ReplaceFileW.restype = wintypes.BOOL


class UndoError(Exception):
    """Geri alınamadı. Mesaj kullanıcıya gösterilir."""


@dataclass(slots=True)
class Change:
    kind: Literal["created", "modified", "moved", "deleted", "folder"]
    path: str
    target: str = ""  # yalnızca moved: yeni yer
    before: str = ""  # eski içeriğin sha256'sı
    after: str = ""  # değişiklikten sonra beklenen parmak izi
    is_dir: bool = False
    created_dirs: list[str] = field(default_factory=list)  # dıştan içe


def atomic_write(path: Path, data: bytes) -> None:
    """Dosya ya eski haliyle ya yeni haliyle kalır; yarım yazılmış hali hiç görünmez."""
    handle, temp_name = tempfile.mkstemp(prefix=".neurox-", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # ReplaceFileW eski dosyanın izinlerini ve özniteliklerini korur; her sürücüde çalışmaz.
        replaced = path.exists() and _kernel32.ReplaceFileW(
            str(path), str(temp), None, _REPLACEFILE_IGNORE_MERGE_ERRORS, None, None
        )
        if not replaced:
            temp.replace(path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def missing_parents(path: Path) -> list[Path]:
    """``path`` için oluşturulması gereken klasörler, dıştan içe."""
    missing = []
    for parent in path.parents:
        if parent.exists():
            break
        missing.append(parent)
    return missing[::-1]


def remove_empty_dirs(dirs: list[Path]) -> None:
    for folder in reversed(dirs):
        with contextlib.suppress(OSError):
            folder.rmdir()


class UndoStore:
    """Değişiklikten önceki dosya içeriğini saklar, ``undo_last`` ile geri yükler."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._pruned = False

    # --- kayıt: değişiklik ``with`` bloğunun içinde yapılır, hata olursa kayıt silinir ---

    @contextmanager
    def writing(self, session_id: str, path: Path, old: bytes | None, new: bytes) -> Iterator[None]:
        """``old`` None ise dosya yeni oluşturuluyor demektir."""
        change = Change("created" if old is None else "modified", str(path), after=_sha(new))
        if old is None:
            change.created_dirs = [str(p) for p in missing_parents(path)]
        with self._recording(session_id, change, old):
            yield

    @contextmanager
    def making_folder(self, session_id: str, path: Path) -> Iterator[None]:
        dirs = [str(p) for p in [*missing_parents(path), path]]
        with self._recording(session_id, Change("folder", str(path), is_dir=True, created_dirs=dirs)):
            yield

    @contextmanager
    def moving(self, session_id: str, source: Path, target: Path) -> Iterator[None]:
        change = Change("moved", str(source), str(target), is_dir=source.is_dir())
        change.created_dirs = [str(p) for p in missing_parents(target)]
        if not change.is_dir:
            change.after = _fingerprint(source)
        with self._recording(session_id, change):
            yield

    @contextmanager
    def deleting(self, session_id: str, path: Path) -> Iterator[bool]:
        """Verilen değer, silmenin buradan geri alınıp alınamayacağıdır."""
        change = Change("deleted", str(path), is_dir=path.is_dir())
        keep = not change.is_dir and path.stat().st_size <= MAX_BLOB_BYTES
        with self._recording(session_id, change, path.read_bytes() if keep else None):
            yield keep

    # --- geri alma ---

    def undo_last(self, session_id: str) -> str:
        """Son araç çağrısını geri alır ve ne yapıldığını söyler; yapamazsa ``UndoError`` atar."""
        with self._lock:
            manifests = self._manifests(session_id)
            if not manifests:
                raise UndoError("Bu oturumda geri alınacak bir değişiklik yok.")
            manifest = manifests[-1]
            try:
                change = Change(**json.loads(manifest.read_text(encoding="utf-8")))
            except (ValueError, TypeError) as exc:
                raise UndoError(f"Geri alma kaydı bozuk: {manifest}") from exc
            if change.kind == "deleted" and not change.before:
                # Kayıt burada tüketilir; yoksa daha önceki değişikliklere hiç ulaşılamaz.
                manifest.unlink()
                raise UndoError(
                    f"Buradan geri alınamıyor: {change.path}\n"
                    "Silinen öğe Geri Dönüşüm Kutusu'nda; oradan sağ tıklayıp 'Geri yükle' de. "
                    "Tekrar geri al dersen bir önceki değişikliğe geçilir."
                )
            try:
                message = self._revert(change, manifest.parent)
            except OSError as exc:
                raise UndoError(f"Geri alınamadı: {change.path} ({exc.strerror or exc})") from exc
            manifest.unlink()
            return message

    def _revert(self, change: Change, folder: Path) -> str:
        path = Path(change.path)
        match change.kind:
            case "created":
                return _revert_created(change, path)
            case "modified":
                return _revert_modified(change, path, _read_blob(folder, change.before))
            case "moved":
                return _revert_moved(change, path, Path(change.target))
            case "deleted":
                return _revert_deleted(path, _read_blob(folder, change.before))
            case "folder":
                return _revert_folder(change, path)

    # --- depo ---

    @contextmanager
    def _recording(self, session_id: str, change: Change, old: bytes | None = None) -> Iterator[None]:
        with self._lock:
            folder = self._session_dir(session_id)
            folder.mkdir(parents=True, exist_ok=True)
            self._prune_once(folder)
            if old is not None:
                change.before = _sha(old)
                blob = folder / change.before
                if not blob.exists():
                    atomic_write(blob, old)
            previous = self._manifests(session_id)
            number = int(previous[-1].stem) + 1 if previous else 1
            manifest = folder / f"{number:06d}.json"
            atomic_write(manifest, json.dumps(asdict(change), ensure_ascii=False).encode())
        try:
            yield
        except BaseException:
            manifest.unlink(missing_ok=True)
            raise

    def _session_dir(self, session_id: str) -> Path:
        if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session_id):
            return self.root / session_id
        return self.root / f"oturum-{_sha(session_id.encode())[:24]}"

    def _manifests(self, session_id: str) -> list[Path]:
        return sorted(self._session_dir(session_id).glob("[0-9]*.json"), key=lambda p: int(p.stem))

    def _prune_once(self, current: Path) -> None:
        if not self._pruned:
            self._pruned = True
            self.prune(current)

    def prune(self, current: Path | None = None) -> None:
        """Eski oturumları siler; ``current`` klasörüne dokunmaz."""
        sessions = [(*_usage(p), p) for p in self.root.iterdir() if p.is_dir() and p != current]
        total = sum(size for _, size, _ in sessions) + (_usage(current)[1] if current else 0)
        for modified, size, folder in sorted(sessions):
            if time.time() - modified > MAX_AGE_SECONDS or total > MAX_TOTAL_BYTES:
                shutil.rmtree(folder, ignore_errors=True)
                total -= size


def _revert_created(change: Change, path: Path) -> str:
    if path.exists():
        _require_unchanged(change, path)
        path.unlink()
    remove_empty_dirs([Path(p) for p in change.created_dirs])
    return f"Geri alındı: oluşturulan dosya kaldırıldı: {path}"


def _revert_modified(change: Change, path: Path, old: bytes) -> str:
    if not path.exists():
        raise UndoError(f"Geri alınamadı: dosya artık yerinde değil: {path}")
    if _fingerprint(path) != change.before:
        _require_unchanged(change, path)
        atomic_write(path, old)
    return f"Geri alındı: dosya önceki içeriğine döndü: {path}"


def _revert_moved(change: Change, source: Path, target: Path) -> str:
    if not target.exists():
        raise UndoError(f"Geri alınamadı: taşınan öğe artık burada değil: {target}")
    if source.exists() and not source.samefile(target):
        raise UndoError(f"Geri alınamadı: eski yerinde artık başka bir öğe var: {source}")
    if not change.is_dir:
        _require_unchanged(change, target)
    source.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(target, source)
    remove_empty_dirs([Path(p) for p in change.created_dirs])
    return f"Geri alındı: eski yerine taşındı: {source}"


def _revert_deleted(path: Path, old: bytes) -> str:
    if path.exists():
        raise UndoError(f"Geri alınamadı: aynı yerde artık başka bir öğe var: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, old)
    return f"Geri alındı: silinen dosya geri yüklendi: {path} (Geri Dönüşüm Kutusu'ndaki kopyası da duruyor)"


def _revert_folder(change: Change, path: Path) -> str:
    if path.exists() and any(path.iterdir()):
        raise UndoError(f"Geri alınamadı: klasör artık boş değil: {path}")
    remove_empty_dirs([Path(p) for p in change.created_dirs])
    if path.exists():
        raise UndoError(f"Geri alınamadı: klasör silinemedi, kullanımda olabilir: {path}")
    return f"Geri alındı: oluşturulan klasör kaldırıldı: {path}"


def _require_unchanged(change: Change, path: Path) -> None:
    if _fingerprint(path) != change.after:
        raise UndoError(
            f"Geri alınmadı: dosya sonradan değişmiş (başka bir program ya da sen): {path}. "
            "Yeni içerik kaybolmasın diye dokunulmadı."
        )


def _read_blob(folder: Path, digest: str) -> bytes:
    blob = folder / digest
    data = blob.read_bytes() if blob.exists() else b""
    if _sha(data) != digest:
        raise UndoError(f"Geri alınamadı: saklanan eski içerik bozuk ya da silinmiş: {blob}")
    return data


def _fingerprint(path: Path) -> str:
    """İçerik özeti; büyük dosyada okumak uzun süreceği için boyut ve değişme zamanı."""
    stat = path.stat()
    if stat.st_size > MAX_BLOB_BYTES:
        return f"{stat.st_size}:{stat.st_mtime_ns}"
    return _sha(path.read_bytes())


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _usage(folder: Path) -> tuple[float, int]:
    """Klasörün (son değişme zamanı, toplam boyut) değeri."""
    stats = [p.stat() for p in folder.iterdir() if p.is_file()]
    newest = max((s.st_mtime for s in stats), default=folder.stat().st_mtime)
    return newest, sum(s.st_size for s in stats)
