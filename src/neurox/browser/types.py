"""Tarayıcı parçalarının ortak tipleri."""

from __future__ import annotations

from asyncio import StreamReader, StreamWriter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from neurox.desktop.types import Role

# Sunucu adı ve kapı → bağlantı. Testler sahte siteleri buradan verir.
type Connector = Callable[[str, int], Awaitable[tuple[StreamReader, StreamWriter]]]


@dataclass(frozen=True, slots=True)
class Item:
    """Sayfada numara alan, yani tıklanabilen ya da doldurulabilen tek bir öğe."""

    ref: str  # Playwright'ın verdiği ad (e12, çerçevede f1e3); öğenin adı ve türü aynı kaldıkça değişmez
    role: Role
    name: str
    rest: str = ""  # üstünde yazan ama adında geçmeyen
    value: str = ""  # yazı alanının içeriği, açılır listenin seçili satırı
    url: str = ""  # bağlantının tam adresi
    options: tuple[str, ...] = ()  # açılır listenin seçenekleri
    enabled: bool = True
    checked: bool | None = None  # onay kutusu ve seçenek düğmesi
    selected: bool = False
    expanded: bool | None = None
    required: bool = False
    invalid: bool = False  # site bu alandaki değeri kabul etmemiş
    holds: bool = False  # yazı alanının içinde onay kutusu, düğme gibi öğeler var
    secret: bool = False  # parola ya da ödeme alanı; değeri modele gösterilmez


@dataclass(frozen=True, slots=True)
class Line:
    """Sayfanın okunma sırasındaki bir satırı: yazı ve öğeler karışık durabilir."""

    parts: tuple[str | Item, ...]
    prefix: str = ""  # "# " başlık, "- " madde
    joint: str = " "  # tablo satırında " | "
    inside: str = ""  # yazı alanının içindeki satırsa o alanın ref'i
