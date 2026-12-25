"""Web sayfasında neyin doldurulmayacağı, hangi düğmenin her seferinde sorulacağı.

Adları site yazar; liste her durumu yakalayamaz. Asıl koruma izin sorusudur.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import PurePath
from urllib.parse import unquote, unquote_plus, urlsplit

from neurox.core.links import site_of
from neurox.core.paths import fold
from neurox.desktop.rules import button_risk, is_card, refuse_typed, secret_name
from neurox.tools.base import ToolError

_SECRET_HINT = re.compile(r"\b(cc-|current-password|new-password|one-time-code)")
# "Kodu girin" doğrulama kodudur; alanın başka bir adı hangi kod olduğunu söylüyorsa değildir.
_BARE_CODE = re.compile(r"^(?:lutfen )?kodu? gir(?:in|iniz)?$|^enter (?:the )?code$")
_OTHER_CODE = re.compile(
    r"\b(?:indirim|kupon|promo|kampanya|hediye|davet|referans|posta|urun|okul|sinif|ders|bayi|coupon|discount"
    r"|voucher|gift|invit|referral|postal|zip|product)"
)
# Kutunun ve kartın yazısında bir iş değil, bir özellik: "Kapıda ödeme", "Ücretsiz gönderim"
_OFFER = re.compile(
    r"\b(?:kapida|online|on|otelde|tesiste|magazada|nakit|temassiz|taksitli"
    r"|(?:kredi|banka|yemek) kart\w*(?: ile)?) odeme(?:ler|li)?\b(?! (?:yap|et|tamamla|basla|onayla)\w*)"
    r"|\b(?:ucretsiz|hizli|ayni gun) gonder(?:i|im)\b"
)
_CARD_FIELD = re.compile(
    r"kart ?(numara|no\b)|kredi kart|banka kart|(card|\bcc) ?(number|num\b|no\b)|\bcv[vc]2?\b|son kullanma"
)
_QUERY = re.compile(r"(?<=[?&;#])([^=&;#]+)=([^&;#]+)")
_SECRET_QUERY = re.compile(r"\b(token|secret|api ?key)\b")
_JOINED = re.compile(r"(?<=[a-z])(?=[A-Z])|[_-]+")  # card_number, cardCvv
# Onay kutusunun, düğmenin ya da kısa bir satırın başında; bunu anlatan bir haberde değil.
_HUMAN_CHECK = re.compile(
    r"(?:«|^[\s\d#*.-]*)(?:(?:ben )?robot degilim|i.?m not a robot|insan oldugunuzu|insan dogrulamasi"
    r"|verify (?:that )?you are (?:a )?human).{0,60}$"
)
_CHECK_SITES = re.compile(
    r"(^|\.)(hcaptcha\.com|recaptcha\.net|arkoselabs\.com|funcaptcha\.com|challenges\.cloudflare\.com)$"
)
_YES = {"evet", "true", "1", "isaretle", "isaretli", "sec", "secili", "ac", "acik", "on", "yes", "x", "+"}
_NO = {"hayir", "false", "0", "isaretleme", "isaretsiz", "kaldir", "kapat", "kapali", "off", "no", "", "-"}
_MONTHS = (
    "ocak subat mart nisan mayis haziran temmuz agustos eylul ekim kasim aralik".split()  # noqa: SIM905
)


@dataclass(frozen=True, slots=True)
class Details:
    """Dokunulmadan hemen önce öğeden okunanlar; sayfanın anlık listesinde bulunmayan bilgiler."""

    tag: str = ""
    type: str = ""
    autocomplete: str = ""
    names: tuple[str, ...] = ()  # name, id, placeholder, etiket
    href: str = ""
    acts: bool = False  # bağlantı sayfa açmıyor, sitede bir iş yapıyor
    downloads: bool = False  # bağlantıda download yazıyor
    at: str = ""  # öğenin bulunduğu belgenin adresi; çerçevede sayfanınkinden başkadır
    editable: bool = False  # zengin metin kutusu
    written: str = ""  # onun içeriği
    readonly: bool = False
    secret: bool = False  # parola alanıydı, "göster" düğmesi yazı alanına çevirdi
    pays: bool = False  # sayfada kart alanı var
    buttons: tuple[str, ...] = ()  # formun gönderme düğmeleri
    sends_to: str = ""  # formun gönderildiği adres


def is_secret(details: Details, label: str = "") -> bool:
    """Parola, doğrulama kodu ya da kart alanı mı?"""
    if details.secret or details.type == "password" or _SECRET_HINT.search(details.autocomplete.lower()):
        return True
    names = () if details.type in ("email", "search") else details.names  # name="password_reset_email"
    said = [fold(name) for name in (label, *map(_split, names))]
    if any(map(_OTHER_CODE.search, said)):
        said = [name for name in said if not _BARE_CODE.search(name)]
    return any(map(secret_name, said))


def asks_for_card(details: Details, label: str) -> bool:
    names = (label, *map(_split, details.names))
    return "cc-" in details.autocomplete.lower() or any(_CARD_FIELD.search(fold(name)) for name in names)


def shown_address(url: str, secrets: Collection[str] = ()) -> str:
    """Adresin modele gösterilen hâli. GET ile gönderilen formda yazılan parola adreste açıkça durur."""

    def hide(match: re.Match[str]) -> str:
        name, value = map(unquote_plus, match.groups())
        by_name = secret_name(_split(name)) or _SECRET_QUERY.search(fold(_split(name)))
        return f"{match[1]}=•••" if by_name or value in secrets or is_card(value) else match[0]

    return _QUERY.sub(hide, url)


def _split(name: str) -> str:
    return _JOINED.sub(" ", name)


def refuse_value(value: str, details: Details, label: str) -> None:
    refuse_typed(value, "parola" if is_secret(details, label) else "", strange=True)


def risk_of(name: str, details: Details) -> tuple[str, bool]:
    """(neden, ağır mı). Kart alanı olan sayfada "Devam" düğmesi de ödeme başlatabilir."""
    reason, grave = button_risk(name)
    if details.pays and not grave and (details.acts or not details.href):
        return "Bu sayfada kart bilgisi alanı var; düğme ödeme başlatabilir.", True
    return reason, grave


def without_offers(text: str) -> str:
    return _OFFER.sub("", fold(text))


def is_human_check(details: Details, name: str) -> bool:
    is_check = _CHECK_SITES.search(site_of(details.at)) or "/recaptcha/" in details.at
    return bool(is_check) or asks_for_human([name])


def asks_for_human(rows: Iterable[str]) -> bool:
    return any(_HUMAN_CHECK.search(fold(row)) for row in rows)


def file_name(text: str) -> str:
    """Sitenin verdiği addan Windows'ta kullanılabilecek, neyse o görünen bir dosya adı."""
    name = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    name = " ".join(re.sub(r'[<>:"/\\|?*]', "_", name).split()).strip(". ")
    path = PurePath(name)
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)", name.partition(".")[0].strip()):
        path = PurePath(f"_{name}")
    return path.stem[: 120 - len(path.suffix[:20])] + path.suffix[:20]


