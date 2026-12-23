"""İnternet araçları: arama ve sayfa okuma."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from neurox.core.links import urls_in
from neurox.providers.keys import KeyStoreError, get_key
from neurox.tools import _download, _extract
from neurox.tools._search import Hit, Searcher
from neurox.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult

SECTION_CHARS = 8_000
_SNIPPET_CHARS = 300
_KEEP_SECONDS = 900.0
_KEEP_PAGES = 12
_MAX_LINKS = 25
_MIN_LINK_TEXT = 15


def search_key() -> str | None:
    try:
        return get_key("tavily")
    except KeyStoreError:
        return None


class SearchArgs(BaseModel):
    sorgu: str = Field(min_length=2, max_length=300, description="Aranacak sözcükler. Kısa ve özgül yaz.")


class WebSearchTool(Tool[SearchArgs]):
    name = "web_ara"
    description = (
        "İnternette arar; sonuçların başlığını, adresini ve kısa özetini verir. Haber, fiyat, sürüm, tarih "
        "gibi değişen ya da emin olmadığın bilgiler için kullan."
    )
    args_model = SearchArgs

    def __init__(self, search: Callable[[str], Awaitable[tuple[list[Hit], str, str]]] | None = None) -> None:
        self._search = search or Searcher(search_key).search

    def describe(self, args: SearchArgs, ctx: ToolContext) -> list[Action]:
        query = " ".join(args.sorgu.split())
        return [Action(ActionKind.SEARCH, query, f"İnternette ara: {query}")]

    async def run(self, args: SearchArgs, ctx: ToolContext) -> ToolResult:
        query = " ".join(args.sorgu.split())
        hits, service, warning = await self._search(query)
        if not hits:
            text = f"«{query}» için sonuç bulunamadı. Daha az ve başka sözcüklerle dene."
            return ToolResult(f"{text}\n{warning}".strip())
        lines = [f"«{query}» için {len(hits)} sonuç ({service}):"]
        for number, hit in enumerate(hits, 1):
            lines += [f"{number}. {_clip(hit.title, 120)}", f"   {hit.url}", f"   {_clip(hit.snippet)}"]
        if all(hit.url in ctx.found_by for hit in hits):  # küçük model benzer aramaları yineleyip duruyor
            lines.append(
                "Yeni sonuç yok, hepsi önceki aramada da çıktı. Aramayı yineleme: uygun olanı sayfa_oku ile "
                "aç; açtıysan ve bilgi yoksa kullanıcıya bulamadığını söyle."
            )
        else:
            lines.append("Bunlar kısa özettir. Ayrıntı ya da kesin bilgi için uygun sonucu sayfa_oku ile aç.")
        ctx.found_by.update({hit.url: query for hit in hits})
        if warning:
            lines.append(warning)
        return ToolResult(
            "\n".join(lines),
            untrusted=True,
            links=[link for hit in hits for link in (hit.url, *urls_in(hit.snippet))],
        )


class PageArgs(BaseModel):
    adres: str = Field(min_length=4, max_length=2000, description="Aramada ya da bir sayfada gördüğün adres")
    aranan: str = Field(
        "", max_length=200, description="Sayfada aradığın bilgi; uzun sayfanın ilgili yerleri gelir"
    )
    bolum: int = Field(0, ge=0, description="Uzun sayfayı sırayla okumak için bölüm numarası (1, 2, …)")


class ReadPageTool(Tool[PageArgs]):
    name = "sayfa_oku"
    description = "Bir web sayfasının ya da internetteki bir PDF'in yazısını okur."
    args_model = PageArgs

    def __init__(self, download: Callable[[str], Awaitable[_download.Download]] | None = None) -> None:
        self._download = download or _download.download
        self._pages: dict[str, tuple[float, str, _extract.Page]] = {}

    def describe(self, args: PageArgs, ctx: ToolContext) -> list[Action]:
        address = web_address(args.adres)
        return [Action(ActionKind.SEARCH, address, f"Sayfayı oku: {address}")]

    async def run(self, args: PageArgs, ctx: ToolContext) -> ToolResult:
        address = web_address(args.adres)
        final, page = await self._page(address)
        wanted = " ".join(args.aranan.split()) or ctx.found_by.get(address, "")
        text = _show(page, final, wanted, args.bolum)
        links = [final, *(address for _, address in page.links), *urls_in(page.everything or page.text)]
        return ToolResult(text, untrusted=True, links=links)

    async def _page(self, address: str) -> tuple[str, _extract.Page]:
        """Aynı sayfanın öteki bölümü istenince yeniden indirilmez."""
        now = time.monotonic()
        self._pages = {k: v for k, v in self._pages.items() if now - v[0] < _KEEP_SECONDS}
        if known := self._pages.get(address):
            return known[1], known[2]
        found = await self._download(address)
        page = await _extract.in_time(_read, found)
        if not page.text:
            raise ToolError(
                f"Sayfada okunabilir yazı yok: {found.url}. İçeriğini JavaScript ile yüklüyor olabilir. "
                "Başka bir kaynak dene."
            )
        while len(self._pages) >= _KEEP_PAGES:
            del self._pages[next(iter(self._pages))]
        self._pages[address] = (now, found.url, page)
        return found.url, page


def web_address(text: str) -> str:
    address = text.strip().strip("<>\"'")
    if "://" not in address and re.match(r"[\w-]+(\.[\w-]+)+(:\d+)?(/|\?|$)", address):
        address = f"https://{address}"
    try:
        parts = urlsplit(address)
        host = parts.hostname
    except ValueError:
        host = None
    if not host or parts.scheme.lower() not in ("http", "https") or re.search(r"\s", address):
        raise ToolError(
            f"Geçerli bir web adresi değil: {text!r}. Örnek: https://tr.wikipedia.org/wiki/Ankara. "
            "Bilgisayardaki dosya için dosya_oku kullan."
        )
    if parts.username or parts.password:
        raise ToolError("Adresin içinde kullanıcı adı ya da parola olamaz.")
    return address


def _read(found: _download.Download) -> _extract.Page:
    if found.kind == "pdf":
        return _extract.read_pdf(found.data)
    text = _extract.decode(found.data, found.content_type)
    page = _extract.read_html(text, found.url) if found.kind == "html" else _extract.Page(text.strip())
    return replace(page, cut=found.cut)


def _title(page: _extract.Page, address: str) -> str:
    return _clip(page.title or urlsplit(address).path.rpartition("/")[2] or "Başlıksız sayfa", 150)


def _show(page: _extract.Page, address: str, wanted: str, section: int) -> str:
    """``section`` 0 ise kısa sayfanın tamamı, uzun sayfanın aranan yerleri; bulunamazsa başı."""
    host = urlsplit(address).hostname or address
    head = [f"{_title(page, address)} ({host})", f"Adres: {address}"]
    if page.date:
        head.append(f"Tarih: {page.date}")
    if page.cut:
        head.append("Sayfa çok büyük, yalnızca baş kısmı okunabildi.")
    everything = page.everything or page.text
    sections = _sections(page.text)
    if section > len(sections):
        raise ToolError(f"Sayfada {len(sections)} bölüm var, {section}. bölüm yok.")
    if section or not wanted:
        body = sections[max(section, 1) - 1]
        if len(sections) > 1:
            head.append(
                f"Bölüm {max(section, 1)}/{len(sections)}. Belirli bir bilgiyi bulmak için onu aranan'a yaz."
            )
    elif len(everything) <= SECTION_CHARS:
        body = everything
    elif body := _extract.passages(everything, wanted, SECTION_CHARS):
        head.append(
            f"Uzun sayfanın «{wanted}» ile ilgili yerleri. Yazının tamamı {len(sections)} bölüm; sırayla "
            "okumak için bolum ver."
        )
    else:
        body = sections[0]
        head.append(f"«{wanted}» bu sayfada geçmiyor. Yazının başı (bölüm 1/{len(sections)}):")
    if links := _useful_links(page, wanted):
        body += "\n\nSayfadaki bağlantılar:\n" + "\n".join(links)
    return "\n".join(head) + "\n\n" + body


def _sections(text: str) -> list[str]:
    sections = []
    while len(text) > SECTION_CHARS:
        cut = text.rfind("\n", SECTION_CHARS // 2, SECTION_CHARS)
        cut = cut if cut > 0 else SECTION_CHARS
        sections.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [*sections, text] if text or not sections else sections


def _useful_links(page: _extract.Page, wanted: str) -> list[str]:
    """Aranan sözcüklerin geçtiği bağlantılar; yazısı az olan ana sayfada başlık gibi duranların hepsi."""
    terms = _extract.search_terms(wanted) if wanted else []
    listing = len(page.text) < 40 * len(page.links)
    chosen = [
        (len(_extract.mentions(text, terms)), text, address)
        for text, address in page.links
        if len(text) >= _MIN_LINK_TEXT
    ]
    if close := [c for c in chosen if c[0] * 2 > len(terms) > 0]:
        chosen = sorted(close, key=lambda c: -c[0])[:10]
    elif not listing:
        return []
    return [f"- {_clip(text, 120)}: {address}" for _, text, address in chosen[:_MAX_LINKS]]


def _clip(text: str, limit: int = _SNIPPET_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
