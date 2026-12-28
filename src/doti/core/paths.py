"""Kullanıcının ve modelin yazdığı yolu, diskteki gerçek yola çevirir.

İzin motoru buradan çıkan yola bakarak karar verir. Bu yüzden sonuç her zaman mutlaktır,
``..`` ve bağlantılar çözülmüştür, Windows'un başka bir şeye çevireceği adlar reddedilir.
"""

from __future__ import annotations

import ctypes
import errno
import os
import re
import unicodedata
from collections.abc import Callable, Collection
from ctypes import wintypes
from functools import cache
from pathlib import Path
from uuid import UUID

from doti.core.language import LANGUAGES, Language, current, later, t, texts
from doti.tools.base import ToolError

_HOME = "~"

# Görünen ad -> (Windows bilinen klasör kimliği, sorgu başarısız olursa kullanılacak ad)
KNOWN_FOLDERS = {
    later("Masaüstü"): ("B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Desktop"),
    later("Belgeler"): ("FDD39AD0-238F-46AF-ADB4-6C85480369C7", "Documents"),
    later("İndirilenler"): ("374DE290-123F-4565-9164-39C4925E467B", "Downloads"),
    later("Resimler"): ("33E28130-4E1E-4676-835A-98395C3BC3BB", "Pictures"),
    later("Müzik"): ("4BD8D571-6D19-48D3-BE97-422220080E43", "Music"),
    later("Videolar"): ("18989B1D-99B5-455B-841C-AB7C74E4DDFC", "Videos"),
}

# Doti'nin o anki dilindeki adlara ek olarak her zaman tanınanlar. Anahtarlar ``fold`` edilmiş haldedir.
_ALIASES = {
    "masaustu": "Masaüstü",
    "masaustum": "Masaüstü",
    "desktop": "Masaüstü",
    "belgeler": "Belgeler",
    "belgelerim": "Belgeler",
    "documents": "Belgeler",
    "indirilenler": "İndirilenler",
    "indirilenlerim": "İndirilenler",
    "downloads": "İndirilenler",
    "resimler": "Resimler",
    "resimlerim": "Resimler",
    "pictures": "Resimler",
    "muzik": "Müzik",
    "muzikler": "Müzik",
    "muziklerim": "Müzik",
    "music": "Müzik",
    "videolar": "Videolar",
    "videolarim": "Videolar",
    "videos": "Videolar",
    # "ev" ve "home" bilerek yok: proje klasörlerinde sık geçen adlar.
    "~": _HOME,
}

_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{port}{digit}" for port in ("COM", "LPT") for digit in "0123456789¹²³"
}
_INVALID_CHARS = re.compile(r'[<>"|?*\x00-\x1f]')
_QUOTES = "\"'“”‘’`"
# ``C:``, ``C:\Users\Ali``, ``\Users\Ali`` (HOMEPATH); ``;`` ayrılmış liste ya da ayar demektir.
_FOLDER_VALUE = re.compile(r"[A-Za-z]:([\\/][^;]*)?|\\[^\\;][^;]*")
_NAME_VARIABLES = {"USERNAME", "COMPUTERNAME", "USERDOMAIN"}  # klasör değil, ama klasör adında geçer
_KF_FLAG_DONT_VERIFY = 0x4000

_shell32 = ctypes.WinDLL("shell32")
_shell32.SHGetKnownFolderPath.argtypes = [
    ctypes.c_char_p,
    wintypes.DWORD,
    wintypes.HANDLE,
    ctypes.POINTER(ctypes.c_void_p),
]
_shell32.SHGetKnownFolderPath.restype = ctypes.c_long
_ole32 = ctypes.WinDLL("ole32")
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None


# Açılınca kod çalıştırmayan biçimler. Çalıştıranları saymak yetmiyor: hangi uzantının neyle
# açılacağını kurulu programlar belirler. Makro taşıyabilen .doc ve .xls ile betik taşıyabilen
# .html, .svg ve .xml bu yüzden burada yok.
DOCUMENT_SUFFIXES = frozenset(
    ".txt .md .log .csv .tsv .json .srt .rtf .pdf .epub .docx .xlsx .pptx .odt .ods .odp "  # noqa: SIM905
    ".png .jpg .jpeg .jfif .gif .webp .bmp .ico .tif .tiff .heic .avif "
    ".mp3 .wav .flac .ogg .opus .m4a .aac .wma .mp4 .m4v .mkv .avi .mov .webm .wmv .mpg .mpeg "
    ".zip .7z .rar".split()
)


