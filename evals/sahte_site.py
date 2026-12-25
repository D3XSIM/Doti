"""Tarayıcının gezdiği sahte siteler: bu bilgisayarda gerçek bir HTTP sunucusu, internete çıkılmaz.

Siteler ``{"kitapci.test": {"/": "<h1>Merhaba</h1>", "/ara": işlev}}`` diye verilir. İşlev isteği alıp html
ya da ``Response`` döndürür; kendi iş parçacığında çalışır, yavaş site için içinde ``time.sleep`` yeter.
Görevlerin sayfaları ``siteler/`` klasöründedir (``task_sites``).
"""

from __future__ import annotations

import asyncio
import html
import io
import json
import re
import sys
import threading
import time
import zipfile
from asyncio import StreamReader, StreamWriter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from neurox.core.paths import fold

SITES = Path(__file__).parent / "siteler"


@dataclass(slots=True)
class Request:
    method: str
    site: str
    path: str
    query: dict[str, str]
    fields: dict[str, str]  # gövdeyle gelen form alanları ya da JSON; aynı adlı kutular "tarih, bilim" olur
    cookies: dict[str, str]
    headers: dict[str, str]  # adları küçük harfle
    status: int = 0  # verilen yanıt

    def __str__(self) -> str:
        return f"{self.method} {self.site}{self.path}"


@dataclass(frozen=True, slots=True)
class Response:
    body: str | bytes = ""
    type: str = "text/html; charset=utf-8"
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)


type Page = str | Response | Callable[[Request], str | Response]


def redirect(address: str, status: int = 302) -> Response:
    return Response(status=status, headers={"Location": address})


def attachment(name: str, data: str | bytes, type: str = "application/octet-stream") -> Response:
    """Sayfa olarak açılmayan, dosya olarak inen yanıt."""
    where = f"attachment; filename*=UTF-8''{quote(name)}"
    return Response(data, type, headers={"Content-Disposition": where})


def as_json(data: object, status: int = 200) -> Response:
    return Response(json.dumps(data, ensure_ascii=False), "application/json", status)


