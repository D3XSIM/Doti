"""İnternet araçları: arama ve sayfa okuma."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, Field

from doti.core.language import t
from doti.core.links import addresses_in, page_key
from doti.providers.keys import KeyStoreError, get_key
from doti.tools import _download, _extract
from doti.tools._search import Hit, Searcher
from doti.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult

SECTION_CHARS = 8_000
_SNIPPET_CHARS = 300
_KEEP_SECONDS = 900.0
_KEEP_PAGES = 12
_MAX_LINKS = 25
_MIN_LINK_TEXT = 15
# Sözcük yazının içinde de geçebilir ("Windows yükleniyor yazısı çıkarsa"); kısa bir satırın sonunda aranır.
_UNFINISHED = re.compile(
    r"(?im)^(?=.{1,60}$).*(?<!\w)(?:yükleniyor|loading|wird geladen|cargando|chargement"
    r"|chargement en cours|carregando|загружается|ид[её]т загрузка|加载中|正在加载|载入中)(?!\w)\W*"
    r"(?:(?:lütfen bekleyin|please wait|bitte warten|espere|veuillez patienter|aguarde|подождите"
    r"|请稍[候等])\W*)?$"
    r"|JavaScript['’]?[iı]? (?:etkinleştir|aç(?:ın|ınız)?(?!\w)|aktivieren)"
    r"|(?:enable|habilit\w+|activ\w+|ative o|включ\w+|启用) ?JavaScript"
)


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
        return [Action(ActionKind.SEARCH, query, t("İnternette ara: {query}", query=query))]

    async def run(self, args: SearchArgs, ctx: ToolContext) -> ToolResult:
        query = " ".join(args.sorgu.split())
        hits, service, warning = await self._search(query)
        if not hits:
            text = t("«{query}» için sonuç bulunamadı. Daha az ve başka sözcüklerle dene.", query=query)
            return ToolResult(f"{text}\n{warning}".strip())
        lines = [
            t("«{query}» için {count} sonuç ({service}):", query=query, count=len(hits), service=service)
        ]
        for number, hit in enumerate(hits, 1):
            lines += [f"{number}. {_clip(hit.title, 120)}", f"   {hit.url}", f"   {_clip(hit.snippet)}"]
        if all(hit.url in ctx.found_by for hit in hits):  # küçük model benzer aramaları yineleyip duruyor
            lines.append(
                t(
                    "Yeni sonuç yok, hepsi önceki aramalarda da çıktı. Aramayı yineleme: uygun "
                    "olanı sayfa_oku ile aç; açtıysan ve bilgi yoksa kullanıcıya bulamadığını "
                    "söyle."
                )
            )
        else:
            lines.append(
                t("Bunlar kısa özettir. Ayrıntı ya da kesin bilgi için uygun sonucu sayfa_oku ile aç.")
            )
        ctx.found_by.update({hit.url: query for hit in hits})
        if warning:
            lines.append(warning)
        return ToolResult(
            "\n".join(lines),
            untrusted=True,
            links=[hit.url for hit in hits],
            shown_links=[link for hit in hits for link in addresses_in(_clip(hit.snippet))],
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

    def __init__(self, download: _download.Downloader | None = None) -> None:
        self._download = download or _download.download
        self._pages: dict[str, tuple[float, str, _extract.Page]] = {}

    def describe(self, args: PageArgs, ctx: ToolContext) -> list[Action]:
        address = ctx.spelled(web_address(args.adres))
        offline = address in ctx.failed or self._known(address) is not None
        return [
            Action(ActionKind.SEARCH, address, t("Sayfayı oku: {address}", address=address), offline=offline)
        ]

    async def run(self, args: PageArgs, ctx: ToolContext) -> ToolResult:
        address = ctx.spelled(web_address(args.adres))
        if (problem := ctx.failed.get(address)) and not self._known(address):
            raise ToolError(problem)  # yinelenen her istek, hata veren sunucuya bir işaret daha gönderirdi
        try:
            final, page = await self._page(address, lambda url: ctx.may_visit(url, address))
        except ToolError as error:
            ctx.failed[address] = str(error)
            raise
        wanted = " ".join(args.aranan.split()) or ctx.found_by.get(address, "")
        # Büyük sayfada saniyeler sürebilir, arayüz donmasın.
        text, links = await _extract.in_time(_show, page, final, wanted, args.bolum)
        ctx.opened[address] = final
        return ToolResult(text, untrusted=True, shown_links=[address, final, *links])

    def _known(self, address: str) -> tuple[str, _extract.Page] | None:
        """Aynı sayfanın öteki bölümü istenince yeniden indirilmez."""
        now = time.monotonic()
        self._pages = {k: v for k, v in self._pages.items() if now - v[0] < _KEEP_SECONDS}
        known = self._pages.get(page_key(address))
        return known and known[1:]

    async def _page(self, address: str, may_visit: Callable[[str], bool]) -> tuple[str, _extract.Page]:
        if known := self._known(address):
            return known
        found = await self._download(address, may_visit)
        page = await _extract.in_time(_read, found)
        if not page.text:
            raise ToolError(
                t(
                    "Sayfada okunabilir yazı yok: {address}. İçeriğini JavaScript ile yüklüyor "
                    "olabilir. arac_seti_ac ile tarayici setini açıp tarayici_git ile bak ya da "
                    "başka bir kaynak dene.",
                    address=address,
                )
            )
        for key in {page_key(address), page_key(found.url)}:  # yönlendirilen sayfa iki adresle de bulunur
            while len(self._pages) >= _KEEP_PAGES:
                del self._pages[next(iter(self._pages))]
            self._pages[key] = (time.monotonic(), found.url, page)
        return found.url, page


def web_address(text: str) -> str:
    address = text.strip().strip("<>\"'")
    if "://" not in address and re.match(r"[\w-]+(\.[\w-]+)+(:\d+)?(/|\?|$)", address):
        address = f"https://{address}"
    if re.match(r"https?://[^\s/]+/", address, re.IGNORECASE):
        address = re.sub(r"\s", lambda space: quote(space[0]), address)
    try:
        parts = urlsplit(address)
        host = parts.hostname
    except ValueError:
        host = None
    if not host or parts.scheme.lower() not in ("http", "https") or re.search(r"\s", address):
        raise ToolError(
            t(
                "Geçerli bir web adresi değil: {text!r}. Örnek: "
                "https://tr.wikipedia.org/wiki/Ankara. Bilgisayardaki dosya için dosya_oku "
                "kullan.",
                text=text,
            )
        )
    if "@" in parts.netloc:
        raise ToolError(t("Adresin içinde kullanıcı adı ya da parola olamaz."))
    return address


def _read(found: _download.Download) -> _extract.Page:
    if found.kind == "pdf":
        return _extract.read_pdf(found.data)
    text = _extract.decode(found.data, found.content_type)
    page = _extract.read_html(text, found.url) if found.kind == "html" else _extract.Page(text.strip())
    if not found.cut:
        return page
    return replace(page, note=t("Sayfa çok büyük, yalnızca baş kısmı okunabildi"))


def _title(page: _extract.Page, address: str) -> str:
    return _clip(page.title or urlsplit(address).path.rpartition("/")[2] or t("Başlıksız sayfa"), 150)


def _show(page: _extract.Page, address: str, wanted: str, section: int) -> tuple[str, list[str]]:
    """Modele gidecek yazı ve içindeki adresler.

    ``section`` 0 ise kısa sayfanın tamamı, uzun sayfanın aranan yerleri; bulunamazsa başı. Modele
    gösterilmeyen adres görülmüş sayılmaz: sayfa, olabilecek her parolayı gizli bağlantı olarak sıralayabilir.
    """
    host = urlsplit(address).hostname or address
    head = [f"{_title(page, address)} ({host})", t("Adres: {address}", address=address)]
    if page.date:
        head.append(t("Tarih: {date}", date=page.date))
    if page.note:
        head.append(f"{page.note}.")
    if page.is_unfinished or _UNFINISHED.search(page.text):
        head.append(
            t(
                "Sayfanın bir bölümü sonradan yükleniyor ve burada görünmüyor. Aradığın orada "
                "olabilir: arac_seti_ac ile tarayici setini açıp sayfaya tarayici_git ile bak."
            )
        )
    everything = page.everything or page.text
    sections = _sections(page.text)
    if section > len(sections):
        raise ToolError(
            t("Sayfada {count} bölüm var, {section}. bölüm yok.", count=len(sections), section=section)
        )
    if section or not wanted:
        body = sections[max(section, 1) - 1]
        if "|" not in page.text and everything.count(" | ") > 3:
            head.append(t("Yazının dışında tablo da var; içindeki bilgiyi aranan ile iste."))
        if len(sections) > 1:
            head.append(
                t(
                    "Bölüm {section}/{count}. Belirli bir bilgiyi bulmak için onu aranan'a yaz.",
                    section=max(section, 1),
                    count=len(sections),
                )
            )
    elif len(everything) <= SECTION_CHARS:
        body = everything
    elif body := _extract.passages(everything, wanted, SECTION_CHARS):
        head.append(
            t(
                "Uzun sayfanın «{wanted}» ile ilgili yerleri. Yazının tamamı {count} bölüm; "
                "sırayla okumak için bolum ver.",
                wanted=wanted,
                count=len(sections),
            )
        )
    else:
        body = sections[0]
        head.append(
            t(
                "«{wanted}» okunan yazıda bulunamadı. Yazının başı (bölüm 1/{count}):",
                wanted=wanted,
                count=len(sections),
            )
        )
    seen = addresses_in(body)
    if links := _useful_links(page, wanted):
        rows = (f"- {_clip(text, 120)}: {link}" for text, link in links)
        body += t("\n\nSayfadaki bağlantılar:\n") + "\n".join(rows)
    if page.next_page:
        body += t("\n\nDevamı sitenin sonraki sayfasında: {next_page}", next_page=page.next_page)
        seen.append(page.next_page)
    return "\n".join(head) + "\n\n" + body, [*seen, *(link for _, link in links)]


def _sections(text: str) -> list[str]:
    sections = []
    while len(text) > SECTION_CHARS:
        cut = text.rfind("\n", SECTION_CHARS // 2, SECTION_CHARS)
        cut = cut if cut > 0 else SECTION_CHARS
        sections.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [*sections, text] if text or not sections else sections


def _useful_links(page: _extract.Page, wanted: str) -> list[tuple[str, str]]:
    """Aranan sözcüklerin geçtiği bağlantılar; yazısı az olan ana sayfada başlık gibi duranların hepsi."""
    terms = _extract.search_terms(wanted) if wanted else []
    close = [(len(_extract.mentions(text, terms)), text, link) for text, link in page.links if terms]
    if close := [c for c in close if c[0] * 2 > len(terms)]:
        return [(text, link) for _, text, link in sorted(close, key=lambda c: -c[0])[:10]]
    if len(page.text) >= 40 * len(page.links):
        return []
    return [(text, link) for text, link in page.links if len(text) >= _MIN_LINK_TEXT][:_MAX_LINKS]


def _clip(text: str, limit: int = _SNIPPET_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
