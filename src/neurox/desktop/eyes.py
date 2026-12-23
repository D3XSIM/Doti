"""Ekranı görme: yakalama ve yazı tanıma tek yerden."""

from neurox.desktop.capture import from_relative, grab, to_jpeg
from neurox.desktop.ocr import read_text

__all__ = ["from_relative", "grab", "read_text", "to_jpeg"]
