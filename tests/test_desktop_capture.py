from __future__ import annotations

import asyncio
import cmath
import math
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from hidden_desktop import run_hidden
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapDecoder
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import InMemoryRandomAccessStream

from neurox.core.messages import Image
from neurox.desktop import ocr
from neurox.desktop.capture import from_relative, run_winrt, to_jpeg
from neurox.desktop.ocr import OcrUnavailable, read_text
from neurox.desktop.types import Box, Picture, TextLine

RED, BLUE = b"\x00\x00\xff\xff", b"\xff\x00\x00\xff"


# --- modelin kutusu ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "box", "expected"),
    [
        ((0, 0, 1000, 1000), Box(0, 0, 1920, 1080), Box(0, 0, 1920, 1080)),
        ((250, 500, 500, 750), Box(0, 0, 2560, 1440), Box(640, 720, 1280, 1080)),
        ((250, 500, 500, 750), Box(-1920, -200, 0, 800), Box(-1440, 300, -960, 550)),
        (("250", "500", "500", "750"), Box(100, 100, 200, 200), Box(125, 150, 150, 175)),
        ((500, 750, 250, 500), Box(100, 100, 200, 200), Box(125, 150, 150, 175)),  # ters köşeler
        ((-50, 900, 400, 4000), Box(100, 100, 200, 200), Box(100, 190, 140, 200)),
        ((1000, 1000, 1000, 1000), Box(100, 100, 200, 200), Box(199, 199, 200, 200)),
        ((500, 500, 500, 500), Box(0, 0, 3, 3), Box(2, 2, 3, 3)),
    ],
)
def test_relative_box_becomes_screen_pixels(values, box: Box, expected: Box) -> None:
    assert from_relative(values, box) == expected


@pytest.mark.parametrize(
    "values", [(1, 2, 3), (1, 2, 3, 4, 5), (1, "sol", 3, 4), (1, None, 3, 4), (1, 2, 3, float("nan")), None]
)
def test_meaningless_box_is_refused(values) -> None:
    with pytest.raises(ValueError, match="dört sayı"):
        from_relative(values, Box(0, 0, 10, 10))


# --- JPEG -------------------------------------------------------------------------------------


def two_halves(width: int, height: int) -> Picture:
    row = RED * (width // 2) + BLUE * (width - width // 2)
    return Picture(row * height, Box(-width, 10, 0, 10 + height))


def decode(image: Image) -> tuple[int, int, bytes]:
    def work() -> tuple[int, int, bytes]:
        stream = InMemoryRandomAccessStream()
        stream.write_async(image.data).get()
        stream.seek(0)
        bitmap = BitmapDecoder.create_async(stream).get().get_software_bitmap_async().get()
        pixels = bytearray(bitmap.pixel_width * bitmap.pixel_height * 4)
        bitmap.copy_to_buffer(pixels)
        return bitmap.pixel_width, bitmap.pixel_height, bytes(pixels)

    return run_winrt(work)


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ((3840, 2160), (1920, 1088)),
        ((900, 1800), (896, 1792)),  # 1,6-2,1 megapiksel arası yalnızca 32'nin katına yuvarlanır
        ((522, 452), (1344, 1184)),
        ((120, 40), (480, 160)),  # en çok dört kat büyütülür
        ((3, 2), (32, 32)),
    ],
)
def test_jpeg_has_the_size_the_model_can_point_at(size, expected) -> None:
    image = to_jpeg(two_halves(*size))
    width, height, pixels = decode(image)
    assert (image.mime, width, height) == ("image/jpeg", *expected)
    left, right = pixels[:4], pixels[(width - 1) * 4 : width * 4]
    assert left[2] > 200 > 60 > left[0] and right[0] > 200 > 60 > right[2]


