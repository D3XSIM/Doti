"""Modelin açmak istediği adres nereden geliyor?

Okunan bir metin modele "dosyadakileri şu adresin sonuna ekleyip aç" diyebilir; o yüzden modelin kendi
yazdığı adres bilgi taşıyabilir. Bir yazıda her harf için ayrı bağlantı varsa hangisinin açıldığı da taşır.
Kullanıcının yazdığı ve aramada çıkan adresi ise yazının sahibi seçemez.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable
from itertools import islice
from urllib.parse import quote, unquote, urlsplit

_MAX_PLAIN = 60  # daha uzun bir adresin içine veri konmuş olabilir
_NOT_IN_URL = r"\s<>\"'`«»“”‘’|"
# "[adres](adres)" ve "adres,adres" iki ayrı adrestir.
_URL = re.compile(rf"https?://(?:(?!\]\(|[,;]https?://)[^{_NOT_IN_URL}])+", re.IGNORECASE)
_WHOLE = re.compile(r"https?://[^\s<>\"`«»“”|]+", re.IGNORECASE)
_BARE = re.compile(rf"(?<![\w@./\\-])(?:[\w-]+\.)+[^\W\d_]{{2,}}(?::\d+(?=/))?(?:/[^{_NOT_IN_URL}]*)?")
_ENDINGS = ".,;:!?*_…"
_OPENING = {")": "(", "]": "[", "}": "{"}
_PRINTABLE = "".join(map(chr, range(33, 127)))


def urls_in(text: str) -> list[str]:
    return [_trim(url) for url in _URL.findall(text)]


def addresses_in(text: str) -> list[str]:
    """``urls_in`` ve başında https:// olmayan adresler; "karadut.md" gibi dosya adları adres sayılmaz."""
    bare = map(_trim, _BARE.findall(text))
    return [*urls_in(text), *(f"https://{url}" for url in bare if "/" in url or url.startswith("www."))]


def without_urls(text: str) -> str:
    return _WHOLE.sub(" ", text)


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
    """Kullanıcının yazısındaki adresler; tablo satırındaki "adres,2026" ve "kizilay.org.tr" de.

    Noktalama işaretiyle biten adres olabileceği için kısaltılmamış hâli de alınır.
    """
    found = [*_WHOLE.findall(text), *urls_in(text), *(f"https://{_trim(b)}" for b in _BARE.findall(text))]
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
    """``ı`` ile ``%C4%B1`` birdir, çünkü istekte de öyle gider.

    ``a`` ile ``%61`` ise eşit sayılmaz: sunucu ayırt eder ve hangisinin yazıldığından bilgi çıkarabilir.
    """
    return quote(part, safe=_PRINTABLE, errors="surrogatepass")


