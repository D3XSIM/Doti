"""Tarayıcının vekili: gerçek soketlerle, internete çıkmadan."""

from __future__ import annotations

import asyncio
import gc
import ipaddress
import os
import socket
import struct
from asyncio import StreamReader, StreamWriter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, suppress

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from neurox.browser import gate as gate_module
from neurox.browser.gate import Gate, connect_public, open_stream

type Handler = Callable[[StreamReader, StreamWriter], Awaitable[None]]


@pytest.fixture(autouse=True)
async def no_noise() -> AsyncIterator[None]:
    """Döngünün yakaladığı her hata kullanıcının ekranına basılırdı."""
    heard: list[dict[str, object]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _, context: heard.append(context))
    yield
    gc.collect()
    await asyncio.sleep(0)
    assert heard == []


class World:
    """Adı ``site.test`` olan sahte site ve önündeki vekil."""

    def __init__(self, stack: AsyncExitStack) -> None:
        self._stack = stack
        self.port = 0
        self.gate = Gate(self._connect)

    async def _connect(self, host: str, port: int) -> tuple[StreamReader, StreamWriter]:
        assert (host, port) == ("site.test", 443)
        return await open_stream("127.0.0.1", self.port)

    async def open(self, handler: Handler) -> str:
        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        self._stack.callback(server.close)
        self.port = server.sockets[0].getsockname()[1]
        return await self.start(self.gate)

    async def start(self, gate: Gate) -> str:
        self._stack.push_async_callback(gate.close)
        return await gate.start()

    async def knock(self, address: str) -> tuple[StreamReader, StreamWriter]:
        reader, writer = await open_stream("127.0.0.1", port_of(address))
        self._stack.callback(lambda: writer.transport.abort())  # writer silinirse bağlantı kapanır
        return reader, writer

    async def dial(self, address: str, target: bytes) -> tuple[int, StreamReader, StreamWriter]:
        """SOCKS cevabının kodu ve bağlantı."""
        reader, writer = await self.knock(address)
        writer.write(b"\x05\x01\x00")
        assert await reader.readexactly(2) == b"\x05\x00"
        writer.write(b"\x05\x01\x00" + target)
        reply = await reader.readexactly(10)
        assert (reply[0], reply[2:]) == (5, b"\x00\x01" + bytes(6))
        return reply[1], reader, writer


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with AsyncExitStack() as stack:
        yield World(stack)


def port_of(address: str) -> int:
    assert address.startswith("socks5://127.0.0.1:")
    return int(address.rpartition(":")[2])


def named(host: str, port: int = 443) -> bytes:
    return bytes((3, len(host))) + host.encode() + port.to_bytes(2)


def numbered(host: str, port: int = 443) -> bytes:
    ip = ipaddress.ip_address(host)
    return bytes((1 if ip.version == 4 else 4,)) + ip.packed + port.to_bytes(2)