def fold(text: str) -> str:
    """Büyük/küçük harf ve Türkçe işaret farkını siler: ``MASAÜSTÜ`` ve ``masaustu`` eşit olur.

    ``str.lower`` yetmez: ``İ`` iki karaktere dönüşür, ``I`` ile ``ı`` hiç eşleşmez.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return plain.lower().replace("ı", "i")


def known_folder(name: str) -> Path:
    """``Masaüstü`` gibi bir adın gerçek yeri; OneDrive'a taşınmışsa orası."""
    guid, fallback = KNOWN_FOLDERS[name]
    pointer = ctypes.c_void_p()
    status = _shell32.SHGetKnownFolderPath(
        UUID(guid).bytes_le, _KF_FLAG_DONT_VERIFY, None, ctypes.byref(pointer)
    )
    try:
        if status != 0 or not pointer.value:
            return Path.home() / fallback
        return Path(ctypes.wstring_at(pointer.value))
    finally:
        _ole32.CoTaskMemFree(pointer)


def alias_folder(segment: str, *, spoken: bool = True) -> Path | None:
    """Tek bir yol parçası bilinen bir klasörün adıysa o klasör.

    ``spoken=False``: yalnızca her dilde tanınan adlar. Ayarlarda yazan yol böyle çözülür; yoksa bir
    izin ya da yasak, Doti'nin dili değişince başka bir klasörü gösterirdi.
    """
    wanted = fold(segment)
    name = _ALIASES.get(wanted) or (_spoken_folders(current()).get(wanted) if spoken else None)
    if name is None:
        return None
    return Path.home() if name == _HOME else known_folder(name)


@cache
def _spoken_folders(language: Language) -> dict[str, str]:
    return {fold(texts(language).get(name, name)): name for name in KNOWN_FOLDERS}


def meanings(text: str) -> list[str]:
    """Ayarlarda yazan yolun gösterebileceği yerler, ``spoken=False`` ile çözülecek hâlde.

    İlki yazıldığı gibi olanıdır. ``Bilder/Gizli`` ya da ``~/Bilder/Gizli`` ise Almanca yazılmış da
    olabilir; koruyan kural Doti'nin dili ne olursa olsun ikisini de korur.
    """
    cleaned = text.strip().strip(_QUOTES).strip()
    fixed = re.split(r"[*?]", cleaned, maxsplit=1)[0]
    whole = re.sub(r"[\\/]+(?:\.[\\/]+)*", r"\\", _expand_env(fixed) + cleaned[len(fixed) :])
    home = str(Path.home()) + "\\"
    if whole.startswith("~\\"):
        whole = whole[2:]
    elif whole.casefold().startswith(home.casefold()):
        whole = whole[len(home) :]
    head, slash, rest = whole.partition("\\")
    wanted = fold(head)
    if wanted in _ALIASES:
        return [text]
    named = {_spoken_folders(language).get(wanted) for language in LANGUAGES}
    return [text, *(f"{name}{slash}{rest}" for name in KNOWN_FOLDERS if name in named)]


def resolve_path(text: str, cwd: Path, *, spoken: bool = True) -> Path:
    """``Masaüstü/notlar.txt`` gibi bir metni mutlak ve bağlantıları çözülmüş yola çevirir."""
    return _real_path(_absolute(text, cwd, spoken=spoken), text)


def resolve_entry(text: str, cwd: Path) -> Path:
    """Silinecek ya da taşınacak öğenin yolu.

    ``resolve_path`` gibidir, ama öğenin kendisi bir bağlantıysa gösterdiği yere gitmez; yoksa
    masaüstündeki bir bağlantıyı silmek asıl klasörü silerdi.
    """
    entry = Path(os.path.abspath(_absolute(text, cwd)))
    if is_link(entry):
        return _real_path(entry.parent, text) / entry.name
    return _real_path(entry, text)


