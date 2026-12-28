"""Kullanıcıya gösterilecek metinler: temizleme ve izin sorusunun içeriği. Çizmek arayüzün işidir."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

import httpx

from doti.core.events import ApprovalRequest
from doti.core.language import decimal, later, t
from doti.core.messages import Message
from doti.core.permissions import shown_target
from doti.core.prompt import without_own_notes
from doti.tools.base import ActionKind

# Model ya da bir dosya, ekrana sahte onay penceresi çizebilecek terminal kodları yazamasın.
_CONTROL = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")

# Harf ya da işaret sayılan ama ekranda görünmeyen karakterler. U+FE0F emojilerin parçasıdır, orada kalır.
_BLANK = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\U000e0100-\U000e01ef]"
    "|(?<=[\x00-\x7f\\w\ufe0f])(?<!\u2139)\ufe0f(?!\u20e3)"  # ℹ harf sayılır ama emojidir
)
_HIDDEN = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
_MAX_MARKS = 2  # bir harfe binen işaret; fazlası üst satırları karalayıp okunmaz yapabilir

_SITE = re.compile(r"""https?:[/\\]{2}[^\s"'`<>|;/\\?#]+""", re.IGNORECASE)

FINISH_NOTES = {
    "adım_sınırı": later("Adım sınırına ulaşıldı. Devam etmek için “devam et” yaz."),
    "döngü": later("Model aynı yerde döndüğü için durduruldu."),
    "bütçe": later("Bulut token sınırında duruldu."),
}
BYPASS_WARNING = later(
    "Bu modda dosya silme ve komut çalıştırma dahil işler sorulmadan yapılır; yalnızca çok "
    "riskli ya da isteğinde görünmeyen birkaç durumda sorulur. "
    "Küçük modeller hata yapabilir. Reddetme kuralların geçerli kalır ama bir komut, "
    "yasakladığın dosyaya başka bir yazımla yine de ulaşabilir."
)


def clean(text: str) -> str:
    return _BIDI.sub("", _CONTROL.sub("", text.replace("\r\n", "\n")))


def visible(text: str) -> str:
    """Onay penceresi için: hiçbir karakter silinmez, görünmeyen ve yazıyı örtenler ``\\x1b`` gibi yazılır.

    ``clean`` burada kullanılamaz; sildiği parça yine de çalışırdı.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "␍\n")
    blanks = {match.start() for match in _BLANK.finditer(lines)}
    shown, marks = [], 0
    for i, c in enumerate(lines):
        category = unicodedata.category(c)
        marks = marks + 1 if category in ("Mn", "Me") else 0
        if c not in "\n\t" and (category in _HIDDEN or i in blanks or marks > _MAX_MARKS):
            c = c.encode("unicode_escape", "surrogatepass").decode("ascii")
        shown.append(c)
    return "".join(shown)


def real_host(target: str) -> str:
    """Site adında başka alfabeden, benzer görünen harf olabilir; o zaman gerçekte bağlanılacak ad."""
    if not re.match("https?://", target, re.IGNORECASE):
        return ""
    try:
        host = httpx.URL(target).raw_host.decode("ascii")
    except (httpx.InvalidURL, UnicodeError):
        return ""
    return host if "xn--" in host else ""


def _real_hosts(text: str) -> list[str]:
    """Komutun içinde geçenler de sayılır: indirilen dosya çalıştırılabilir."""
    sites = (match.replace("\\", "/").rstrip(".,)]}") for match in _SITE.findall(text))
    return [host for site in sites if (host := real_host(site))]


def spoken(message: Message) -> str:
    """Mesajın kullanıcıya gösterilecek metni; Doti'nin modele eklediği notlar çıkarılır."""
    if message.is_note:
        return ""
    text = message.text
    if message.role == "user":
        text = without_own_notes(text)
    return clean(text).strip()


def token_question(used_tokens: int, limit: int) -> str:
    return t(
        "Bu oturumda buluta {used} token gitti (sınır {limit}).",
        used=decimal(f"{used_tokens:,}"),
        limit=decimal(f"{limit:,}"),
    )


@dataclass(frozen=True, slots=True)
class Card:
    """Tek bir işin izin kutusu. Taşıma gibi işler birkaç etki bildirir; hepsi aynı kutudadır.

    Bütün metinler ``visible`` ile yazılmıştır, olduğu gibi gösterilir.
    """

    kinds: list[str]  # "Yaz", "Sil", ...
    summary: str
    targets: list[str]
    beside: list[str]  # hedefin yanında yazanlar
    folder: str  # komutun çalışacağı klasör
    hosts: list[str]  # benzer görünen harfli sitelerin gerçek adı
    details: list[str]  # yazılacak içerik ya da fark


def cards(request: ApprovalRequest) -> list[Card]:
    found = []
    for summary in dict.fromkeys(a.summary for a in request.actions):
        actions = [a for a in request.actions if a.summary == summary]
        folder = next((a.cwd for a in actions if a.kind is ActionKind.COMMAND and a.cwd), None)
        told = "\n".join(a.detail for a in actions if a.kind is ActionKind.MEMORY)  # "Şimdiki not: …"
        aims = [a for a in actions if a.kind is not ActionKind.MEMORY or a.detail or a.target not in told]
        found.append(
            Card(
                kinds=list(dict.fromkeys(t(a.kind) for a in actions)),
                summary=visible(summary),
                targets=list(dict.fromkeys(visible(shown_target(a.kind, a.target)) for a in aims)),
                beside=[visible(text) for text in dict.fromkeys(a.beside for a in actions if a.beside)],
                folder=visible(str(folder)) if folder else "",
                hosts=list(dict.fromkeys(host for a in actions for host in _real_hosts(a.target))),
                details=[visible(a.detail) for a in actions if a.detail and a.kind is not ActionKind.COMMAND],
            )
        )
    return found


def warnings(request: ApprovalRequest) -> list[str]:
    found = [clean(request.reason)] if request.reason else []
    if request.foreign:
        found.append(
            t(
                "Dikkat: «{foreign}» senin mesajlarında yok, okunan bir metinde geçiyor.",
                foreign=visible(request.foreign),
            )
        )
    elif request.unasked:
        found.append(t("Dikkat: bu iş isteğinde görünmüyor, model yine de yapmak istiyor."))
    return found
