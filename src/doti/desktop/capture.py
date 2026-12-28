"""Tek bir pencerenin görüntüsünü alma, modele gidecek JPEG'e çevirme ve modelin gösterdiği yeri bulma."""

from __future__ import annotations

import ctypes
import math
import threading
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from ctypes import wintypes
from types import TracebackType
from typing import Self

from winrt.runtime import ApartmentType, init_apartment
from winrt.system import box_single
from winrt.windows.foundation import PropertyType
from winrt.windows.graphics.imaging import (
    BitmapAlphaMode,
    BitmapEncoder,
    BitmapInterpolationMode,
    BitmapPixelFormat,
    BitmapTypedValue,
)
from winrt.windows.storage.streams import Buffer, InMemoryRandomAccessStream, InputStreamOptions

from doti.core.language import t
from doti.core.messages import Image
from doti.desktop import windows
from doti.desktop.types import Box, Picture

# Ölçüldü: model gösterdiği yeri ancak bu büyüklükteki resimde tutturuyor. 522x452'lik pencere olduğu gibi
# gidince 50 piksel kayıyor, 1280 piksele küçültülmüş tam ekran da bozuluyor.
MIN_PIXELS = 1_600_000
MAX_PIXELS = 2_100_000
_PATCH = 32  # model resmi bu boyda karelere bölerek görür
_MAX_ENLARGE = 4.0
_JPEG_QUALITY = 0.85
_RELATIVE = 1000  # modelin koordinatları resmin boyundan bağımsız, 0-1000 arasıdır

_PER_MONITOR_V2 = -4
_FRAME_BOUNDS = 9  # DWMWA_EXTENDED_FRAME_BOUNDS
_FULL_CONTENT = 2  # PW_RENDERFULLCONTENT: ekran kartıyla çizilen pencereler de gelir
_ROOT_OWNER = 3  # GA_ROOTOWNER
_COPY = 0x00CC0020  # SRCCOPY
_SMOOTH = 4  # HALFTONE
_ABORT_IF_HUNG = 2  # SMTO_ABORTIFHUNG
_ANSWER_MS = 1000
_PRINT_SECONDS = 2.0


class _BitmapHeader(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("width", wintypes.LONG),
        ("height", wintypes.LONG),
        ("planes", wintypes.WORD),
        ("bits", wintypes.WORD),
        ("compression", wintypes.DWORD),
        ("image_size", wintypes.DWORD),
        ("x_density", wintypes.LONG),
        ("y_density", wintypes.LONG),
        ("colors", wintypes.DWORD),
        ("important_colors", wintypes.DWORD),
    ]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi")
_user32.SetThreadDpiAwarenessContext.argtypes = [wintypes.HANDLE]
_user32.SetThreadDpiAwarenessContext.restype = wintypes.HANDLE
_user32.GetWindowDpiAwarenessContext.argtypes = [wintypes.HWND]
_user32.GetWindowDpiAwarenessContext.restype = wintypes.HANDLE
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_user32.SendMessageTimeoutW.argtypes = [
    *(wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM),
    *(wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)),
]
_user32.WindowFromPoint.argtypes = [wintypes.POINT]
_user32.WindowFromPoint.restype = wintypes.HWND
_user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetAncestor.restype = wintypes.HWND
_user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(_BitmapHeader),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
_gdi32.BitBlt.argtypes = [
    *(wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int),
    *(wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD),
]
_gdi32.StretchBlt.argtypes = [
    *(wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int),
    *(wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD),
]
_dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.RECT),
    wintypes.DWORD,
]


def grab(window: int, box: Box) -> Picture:
    """Pencerenin ``box`` içinde kalan bölümü; üstünü başka pencere örtse de pencerenin kendisi görünür.

    Görüntü alınamayacaksa ``ValueError``; mesajı Türkçedir.
    """
    with _dpi_context(_PER_MONITOR_V2):
        if not _user32.IsWindow(window):
            raise ValueError(t("Pencere artık yok, kapanmış."))
        if _user32.IsIconic(window):
            raise ValueError(t("Pencere simge durumunda, görüntüsü alınamaz. Önce öne getirilmeli."))
        outer = _outer_box(window)
        area = box.clip(_visible_box(window, outer))
        if area.is_empty:
            raise ValueError(t("İstenen bölge pencerenin dışında kalıyor."))
        pixels = _print_in_time(window, outer, area) if _responds(window) else None
        if pixels is None and _is_on_top(window, area):
            pixels = _copy_screen(area)
        if pixels is None:
            raise ValueError(
                t("Pencerenin görüntüsü alınamadı: program yanıt vermiyor ya da önünde başka pencere var.")
            )
        return Picture(pixels, area)