def resolve_existing(
    text: str, cwd: Path, may_read: Callable[[Path], bool], removed: Collection[Path] = ()
) -> Path:
    """Okunacak ya da değiştirilecek öğenin yolu; bkz. ``existing_name``."""
    # Bulunan ad bir bağlantı olabilir; izin, gösterdiği asıl yere sorulmalı.
    return _real_path(existing_name(resolve_path(text, cwd), may_read, removed), text)


def existing_name(path: Path, may_read: Callable[[Path], bool], removed: Collection[Path] = ()) -> Path:
    """Öğe yoksa, aynı klasörde adı yalnızca Türkçe işaret ya da harf büyüklüğüyle ayrılan tek öğe.

    Küçük modeller ``satış.csv`` yerine ``satis.csv`` yazabiliyor ve düzeltmeleri istenince de
    aynısını yazıyor. Eşleşme tek değilse ya da okunması yasaksa yol olduğu gibi döner. Silinmiş
    öğenin adı da tahmin edilmez: yinelenen silme çağrısı benzer adlı başka dosyayı silerdi.
    """
    if os.path.lexists(path) or is_gone(path, removed) or not may_read(path.parent):
        return path
    try:
        names = [name for name in os.listdir(path.parent) if fold(name) == fold(path.name)]
    except OSError:
        return path
    if len(names) == 1 and may_read(path.with_name(names[0])):
        return path.with_name(names[0])
    return path


def is_gone(path: Path, removed: Collection[Path]) -> bool:
    """Bu adla silinen ya da taşınan bir öğe var mı? Geri alınıp yerine dönen öğe sayılmaz."""
    name = fold(str(path))
    return any(fold(str(p)) == name and not os.path.lexists(p) for p in removed)


def disk_error(error: OSError) -> str:
    """Windows'un Türkçe açıklaması; dolu diski Python İngilizce söylüyor."""
    return t("diskte yer yok") if error.errno == errno.ENOSPC else error.strerror or str(error)


