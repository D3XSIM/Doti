"""Kullanıcının açık duran belgeleri.

"Liste yaz" denince küçük model, yeni belge açmak yerine açık duran başka bir belgeye yazabiliyor, onu
silebiliyor. Dolu belgeye ilk dokunuş bu yüzden geri çevrilir. Model bunu görüp sonraki mesajında yinelerse
o belgeyi kastettiği anlaşılır.
"""

from __future__ import annotations

import re
from collections.abc import Hashable
from dataclasses import dataclass, field

from doti.core import words
from doti.desktop.rules import plain
from doti.desktop.types import Element, Role, Window

CARET_KEYS = {"up", "down", "left", "right", "home", "end", "pageup", "pagedown"}
_HARMLESS = {*CARET_KEYS, "esc", "ctrl", "alt", "shift", "win", "menu"}
_HARMLESS |= {f"f{number}" for number in range(1, 25)} - {"f5"}  # Not Defteri'nde f5 saati yazar
_HARMLESS_WITH_CTRL = {*CARET_KEYS, *"acfghnopstw+-0", "insert", "esc", "tab", "f4", "ctrl", "shift"}
_EDITS_WITH_ALT = {"backspace", "up", "down"}  # eski "geri al"; kod düzenleyicilerinde satırı taşır
_CHANGES = re.compile(
    r"(kes|geri al|yinele|(tumunu )?temizle|cut|undo|redo|clear)\b|.*\b(yapistir|paste)\b" + words.CHANGES
)
_CHANGES_IN_MENU = re.compile(r"(sil|delete)\b|.*\b(saat|tarih|time|date)\b" + words.CHANGES_IN_MENU)
_REPLACES = re.compile(r"((tumunu|hepsini) )?degistir\b|replace\b" + words.REPLACES)
_UNSAVED = re.compile(r"^[*●•\s]+|[*●•\s]+$")  # başlıktaki "kaydedilmedi" işareti


def edits(last: str, held: set[str]) -> bool:
    """Tuş, imlecin durduğu metni değiştirebilir mi? Bilinmeyen kısayol değiştirir sayılır."""
    if "win" in held:
        return False
    if "alt" in held and "ctrl" not in held:
        return last in _EDITS_WITH_ALT
    if "ctrl" in held and "alt" not in held:
        return last not in _HARMLESS_WITH_CTRL
    return last not in _HARMLESS


def changes_text(element: Element) -> bool:
    """Kes, Yapıştır, Geri al gibi, klavyenin durduğu metni değiştiren menü öğesi ya da düğme mi?"""
    if element.role not in (Role.MENU, Role.BUTTON):
        return False
    name = plain(element.name).strip()
    return bool(_CHANGES.match(name) or (element.role is Role.MENU and _CHANGES_IN_MENU.match(name)))


def replaces_text(element: Element) -> bool:
    """Klavye Bul kutusundayken de belgeyi değiştiren düğme. Menüdeki "Değiştir..." yalnızca kutuyu açar."""
    return element.role is Role.BUTTON and bool(_REPLACES.match(plain(element.name).strip()))


def place_of(window: Window) -> tuple[int, str]:
    """Penceredeki belge. Aynı pencerede başkası açılınca başlık değişir."""
    return window.handle, _UNSAVED.sub("", window.title)


@dataclass(slots=True)
class OpenDocuments:
    _step: tuple[int, int] = (0, 0)  # kaçıncı istek, modelin o istekteki kaçıncı mesajı
    _refused: dict[Hashable, tuple[int, int]] = field(default_factory=dict)
    _meant: set[Hashable] = field(default_factory=set)
    # Modelin bıraktığı içerik ve belgenin tümüyle onun olup olmadığı. Kaydedince başlık değişir, bu değişmez.
    _left: dict[Hashable, tuple[str, bool]] = field(default_factory=dict)
    wanted_new: bool = False  # retten sonra yeni belge açılmak istendi

    def begin(self, step: tuple[int, int]) -> None:
        if step[0] != self._step[0]:  # önceki istekte söylenen belge bu istekte söylenmiş sayılmaz
            self._refused.clear()
            self._meant.clear()
            self.wanted_new = False
            self._left = {key: left for key, left in self._left.items() if left[1]}
        self._step = step

    def forget(self) -> None:
        self._refused.clear()
        self._meant.clear()
        self._left.clear()
        self.wanted_new = False

    def expect_new(self) -> None:
        """Model boş belge açmayı denedi: sıradaki yazı eskisine gidiyorsa onu kastetmiyor."""
        self.wanted_new |= bool(self._refused)
        self._refused.clear()

    def is_own(self, window: Window, document: Element) -> bool:
        """Boş ya da içindekinin tümünü model yazmış."""
        text = document.value.strip()  # boş zengin metinde de bir satır sonu vardır
        return not text or self._left.get((window.handle, document.key)) == (text, True)

    def may_change(self, window: Window, document: Element) -> bool:
        text, where = document.value.strip(), (place_of(window), document.key)
        left = self._left.get((window.handle, document.key))
        if not text or where in self._meant or (left and left[0] == text):
            return True
        if self._refused.setdefault(where, self._step) >= self._step:
            return False  # aynı mesajdaki sonraki çağrı reddi görmeden yazılmıştır
        self._meant.add(where)
        return True

    def leave(self, window: Window, document: Element, is_own: bool) -> None:
        """İşlem bitti: belge artık modelin bıraktığı gibidir."""
        self._refused.clear()
        self.wanted_new = False
        if not is_own:  # kendi belgesi içeriğinden tanınır; aynı yerde sonra kullanıcınınki açılabilir
            self._meant.add((place_of(window), document.key))
        self._left[window.handle, document.key] = document.value.strip(), is_own
