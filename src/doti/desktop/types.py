"""Masaüstü parçalarının ortak tipleri. Bütün yerler gerçek ekran pikselidir (DPI ölçeği uygulanmamış)."""

from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from doti.core.language import later


@dataclass(frozen=True, slots=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    @property
    def is_empty(self) -> bool:
        return self.width <= 0 or self.height <= 0

    def contains(self, point: tuple[int, int]) -> bool:
        return self.left <= point[0] < self.right and self.top <= point[1] < self.bottom

    def clip(self, other: Self) -> Box:
        """Kesişim; kesişmiyorsa boş kutu."""
        return Box(
            max(self.left, other.left),
            max(self.top, other.top),
            min(self.right, other.right),
            min(self.bottom, other.bottom),
        )


class Role(StrEnum):
    """Değerler modele giden listede ve izin kurallarında geçer; gösterilirken ``t`` ile çevrilir."""

    BUTTON = later("düğme")
    EDIT = later("yazı alanı")
    CHECK = later("onay kutusu")
    RADIO = later("seçenek")
    COMBO = later("açılır liste")
    ITEM = later("liste öğesi")
    TREE = later("ağaç öğesi")
    MENU = later("menü öğesi")
    TAB = later("sekme")
    LINK = later("bağlantı")
    SLIDER = later("kaydırıcı")
    DOCUMENT = later("belge")
    TEXT = later("etiket")  # "yazı" olsaydı model yaz aracını buna yöneltirdi
    IMAGE = later("resim")
    OTHER = later("öğe")


@dataclass(frozen=True, slots=True)
class Element:
    """Penceredeki tek bir öğenin okunduğu andaki hâli."""

    key: Hashable  # aynı öğe yeniden okununca aynı kalır; adı değişse de
    role: Role
    name: str
    box: Box
    value: str = ""  # yazı alanının içeriği; parola alanında her zaman boş
    enabled: bool = True
    password: bool = False
    checked: bool | None = None  # onay kutusu ve açma/kapama düğmesi
    selected: bool | None = None
    expanded: bool | None = None  # açılır liste, menü, ağaç dalı
    focused: bool = False  # klavye odağı bunda
    visible: bool = True  # yanlışsa listenin kaydırılmamış bölümünde; ``box`` boş olabilir
    shortcut: str = ""  # Alt ile basınca öğeyi çalıştıran harf, bildirdiyse


@dataclass(frozen=True, slots=True)
class Window:
    handle: int
    title: str
    program: str  # "notepad.exe"; mağaza uygulamasında çerçevenin değil asıl programın adı, küçük harf
    class_name: str
    pid: int  # ``program``ın süreci
    box: Box
    minimized: bool = False
    front: bool = False


@dataclass(frozen=True, slots=True)
class Picture:
    """Ekranın bir parçası: satırları yukarıdan aşağı, 4 baytlık BGRA."""

    pixels: bytes
    box: Box  # ekrandaki yeri; genişliği ve yüksekliği görüntününkiyle aynıdır


@dataclass(frozen=True, slots=True)
class TextLine:
    text: str
    box: Box


class Halted(Exception):
    """Fare ve klavye kullanımı yarıda kesildi. Mesaj modele ve kullanıcıya gider, Türkçedir."""
