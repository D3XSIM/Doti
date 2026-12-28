"""Windows'un kendi yazı tanıması: görüntüdeki yazıları ekrandaki yerleriyle okur."""

from __future__ import annotations

import cmath
import math
import re
import struct
from collections.abc import Iterator
from itertools import chain, pairwise

from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import (
    BitmapAlphaMode,
    BitmapDecoder,
    BitmapInterpolationMode,
    BitmapPixelFormat,
    BitmapTransform,
    ColorManagementMode,
    ExifOrientationMode,
    SoftwareBitmap,
)
from winrt.windows.media.ocr import OcrEngine, OcrLine, OcrWord
from winrt.windows.storage.streams import InMemoryRandomAccessStream

from doti.core.language import current, of_windows, t, tag
from doti.desktop.capture import run_winrt
from doti.desktop.types import Box, Picture, TextLine

_ENLARGE = 2.0  # 9-11 punto yazıda isabeti artırıyor, daha fazlası yalnızca yavaşlatıyor
_COLUMN_GAP = 2.0  # satır yüksekliğinin katı
_MIN_ANGLE = 0.2  # derece; daha azı ölçüm gürültüsü

# Eş aralıklı yazı tiplerinde noktalamanın yanındaki dar boşluk sözcük arası sanılıyor:
# "C :", "https: //", "1 .234,56", "ayse@ornek. com", "rapor_2026. docx"
_FALSE_SPACES = (
    (re.compile(r" (?=:)|(?<=[:/]) (?=/)|(?<=[\dıI]) (?=[.,]\d)"), ""),
    (re.compile(r"(\w[@/\\_.]\S*\.) (?=[a-zçğıöşü\d])"), r"\1"),
)


class OcrUnavailable(RuntimeError):
    """Bilgisayarda hiç yazı tanıma dili yok. Mesajı kullanıcıya gösterilebilir."""


def read_text(picture: Picture) -> list[TextLine]:
    """Görüntüdeki satırlar, yukarıdan aşağı. Büyük/küçük harf ve "1"/"ı" karışabilir."""
    return run_winrt(lambda: _recognize(picture))


def _recognize(picture: Picture) -> list[TextLine]:
    engine = _create_engine()
    longest = max(picture.box.width, picture.box.height)
    bitmap = _load(picture, min(_ENLARGE, OcrEngine.max_image_dimension / longest))
    found = engine.recognize_async(bitmap).get()
    across = picture.box.width / bitmap.pixel_width
    down = picture.box.height / bitmap.pixel_height
    lines = [
        _text_line(words, picture.box, across, down) for line in found.lines for words in _split_columns(line)
    ]
    angle = found.text_angle or 0.0
    # Sıra döndürmeden önce bulunur: eğik sayfada aynı satırın iki ucu farklı yüksekliktedir.
    return [TextLine(line.text, _turned(line.box, angle, picture.box)) for line in _in_reading_order(lines)]


def _create_engine() -> OcrEngine:
    for spoken in (of_windows(), current()):  # ekrandaki programlar Doti'nin değil Windows'un dilindedir
        if OcrEngine.is_language_supported(language := Language(tag(spoken))):
            return OcrEngine.try_create_from_language(language)
    if engine := OcrEngine.try_create_from_user_profile_languages():
        return engine
    for language in OcrEngine.available_recognizer_languages:
        return OcrEngine.try_create_from_language(language)
    raise OcrUnavailable(
        t(
            "Windows'ta yazı tanıma dili kurulu değil. Ayarlar > Zaman ve dil > Dil ve bölge "
            "bölümünden dil paketinin «Optik karakter tanıma» özelliğini ekle."
        )
    )


def _load(picture: Picture, scale: float) -> SoftwareBitmap:
    width, height = picture.box.width, picture.box.height
    size = len(picture.pixels)
    # Eksi yükseklik: satırlar yukarıdan aşağı.
    header = struct.pack("<2sIIIIiiHHIIiiII", b"BM", 54 + size, 0, 54, 40, width, -height, 1, 32, *[0] * 6)
    stream = InMemoryRandomAccessStream()
    stream.write_async(header + picture.pixels).get()
    stream.seek(0)
    transform = BitmapTransform()
    transform.scaled_width = max(1, int(width * scale))
    transform.scaled_height = max(1, int(height * scale))
    transform.interpolation_mode = BitmapInterpolationMode.LINEAR
    decoder = BitmapDecoder.create_async(BitmapDecoder.bmp_decoder_id, stream).get()
    return decoder.get_software_bitmap_async(
        BitmapPixelFormat.BGRA8,
        BitmapAlphaMode.IGNORE,
        transform,
        ExifOrientationMode.IGNORE_EXIF_ORIENTATION,
        ColorManagementMode.DO_NOT_COLOR_MANAGE,
    ).get()


# --- satırlar -------------------------------------------------------------------------------


def _split_columns(line: OcrLine) -> Iterator[list[OcrWord]]:
    """Tanıma, aynı hizadaki birbirinden uzak iki sütunu tek satır sayabiliyor."""
    words = list(line.words)
    limit = _COLUMN_GAP * max(word.bounding_rect.height for word in words)
    part = words[:1]
    for before, word in pairwise(words):
        end = before.bounding_rect.x + before.bounding_rect.width
        if word.bounding_rect.x - end > limit:
            yield part
            part = []
        part.append(word)
    yield part


def _text_line(words: list[OcrWord], origin: Box, across: float, down: float) -> TextLine:
    text = " ".join(word.text for word in words)
    for pattern, replacement in _FALSE_SPACES:
        text = pattern.sub(replacement, text)
    rects = [word.bounding_rect for word in words]
    box = Box(
        origin.left + math.floor(min(rect.x for rect in rects) * across),
        origin.top + math.floor(min(rect.y for rect in rects) * down),
        origin.left + math.ceil(max(rect.x + rect.width for rect in rects) * across),
        origin.top + math.ceil(max(rect.y + rect.height for rect in rects) * down),
    )
    return TextLine(text, box)


def _turned(box: Box, angle: float, picture: Box) -> Box:
    """Tanıma eğik yazıyı önce düzeltir, yerini de düzeltilmiş görüntüye göre bildirir; bu, asıl yeridir."""
    center = complex(*picture.center)
    turn = cmath.rect(1, math.radians(angle)) if abs(angle) >= _MIN_ANGLE else 1
    corners = [
        center + (complex(x, y) - center) * turn for x in (box.left, box.right) for y in (box.top, box.bottom)
    ]
    xs, ys = [corner.real for corner in corners], [corner.imag for corner in corners]
    turned = Box(math.floor(min(xs)), math.floor(min(ys)), math.ceil(max(xs)), math.ceil(max(ys)))
    return turned.clip(picture)


def _in_reading_order(lines: list[TextLine]) -> list[TextLine]:
    rows: list[list[TextLine]] = []
    for line in sorted(lines, key=lambda line: line.box.top):
        if rows and line.box.center[1] < rows[-1][0].box.bottom:
            rows[-1].append(line)
        else:
            rows.append([line])
    return list(chain.from_iterable(sorted(row, key=lambda line: line.box.left) for row in rows))