def name_in(address: str) -> str:
    """Adresin sonunda yazan dosya adı; uzantısı yoksa ad sayılmaz (``/indir?id=5``)."""
    name = file_name(unquote(urlsplit(address).path.rpartition("/")[2]))
    return name if PurePath(name).suffix else ""


def as_switch(value: str) -> bool:
    word = fold(value.strip())
    if word in _YES:
        return True
    if word in _NO:
        return False
    raise ToolError("Onay kutusu için deger evet ya da hayır olmalı.")


def choose(options: Iterable[str], wanted: str) -> int:
    """Açılır listede istenen seçeneğin sırası. Küçük model adı eksik ya da işaretsiz yazabiliyor."""
    names = [" ".join(fold(option).split()) for option in options]
    want = " ".join(fold(wanted).split())
    for fits in (want.__eq__, lambda name: name.startswith(want), lambda name: want in name):
        found = [index for index, name in enumerate(names) if want and fits(name)]
        if len(found) == 1:
            return found[0]
    problem = "birden çok seçeneğe uyuyor" if len(found) > 1 else "seçenekler arasında yok"
    raise ToolError(f"«{wanted}» {problem}. Seçeneğin adını listede yazdığı gibi ver.")


def fit(value: str, kind: str) -> str:
    """Değerin, alanın türünün istediği yazılışı: tarih alanı yalnızca 2026-12-24 biçimini alır."""
    text = value.strip()
    if kind in ("number", "range"):
        number = text.replace(" ", "")
        if "," in number:
            number = number.replace(".", "").replace(",", ".")
        if not re.fullmatch(r"-?\d+(\.\d+)?", number):
            raise ToolError("Bu alana yalnızca sayı yazılır, ör. 12.5")
        return number
    if kind == "date":
        return _as_date(text)
    if kind == "datetime-local":
        day, _, hour = re.sub(r"(?<=\d)T(?=\d)", " ", text).rpartition(" ")
        return f"{_as_date(day)}T{_as_time(hour)}"
    if kind == "time":
        return _as_time(text)
    if kind == "month" and not re.fullmatch(r"\d{4}-\d\d", text):
        raise ToolError("Bu alana ay yazılır, ör. 2026-12")
    if kind == "week" and not re.fullmatch(r"\d{4}-W\d\d", text):
        raise ToolError("Bu alana hafta yazılır, ör. 2026-W52")
    return value


def _as_time(text: str) -> str:
    if not (match := re.fullmatch(r"(\d{1,2})[:.](\d\d)", text)):
        raise ToolError("Bu alana saat yazılır, ör. 14:30")
    return f"{int(match[1]):02}:{match[2]}"


def _as_date(text: str) -> str:
    numbers = [int(part) for part in re.findall(r"\d+", text)]
    month = next((i for i, name in enumerate(_MONTHS, 1) if name in fold(text)), 0)
    if month and len(numbers) == 2:
        day, year = numbers
    elif len(numbers) == 3:
        is_iso = numbers[0] > 31
        year, month, day = numbers if is_iso else numbers[::-1]
    else:
        raise ToolError("Bu alana tarih yazılır, ör. 2026-12-24")
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        raise ToolError("Böyle bir tarih yok. Tarihi 2026-12-24 gibi yaz.") from None
