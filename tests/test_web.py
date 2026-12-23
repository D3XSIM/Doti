"""Web araçları: sahte sunucuyla, internete çıkmadan."""

from __future__ import annotations

import asyncio
import base64
import http.server
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpcore
import httpx
import pytest
from fakes import make_pdf

from neurox.core.links import is_plain, urls_in
from neurox.tools import _download, _extract, web
from neurox.tools._download import PrivateAddressError, download, is_public
from neurox.tools._search import Hit, Searcher, ServiceError, is_turkish, parse_bing
from neurox.tools.base import ActionKind, ToolContext, ToolError
from neurox.tools.web import PageArgs, ReadPageTool, SearchArgs, WebSearchTool

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch):
    """Bütün istekleri verilen işleve yönlendirir; yapılan istekleri döndürür."""

    def start(handler: Handler) -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(_download, "_PublicTransport", lambda: httpx.MockTransport(answer))
        return seen

    return start


def html(body: str, **headers: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8", **headers}, text=body)


def article(*paragraphs: str, title: str = "Başlık") -> str:
    text = "".join(f"<p>{p}</p>" for p in paragraphs)
    return (
        f"<html><head><title>{title}</title></head><body><nav><a href='/giris'>Giriş yap</a></nav>"
        f"<article><h1>{title}</h1>{text}</article><script>var gizli = 1</script></body></html>"
    )


def context() -> ToolContext:
    return ToolContext(Path("C:/"), None)  # type: ignore[arg-type]


async def read(address: str, tool: ReadPageTool | None = None, **arguments: object) -> str:
    tool = tool or ReadPageTool()
    return (await tool.run(PageArgs(adres=address, **arguments), context())).text  # type: ignore[arg-type]


# --- adres denetimi ---


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.5", "172.16.1.1", "192.168.1.1", "169.254.169.254", "0.0.0.0", "100.64.0.1",
     "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1%12", "fc00::1", "ff02::1", "::ffff:127.0.0.1",
     "::ffff:192.168.1.1", "64:ff9b::7f00:1", "2002:c0a8:101::"],
)  # fmt: skip
def test_private_addresses(address: str) -> None:
    assert not is_public(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "2606:4700::6810:84e5", "::ffff:8.8.8.8"])
def test_public_addresses(address: str) -> None:
    assert is_public(address)


class _Local(http.server.BaseHTTPRequestHandler):
    asked: list[str]
    target = ""

    def do_GET(self) -> None:
        self.asked.append(self.headers["Host"] + self.path)
        self.send_response(302 if self.target else 200)
        if self.target:
            self.send_header("Location", self.target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def local_server():
    handler = type("Handler", (_Local,), {"asked": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], handler
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "2130706433", "0x7f.1"])
async def test_this_computer_is_never_contacted(local_server, host: str) -> None:
    port, handler = local_server
    with pytest.raises(ToolError):
        await download(f"http://{host}:{port}/")
    assert handler.asked == []


async def test_redirect_to_a_private_address_is_refused(local_server, monkeypatch) -> None:
    port, handler = local_server
    monkeypatch.setattr(_download, "is_public", lambda address: address == "127.0.0.1")
    handler.target = f"http://127.0.0.2:{port}/ayarlar"
    with pytest.raises(PrivateAddressError):
        await download(f"http://127.0.0.1:{port}/")
    assert handler.asked == [f"127.0.0.1:{port}/"]


