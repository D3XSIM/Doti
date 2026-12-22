"""Dosya araçları. Her değişiklik geri alma deposuna yazılır ve sonucu diskten doğrulanır."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import difflib
import fnmatch
import os
import re
import shutil
import time
import winreg
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field
from send2trash import send2trash

from neurox.core.paths import fold, is_protected, resolve_path
from neurox.core.undo import MAX_BLOB_BYTES, atomic_write, missing_parents, remove_empty_dirs
from neurox.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult

MAX_READ_CHARS = 16_000
MAX_DETAIL_CHARS = 8_000
MAX_DIFF_LINES = 4_000
MAX_EDIT_BYTES = 10 * 1024 * 1024
MAX_LIST_ENTRIES = 200
MAX_SEARCH_RESULTS = 50
MAX_SEARCH_SECONDS = 10.0
MAX_SEARCHED_FILE_BYTES = 5 * 1024 * 1024
MAX_LINES_PER_FILE = 3

_SKIPPED_DIRS = {
    "node_modules",
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "appdata",
    "$recycle.bin",
    "system volume information",
}
# Düz metin yazılırsa açılmayan, bozuk dosya oluşan biçimler.
_NOT_TEXT_SUFFIXES = frozenset(
    ".doc .docx .xls .xlsx .ppt .pptx .odt .ods .odp .pdf .zip .rar .7z .exe .dll .msi .lnk "  # noqa: SIM905
    ".png .jpg .jpeg .gif .webp .bmp .ico .mp3 .wav .mp4 .mkv .avi .sqlite .db".split()
)


# --- metin çözme ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextFile:
    text: str
    codec: str
    bom: bytes = b""

    @property
    def label(self) -> str:
        return f"{self.codec} (BOM'lu)" if self.bom else self.codec

    def encode(self, text: str) -> bytes:
        try:
            return self.bom + text.encode(self.codec)
        except UnicodeEncodeError as exc:
            raise ToolError(
                f"Dosyanın kodlaması {self.codec}; şu karakter bu kodlamada yok: {text[exc.start]!r}. "
                "Bu karakteri kullanmadan dene."
            ) from exc


_BOMS = ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))


def decode_text(data: bytes) -> TextFile | None:
    """Metin değilse None."""
    try:
        for bom, codec in _BOMS:
            if data.startswith(bom):
                return TextFile(data[len(bom) :].decode(codec), codec, bom)
        if b"\0" in data or data.startswith(b"%PDF-"):
            return None
        with contextlib.suppress(UnicodeDecodeError):
            return TextFile(data.decode("utf-8"), "utf-8")
        text = data.decode("cp1254")
    except UnicodeDecodeError:
        return None
    controls = sum(c < " " and c not in "\t\r\n\f\x1b" for c in text)
    return None if controls * 100 > len(text) else TextFile(text, "cp1254")


def _load_text(path: Path, max_bytes: int) -> tuple[bytes, TextFile]:
    _require_file(path)
    size = path.stat().st_size
    if size > max_bytes:
        raise ToolError(
            f"Dosya çok büyük ({human_size(size)}): {path}. Bir bölümünü komut_calistir ile al: "
            f"Get-Content -LiteralPath '{path}' -TotalCount 100"
        )
    data = path.read_bytes()
    decoded = decode_text(data)
    if decoded is None:
        raise ToolError(
            f"Bu bir metin dosyası değil ({path.suffix or 'uzantısız'}, {human_size(size)}): {path}. "
            "Kullanıcıya göstermek için uygulama_ac kullan."
        )
    return data, decoded


def _lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").split("\n")
    return lines[:-1] if lines[-1] == "" else lines


# --- ortak yardımcılar ----------------------------------------------------------------------


def human_size(size: int) -> str:
    if size < 1024:
        return f"{size} bayt"
    value = float(size)
    for unit in ("KB", "MB", "GB"):
        value /= 1024
        if value < 1024 or unit == "GB":
            break
    return f"{value:.1f} {unit}".replace(".", ",")


@contextmanager
def _os_errors(path: Path) -> Iterator[None]:
    try:
        yield
    except PermissionError as exc:
        raise ToolError(
            f"Erişim engellendi: {path}. Dosya başka bir programda açık, salt okunur ya da korumalı olabilir."
        ) from exc
    except OSError as exc:
        raise ToolError(f"İşlem başarısız: {path} ({exc.strerror or exc})") from exc


def _require_exists(path: Path) -> None:
    if path.exists():
        return
    message = f"Bulunamadı: {path}."
    if path.parent.is_dir():
        with contextlib.suppress(OSError):
            names = {fold(p.name): p.name for p in path.parent.iterdir()}
            if similar := difflib.get_close_matches(fold(path.name), names, n=3, cutoff=0.6):
                message += " Benzer adlar: " + ", ".join(names[s] for s in similar) + "."
    raise ToolError(message + " Yerini bilmiyorsan dosya_ara kullan.")


def _require_file(path: Path) -> None:
    _require_exists(path)
    if path.is_dir():
        raise ToolError(f"Bu bir klasör: {path}. İçini görmek için klasor_listele kullan.")


def _require_folder(path: Path) -> None:
    _require_exists(path)
    if not path.is_dir():
        raise ToolError(f"Bu bir klasör değil, dosya: {path}")


def _require_movable(path: Path) -> None:
    _require_exists(path)
    if is_protected(path):
        raise ToolError(f"Bu klasör taşınamaz ve silinemez: {path}")


def _clip(text: str, limit: int = MAX_DETAIL_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n… ({len(text) - limit} karakter daha var, gösterilmedi)"


def _diff(old: str, new: str, path: Path) -> str:
    before, after = _lines(old), _lines(new)
    if len(before) + len(after) > MAX_DIFF_LINES:
        return _clip(f"(Dosya fark göstermek için çok uzun. Yeni içerik:)\n{new}")
    diff = difflib.unified_diff(before, after, f"eski/{path.name}", f"yeni/{path.name}", lineterm="")
    return _clip("\n".join(diff) or "(satırlarda fark yok)")


def _write_verified(ctx: ToolContext, path: Path, old: bytes | None, new: bytes) -> None:
    created = missing_parents(path)
    with _os_errors(path), ctx.undo.writing(ctx.session_id, path, old, new):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, new)
        except OSError:
            remove_empty_dirs(created)
            raise
    if path.read_bytes() != new:
        raise ToolError(f"Dosya yazıldı ama diskteki içerik beklenenden farklı: {path}")


def _written_text(verb: str, path: Path, data: bytes, line_count: int) -> str:
    return f"{verb}: {path} ({human_size(len(data))}, {line_count} satır). Diskten okunup doğrulandı."


# --- okuma ----------------------------------------------------------------------------------


class ReadArgs(BaseModel):
    yol: str = Field(description=r"Dosya yolu. Örnek: Masaüstü\notlar.txt")
    baslangic: int = Field(1, ge=1, description="İlk satırın numarası")
    satir: int = Field(300, ge=1, le=2000, description="Okunacak satır sayısı")


class ReadTool(Tool[ReadArgs]):
    name = "dosya_oku"
    description = "Bir metin dosyasının içeriğini okur. Uzun dosyada devamı için baslangic ver."
    args_model = ReadArgs

    def describe(self, args: ReadArgs, ctx: ToolContext) -> list[Action]:
        path = resolve_path(args.yol, ctx.cwd)
        return [Action(ActionKind.READ, str(path), f"Dosyayı oku: {path}")]

    async def run(self, args: ReadArgs, ctx: ToolContext) -> ToolResult:
        text = await asyncio.to_thread(self._read, args, resolve_path(args.yol, ctx.cwd))
        return ToolResult(text, quoted=True)

    def _read(self, args: ReadArgs, path: Path) -> str:
        with _os_errors(path):
            data, decoded = _load_text(path, MAX_BLOB_BYTES)
        lines = _lines(decoded.text)
        if not lines:
            return f"{path} boş ({human_size(len(data))})."
        if args.baslangic > len(lines):
            raise ToolError(f"Dosyada {len(lines)} satır var; baslangic={args.baslangic} çok büyük.")
        first = args.baslangic - 1
        shown, cut = _fit(lines[first : first + args.satir])
        last = first + len(shown)
        info = f"{human_size(len(data))}, {decoded.label}"
        header = f"{path} ({info}), satır {first + 1}-{last} / {len(lines)}:"
        notes = []
        if cut:
            notes.append(f"[{last}. satır çok uzun, yalnızca ilk {MAX_READ_CHARS} karakteri gösterildi]")
        if last < len(lines):
            notes.append(f"[Dosya bitmedi. Devamı için baslangic={last + 1} ver.]")
        return "\n".join([header, *shown, *notes])


def _fit(lines: list[str]) -> tuple[list[str], bool]:
    """Karakter sınırına sığan satırlar; ilk satır tek başına sığmıyorsa kesilir."""
    if len(lines[0]) > MAX_READ_CHARS:
        return [lines[0][:MAX_READ_CHARS]], True
    total = 0
    for index, line in enumerate(lines):
        total += len(line) + 1
        if total > MAX_READ_CHARS + 1:
            return lines[:index], False
    return lines, False


# --- yazma ----------------------------------------------------------------------------------


class WriteArgs(BaseModel):
    yol: str = Field(description=r"Dosya yolu. Örnek: Masaüstü\notlar.txt")
    icerik: str = Field(description="Dosyanın tam içeriği")
    uzerine_yaz: bool = Field(False, description="Var olan dosyanın yerine yazmak için true")


class WriteTool(Tool[WriteArgs]):
    name = "dosya_yaz"
    description = (
        "Yeni bir düz metin dosyası oluşturur (.txt, .md, .html, .py gibi). "
        "Var olan dosyada küçük değişiklik için dosya_duzenle kullan."
    )
    args_model = WriteArgs

    def describe(self, args: WriteArgs, ctx: ToolContext) -> list[Action]:
        path = resolve_path(args.yol, ctx.cwd)
        with _os_errors(path):
            old = self._current(args, path)
        if old is None:
            return [Action(ActionKind.WRITE, str(path), f"Yeni dosya oluştur: {path}", _clip(args.icerik))]
        decoded = decode_text(old)
        detail = _diff(decoded.text, args.icerik, path) if decoded else _clip(args.icerik)
        return [Action(ActionKind.WRITE, str(path), f"Dosyanın bütün içeriğini değiştir: {path}", detail)]

    async def run(self, args: WriteArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(await asyncio.to_thread(self._write, args, ctx))

    def _write(self, args: WriteArgs, ctx: ToolContext) -> str:
        path = resolve_path(args.yol, ctx.cwd)
        with _os_errors(path):
            old = self._current(args, path)
        data = _encode_utf8(args.icerik)
        _write_verified(ctx, path, old, data)
        verb = "Dosya oluşturuldu" if old is None else "Dosyanın içeriği değiştirildi"
        return _written_text(verb, path, data, len(_lines(args.icerik)))

    def _current(self, args: WriteArgs, path: Path) -> bytes | None:
        """Yazmaya engel yoksa dosyanın şimdiki içeriği; dosya yoksa None."""
        if path.suffix.lower() in _NOT_TEXT_SUFFIXES:
            raise ToolError(
                f"dosya_yaz yalnızca düz metin yazar; {path.suffix} dosyası bozuk olur. "
                ".txt, .md, .html ya da .csv kullan."
            )
        if path.is_dir():
            raise ToolError(f"Burada aynı adda bir klasör var: {path}. Yola dosya adını da ekle.")
        if not path.exists():
            return None
        if not args.uzerine_yaz:
            raise ToolError(
                f"Dosya zaten var: {path}. Bir bölümünü değiştirmek için dosya_duzenle kullan; "
                "bütün içeriği değiştirmek istiyorsan uzerine_yaz=true ver."
            )
        if path.stat().st_size > MAX_BLOB_BYTES:
            raise ToolError(f"Dosya çok büyük, geri alma kopyası tutulamaz: {path}. Başka bir ad kullan.")
        return path.read_bytes()


def _encode_utf8(text: str) -> bytes:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ToolError("İçerikte geçersiz bir karakter var (yarım emoji). Onu çıkarıp dene.") from exc


# --- düzenleme ------------------------------------------------------------------------------


class EditArgs(BaseModel):
    yol: str = Field(description=r"Dosya yolu. Örnek: Belgeler\liste.txt")
    eski: str = Field(description="Dosyada aynen geçen, değişecek metin")
    yeni: str = Field(description="Yerine yazılacak metin. Silmek için boş bırak")
    hepsi: bool = Field(False, description="Metin birden çok yerde geçiyorsa hepsini değiştirir")


@dataclass(frozen=True, slots=True)
class _Edit:
    old_data: bytes
    new_data: bytes
    old_text: str
    new_text: str
    count: int


class EditTool(Tool[EditArgs]):
    name = "dosya_duzenle"
    description = "Var olan metin dosyasında bir bölümü değiştirir. Önce dosya_oku ile metni aynen gör."
    args_model = EditArgs

    def describe(self, args: EditArgs, ctx: ToolContext) -> list[Action]:
        path = resolve_path(args.yol, ctx.cwd)
        edit = self._plan(args, path)
        detail = _diff(edit.old_text, edit.new_text, path)
        return [Action(ActionKind.WRITE, str(path), f"Dosyayı düzenle: {path}", detail)]

    async def run(self, args: EditArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(await asyncio.to_thread(self._edit, args, ctx))

    def _edit(self, args: EditArgs, ctx: ToolContext) -> str:
        path = resolve_path(args.yol, ctx.cwd)
        edit = self._plan(args, path)
        _write_verified(ctx, path, edit.old_data, edit.new_data)
        verb = f"{edit.count} yerde değiştirildi"
        return _written_text(verb, path, edit.new_data, len(_lines(edit.new_text)))

    def _plan(self, args: EditArgs, path: Path) -> _Edit:
        if not args.eski:
            raise ToolError("eski boş olamaz. Dosyada geçen metni aynen yaz.")
        if args.eski == args.yeni:
            raise ToolError("eski ile yeni aynı; değişecek bir şey yok.")
        with _os_errors(path):
            data, decoded = _load_text(path, MAX_EDIT_BYTES)
        text = decoded.text
        pattern = _newline_tolerant(args.eski)
        starts = [m.start() for m in pattern.finditer(text)]
        if not starts:
            raise ToolError(_not_found_help(args.eski, text, path))
        if len(starts) > 1 and not args.hepsi:
            where = ", ".join(str(text.count("\n", 0, s) + 1) for s in starts[:10])
            raise ToolError(
                f"Metin {len(starts)} yerde geçiyor (satır {where}). eski içine komşu satırları da ekle "
                "ya da hepsini değiştirmek için hepsi=true ver."
            )
        newline = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"
        replacement = args.yeni.replace("\r\n", "\n").replace("\n", newline)
        new_text = pattern.sub(lambda _: replacement, text)
        return _Edit(data, decoded.encode(new_text), text, new_text, len(starts))


def _newline_tolerant(text: str) -> re.Pattern[str]:
    r"""Model satır sonunu ``\n`` yazar, dosyada ``\r\n`` olabilir; ikisi de eşleşmeli."""
    return re.compile(r"\r?\n".join(re.escape(part) for part in text.replace("\r\n", "\n").split("\n")))


def _not_found_help(wanted: str, text: str, path: Path) -> str:
    message = f"Metin dosyada yok: {path}. Boşluk ve büyük/küçük harf dahil aynen yazılmalı."
    first = next((line.strip() for line in wanted.splitlines() if line.strip()), "")
    lines = _lines(text)[:5000]
    stripped = [line.strip() for line in lines]
    if first and (near := difflib.get_close_matches(first, stripped, n=1, cutoff=0.6)):
        number = stripped.index(near[0]) + 1
        return f"{message} En yakın satır ({number}.): {lines[number - 1][:300]}"
    return f"{message} dosya_oku ile dosyaya yeniden bak."


# --- listeleme ve arama ---------------------------------------------------------------------


class ListArgs(BaseModel):
    yol: str = Field(".", description="Klasör yolu. Örnek: Masaüstü")


class ListTool(Tool[ListArgs]):
    name = "klasor_listele"
    description = "Bir klasörün içindeki dosya ve klasörleri gösterir."
    args_model = ListArgs

    def describe(self, args: ListArgs, ctx: ToolContext) -> list[Action]:
        path = resolve_path(args.yol, ctx.cwd)
        return [Action(ActionKind.READ, str(path), f"Klasörü listele: {path}")]

    async def run(self, args: ListArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(await asyncio.to_thread(self._list, resolve_path(args.yol, ctx.cwd)))

    def _list(self, path: Path) -> str:
        _require_folder(path)
        with _os_errors(path), os.scandir(path) as scan:
            entries = sorted(scan, key=lambda e: (not e.is_dir(), fold(e.name)))
        visible = [e for e in entries if not _is_hidden(e)]
        folder_count = sum(e.is_dir() for e in visible)
        lines = [f"{path}: {folder_count} klasör, {len(visible) - folder_count} dosya"]
        lines += [_entry_line(e) for e in visible[:MAX_LIST_ENTRIES]]
        if len(visible) > MAX_LIST_ENTRIES:
            lines.append(f"[{len(visible) - MAX_LIST_ENTRIES} öğe daha var. Aradığını dosya_ara ile bul.]")
        if hidden := len(entries) - len(visible):
            lines.append(f"[{hidden} gizli öğe gösterilmedi]")
        return "\n".join(lines)


def _is_hidden(entry: os.DirEntry[str]) -> bool:
    with contextlib.suppress(OSError):
        return bool(entry.stat(follow_symlinks=False).st_file_attributes & 0x6)  # gizli | sistem
    return False


def _entry_line(entry: os.DirEntry[str]) -> str:
    if entry.is_dir():
        return f"[klasör] {entry.name}"
    try:
        stat = entry.stat()
    except OSError:
        return f"{entry.name} (bilgisi okunamadı)"
    modified = datetime.fromtimestamp(stat.st_mtime)
    return f"{entry.name} ({human_size(stat.st_size)}, {modified:%d.%m.%Y %H:%M})"


class SearchArgs(BaseModel):
    ad: str = Field("*", description="Dosya adı ya da kalıbı. Örnek: *.pdf ya da fatura")
    klasor: str = Field(".", description="Aranacak klasör. Örnek: Belgeler")
    icerik: str = Field("", description="Dosyanın içinde geçen metin (isteğe bağlı). Ad arıyorsan boş bırak")


@dataclass(slots=True)
class _Search:
    root: Path
    pattern: str
    needle: str
    may_read: Callable[[Path], bool]
    hits: list[str] = field(default_factory=list)
    skipped_dirs: set[str] = field(default_factory=set)
    unreadable: int = 0
    withheld: int = 0  # izin gerektirdiği için bakılmayan dosya ve klasörler
    stopped: str = ""


class SearchTool(Tool[SearchArgs]):
    name = "dosya_ara"
    description = "Dosyaları adına ya da içinde geçen metne göre arar; alt klasörlere de bakar."
    args_model = SearchArgs

    def describe(self, args: SearchArgs, ctx: ToolContext) -> list[Action]:
        root = resolve_path(args.klasor, ctx.cwd)
        _name_pattern(args.ad)
        summary = f"Klasörde ara ({args.icerik or args.ad}): {root}"
        return [Action(ActionKind.READ, str(root), summary, recursive=True, filtered=True)]

    async def run(self, args: SearchArgs, ctx: ToolContext) -> ToolResult:
        root = resolve_path(args.klasor, ctx.cwd)
        search = _Search(root, _name_pattern(args.ad), fold(args.icerik), ctx.may_read)
        return ToolResult(await asyncio.to_thread(self._search, search), quoted=bool(args.icerik))

    def _search(self, search: _Search) -> str:
        _require_folder(search.root)
        deadline = time.monotonic() + MAX_SEARCH_SECONDS
        for entry in _walk(search):
            if time.monotonic() > deadline:
                search.stopped = f"Süre doldu ({MAX_SEARCH_SECONDS:.0f} sn)"
                break
            search.hits += _matches(entry, search)
            if len(search.hits) >= MAX_SEARCH_RESULTS:
                search.stopped = f"İlk {MAX_SEARCH_RESULTS} sonuç gösterildi"
                break
        lines = [f"{search.root} içinde {len(search.hits)} sonuç:", *search.hits]
        if not search.hits:
            lines = [f"{search.root} içinde eşleşen dosya bulunamadı."]
        if search.stopped:
            lines.append(f"[{search.stopped}; başka sonuç olabilir. Daha dar bir klasör ya da ad ver.]")
        if search.skipped_dirs:
            lines.append(f"[Bakılmayan klasörler: {', '.join(sorted(search.skipped_dirs))}]")
        if search.unreadable:
            lines.append(f"[{search.unreadable} klasöre erişilemedi]")
        if search.withheld:
            lines.append(
                f"[{search.withheld} öğe izin gerektirdiği için aranmadı; gerekliyse dosya_oku ile iste.]"
            )
        return "\n".join(lines)


def _name_pattern(text: str) -> str:
    folder, _, name = text.strip().replace("\\", "/").rpartition("/")
    if folder not in ("", ".", "**"):
        raise ToolError("ad alanına yol yazma; klasörü klasor alanına yaz. Örnek: ad=*.pdf, klasor=Belgeler")
    folded = fold(name) or "*"
    return folded if any(c in folded for c in "*?") else f"*{folded}*"


def _walk(search: _Search) -> Iterator[os.DirEntry[str]]:
    """Önce yakın klasörler. Bağlantılara girilmez: hem döngü olur hem izin verilen kökten çıkılır."""
    queue = deque([search.root])
    while queue:
        try:
            with os.scandir(queue.popleft()) as scan:
                entries = list(scan)
        except OSError:
            search.unreadable += 1
            continue
        for entry in entries:
            if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                if entry.name.lower() in _SKIPPED_DIRS:
                    search.skipped_dirs.add(entry.name)
                    continue
                if not search.may_read(Path(entry.path)):
                    search.withheld += 1
                    continue
                queue.append(Path(entry.path))
            yield entry


def _matches(entry: os.DirEntry[str], search: _Search) -> list[str]:
    if not fnmatch.fnmatchcase(fold(entry.name), search.pattern):
        return []
    # Model aradığı adı içerik alanına yazabiliyor; adında geçen de sonuçtur.
    if not search.needle or search.needle in fold(entry.name):
        return [f"{'[klasör] ' if entry.is_dir() else ''}{entry.path}"]
    try:
        # Bağlantı izin verilen klasörün dışını gösterebilir.
        if not entry.is_file(follow_symlinks=False) or entry.stat().st_size > MAX_SEARCHED_FILE_BYTES:
            return []
        if not search.may_read(Path(entry.path)):
            search.withheld += 1
            return []
        decoded = decode_text(Path(entry.path).read_bytes())
    except OSError:
        return []
    if decoded is None or search.needle not in fold(decoded.text):
        return []
    found = [(n, line) for n, line in enumerate(_lines(decoded.text), 1) if search.needle in fold(line)]
    shown = [f"{entry.path}, satır {n}: {line.strip()[:160]}" for n, line in found[:MAX_LINES_PER_FILE]]
    return shown or [entry.path]


# --- taşıma ve klasör -----------------------------------------------------------------------


class MoveArgs(BaseModel):
    kaynak: str = Field(description=r"Taşınacak dosya ya da klasör. Örnek: Masaüstü\a.txt")
    hedef: str = Field(description=r"Yeni yol ya da var olan klasör. Örnek: Belgeler\b.txt")


class MoveTool(Tool[MoveArgs]):
    name = "dosya_tasi"
    description = "Dosya ya da klasörü taşır veya adını değiştirir. Hedefte aynı ad varsa yapmaz."
    args_model = MoveArgs

    def describe(self, args: MoveArgs, ctx: ToolContext) -> list[Action]:
        source, target = self._plan(args, ctx)
        summary = f"Taşı: {source} → {target}"
        return [
            # Okuma da denetlenir: yasak dosya önce taşınıp yeni yerinden okunmasın.
            Action(ActionKind.READ, str(source), summary, recursive=source.is_dir()),
            Action(ActionKind.DELETE, str(source), summary, recursive=source.is_dir()),
            Action(ActionKind.WRITE, str(target), summary, recursive=source.is_dir()),
        ]

    async def run(self, args: MoveArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(await asyncio.to_thread(self._move, args, ctx))

    def _move(self, args: MoveArgs, ctx: ToolContext) -> str:
        source, target = self._plan(args, ctx)
        created = missing_parents(target)
        with _os_errors(source), ctx.undo.moving(ctx.session_id, source, target):
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                _move_item(source, target)
            except OSError:
                remove_empty_dirs(created)
                raise
        renamed_in_place = source.exists() and source.samefile(target)
        if not target.exists() or (source.exists() and not renamed_in_place):
            raise ToolError(f"Taşıma doğrulanamadı, iki yeri de kontrol et: {source} ve {target}")
        return f"Taşındı: {source} → {target}. Yeni yerinde olduğu doğrulandı."

    def _plan(self, args: MoveArgs, ctx: ToolContext) -> tuple[Path, Path]:
        source = resolve_path(args.kaynak, ctx.cwd)
        _require_movable(source)
        target = resolve_path(args.hedef, ctx.cwd)
        wanted = args.hedef.strip().strip("\"'").replace("/", "\\")
        if target == source:
            # Diskteki ad geri döner; yalnızca harf büyüklüğü değişecekse istenen ad kullanılmalı.
            target = source.with_name(wanted.rstrip("\\").rpartition("\\")[2] or source.name)
            if target.name == source.name or target != source:
                raise ToolError(f"Kaynak ile hedef aynı: {source}")
            return source, target
        if target.is_dir() or wanted.endswith("\\"):
            target = target / source.name
        elif source.is_file() and source.suffix and not target.suffix and not target.exists():
            raise ToolError(
                f"Hedef klasör yok: {target}. Klasöre taşımak için hedefin sonuna \\ koy; "
                f"ad değiştirmek için uzantıyı da yaz ({target.name}{source.suffix})."
            )
        if target.exists():
            raise ToolError(f"Hedefte zaten var, üzerine yazılmadı: {target}. Başka bir ad ver.")
        if target.is_relative_to(source):
            raise ToolError(f"Klasör kendi içine taşınamaz: {target}")
        return source, target


def _same_drive(source: Path, target: Path) -> bool:
    return source.drive.lower() == target.drive.lower()


def _move_item(source: Path, target: Path) -> None:
    if _same_drive(source, target):
        source.rename(target)  # Windows'ta hedef varsa hata verir, üzerine yazmaz
        return
    try:
        if source.is_dir():
            shutil.copytree(source, target, symlinks=True)
        else:
            shutil.copy2(source, target)
    except OSError:
        # Hedef bu çağrıdan önce yoktu ve kaynak yerinde duruyor; yarım kopya bırakılmaz.
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
        raise
    try:
        shutil.rmtree(source) if source.is_dir() else source.unlink()
    except OSError as exc:
        raise ToolError(
            f"Kopyalandı ({target}) ama eski yerinden tamamen silinemedi: {source}. "
            "Dosya açık olabilir; iki kopyayı da kontrol et."
        ) from exc


class MakeFolderArgs(BaseModel):
    yol: str = Field(description=r"Yeni klasörün yolu. Örnek: Masaüstü\Faturalar")


class MakeFolderTool(Tool[MakeFolderArgs]):
    name = "klasor_olustur"
    description = "Yeni klasör oluşturur."
    args_model = MakeFolderArgs

    def describe(self, args: MakeFolderArgs, ctx: ToolContext) -> list[Action]:
        path = resolve_path(args.yol, ctx.cwd)
        return [Action(ActionKind.WRITE, str(path), f"Klasör oluştur: {path}")]

    async def run(self, args: MakeFolderArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(await asyncio.to_thread(self._make, resolve_path(args.yol, ctx.cwd), ctx))

    def _make(self, path: Path, ctx: ToolContext) -> str:
        if path.is_dir():
            return f"Klasör zaten vardı, değişiklik yapılmadı: {path}"
        if path.exists():
            raise ToolError(f"Aynı adda bir dosya var: {path}")
        with _os_errors(path), ctx.undo.making_folder(ctx.session_id, path):
            path.mkdir(parents=True)
        if not path.is_dir():
            raise ToolError(f"Klasör oluşturulamadı: {path}")
        return f"Klasör oluşturuldu: {path}"


# --- silme ----------------------------------------------------------------------------------


class DeleteArgs(BaseModel):
    yol: str = Field(description=r"Silinecek dosya ya da klasör. Örnek: Masaüstü\eski.txt")


class DeleteTool(Tool[DeleteArgs]):
    name = "dosya_sil"
    description = "Dosya ya da klasörü Geri Dönüşüm Kutusu'na gönderir."
    args_model = DeleteArgs

    def describe(self, args: DeleteArgs, ctx: ToolContext) -> list[Action]:
        path = resolve_path(args.yol, ctx.cwd)
        _require_movable(path)
        size, count, complete = _measure(path)
        amount = f"{'' if complete else 'en az '}{count} dosya, {human_size(size)}"
        summary = f"Geri Dönüşüm Kutusu'na gönder: {path}"
        detail = f"{path}\n{amount}"
        return [Action(ActionKind.DELETE, str(path), summary, detail, recursive=path.is_dir())]

    async def run(self, args: DeleteArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(await asyncio.to_thread(self._delete, resolve_path(args.yol, ctx.cwd), ctx))

    def _delete(self, path: Path, ctx: ToolContext) -> str:
        _require_movable(path)
        size, _, _ = _measure(path)
        if problem := recycle_bin_problem(path, size):
            raise ToolError(f"Silinmedi: {problem} Dosya kalıcı silinirdi: {path}")
        before = _recycle_bin_count(path)
        with _os_errors(path), ctx.undo.deleting(ctx.session_id, path) as undoable:
            send2trash(path)
            if path.exists():
                raise ToolError(f"Silinemedi, hâlâ yerinde: {path}. Açık bir program kullanıyor olabilir.")
        in_bin = _recycle_bin_count(path) > before
        parts = [
            f"Geri Dönüşüm Kutusu'na gönderildi: {path} ({human_size(size)})."
            if in_bin
            else f"Silindi: {path} ({human_size(size)}). Geri Dönüşüm Kutusu'nda olduğu doğrulanamadı.",
            "Geri alınabilir."
            if undoable
            else "Geri almak için Geri Dönüşüm Kutusu'nda sağ tıklayıp 'Geri yükle' denmeli.",
        ]
        return " ".join(parts)


def _measure(path: Path, seconds: float = 2.0) -> tuple[int, int, bool]:
    """(bayt, dosya sayısı, sayım bitti mi)"""
    if path.is_file():
        return path.stat().st_size, 1, True
    deadline = time.monotonic() + seconds
    size = count = 0
    for folder, _, names in os.walk(path):
        for name in names:
            with contextlib.suppress(OSError):
                size += os.lstat(os.path.join(folder, name)).st_size
            count += 1
        if time.monotonic() > deadline:
            return size, count, False
    return size, count, True


class _RecycleBinInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("i64Size", ctypes.c_int64),
        ("i64NumItems", ctypes.c_int64),
    ]


_shell32 = ctypes.WinDLL("shell32")
_shell32.SHQueryRecycleBinW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_RecycleBinInfo)]
_shell32.SHQueryRecycleBinW.restype = ctypes.c_long
_kernel32 = ctypes.WinDLL("kernel32")
_kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetDriveTypeW.restype = wintypes.UINT
_kernel32.GetVolumeNameForVolumeMountPointW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
_kernel32.GetVolumeNameForVolumeMountPointW.restype = wintypes.BOOL

_DRIVE_FIXED = 3
_EXPLORER_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
_POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"


def recycle_bin_problem(path: Path, size: int) -> str:
    """Boş değilse Windows bu dosyayı kutuya koymaz, sormadan kalıcı siler."""
    root = path.anchor
    if _kernel32.GetDriveTypeW(root) != _DRIVE_FIXED or _recycle_bin_count(path) < 0:
        return f"{root} sürücüsünde Geri Dönüşüm Kutusu yok."
    if any(_registry_int(hive, _POLICY_KEY, "NoRecycleFiles") for hive in _HIVES):
        return "Geri Dönüşüm Kutusu bu bilgisayarda kapatılmış."
    name = ctypes.create_unicode_buffer(64)
    if not _kernel32.GetVolumeNameForVolumeMountPointW(root, name, len(name)):
        return ""
    volume_key = f"{_EXPLORER_KEY}\\{name.value[4:].rstrip(chr(92)).removeprefix('Volume')}"
    if _registry_int(winreg.HKEY_CURRENT_USER, volume_key, "NukeOnDelete"):
        return f"{root} sürücüsünde Geri Dönüşüm Kutusu kapalı."
    capacity_mb = _registry_int(winreg.HKEY_CURRENT_USER, volume_key, "MaxCapacity")
    if capacity_mb and size > capacity_mb * 1024 * 1024:
        return f"Öğe ({human_size(size)}) Geri Dönüşüm Kutusu'na sığmıyor."
    return ""


_HIVES = (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)


def _registry_int(hive: int, key: str, name: str) -> int:
    try:
        with winreg.OpenKey(hive, key) as handle:
            value, _ = winreg.QueryValueEx(handle, name)
    except OSError:
        return 0
    return value if isinstance(value, int) else 0


def _recycle_bin_count(path: Path) -> int:
    """Sürücünün kutusundaki öğe sayısı; sorgulanamıyorsa -1."""
    info = _RecycleBinInfo(cbSize=ctypes.sizeof(_RecycleBinInfo))
    status = _shell32.SHQueryRecycleBinW(path.anchor, ctypes.byref(info))
    return info.i64NumItems if status == 0 else -1