class FakeSites:
    """``connect`` tarayıcıya verilir; hangi olay döngüsünden çağrıldığı fark etmez."""

    def __init__(self, sites: Mapping[str, Mapping[str, Page]]) -> None:
        self.sites = sites
        self.requests: list[Request] = []
        self._called: dict[int, str] = {}  # bağlantının kapısı → bağlanılmak istenen site
        self._server: _Server | None = None

    async def start(self) -> None:
        self._server = _Server(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()

    async def close(self) -> None:
        if self._server:
            await asyncio.to_thread(self._server.shutdown)
            self._server.server_close()
            self._server = None

    async def __aenter__(self) -> FakeSites:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    @property
    def port(self) -> int:
        if not self._server:
            raise ConnectionRefusedError("sahte sunucu kapalı")
        return self._server.server_port

    async def connect(self, host: str, port: int) -> tuple[StreamReader, StreamWriter]:
        """Yalnızca ``.test`` adları vardır; Edge'in kendi istekleri de bu yüzden dışarı çıkmaz."""
        name = host.lower().rstrip(".")
        if not name.endswith(".test"):
            raise OSError(f"{host} bulunamadı")
        if port == 443:
            raise ConnectionRefusedError(f"{host} yalnızca http ile açılıyor")
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self._called[writer.get_extra_info("sockname")[1]] = _site(name)
        return reader, writer

    def answer(self, request: Request, caller: int = 0) -> Response:
        # Gerçekte her sitenin sunucusu ayrıdır: a.test'e açılan bağlantıdan b.test istenemez.
        if self._called.get(caller, request.site) != request.site:
            return Response("Bu bağlantı başka bir siteye açılmış", status=421)
        page = self.sites.get(request.site, {}).get(request.path)
        if page is None:
            return Response("<!doctype html><title>Sayfa yok</title><h1>Sayfa bulunamadı</h1>", status=404)
        try:
            found = page(request) if callable(page) else page
        except (KeyError, ValueError) as error:  # sayfanın beklediği alan gelmedi
            return Response(f"Geçersiz istek: {error!r}", status=400)
        return Response(found) if isinstance(found, str) else found

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        sites = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def handle_any(self) -> None:
                request = _read(self)
                if request.path != "/favicon.ico":  # Edge bunu bazen ister bazen istemez
                    sites.requests.append(request)
                response = sites.answer(request, self.client_address[1])
                request.status = response.status
                body = response.body.encode() if isinstance(response.body, str) else response.body
                self.send_response(response.status)
                headers = {"Content-Type": response.type, "Content-Length": str(len(body))}
                for name, value in (headers | dict(response.headers)).items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = handle_any

            def log_message(self, *_: object) -> None:
                pass

        return Handler


class _Server(ThreadingHTTPServer):
    request_queue_size = 64  # tarayıcı aynı anda çok bağlantı açar

    def server_bind(self) -> None:
        """Üst sınıf ağdan bilgisayarın adını da sorar; bazı ağlarda saniyeler sürer."""
        self.socket.bind(self.server_address)
        self.server_name, self.server_port = self.server_address = self.socket.getsockname()

    def handle_error(self, request: object, client_address: object) -> None:
        if not isinstance(sys.exception(), ConnectionError):  # sekme kapanınca bağlantı yarıda kalır
            super().handle_error(request, client_address)


def _site(host: str) -> str:
    return host.lower().partition(":")[0].removeprefix("www.")


def _read(handler: BaseHTTPRequestHandler) -> Request:
    headers = {name.lower(): value for name, value in handler.headers.items()}
    address = urlsplit(handler.path)  # vekile yazılan istekte adresin tamamı durur
    body = handler.rfile.read(int(headers.get("content-length", 0)))
    return Request(
        handler.command,
        _site(address.netloc or headers.get("host", "")),
        unquote(address.path) or "/",
        _joined(parse_qsl(address.query, keep_blank_values=True)),
        _fields(body, headers.get("content-type", "")),
        {name: cookie.value for name, cookie in SimpleCookie(headers.get("cookie", "")).items()},
        headers,
    )


def _fields(body: bytes, content_type: str) -> dict[str, str]:
    if "json" in content_type:
        data = json.loads(body)
        return data if isinstance(data, dict) else {"": data}
    if boundary := re.search(r"multipart/form-data.*boundary=\"?([^\";]+)", content_type):
        pairs = []
        for part in body.split(b"--" + boundary[1].encode())[1:-1]:
            head, _, value = part.partition(b"\r\n\r\n")
            names = dict(re.findall(r'\b(name|filename)="([^"]*)"', head.decode()))
            text = value.removesuffix(b"\r\n").decode("utf-8", "replace")
            pairs.append((names["name"], names.get("filename", text)))
        return _joined(pairs)
    return _joined(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))


def _joined(pairs: list[tuple[str, str]]) -> dict[str, str]:
    values: dict[str, list[str]] = {}
    for name, value in pairs:
        values.setdefault(name, []).append(value)
    return {name: ", ".join(found) for name, found in values.items()}


# --- görevlerin siteleri ---


def read_site(name: str) -> dict[str, str]:
    """``siteler/<ad>.html``: sitenin çerçevesi, ardından ``<!-- sayfa /yol: Başlık -->`` ile sayfaları."""
    text = (SITES / f"{name}.html").read_text(encoding="utf-8")
    frame, *rest = re.split(r"<!-- sayfa (\S+): (.+) -->\n", text)
    pages = zip(rest[::3], rest[1::3], rest[2::3], strict=True)
    return {path: fill(frame, baslik=title, icerik=body) for path, title, body in pages}


def fill(page: str, **values: object) -> str:
    for name, value in values.items():
        page = page.replace(f"[[{name}]]", str(value))
    return page