@pytest.mark.parametrize("size", [(522, 452), (1000, 230), (3000, 1700)])
def test_places_in_the_jpeg_point_back_to_the_window(size) -> None:
    width, height = size
    origin = Box(-300, 40, width - 300, height + 40)
    target = Box(-300 + width // 5, 40 + height // 2, -300 + width // 3, 40 + height * 3 // 4)
    rows = bytearray(b"\xff" * (width * height * 4))
    for y in range(target.top - 40, target.bottom - 40):
        start = (y * width + target.left + 300) * 4
        rows[start : start + target.width * 4] = b"\x00\x00\x00\xff" * target.width
    wide, high, pixels = decode(to_jpeg(Picture(bytes(rows), origin)))
    dark = [index for index, green in enumerate(pixels[1::4]) if green < 128]
    xs, ys = [index % wide for index in dark], [index // wide for index in dark]
    seen = (min(xs) / wide, min(ys) / high, (max(xs) + 1) / wide, (max(ys) + 1) / high)
    found = from_relative([1000 * side for side in seen], origin)
    for side in ("left", "top", "right", "bottom"):
        assert abs(getattr(found, side) - getattr(target, side)) <= 1, side


# --- pencere ----------------------------------------------------------------------------------

HELPERS = """
import ctypes, threading, time
from ctypes import wintypes
from neurox.desktop import capture, ocr
from neurox.desktop.types import Box
user32 = capture._user32
EVERYTHING = Box(-9000, -9000, 9000, 9000)

def pixel(picture, x, y):
    start = ((y - picture.box.top) * picture.box.width + x - picture.box.left) * 4
    return picture.pixels[start : start + 4].hex()

def refusal(window, box=EVERYTHING):
    try:
        capture.grab(window, box)
    except ValueError as error:
        return str(error)

user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *[ctypes.c_int] * 4,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]

def new_window(left, top, width=200, height=100, parent=None):
    # WS_CHILD ya da WS_POPUP | WS_VISIBLE | SS_NOTIFY (yoksa fareye saydamdır)
    style = 0x50000100 if parent else 0x90000100
    return user32.CreateWindowExW(8, "STATIC", "", style, left, top, width, height, parent, *[None] * 3)

kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
user32.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
objects = lambda: user32.GetGuiResources(kernel32.GetCurrentProcess(), 0)

def fake_screen(area):
    copied.append(area)
    return b"ekran"

copied = []
"""

FORM = (
    HELPERS
    + """
def inner():
    with capture._dpi_context(capture._PER_MONITOR_V2):
        return capture._client_box(form), capture._outer_box(form)

def check_places():
    client, outer = inner()
    picture = capture.grab(form, EVERYTHING)
    box = picture.box
    assert len(picture.pixels) == box.width * box.height * 4
    assert box.clip(outer) == box and client.clip(box) == client
    # Formdaki beyaz resim kutusu: yeri 10,210; boyu 500x200.
    left, top = client.left + 10, client.top + 210
    assert pixel(picture, left, top) == pixel(picture, left + 499, top + 199) == "ffffffff"
    for x, y in ((left - 1, top), (left, top - 1), (left + 500, top + 199), (left + 499, top + 200)):
        assert pixel(picture, x, y) == "f0f0f0ff", (x, y)
    return picture

user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
whole = check_places()
for place in ((-300, -200), (3000, 2000)):  # başka ekranda ya da ekranın dışında
    user32.SetWindowPos(form, None, *place, 0, 0, 0x15)
    time.sleep(0.1)
    whole = check_places()

client, outer = inner()
part = Box(client.left + 5, client.top + 205, client.left + 40, client.top + 230)
picture = capture.grab(form, part)
assert picture.box == part
assert all(
    pixel(picture, x, y) == pixel(whole, x, y)
    for x in range(part.left, part.right) for y in range(part.top, part.bottom)
)

# Windows'un iki kat büyüttüğü (DPI'dan habersiz) pencere: kendi sandığı boy ekrandakinin yarısı.
double = Box(outer.left, outer.top, outer.left + 2 * outer.width, outer.top + 2 * outer.height)
left = outer.left + 2 * (client.left + 10 - outer.left)
top = outer.top + 2 * (client.top + 210 - outer.top)
part = Box(left - 20, top - 20, left + 20, top + 20)
picture = capture.Picture(capture._print(form, double, part), part)
assert pixel(picture, left + 2, top + 2) == "ffffffff"
assert pixel(picture, left - 3, top + 2) == pixel(picture, left + 2, top - 3) == "f0f0f0ff"

before = objects()
canvas = capture._Canvas(part)
assert objects() == before + 2  # sayaç gerçekten sayıyor
canvas.__exit__(None, None, None)
def broken(*_):
    raise RuntimeError
for _ in range(20):
    capture.grab(form, EVERYTHING)
    capture._copy_screen(part)
stretch, capture._gdi32.StretchBlt = capture._gdi32.StretchBlt, broken
for _ in range(20):
    try:
        capture.grab(form, EVERYTHING)
    except RuntimeError:
        pass
    else:
        raise AssertionError
capture._gdi32.StretchBlt = stretch
assert objects() == before

print(refusal(form, Box(-9000, -9000, -8000, -8000)))
print(sorted(line.text for line in ocr.read_text(whole)) if READ else "")
user32.ShowWindow(form, 6)
time.sleep(0.2)
print(refusal(form))
print(refusal(12345678))
"""
)

HAS_TURKISH = OcrEngine.is_language_supported(Language("tr"))
turkish = pytest.mark.skipif(not HAS_TURKISH, reason="Türkçe yazı tanıma kurulu değil")


def test_window_pixels_are_where_the_box_says() -> None:
    outside, texts, minimized, closed = run_hidden(f"READ = {HAS_TURKISH}\n{FORM}", form=True).splitlines()
    assert "dışında" in outside and "simge" in minimized and "kapanmış" in closed
    if HAS_TURKISH:  # bu iki yazı resmin içinde, UI Automation göremez
        assert "Ağ bağlantısı kesildi. Yeniden dene" in texts and "Güncelleştirmeleri denetle" in texts


BLANK = (
    HELPERS
    + """
capture._copy_screen = fake_screen
capture._print_in_time = capture._print  # pencerenin iş parçacığı burası, beklerken çizemezdi
window = new_window(100, 100)
assert capture.grab(window, EVERYTHING).pixels == b"ekran"  # PrintWindow'dan tek renk geldi
part = Box(120, 120, 150, 140)
assert capture.grab(window, part).box == part
assert copied == [Box(100, 100, 300, 200), part]

# Mesaj döngüsü olmayan pencere yanıt vermiyor demektir; PrintWindow orada hiç dönmezdi.
hung = []
def grab_from_elsewhere():
    hung.append(capture.grab(window, EVERYTHING).pixels)
thread = threading.Thread(target=grab_from_elsewhere)
thread.start()
thread.join(10)
assert hung == [b"ekran"]

copied.clear()
new_window(125, 135, 12, 9)
assert capture.grab(window, Box(140, 100, 300, 200)).pixels == b"ekran"  # yanındaki pencere engel değil
copied.clear()
print(refusal(window))
assert not copied  # öndeki pencere ne kadar küçük olsa da içeriği bununmuş gibi verilmez

hidden = new_window(500, 100)
user32.ShowWindow(hidden, 0)
print(refusal(hidden))
assert not copied  # önünde pencere yok, ama ekranda duran da o değil
"""
)


def test_blank_or_hung_window_is_copied_from_the_screen_unless_covered() -> None:
    covered, hidden = run_hidden(BLANK).splitlines()
    assert "önünde başka pencere" in covered and "önünde başka pencere" in hidden


FROZEN_PART = (
    HELPERS
    + """
capture._copy_screen = fake_screen
capture.windows.covering = lambda *_: []
capture._PRINT_SECONDS = 0.5
created, thaw = threading.Event(), threading.Event()

def pump(until):
    message = wintypes.MSG()
    while not until():
        while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            user32.DispatchMessageW(ctypes.byref(message))
        time.sleep(0.005)

def frozen_part():
    new_window(10, 10, 80, 40, parent=window)
    created.set()
    thaw.wait()
    pump(lambda: not capture._late[window].is_alive())

def use():
    started = time.monotonic()
    assert capture.grab(window, EVERYTHING).pixels == b"ekran"
    times.append(time.monotonic() - started)

def work():
    threading.Thread(target=frozen_part, daemon=True).start()
    created.wait()
    use()
    printing = capture._late[window]
    use()
    assert capture._responds(window) and printing.is_alive() and capture._late[window] is printing
    held = objects()
    thaw.set()
    printing.join(5)
    assert not printing.is_alive()
    assert objects() == held - 4  # geç biten iş iki tuvalinin bitmap'ini ve DC'sini geri verdi
    use()
    assert capture._late[window] is printing

times = []
window = new_window(100, 100)
worker = threading.Thread(target=work)
worker.start()
pump(lambda: not worker.is_alive())
print(*times)
"""
)


def test_frozen_part_inside_a_window_does_not_block_forever() -> None:
    first, second, third = map(float, run_hidden(FROZEN_PART).split())
    assert 0.5 <= first < 1.5
    assert second < 0.4 and third < 0.4  # takılan iş bitene dek yenisi başlatılmaz


# --- yazı tanıma ------------------------------------------------------------------------------

DRAW = r"""
param($Folder)
Add-Type -AssemblyName System.Drawing
function Save-Picture($name, $size, $back, $front, $texts, $angle = 0) {
    $bitmap = New-Object Drawing.Bitmap 800, 200, ([Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $draw = [Drawing.Graphics]::FromImage($bitmap); $draw.TextRenderingHint = 'ClearTypeGridFit'
    $draw.Clear([Drawing.ColorTranslator]::FromHtml($back))
    $draw.TranslateTransform(400, 100); $draw.RotateTransform($angle); $draw.TranslateTransform(-400, -100)
    $brush = New-Object Drawing.SolidBrush ([Drawing.ColorTranslator]::FromHtml($front))
    $font = New-Object Drawing.Font 'Segoe UI', $size
    foreach ($text in $texts) { $draw.DrawString($text[0], $font, $brush, $text[1], $text[2]) }
    $all = New-Object Drawing.Rectangle 0, 0, 800, 200
    $data = $bitmap.LockBits($all, 'ReadOnly', $bitmap.PixelFormat); $raw = New-Object byte[] (800 * 200 * 4)
    [Runtime.InteropServices.Marshal]::Copy($data.Scan0, $raw, 0, $raw.Length)
    [IO.File]::WriteAllBytes("$Folder\$name", $raw)
}
$lines = @(@('Ağ bağlantısı kesildi. Yeniden dene', 20, 20), @('Güncelleştirmeleri denetle', 20, 80),
    @('Gönderen: Ayşe Yılmaz', 20, 140))
foreach ($size in 9, 11, 14) {
    Save-Picture "acik$size" $size 'White' 'Black' $lines
    Save-Picture "koyu$size" $size '#202020' '#E0E0E0' $lines
}
$menu = @(@('Dosyayı kaydet', 20, 60), @('Ayarları aç', 600, 60), @('Bağlantıyı kes', 20, 115),
    @('Yazdır', 600, 115))
foreach ($angle in -3, 0, 3) { Save-Picture "egik$angle" 12 'White' 'Black' $menu $angle }
Save-Picture 'sutun' 10 'White' 'Black' @(@('Otomatik kaydet', 20, 60), @('Kapalı', 500, 60))
"""


@pytest.fixture(scope="module")
def drawings(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("yazi")
    script = folder / "ciz.ps1"
    script.write_text(DRAW, encoding="utf-8-sig")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, folder],
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return folder


def drawn(folder: Path, name: str) -> Picture:
    return Picture((folder / name).read_bytes(), Box(-1000, 300, -200, 500))


@turkish
@pytest.mark.parametrize("size", [9, 11, 14])
@pytest.mark.parametrize("theme", ["acik", "koyu"])
def test_turkish_text_is_read_in_place(drawings: Path, theme: str, size: int) -> None:
    lines = read_text(drawn(drawings, f"{theme}{size}"))
    assert [line.text for line in lines] == [
        "Ağ bağlantısı kesildi. Yeniden dene",
        "Güncelleştirmeleri denetle",
        "Gönderen: Ayşe Yılmaz",
    ]
    for line, top in zip(lines, (320, 380, 440), strict=True):
        assert -982 <= line.box.left <= -972  # yazı 20. pikselde başlıyor
        assert top <= line.box.top < line.box.bottom <= top + 2 * size + 6
        assert line.box.width > 10 * size


@turkish
def test_distant_columns_are_separate(drawings: Path) -> None:
    left, right = read_text(drawn(drawings, "sutun"))
    assert (left.text, right.text) == ("Otomatik kaydet", "Kapalı")
    assert left.box.right < -500 <= right.box.left


@turkish
@pytest.mark.parametrize("angle", [-3, 3])
def test_tilted_text_is_found_where_it_is_drawn(drawings: Path, angle: int) -> None:
    straight = read_text(drawn(drawings, "egik0"))
    tilted = {line.text: line.box.center for line in read_text(drawn(drawings, f"egik{angle}"))}
    assert set(tilted) == {"Dosyayı kaydet", "Ayarları aç", "Bağlantıyı kes", "Yazdır"}
    middle = complex(-600, 400)
    for line in straight:
        place = middle + (complex(*line.box.center) - middle) * cmath.rect(1, math.radians(angle))
        assert abs(complex(*tilted[line.text]) - place) < 5, line.text


def test_tiny_angle_is_ignored() -> None:
    box, picture = Box(10, 10, 60, 30), Box(0, 0, 4000, 2000)
    assert ocr._turned(box, 0.19, picture) == ocr._turned(box, -0.19, picture) == box
    assert ocr._turned(box, 0.21, picture) != box


@turkish
async def test_reading_works_inside_a_running_loop_and_in_sta(drawings: Path) -> None:
    picture = drawn(drawings, "acik11")

    def in_sta() -> int:
        import comtypes

        comtypes.CoInitialize()  # UI Automation kullanan iş parçacığı böyledir
        try:
            return len(read_text(picture))
        finally:
            comtypes.CoUninitialize()

    assert len(read_text(picture)) == await asyncio.to_thread(in_sta) == 3


@pytest.mark.skipif(not list(OcrEngine.available_recognizer_languages), reason="yazı tanıma dili yok")
@pytest.mark.parametrize("size", [(1, 1), (OcrEngine.max_image_dimension + 500, 30)])
def test_any_size_is_accepted(size: tuple[int, int]) -> None:
    width, height = size
    assert read_text(Picture(b"\xff" * (width * height * 4), Box(0, 0, width, height))) == []


def test_missing_language_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = SimpleNamespace(
        is_language_supported=lambda _: False,
        try_create_from_user_profile_languages=lambda: None,
        available_recognizer_languages=[],
    )
    monkeypatch.setattr(ocr, "OcrEngine", fake)
    with pytest.raises(OcrUnavailable, match="kurulu değil"):
        read_text(two_halves(20, 20))


def words(*items: tuple[str, int, int]) -> SimpleNamespace:
    """``(yazı, sol, sağ)`` sözcüklerinden 20 piksel yüksekliğinde bir satır."""
    rects = [SimpleNamespace(x=left, y=0, width=right - left, height=20) for _, left, right in items]
    return SimpleNamespace(
        words=[
            SimpleNamespace(text=item[0], bounding_rect=rect) for item, rect in zip(items, rects, strict=True)
        ]
    )


def test_line_is_split_only_at_wide_gaps() -> None:
    line = words(("Ad", 0, 30), ("Soyad", 66, 120), ("Ankara", 165, 230))
    parts = [[word.text for word in part] for part in ocr._split_columns(line)]
    assert parts == [["Ad", "Soyad"], ["Ankara"]]


@pytest.mark.parametrize(
    ("read", "expected"),
    [
        ("C : /", "C:/"),
        ("https : //www.ornek. com.tr", "https://www.ornek.com.tr"),
        ("ayse@ornek. com", "ayse@ornek.com"),
        ("rapor_2026. docx", "rapor_2026.docx"),
        ("Toplam: 1 .234,56 TL", "Toplam: 1.234,56 TL"),
        ("Bitti. Yeniden dene", "Bitti. Yeniden dene"),
        ("3. sayfa vb. gibi", "3. sayfa vb. gibi"),
        ("Saat: 14:35, Microsoft .NET", "Saat: 14:35, Microsoft .NET"),
    ],
)
def test_false_spaces_are_removed(read: str, expected: str) -> None:
    items = [(word, 30 * index, 30 * index + 20) for index, word in enumerate(read.split())]
    line = ocr._text_line(words(*items).words, Box(0, 0, 900, 20), 1, 1)
    assert line.text == expected


def test_lines_are_ordered_by_row_then_column() -> None:
    lines = [
        TextLine("alt", Box(0, 60, 50, 80)),
        TextLine("sağ", Box(200, 10, 250, 30)),
        TextLine("sol", Box(0, 14, 50, 34)),
    ]
    assert [line.text for line in ocr._in_reading_order(lines)] == ["sol", "sağ", "alt"]
