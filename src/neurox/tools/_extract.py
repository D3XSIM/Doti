"""Sayfadan ve PDF'ten okunabilir metin çıkarma, uzun metinde aranan yerleri bulma."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import io
import math
import re
import threading
import time
import warnings
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from urllib.parse import urljoin

from lxml import html as lxml_html

from neurox.core.paths import fold
from neurox.tools.base import ToolError

MAX_PDF_PAGES = 300
MAX_PDF_SECONDS = 20.0
_DEADLINE = 40.0
_THIN = 600  # ayıklanan metin bundan kısaysa sayfanın bütün yazısına da bakılır
_BLOCK_CHARS = 700
_STEM = 5  # "fiyatları" ile "fiyatı" aynı köke insin

_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)
_HEADER_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]+)""", re.IGNORECASE)
_NOISE = (
    "script style noscript template svg canvas iframe form button select nav footer header aside "  # noqa: SIM905
    "dialog".split()
)
_BLOCKS = (
    "p div li ul ol dl dt dd h1 h2 h3 h4 h5 h6 br hr tr table section article main blockquote pre "  # noqa: SIM905
    "figcaption caption address details summary".split()
)
FILLER_WORDS = frozenset(  # aramada ayırt edici olmayan sözcükler
    """bir ile icin gibi daha cok hangi nedir nasil neden niye kac kactir kadar nerede neresi kimdir zaman
    olan olarak veya ama mi mu the and for with from that this what which who when where how are was does
    bugun guncel son yeni today latest current""".split()  # noqa: SIM905
)  # fmt: skip


# trafilatura yazıdaki herhangi bir tarihi de seçebiliyor; yalnızca sayfanın bildirdiğine güvenilir.
_DATES = [
    re.compile(
        rf"""(?:"{name}"\s*:\s*"|(?:{meta}|{name})["'][^>]{{0,200}}?(?:content|datetime)=["'])(\d{{4}}-\d\d-\d\d)"""
    )
    for name, meta in (
        ("dateModified", "article:modified_time|og:updated_time"),
        ("datePublished", "article:published_time"),
    )
]
_PRICE = re.compile(r"\d\s*(?:tl|try|₺|usd|eur|\$|€|£)(?!\w)|[$€£₺]\s*\d", re.IGNORECASE)
_ASKS_PRICE = re.compile(r"\b(?:fiyat|ucret|kac (?:para|tl|lira)|ne kadar|kuru?\b|price|cost)")
_A_PRICE = "₺"  # aranan sözcükler arasında "herhangi bir fiyat"


@dataclass(frozen=True, slots=True)
class Page:
    text: str  # sayfanın asıl yazısı
    everything: str = ""  # menüler dışında bütün yazı; fiyat listesi gibi asıl yazı sayılmayanlar da
    title: str = ""
    date: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # (yazısı, tam adresi)
    cut: bool = False  # çok büyük olduğu için sonu indirilmedi