def to_jpeg(picture: Picture) -> Image:
    """Görüntüyü modelin yer gösterebildiği büyüklüğe getirir: küçüğü büyütür, büyüğü küçültür."""
    width, height = picture.box.width, picture.box.height
    area = width * height
    scale = min(math.sqrt(min(max(area, MIN_PIXELS), MAX_PIXELS) / area), _MAX_ENLARGE)
    size = [max(round(side * scale / _PATCH), 1) * _PATCH for side in (width, height)]
    return Image(run_winrt(lambda: _encode(picture, *size)), "image/jpeg")


def from_relative(values: Sequence[float], box: Box) -> Box:
    """Modelin 0-1000 arası ``[x1, y1, x2, y2]`` kutusunun ekrandaki yeri, en az bir piksel.

    Ters verilen köşeler düzeltilir, taşan bölüm ``box``a kırpılır. Sayı değilse ``ValueError``.
    """
    try:
        x1, y1, x2, y2 = (float(value) for value in values)
    except (TypeError, ValueError):
        raise ValueError(t("Kutu dört sayı olmalı: [x1, y1, x2, y2]")) from None
    if not all(map(math.isfinite, (x1, y1, x2, y2))):
        raise ValueError(t("Kutu dört sayı olmalı: [x1, y1, x2, y2]"))
    left, right = _span(x1, x2, box.left, box.width)
    top, bottom = _span(y1, y2, box.top, box.height)
    return Box(left, top, right, bottom)


def _span(a: float, b: float, start: int, length: int) -> tuple[int, int]:
    first, last = (round(min(max(v, 0), _RELATIVE) * length / _RELATIVE) for v in sorted((a, b)))
    first = min(first, length - 1)
    return start + first, start + max(last, first + 1)


# --- pencere --------------------------------------------------------------------------------


@contextmanager
def _dpi_context(context: int) -> Iterator[None]:
    old = _user32.SetThreadDpiAwarenessContext(context)
    try:
        yield
    finally:
        _user32.SetThreadDpiAwarenessContext(old)


def _outer_box(window: int) -> Box:
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(window, ctypes.byref(rect)):
        raise ValueError(t("Pencere artık yok, kapanmış."))
    return Box(rect.left, rect.top, rect.right, rect.bottom)


def _visible_box(window: int, outer: Box) -> Box:
    """``GetWindowRect`` boyutlandırma için bırakılan, ekranda görünmeyen kenarları da sayar."""
    rect = wintypes.RECT()
    if _dwmapi.DwmGetWindowAttribute(window, _FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)):
        return outer
    return outer.clip(Box(rect.left, rect.top, rect.right, rect.bottom))


def _client_box(window: int) -> Box:
    rect, corner = wintypes.RECT(), wintypes.POINT()
    _user32.GetClientRect(window, ctypes.byref(rect))
    _user32.ClientToScreen(window, ctypes.byref(corner))
    return Box(corner.x, corner.y, corner.x + rect.right, corner.y + rect.bottom)


def _responds(window: int) -> bool:
    """Yanıt vermeyen pencerede ``PrintWindow`` hiç dönmüyor."""
    return bool(
        _user32.SendMessageTimeoutW(
            window, 0, 0, 0, _ABORT_IF_HUNG, _ANSWER_MS, ctypes.byref(ctypes.c_size_t())
        )
    )


def _is_on_top(window: int, area: Box) -> bool:
    """Ekrandan kopyalanınca başka programın içeriği bu pencereninmiş gibi görünmesin."""
    # Gizli ya da başka sanal masaüstündeki pencerenin önü boş olabilir, ama ekranda duran o değildir.
    middle = _user32.WindowFromPoint(wintypes.POINT(*area.center))
    if _user32.GetAncestor(middle, _ROOT_OWNER) != _user32.GetAncestor(window, _ROOT_OWNER):
        return False
    return not windows.covering(window, area)


# --- piksel ---------------------------------------------------------------------------------