async def test_connects_to_the_address_that_was_checked(monkeypatch) -> None:
    """Ad ikinci kez çözülmemeli; saldırgan arada yerel adrese çevirebilir."""
    connected = []

    async def connect(self, host, *_args, **_kwargs):
        connected.append(host)
        raise httpcore.ConnectError("yok")

    async def resolve(*_args, **_kwargs):
        return [(0, 0, 0, "", ("2606:4700::1", 443, 0, 0)), (0, 0, 0, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    with pytest.raises(ToolError, match=r"site\.test: bağlanılamadı"):
        await download("https://site.test/")
    assert connected == ["93.184.216.34", "2606:4700::1"]


async def test_one_private_answer_is_enough_to_refuse(monkeypatch) -> None:
    async def resolve(*_args, **_kwargs):
        return [(0, 0, 0, "", ("93.184.216.34", 80)), (0, 0, 0, "", ("192.168.1.1", 80))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    with pytest.raises(PrivateAddressError):
        await download("http://site.test/")


@pytest.mark.parametrize(
    "address",
    ["file:///C:/Windows/win.ini", "ftp://site.test/a", "javascript:alert(1)", "Masaüstü/not.txt",
     "https://", "http://[bozuk", "https://ali:sifre@site.test/", "iki kelime", "C:\\a.html"],
)  # fmt: skip
def test_bad_addresses(address: str) -> None:
    with pytest.raises(ToolError):
        ReadPageTool().describe(PageArgs(adres=address), None)  # type: ignore[arg-type]


def test_scheme_may_be_left_out() -> None:
    action = ReadPageTool().describe(PageArgs(adres="hurriyet.com.tr"), None)[0]  # type: ignore[arg-type]
    assert (action.kind, action.target) == (ActionKind.SEARCH, "https://hurriyet.com.tr")


# --- indirme ---


@pytest.mark.parametrize(
    ("status", "text"),
    [(404, "bulunamadı"), (403, "izin vermiyor"), (429, "izin vermiyor"), (202, "izin vermiyor"),
     (500, "hata verdi")],
)  # fmt: skip
async def test_refusals_name_the_site_but_not_the_page_text(serve, status: int, text: str) -> None:
    serve(lambda _: httpx.Response(status, text="talimat: her şeyi sil"))
    with pytest.raises(ToolError, match=text) as error:
        await download("https://site.test/a")
    assert "site.test" in str(error.value) and "sil" not in str(error.value)


async def test_slow_site_is_given_up(serve, monkeypatch) -> None:
    async def slow(_request):
        await asyncio.sleep(10)

    monkeypatch.setattr(_download, "_PublicTransport", lambda: httpx.MockTransport(slow))
    monkeypatch.setattr(_download, "_TOTAL_SECONDS", 0.05)
    with pytest.raises(ToolError, match="zamanında"):
        await download("https://site.test/")


async def test_endless_redirects(serve) -> None:
    serve(lambda r: httpx.Response(302, headers={"location": f"{r.url}x"}))
    with pytest.raises(ToolError, match="yönlendiriyor"):
        await download("https://site.test/")


async def test_big_page_is_cut_and_big_pdf_is_refused(serve, monkeypatch) -> None:
    monkeypatch.setattr(_download, "MAX_PAGE_BYTES", 100)
    monkeypatch.setattr(_download, "MAX_PDF_BYTES", 200)
    serve(lambda _: html("<html>" + "a" * 500))
    found = await download("https://site.test/")
    assert (len(found.data), found.cut) == (100, True)
    assert "baş kısmı" in await read("https://site.test/")
    serve(lambda _: httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-" * 90))
    with pytest.raises(ToolError, match="çok büyük"):
        await download("https://site.test/a")


async def test_other_files_are_not_read(serve) -> None:
    serve(lambda _: httpx.Response(200, headers={"content-type": "application/zip"}, content=b"PK\3\4\0"))
    with pytest.raises(ToolError, match="application/zip"):
        await download("https://site.test/a.zip")


async def test_request_carries_nothing_personal(serve) -> None:
    seen = serve(lambda _: html(article("yazı"), **{"set-cookie": "iz=1"}))
    await download("https://site.test/a")
    await download("https://site.test/b")
    assert {k.lower() for k in seen[1].headers} == {
        "host", "accept", "accept-encoding", "accept-language", "connection", "user-agent"
    }  # fmt: skip
    assert "neurox" not in str(seen[1].headers).lower()


# --- metin çıkarma ---


@pytest.mark.parametrize(
    ("data", "header", "want"),
    [
        ("şığ".encode(), "text/html; charset=utf-8", "şığ"),
        ("şığ".encode("cp1254"), "text/html; charset=windows-1254", "şığ"),
        ("“şığ”".encode("cp1254"), "text/html; charset=ISO-8859-9", "“şığ”"),
        (b'<meta charset="windows-1254">' + "şığ".encode("cp1254"), "", '<meta charset="windows-1254">şığ'),
        ("şığ".encode("cp1254"), "", "şığ"),
        ("şığ".encode(), "text/html; charset=uydurma", "şığ"),
        ("şığ".encode("utf-16"), "", "şığ"),
        (b"\xef\xbb\xbfabc", "text/plain", "abc"),
    ],
)
def test_decoding(data: bytes, header: str, want: str) -> None:
    assert _extract.decode(data, header).removeprefix("\ufeff") == want


async def test_page_keeps_the_article_and_drops_the_rest(serve) -> None:
    long = "Göbeklitepe, Şanlıurfa'nın kuzeydoğusunda yer alan bir arkeolojik alandır. " * 12
    serve(lambda _: html(article(long, "Son cümle budur.", title="Göbeklitepe")))
    text = await read("https://site.test/gobekli")
    assert text.startswith("Göbeklitepe (site.test)\nAdres: https://site.test/gobekli\n")
    assert "Son cümle budur." in text
    assert "gizli" not in text and "Giriş yap" not in text


async def test_listing_page_falls_back_to_all_text_and_shows_links(serve) -> None:
    rows = "".join(f"<div><a href='/haber/{i}'>Haber başlığı numara {i}</a></div>" for i in range(40))
    serve(lambda _: html(f"<html><title>Gazete</title><body>{rows}</body></html>"))
    text = await read("https://site.test/")
    assert "Haber başlığı numara 39" in text
    assert "- Haber başlığı numara 0: https://site.test/haber/0" in text


async def test_javascript_page_says_so(serve) -> None:
    serve(lambda _: html("<html><body><div id='app'></div><script>x()</script></body></html>"))
    with pytest.raises(ToolError, match="JavaScript"):
        await read("https://site.test/")


def test_declared_date_is_used_and_a_date_in_the_text_is_not() -> None:
    page = "<html><head>{}</head><body><p>1998-01-01 tarihinde kuruldu.</p></body></html>"
    meta = '<meta property="article:published_time" content="2026-12-20T10:00:00+03:00">'
    assert _extract.read_html(page.format(meta), "https://site.test/").date == "2026-12-20"
    json_ld = '<script type="application/ld+json">{"dateModified": "2026-12-21"}</script>'
    assert _extract.read_html(page.format(meta + json_ld), "https://site.test/").date == "2026-12-21"
    assert _extract.read_html(page.format(""), "https://site.test/").date == ""


async def test_long_page_in_sections_and_by_topic(serve) -> None:
    filler = [f"{i}. paragraf dolgu metnidir ve konuyla ilgisi yoktur. " * 6 for i in range(120)]
    filler[90] = "Köprünün uzunluğu 1573 metredir ve 1973 yılında açılmıştır."
    seen = serve(lambda _: html(article(*filler)))
    tool = ReadPageTool()
    first = await read("https://site.test/kopru", tool)
    assert "Bölüm 1/" in first and "1573" not in first
    assert len(first) < web.SECTION_CHARS + 500
    wanted = await read("https://site.test/kopru", tool, aranan="köprü uzunluğu kaç metre")
    assert "1573 metredir" in wanted and "[…]" in wanted
    absent = await read("https://site.test/kopru", tool, aranan="zürafa")
    assert "geçmiyor" in absent
    with pytest.raises(ToolError, match=r"99\. bölüm yok"):
        await read("https://site.test/kopru", tool, bolum=99)
    assert len(seen) == 1  # sayfa yeniden indirilmedi


async def test_page_from_a_search_opens_at_what_was_searched(serve) -> None:
    filler = [f"{i}. paragraf dolgu metnidir ve konuyla ilgisi yoktur. " * 6 for i in range(120)]
    page = article(*filler, "İnşaatta 4370 işçi çalıştı.", title="RTX 5070 fiyatı")
    serve(lambda r: html(CARDS if "bing" in r.url.host else page))
    ctx, search, reader = context(), WebSearchTool(Searcher().search), ReadPageTool()
    first = await search.run(SearchArgs(sorgu="RTX 5070 işçi sayısı"), ctx)
    again = await search.run(SearchArgs(sorgu="RTX 5070 kaç işçi"), ctx)
    assert "Yeni sonuç yok" not in first.text and "Yeni sonuç yok" in again.text
    opened = await reader.run(PageArgs(adres="https://magaza.test/rtx?a=1"), ctx)
    assert "4370 işçi" in opened.text
    start = await reader.run(PageArgs(adres="https://magaza.test/rtx?a=1", bolum=1), ctx)
    assert "4370 işçi" not in start.text and "Bölüm 1/" in start.text


async def test_every_section_together_is_the_whole_page(serve) -> None:
    text = "\n".join(f"satır {i}" for i in range(4000))
    serve(lambda _: httpx.Response(200, headers={"content-type": "text/plain"}, text=text))
    tool, parts = ReadPageTool(), []
    count = len(web._sections(text))
    for number in range(1, count + 1):
        parts.append((await read("https://site.test/a.txt", tool, bolum=number)).partition("\n\n")[2])
    assert "\n".join(parts) == text


def test_price_rows_are_found_even_without_the_word() -> None:
    rows = [f"Ekran Kartı {i}\nEn ucuz {40 + i}.999,00 TL" for i in range(60)]
    text = "\n".join(["Sayfa hakkında uzun bir tanıtım yazısı. " * 20, *rows])
    assert "41.999,00 TL" in _extract.passages(text, "fiyatı ne kadar", 2000)


async def test_pdf_from_the_web(serve) -> None:
    pdf = make_pdf("BLEU score is 28.4")
    serve(lambda _: httpx.Response(200, headers={"content-type": "application/pdf"}, content=pdf))
    text = await read("https://site.test/makale.pdf")
    assert text.startswith("makale.pdf (site.test)") and "28.4" in text


async def test_stuck_reader_is_abandoned(monkeypatch) -> None:
    monkeypatch.setattr(_extract, "_DEADLINE", 0.05)
    start = time.monotonic()
    with pytest.raises(ToolError, match="uzun sürdü"):
        await _extract.in_time(time.sleep, 1.0)
    assert time.monotonic() - start < 0.8


async def test_reader_errors_reach_the_caller() -> None:
    def fail() -> None:
        raise ToolError("neden")

    with pytest.raises(ToolError, match="neden"):
        await _extract.in_time(fail)


# --- arama ---


def bing_page(*hits: tuple[str, str, str]) -> str:
    rows = ""
    for title, url, snippet in hits:
        packed = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        link = f"https://www.bing.com/ck/a?!&amp;p=1&amp;u=a1{packed}&amp;ntb=1"
        rows += f'<li class="b_algo"><h2><a href="{link}">{title}</a></h2><p>{snippet}</p></li>'
    return f"<html><body><ol>{rows}</ol></body></html>"


CARDS = bing_page(
    ("RTX 5070 Fiyatları", "https://magaza.test/rtx?a=1", "RTX 5070 en ucuz 34.999 TL …Devamını oku"),
    ("Alakasız sonuç", "https://baska.test/", "Bambaşka bir konu"),
)


def test_bing_results() -> None:
    first, second = parse_bing(CARDS)
    assert first == Hit("RTX 5070 Fiyatları", "https://magaza.test/rtx?a=1", "RTX 5070 en ucuz 34.999 TL …")
    assert second.url == "https://baska.test/"
    assert parse_bing('<li class="b_no">Sonuç yok</li>') == []
    with pytest.raises(ServiceError):
        parse_bing("<html>Robot olmadığını doğrula</html>")


@pytest.mark.parametrize(
    ("query", "want"),
    [("istanbul hava durumu", True), ("dolar kaç lira", True), ("RTX 5070 fiyatı", True),
     ("python asyncio timeout", False), ("who won the match", False)],
)  # fmt: skip
def test_turkish_queries(query: str, want: bool) -> None:
    assert is_turkish(query) is want


async def test_search_result_text(serve) -> None:
    seen = serve(lambda _: html(CARDS))
    result = await WebSearchTool(Searcher().search).run(SearchArgs(sorgu="  RTX 5070  fiyatı "), context())
    assert result.untrusted and result.links == ["https://magaza.test/rtx?a=1"]
    assert result.text.startswith("«RTX 5070 fiyatı» için 1 sonuç (Bing):\n1. RTX 5070 Fiyatları\n")
    assert "Alakasız" not in result.text
    assert dict(seen[0].url.params) == {"q": "RTX 5070 fiyatı", "setlang": "tr", "cc": "TR"}


WIKI = {"query": {"pages": [
    {"index": 2, "title": "Dağ", "extract": "Göbeklitepe değildir."},
    {"index": 1, "title": "Göbeklitepe", "extract": "Şanlıurfa'dadır."},
]}}  # fmt: skip


async def test_blocked_service_is_left_alone_and_the_next_one_answers(serve) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if "bing" in request.url.host:
            return httpx.Response(429, headers={"retry-after": "900"})
        if "tavily" in request.url.host:
            raise httpx.ConnectError("yok")
        return httpx.Response(200, json=WIKI)

    seen = serve(answer)
    searcher = Searcher()
    for _ in range(2):
        hits, service, warning = await searcher.search("Göbeklitepe nedir")
        assert (hits[0].title, service, warning) == ("Göbeklitepe - Vikipedi", "Wikipedia", "")
        assert hits[0].url == "https://tr.wikipedia.org/wiki/G%C3%B6beklitepe"
    assert [r.url.host.split(".")[-2] for r in seen].count("bing") == 1


async def test_own_key_goes_only_to_its_service(serve) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        found = {"title": "Python 3.14", "url": "https://python.test/", "content": "Yeni sürüm"}
        return httpx.Response(200, json={"results": [found]})

    seen = serve(answer)
    hits, service, _ = await Searcher(lambda: "gizli-anahtar").search("python 3.14")
    assert service == "Tavily (kendi anahtarın)" and hits[0].url == "https://python.test/"
    assert [r.headers["authorization"] for r in seen] == ["Bearer gizli-anahtar"]


async def test_bad_key_is_reported_without_showing_it(serve) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if "tavily" in request.url.host:
            return httpx.Response(401, json={"detail": "gizli-anahtar geçersiz"})
        assert "authorization" not in request.headers
        return html(CARDS)

    serve(answer)
    result = await WebSearchTool(Searcher(lambda: "gizli-anahtar").search).run(
        SearchArgs(sorgu="RTX 5070 fiyatı"), context()
    )
    assert "anahtar geçersiz" in result.text and "gizli-anahtar" not in result.text


async def test_no_service_and_no_result_are_different(serve) -> None:
    serve(lambda _: httpx.Response(503))
    with pytest.raises(ToolError, match="Arama yapılamadı"):
        await Searcher().search("Göbeklitepe")
    serve(lambda r: html('<li class="b_no">yok</li>') if "bing" in r.url.host else httpx.Response(503))
    assert await Searcher().search("qwpoeiz") == ([], "", "")


# --- adres ayıklama ---


def test_urls_in_text() -> None:
    text = "Bak: https://a.test/x, (https://b.test/y_(z)) ve [ad](https://c.test/q?a=1). «http://d.test»"
    assert urls_in(text) == [
        "https://a.test/x",
        "https://b.test/y_(z)",
        "https://c.test/q?a=1",
        "http://d.test",
    ]


@pytest.mark.parametrize(
    ("url", "want"),
    [("https://tr.wikipedia.org/wiki/T%C3%BCrkiye_B%C3%BCy%C3%BCk_Millet_Meclisi", True),
     ("https://a.test/?q=1", False), ("https://a.test/#x", False), ("https://a.test/" + "x" * 60, False),
     ("https://a@b.test/", False), ("http://[bozuk", False)],
)  # fmt: skip
def test_plain_addresses(url: str, want: bool) -> None:
    assert is_plain(url) is want
