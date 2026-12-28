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

from doti.core.language import old_encoding, t
from doti.core.paths import fold
from doti.core.provenance import ENDING
from doti.core.words import CJK, spaced
from doti.tools.base import ToolError

MAX_PDF_PAGES = 300
MAX_PDF_SECONDS = 20.0
_DEADLINE = 40.0
_THIN = 600  # ayıklanan metin bundan kısaysa sayfanın bütün yazısına da bakılır
_MAX_ELEMENTS = 50_000  # trafilatura'nın süresi öğe sayısının karesiyle artıyor
_MAX_FORMULAS = 2000
_BLOCK_CHARS = 700
_STEM = 5  # "fiyatları" ile "fiyatı" aynı köke insin

_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)
_HEADER_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]+)""", re.IGNORECASE)
# form sayılmaz: ASP.NET ile yapılmış kurum sitelerinde bütün sayfa tek bir formun içindedir.
_NOISE = frozenset(
    "head script style noscript template svg canvas iframe button select textarea nav aside dialog".split()  # noqa: SIM905
)
_BLOCKS = frozenset(
    "p div li ul ol dl dt dd br hr tr table section article main blockquote header footer form "  # noqa: SIM905
    "fieldset legend center figure figcaption caption address details summary".split()
)
_HEADINGS = frozenset(("h1", "h2", "h3", "h4", "h5", "h6"))
FILLER_WORDS = frozenset(  # aramada ayırt edici olmayan sözcükler
    """bir ile icin gibi daha cok hangi nedir nasil neden niye kac kactir kadar nerede neresi kimdir zaman
    olan olarak veya ama mi mu the and for with from that this what which who when where how are was does
    bugun guncel son yeni oldu kacta anlama geliyor today latest current happened
    der das und ist wie wer wann warum ein eine fur mit von heute aktuell
    los las que como cual quien donde cuando por con una hoy actual
    les des est quel quelle qui quand pourquoi comment pour avec dans sur
    qual quem onde quando uma hoje atual
    что как кто где когда почему какои какая сколько для это сегодня
    什么 怎么 怎样 如何 哪里 哪个 多少 为什 是什 请问 一下 今天 最新""".split()  # noqa: SIM905
)  # fmt: skip


_CJK_RUN = re.compile(rf"[{CJK}]+")
_PAGE_LANGUAGE = re.compile(rb"""<html[^>]{0,300}?\blang\s*=\s*["']?([a-z]{2})""", re.IGNORECASE)
_ABOUT_PAGE = re.compile(r"Article|Posting|Page|Report")  # JSON-LD'de sayfanın kendisini anlatan türler
# İkisi de ``fold`` edilmiş yazıda aranır. Tabloda sayı ile birimi ayrı hücrelerde olabilir.
_PRICE = re.compile(
    r"\d[\s|]*(?:(?:bin|milyon|milyar)\s+)?"
    r"(?:(?:tl|try|₺|usd|eur|\$|€|£|₽|¥|rub|brl|cny|chf)(?!\w)"
    r"|(?:turk )?(?:lira|euro|avro|dolar|dollar|sterlin|руб|reais|peso|yuan|元))|[$€£₺₽¥]\s*\d"
)
_ASKS_PRICE = re.compile(
    r"\b(?:fiyat|ucret|kac (?:para|tl|lira)|ne kadar(?! (?:sur|zaman|uzak|uzun|buyuk|yuksek|agir))"
    r"|(?:(?:dolar|euro|avro|sterlin|doviz|frank)\w*|altin|yen|usd|eur|gbp|chf|tl|try)"
    r"(?:[ /-](?:tl|try|usd|eur|dolar|euro|alis|satis))?"
    r" kur(?:u(?:n\w*)?|lar\w*)?\b"  # "kuru fasulye" değil
    r"|price|costs?\b|preis|kostet|precio|cuesta|prix\b|coute|combien|preco|custa|цен[аыу]|стоит|стоимост)"
    r"|" + spaced("价格|价钱|售价|多少钱|费用")
)
_A_PRICE = "₺"  # aranan sözcükler arasında "herhangi bir fiyat"


