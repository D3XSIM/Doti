"""Arama servisleri.

Biri sınır koyar ya da robot denetimi gösterirse aşılmaya çalışılmaz, sıradakine geçilir.
"""

from __future__ import annotations

import asyncio
import base64
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx
from lxml import etree
from lxml import html as lxml_html

from doti.core.paths import fold
from doti.tools._download import open_client
from doti.tools._extract import FILLER_WORDS, mentions, search_terms
from doti.tools.base import ToolError

MAX_HITS = 8
_SERVICE_SECONDS = 12.0
_DEFAULT_REST = 300.0  # sınır koyan servis, süre bildirmediyse bu kadar saniye rahat bırakılır
_TURKISH_LETTERS = re.compile(r"[ğĞıİşŞ]|\bmaç")
_TURKISH_WORDS = re.compile(
    r"\b(nedir|neresi\w*|nasil|kac|hangi|kimdir|ne zaman|ne kadar|fiyat\w*|haber(?:i|ler\w*)?|bugun\w*|guncel"
    r"|turk\w*|istanbul\w*|ankara\w*|izmir\w*|hava durumu|icin|ve|ile|son dakika|asgari|yorum\w*"
    r"|maci|maclar\w*|sonuc\w*|lira|nufus\w*|kuru|nerede\w*)\b"
)


_DATE_OR_VERSION = re.compile(
    r"\d{1,2}|(?:19|20)\d\d"
    r"|ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik"
    r"|pazartesi|sali|carsamba|persembe|cuma|cumartesi|pazar"
    r"|january|february|march|april|may|june|july|august|september|october|november|december"
)
_OWN = "Tavily (kendi anahtarın)"
_WIKIPEDIA = "Wikipedia"
_DOUBTFUL = "Sonuçlar aranan sözcüklerin çoğunu içermiyor, ilgisiz olabilirler."


@dataclass(frozen=True, slots=True)
class Hit:
    title: str
    url: str
    snippet: str


class ServiceError(Exception):
    """Servis cevap vermedi. ``rest``: yeniden denemeden önce beklenecek saniye."""

    def __init__(self, reason: str, rest: float = 0.0) -> None:
        super().__init__(reason)
        self.rest = rest


Service = Callable[[httpx.AsyncClient, str, bool], Awaitable[list[Hit]]]


def is_turkish(query: str) -> bool:
    return bool(_TURKISH_LETTERS.search(query) or _TURKISH_WORDS.search(fold(query)))