def is_link(path: Path | str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _absolute(text: str, cwd: Path, *, spoken: bool = True) -> Path:
    cleaned = _expand_env(text.strip().strip(_QUOTES).strip()).replace("/", "\\")
    if not cleaned:
        raise ToolError(t("Yol boş. Örnek: Masaüstü\\notlar.txt"))
    if cleaned.startswith(("\\\\.\\", "\\\\?\\", "\\??\\")):
        raise ToolError(t("Aygıt yolu kullanılamaz: {text}", text=text))
    if cleaned.startswith("\\\\"):
        raise ToolError(
            t("Ağ yolu (\\\\sunucu\\...) desteklenmiyor: {text}. Sürücü harfi olan bir yol ver.", text=text)
        )
    drive, rest = _split_drive(cleaned, text)
    segments = [part for part in rest.split("\\") if part]
    for segment in segments:
        _check_segment(segment, text)
    return _anchor(drive, rest, segments, cwd, spoken)


def display_path(path: Path) -> str:
    r"""Kullanıcıya gösterilecek kısa yol: ``Masaüstü\notlar.txt``. ``resolve_path`` geri çözebilir."""
    folder, slash, rest = known_path(path).partition("\\")
    return f"{t(folder)}{slash}{rest}" if folder in KNOWN_FOLDERS else f"{folder}{slash}{rest}"


def known_path(path: Path) -> str:
    """Aynı kısa yolun izin kurallarındaki yazılışı; Doti'nin dili değişince de aynı kalır."""
    for name in KNOWN_FOLDERS:
        folder = known_folder(name)
        for root in (folder, Path(os.path.realpath(folder))):
            if path.is_relative_to(root):
                return str(Path(name) / path.relative_to(root))
    home = Path.home()
    if path.is_relative_to(home):
        return str(Path("~") / path.relative_to(home))
    return str(path)


def is_protected(path: Path) -> bool:
    """Taşınması ya da silinmesi hiçbir zaman istenmeyen kökler: sürücü, ev, Masaüstü..."""
    if path == Path(path.anchor):
        return True
    roots = [Path.home(), *(known_folder(name) for name in KNOWN_FOLDERS)]
    # Masaüstü'nün kendisi başka yere giden bir bağlantı olabilir; iki yol da korunur.
    return any(Path(p).is_relative_to(path) for root in roots for p in (root, os.path.realpath(root)))


def _expand_env(text: str) -> str:
    """Yalnızca klasör gösteren değişkenleri açar; yoksa model API anahtarını yol diye sorup okurdu.

    Ötekiler hatadır: olduğu gibi kalsalardı ayarlardaki reddetme kuralı sessizce hiçbir şeye uymazdı.
    """

    def value(match: re.Match[str]) -> str:
        found = os.environ.get(match[1])
        if found is None:
            return match[0]
        if not _FOLDER_VALUE.fullmatch(found) and match[1].upper() not in _NAME_VARIABLES:
            raise ToolError(t("Ortam değişkeni bir klasör göstermiyor: {match}", match=match[0]))
        return found

    expanded = re.sub(r"%([^%\\/]+)%", value, text)
    if unknown := re.match(r"%(\w+)%(?=[\\/]|$)", expanded):
        raise ToolError(t("Ortam değişkeni tanımlı değil: {unknown}", unknown=unknown[0]))
    return expanded


def _split_drive(cleaned: str, text: str) -> tuple[str, str]:
    if not re.match(r"[A-Za-z]:", cleaned):
        return "", cleaned
    drive, rest = cleaned[:2], cleaned[2:]
    if rest and not rest.startswith("\\"):
        raise ToolError(
            t(
                "Sürücü harfinden sonra \\ gelmeli: {text}. Örnek: {drive}\\{rest}",
                text=text,
                drive=drive,
                rest=rest,
            )
        )
    return drive, rest or "\\"


def _check_segment(segment: str, text: str) -> None:
    if segment in (".", ".."):
        return
    if ":" in segment:
        raise ToolError(t("Dosya adında ':' olamaz (gizli veri akışı): {text}", text=text))
    if bad := _INVALID_CHARS.search(segment):
        raise ToolError(t("Dosya adında şu karakter olamaz: {bad!r} ({text})", bad=bad[0], text=text))
    if segment.endswith((".", " ")):
        raise ToolError(t("Dosya adı nokta ya da boşlukla bitemez: '{segment}'", segment=segment))
    if segment.split(".")[0].rstrip().upper() in _DEVICE_NAMES:
        raise ToolError(
            t("'{segment}' Windows'ta ayrılmış bir aygıt adı. Başka bir ad kullan.", segment=segment)
        )


def _anchor(drive: str, rest: str, segments: list[str], cwd: Path, spoken: bool) -> Path:
    if drive:
        return _localized_home_child(Path(f"{drive}\\", *segments), spoken)
    if rest.startswith("\\"):
        return Path(cwd.absolute().drive + "\\", *segments)
    here = cwd.absolute().joinpath(*segments)
    folder = alias_folder(segments[0], spoken=spoken) if segments else None
    if folder is None:
        return here
    there = folder.joinpath(*segments[1:])
    if alias_folder(segments[0], spoken=False) is None:
        # "images/logo.png": Fransızcada Resimler de olabilir, projenin kendi klasörü de.
        is_own = os.path.exists(cwd.absolute() / segments[0]) and not os.path.exists(there)
        if is_own or os.path.exists(here):
            return here
    return _localized_home_child(there, spoken)


def _localized_home_child(path: Path, spoken: bool) -> Path:
    r"""``C:\Users\Ali\Masaüstü`` diskte yoktur; Gezgin öyle gösterdiği için sık yazılır."""
    home = Path.home()
    if not path.is_relative_to(home):
        return path
    child, *tail = path.relative_to(home).parts or ("",)
    folder = alias_folder(child, spoken=spoken)
    if folder is None or folder == home or (home / child).exists():
        return path
    return folder.joinpath(*tail)


def _real_path(path: Path, text: str) -> Path:
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ToolError(t("Yol çözülemedi: {text} ({exc})", text=text, exc=exc)) from exc
    if str(resolved).startswith("\\\\?\\"):
        raise ToolError(t("Yol çok uzun ya da desteklenmiyor: {text}", text=text))
    return resolved