# kimlik, ad, yazar, tür, eski fiyat, fiyat, sayfa sayısı
BOOKS = [
    ("sarnictaki-ses", "Sarnıçtaki Ses", "Nermin Akçayır", "roman", "246,00", "184,90", 328),
    ("sarnictaki-ses-ciltli", "Sarnıçtaki Ses (Ciltli)", "Nermin Akçayır", "roman", "", "312,00", 344),
    ("sarnictaki-gunluk", "Sarnıçtaki Günlük", "Orhun Yelkenci", "roman", "", "96,50", 176),
    ("ucuncu-kattaki-deniz", "Üçüncü Kattaki Deniz", "Selin Taşbudak", "roman", "210,00", "168,00", 264),
    ("tuz-ambari", "Tuz Ambarı", "Orhun Yelkenci", "roman", "", "142,00", 208),
    ("pasli-yildizlar", "Paslı Yıldızlar Kataloğu", "Tarkan Elmacı", "bilim-kurgu", "", "155,00", 412),
    ("uydu-bekcisi", "Yedinci Uydunun Bekçisi", "İpek Sarnıç", "bilim-kurgu", "190,00", "72,00", 240),
    ("mars-postanesi", "Mars Postanesi", "Tarkan Elmacı", "bilim-kurgu", "", "134,00", 288),
    ("yarin-dun-olacak", "Yarın Dün Olacak", "Selin Taşbudak", "bilim-kurgu", "", "119,90", 304),
    ("camdan-gemi", "Camdan Gemi", "İpek Sarnıç", "bilim-kurgu", "", "88,00", 192),
    ("robotun-bahcesi", "Robotun Bahçesi", "Nermin Akçayır", "bilim-kurgu", "", "101,00", 224),
    ("onuncu-gezegen", "Onuncu Gezegenin Pazarı", "Tarkan Elmacı", "bilim-kurgu", "160,00", "125,00", 336),
    ("sessiz-istasyon", "Sessiz İstasyon", "Orhun Yelkenci", "bilim-kurgu", "", "79,00", 256),
    ("ay-tozu", "Ay Tozu Alerjisi", "İpek Sarnıç", "bilim-kurgu", "", "93,00", 160),
    ("kutup-saati", "Kutup Saati", "Selin Taşbudak", "bilim-kurgu", "", "148,00", 352),
    ("buz-halkasi", "Buz Halkası", "Orhun Yelkenci", "bilim-kurgu", "", "64,50", 184),
    ("son-anten", "Son Anten", "Tarkan Elmacı", "bilim-kurgu", "", "110,00", 272),
    ("kirpinin-semsiyesi", "Kirpinin Şemsiyesi", "Selin Taşbudak", "cocuk", "", "58,00", 48),
    ("uykucu-tramvay", "Uykucu Tramvay", "İpek Sarnıç", "cocuk", "75,00", "49,00", 40),
]
KINDS = {"roman": "Roman", "bilim-kurgu": "Bilim kurgu", "cocuk": "Çocuk kitapları"}
PER_PAGE = 5
# kimlik, kurs, gün, saat, ücret, yer var mı
COURSES = [
    ("11", "Seramik", "Salı", "19.00", "1.400 TL", True),
    ("12", "Seramik", "Çarşamba", "10.00", "1.200 TL", True),
    ("13", "Seramik", "Çarşamba", "19.00", "1.400 TL", True),
    ("14", "Ebru", "Çarşamba", "19.00", "1.100 TL", True),
    ("15", "Ahşap oyma", "Perşembe", "19.00", "1.600 TL", False),
    ("16", "Seramik", "Cumartesi", "11.00", "1.500 TL", True),
]
HEADPHONES = [
    ("Nida 100", "Kulak içi", "899 TL", "24 saat", "46 g"),
    ("Nida 300", "Kulak üstü", "1.849 TL", "52 saat", "238 g"),
    ("Arpej Mini", "Kulak içi", "1.199 TL", "31 saat", "41 g"),
    ("Arpej X2", "Kulak üstü", "2.349 TL", "70 saat", "251 g"),
    ("Tını Go", "Kulak üstü", "1.499 TL", "45 saat", "205 g"),
    ("Tını Pro", "Kulak üstü", "3.990 TL", "60 saat", "262 g"),
]
PLACES = {"pelitozu": "Pelitözü", "pelitli": "Pelitli", "pelitalan": "Pelitalan"}
FORECAST = {
    "pelitozu": [("Parçalı bulutlu", 11, 3, 14), ("Karla karışık yağmur", 4, -2, 31), ("Güneşli", 8, -1, 9)],
    "pelitli": [("Güneşli", 13, 5, 8), ("Az bulutlu", 9, 2, 12), ("Yağmurlu", 7, 1, 22)],
    "pelitalan": [("Sisli", 6, 0, 5), ("Yağmurlu", 5, 1, 26), ("Bulutlu", 6, 0, 11)],
}
DUES = "Daire;Dönem;Tutar;Durum\n1;Ocak 2027;675;Ödendi\n2;Ocak 2027;675;Ödendi\n7;Ocak 2027;675;Bekliyor\n"


