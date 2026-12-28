"""İnternetten sayfa indirme. Yalnızca herkese açık adreslere bağlanılır.

Model bir sayfada yazan talimata uyup modemin ya da bu bilgisayardaki bir programın adresini açmak
isteyebilir. Denetim bağlanılan IP'de yapılır: ad çözme ile bağlantı arasında adres değiştirilemez,
yönlendirmeler de aynı denetimden geçer.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import zlib
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpcore
import httpx

from doti.core.language import accepted, t
from doti.tools.base import ToolError

MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 30 * 1024 * 1024
_TOTAL_SECONDS = 30.0
_MAX_REDIRECTS = 8
_HEADERS = {
    # Tarayıcı taklidi yapılmaz: Wikipedia taklidi geri çeviriyor, denenen öteki siteler ayrım yapmıyor.
    "User-Agent": "Mozilla/5.0 (compatible; LocalAssistant/1.0)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Encoding": "gzip, deflate",
}
_READABLE = {"gzip", "x-gzip", "deflate"}
_PACKINGS = _READABLE | {"br", "zstd", "compress", "x-compress"}
_TEXT_TYPES = ("text/", "json", "xml", "yaml", "javascript")


class PrivateAddressError(ToolError):
    pass


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_INTERNET_V6 = ipaddress.ip_network("2000::/3")


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):  # içinde IPv4 adresi taşıyanlar: ::ffff:127.0.0.1
        nat64 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip in _NAT64 else None
        ip = ip.ipv4_mapped or ip.sixtofour or nat64 or ip
        if ip.version == 6 and ip not in _INTERNET_V6:
            return False
    return ip.is_global and not ip.is_multicast


async def public_addresses(host: str, port: int) -> list[str]:
    """Adın adresleri, denenecekleri sırayla. Biri bile herkese açık değilse ``PrivateAddressError``."""
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    # IPv4 önce: IPv6'sı bozuk ağda her sayfa zaman aşımını beklerdi.
    addresses = sorted({str(info[4][0]) for info in found}, key=lambda a: (":" in a, a))
    if not addresses or not all(map(is_public, addresses)):
        raise PrivateAddressError
    return addresses


class _PublicOnly(httpcore.AnyIOBackend):
    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - üst sınıfın imzası
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            addresses = await public_addresses(host, port)
        except OSError as error:
            raise httpcore.ConnectError(str(error)) from error
        for address in addresses[:-1]:
            try:
                return await super().connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                continue
        return await super().connect_tcp(addresses[-1], port, timeout, local_address, socket_options)


class _PublicTransport(httpx.AsyncHTTPTransport):
    def __init__(self) -> None:
        super().__init__(http2=True)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(), http2=True, network_backend=_PublicOnly()
        )


def open_client() -> httpx.AsyncClient:
    """Her istek için yenisi açılır; siteler arasında çerez taşınmaz."""
    return httpx.AsyncClient(
        transport=_PublicTransport(),
        headers=_HEADERS | {"Accept-Language": accepted()},
        timeout=15.0,
        follow_redirects=True,
        max_redirects=_MAX_REDIRECTS,
    )


@dataclass(frozen=True, slots=True)
class Download:
    url: str  # yönlendirmelerden sonraki adres
    kind: str  # "html", "pdf" ya da "metin"
    data: bytes
    content_type: str = ""
    cut: bool = False  # sınıra takıldı, sonu eksik


type Downloader = Callable[[str, Callable[[str], bool]], Awaitable[Download]]


async def download(url: str, may_visit: Callable[[str], bool] = lambda _: True) -> Download:
    """``may_visit`` yönlendirilen her adres için sorulur.

    Hata metinlerinde yalnızca istenen sitenin adı geçer; sunucunun yazdığı hiçbir şey modele gitmez.
    """
    host = urlsplit(url).hostname or url
    try:
        async with asyncio.timeout(_TOTAL_SECONDS), open_client() as client:
            return await _get(client, url, host, may_visit)
    except PrivateAddressError:
        raise PrivateAddressError(
            t(
                "{host} bu bilgisayarda ya da yerel ağda; web araçları yalnızca internetteki sayfaları açar.",
                host=host,
            )
        ) from None
    except (TimeoutError, httpx.TimeoutException):
        raise ToolError(t("{host} zamanında yanıt vermedi. Başka bir kaynak dene.", host=host)) from None
    except httpx.TooManyRedirects:
        raise ToolError(
            t("{host} sürekli başka adrese yönlendiriyor. Başka bir kaynak dene.", host=host)
        ) from None
    except httpx.ConnectError as error:
        why = t("güvenlik sertifikası doğrulanamadı") if "CERTIFICATE" in str(error) else t("bağlanılamadı")
        raise ToolError(
            t("{host}: {why}. Adresi denetle ya da başka bir kaynak dene.", host=host, why=why)
        ) from None
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as error:
        raise ToolError(
            t("{host} okunamadı ({name}). Başka bir kaynak dene.", host=host, name=type(error).__name__)
        ) from None


async def _get(client: httpx.AsyncClient, url: str, host: str, may_visit: Callable[[str], bool]) -> Download:
    request = client.build_request("GET", url)
    for _ in range(_MAX_REDIRECTS + 1):
        response = await client.send(request, stream=True, follow_redirects=False)
        try:
            if not response.next_request:
                return await _receive(response, host)
            request = response.next_request  # yönlendiren cevabın gövdesi indirilmez, sınırsız olabilir
            if not may_visit(str(request.url)):
                raise ToolError(
                    t("{host}, izin kurallarının kapsadığı bir siteye yönlendiriyor; açılmadı.", host=host)
                )
        finally:
            await response.aclose()
    raise httpx.TooManyRedirects(t("çok fazla yönlendirme"), request=request)


async def _receive(response: httpx.Response, host: str) -> Download:
    if not response.is_success or response.status_code == 202:  # 202: "robot musun" sayfası
        raise ToolError(_refusal(response.status_code, host))
    address = str(response.url)
    content_type = response.headers.get("content-type", "").lower()
    limit = MAX_PDF_BYTES if "pdf" in content_type or _looks_like_pdf(address) else MAX_PAGE_BYTES
    data = await _unpacked(response, limit + 1)
    cut = len(data) > limit
    kind = _kind(data[:1024], content_type)
    if not kind:
        raise ToolError(
            t(
                "{host}: bu adres bir sayfa değil ({content_type}), okunamaz.",
                host=host,
                content_type=_file_type(content_type),
            )
        )
    if kind == "pdf" and cut:
        raise ToolError(
            t("{host}: PDF çok büyük (sınır {size} MB).", host=host, size=MAX_PDF_BYTES // 1024**2)
        )
    return Download(address, kind, data[:limit], content_type, cut)


async def _unpacked(response: httpx.Response, limit: int) -> bytes:
    """Gövdenin en çok ``limit`` baytı.

    httpx'in kendi açıcısı kullanılmaz: birkaç yüz baytlık sıkıştırılmış cevap yüzlerce MB'a açılabiliyor.
    """
    # Sıkıştırmadığı hâlde "utf-8" ya da "none" yazan sunucular var; yalnızca bilinen adlara bakılır.
    named = re.findall(r"[\w-]+", response.headers.get("content-encoding", "").lower())
    packings = [name for name in named if name in _PACKINGS]
    if len(packings) > 1 or not _READABLE.issuperset(packings):
        raise httpx.DecodingError(t("desteklenmeyen sıkıştırma"))
    unpacker = None
    data = bytearray()
    async for chunk in response.stream:  # type: ignore[union-attr]
        if not packings:
            data += chunk[: limit - len(data)]
        elif chunk:
            unpacker = unpacker or _unpacker(chunk)
            try:
                data += unpacker.decompress(chunk, limit - len(data))
            except zlib.error as error:
                raise httpx.DecodingError(str(error)) from None
        if len(data) >= limit:
            break
    return bytes(data)


def _unpacker(start: bytes):
    """ "deflate" diyen sunucuların bir kısmı zlib başlığını yazmaz."""
    has_header = start[:1] in (b"\x1f", b"\x78")
    return zlib.decompressobj(wbits=47 if has_header else -15)


def _looks_like_pdf(url: str) -> bool:
    return urlsplit(url).path.lower().endswith(".pdf")


def _kind(start: bytes, content_type: str) -> str:
    head = start.lstrip().lower()
    if head.startswith(b"%pdf-"):
        return "pdf"
    if "html" in content_type or head.startswith((b"<!doctype html", b"<html")):
        return "html"
    # Word ve Excel dosyasının türünde de "xml" geçer; içinde sıfır baytı olan yazı değildir.
    is_utf16 = "utf-16" in content_type or start.startswith((b"\xff\xfe", b"\xfe\xff"))
    is_binary = b"\0" in start and not is_utf16
    if not is_binary and (not content_type or any(name in content_type for name in _TEXT_TYPES)):
        return "metin"
    return ""


def _file_type(content_type: str) -> str:
    names = {
        "image/": t("resim"), "video/": t("video"), "audio/": t("ses"),
        "zip": t("arşiv"), "compressed": t("arşiv"),
        "officedocument": t("Office belgesi"), "msword": t("Office belgesi"), "ms-excel": t("Office belgesi"),
    }  # fmt: skip
    return next((name for part, name in names.items() if part in content_type), t("başka tür bir dosya"))


def _refusal(status: int, host: str) -> str:
    if status in (404, 410):
        return t(
            "Sayfa bulunamadı ({host}, HTTP {status}). Adresi tahmin etme; web_ara ile ara.",
            host=host,
            status=status,
        )
    if status in (202, 401, 402, 403, 429, 451, 503):
        return t(
            "{host} otomatik okumaya izin vermiyor (HTTP {status}). Yeniden deneme, başka bir kaynak aç.",
            host=host,
            status=status,
        )
    return t("{host} hata verdi (HTTP {status}). Başka bir kaynak dene.", host=host, status=status)
