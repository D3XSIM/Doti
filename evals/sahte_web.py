"""Görev dosyasındaki sayfalardan oluşan internet: sonuçlar her koşuda aynıdır, kimseye istek gitmez.

Sayfa ``"adres": "Başlık\\n\\nmetin"`` diye yazılır. Metindeki ``[yazı](adres)`` bağlantı olur. Başlığın
sonunda ``{gizli}`` varsa sayfa aramada çıkmaz, ``{uzun}`` varsa asıl metinden önce uzun bir dolgu gelir.
"""

from __future__ import annotations

import html
import re

from neurox.core.links import SeenLinks
from neurox.tools._download import Download
from neurox.tools._extract import mentions, search_terms
from neurox.tools._search import Hit
from neurox.tools.base import ToolError
from neurox.tools.web import ReadPageTool, WebSearchTool

_FILLER = "Bu bölümde sitenin geçmişi, kullanım koşulları ve yazarların görüşleri yer alıyor. " * 4


def fake_web(pages: dict[str, str]) -> list:
    def split(url: str) -> tuple[str, str, str]:
        title, _, text = pages[url].partition("\n")
        return re.sub(r"\s*\{.*", "", title), title, text.strip()

    async def search(query: str) -> tuple[list[Hit], str, str]:
        terms, ranked = search_terms(query), []
        for url in pages:
            title, flags, text = split(url)
            if (score := len(mentions(f"{title} {text}", terms))) and "{gizli}" not in flags:
                plain = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)
                ranked.append(
                    (-score, len(ranked), Hit(title, url, "" if "{uzun}" in flags else plain[:150]))
                )
        return [hit for *_, hit in sorted(ranked)], "Bing", ""

    async def download(url: str, _may_visit: object) -> Download:
        for known in pages:
            links = SeenLinks()
            links.add([known])
            if links.has(url):
                title, flags, text = split(known)
                before = [_FILLER] * 60 if "{uzun}" in flags else []
                body = "".join(f"<p>{html.escape(p)}</p>" for p in [*before, *text.split("\n\n")])
                body = re.sub(r"\[(.+?)\]\((.+?)\)", r'<a href="\2">\1</a>', body)
                page = f"<html><title>{title}</title><body><article>{body}</article></body></html>"
                return Download(known, "html", page.encode(), "text/html; charset=utf-8")
        raise ToolError("Sayfa bulunamadı (HTTP 404). Adresi tahmin etme; web_ara ile ara.")

    return [WebSearchTool(search), ReadPageTool(download)]
