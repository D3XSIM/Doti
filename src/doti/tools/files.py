"""Dosya araçları. Her değişiklik geri alma deposuna yazılır ve sonucu diskten doğrulanır."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import ctypes
import difflib
import fnmatch
import html
import os
import re
import shutil
import threading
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

from doti.core.language import date_text, decimal, labelled, old_file_encoding, t
from doti.core.links import SeenLinks
from doti.core.paths import (
    alias_folder,
    disk_error,
    existing_name,
    fold,
    is_gone,
    is_link,
    is_protected,
    resolve_entry,
    resolve_existing,
    resolve_path,
)
from doti.core.undo import (
    MAX_BLOB_BYTES,
    MoveError,
    atomic_write,
    missing_parents,
    move_item,
    remove_empty_dirs,
)
from doti.tools import _extract
from doti.tools._job import finish_in_thread
from doti.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult

MAX_READ_CHARS = 16_000
MAX_PDF_BYTES = 100 * 1024 * 1024
MIN_REPORT_CHARS = 300  # daha kısa yazı rapor sayılmaz
_SITE_NAME = re.compile(
    r"(?i)(?:[\w-]+\.)+(?:com|net|org|edu|gov|info|biz|io|app|dev|co|shop|online|site|store|blog|tv|eu"
    r"|tr|de|at|ch|es|mx|ar|fr|be|br|pt|ru|cn|uk)"
)
_REPORT_SUFFIXES = (".txt", ".md", ".html", ".htm")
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
        return t("{codec} (BOM'lu)", codec=self.codec) if self.bom else self.codec

    def encode(self, text: str) -> bytes:
        try:
            return self.bom + text.encode(self.codec)
        except UnicodeEncodeError as exc:
            raise ToolError(
                t(
                    "Dosyanın kodlaması {codec}; şu karakter bu kodlamada yok: {text!r}. Bu "
                    "karakteri kullanmadan dene.",
                    codec=self.codec,
                    text=text[exc.start],
                )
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
        text = data.decode(codec := old_file_encoding())
    except UnicodeDecodeError:
        return None
    controls = sum(c < " " and c not in "\t\r\n\f\x1b" for c in text)
    return None if controls * 100 > len(text) else TextFile(text, codec)


def _starts_as_utf8(path: Path) -> bool:
    """Windows PowerShell işaretsiz dosyayı ANSI sayar, UTF-8 olduğunu ona söylemek gerekir."""
    with path.open("rb") as file:
        start = file.read(64 * 1024)
    try:
        codecs.getincrementaldecoder("utf-8")().decode(start)  # sonda yarım kalan harf hata sayılmaz
    except UnicodeDecodeError:
        return False
    return b"\0" not in start


def _load_text(path: Path, max_bytes: int, ctx: ToolContext) -> tuple[bytes, TextFile]:
    _require_file(path, ctx)
    size = path.stat().st_size
    if size > max_bytes:
        encoding = " -Encoding UTF8" if _starts_as_utf8(path) else ""
        raise ToolError(
            t(
                "Dosya çok büyük ({size}): {path}. Bir bölümünü komut_calistir ile al: "
                "Get-Content -LiteralPath '{path}' -TotalCount 100{encoding}",
                size=human_size(size),
                path=path,
                encoding=encoding,
            )
        )
    data = path.read_bytes()
    decoded = decode_text(data)
    if decoded is None:
        raise ToolError(
            t(
                "Bu bir metin dosyası değil ({suffix}, {size}): {path}. Kullanıcıya göstermek "
                "için uygulama_ac kullan.",
                suffix=path.suffix or t("uzantısız"),
                size=human_size(size),
                path=path,
            )
        )
    return data, decoded


def _is_pdf(path: Path, ctx: ToolContext) -> bool:
    _require_file(path, ctx)
    with path.open("rb") as file:
        return file.read(5) == b"%PDF-"


def _load_pdf(path: Path) -> _extract.Page:
    if (size := path.stat().st_size) > MAX_PDF_BYTES:
        raise ToolError(
            t(
                "PDF çok büyük ({size}): {path}. uygulama_ac ile açabilirsin.",
                size=human_size(size),
                path=path,
            )
        )
    return _extract.read_pdf(path.read_bytes())


def _lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def _dominant_newline(text: str) -> str:
    return "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"


# --- ortak yardımcılar ----------------------------------------------------------------------
#
# ``describe`` izin kararından önce çalışır ve attığı hata modele gider. Bu yüzden orada diske
# bağlı her şey (içerik, komşu adlar, varlık, boyut) yalnızca ``may_read`` izin verirse kullanılır.
# İzin yoksa etkiler ayrıntısız bildirilir, hatalar karardan sonra ``run`` içinde çıkar.


def _site_hint(name: str) -> str:
    """Model "havam.com'dan bak" isteğindeki siteyi dosya sanıp bütün klasörlerde arayabiliyor."""
    if not _SITE_NAME.fullmatch(name):
        return ""
    return t(" {name} bir site adıysa dosyalarda arama, sayfa_oku ile aç.", name=name)


def human_size(size: int) -> str:
    if size < 1024:
        return t("{size} bayt", size=size)
    value = float(size)
    for unit in ("KB", "MB", "GB"):
        value /= 1024
        if value < 1024 or unit == "GB":
            break
    return f"{decimal(f'{value:.1f}')} {unit}"


@contextmanager
def _os_errors(path: Path) -> Iterator[None]:
    try:
        yield
    except MoveError as exc:
        raise ToolError(str(exc)) from exc
    except PermissionError as exc:
        raise ToolError(
            t(
                "Erişim engellendi: {path}. Dosya başka bir programda açık, salt okunur ya da "
                "korumalı olabilir; bu klasörde iznin de olmayabilir.",
                path=path,
            )
        ) from exc
    except OSError as exc:
        raise ToolError(t("İşlem başarısız: {path} ({exc})", path=path, exc=disk_error(exc))) from exc


async def _change(work: Callable[[threading.Event], str]) -> ToolResult:
    """Değişiklik yapan iş; iptalde yarıda bırakılmaz, sonucu iptalin notuna yazılır."""
    return ToolResult(
        await finish_in_thread(work, lambda text: t("İptal geldiğinde iş bitmişti. {text}", text=text))
    )


def _find(text: str, ctx: ToolContext) -> Path:
    return resolve_existing(text, ctx.cwd, ctx.may_read, ctx.removed)


def _find_entry(text: str, ctx: ToolContext) -> Path:
    """Silinecek ya da taşınacak öğe."""
    path = existing_name(resolve_entry(text, ctx.cwd), ctx.may_read, ctx.removed)
    _refuse_protected(path)
    return path


def _require_exists(path: Path, ctx: ToolContext) -> None:
    if os.path.lexists(path):  # hedefi silinmiş bir bağlantının kendisi hâlâ vardır
        return
    if is_gone(path, ctx.removed):  # benzer adlar söylenseydi model onlardan birini silebilirdi
        raise ToolError(t("Bu öğe bu oturumda zaten silindi ya da taşındı: {path}", path=path))
    similar = _similar_names(path, ctx.may_read)
    if not similar and (hint := _site_hint(path.name)):
        raise ToolError(t("Bulunamadı: {path}.{hint}", path=path, hint=hint))
    names = t(" Benzer adlar: {similar}.", similar=", ".join(similar)) if similar else ""
    raise ToolError(
        t("Bulunamadı: {path}.{names} Yerini bilmiyorsan dosya_ara kullan.", path=path, names=names)
    )


def _similar_names(path: Path, may_read: Callable[[Path], bool]) -> list[str]:
    if not may_read(path.parent):
        return []
    try:
        names = {fold(p.name): p.name for p in path.parent.iterdir()}
    except OSError:
        return []
    similar = difflib.get_close_matches(fold(path.name), names, n=3, cutoff=0.6)
    return [names[s] for s in similar if may_read(path.with_name(names[s]))]


def _require_file(path: Path, ctx: ToolContext) -> None:
    _require_exists(path, ctx)
    if path.is_dir():
        raise ToolError(t("Bu bir klasör: {path}. İçini görmek için klasor_listele kullan.", path=path))


def _require_folder(path: Path, ctx: ToolContext) -> None:
    _require_exists(path, ctx)
    if not path.is_dir():
        raise ToolError(t("Bu bir klasör değil, dosya: {path}", path=path))


def _refuse_protected(path: Path) -> None:
    if is_protected(path):
        raise ToolError(t("Bu klasör taşınamaz ve silinemez: {path}", path=path))


def _by_type(path: Path, file: str, folder: str, link: str) -> str:
    """Onay metni öğenin türüne göre değişir; onay beklerken yerine başkası konduysa böyle anlaşılır."""
    if is_link(path):
        return link
    return folder if path.is_dir() else file


def _clip(text: str, limit: int = MAX_DETAIL_CHARS) -> str:
    if len(text) <= limit:
        return text
    return t(
        "{text}\n… ({count} karakter daha var, gösterilmedi)", text=text[:limit], count=len(text) - limit
    )


def _diff(old: str, new: str, path: Path) -> list[str]:
    """Farkın satırları. Değişen bölüm karşılaştırmak için çok uzunsa boş döner."""
    before, after = _lines(old), _lines(new)
    # Uzun dosyadaki küçük değişiklik de görünsün: ortak baş ve son, üç komşu satır dışında atılır.
    skipped = max(_same_lines(before, after) - 3, 0)
    before, after = before[skipped:], after[skipped:]
    if tail := max(_same_lines(before[::-1], after[::-1]) - 3, 0):
        before, after = before[:-tail], after[:-tail]
    if len(before) + len(after) > MAX_DIFF_LINES:
        return []
    names = f"{t('eski')}/{path.name}", f"{t('yeni')}/{path.name}"
    diff = [
        re.sub(r"(?<=[-+])\d+", lambda m: str(int(m[0]) + skipped), line) if line.startswith("@@") else line
        for line in difflib.unified_diff(before, after, *names, lineterm="")
    ]
    return diff or [t("(satırlarda fark yok)")]


def _overwrite_detail(old: str, new: str, path: Path) -> str:
    diff = _diff(old, new, path)
    if not diff:
        return _clip(t("(Değişiklik fark göstermek için çok uzun. Yeni içerik:)\n{new}", new=new))
    if len("\n".join(diff)) > MAX_DETAIL_CHARS:
        # Farkta silinen satırlar önce gelir; onlar da kalsaydı yazılacak metin kesilip görünmezdi.
        header, body = diff[:2], diff[2:]
        removed = sum(line.startswith("-") for line in body)
        note = t(
            "(Fark çok uzun, yalnızca yeni satırlar gösteriliyor. Silinen: {removed} satır)", removed=removed
        )
        diff = [*header, note, *(line for line in body if line.startswith(("+", "@@")))]
    return _clip("\n".join(diff))


def _same_lines(before: list[str], after: list[str]) -> int:
    """Baştan kaç satır aynı?"""
    pairs = enumerate(zip(before, after, strict=False))
    return next((i for i, (old, new) in pairs if old != new), min(len(before), len(after)))


def _write_verified(ctx: ToolContext, path: Path, old: bytes | None, new: bytes) -> None:
    def require_unchanged() -> None:
        if (path.read_bytes() if path.exists() else None) != old:
            raise ToolError(
                t("Dosya bu arada değişti, üzerine yazılmadı: {path}. Yeniden okuyup dene.", path=path)
            )

    created = missing_parents(path)
    with _os_errors(path), ctx.undo.writing(ctx.session_id, path, old, new):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, new, require_unchanged)
        except OSError:
            remove_empty_dirs(created)
            raise
    if path.read_bytes() != new:
        raise ToolError(t("Dosya yazıldı ama diskteki içerik beklenenden farklı: {path}", path=path))


def _written_text(verb: str, path: Path, data: bytes, line_count: int) -> str:
    return t(
        "{verb}: {path} ({count}, {line_count} satır). Diskten okunup doğrulandı.",
        verb=verb,
        path=path,
        count=human_size(len(data)),
        line_count=line_count,
    )


# --- okuma ----------------------------------------------------------------------------------


class ReadArgs(BaseModel):
    yol: str = Field(description=r"Dosya yolu. Örnek: Masaüstü\notlar.txt")
    baslangic: int = Field(1, ge=1, description="İlk satırın numarası")
    satir: int = Field(300, ge=1, le=2000, description="Okunacak satır sayısı")


class ReadTool(Tool[ReadArgs]):
    name = "dosya_oku"
    description = "Metin ya da PDF dosyasının içeriğini okur. Uzun dosyada devamı için baslangic ver."
    args_model = ReadArgs

    def describe(self, args: ReadArgs, ctx: ToolContext) -> list[Action]:
        path = _find(args.yol, ctx)
        return [Action(ActionKind.READ, str(path), t("Dosyayı oku: {path}", path=path))]

    async def run(self, args: ReadArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(await _extract.in_time(self._read, args, ctx), quoted=True)

    def _read(self, args: ReadArgs, ctx: ToolContext) -> str:
        path = _find(args.yol, ctx)
        with _os_errors(path):
            if _is_pdf(path, ctx):
                page = _load_pdf(path)
                text, label = page.text, page.note or "PDF"
            else:
                _, decoded = _load_text(path, MAX_BLOB_BYTES, ctx)
                text, label = decoded.text, decoded.label
            size = human_size(path.stat().st_size)
        lines = _lines(text)
        if not lines:
            return t("{path} boş ({size}).", path=path, size=size)
        if args.baslangic > len(lines):
            raise ToolError(
                t(
                    "Dosyada {count} satır var; baslangic={baslangic} çok büyük.",
                    count=len(lines),
                    baslangic=args.baslangic,
                )
            )
        first = args.baslangic - 1
        shown, cut = _fit(lines[first : first + args.satir])
        last = first + len(shown)
        info = f"{size}, {label}"
        header = t(
            "{path} ({info}), satır {first}-{last} / {count}:",
            path=path,
            info=info,
            first=first + 1,
            last=last,
            count=len(lines),
        )
        notes = []
        if cut:
            notes.append(
                t(
                    "[{last}. satır çok uzun, yalnızca ilk {max_read_chars} karakteri gösterildi]",
                    last=last,
                    max_read_chars=MAX_READ_CHARS,
                )
            )
        if last < len(lines):
            notes.append(t("[Dosya bitmedi. Devamı için baslangic={last} ver.]", last=last + 1))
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
        self._refuse_format(path)
        _ask_for_sources(args.icerik, path, ctx)
        summary, detail = t("Yeni dosya oluştur: {path}", path=path), _clip(args.icerik)
        if not ctx.may_read(path):
            summary = t("Dosyaya yaz: {path}", path=path)
            if args.uzerine_yaz:
                summary = t("Dosyaya yaz (varsa bütün içeriği değişir): {path}", path=path)
        else:
            with _os_errors(path):
                old = self._current(args, path)
            if old is not None:
                summary = t("Dosyanın bütün içeriğini değiştir: {path}", path=path)
                if decoded := decode_text(old):
                    detail = _overwrite_detail(decoded.text, args.icerik, path)
                    detail += _encode_like(old, args.icerik, path)[1]
        return [Action(ActionKind.WRITE, str(path), summary, detail)]

    async def run(self, args: WriteArgs, ctx: ToolContext) -> ToolResult:
        return await _change(lambda _: self._write(args, ctx))

    def _write(self, args: WriteArgs, ctx: ToolContext) -> str:
        path = resolve_path(args.yol, ctx.cwd)
        self._refuse_format(path)
        with _os_errors(path):
            old = self._current(args, path)
        data, note = _encode_like(old or b"", args.icerik, path)
        _write_verified(ctx, path, old, data)
        verb = t("Dosya oluşturuldu") if old is None else t("Dosyanın içeriği değiştirildi")
        return _written_text(verb, path, data, len(_lines(args.icerik))) + note

    @staticmethod
    def _refuse_format(path: Path) -> None:
        if path.suffix.lower() in _NOT_TEXT_SUFFIXES:
            raise ToolError(
                t(
                    "dosya_yaz yalnızca düz metin yazar; {suffix} dosyası bozuk olur. .txt, .md, "
                    ".html ya da .csv kullan.",
                    suffix=path.suffix,
                )
            )

    @staticmethod
    def _current(args: WriteArgs, path: Path) -> bytes | None:
        """Yazmaya engel yoksa dosyanın şimdiki içeriği; dosya yoksa None."""
        if path.is_dir():
            raise ToolError(
                t("Burada aynı adda bir klasör var: {path}. Yola dosya adını da ekle.", path=path)
            )
        if not path.exists():
            return None
        if not args.uzerine_yaz:
            raise ToolError(
                t(
                    "Dosya zaten var: {path}. Bir bölümünü değiştirmek için dosya_duzenle "
                    "kullan; bütün içeriği değiştirmek istiyorsan uzerine_yaz=true ver.",
                    path=path,
                )
            )
        if path.stat().st_size > MAX_BLOB_BYTES:
            raise ToolError(
                t("Dosya çok büyük, geri alma kopyası tutulamaz: {path}. Başka bir ad kullan.", path=path)
            )
        return path.read_bytes()


def _ask_for_sources(text: str, path: Path, ctx: ToolContext) -> None:
    """Küçük model araştırma raporunda kaynak yazmayı altı seferde bir unutuyor (docs/olcumler.md)."""
    is_report = len(text) >= MIN_REPORT_CHARS and path.suffix.lower() in _REPORT_SUFFIXES
    # Yeniden yalnızca başka bir dosyada ve o zamandan beri sayfa açıldıysa hatırlatılır: art arda reddedilen
    # üç çağrıda araçlar kapanır ve hiçbir rapor yazılmazdı.
    is_reminded = path in ctx.reminded or len(ctx.opened) in ctx.reminded.values()
    if not is_report or not ctx.opened or is_reminded:
        return
    text = (
        f"{text}\n{html.unescape(text)}"  # HTML'de & yerine &amp; yazılır; düz yazıdaki "&section" bozulurdu
    )
    named = SeenLinks()
    named.hear(text)
    if not any(url in text or named.has(url) for url in [*ctx.opened, *ctx.opened.values()]):
        pages = "\n".join(f"- {url}" for url in dict.fromkeys(ctx.opened.values()))
        ctx.reminded[path] = len(ctx.opened)
        raise ToolError(
            t(
                'Henüz yazılmadı: yazıda kaynak yok. Sonuna "Kaynaklar" başlığıyla yararlandığın '
                "sayfaların adresini ekleyip yeniden çağır:\n"
                "{pages}\n"
                "Yazı internetteki bilgiye dayanmıyorsa ya da kullanıcı kaynak istemediyse aynı "
                "çağrıyı yinele.",
                pages=pages,
            )
        )


def _encode_like(old: bytes, text: str, path: Path) -> tuple[bytes, str]:
    """Eski dosyanın kodlaması ve satır sonuyla (yeni içerik, varsa kodlama uyarısı).

    Excel Türkçe harfleri BOM'a bakarak çözer; sessizce değişmemeli.
    """
    bom = _script_bom(old, text, path)
    current = decode_text(old) if old else None
    if current is None:
        return bom + _encode_utf8(text), ""
    text = text.replace("\r\n", "\n").replace("\n", _dominant_newline(current.text))
    try:
        return bom + current.bom + text.encode(current.codec), ""
    except UnicodeEncodeError:
        note = t(
            "\nKodlama {label} yerine UTF-8 (BOM'lu) olur: yeni içerikteki bir harf eskisinde yok.",
            label=current.label,
        )
        return codecs.BOM_UTF8 + _encode_utf8(text), note


def _script_bom(old: bytes, text: str, path: Path) -> bytes:
    """PowerShell 5.1, BOM'u olmayan betiği cp1254 sanar ve Türkçe harfleri bozar."""
    is_script = path.suffix.lower() in (".ps1", ".psm1", ".psd1")
    return codecs.BOM_UTF8 if is_script and old.isascii() and not text.isascii() else b""


