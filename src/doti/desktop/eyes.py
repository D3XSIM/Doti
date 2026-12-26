"""Ekranı görme: yakalama ve yazı tanıma tek yerden."""

from doti.desktop.capture import from_relative, grab, to_jpeg
from doti.desktop.ocr import read_text

__all__ = ["from_relative", "grab", "read_text", "to_jpeg"]
