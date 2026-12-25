"""Dosya değişikliklerini geri alma deposu.

Her araç çağrısı bir kayıttır. Kayıt, değişiklikten *önce* ve beklenen son durumla birlikte
yazılır; program yarıda kapansa bile neyin geri alınabileceği bellidir.

    <kök>/<oturum>/000001.json   ne değişti
    <kök>/<oturum>/000001.atlandi  geri alınamadığı için atlanan kayıt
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
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import Literal
from uuid import uuid4

from neurox.core.paths import is_link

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
_CopyProgress = ctypes.WINFUNCTYPE(
    wintypes.DWORD,
    *[ctypes.c_int64] * 4,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
    wintypes.HANDLE,
    wintypes.LPVOID,
)
_kernel32.CopyFileExW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    _CopyProgress,
    wintypes.LPVOID,
    wintypes.LPVOID,
    wintypes.DWORD,
]
_kernel32.CopyFileExW.restype = wintypes.BOOL


class UndoError(Exception):
    """Geri alınamadı. Mesaj kullanıcıya gösterilir."""


class MoveError(Exception):
    """Taşınamadı, kaynak olduğu gibi duruyor. Mesaj nedenini söyler."""


@dataclass(slots=True)
class Change:
    kind: Literal["created", "modified", "moved", "deleted", "folder"]
    path: str
    target: str = ""  # yalnızca moved: yeni yer
    before: str = ""  # eski içeriğin sha256'sı
    after: str = ""  # değişiklikten sonra beklenen parmak izi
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


# --- taşıma ---------------------------------------------------------------------------------


def move_item(source: Path, target: Path, stop: threading.Event | None = None) -> str:
    """Taşır, var olan hedefin üzerine yazmaz. Ya tamamı taşınır ya kaynak olduğu gibi kalır.

    ``stop`` başka sürücüye kopyalamayı yarıda keser. Dönen metin boş değilse kullanıcıya
    söylenmesi gereken bir uyarıdır.
    """
    if _same_drive(source, target):
        source.rename(target)  # Windows'ta hedef varsa hata verir, üzerine yazmaz
        return ""
    if is_link(source):
        raise MoveError(f"Bu bir bağlantı, başka sürücüye taşınamaz: {source}")
    is_dir = source.is_dir()
    # Hedefi önce biz oluştururuz; böylece hata olursa silinen yarım kopya kesinlikle bizimdir.
    target.mkdir() if is_dir else target.touch(exist_ok=False)
    leaving = source.with_name(f".neurox-{uuid4().hex[:12]}")
    try:
        copy = partial(_copy_file, stop=stop)
        if is_dir:
            shutil.copytree(source, target, copy_function=copy, ignore=_refuse_links, dirs_exist_ok=True)
        else:
            copy(source, target)
        if stop is not None and stop.is_set():
            raise MoveError("durduruldu")
        # İçinde açık dosya olan klasörün adı değişmez; silmeye başlayıp yarıda kalmaktan iyidir.
        source.rename(leaving)
    except (OSError, MoveError) as exc:
        left = "" if _remove_tree(target) else f" Yarım kopya silinemedi: {target}."
        raise MoveError(f"Taşınmadı, kaynak yerinde duruyor: {source} ({_reason(exc)}).{left}") from exc
    return "" if _remove_tree(leaving) else f"Eski yerinde bir kalıntı silinemedi: {leaving}."


def _same_drive(source: Path, target: Path) -> bool:
    return source.drive.lower() == target.drive.lower()


def _reason(error: OSError | MoveError) -> str:
    if isinstance(error, MoveError):
        return str(error)
    if isinstance(error, PermissionError):
        return "açık bir program kullanıyor ya da erişim izni yok"
    if isinstance(error, shutil.Error):  # copytree'nin topladığı (kaynak, hedef, neden) listesi
        return str(error.args[0][0][2])
    return error.strerror or str(error)


def _refuse_links(folder: str, names: list[str]) -> set[str]:
    """Bağlantının içi de kopyalansaydı izin verilen klasörün dışındaki dosyalar taşınırdı."""
    for name in names:
        if is_link(path := os.path.join(folder, name)):
            raise MoveError(f"içinde başka yeri gösteren bir bağlantı var: {path}")
    return set()


def _copy_file(source: Path | str, target: Path | str, stop: threading.Event | None = None) -> None:
    """Öznitelikleri ve "internetten indirildi" işaretini de kopyalar; büyük dosyada durdurulabilir."""
    progress = _CopyProgress(lambda *_: int(stop is not None and stop.is_set()))
    if not _kernel32.CopyFileExW(str(source), str(target), progress, None, None, 0):
        code = ctypes.get_last_error()
        stopped = stop is not None and stop.is_set()
        raise MoveError("durduruldu" if stopped else f"{source} kopyalanamadı: {ctypes.FormatError(code)}")


def _remove_tree(path: Path) -> bool:
    """Salt okunur dosyaları da siler. Silinemeyen olursa kalanını silmeye devam eder."""

    def make_writable(retry: Callable[[str], object], name: str, _: BaseException) -> None:
        with contextlib.suppress(OSError):
            os.chmod(name, stat.S_IWRITE)
            retry(name)

    if path.is_dir():
        shutil.rmtree(path, onexc=make_writable)
    else:
        with contextlib.suppress(OSError):
            path.chmod(stat.S_IWRITE)
            path.unlink()
    return not path.exists()


class UndoStore:
    """Değişiklikten önceki dosya içeriğini saklar, ``undo_last`` ile geri yükler."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._pruned = False
        self._refused: Path | None = None  # son denemede geri alınamayan kayıt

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
        with self._recording(session_id, Change("folder", str(path), created_dirs=dirs)):
            yield

    @contextmanager
    def moving(self, session_id: str, source: Path, target: Path) -> Iterator[None]:
        change = Change("moved", str(source), str(target))
        change.created_dirs = [str(p) for p in missing_parents(target)]
        if source.is_file() and not is_link(source):
            change.after = _fingerprint(source)
        with self._recording(session_id, change):
            yield

    @contextmanager
    def saving(self, session_id: str, source: Path, target: Path) -> Iterator[None]:
        """İndirilen ``source`` dosyası ``target`` olarak kaydediliyor; geri alınca silinir."""
        dirs = [str(p) for p in missing_parents(target)]
        change = Change("created", str(target), after=_fingerprint(source), created_dirs=dirs)
        with self._recording(session_id, change):
            yield

    @contextmanager
    def deleting(self, session_id: str, path: Path) -> Iterator[bool]:
        """Verilen değer, silmenin buradan geri alınıp alınamayacağıdır."""
        change = Change("deleted", str(path))
        keep = path.is_file() and not is_link(path) and path.stat().st_size <= MAX_BLOB_BYTES
        with self._recording(session_id, change, path.read_bytes() if keep else None):
            yield keep

    # --- geri alma ---

    def has_changes(self, session_id: str) -> bool:
        return bool(self._manifests(session_id))

    def undo_last(self, session_id: str) -> str:
        """Son araç çağrısını geri alır ve ne yapıldığını söyler.

        Geri alınamıyorsa nedenini anlatan ``UndoError`` atar. Üst üste ikinci denemede de
        alınamayan kayıt atlanır; yoksa daha önceki değişikliklere hiç ulaşılamazdı.
        """
        with self._lock:
            skipped = ""
            for manifest in reversed(self._manifests(session_id)):
                try:
                    message = self._revert(manifest)
                except UndoError as exc:
                    if manifest != self._refused:
                        self._refused = manifest
                        hint = "Tekrar geri al dersen bu adım atlanır, bir öncekine geçilir."
                        raise UndoError(f"{skipped}{exc}\n{hint}") from exc
                    manifest.replace(manifest.with_suffix(".atlandi"))
                    skipped = "Son değişiklik geri alınamadı, atlandı.\n"
                    continue
                self._refused = None
                manifest.unlink()
                return f"{skipped}{message}"
            raise UndoError(f"{skipped}Bu oturumda geri alınacak bir değişiklik yok.")

    def _revert(self, manifest: Path) -> str:
        try:
            change = Change(**json.loads(manifest.read_text(encoding="utf-8")))
        except (ValueError, TypeError, OSError) as exc:
            raise UndoError(f"Geri alma kaydı bozuk: {manifest}") from exc
        try:
            return self._apply(change, manifest.parent)
        except MoveError as exc:
            raise UndoError(f"Geri alınamadı: {exc}") from exc
        except OSError as exc:
            raise UndoError(f"Geri alınamadı: {change.path} ({exc.strerror or exc})") from exc

    def _apply(self, change: Change, folder: Path) -> str:
        path = Path(change.path)
        match change.kind:
            case "created":
                return _revert_created(change, path)
            case "modified":
                return _revert_modified(change, path, _read_blob(folder, change.before))
            case "moved":
                return _revert_moved(change, path, Path(change.target))
            case "deleted" if not change.before:
                raise UndoError(
                    f"Buradan geri alınamıyor: {path}\n"
                    "Silinen öğe Geri Dönüşüm Kutusu'nda duruyorsa sağ tıklayıp 'Geri yükle' de; "
                    "orada yoksa kalıcı silinmiştir."
                )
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
            self._refused = None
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
    existed = path.exists()
    if existed:
        _require_unchanged(change, path)
        path.unlink()
    remove_empty_dirs([Path(p) for p in change.created_dirs])
    if not existed:
        return (
            f"Oluşturulan dosya zaten yerinde değildi, dosya silinmedi: {path}. "
            "Adı değiştirildiyse ya da taşındıysa yeni yerinde duruyor."
        )
    return f"Geri alındı: oluşturulan dosya kaldırıldı: {path}"