async def in_time[**P, T](func: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Ayrı iş parçacığında çalıştırır. Bozuk ya da kötü niyetli belge okuyucuyu kilitlerse beklenmez.

    ``asyncio.to_thread`` burada yetmez: takılan iş parçacığı programın kapanmasını da engellerdi.
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()

    def finish(result: T | None, error: BaseException | None) -> None:
        if not future.done():
            future.set_exception(error) if error else future.set_result(result)  # type: ignore[arg-type]

    def work() -> None:
        result, error = None, None
        try:
            result = func(*args, **kwargs)
        except BaseException as problem:
            error = problem
        with contextlib.suppress(RuntimeError):  # program bu arada kapandı
            loop.call_soon_threadsafe(finish, result, error)

    threading.Thread(target=work, daemon=True).start()
    try:
        async with asyncio.timeout(_DEADLINE):
            return await future
    except TimeoutError:
        raise ToolError("Okuma çok uzun sürdü, bırakıldı. Belge bozuk olabilir.") from None


def decode(data: bytes, content_type: str = "") -> str:
    """Sırayla: BOM, sunucunun ve sayfanın bildirdiği kodlama, UTF-8, Türkçe Windows."""
    for bom, codec in ((codecs.BOM_UTF8, "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(codec, errors="replace")
    named = [m[1] for m in [_HEADER_CHARSET.search(content_type)] if m]
    named += [m[1].decode("ascii", "ignore") for m in [_META_CHARSET.search(data[:4096])] if m]
    for name in named:
        try:
            # Tarayıcılar gibi: "iso-8859-9" yazan sayfa gerçekte Windows kodlamasıdır.
            codec = {"iso8859-9": "cp1254", "iso8859-1": "cp1252"}.get(codecs.lookup(name).name, name)
            return data.decode(codec, errors="replace")
        except (LookupError, ValueError):
            continue
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1254", errors="replace")


# --- HTML -----------------------------------------------------------------------------------


def read_html(source: str, url: str) -> Page:
    source = re.sub(r"^\s*<\?xml[^>]*\?>", "", source).replace("\0", "")
    try:
        tree = lxml_html.document_fromstring(source, parser=lxml_html.HTMLParser(encoding=None))
    except (ValueError, lxml_html.etree.ParserError):
        return Page("")
    title = _first(tree, "//title//text()") or _first(tree, "//meta[@property='og:title']/@content")
    links = _links(tree, url)
    date = next((m[1] for m in (pattern.search(source) for pattern in _DATES) if m), "")
    text, everything = _article(source, url), _all_text(tree)
    if len(text) < _THIN and len(everything) > 2 * len(text):  # ana sayfa, liste
        text = everything
    return Page(text, everything, title, date, links)


def _article(source: str, url: str) -> str:
    with warnings.catch_warnings():  # isteğe bağlı bir paketin eksikliğini ekrana yazıyor
        warnings.simplefilter("ignore")
        from trafilatura import bare_extraction
    found = bare_extraction(
        source,
        url=url,
        favor_recall=True,
        include_comments=False,
        include_formatting=True,
    )
    return _tidy(found.text or "") if found else ""


def _all_text(tree: lxml_html.HtmlElement) -> str:
    """Gezinme ve form dışındaki bütün yazı. ``tree`` değişir."""
    for node in tree.xpath("|".join(f"//{tag}" for tag in _NOISE) + "|//*[@aria-hidden='true']"):
        if node.getparent() is not None:
            node.drop_tree()
    for node in tree.iter(*_BLOCKS):
        node.tail = "\n" + (node.tail or "")
        node.text = "\n" + (node.text or "")
    for node in tree.iter("td", "th"):
        node.tail = " " + (node.tail or "")
    return _tidy(tree.text_content())


def _links(tree: lxml_html.HtmlElement, url: str) -> list[tuple[str, str]]:
    base = urljoin(url, _first(tree, "//base/@href"))
    found: dict[str, str] = {}
    for node in tree.xpath("//a[@href]"):
        try:
            address = urljoin(base, node.get("href").strip())
        except ValueError:  # "http://[bozuk"
            continue
        if address.startswith(("http://", "https://")):
            text = " ".join(node.text_content().split())
            if len(text) > len(found.get(address, "")) or address not in found:
                found[address] = text
    return [(text, address) for address, text in found.items()]


def _first(tree: lxml_html.HtmlElement, path: str) -> str:
    return next((" ".join(str(v).split()) for v in tree.xpath(path) if str(v).strip()), "")


def _tidy(text: str) -> str:
    text = re.sub(r"[^\S\n]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" *\n *", "\n", text)).strip()


# --- PDF ------------------------------------------------------------------------------------


def read_pdf(data: bytes) -> Page:
    from pypdf import PdfReader

    start = time.monotonic()
    parts = []
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ToolError("PDF parolayla korunuyor, okunamaz.")
        total = len(reader.pages)
        for number, page in enumerate(reader.pages[:MAX_PDF_PAGES], 1):
            if time.monotonic() - start > MAX_PDF_SECONDS:
                break
            if text := _tidy(page.extract_text()):
                parts.append(f"[Sayfa {number}]\n{text}")
            read = number
        title = str((reader.metadata.title if reader.metadata else "") or "").strip()
    except ToolError:
        raise
    except Exception as error:  # bozuk dosyada pypdf her türden hata atabiliyor
        raise ToolError(f"PDF açılamadı, dosya bozuk olabilir ({type(error).__name__}).") from None
    if not parts:
        raise ToolError(
            "PDF'te yazı yok, taranmış görüntü olabilir. uygulama_ac ile kullanıcıya gösterebilirsin."
        )
    if read < total:
        parts.append(f"… (PDF {total} sayfa, ilk {read} sayfası okundu)")
    return Page("\n\n".join(parts), title=title)


# --- aranan yerler --------------------------------------------------------------------------


def search_terms(query: str) -> list[str]:
    words = re.findall(r"\w+", fold(query))
    kept = [w for w in words if (len(w) > 2 or w.isdigit()) and w not in FILLER_WORDS]
    return list(dict.fromkeys(w if w.isdigit() else w[:_STEM] for w in kept or words))


def mentions(text: str, terms: Sequence[str]) -> set[str]:
    words = set(re.findall(r"\w+", fold(text)))
    found = {t for t in terms if t in words or (not t.isdigit() and any(w.startswith(t) for w in words))}
    return found | {_A_PRICE} if _A_PRICE in terms and _PRICE.search(text) else found


def passages(text: str, query: str, room: int) -> str:
    """Aranan sözcüklerin en yoğun geçtiği bölümler, metindeki sırasıyla. Hiç geçmiyorsa boş."""
    terms = search_terms(query) + ([_A_PRICE] if _ASKS_PRICE.search(fold(query)) else [])
    blocks = _split(text)
    found = [mentions(block, terms) for block in blocks]
    spread = Counter(term for terms_here in found for term in terms_here)
    # Her yerde geçen sözcük (sayfanın konusu) az, seyrek geçen (asıl soru) çok sayılır.
    worth = {t: math.log(1 + len(blocks) / n) for t, n in spread.items()}
    ranked = sorted(range(len(blocks)), key=lambda i: (-sum(worth[t] for t in found[i]), i))
    chosen: list[int] = []
    for index in ranked:
        if found[index] and (not chosen or room >= len(blocks[index])):
            chosen.append(index)
            room -= len(blocks[index])
    lines = []
    for before, index in zip([-1, *sorted(chosen)], sorted(chosen), strict=False):
        lines += (["[…]"] if index != before + 1 else []) + [blocks[index]]
    return "\n".join(lines)


def _split(text: str) -> list[str]:
    """Satırları bölmeden yaklaşık eşit parçalar. Başlık, altındaki yazıyla kalır."""
    blocks, block = [], ""
    for line in text.split("\n"):
        heading = line.startswith("#")
        if block.strip() and (len(block) + len(line) > _BLOCK_CHARS or (heading and len(block) > 200)):
            blocks.append(block.strip("\n"))
            block = ""
        block += line + "\n"
    return [*blocks, block.strip("\n")] if block.strip() else blocks