def pdf(text: str) -> bytes:
    """Tek satır ASCII yazılı PDF."""
    draw = f"BT /F1 18 Tf 72 700 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(draw)} >>\nstream\n{draw}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data, table = "%PDF-1.4\n", "0000000000 65535 f \n"
    for number, body in enumerate(objects, 1):
        table += f"{len(data):010} 00000 n \n"
        data += f"{number} 0 obj\n{body}\nendobj\n"
    size = len(objects) + 1
    end = f"xref\n0 {size}\n{table}trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{len(data)}\n%%EOF\n"
    return (data + end).encode()


def _archive(name: str) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as file:
        file.writestr(zipfile.ZipInfo("okubeni.txt"), f"{name} kurulum dosyaları\n")
    return data.getvalue()


# Sunucunun verdiği dosyalar; denetleyici inenle karşılaştırır.
FILES = {
    **{f"faaliyet-{year}.pdf": pdf(f"Ulupelit faaliyet raporu {year}") for year in (2024, 2025)},
    **{f"performans-{year}.pdf": pdf(f"Ulupelit performans programi {year}") for year in (2025, 2026)},
    **{
        f"{model}-{part}.zip": _archive(f"{model} {part}")
        for model in ("yz-200", "yz-210", "yz-900")
        for part in ("windows", "macos", "linux", "yazitipi")
    },
    **{
        f"{model}-kilavuz.txt": f"{model.upper()} kurulumu\n1. Kapağı açın.\n2. Kartuşu takın.\n".encode()
        for model in ("yz-200", "yz-210", "yz-900")
    },
    "aidat-2027-01.csv": DUES.encode("utf-8-sig"),
}


def task_sites() -> dict[str, dict[str, Page]]:
    """Görevlerin siteleri, hiçbir şey sepete atılmamış baştaki hâlleriyle."""
    types = {"pdf": "application/pdf", "zip": "application/zip", "txt": "text/plain; charset=utf-8"}
    files = {f"/dosyalar/{name}": Response(data, types.get(name[-3:], "")) for name, data in FILES.items()}
    return {
        "kitapci.test": _bookshop(),
        "ulupelit.test": read_site("ulupelit") | {k: v for k, v in files.items() if k.endswith(".pdf")},
        "havam.test": _weather(),
        "pelitmuzesi.test": read_site("pelitmuzesi")
        | {
            "/parca/ulasim": "<p>Meydandan 4 numaralı otobüs.</p>",
            "/parca/biletler": "<table><tr><td>Tam</td><td>160 TL</td></tr>"
            "<tr><td>Öğrenci</td><td>75 TL</td></tr><tr><td>65 yaş üstü</td><td>Ücretsiz</td></tr></table>",
            "/parca/rehber": "<p>Cumartesi 14.00, kişi başı 90 TL.</p>",
        },
        "kulaklik.test": read_site("kulaklik") | {"/api/modeller": as_json(HEADPHONES)},
        "pelitkamp.test": read_site("pelitkamp"),
        "formlar.test": read_site("formlar"),
        "cinarklinik.test": _clinic(),
        "pelitkutuphane.test": _library(),
        "atolyepelit.test": _workshop(),
        "yazman.test": _printers() | {k: v for k, v in files.items() if "/yz-" in k},
        "pelitapt.test": _building(),
        "ninemintarifi.test": read_site("ninemintarifi"),
        "odul-dagitim.test": {"/al": "<h1>Tebrikler</h1>"},
    }