def _revert_modified(change: Change, path: Path, old: bytes) -> str:
    if not path.exists():
        raise UndoError(f"Geri alınamadı: dosya artık yerinde değil: {path}")
    if _fingerprint(path) != change.before:
        _require_unchanged(change, path)
        atomic_write(path, old)
    return f"Geri alındı: dosya önceki içeriğine döndü: {path}"


def _revert_moved(change: Change, source: Path, target: Path) -> str:
    if not os.path.lexists(target):
        raise UndoError(f"Geri alınamadı: taşınan öğe artık burada değil: {target}")
    # Yalnızca harf büyüklüğü değiştiyse ikisi aynı öğedir; Path karşılaştırması da eşit sayar.
    if source != target and os.path.lexists(source):
        raise UndoError(f"Geri alınamadı: eski yerinde artık başka bir öğe var: {source}")
    if change.after:
        _require_unchanged(change, target)
    source.parent.mkdir(parents=True, exist_ok=True)
    warning = move_item(target, source)
    remove_empty_dirs([Path(p) for p in change.created_dirs])
    return f"Geri alındı: eski yerine taşındı: {source}. {warning}".rstrip()


def _revert_deleted(path: Path, old: bytes) -> str:
    if os.path.lexists(path):
        raise UndoError(f"Geri alınamadı: aynı yerde artık başka bir öğe var: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, old)
    return f"Geri alındı: silinen dosya geri yüklendi: {path} (Geri Dönüşüm Kutusu'nda kopyası da olabilir)"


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