@dataclass(frozen=True, slots=True)
class Page:
    text: str  # sayfanın asıl yazısı
    everything: str = ""  # menüler dışında bütün yazı; fiyat listesi gibi asıl yazı sayılmayanlar da
    title: str = ""
    date: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # (yazısı, tam adresi)
    note: str = ""  # belgenin bir bölümü okunamadıysa hangisi
    is_unfinished: bool = False  # sayfanın kodu bir listeyi, tabloyu ya da sekmeyi sonradan dolduruyor
    next_page: str = ""  # birden çok sayfaya bölünmüş listenin devamı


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
        raise ToolError(t("Okuma çok uzun sürdü, bırakıldı. Belge bozuk olabilir.")) from None


def decode(data: bytes, content_type: str = "") -> str:
    """Sırayla: BOM, sunucunun ve sayfanın bildirdiği kodlama, UTF-8, Doti'nin dilindeki eski kodlama."""
    for bom, codec in ((codecs.BOM_UTF8, "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(codec, errors="replace")
    named = [m[1] for m in [_HEADER_CHARSET.search(content_type)] if m]
    in_page = [m[1].decode("ascii", "ignore") for m in [_META_CHARSET.search(data[:4096])] if m]
    named += ["utf-8" if name.lower().startswith("utf-16") else name for name in in_page]  # yoksa okunamazdı
    for name in named:
        try:
            # Tarayıcılar gibi: "iso-8859-9" yazan sayfa gerçekte Windows kodlamasıdır.
            codec = {"iso8859-9": "cp1254", "iso8859-1": "cp1252"}.get(codecs.lookup(name).name, name)
            return data.decode(codec, errors="replace")
        except (LookupError, ValueError):
            continue
    try:
        return codecs.getincrementaldecoder("utf-8")().decode(data)  # sonu harfin ortasında kesilmiş olabilir
    except UnicodeDecodeError:
        spoken = _PAGE_LANGUAGE.search(data[:4096])
        codec = old_encoding(spoken[1].decode("ascii").lower() if spoken else "")
        return data.decode(codec, errors="replace")


# --- HTML -----------------------------------------------------------------------------------


def read_html(source: str, url: str) -> Page:
    source = re.sub(r"^\s*<\?xml[^>]*\?>", "", source)
    source = source.translate(dict.fromkeys(map(ord, (_CODE, _JOIN, _CROSS))))
    parser = lxml_html.HTMLParser(encoding=None, remove_comments=True, remove_pis=True)
    try:
        tree = lxml_html.document_fromstring(source, parser=parser)
        if _is_too_deep(parser):
            source = _STYLING.sub(lambda tag: "<br>" if "center" in tag[0].lower() else "", source)
            tree = lxml_html.document_fromstring(source, parser=parser)
    except (ValueError, etree.ParserError):
        return Page("")
    note = t("Sayfanın kaynağı bozuk, sonu okunamadı") if _is_too_deep(parser) else ""
    title = _first(tree, "//title//text()") or _first(tree, "//meta[@property='og:title']/@content")
    everything = _all_text(tree)
    # Çok uzun sayfada trafilatura dakikalar sürer; "\\(" ararken de programın tamamını durdurur.
    is_heavy = sum(1 for _ in tree.iter()) >= _MAX_ELEMENTS or source.count("\\(") > _MAX_FORMULAS
    text = "" if is_heavy else _article(source, url)
    is_list = len(text) < _THIN and len(everything) > 2 * len(text)  # ana sayfa, liste
    # Düzen için kurulmuş tablonun içindeki fiyat tablosu satırlara bölünüyor, boş hücresi kayboluyor.
    if is_list or ("|" not in text and _is_split(everything, text)):
        text = everything
    # Uzunluğa bakılmaz: tablo çizgileri asıl yazıyı uzatıp, dışında kalan fiyat kutusunu kaybettirirdi.
    parts = [max(everything, text, key=lambda t: len(re.findall(r"[^\W\d_]{2,}", t)))]
    parts += [_all_text(footer) for footer in tree.xpath("//footer[not(ancestor::footer)]")]  # telefon, adres
    everything = "\n\n".join(filter(None, parts))
    return Page(
        text, everything, title, _date(tree), _links(tree, url), note, _has_gap(tree), _next_page(tree, url)
    )


def _has_gap(tree: lxml_html.HtmlElement) -> bool:
    """Başlığının altında boş duran liste, satırsız tablo ya da boş sekme; arama önerisi gibi gizli listeler
    sayılmaz."""
    headings = " or ".join(f"self::h{level}" for level in range(1, 7))
    lists = f"//*[{headings}]/following-sibling::*[1][self::ul or self::ol or self::dl or self::table]"
    panels = "//*[@role='tabpanel'][not(.//img or .//iframe or .//video)]"
    found = tree.xpath(f"{lists} | //tbody[@id] | {panels}")
    return any(not "".join(part.itertext()).strip() for part in found)


# Eski sayfalarda kapatılmamış <font> ve <b> birikir; ayrıştırıcı 256 iç içe öğeden sonrasını atar.
_STYLING = re.compile(r"</?(?:font|b|i|u|s|em|strong|big|small|span|center)(?=[\s/>])[^<>]*>", re.IGNORECASE)


def _number(text: str | None, default: int) -> int:
    return int(text) if re.fullmatch("[0-9]{1,6}", text or "") else default


def _is_too_deep(parser: etree.HTMLParser) -> bool:
    return any(error.message.startswith("Excessive depth") for error in parser.error_log)


def _is_split(everything: str, text: str) -> bool:
    """Tablonun satırları asıl yazıda hücrelerine bölünmüş mü? Yan sütundaki takvim asıl yazıda hiç geçmez."""
    lines = {re.sub(r"^[>#*\- ]+", "", line) for line in text.split("\n")}
    rows = (
        [c.strip() for c in row.split("|") if c.strip()] for row in everything.split("\n") if " | " in row
    )
    return sum(len(row) > 1 and lines.issuperset(row) for row in rows) > 1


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
    text = _GLUED_FENCE.sub(r"\1\n\2", found.text or "") if found else ""
    return _tidy(_outside_code(_unescape, text))


# Listedeki kod "1. Kurun: ```" diye başlar; satır başına alınmazsa kapanan çit açılan sanılır.
_GLUED_FENCE = re.compile(r"^((?:(?!```).)*[^\s`>]) ?(```+[\w+-]*)$", re.MULTILINE)
# Kod parçası ya da trafilatura'nın Markdown işaretlerinin önüne koyduğu ters bölüler
_ESCAPED = re.compile(r"(?<![\\`])(`+)(?!`)[^`\n]+\1(?!`)|(?<!\\)(\\+)([*_`~\[\]<])")
# Satır başında yalnızca ardından boşluk gelen # - + 1. ve her zaman > kaçırılır; "\.git" öyle yazılmıştır.
_ESCAPED_START = re.compile(
    r"^([ \t]*(?:(?:[-*>]|\d+\.) )?\d*)\\(?=>|(?:#{1,6}|[+-]|(?<=\d\\)[.)])(?:\s|$))", re.MULTILINE
)


def _unescape(text: str) -> str:
    """``pip install my\\_package`` ve ``quick\\_start`` olduğu gibi yazılsın; model aynen kopyalıyor."""
    text = _ESCAPED.sub(lambda m: m[0] if m[1] else "\\" * (len(m[2]) // 2) + m[3], text)
    return _ESCAPED_START.sub(r"\1", text)


def _outside_code(change: Callable[[str], str], text: str) -> str:
    """Değişikliği ````` ``` ````` satırları arasındaki kod dışında uygular."""
    parts = re.split(r"^((?:> ?)*```.*)$", text, flags=re.MULTILINE)
    parts[::4] = map(change, parts[::4])
    return "".join(parts)


def _all_text(tree: lxml_html.HtmlElement) -> str:
    """Gezinme ve düğmeler dışındaki bütün yazı; ``h1``-``h6`` başlıkları ``#`` ile başlar.

    Tablo satırı tek satırdır ve boş hücresi de görünür: ``Ankara | | 5``.
    """
    parts: list[str] = []
    heading, articles = -1, 0
    cells: list[int] = []
    counts: list[list[int]] = []  # iç içe listelerde son maddenin numarası
    items: list[int] = []
    skipped = None
    walker = etree.iterwalk(tree, events=("start", "end"))
    for event, node in walker:
        tag = node.tag
        is_code = tag == "pre" and node.find(".//pre") is None
        if event == "start":
            articles += tag in ("article", "main")
            if tag in _HEADINGS and heading < 0:
                heading = len(parts)
            if tag in _CELLS:
                parts.append(" | " if node.getprevious() is not None else "")
                cells.append(len(parts))
            if tag in ("ol", "ul"):
                step = -1 if node.get("reversed") is not None else 1
                first = _number(node.get("start"), len(node.findall("li")) if step < 0 else 1)
                counts.append([first - step, step])
            # Sık sorulan sorularda soru, açılır bölümün düğmesidir.
            opens = tag == "button" and (heading >= 0 or node.get("aria-expanded"))
            # Sitenin üst bölümü gezinmedir, yazının üst bölümünde ise özeti olabilir. Alt bölüm ayrı okunur.
            noise = (tag in _NOISE and not opens) or (tag == "header" and not articles)
            if noise or (tag == "footer" and node is not tree) or node.get("aria-hidden") == "true":
                walker.skip_subtree()
                skipped = node
                continue
            parts.append("\n" if tag in _BLOCKS or (opens and heading < 0) else _CODE if is_code else "")
            if tag == "li":
                items.append(-1)
                if counts and node.getparent().tag == "ol":
                    items[-1] = len(parts)
                    last, step = counts[-1]
                    counts[-1][0] = _number(node.get("value"), last + step)
                    parts.append(f"{counts[-1][0]}.{_JOIN}")
            parts.append((_CROSS if tag in _CROSSED else "") + (node.text or ""))
            continue
        articles -= tag in ("article", "main")
        if tag in _HEADINGS and heading >= 0:
            title = " ".join("".join(parts[heading:]).replace(_CODE, " ").split())
            parts[heading:] = [f"\n# {_JOIN}{title}\n"] if title else []
            heading = -1
        if tag in _CELLS:
            first = cells.pop()
            cell = "".join(parts[first:])
            flat = " ".join(cell.split())
            # Düzen için kurulmuş tablonun hücresinde başlık, kod ya da başka bir tablo olabilir.
            is_layout = re.search(rf"\n# |{_CODE}", cell) or node.find(".//tr") is not None
            if len(flat) <= _CELL_CHARS and not is_layout:
                parts[first:] = [flat]
        if tag in ("ol", "ul"):
            counts.pop()
        if tag == "li" and node is not skipped:
            first = items.pop()
            if first >= 0 and not any(
                part.strip() for part in parts[first + 1 :]
            ):  # kaydırmalı resmin boş noktaları
                parts[first:] = []
        ends_line = tag in _BLOCKS or (tag == "button" and heading < 0 and node.get("aria-expanded"))
        mark = _CODE if is_code else _CROSS if tag in _CROSSED else ""
        parts.append("\n" if ends_line else mark if node is not skipped else "")
        tail = (node.tail or "") if node is not tree else ""
        parts.append("" if tag in _CELLS and not tail.strip() else tail)
    text = "".join(parts).replace(_CROSS * 2, "").replace(_CROSS, "~~")
    # Maddedeki başlık satır başında kalmazsa aramada görülmez; "# apt install" gibi komut başlık değildir.
    text = re.sub(rf"^(-?\d+\.){_JOIN}\s*# {_JOIN}", r"# \1 ", text, flags=re.MULTILINE)
    pieces = re.sub(rf"{_JOIN}\s*", " ", text).split(_CODE)
    pieces[::2] = [_squeezed(piece).strip() for piece in pieces[::2]]
    pieces[1::2] = ["```\n" + piece.strip("\n") + "\n```" for piece in pieces[1::2]]
    return "\n".join(filter(None, pieces)).strip()


# Sayfada geçemeyen işaretler (``read_html`` siler): kodun başı ve sonu, madde numarasının sonu ve
# başlığın başı, üstü çizili yazının başı ve sonu
_CODE, _JOIN, _CROSS = "\0", "\x01", "\x02"
_CELLS = frozenset(("td", "th"))
_CROSSED = frozenset(("del", "s", "strike"))  # indirimli sayfada eski fiyat
_CELL_CHARS = 300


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
    base = _base(tree, url)
    found: dict[str, str] = {}
    for node in tree.xpath("//a[@href]"):
        if address := _address(node, base):
            text = " ".join(node.text_content().split())
            if len(text) > len(found.get(address, "")) or address not in found:
                found[address] = text
    return [(text, address) for address, text in found.items()]


def _base(tree: lxml_html.HtmlElement, url: str) -> str:
    with contextlib.suppress(ValueError):  # "https://[bozuk"; hatanın metnini sayfa yazmış olurdu
        return urljoin(url, _first(tree, "//base/@href"))
    return url


def _address(node: lxml_html.HtmlElement, base: str) -> str:
    try:
        address = urljoin(base, node.get("href").strip())
    except ValueError:  # "http://[bozuk"
        return ""
    address = re.sub(r"\s", lambda space: quote(space[0]), address)  # "2026 fiyat listesi.pdf"
    return address if address.startswith(("http://", "https://")) else ""


_NEXT = re.compile(
    r"\W*(?:sonraki(?: sayfa)?|next(?: page)?|weiter|nächste(?: seite)?|(?:página )?siguiente"
    r"|(?:page )?suivante?"
    r"|próxima(?: página)?|(?:página )?seguinte|следующая(?: страница)?|далее|下一?页|后页)\W*",
    re.IGNORECASE,
)


def _next_page(tree: lxml_html.HtmlElement, url: str) -> str:
    """Listenin devamı. Sayfa numaraları menü sayılıp atılır; model ilk sayfayı listenin tamamı sanıyordu."""
    marked = tree.xpath("//a[@href][@rel='next'] | //link[@href][@rel='next']")
    named = (a for a in tree.xpath("//a[@href]") if _NEXT.fullmatch(a.text_content()))
    base = _base(tree, url)
    return next((found for a in (*marked, *named) if (found := _address(a, base)) and found != url), "")


def _first(tree: lxml_html.HtmlElement, path: str) -> str:
    return next((" ".join(str(v).split()) for v in tree.xpath(path) if str(v).strip()), "")


def _tidy(text: str) -> str:
    """Fazla boşlukları atar; kodun girintisi kalır."""
    return _outside_code(_squeezed, text).strip()


def _squeezed(text: str) -> str:
    text = re.sub(r"[^\S\n]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" *\n *", "\n", text))


# --- PDF ------------------------------------------------------------------------------------


def read_pdf(data: bytes) -> Page:
    from pypdf import PdfReader

    start = time.monotonic()
    parts, broken = [], []
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ToolError(t("PDF parolayla korunuyor, okunamaz."))
        total = len(reader.pages)
        for number, page in enumerate(reader.pages[:MAX_PDF_PAGES], 1):
            if time.monotonic() - start > MAX_PDF_SECONDS:
                break
            read = number
            try:
                text = _tidy(page.extract_text())
            except Exception:  # tek bozuk sayfa ötekileri okutmamazlık etmesin
                broken.append(str(number))
                continue
            if text:
                parts.append(f"[{t('Sayfa {number}', number=number)}]\n{text}")
        title = str((reader.metadata.title if reader.metadata else "") or "").strip()
    except ToolError:
        raise
    except Exception as error:  # bozuk dosyada pypdf her türden hata atabiliyor
        raise ToolError(
            t("PDF açılamadı, dosya bozuk olabilir ({name}).", name=type(error).__name__)
        ) from None
    if broken and not parts:
        raise ToolError(t("PDF açılamadı, dosya bozuk olabilir."))
    if not parts:
        raise ToolError(
            t("PDF'te yazı yok, taranmış görüntü olabilir. uygulama_ac ile kullanıcıya gösterebilirsin.")
        )
    notes = (
        [t("PDF {total} sayfa, yalnızca ilk {read} sayfası okundu", total=total, read=read)]
        if read < total
        else []
    )
    if broken:
        notes.append(t("Bozuk olduğu için okunamayan sayfalar: {broken}", broken=", ".join(broken[:20])))
    return Page("\n\n".join(parts), title=title, note=". ".join(notes))


# --- aranan yerler --------------------------------------------------------------------------


def _fold(text: str) -> str:
    return spaced(fold(text))


def search_terms(query: str) -> list[str]:
    """Aramada ayırt edici sözcükler, ekleri farklı olanlar bir kez.

    Çincede sözcüklerin arası açılmaz; onların yerine yan yana iki harf aranır: 价格, 人工.
    """
    folded = fold(query)
    pairs = [run[i : i + 2] for run in _CJK_RUN.findall(folded) for i in range(max(1, len(run) - 1))]
    words = re.findall(r"\w+", _CJK_RUN.sub(" ", folded))
    kept = [w for w in words if (len(w) > 2 or re.search(r"\d", w)) and w not in FILLER_WORDS]
    kept += [pair for pair in pairs if len(pair) > 1 and pair not in FILLER_WORDS]
    words += pairs
    return list({w if w.isdigit() else w[:_STEM]: w for w in reversed(kept or words)}.values())[::-1]


def mentions(text: str, terms: Sequence[str], stem: int = _STEM) -> set[str]:
    return _matching(_fold(text), terms, stem)


def _matching(folded: str, terms: Sequence[str], stem: int = _STEM) -> set[str]:
    words = set(re.findall(r"\w+", folded))
    for word in [w for w in words if _MIXED.search(w)]:  # "RTX5070" ile "RTX 5070"
        words.update(_RUNS.findall(word))
    softened = {_soft(word) for word in words}

    def found(term: str) -> bool:
        if term in words or (_CJK_RUN.match(term) and spaced(term) in folded):
            return True
        if re.search(r"\d", term):
            return bool(_MIXED.search(term)) and words.issuperset(_RUNS.findall(term))
        start, roots = _shape(term, stem)
        return not roots.isdisjoint(softened) or any(word.startswith(start) for word in softened)

    return {t for t in terms if (_PRICE.search(folded) if t == _A_PRICE else found(t))}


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
    terms = search_terms(query) + ([_A_PRICE] if _ASKS_PRICE.search(_fold(query)) else [])
    # Sözcüğün kendisi, benzeyenlerden ("altın" için "altı ay") ayrı ve daha seyrek bir terim sayılır.
    exact = {t: re.compile(rf"(?<!\w){re.escape(spaced(t))}{ENDING}") for t in terms if t != _A_PRICE}
    blocks = _split(text)
    found = []
    for block in blocks:
        folded = _fold(block)
        found.append(_matching(folded, terms) | {f"={t}" for t, word in exact.items() if word.search(folded)})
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
        block += line + "\n" if block or line.strip() else ""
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