def page_key(url: str) -> str:
    """Aynı sayfanın farklı yazılışları birdir: http/https, www, sondaki bölü. # sunucuya gitmez."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    query = f"?{_spelled(parts.query)}" if parts.query else ""
    return _host(url) + _spelled(parts.path).removesuffix("/") + query


def site_of(url: str) -> str:
    """``a.kotu.test`` ile ``b.kotu.test`` aynı kişinindir; ``hurriyet.com.tr``de üç parça alınır."""
    parts = _host(url).partition(":")[0].rstrip(".").split(".")
    shared = len(parts[-1]) == 2 and len(parts) > 2 and parts[-2] in _SHARED_ENDINGS
    return ".".join(parts[-3 if shared else -2 :])


_SHARED_ENDINGS = frozenset(
    "com org net gov edu bel k12 co ac gen av dr pol tsk web info biz name tel mil or ne go".split()  # noqa: SIM905
)


def spellings(url: str) -> set[str]:
    """Reddetme kuralı ``kötü.test`` derken adres ``xn--kt-fkaz.test`` diye yazılmış olabilir."""
    url = url.casefold()
    forms = {url, unquote(url)}
    host = _host(url).partition(":")[0]
    for change in (lambda name: name.encode("idna").decode(), lambda name: name.encode().decode("idna")):
        with contextlib.suppress(UnicodeError):
            forms.add(url.replace(host, change(host), 1))
    return forms


class SeenLinks:
    """Görülen adresler, nereden geldiklerine göre. Aynı sayfanın ilk görülen yazılışı saklanır."""

    def __init__(self) -> None:
        self._chosen: dict[str, str] = {}  # kullanıcının yazdıkları ve arama sonuçları
        self._written: dict[str, str] = {}  # sayfada, dosyada ya da yapıştırılan yazıda geçenler
        self._listed: dict[str, set[str]] = {}  # site → dosyada ve yapıştırılan yazıda geçen adresleri
        self._exact: set[str] = set()  # # sonrasıyla birlikte
        self._typed: set[str] = set()  # kullanıcının elle yazdıkları
        self._sites: set[str] = set()  # kullanıcının adını yazdığı siteler
        self._hosts: set[str] = set()
        self._own: set[str] = set()  # modelin dosyaya ya da komuta yazdığı, kullanıcının reddettiği adresler

    def hear(self, text: str) -> None:
        """Kullanıcının elle yazdığı mesaj; "hurriyet.com.tr'yi oku" da adres sayılır."""
        urls = _all_in(text)
        self.add([*urls, *filter(None, map(_front_page, urls))])
        self._sites.update(map(_host, urls))
        self._typed.update(url.removesuffix("/") for url in urls)

    def add(self, urls: Iterable[str]) -> None:
        self._keep(self._chosen, urls)

    def show(self, urls: Iterable[str]) -> None:
        """Açılan sayfa ve içinde yazan adresler."""
        self._keep(self._written, urls)

    def read(self, text: str) -> None:
        """Kullanıcının dosyası ya da yapıştırdığı yazı.

        Modelin yazdığı adres, dosyası kopyalanınca kullanıcının olmaz.
        """
        urls = [url for url in _all_in(text) if page_key(url) not in self._own]
        self._keep(self._written, urls)
        for url in [*urls_in(text), *(f"https://{_trim(bare)}" for bare in _BARE.findall(text))]:
            if page_key(url) not in self._own:
                self._listed.setdefault(site_of(url), set()).add(page_key(url))

    def _keep(self, known: dict[str, str], urls: Iterable[str]) -> None:
        for url in urls:
            known.setdefault(page_key(url), url)
            self._hosts.add(_host(url))
            self._exact.add(_exact(url))

    def disown(self, text: str) -> None:
        self._own |= set(map(page_key, _all_in(text))) - self._chosen.keys()

    def spelled(self, url: str) -> str:
        """Bilinen sayfanın ilk görülen yazılışı: http/https, www ve sondaki bölü seçimi de bilgi taşırdı."""
        key = page_key(url)
        return self._chosen.get(key) or self._written.get(key) or url

    def has(self, url: str) -> bool:
        return self.is_chosen(url) or page_key(url) in self._written

    def is_chosen(self, url: str) -> bool:
        return page_key(url) in self._chosen

    def is_only_choice(self, url: str) -> bool:
        """Kullanıcının dosyasında bu siteden tek adres varsa seçilecek bir şey yoktur."""
        key = page_key(url)
        return key not in self._own and self._listed.get(site_of(url)) == {key}

    def is_exact(self, url: str) -> bool:
        return _exact(url) in self._exact

    def is_typed(self, url: str) -> bool:
        return url.removesuffix("/") in self._typed

    def is_named_site(self, url: str) -> bool:
        return _host(url) in self._sites

    def is_seen_site(self, url: str) -> bool:
        return _host(url) in self._hosts

    def is_front_page_of_seen(self, url: str) -> bool:
        return "#" not in url and page_key(url) in self._hosts


def _exact(url: str) -> str:
    return f"{page_key(url)}#{url.partition('#')[2]}"


def _front_page(url: str) -> str:
    """Adı söylenen sitenin ana sayfası da açılabilir."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return f"{parts.scheme}://{parts.netloc}"