class _Canvas:
    """Bellekte, ekranın ``box`` bölümünü gösteren çizim yüzeyi: 4 baytlık BGRA, ilk satır en üstte."""

    def __init__(self, box: Box) -> None:
        header = _BitmapHeader(ctypes.sizeof(_BitmapHeader), box.width, -box.height, 1, 32)
        self._box = box
        self._address = ctypes.c_void_p()
        self.dc = _gdi32.CreateCompatibleDC(None)
        self._bitmap = _gdi32.CreateDIBSection(None, header, 0, ctypes.byref(self._address), None, 0)
        if not self.dc or not self._bitmap:
            self._release()
            raise OSError(t("Ekran görüntüsü için bellek ayrılamadı."))
        self._old = _gdi32.SelectObject(self.dc, self._bitmap)

    def pixels(self) -> bytes:
        data = bytearray(self._memory())
        data[3::4] = b"\xff" * (len(data) // 4)  # GDI saydamlık baytını doldurmaz
        return bytes(data)

    def is_plain(self, part: Box) -> bool:
        """``part`` baştan sona tek renk mi?"""
        memory = self._memory()
        first = part.left - self._box.left
        starts = [
            (y * self._box.width + first) * 4
            for y in range(part.top - self._box.top, part.bottom - self._box.top)
        ]
        row = bytes(memory[starts[0] : starts[0] + 4]) * part.width
        return all(memory[start : start + len(row)] == row for start in starts)

    def _memory(self) -> memoryview:
        _gdi32.GdiFlush()
        size = self._box.width * self._box.height * 4
        return memoryview((ctypes.c_char * size).from_address(self._address.value)).cast("B")

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        _gdi32.SelectObject(self.dc, self._old)
        self._release()

    def _release(self) -> None:
        _gdi32.DeleteDC(self.dc)
        _gdi32.DeleteObject(self._bitmap)


_late: dict[int, threading.Thread] = {}  # pencere -> ondan görüntü bekleyen iş parçacığı


def _print_in_time(window: int, outer: Box, area: Box) -> bytes | None:
    """Pencerenin içinde donmuş başka bir programın parçası varsa ``PrintWindow`` hiç dönmeyebilir."""
    if window in _late and _late[window].is_alive():
        return None
    printed: Future[bytes | None] = Future()

    def run() -> None:
        try:
            with _dpi_context(_PER_MONITOR_V2):
                printed.set_result(_print(window, outer, area))
        except BaseException as error:
            printed.set_exception(error)

    thread = threading.Thread(target=run, name="doti-goruntu", daemon=True)
    thread.start()
    try:
        return printed.result(_PRINT_SECONDS)
    except TimeoutError:
        _late[window] = thread
        return None


def _print(window: int, outer: Box, area: Box) -> bytes | None:
    # DPI'dan habersiz program penceresini kendi sandığı boyda çizer, ekrana Windows büyütüp koyar.
    with _dpi_context(_user32.GetWindowDpiAwarenessContext(window)):
        own = _outer_box(window)
        inside = _client_box(window).clip(own)
    with _Canvas(own) as whole, _Canvas(area) as part:
        if not _user32.PrintWindow(window, whole.dc, _FULL_CONTENT):
            return None
        # Ekran kartıyla çizilen bazı pencerelerde çerçeve geliyor, içi tek renk kalıyor.
        if not inside.is_empty and whole.is_plain(inside):
            return None
        _gdi32.SetStretchBltMode(part.dc, _SMOOTH)
        _gdi32.StretchBlt(
            *(part.dc, outer.left - area.left, outer.top - area.top, outer.width, outer.height),
            *(whole.dc, 0, 0, own.width, own.height, _COPY),
        )
        return part.pixels()


def _copy_screen(area: Box) -> bytes | None:
    with _Canvas(area) as canvas:
        screen = _user32.GetDC(None)
        try:
            done = _gdi32.BitBlt(
                *(canvas.dc, 0, 0, area.width, area.height), *(screen, area.left, area.top, _COPY)
            )
        finally:
            _user32.ReleaseDC(None, screen)
        return canvas.pixels() if done else None


# --- winrt ----------------------------------------------------------------------------------

# Beklemek yalnızca MTA iş parçacığında serbest; çağıranınki STA olabilir (comtypes öyle kurar).
_worker = ThreadPoolExecutor(
    1, "doti-winrt", initializer=init_apartment, initargs=(ApartmentType.MULTI_THREADED,)
)


def run_winrt[T](work: Callable[[], T]) -> T:
    """Windows'un eşzamansız işlerini bekleyen ``work``ü kendi iş parçacığında çalıştırır."""
    return _worker.submit(work).result()


def _encode(picture: Picture, width: int, height: int) -> bytes:
    stream = InMemoryRandomAccessStream()
    quality = BitmapTypedValue(box_single(_JPEG_QUALITY), PropertyType.SINGLE)
    encoder = BitmapEncoder.create_async(
        BitmapEncoder.jpeg_encoder_id, stream, {"ImageQuality": quality}
    ).get()
    box = picture.box
    encoder.set_pixel_data(
        BitmapPixelFormat.BGRA8, BitmapAlphaMode.IGNORE, box.width, box.height, 96, 96, picture.pixels
    )
    transform = encoder.bitmap_transform
    transform.scaled_width, transform.scaled_height = width, height
    # Büyütürken CUBIC yazıyı daha keskin bırakıyor, FANT bulandırıyor.
    shrinking = width * height < box.width * box.height
    transform.interpolation_mode = (
        BitmapInterpolationMode.FANT if shrinking else BitmapInterpolationMode.CUBIC
    )
    encoder.flush_async().get()
    size = stream.size
    data = Buffer(size)
    stream.get_input_stream_at(0).read_async(data, size, InputStreamOptions.NONE).get()
    return bytes(data)