def _encode_utf8(text: str) -> bytes:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ToolError(t("İçerikte geçersiz bir karakter var (yarım emoji). Onu çıkarıp dene.")) from exc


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
        path = _find(args.yol, ctx)
        self._check_args(args)
        summary = t("Dosyayı düzenle: {path}", path=path)
        old = _clip(args.eski, MAX_DETAIL_CHARS // 2)
        new = _clip(args.yeni, MAX_DETAIL_CHARS - len(old))
        detail = t("Değişecek metin:\n{old}\n\nYeni metin:\n{new}", old=old, new=new)
        if ctx.may_read(path):
            edit = self._plan(args, path, ctx)
            diff = "\n".join(_diff(edit.old_text, edit.new_text, path))
            if 0 < len(diff) <= MAX_DETAIL_CHARS:  # kesilen farkta yeni metin görünmeyebilir
                detail = diff
            if edit.count > 1:
                summary = t("Dosyayı {count} yerde düzenle: {path}", count=edit.count, path=path)
        return [
            # Hata metinleri dosyadan satır gösterir; okuması yasak dosya düzenlenemez de.
            Action(ActionKind.READ, str(path), summary),
            Action(ActionKind.WRITE, str(path), summary, detail),
        ]

    async def run(self, args: EditArgs, ctx: ToolContext) -> ToolResult:
        return await _change(lambda _: self._edit(args, ctx))

    def _edit(self, args: EditArgs, ctx: ToolContext) -> str:
        path = _find(args.yol, ctx)
        self._check_args(args)
        edit = self._plan(args, path, ctx)
        _write_verified(ctx, path, edit.old_data, edit.new_data)
        verb = t("{count} yerde değiştirildi", count=edit.count)
        return _written_text(verb, path, edit.new_data, len(_lines(edit.new_text)))

    @staticmethod
    def _check_args(args: EditArgs) -> None:
        if args.eski == args.yeni:
            raise ToolError(t("eski ile yeni aynı; değişecek bir şey yok."))

    @staticmethod
    def _plan(args: EditArgs, path: Path, ctx: ToolContext) -> _Edit:
        with _os_errors(path):
            data, decoded = _load_text(path, MAX_EDIT_BYTES, ctx)
        text = decoded.text
        if text and not args.eski:  # boş dosyada ise "yerine yaz" demektir
            raise ToolError(t("eski boş olamaz. Dosyada geçen metni aynen yaz."))
        pattern = _newline_tolerant(args.eski)
        starts = [m.start() for m in pattern.finditer(text)]
        if not starts:
            raise ToolError(_not_found_help(args.eski, text, path))
        if len(starts) > 1 and not args.hepsi:
            where = ", ".join(str(text.count("\n", 0, s) + 1) for s in starts[:10])
            raise ToolError(
                t(
                    "Metin {count} yerde geçiyor (satır {where}). eski içine komşu satırları da "
                    "ekle ya da hepsini değiştirmek için hepsi=true ver.",
                    count=len(starts),
                    where=where,
                )
            )
        replacement = args.yeni.replace("\r\n", "\n").replace("\n", _dominant_newline(text))
        new_text = pattern.sub(lambda _: replacement, text)
        new_data = _script_bom(data, new_text, path) + decoded.encode(new_text)
        return _Edit(data, new_data, text, new_text, len(starts))


def _newline_tolerant(text: str) -> re.Pattern[str]:
    r"""Model satır sonunu ``\n`` yazar, dosyada ``\r\n`` olabilir; ikisi de eşleşmeli."""
    return re.compile(r"\r?\n".join(re.escape(part) for part in text.replace("\r\n", "\n").split("\n")))


def _not_found_help(wanted: str, text: str, path: Path) -> str:
    message = t("Metin dosyada yok: {path}. Boşluk ve büyük/küçük harf dahil aynen yazılmalı.", path=path)
    first = next((line.strip() for line in wanted.splitlines() if line.strip()), "")
    lines = _lines(text)[:5000]
    stripped = [line.strip() for line in lines]
    if first and (near := difflib.get_close_matches(first, stripped, n=1, cutoff=0.6)):
        number = stripped.index(near[0]) + 1
        return t(
            "{message} En yakın satır ({number}.): {lines}",
            message=message,
            number=number,
            lines=lines[number - 1][:300],
        )
    return t("{message} dosya_oku ile dosyaya yeniden bak.", message=message)


# --- listeleme ve arama ---------------------------------------------------------------------


class ListArgs(BaseModel):
    yol: str = Field(".", description="Klasör yolu. Örnek: Masaüstü")


class ListTool(Tool[ListArgs]):
    name = "klasor_listele"
    description = "Bir klasörün içindeki dosya ve klasörleri gösterir ve sayar."
    args_model = ListArgs

    def describe(self, args: ListArgs, ctx: ToolContext) -> list[Action]:
        path = _find(args.yol, ctx)
        return [Action(ActionKind.READ, str(path), t("Klasörü listele: {path}", path=path))]

    async def run(self, args: ListArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(await asyncio.to_thread(self._list, args, ctx))

    def _list(self, args: ListArgs, ctx: ToolContext) -> str:
        path = _find(args.yol, ctx)
        _require_folder(path, ctx)
        with _os_errors(path), os.scandir(path) as scan:
            entries = sorted(scan, key=lambda e: (not e.is_dir(), fold(e.name)))
        visible = [e for e in entries if not _is_hidden(e)]
        folder_count = sum(e.is_dir() for e in visible)
        lines = [
            t(
                "{path}: {folder_count} klasör, {count} dosya",
                path=path,
                folder_count=folder_count,
                count=len(visible) - folder_count,
            )
        ]
        lines += [_entry_line(e) for e in visible[:MAX_LIST_ENTRIES]]
        if len(visible) > MAX_LIST_ENTRIES:
            lines.append(
                t(
                    "[{count} öğe daha var. Aradığını dosya_ara ile bul.]",
                    count=len(visible) - MAX_LIST_ENTRIES,
                )
            )
        if hidden := len(entries) - len(visible):
            lines.append(t("[{hidden} gizli öğe gösterilmedi]", hidden=hidden))
        return "\n".join(lines)


def _is_hidden(entry: os.DirEntry[str]) -> bool:
    with contextlib.suppress(OSError):
        return bool(entry.stat(follow_symlinks=False).st_file_attributes & 0x6)  # gizli | sistem
    return False


def _entry_line(entry: os.DirEntry[str]) -> str:
    if entry.is_dir():
        # "documents" yalın yazılınca Belgeler anlaşılır; bu klasöre tam yoluyla ulaşılır.
        shadowed = alias_folder(entry.name) not in (None, Path(entry.path))
        return t("[klasör] {name}", name=entry.name) + (
            t(" (yolunu tam yaz: {path})", path=entry.path) if shadowed else ""
        )
    try:
        stat = entry.stat()
    except OSError:
        return t("{name} (bilgisi okunamadı)", name=entry.name)
    try:
        moment = datetime.fromtimestamp(stat.st_mtime)
        modified = f"{date_text(moment)} {moment:%H:%M}"
    except (OSError, OverflowError, ValueError):  # Windows'ta 1970 öncesi tarihler çevrilemiyor
        modified = t("tarihi okunamadı")
    return f"{entry.name} ({human_size(stat.st_size)}, {modified})"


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
    description = (
        "Dosyaları adına, türüne ya da içinde geçen metne göre bulur ve sayar; alt klasörlere de bakar."
    )
    args_model = SearchArgs

    def describe(self, args: SearchArgs, ctx: ToolContext) -> list[Action]:
        root = _find(args.klasor, ctx)
        _name_pattern(args.ad)
        summary = t("Klasörde ara ({icerik}): {root}", icerik=args.icerik or args.ad, root=root)
        return [Action(ActionKind.READ, str(root), summary, recursive=True, filtered=True)]

    async def run(self, args: SearchArgs, ctx: ToolContext) -> ToolResult:
        root = _find(args.klasor, ctx)
        search = _Search(root, _name_pattern(args.ad), fold(args.icerik), ctx.may_read)
        found = await asyncio.to_thread(self._search, search, args.ad, ctx)
        return ToolResult(found, quoted=bool(args.icerik))

    def _search(self, search: _Search, name: str, ctx: ToolContext) -> str:
        _require_folder(search.root, ctx)
        deadline = time.monotonic() + MAX_SEARCH_SECONDS
        for entry in _walk(search):
            if time.monotonic() > deadline:
                search.stopped = t(
                    "Süre doldu ({max_search_seconds:.0f} sn)", max_search_seconds=MAX_SEARCH_SECONDS
                )
                break
            search.hits += _matches(entry, search)
            if len(search.hits) >= MAX_SEARCH_RESULTS:
                search.stopped = t(
                    "İlk {max_search_results} sonuç gösterildi", max_search_results=MAX_SEARCH_RESULTS
                )
                break
        lines = [t("{root} içinde {count} sonuç:", root=search.root, count=len(search.hits)), *search.hits]
        if not search.hits:
            lines = [
                t("{root} içinde eşleşen dosya bulunamadı.{name}", root=search.root, name=_site_hint(name))
            ]
        if search.stopped:
            lines.append(
                t(
                    "[{stopped}; başka sonuç olabilir. Daha dar bir klasör ya da ad ver.]",
                    stopped=search.stopped,
                )
            )
        if search.skipped_dirs:
            lines.append(
                t(
                    "[Bakılmayan klasörler: {skipped_dirs}]",
                    skipped_dirs=", ".join(sorted(search.skipped_dirs)),
                )
            )
        if search.unreadable:
            lines.append(t("[{unreadable} klasöre erişilemedi]", unreadable=search.unreadable))
        if search.withheld:
            lines.append(
                t(
                    "[{withheld} öğe izin gerektirdiği için aranmadı; gerekliyse dosya_oku ile iste.]",
                    withheld=search.withheld,
                )
            )
        return "\n".join(lines)


def _name_pattern(text: str) -> str:
    folder, _, name = text.strip().replace("\\", "/").rpartition("/")
    if folder not in ("", ".", "**"):
        raise ToolError(
            t("ad alanına yol yazma; klasörü klasor alanına yaz. Örnek: ad=*.pdf, klasor=Belgeler")
        )
    # Araç yalnızca * ve ? tanır; "Fatura [2024].pdf" adındaki köşeli ayraç kalıp değildir.
    folded = fold(name).replace("[", "[[]") or "*"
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
        return [t("[klasör] {name}", name=entry.path) if entry.is_dir() else entry.path]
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
    shown = [
        t("{path}, satır {n}: {strip}", path=entry.path, n=n, strip=line.strip()[:160])
        for n, line in found[:MAX_LINES_PER_FILE]
    ]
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
        source, target = self._locate(args, ctx)
        if ctx.may_read(source):
            _require_exists(source, ctx)
            if ctx.may_read(target):
                self._check_target(source, target)
        verb = _by_type(source, t("Taşı"), t("Klasörü taşı"), t("Bağlantıyı taşı"))
        summary = labelled(verb, f"{source} → {target}")
        whole_folder = source.is_dir() and not is_link(source)
        return [
            # Okuma da denetlenir: yasak dosya önce taşınıp yeni yerinden okunmasın.
            Action(ActionKind.READ, str(source), summary, recursive=whole_folder),
            Action(ActionKind.DELETE, str(source), summary, recursive=whole_folder),
            Action(ActionKind.WRITE, str(target), summary, recursive=whole_folder),
        ]

    async def run(self, args: MoveArgs, ctx: ToolContext) -> ToolResult:
        return await _change(lambda stop: self._move(args, ctx, stop))

    def _move(self, args: MoveArgs, ctx: ToolContext, stop: threading.Event) -> str:
        source, target = self._locate(args, ctx)
        _require_exists(source, ctx)
        self._check_target(source, target)
        created = missing_parents(target)
        with _os_errors(source), ctx.undo.moving(ctx.session_id, source, target):
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                warning = move_item(source, target, stop)
            except (OSError, MoveError):
                remove_empty_dirs(created)
                raise
        renamed_in_place = source == target  # yalnızca harf büyüklüğü değişti
        if not os.path.lexists(target) or (os.path.lexists(source) and not renamed_in_place):
            raise ToolError(
                t(
                    "Taşıma doğrulanamadı, iki yeri de kontrol et: {source} ve {target}",
                    source=source,
                    target=target,
                )
            )
        ctx.removed.add(source)
        # Adında yalnızca Türkçe harfler düzeltilmiş olabilir; eski yazılış yeni dosyayı bulmalı.
        ctx.removed -= {p for p in ctx.removed if fold(str(p)) == fold(str(target))}
        return t(
            "Taşındı: {source} → {target}. Yeni yerinde olduğu doğrulandı. {warning}",
            source=source,
            target=target,
            warning=warning,
        ).rstrip()

    @staticmethod
    def _locate(args: MoveArgs, ctx: ToolContext) -> tuple[Path, Path]:
        """Kaynağın ve son hedefin yolu. Hataları yalnızca yollara bakar, diskte ne olduğunu söylemez."""
        source = _find_entry(args.kaynak, ctx)
        target = resolve_path(args.hedef, ctx.cwd)
        wanted = args.hedef.strip().strip("\"'").replace("/", "\\")
        if resolve_entry(args.hedef, ctx.cwd) == source:
            # Diskteki ad geri döner; yalnızca harf büyüklüğü değişecekse istenen ad kullanılmalı.
            name = wanted.rstrip("\\").rpartition("\\")[2]
            return source, source.with_name(name) if name.lower() == source.name.lower() else source
        # Diske bakmadan önce ve yazılan yolla; yoksa hata, yasak klasörün içinde ne olduğunu söylerdi.
        if target.is_relative_to(source):
            raise ToolError(t("Klasör kendi içine taşınamaz: {hedef}", hedef=args.hedef))
        if target.is_dir() or wanted.endswith("\\"):
            target = target / source.name
        return source, target

    @staticmethod
    def _check_target(source: Path, target: Path) -> None:
        if source == target:
            if source.name == target.name:
                raise ToolError(t("Kaynak ile hedef aynı: {source}", source=source))
            return
        if source.is_file() and source.suffix and not target.suffix and not target.exists():
            raise ToolError(
                t(
                    "Hedef klasör yok: {target}. Klasöre taşımak için hedefin sonuna \\ koy; ad "
                    "değiştirmek için uzantıyı da yaz ({name}{suffix}).",
                    target=target,
                    name=target.name,
                    suffix=source.suffix,
                )
            )
        if os.path.lexists(target):
            raise ToolError(
                t("Hedefte zaten var, üzerine yazılmadı: {target}. Başka bir ad ver.", target=target)
            )


class MakeFolderArgs(BaseModel):
    yol: str = Field(description=r"Yeni klasörün yolu. Örnek: Masaüstü\Faturalar")


class MakeFolderTool(Tool[MakeFolderArgs]):
    name = "klasor_olustur"
    description = "Yeni klasör oluşturur."
    args_model = MakeFolderArgs

    def describe(self, args: MakeFolderArgs, ctx: ToolContext) -> list[Action]:
        path = resolve_path(args.yol, ctx.cwd)
        return [Action(ActionKind.WRITE, str(path), t("Klasör oluştur: {path}", path=path))]

    async def run(self, args: MakeFolderArgs, ctx: ToolContext) -> ToolResult:
        return await _change(lambda _: self._make(args, ctx))

    def _make(self, args: MakeFolderArgs, ctx: ToolContext) -> str:
        path = resolve_path(args.yol, ctx.cwd)
        if path.is_dir():
            return t("Klasör zaten vardı, değişiklik yapılmadı: {path}", path=path)
        if path.exists():
            raise ToolError(t("Aynı adda bir dosya var: {path}", path=path))
        with _os_errors(path), ctx.undo.making_folder(ctx.session_id, path):
            path.mkdir(parents=True)
        if not path.is_dir():
            raise ToolError(t("Klasör oluşturulamadı: {path}", path=path))
        return t("Klasör oluşturuldu: {path}", path=path)


# --- silme ----------------------------------------------------------------------------------


class DeleteArgs(BaseModel):
    yol: str = Field(description=r"Silinecek dosya ya da klasör. Örnek: Masaüstü\eski.txt")


class DeleteTool(Tool[DeleteArgs]):
    name = "dosya_sil"
    description = "Dosya ya da klasörü Geri Dönüşüm Kutusu'na gönderir."
    args_model = DeleteArgs

    def describe(self, args: DeleteArgs, ctx: ToolContext) -> list[Action]:
        path = _find_entry(args.yol, ctx)
        if ctx.may_read(path):
            _require_exists(path, ctx)
        file = t("Geri Dönüşüm Kutusu'na gönder: {path}", path=path)
        folder = t("Klasörü içindekilerle Geri Dönüşüm Kutusu'na gönder: {path}", path=path)
        link = t("Bağlantıyı Geri Dönüşüm Kutusu'na gönder: {path}", path=path)
        summary, detail = _by_type(path, file, folder, link), str(path)
        if is_link(path):
            detail += t("\nBu bir bağlantı: yalnızca kendisi silinir, gösterdiği yer durur.")
            return [Action(ActionKind.DELETE, str(path), summary, detail)]
        if ctx.may_read(path):
            found = _measure(path, seconds=1.0)
            count = t("{files} dosya, {size}") if found.complete else t("en az {files} dosya, {size}")
            detail += "\n" + count.format(files=found.files, size=human_size(found.size))
        return [Action(ActionKind.DELETE, str(path), summary, detail, recursive=path.is_dir())]

    async def run(self, args: DeleteArgs, ctx: ToolContext) -> ToolResult:
        return await _change(lambda stop: self._delete(args, ctx, stop))

    def _delete(self, args: DeleteArgs, ctx: ToolContext, stop: threading.Event) -> str:
        path = _find_entry(args.yol, ctx)
        _require_exists(path, ctx)
        found = _measure(path, stop=stop)
        if not found.complete:
            raise ToolError(
                t(
                    "Silinmedi: klasörün tamamı okunamadı, Geri Dönüşüm Kutusu'na sığacağı "
                    "bilinmiyor: {path}",
                    path=path,
                )
            )
        if problem := recycle_bin_problem(path, found.size, found.longest):
            raise ToolError(
                t("Silinmedi: {problem} Dosya kalıcı silinirdi: {path}", problem=problem, path=path)
            )
        what = t("bağlantı; gösterdiği yer duruyor") if is_link(path) else human_size(found.size)
        before = _recycle_bin_count(path)
        with _os_errors(path), ctx.undo.deleting(ctx.session_id, path) as undoable:
            send2trash(path)
            if os.path.lexists(path):
                raise ToolError(
                    t("Silinemedi, hâlâ yerinde: {path}. Açık bir program kullanıyor olabilir.", path=path)
                )
        ctx.removed.add(path)
        if _recycle_bin_count(path) > before:
            text = t("Geri Dönüşüm Kutusu'na gönderildi: {path} ({what}).", path=path, what=what)
            manual = t("Geri almak için Geri Dönüşüm Kutusu'nda sağ tıklayıp 'Geri yükle' denmeli.")
        else:
            text = t(
                "Silindi: {path} ({what}). Geri Dönüşüm Kutusu'nda olduğu doğrulanamadı.",
                path=path,
                what=what,
            )
            manual = t("Kalıcı silinmiş olabilir.")
        return f"{text} {t('Geri alınabilir.') if undoable else manual}"


@dataclass(slots=True)
class _Contents:
    size: int = 0
    files: int = 0
    longest: int = 0  # en uzun yol, bkz. ``_path_length``
    complete: bool = True


def _measure(path: Path, *, seconds: float | None = None, stop: threading.Event | None = None) -> _Contents:
    """``seconds`` verilmezse sonuna kadar sayar. Bağlantıya girmez: kutuya yalnızca kendisi gider."""
    found = _Contents(longest=_path_length(str(path)))
    if is_link(path):
        return found
    if path.is_file():
        found.size, found.files = path.stat().st_size, 1
        return found
    deadline = None if seconds is None else time.monotonic() + seconds
    unreadable: list[OSError] = []
    for folder, dirs, names in os.walk(path, onerror=unreadable.append):
        for name in names:
            try:
                found.size += os.lstat(os.path.join(folder, name)).st_size
            except OSError as exc:
                unreadable.append(exc)
        found.files += len(names)
        lengths = (_path_length(os.path.join(folder, name)) for name in (*dirs, *names))
        found.longest = max((found.longest, *lengths))
        dirs[:] = [name for name in dirs if not is_link(os.path.join(folder, name))]
        if stop is not None and stop.is_set():
            raise ToolError(t("durduruldu, hiçbir şey silinmedi"))
        if deadline is not None and time.monotonic() > deadline:
            found.complete = False
            return found
    found.complete = not unreadable
    return found


def _path_length(path: str) -> int:
    """Windows'un saydığı gibi: emoji iki birimdir."""
    return len(path.encode("utf-16-le", "surrogatepass")) // 2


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
_MAX_BIN_PATH = 259  # içinde daha uzun yollu tek bir dosya olan klasörün tamamı kutuya girmez
_EXPLORER_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
_POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"


def recycle_bin_problem(path: Path, size: int, longest: int) -> str:
    """Boş değilse Windows bu dosyayı kutuya koymaz, sormadan kalıcı siler."""
    if longest > _MAX_BIN_PATH:
        return t(
            "En uzun yol {longest} karakter, Geri Dönüşüm Kutusu en çok {max_bin_path} "
            "karakter alıyor. Önce daha kısa bir yola taşımak gerekiyor.",
            longest=longest,
            max_bin_path=_MAX_BIN_PATH,
        )
    root = path.anchor
    if _kernel32.GetDriveTypeW(root) != _DRIVE_FIXED or _recycle_bin_count(path) < 0:
        return t("{root} sürücüsünde Geri Dönüşüm Kutusu yok.", root=root)
    if any(_registry_int(hive, _POLICY_KEY, "NoRecycleFiles") for hive in _HIVES):
        return t("Geri Dönüşüm Kutusu bu bilgisayarda kapatılmış.")
    name = ctypes.create_unicode_buffer(64)
    if not _kernel32.GetVolumeNameForVolumeMountPointW(root, name, len(name)):
        return ""
    volume_key = f"{_EXPLORER_KEY}\\{name.value[4:].rstrip(chr(92)).removeprefix('Volume')}"
    if _registry_int(winreg.HKEY_CURRENT_USER, volume_key, "NukeOnDelete"):
        return t("{root} sürücüsünde Geri Dönüşüm Kutusu kapalı.", root=root)
    capacity = _registry_int(winreg.HKEY_CURRENT_USER, volume_key, "MaxCapacity") * 1024 * 1024
    # Windows bu değeri kutu ilk kullanılınca yazar; o zamana kadar varsayılan en az diskin %5'idir.
    if size > (capacity or shutil.disk_usage(root).total // 20):
        return t("Öğe ({size}) Geri Dönüşüm Kutusu'na sığmıyor.", size=human_size(size))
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