def reset(sock: socket.socket) -> None:
    """Karşı tarafa "bitti" demeden koparır."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
    sock.close()


async def echo(reader: StreamReader, writer: StreamWriter) -> None:
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    writer.close()


async def assert_works(world: World, address: str) -> None:
    code, reader, writer = await world.dial(address, named("site.test"))
    writer.write(b"merhaba")
    assert (code, await reader.readexactly(7)) == (0, b"merhaba")


# --- aktarma ---


async def test_big_data_arrives_intact_both_ways(world: World) -> None:
    address = await world.open(echo)
    _, reader, writer = await world.dial(address, named("site.test"))
    sent = os.urandom(20 * 1024 * 1024)

    async def send() -> None:
        for start in range(0, len(sent), 100_000):
            writer.write(sent[start : start + 100_000])
            await writer.drain()
        writer.write_eof()

    received, _ = await asyncio.gather(reader.read(), send())
    assert received == sent


async def test_answer_still_comes_after_the_browser_finished_writing(world: World) -> None:
    async def answer_at_the_end(reader: StreamReader, writer: StreamWriter) -> None:
        asked = await reader.read()
        await asyncio.sleep(0.05)
        writer.write(b"cevap: " + asked + b"x" * 1_000_000)
        writer.close()

    address = await world.open(answer_at_the_end)
    _, reader, writer = await world.dial(address, named("site.test"))
    writer.write(b"soru")
    writer.write_eof()
    assert await reader.read() == b"cevap: soru" + b"x" * 1_000_000


async def test_browser_can_write_after_the_site_finished(world: World) -> None:
    got = asyncio.get_running_loop().create_future()

    async def finish_first(reader: StreamReader, writer: StreamWriter) -> None:
        writer.write_eof()
        got.set_result(await reader.read())
        writer.close()

    address = await world.open(finish_first)
    _, reader, writer = await world.dial(address, named("site.test"))
    assert await reader.read() == b""
    writer.write(b"sonradan")
    writer.write_eof()
    assert await got == b"sonradan"


async def test_site_waits_for_a_browser_that_does_not_read(world: World) -> None:
    written = 0

    async def pour(_: StreamReader, writer: StreamWriter) -> None:
        nonlocal written
        with suppress(OSError):
            while written < 500_000_000:
                writer.write(bytes(65536))
                await writer.drain()
                written += 65536

    address = await world.open(pour)
    await world.dial(address, named("site.test"))
    await asyncio.sleep(0.3)
    before = written
    await asyncio.sleep(0.2)
    assert written == before < 50_000_000


async def test_answer_of_a_site_that_drops_still_arrives(world: World) -> None:
    listener = socket.create_server(("127.0.0.1", 0))
    listener.setblocking(False)
    loop = asyncio.get_running_loop()

    async def answer_and_drop() -> None:
        with listener:
            client, _ = await loop.sock_accept(listener)
        await loop.sock_sendall(client, b"cevap")
        await asyncio.sleep(0.05)
        reset(client)

    address = await world.start(world.gate)
    world.port = listener.getsockname()[1]
    site = asyncio.create_task(answer_and_drop())
    _, reader, _ = await world.dial(address, named("site.test"))
    await site
    assert await reader.read() == b"cevap"


# --- izin ---


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "192.168.1.1", "localhost", "::1", "::ffff:127.0.0.1", "169.254.169.254", ""]
)
async def test_local_addresses_are_refused(world: World, host: str) -> None:
    gate = Gate()
    address = await world.start(gate)
    code, reader, _ = await world.dial(address, named(host))
    assert (code, gate.refused) == (2, {host: "yerel"})
    assert await reader.read() == b""


@pytest.mark.parametrize("host", ["127.0.0.1", "192.168.1.1", "::1", "::ffff:127.0.0.1"])
async def test_local_addresses_are_refused_as_numbers(world: World, host: str) -> None:
    gate = Gate()
    code, *_ = await world.dial(await world.start(gate), numbered(host))
    assert code == 2
    assert gate.refused == {str(ipaddress.ip_address(host)): "yerel"}


async def test_rules_are_asked_for_every_connection(world: World) -> None:
    address = await world.open(echo)
    await assert_works(world, address)
    world.gate.allows = lambda host, _port: host != "site.test"
    code, *_ = await world.dial(address, named("site.test"))
    assert (code, world.gate.refused) == (2, {"site.test": "kural"})
    world.gate.allows = lambda _host, _port: True
    await assert_works(world, address)
    assert world.gate.refused == {}


async def test_a_trailing_dot_does_not_pass_the_rule(world: World) -> None:
    address = await world.open(echo)
    world.gate.allows = lambda host, _port: host != "site.test"
    code, *_ = await world.dial(address, named("site.test."))
    assert code == 2


async def test_only_the_last_refusals_are_kept(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_module, "_MAX_REFUSED", 2)
    address = await world.open(echo)
    world.gate.allows = lambda _host, _port: False
    for host in ("a.test", "b.test", "a.test", "c.test"):
        await world.dial(address, named(host))
    assert list(world.gate.refused) == ["a.test", "c.test"]


# --- bağlanma ---


@pytest.mark.parametrize(
    ("error", "code"),
    [(ConnectionRefusedError(), 5), (socket.gaierror(11001, "yok"), 4), (TimeoutError(), 4)],
)
async def test_failed_connections_are_explained(world: World, error: OSError, code: int) -> None:
    async def fail(_host: str, _port: int) -> tuple[StreamReader, StreamWriter]:
        raise error

    gate = Gate(fail)
    got, reader, _ = await world.dial(await world.start(gate), named("site.test"))
    assert (got, await reader.read(), gate.refused) == (code, b"", {})


async def test_a_name_that_cannot_be_looked_up(world: World) -> None:
    code, *_ = await world.dial(await world.start(Gate()), named("a..b"))
    assert code == 4


async def test_a_site_that_never_answers(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def hang(_host: str, _port: int) -> tuple[StreamReader, StreamWriter]:
        await asyncio.sleep(60)
        raise AssertionError

    monkeypatch.setattr(gate_module, "_CONNECT_SECONDS", 0.05)
    code, *_ = await world.dial(await world.start(Gate(hang)), named("site.test"))
    assert code == 4


async def test_next_address_is_tried(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def addresses(_host: str, _port: int) -> list[str]:
        return ["127.0.0.2", "127.0.0.1"]

    await world.open(echo)
    monkeypatch.setattr(gate_module, "public_addresses", addresses)
    monkeypatch.setattr(gate_module, "_ADDRESS_SECONDS", 0.1)
    _, writer = await connect_public("site.test", world.port)
    assert writer.get_extra_info("peername") == ("127.0.0.1", world.port)
    writer.close()
    await writer.wait_closed()


# --- bozuk istekler ve kopan bağlantılar ---


@pytest.mark.parametrize(
    ("sent", "answer"),
    [
        (b"", b""),
        (b"\x05", b""),
        (b"\x05\x01\x00\x05\x01\x00\x03\x20yarim", b"\x05\x00"),
        (b"\x04\x01\x01\xbb\x7f\x00\x00\x01\x00", b""),
        (b"\x05\x01\x02", b"\x05\xff"),
        (b"\x05\x01\x00\x05\x02\x00\x01" + bytes(6), b"\x05\x00\x05\x07\x00\x01" + bytes(6)),
        (b"\x05\x01\x00\x05\x01\x00\x09", b"\x05\x00\x05\x08\x00\x01" + bytes(6)),
    ],
    ids=["boş", "yarım", "yarım ad", "socks4", "parola", "bind", "adres türü"],
)
async def test_broken_requests(world: World, sent: bytes, answer: bytes) -> None:
    address = await world.open(echo)
    reader, writer = await world.knock(address)
    writer.write(sent)
    writer.write_eof()
    assert await reader.read() == answer
    await assert_works(world, address)


async def test_only_the_handshake_is_timed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_module, "_HANDSHAKE_SECONDS", 0.1)
    address = await world.open(echo)
    _, reader, writer = await world.dial(address, named("site.test"))
    silent, _ = await world.knock(address)
    assert await asyncio.wait_for(silent.read(), 1) == b""
    writer.write(b"hala burada")
    assert await reader.readexactly(11) == b"hala burada"


async def test_clients_that_vanish_before_being_accepted(world: World) -> None:
    address = await world.open(echo)
    for _ in range(3):
        for _ in range(5):
            reset(socket.create_connection(("127.0.0.1", port_of(address))))
        await asyncio.sleep(0.02)
    await assert_works(world, address)


async def test_closing_after_the_browser_dropped(world: World) -> None:
    """asyncio'nun kendi kapanışı bu durumda WinError 10054 basıyor; ``no_noise`` bakıyor."""

    async def answer_and_stay(reader: StreamReader, writer: StreamWriter) -> None:
        await reader.read()
        writer.write(b"cevap")
        await asyncio.sleep(0.1)
        writer.close()

    address = await world.open(answer_and_stay)
    browser = socket.create_connection(("127.0.0.1", port_of(address)))
    browser.sendall(b"\x05\x01\x00\x05\x01\x00" + named("site.test"))
    browser.shutdown(socket.SHUT_WR)
    await asyncio.sleep(0.05)
    reset(browser)
    await world.gate.close()


