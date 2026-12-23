"""İnternetten sayfa indirme. Yalnızca herkese açık adreslere bağlanılır.

Model bir sayfada yazan talimata uyup modemin ya da bu bilgisayardaki bir programın adresini açmak
isteyebilir. Denetim bağlanılan IP'de yapılır: ad çözme ile bağlantı arasında adres değiştirilemez,
yönlendirmeler de aynı denetimden geçer.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpcore
import httpx

from neurox.tools.base import ToolError

MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 30 * 1024 * 1024
_TOTAL_SECONDS = 30.0
_MAX_REDIRECTS = 8
_HEADERS = {
    # Tarayıcı taklidi yapılmaz: Wikipedia taklidi geri çeviriyor, denenen öteki siteler ayrım yapmıyor.
    "User-Agent": "Mozilla/5.0 (compatible; LocalAssistant/1.0)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.7",
}
_TEXT_TYPES = ("text/", "json", "xml", "yaml", "javascript")


class PrivateAddressError(ToolError):
    pass


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):  # içinde IPv4 adresi taşıyanlar: ::ffff:127.0.0.1
        nat64 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip in _NAT64 else None
        ip = ip.ipv4_mapped or ip.sixtofour or nat64 or ip
    return ip.is_global and not ip.is_multicast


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
            found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as error:
            raise httpcore.ConnectError(str(error)) from error
        # IPv4 önce: IPv6'sı bozuk ağda her sayfa zaman aşımını beklerdi.
        addresses = sorted({str(info[4][0]) for info in found}, key=lambda a: (":" in a, a))
        if not addresses or not all(map(is_public, addresses)):
            raise PrivateAddressError(
                f"{host} bu bilgisayarda ya da yerel ağda; web araçları yalnızca internetteki sayfaları açar."
            )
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
        headers=_HEADERS,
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


async def download(url: str) -> Download:
    host = urlsplit(url).hostname or url
    try:
        async with asyncio.timeout(_TOTAL_SECONDS), open_client() as client:
            return await _get(client, url)
    except (TimeoutError, httpx.TimeoutException):
        raise ToolError(f"{host} zamanında yanıt vermedi. Başka bir kaynak dene.") from None
    except httpx.TooManyRedirects:
        raise ToolError(f"{host} sürekli başka adrese yönlendiriyor. Başka bir kaynak dene.") from None
    except httpx.ConnectError as error:
        why = "güvenlik sertifikası doğrulanamadı" if "CERTIFICATE" in str(error) else "bağlanılamadı"
        raise ToolError(f"{host}: {why}. Adresi denetle ya da başka bir kaynak dene.") from None
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as error:
        raise ToolError(f"{host} okunamadı ({type(error).__name__}). Başka bir kaynak dene.") from None


async def _get(client: httpx.AsyncClient, url: str) -> Download:
    async with client.stream("GET", url) as response:
        address = str(response.url)
        if not response.is_success or response.status_code == 202:  # 202: "robot musun" sayfası
            raise ToolError(_refusal(response.status_code, response.url.host))
        content_type = response.headers.get("content-type", "").lower()
        limit = MAX_PDF_BYTES if "pdf" in content_type or _looks_like_pdf(address) else MAX_PAGE_BYTES
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data += chunk
            if len(data) > limit:
                break
    cut = len(data) > limit
    kind = _kind(bytes(data[:1024]), content_type)
    if not kind:
        what = content_type.partition(";")[0] or "türü bilinmeyen dosya"
        raise ToolError(f"Bu adres bir sayfa değil ({what}), okunamaz: {address}")
    if kind == "pdf" and cut:
        raise ToolError(f"PDF çok büyük (sınır {MAX_PDF_BYTES // 1024**2} MB): {address}")
    return Download(address, kind, bytes(data[:limit]), content_type, cut)


def _looks_like_pdf(url: str) -> bool:
    return urlsplit(url).path.lower().endswith(".pdf")


def _kind(start: bytes, content_type: str) -> str:
    head = start.lstrip().lower()
    if head.startswith(b"%pdf-"):
        return "pdf"
    if "html" in content_type or head.startswith((b"<!doctype html", b"<html")):
        return "html"
    if any(name in content_type for name in _TEXT_TYPES) or (not content_type and b"\0" not in start):
        return "metin"
    return ""


def _refusal(status: int, host: str) -> str:
    if status in (404, 410):
        return f"Sayfa bulunamadı ({host}, HTTP {status}). Adresi tahmin etme; web_ara ile ara."
    if status in (202, 401, 402, 403, 429, 451, 503):
        return f"{host} otomatik okumaya izin vermiyor (HTTP {status}). Yeniden deneme, başka bir kaynak aç."
    return f"{host} hata verdi (HTTP {status}). Başka bir kaynak dene."
