"""Sayfadan ve PDF'ten okunabilir metin çıkarma, uzun metinde aranan yerleri bulma."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import io
import json
import math
import re
import threading
import time
import warnings
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import quote, urljoin

from lxml import etree
from lxml import html as lxml_html

from neurox.core.paths import fold
from neurox.tools.base import ToolError

MAX_PDF_PAGES = 300
MAX_PDF_SECONDS = 20.0
_DEADLINE = 40.0
_THIN = 600  # ayıklanan metin bundan kısaysa sayfanın bütün yazısına da bakılır
_MAX_ELEMENTS = 50_000  # trafilatura'nın süresi öğe sayısının karesiyle artıyor
_BLOCK_CHARS = 700
_STEM = 5  # "fiyatları" ile "fiyatı" aynı köke insin

_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)
_HEADER_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]+)""", re.IGNORECASE)
# form sayılmaz: ASP.NET ile yapılmış kurum sitelerinde bütün sayfa tek bir formun içindedir.
_NOISE = frozenset(
    "head script style noscript template svg canvas iframe button select textarea nav footer aside "  # noqa: SIM905
    "dialog".split()
)
_BLOCKS = frozenset(
    "p div li ul ol dl dt dd br hr tr table section article main blockquote pre header form "  # noqa: SIM905
    "figcaption caption address details summary".split()
)
_HEADINGS = frozenset(("h1", "h2", "h3", "h4", "h5", "h6"))
FILLER_WORDS = frozenset(  # aramada ayırt edici olmayan sözcükler
    """bir ile icin gibi daha cok hangi nedir nasil neden niye kac kactir kadar nerede neresi kimdir zaman
    olan olarak veya ama mi mu the and for with from that this what which who when where how are was does
    bugun guncel son yeni today latest current""".split()  # noqa: SIM905
)  # fmt: skip


_ABOUT_PAGE = re.compile(r"Article|Posting|Page|Report")  # JSON-LD'de sayfanın kendisini anlatan türler
_PRICE = re.compile(
    r"\d\s*(?:(?:tl|try|₺|usd|eur|\$|€|£)(?!\w)|(?:bin |milyon )?(?:türk )?(?:lira|euro|avro|dolar|sterlin))"
    r"|[$€£₺]\s*\d",
    re.IGNORECASE,
)
_ASKS_PRICE = re.compile(r"\b(?:fiyat|ucret|kac (?:para|tl|lira)|ne kadar|kuru?\b|price|cost)")
_A_PRICE = "₺"  # aranan sözcükler arasında "herhangi bir fiyat"


@dataclass(frozen=True, slots=True)
class Page:
    text: str  # sayfanın asıl yazısı
    everything: str = ""  # menüler dışında bütün yazı; fiyat listesi gibi asıl yazı sayılmayanlar da
    title: str = ""
    date: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # (yazısı, tam adresi)
    note: str = ""  # belgenin bir bölümü okunamadıysa hangisi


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
        parser = lxml_html.HTMLParser(encoding=None, remove_comments=True, remove_pis=True)
        tree = lxml_html.document_fromstring(source, parser=parser)
    except (ValueError, etree.ParserError):
        return Page("")
    title = _first(tree, "//title//text()") or _first(tree, "//meta[@property='og:title']/@content")
    everything = _all_text(tree)
    text = _article(source, url) if sum(1 for _ in tree.iter()) < _MAX_ELEMENTS else ""
    if len(text) < _THIN and len(everything) > 2 * len(text):  # ana sayfa, liste
        text = everything
    return Page(text, max(everything, text, key=len), title, _date(tree), _links(tree, url))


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
    """Gezinme ve düğmeler dışındaki bütün yazı; ``h1``-``h6`` başlıkları ``#`` ile başlar."""
    parts: list[str] = []
    heading, articles = -1, 0
    walker = etree.iterwalk(tree, events=("start", "end"))
    for event, node in walker:
        tag = node.tag
        if event == "start":
            # Sitenin üst bölümü gezinmedir, yazının üst bölümünde ise özeti olabilir.
            if tag in _NOISE or (tag == "header" and not articles) or node.get("aria-hidden") == "true":
                walker.skip_subtree()
                continue
            articles += tag in ("article", "main")
            if tag in _HEADINGS and heading < 0:
                heading = len(parts)
            parts.append(("\n" if tag in _BLOCKS else "") + (node.text or ""))
            continue
        articles -= tag in ("article", "main")
        if tag in _HEADINGS and heading >= 0:
            title = " ".join("".join(parts[heading:]).split())
            parts[heading:] = [f"\n# {title}\n"] if title else []
            heading = -1
        parts.append("\n" if tag in _BLOCKS else " " if tag in ("td", "th") else "")
        parts.append(node.tail or "")
    return _tidy("".join(parts))


def _date(tree: lxml_html.HtmlElement) -> str:
    """Yalnızca sayfanın kendisi için bildirdiği tarih. Yazıda ya da ilgili haberlerde geçen alınmaz."""
    modified, published = (
        " or ".join(f"@property='{name}' or @name='{name}'" for name in names)
        for names in (("article:modified_time", "og:updated_time"), ("article:published_time",))
    )
    found = [
        _first(tree, f"//meta[{modified}]/@content"),
        *map(_json_date, tree.xpath("//script[@type='application/ld+json']/text()")),
        _first(tree, f"//meta[{published}]/@content"),
        _first(tree, "//*[@itemprop='datePublished']/@*[name()='content' or name()='datetime']"),
    ]
    return next((date[:10] for date in found if re.match(r"\d{4}-\d\d-\d\d", date)), "")