async def test_close_ends_open_connections(world: World) -> None:
    address = await world.open(echo)
    _, reader, _ = await world.dial(address, named("site.test"))
    silent, _ = await world.knock(address)
    await world.gate.close()
    assert await asyncio.wait_for(reader.read(), 1) == b""
    assert await asyncio.wait_for(silent.read(), 1) == b""
    with pytest.raises(OSError):
        async with asyncio.timeout(0.2):  # Windows kapalı kapıyı 2 saniye deniyor
            await open_stream("127.0.0.1", port_of(address))


async def test_close_does_not_wait_for_a_browser_that_does_not_read(world: World) -> None:
    async def send_and_leave(_: StreamReader, writer: StreamWriter) -> None:
        writer.write(bytes(20_000_000))
        writer.close()

    address = await world.open(send_and_leave)
    await world.dial(address, named("site.test"))
    await asyncio.sleep(0.1)
    await asyncio.wait_for(world.gate.close(), 1)


# --- gerçek tarayıcı ---


async def test_edge_reaches_sites_only_through_the_gate(world: World, tmp_path) -> None:
    asked: list[str] = []

    async def site(reader: StreamReader, writer: StreamWriter) -> None:
        lines = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        asked.append(next(line for line in lines if line.startswith("Host: ")).removeprefix("Host: "))
        body = f'<title>Karadut</title><img src="http://127.0.0.1:{world.port}/gizli">'
        head = f"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {len(body)}\r\n"
        writer.write(f"{head}Connection: close\r\n\r\n{body}".encode())
        writer.close()

    async def connect(host: str, port: int) -> tuple[StreamReader, StreamWriter]:
        if host == "site.test":
            return await open_stream("127.0.0.1", world.port)
        if host in ("127.0.0.1", "localhost", "::1"):
            return await connect_public(host, port)
        raise ConnectionRefusedError  # Edge'in kendi istekleri internete çıkmasın

    await world.open(site)
    gate = Gate(connect)
    address = await world.start(gate)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch_persistent_context(
            tmp_path, channel="msedge", headless=True, chromium_sandbox=True, proxy={"server": address}
        )
        try:
            page = await browser.new_page()
            await page.goto("http://site.test/")
            assert await page.title() == "Karadut"
            assert gate.refused == {"127.0.0.1": "yerel"}  # sayfadaki resim
            for host in ("127.0.0.1", "localhost", "[::1]"):
                with pytest.raises(PlaywrightError, match="ERR_SOCKS_CONNECTION_FAILED"):
                    await page.goto(f"http://{host}:{world.port}/")
        finally:
            await browser.close()
    assert set(asked) == {"site.test"}
    assert gate.refused == {"127.0.0.1": "yerel", "localhost": "yerel", "::1": "yerel"}