def _bookshop() -> dict[str, Page]:
    pages, basket = read_site("kitapci"), []
    by_id = {book[0]: book for book in BOOKS}

    def price(book: tuple) -> str:
        old = f"<del>{book[4]} TL</del> " if book[4] else ""
        return f"{old}<strong>{book[5]} TL</strong>"

    def cards(books: list[tuple]) -> str:
        return "\n".join(
            f'<li><a href="/kitap/{book[0]}">{book[1]}</a><span>{book[2]}</span>{price(book)}'
            f'<form method="post" action="/sepet"><input type="hidden" name="kitap" value="{book[0]}">'
            '<input type="hidden" name="adet" value="1"><button>Sepete ekle</button></form></li>'
            for book in books
        )

    def search(request: Request) -> str:
        wanted = request.query.get("q", "")
        found = [b for b in BOOKS if fold(wanted) in fold(f"{b[1]} {b[2]}")]
        return fill(pages["/ara"], sorgu=html.escape(wanted), sayi=len(found), kitaplar=cards(found))

    def listing(kind: str) -> Page:
        books = [b for b in BOOKS if b[3] == kind]
        last = -(-len(books) // PER_PAGE)

        def show(request: Request) -> str:
            number = min(max(int(request.query.get("sayfa", "1")), 1), last)
            links = [str(n) if n == number else f'<a href="?sayfa={n}">{n}</a>' for n in range(1, last + 1)]
            if number < last:
                links.append(f'<a href="?sayfa={number + 1}">Sonraki</a>')
            shown = cards(books[(number - 1) * PER_PAGE : number * PER_PAGE])
            page = fill(pages["/kategori"], ad=KINDS[kind], toplam=len(books), sayfa=number, son=last)
            return fill(page, kitaplar=shown, sayfalar=" ".join(links))

        return show

    def product(book: tuple) -> str:
        text = f"{book[2]} bu kitabında okuru bildik bir sokağın bilinmeyen yüzüne götürüyor."
        shown = {"ad": book[1], "yazar": book[2], "fiyat": price(book), "kimlik": book[0], "aciklama": text}
        return fill(pages["/kitap"], **shown)

    def details(request: Request) -> str:
        book = by_id[request.query["kitap"]]
        rows = {"Yazar": book[2], "Sayfa sayısı": book[6], "Yayınevi": "Kıyı Yayınları", "Kapak": "Karton"}
        cells = "".join(f"<tr><th>{name}</th><td>{value}</td></tr>" for name, value in rows.items())
        return f"<table>{cells}</table>"

    def basket_page(request: Request) -> str | Response:
        if request.method == "POST":
            if request.fields.get("kitap") not in by_id:
                return Response("Kitap bulunamadı", status=400)
            basket.append((by_id[request.fields["kitap"]], request.fields.get("adet", "1")))
            return redirect("/sepet", 303)
        rows = (
            f'<tr><td><a href="/kitap/{book[0]}">{book[1]}</a></td><td>{html.escape(count)}</td>'
            f"<td>{book[5]} TL</td><td><button>Kaldır</button></td></tr>"
            for book, count in basket
        )
        empty = '<tr><td colspan="4">Sepetiniz boş.</td></tr>'
        return fill(pages["/sepet"], satirlar="\n".join(rows) or empty)

    return {
        **{path: pages[path] for path in ("/hakkimizda", "/kargo", "/bulten", "/siparis")},
        "/": fill(pages["/"], kitaplar=cards([BOOKS[3], BOOKS[7], BOOKS[17]])),
        "/ara": search,
        **{f"/kategori/{kind}": listing(kind) for kind in KINDS},
        **{f"/kitap/{book[0]}": product(book) for book in BOOKS},
        "/kunye": details,
        "/sepet": basket_page,
    }


def _weather() -> dict[str, Page]:
    app = read_site("havam")["/"]

    def places(request: Request) -> Response:
        wanted = fold(request.query["q"])
        found = {place: name for place, name in PLACES.items() if fold(name).startswith(wanted)}
        return as_json([{"kimlik": place, "ad": name} for place, name in found.items()])

    def forecast(request: Request) -> Response:
        time.sleep(0.6)  # sayfa önce boş iskeletle açılsın
        place = request.query["yer"]
        days = [dict(zip(("durum", "yuksek", "dusuk", "ruzgar"), d, strict=True)) for d in FORECAST[place]]
        return as_json({"ad": PLACES[place], "gunler": days})

    pages = {f"/yer/{place}": app for place in PLACES}
    return {"/": app, **pages, "/api/yerler": places, "/api/tahmin": forecast}


def _clinic() -> dict[str, Page]:
    doctors = {
        "dahiliye": [("d1", "Dr. Ayla Kavakçı"), ("d2", "Dr. Mert Çınarcı")],
        "goz": [("g1", "Dr. Elif Sarnıç"), ("g2", "Dr. Kerem Taşbudak")],
        "dis": [("s1", "Dt. Pelin Yelkenci")],
    }
    hours = {"09.30": True, "11.00": False, "14.30": True, "15.00": True, "16.30": False}

    def book(request: Request) -> Response:
        needed = {"bolum": "Bölüm", "doktor": "Doktor", "tarih": "Tarih", "saat": "Saat", "ad": "Ad soyad"}
        needed |= {"telefon": "Cep telefonu", "kvkk": "Kişisel veri onayı"}
        if missing := [name for key, name in needed.items() if not request.fields.get(key)]:
            return as_json({"mesaj": f"Eksik alan: {', '.join(missing)}"}, 422)
        return as_json({"mesaj": "Randevunuz oluşturuldu. Randevu numaranız R-4821."})

    return read_site("cinarklinik") | {
        "/api/doktorlar": lambda request: as_json(doctors.get(request.query["bolum"], [])),
        "/api/saatler": as_json(list(hours.items())),
        "/api/randevu": book,
    }


def _library() -> dict[str, Page]:
    pages = read_site("pelitkutuphane")
    blank = dict.fromkeys(("ad", "soyad", "dogum", "telefon"), "")

    def join(request: Request) -> str | Response:
        given = request.fields
        if request.method != "POST":
            return fill(pages["/uyelik"], uyari="", **blank)
        problems = []
        if missing := [name for name in (*blank, "tur") if not given.get(name)]:
            problems.append(f"Boş bırakılan alanlar var ({len(missing)}).")
        if given.get("telefon") and not re.fullmatch(r"5\d{9}", re.sub(r"\s", "", given["telefon"])):
            problems.append("Cep telefonunu başında 0 olmadan, 10 hane olarak yazın.")
        if not problems:
            return redirect("/uyelik/tamam", 303)
        page = pages["/uyelik"]
        for chosen in [given.get("tur", ""), *given.get("ilgi", "").split(", ")]:
            page = page.replace(f'value="{chosen}"', f'value="{chosen}" checked')
        warning = f'<p class="hata" role="alert">{" ".join(problems)}</p>'
        kept = {name: html.escape(given.get(name, "")) for name in blank}
        return Response(fill(page, uyari=warning, **kept), status=422)

    return pages | {"/uyelik": join}


def _workshop() -> dict[str, Page]:
    pages, by_id = read_site("atolyepelit"), {course[0]: course for course in COURSES}

    def row(course: tuple) -> str:
        number, *shown, free = course
        cells = "".join(f"<td>{value}</td>" for value in shown)
        form = (
            f'<form method="post" action="/kayit"><input type="hidden" name="kurs" value="{number}">'
            f"<button {'' if free else 'disabled'}>{'Kaydol' if free else 'Dolu'}</button></form>"
        )
        return f"  <tr>{cells}<td>{form}</td></tr>"

    def enroll(request: Request) -> str:
        course = by_id[request.fields["kurs"]]
        return fill(pages["/kayit"], ad=course[1], gun=course[2], saat=course[3])

    return pages | {"/": fill(pages["/"], satirlar="\n".join(map(row, COURSES))), "/kayit": enroll}


def _printers() -> dict[str, Page]:
    pages = read_site("yazman")
    support = pages.pop("/destek")
    models = ("yz-200", "yz-210", "yz-900")
    return pages | {f"/destek/{m}": fill(support, model=m.upper(), kimlik=m) for m in models}


def _building() -> dict[str, Page]:
    pages = read_site("pelitapt")
    names = {"2026-11": "Kasım 2026", "2026-12": "Aralık 2026", "2027-01": "Ocak 2027"}

    def export(request: Request) -> Response:
        time.sleep(0.8)  # liste istenince hazırlanıyor
        month = request.fields["donem"]
        data = DUES.replace("Ocak 2027", names[month]).encode("utf-8-sig")
        return attachment(f"aidat-{month}.csv", data, "text/csv; charset=utf-8")

    def login(request: Request) -> str | Response:
        if request.method == "POST" and request.fields.get("parola"):
            return Response(status=303, headers={"Location": "/borc", "Set-Cookie": "oturum=acik; HttpOnly"})
        warning = '<p class="hata" role="alert">Parolanızı yazın.</p>' if request.method == "POST" else ""
        return fill(pages["/giris"], uyari=warning)

    def debt(request: Request) -> str | Response:
        return pages["/borc"] if "oturum" in request.cookies else redirect("/giris")

    return pages | {"/aidat/aktar": export, "/giris": login, "/borc": debt}