def _json_date(source: str) -> str:
    try:
        nodes = [json.loads(source, strict=False)]
    except (ValueError, RecursionError):
        return ""
    for node in nodes:  # döngü sırasında uzar
        if isinstance(node, list):
            nodes += node
        elif isinstance(node, dict):
            if _ABOUT_PAGE.search(str(node.get("@type", "Page"))):
                for name in ("dateModified", "datePublished"):
                    if isinstance(date := node.get(name), str) and date:
                        return date
            nodes.append(node.get("@graph"))
    return ""


def _links(tree: lxml_html.HtmlElement, url: str) -> list[tuple[str, str]]:
    base = urljoin(url, _first(tree, "//base/@href"))
    found: dict[str, str] = {}
    for node in tree.xpath("//a[@href]"):
        try:
            address = urljoin(base, node.get("href").strip())
        except ValueError:  # "http://[bozuk"
            continue
        address = re.sub(r"\s", lambda space: quote(space[0]), address)  # "2026 fiyat listesi.pdf"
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
    note = f"PDF {total} sayfa, yalnızca ilk {read} sayfası okundu" if read < total else ""
    return Page("\n\n".join(parts), title=title, note=note)


# --- aranan yerler --------------------------------------------------------------------------


def search_terms(query: str) -> list[str]:
    """Aramada ayırt edici sözcükler, ekleri farklı olanlar bir kez."""
    words = re.findall(r"\w+", fold(query))
    kept = [w for w in words if (len(w) > 2 or re.search(r"\d", w)) and w not in FILLER_WORDS]
    return list({w if w.isdigit() else w[:_STEM]: w for w in reversed(kept or words)}.values())[::-1]


def mentions(text: str, terms: Sequence[str], stem: int = _STEM) -> set[str]:
    words = set(re.findall(r"\w+", fold(text)))
    for word in [w for w in words if _MIXED.search(w)]:  # "RTX5070" ile "RTX 5070"
        words.update(_RUNS.findall(word))
    softened = {_soft(word) for word in words}

    def found(term: str) -> bool:
        if term in words:
            return True
        if re.search(r"\d", term):
            return bool(_MIXED.search(term)) and words.issuperset(_RUNS.findall(term))
        start, roots = _shape(term, stem)
        return not roots.isdisjoint(softened) or any(word.startswith(start) for word in softened)

    return {t for t in terms if (_PRICE.search(text) if t == _A_PRICE else found(t))}


_MIXED = re.compile(r"\d[^\W\d_]|[^\W\d_]\d")
_RUNS = re.compile(r"\d+|[^\W\d_]+")
_SOFT = str.maketrans("gbd", "kpt")


def _soft(word: str) -> str:
    """Yumuşayan ünsüzler: köpek/köpeğim, kitap/kitabı, kanat/kanadı."""
    return word[:2] + word[2:].translate(_SOFT)


@lru_cache(maxsize=256)
def _shape(term: str, stem: int) -> tuple[str, frozenset[str]]:
    """Aranan sözcüğün başı ve yalın hâli olabilecek kısaltmaları: "başım" için "baş"."""
    word = _soft(term)
    ends = range(max(3, len(word) - 5), len(word))
    roots = {word[:end] for end in ends if end > 3 or len(word) <= 6}
    return word[:stem], frozenset(roots - FILLER_WORDS)


def passages(text: str, query: str, room: int) -> str:
    """Aranan sözcüklerin en yoğun geçtiği bölümler, metindeki sırasıyla. Hiç geçmiyorsa boş."""
    terms = search_terms(query) + ([_A_PRICE] if _ASKS_PRICE.search(fold(query)) else [])
    blocks = _split(text)
    found = [mentions(block, terms) for block in blocks]
    spread = Counter(term for terms_here in found for term in terms_here)
    # Her yerde geçen sözcük (sayfanın konusu) az, seyrek geçen (asıl soru) çok sayılır.
    worth = {t: math.log(1 + len(blocks) / n) for t, n in spread.items()}
    ranked = sorted(range(len(blocks)), key=lambda i: (-sum(worth[t] for t in found[i]), i))
    best = [index for index in ranked if found[index]]
    chosen: set[int] = set()
    for index in [*best, *(index + 1 for index in best)]:  # yer kalırsa bulunan yerlerin devamı da
        if index < len(blocks) and index not in chosen and len(blocks[index]) <= room:
            chosen.add(index)
            room -= len(blocks[index])
    lines = []
    for before, index in zip([-1, *sorted(chosen)], sorted(chosen), strict=False):
        lines += (["[…]"] if index != before + 1 else []) + [blocks[index]]
    return "\n".join(lines)


def _split(text: str) -> list[str]:
    """Yaklaşık eşit parçalar. Başlık, altındaki yazıyla kalır."""
    blocks, block, headed = [], "", False  # headed: parçanın son satırı başlık
    for line in _short_lines(text):
        heading = line.startswith("#")
        size = len(block) + len(line)
        full = size > _BLOCK_CHARS or (heading and len(block) > 200)
        if block.strip() and ((full and not headed) or size > 2 * _BLOCK_CHARS):
            blocks.append(block.strip("\n"))
            block = ""
        block += line + "\n"
        headed = heading or (headed and not line.strip())
    return [*blocks, block.strip("\n")] if block.strip() else blocks


def _short_lines(text: str) -> Iterator[str]:
    for line in text.split("\n"):
        start = 0
        while len(line) - start > _BLOCK_CHARS:  # tek satırlık JSON gibi
            most = start + _BLOCK_CHARS
            end = line.rfind(" ", start + _BLOCK_CHARS // 2, most) + 1 or most
            yield line[start:end]
            start = end
        yield line[start:]
