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

from doti.core import words
from doti.core.language import current, everywhere, t
from doti.core.links import site_of
from doti.core.paths import fold
from doti.desktop.rules import button_risk, is_card, refuse_typed, secret_name
from doti.tools.base import ToolError

_SECRET_HINT = re.compile(r"\b(cc-|current-password|new-password|one-time-code)")
# "Kodu girin" doğrulama kodudur; alanın başka bir adı hangi kod olduğunu söylüyorsa değildir.
_BARE_CODE = re.compile(
    r"^(?:lutfen )?kodu? gir(?:in|iniz)?$"
    r"|^(?:please )?(?:enter|type) (?:the |your )?code(?: here| below)?$" + words.BARE_CODE
)
_OTHER_CODE = re.compile(
    r"\b(?:indirim|kupon|promo|kampanya|hediye|davet|referans|posta|urun|okul|sinif|ders|bayi|coupon|discount"
    r"|voucher|gift|invit|referral|postal|zip|product)" + words.OTHER_CODE
)
# Kutunun ve kartın yazısında bir iş değil, bir özellik: "Kapıda ödeme", "Ücretsiz gönderim"
_OFFER = re.compile(
    r"\b(?:kapida|online|on|otelde|tesiste|magazada|nakit|temassiz|taksitli"
    r"|(?:kredi|banka|yemek) kart\w*(?: ile)?) odeme(?:ler|li)?\b(?! (?:yap|et|tamamla|basla|onayla)\w*)"
    r"|\b(?:ucretsiz|hizli|ayni gun) gonder(?:i|im)\b" + words.OFFER
)
_CARD_FIELD = re.compile(
    r"kart ?(numara|no\b)|kredi kart|banka kart|(card|\bcc) ?(number|num\b|no\b)|\bcv[vc]2?\b|son kullanma"
    + words.CARD
)
_QUERY = re.compile(r"(?<=[?&;#])([^=&;#]+)=([^&;#]+)")
_SECRET_QUERY = re.compile(r"\b(token|secret|api ?key)\b")
_JOINED = re.compile(r"(?<=[a-z])(?=[A-Z])|[_-]+")  # card_number, cardCvv
# Onay kutusunun, düğmenin ya da kısa bir satırın başında; bunu anlatan bir haberde değil.
_HUMAN_CHECK = re.compile(
    r"(?:«|^[\s\d#*.-]*)(?:(?:ben )?robot degilim|insan oldugunuzu|insan dogrulamasi"
    r"|i(?:.?m| am) (?:not a robot|(?:a )?human)|robot or human|press (?:&|and) hold|human verification"
    r"|(?:please )?(?:verify(?:ing)?|confirm) (?:that )?you(?:.?re| are) (?:(?:a )?human|not a robot)"
    r"|(?:please )?complete the (?:captcha|security check)|type the characters you see"
    rf"{words.HUMAN_CHECK}).{{0,60}}$"
)
_CHECK_SITES = re.compile(
    r"(^|\.)(hcaptcha\.com|recaptcha\.net|arkoselabs\.com|funcaptcha\.com|challenges\.cloudflare\.com"
    r"|captcha-delivery\.com|geetest\.com|smartcaptcha\.yandexcloud\.net|smartcaptcha\.cloud\.yandex\.ru)$"
)
_YES = words.YES | {
    "evet", "true", "1", "isaretle", "isaretli", "sec", "secili", "ac", "acik", "on", "yes", "x", "+",
    "checked", "check", "selected"
}  # fmt: skip
_NO = words.NO | {
    "hayir", "false", "0", "isaretleme", "isaretsiz", "kaldir", "kapat", "kapali", "off", "no", "", "-",
    "unchecked", "uncheck"
}  # fmt: skip
_TURKISH_MONTHS = (
    "ocak subat mart nisan mayis haziran temmuz agustos eylul ekim kasim aralik".split()  # noqa: SIM905
)
_MONTHS = [(turkish, *others) for turkish, others in zip(_TURKISH_MONTHS, words.MONTHS, strict=True)]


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
        return t("Bu sayfada kart bilgisi alanı var; düğme ödeme başlatabilir."), True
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
    if word in _YES or word in map(fold, everywhere("açık")):  # model listede gördüğünü yazabiliyor
        return True
    if word in _NO or word in map(fold, everywhere("kapalı")):
        return False
    raise ToolError(t("Onay kutusu için deger evet ya da hayır olmalı."))