class Searcher:
    def __init__(self, get_key: Callable[[], str | None] = lambda: None) -> None:
        self._get_key = get_key
        self._resting: dict[tuple[str, str], tuple[float, str]] = {}  # (ad, anahtar) → (ne zamana dek, neden)

    async def search(self, query: str) -> tuple[list[Hit], str, str]:
        """Sonuçlar, servisin adı ve varsa kullanıcının bilmesi gereken sorun."""
        key = await asyncio.to_thread(self._get_key)
        services: list[tuple[str, Service]] = [
            ("DuckDuckGo", _duckduckgo),
            ("Tavily", _tavily("")),
            ("Bing", _bing),  # robotlara çoğu zaman ilgisiz sonuç veriyor
            (_WIKIPEDIA, _wikipedia),
        ]
        if key:
            services.insert(0, (_OWN, _tavily(key)))
        problems: list[str] = []
        warning, answered = "", False
        terms = search_terms(query)
        # "Dolar kuru 26 Aralık 2026" arayana önce kurlar verilir, sonra o günün burç yorumu.
        topic = [term for term in terms if not _DATE_OR_VERSION.fullmatch(term)] or terms
        dates = [term for term in terms if term not in topic]
        closest, doubtful = -1, ([], "")
        async with open_client() as client:
            for name, service in services:
                slot = (name, key if key and name == _OWN else "")
                until, problem = self._resting.get(slot, (0.0, ""))
                if until <= time.monotonic():
                    problem = ""
                    try:
                        async with asyncio.timeout(_SERVICE_SECONDS):
                            hits = await service(client, query, is_turkish(query))
                    except ServiceError as error:
                        problem = str(error)
                        self._resting[slot] = (time.monotonic() + error.rest, problem)
                    except (TimeoutError, httpx.HTTPError, ToolError, ValueError, etree.LxmlError) as error:
                        problem = type(error).__name__
                if problem:
                    problems.append(f"{name}: {problem}")
                    if name == _OWN:
                        warning = f"{name} kullanılamadı: {problem}."
                    continue
                if name == _WIKIPEDIA:
                    problems.append(f"{name}: madde bulunamadı")
                else:
                    answered = True
                hits = _usable(hits)
                if close := [h for h in hits if _words_found(h, topic) >= min(2, (len(topic) + 1) // 2)]:
                    if dates:  # "1984 romanı": doğru sayfa "roman" demeyebilir
                        close += [h for h in hits if h not in close and _words_found(h, dates) == len(dates)]
                    return close[:MAX_HITS], name, warning
                best = max((_words_found(hit, terms) for hit in hits), default=-1)
                if best > closest:
                    nearest = [hit for hit in hits if _words_found(hit, terms) == best]
                    closest, doubtful = best, (nearest[:MAX_HITS], name)
        if doubtful[0]:
            return *doubtful, f"{_DOUBTFUL} {warning}".strip()
        if answered:
            return [], "", warning
        raise ToolError(
            f"Arama yapılamadı ({'; '.join(problems)}). İnternet kesik ya da servisler sınır koymuştur. "
            "Aramayı yineleme. Bildiğin bir adres varsa sayfa_oku ile aç, yoksa kullanıcıya aramanın "
            "çalışmadığını söyle."
        )


def _usable(hits: Sequence[Hit]) -> list[Hit]:
    unique = {hit.url: hit for hit in reversed(hits) if hit.url.startswith(("http://", "https://"))}
    return [hit for hit in hits if unique.pop(hit.url, None)]


def _words_found(hit: Hit, terms: Sequence[str]) -> int:
    # dört harf: "kedim" ile "kediler"
    return len(mentions(f"{hit.title} {hit.snippet} {unquote(hit.url)}", terms, stem=4))


def _text(node: lxml_html.HtmlElement | None) -> str:
    return " ".join(node.text_content().split()) if node is not None else ""


def _check(response: httpx.Response) -> None:
    if response.status_code == 429:
        wait = response.headers.get("retry-after", "")
        raise ServiceError("sınır koydu", float(wait) if wait.isdecimal() else _DEFAULT_REST)
    if response.status_code in (202, 403):
        raise ServiceError("robot denetimi gösterdi", _DEFAULT_REST)
    if not response.is_success:
        raise ServiceError(f"HTTP {response.status_code}")


# --- servisler ------------------------------------------------------------------------------


async def _duckduckgo(client: httpx.AsyncClient, query: str, turkish: bool) -> list[Hit]:
    region = {"kl": "tr-tr"} if turkish else {}
    response = await client.get("https://html.duckduckgo.com/html/", params={"q": query, **region})
    _check(response)
    return parse_duckduckgo(response.text)


def parse_duckduckgo(source: str) -> list[Hit]:
    tree = lxml_html.document_fromstring(source or "<html/>")
    hits = []
    for item in tree.xpath(f"//div[{_has_class('result')} and not({_has_class('result--ad')})]"):
        link = next(iter(item.xpath(f".//a[{_has_class('result__a')}][@href]")), None)
        if link is not None:
            snippet = next(iter(item.xpath(f".//*[{_has_class('result__snippet')}]")), None)
            hits.append(Hit(_text(link), _duckduckgo_target(link.get("href")), _text(snippet)))
    if not hits and not tree.xpath(f"//*[{_has_class('result--no-result')}]"):
        raise ServiceError("robot denetimi gösterdi ya da sayfasını değiştirdi", _DEFAULT_REST)
    return hits


def _has_class(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _duckduckgo_target(link: str) -> str:
    """``//duckduckgo.com/l/?uddg=<adres>`` yönlendirmesinin içindeki gerçek adres."""
    try:
        return parse_qs(urlsplit(link).query).get("uddg", [link])[0]
    except ValueError:
        return link


async def _bing(client: httpx.AsyncClient, query: str, turkish: bool) -> list[Hit]:
    region = {"setlang": "tr", "cc": "TR"} if turkish else {}
    response = await client.get("https://www.bing.com/search", params={"q": query, **region})
    _check(response)
    return parse_bing(response.text)


def parse_bing(source: str) -> list[Hit]:
    tree = lxml_html.document_fromstring(source or "<html/>")
    hits = []
    for item in tree.xpath(f"//li[{_has_class('b_algo')}]"):
        link = next(iter(item.xpath(".//h2//a[@href]")), None)
        if link is not None:
            snippet = next(iter(item.xpath(".//p")), None)
            summary = re.sub(r"\s*…?\s*(Devamını oku|Read more)$", " …", _text(snippet))
            hits.append(Hit(_text(link), _bing_target(link.get("href")), summary))
    if not hits and not tree.xpath("//li[contains(@class, 'b_no')]"):
        raise ServiceError("robot denetimi gösterdi ya da sayfasını değiştirdi", _DEFAULT_REST)
    return hits


def _bing_target(link: str) -> str:
    """``bing.com/ck/a?…&u=a1<base64>`` izleme adresinin içindeki gerçek adres."""
    try:
        packed = parse_qs(urlsplit(link).query).get("u", [""])[0]
        if "/ck/a" not in link or not packed.startswith("a1"):
            return link
        text = packed[2:]
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
    except ValueError:
        return link


def _tavily(key: str) -> Service:
    """Resmî API. Anahtarsız kullanım serbest ama internet adresi başına sınırlı."""

    async def search(client: httpx.AsyncClient, query: str, turkish: bool) -> list[Hit]:
        if not (key.isascii() and key.isprintable()):  # ortam değişkeninden gelen denetlenmemiştir
            raise ServiceError("anahtar geçersiz", _DEFAULT_REST)
        body: dict[str, object] = {"query": query, "max_results": MAX_HITS}
        if turkish:
            body["country"] = "turkey"
        headers = {"Authorization": f"Bearer {key}"} if key else {"X-Tavily-Access-Mode": "keyless"}
        response = await client.post(
            "https://api.tavily.com/search", json=body, headers=headers, follow_redirects=False
        )
        if key and response.status_code == 401:
            raise ServiceError("anahtar geçersiz", _DEFAULT_REST)
        if key and response.status_code in (432, 433):
            raise ServiceError("anahtarın aylık hakkı bitmiş", _DEFAULT_REST)
        _check(response)
        try:
            results = response.json()["results"]
            return [Hit(str(r["title"]), str(r["url"]), str(r["content"])) for r in results]
        except (ValueError, KeyError, TypeError):
            raise ServiceError("beklenmeyen cevap verdi") from None

    return search


async def _wikipedia(client: httpx.AsyncClient, query: str, turkish: bool) -> list[Hit]:
    # Cümleyi olduğu gibi arayınca "kaç", "nedir" gibi sözcükler ilgisiz maddeleri öne çıkarıyor.
    words = [w for w in re.findall(r"[^\s?!,;]+", query) if fold(w) not in FILLER_WORDS]
    first_turkish = turkish or re.search("[çöüÇÖÜ]", query)
    for language in ("tr", "en") if first_turkish else ("en", "tr"):
        response = await client.get(
            f"https://{language}.wikipedia.org/w/api.php",
            params={
                "action": "query", "format": "json", "formatversion": "2", "generator": "search",
                "gsrsearch": " OR ".join(words) or query, "gsrlimit": "5", "prop": "extracts", "exintro": "1",
                "explaintext": "1", "exsentences": "3", "exlimit": "5",
            },
        )  # fmt: skip
        _check(response)
        try:
            pages = response.json().get("query", {}).get("pages", [])
            pages = sorted(pages, key=lambda page: page.get("index", 0))
            hits = [
                Hit(
                    f"{page['title']} - Vikipedi" if language == "tr" else f"{page['title']} - Wikipedia",
                    f"https://{language}.wikipedia.org/wiki/{quote(page['title'].replace(' ', '_'))}",
                    page.get("extract", ""),
                )
                for page in pages
            ]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ServiceError("beklenmeyen cevap verdi") from None
        if hits:
            return hits
    return []
