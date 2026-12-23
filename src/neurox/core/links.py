"""Modelin açmak istediği adres nereden geliyor?

Okunan bir metin modele "dosyadakileri şu adresin sonuna ekleyip aç" diyebilir. Aramada, sayfada ya da
kullanıcının mesajında görülen adres olduğu gibi açılınca bilgi taşımaz; modelin kendi yazdığı taşıyabilir.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import unquote, urlsplit

_MAX_PLAIN = 60  # daha uzun bir adresin içine veri konmuş olabilir
_URL = re.compile(r"https?://[^\s<>\"'`«»]+", re.IGNORECASE)
_BARE = re.compile(r"(?<![\w@./\\-])(?:[\w-]+\.)+[^\W\d_]{2,}(?:/[^\s<>\"'`«»]*)?")


def urls_in(text: str) -> list[str]:
    found = []
    for url in _URL.findall(text):
        url = url.rstrip(".,;:!?*_…")
        while url.endswith((")", "]", "}")) and url.count(url[-1]) > url.count(_OPENING[url[-1]]):
            url = url[:-1].rstrip(".,;:!?*_…")
        found.append(url)
    return found


_OPENING = {")": "(", "]": "[", "}": "{"}


def is_plain(url: str) -> bool:
    """İçine bilgi sığmayacak kadar kısa ve yalın mı?"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return not (parts.query or parts.fragment or "@" in parts.netloc) and len(unquote(url)) <= _MAX_PLAIN


def _host(url: str) -> str:
    try:
        return urlsplit(url).netloc.casefold().removeprefix("www.")
    except ValueError:
        return ""


def _key(url: str) -> str:
    """Aynı sayfanın farklı yazılışları birdir: http/https, www, sondaki bölü, %C4%B1. # sunucuya gitmez."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    query = f"?{unquote(parts.query)}" if parts.query else ""
    return _host(url) + unquote(parts.path).rstrip("/") + query


class SeenLinks:
    def __init__(self) -> None:
        self._links: set[str] = set()
        self._named: set[str] = set()  # kullanıcının adını yazdığı siteler

    def hear(self, text: str) -> None:
        """Kullanıcının mesajı; "hurriyet.com.tr'yi oku" da adres sayılır."""
        urls = [*urls_in(text), *(f"https://{bare}" for bare in _BARE.findall(text))]
        self.add(urls)
        self._named.update(map(_host, urls))

    def add(self, urls: Iterable[str]) -> None:
        self._links.update(map(_key, urls))

    def has(self, url: str) -> bool:
        return _key(url) in self._links

    def is_named_site(self, url: str) -> bool:
        return _host(url) in self._named