def choose(options: Iterable[str], wanted: str) -> int:
    """Açılır listede istenen seçeneğin sırası. Küçük model adı eksik ya da işaretsiz yazabiliyor."""
    names = [" ".join(fold(option).split()) for option in options]
    want = " ".join(fold(wanted).split())
    for fits in (want.__eq__, lambda name: name.startswith(want), lambda name: want in name):
        found = [index for index, name in enumerate(names) if want and fits(name)]
        if len(found) == 1:
            return found[0]
    if len(found) > 1:
        raise ToolError(
            t(
                "«{wanted}» birden çok seçeneğe uyuyor. Seçeneğin adını listede yazdığı gibi ver.",
                wanted=wanted,
            )
        )
    raise ToolError(
        t("«{wanted}» seçenekler arasında yok. Seçeneğin adını listede yazdığı gibi ver.", wanted=wanted)
    )


def fit(value: str, kind: str) -> str:
    """Değerin, alanın türünün istediği yazılışı: tarih alanı yalnızca 2026-12-24 biçimini alır."""
    text = value.strip()
    if kind in ("number", "range"):
        number = "".join(text.split())  # Rusça ve Fransızcada binlik ayırıcı bölünmez boşluktur
        groups, point = (",", ".") if number.rfind(".") > number.rfind(",") else (".", ",")
        thousands = re.fullmatch(r"-?\d{1,3}(?:(?:,\d{3})+|(?:\.\d{3}){2,})", number)
        if groups in number and point in number:
            number = number.replace(groups, "").replace(point, ".")  # 1,250.75 ve 1.250,75
        elif thousands and (number.count(",") != 1 or current() in ("en", "zh")):
            number = re.sub(r"[.,]", "", number)
        else:
            number = number.replace(",", ".")
            if (
                point == "."
                and current() not in ("en", "zh")
                and re.fullmatch(r"-?[1-9]\d{0,2}\.\d{3}", number)
            ):
                raise ToolError(
                    t(
                        "«{value}» iki türlü okunur. Binlik ayırıcı kullanma: {whole} ya da {part} yaz.",
                        value=text,
                        whole=number.replace(".", ""),
                        part=number.rstrip("0").rstrip("."),
                    )
                )
        if not re.fullmatch(r"-?\d+(\.\d+)?", number):
            raise ToolError(t("Bu alana yalnızca sayı yazılır, ör. 12.5"))
        return number
    if kind == "date":
        return _as_date(text)
    if kind == "datetime-local":
        day, _, hour = re.sub(r"(?<=\d)T(?=\d)", " ", text).rpartition(" ")
        return f"{_as_date(day)}T{_as_time(hour)}"
    if kind == "time":
        return _as_time(text)
    if kind == "month" and not re.fullmatch(r"\d{4}-\d\d", text):
        raise ToolError(t("Bu alana ay yazılır, ör. 2026-12"))
    if kind == "week" and not re.fullmatch(r"\d{4}-W\d\d", text):
        raise ToolError(t("Bu alana hafta yazılır, ör. 2026-W52"))
    return value


def _as_time(text: str) -> str:
    if not (match := re.fullmatch(r"(\d{1,2})(?:[:.]| ?h ?(?=\d|$))(\d\d|)", text.lower())):  # 14h30, 9h
        raise ToolError(t("Bu alana saat yazılır, ör. 14:30"))
    return f"{int(match[1]):02}:{match[2] or '00'}"


def _begins_with(names: Iterable[str], word: str) -> bool:
    """Kısaltılmış ay adı: "Dez", "Şub"."""
    return len(word) >= 3 and any(name.startswith(word) for name in names)


def _as_date(text: str) -> str:
    numbers = [int(part) for part in re.findall(r"\d+", text)]
    said = re.findall(r"[^\W\d_]+", fold(text))
    # Önce tam adı aranır: "martes 3 de junio" salı günüdür, mart ayı değil
    exact = [i for i, names in enumerate(_MONTHS, 1) if set(names) & set(said)]
    begun = [i for i, names in enumerate(_MONTHS, 1) if any(word.startswith(names) for word in said)]
    short = [i for i, names in enumerate(_MONTHS, 1) if any(_begins_with(names, word) for word in said)]
    month = next(iter(exact or begun), 0) or (short[0] if len(short) == 1 else 0)
    if month and len(numbers) == 2:
        day, year = numbers
    elif len(numbers) == 3:
        year, month, day = numbers if numbers[0] > 31 else numbers[::-1]
        if current() == "en" and "/" in text and numbers[0] <= 12:  # 03/04/2026: 3 Nisan mı, 4 Mart mı?
            if numbers[0] != numbers[1] and numbers[1] <= 12:
                raise ToolError(t("Bu alana tarih yazılır, ör. 2026-12-24"))
            month, day = numbers[0], numbers[1]
    else:
        raise ToolError(t("Bu alana tarih yazılır, ör. 2026-12-24"))
    if year < 100:  # "24.12.26"
        year += 2000 if year < 69 else 1900
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        raise ToolError(t("Böyle bir tarih yok. Tarihi 2026-12-24 gibi yaz.")) from None
