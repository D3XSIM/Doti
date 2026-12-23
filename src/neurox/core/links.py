"""Modelin açmak istediği adres nereden geliyor?

Okunan bir metin modele "dosyadakileri şu adresin sonuna ekleyip aç" diyebilir. Aramada, sayfada ya da
kullanıcının mesajında görülen adres olduğu gibi açılınca bilgi taşımaz; modelin kendi yazdığı taşıyabilir.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from itertools import islice
from urllib.parse import quote, unquote, urlsplit

_MAX_PLAIN = 60  # daha uzun bir adresin içine veri konmuş olabilir
_NOT_IN_URL = r"\s<>\"'`«»“”‘’|"
# "[adres](adres)" ve "adres,adres" iki ayrı adrestir.
_URL = re.compile(rf"https?://(?:(?!\]\(|[,;]https?://)[^{_NOT_IN_URL}])+", re.IGNORECASE)
_BARE = re.compile(rf"(?<![\w@./\\-])(?:[\w-]+\.)+[^\W\d_]{{2,}}(?:/[^{_NOT_IN_URL}]*)?")
_ENDINGS = ".,;:!?*_…"
_OPENING = {")": "(", "]": "[", "}": "{"}
_PRINTABLE = "".join(map(chr, range(33, 127)))
_UNRESERVED = re.compile(r"[\w.~-]", re.ASCII)


def urls_in(text: str) -> list[str]:
    return [_trim(url) for url in _URL.findall(text)]


def _trim(url: str) -> str:
    """Cümlenin noktalaması ve açılışı adreste olmayan kapanış ayracı adrese dahil değildir."""
    unopened = {close: url.count(close) - url.count(opening) for close, opening in _OPENING.items()}
    end = len(url)
    while url[end - 1] in _ENDINGS or unopened.get(url[end - 1], 0) > 0:
        if url[end - 1] in unopened:
            unopened[url[end - 1]] -= 1
        end -= 1
    return url[:end]


def _all_in(text: str) -> list[str]:
    """Kullanıcının yazısındaki adresler; tablo satırındaki "adres,2026" ve "kizilay.org.tr" de."""
    found = [*urls_in(text), *(f"https://{_trim(bare)}" for bare in _BARE.findall(text))]
    cuts = ((url, mark.start()) for url in found for mark in islice(re.finditer("[,;]", url), 10))
    return found + [url[:end] for url, end in cuts]


def is_plain(url: str) -> bool:
    """İçine bilgi sığmayacak kadar kısa ve yalın mı?"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return not (parts.query or parts.fragment or "@" in parts.netloc) and len(unquote(url)) <= _MAX_PLAIN


def _host(url: str) -> str:
    try:
        return urlsplit(url).netloc.lower().removeprefix("www.")
    except ValueError:
        return ""


def _spelled(part: str) -> str:
    """``ı`` ile ``%C4%B1`` birdir. Bilgi kaybolmaz: sunucunun ayırt edebildiği iki adres eşit çıkmaz."""

    def simplest(code: re.Match[str]) -> str:
        character = chr(int(code[1], 16))
        return character if _UNRESERVED.fullmatch(character) else code[0].upper()

    encoded = quote(part, safe=_PRINTABLE, errors="surrogatepass")
    return re.sub(r"%([0-9a-fA-F]{2})", simplest, encoded)


def _key(url: str) -> str:
    """Aynı sayfanın farklı yazılışları birdir: http/https, www, sondaki bölü. # sunucuya gitmez."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    query = f"?{_spelled(parts.query)}" if parts.query else ""
    return _host(url) + _spelled(parts.path).removesuffix("/") + query


class SeenLinks:
    def __init__(self) -> None:
        self._links: set[str] = set()
        self._sites: set[str] = set()  # kullanıcının adını yazdığı siteler
        self._own: set[str] = set()  # modelin dosyaya ya da komuta yazdığı, kullanıcının reddettiği adresler

    def hear(self, text: str) -> None:
        """Kullanıcının mesajı; "hurriyet.com.tr'yi oku" da adres sayılır."""
        urls = _all_in(text)
        self.add(urls)
        self._sites.update(map(_host, urls))

    def add(self, urls: Iterable[str]) -> None:
        self._links.update(map(_key, urls))

    def read(self, text: str) -> None:
        """Kullanıcının dosyası. Modelin yazdığı adres, dosyası kopyalanınca kullanıcının olmaz."""
        self._links |= set(map(_key, _all_in(text))) - self._own

    def disown(self, text: str) -> None:
        self._own |= set(map(_key, _all_in(text))) - self._links

    def has(self, url: str) -> bool:
        return _key(url) in self._links

    def is_named_site(self, url: str) -> bool:
        return _host(url) in self._sites

    def is_front_page(self, url: str) -> bool:
        """Kullanıcının adını yazdığı sitenin ana sayfası; içine bilgi konamaz."""
        return self.is_named_site(url) and "/" not in _key(url) and "?" not in _key(url)
