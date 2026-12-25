"""Tarayıcının bütün trafiğinin geçtiği yerel SOCKS5 vekili.

Bir sayfa ya da kandırılmış model modemi, yerel ağdaki cihazları veya bu bilgisayardaki bir programı
açamasın diye sunucu adını vekil çözer ve yalnızca herkese açık adreslere bağlanır. Denetim bağlanılan
IP'de yapılır; adın sonradan yerel bir adrese çevrilmesi (DNS rebinding) işe yaramaz.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
from asyncio import StreamReader, StreamWriter
from collections.abc import AsyncIterator, Callable, Coroutine

from neurox.browser.types import Connector
from neurox.tools._download import PrivateAddressError, public_addresses

_HANDSHAKE_SECONDS = 10.0
_ADDRESS_SECONDS = 8.0
_CONNECT_SECONDS = 25.0  # Edge vekilin cevabını 30 saniye bekliyor; hata kodu ondan önce gitmeli
_CHUNK = 64 * 1024
_MAX_REFUSED = 500

_OPENED = 0
_FORBIDDEN = 2
_UNREACHABLE = 4
_CONNECTION_REFUSED = 5
_ONLY_CONNECT = 7
_UNKNOWN_ADDRESS_TYPE = 8


class _Refusal(Exception):
    """Tarayıcıya ``answer`` gönderilip bağlantı kapatılır."""

    def __init__(self, answer: bytes) -> None:
        super().__init__(answer)
        self.answer = answer


class _Protocol(asyncio.StreamReaderProtocol):
    """Soketi asyncio'dan önce kapatır.

    Karşı taraf bağlantıyı koparmışsa asyncio'nun Windows'taki kapanışı WinError 10054 ile yarıda kalıyor:
    ekrana hata basılıyor, soket de açık kalıyor.
    """

    def __init__(self, reader: StreamReader, sock: socket.socket) -> None:
        super().__init__(reader)
        self._socket = sock

    def connection_lost(self, exc: Exception | None) -> None:
        super().connection_lost(exc)
        with contextlib.suppress(OSError):
            self._socket.shutdown(socket.SHUT_RDWR)
        self._socket.close()


async def _streams(sock: socket.socket) -> tuple[StreamReader, StreamWriter]:
    loop = asyncio.get_running_loop()
    reader = StreamReader()
    protocol = _Protocol(reader, sock)
    transport, _ = await loop.create_connection(lambda: protocol, sock=sock)
    return reader, StreamWriter(transport, protocol, reader, loop)


async def open_stream(address: str, port: int) -> tuple[StreamReader, StreamWriter]:
    """Adresi denetlemeden bağlanır; ``address`` ad değil IP olmalı."""
    sock = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        await asyncio.get_running_loop().sock_connect(sock, (address, port))
        return await _streams(sock)
    except BaseException:
        sock.close()
        raise


async def connect_public(host: str, port: int) -> tuple[StreamReader, StreamWriter]:
    """Yerel ağa ya da bu bilgisayara çıkan adda ``PrivateAddressError``."""
    addresses = await public_addresses(host, port)
    for address in addresses[:-1]:
        with contextlib.suppress(OSError):
            async with asyncio.timeout(_ADDRESS_SECONDS):
                return await open_stream(address, port)
    return await open_stream(addresses[-1], port)


class Gate:
    def __init__(self, connect: Connector = connect_public) -> None:
        self.allows: Callable[[str, int], bool] = lambda _host, _port: True
        self.refused: dict[str, str] = {}  # sunucu adı → "yerel" ya da "kural"
        self._connect = connect
        self._listener: socket.socket | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> str:
        """Tarayıcıya verilecek vekil adresi."""
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._listener.setblocking(False)
        self._spawn(self._accept(self._listener))
        return f"socks5://127.0.0.1:{self._listener.getsockname()[1]}"

    async def close(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._listener:
            self._listener.close()

    def _spawn(self, work: Coroutine[None, None, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _accept(self, listener: socket.socket) -> None:
        # asyncio.start_server olmaz: sırada beklerken kopan tek bir bağlantı Windows'ta dinlemeyi bitiriyor.
        # Aynı kopuş sock_accept'te hata bastığı için bekleyenler önce doğrudan alınır.
        loop = asyncio.get_running_loop()
        while True:
            try:
                try:
                    client, _ = listener.accept()
                except BlockingIOError:
                    client, _ = await loop.sock_accept(listener)
            except OSError:
                await asyncio.sleep(0)
                continue
            client.setblocking(False)
            self._spawn(self._serve(client))

    async def _serve(self, client: socket.socket) -> None:
        reader, writer = await _streams(client)
        async with _held(writer):
            try:
                async with asyncio.timeout(_HANDSHAKE_SECONDS):
                    host, port = await _requested(reader, writer)
                remote_reader, remote_writer = await self._open(host, port)
            except _Refusal as refusal:
                writer.write(refusal.answer)
                return
            async with _held(remote_writer):
                writer.write(_reply(_OPENED))
                async with asyncio.TaskGroup() as both:
                    both.create_task(_pump(reader, remote_writer))
                    both.create_task(_pump(remote_reader, writer))

    async def _open(self, host: str, port: int) -> tuple[StreamReader, StreamWriter]:
        if not self.allows(host.removesuffix("."), port):  # "site.com." ile "site.com" aynı sunucu
            raise self._refuse(host, "kural")
        try:
            async with asyncio.timeout(_CONNECT_SECONDS):
                streams = await self._connect(host, port)
        except PrivateAddressError:
            raise self._refuse(host, "yerel") from None
        except ConnectionRefusedError:
            raise _Refusal(_reply(_CONNECTION_REFUSED)) from None
        except (OSError, ValueError):  # ValueError: "a..b" gibi çözülemeyecek ad
            raise _Refusal(_reply(_UNREACHABLE)) from None
        self.refused.pop(host, None)
        return streams

    def _refuse(self, host: str, reason: str) -> _Refusal:
        self.refused.pop(host, None)  # yeniden reddedilen ad sona geçsin, en eskisi silinsin
        self.refused[host] = reason
        if len(self.refused) > _MAX_REFUSED:
            del self.refused[next(iter(self.refused))]
        return _Refusal(_reply(_FORBIDDEN))


def _reply(code: int) -> bytes:
    return bytes((5, code, 0, 1, 0, 0, 0, 0, 0, 0))


async def _requested(reader: StreamReader, writer: StreamWriter) -> tuple[str, int]:
    """El sıkışması; tarayıcının bağlanmak istediği sunucu ve kapı."""
    version, count = await reader.readexactly(2)
    if version != 5:
        raise _Refusal(b"")
    if 0 not in await reader.readexactly(count):  # 0: parolasız
        raise _Refusal(b"\x05\xff")
    writer.write(b"\x05\x00")
    _, command, _, kind = await reader.readexactly(4)
    if kind == 1:
        host = str(ipaddress.IPv4Address(await reader.readexactly(4)))
    elif kind == 3:
        length = await reader.readexactly(1)
        host = (await reader.readexactly(length[0])).decode("ascii", "replace")
    elif kind == 4:
        host = str(ipaddress.IPv6Address(await reader.readexactly(16)))
    else:
        raise _Refusal(_reply(_UNKNOWN_ADDRESS_TYPE))
    port = int.from_bytes(await reader.readexactly(2))
    if command != 1:
        raise _Refusal(_reply(_ONLY_CONNECT))
    return host, port


async def _pump(source: StreamReader, target: StreamWriter) -> None:
    while data := await source.read(_CHUNK):
        target.write(data)
        await target.drain()
    target.write_eof()


@contextlib.asynccontextmanager
async def _held(writer: StreamWriter) -> AsyncIterator[None]:
    """Kopan bağlantı hata sayılmaz. Çıkışta yazılanların gitmesi beklenir; iptal edildiyse beklenmez."""
    try:
        with contextlib.suppress(OSError, EOFError):
            yield
        with contextlib.suppress(OSError):
            writer.close()
            await writer.wait_closed()
    finally:
        writer.transport.abort()
