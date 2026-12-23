"""Masaüstü oturumu: öğelere numara verir, işlemi en güvenli yoldan yapar ve sonucunda ne değiştiğini söyler.

Model ham koordinat yazmaz. Numaralar okumalar arasında aynı kalır; numaranın gösterdiği öğe o arada
değiştiyse ya da kaybolduysa işlem yapılmaz. Buradaki yöntemler eşzamanlıdır, iş parçacığında çalıştırılır.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from neurox.core.messages import Image
from neurox.core.paths import fold
from neurox.desktop.rules import LAUNCHERS, TYPABLE, UNTOUCHABLE, refuse_field, refuse_secret, risk_of
from neurox.desktop.types import Box, Element, Halted, Picture, Role, Window
from neurox.tools.base import ToolError

MAX_LINES = 150
MAX_CHARS = 7000
FEW_ELEMENTS = 10  # bundan az öğesi olan pencere yazı tanımayla da okunur
MANY_CHANGES = 25  # daha çok şey değiştiyse fark yerine yeni liste verilir
SETTLE_SECONDS = 2.0
_POLL = 0.15
_CHANGED_PIXELS = 0.1
_NOTCHES = 5  # tekerlekle bir sayfa

Button = Literal["sol", "cift", "sag"]
Direction = Literal["asagi", "yukari"]


@dataclass(frozen=True, slots=True)
class Shown:
    """Numaralı öğe."""

    number: int
    window: Window
    element: Element
    picture: Picture | None = None  # yalnızca görüntüde bulunan öğenin o andaki görünüşü

    @property
    def target(self) -> str:
        """İzin sorusunda ve kurallarda geçen hedef: ``notepad.exe: düğme «Kaydet»``."""
        return f"{self.window.program}: {label(self.element)}"


@dataclass(frozen=True, slots=True)
class View:
    """Bir pencerenin ve ona bağlı açılır pencerelerin okunmuş hâli."""

    window: Window
    shown: list[Shown]
    complete: bool = True
    locked: bool = False  # bu, arkasındaki pencereyi kilitleyen bir iletişim kutusu


@dataclass(frozen=True, slots=True)
class Outcome:
    text: str
    window: Window | None
    image: Image | None = None


class Desktop:
    """``windows``, ``automation``, ``eyes``, ``guard`` ve ``hands`` testte sahteleriyle değiştirilir."""

    def __init__(
        self,
        windows: Any = None,
        automation: Any = None,
        eyes: Any = None,
        guard: Any = None,
        hands: Any = None,
    ) -> None:
        self._windows, self._guard = windows, guard
        self._automation, self._eyes, self._hands = automation, eyes, hands
        self._watch: Any = None
        self._current = 0  # en son kullanılan pencere
        self._known: set[int] = set()  # son bakışta açık olan pencereler
        self._numbers: dict[Hashable, int] = {}
        self._shown: dict[int, Shown] = {}

    # --- parçalar: ağır modüller ilk kullanımda yüklenir ------------------------------------

    @property
    def windows(self) -> Any:
        if self._windows is None:
            from neurox.desktop import windows

            self._windows = windows
        return self._windows

    @property
    def automation(self) -> Any:
        if self._automation is None:
            from neurox.desktop.uia import Automation

            self._automation = Automation()
        return self._automation

    @property
    def eyes(self) -> Any:
        if self._eyes is None:
            from neurox.desktop import eyes

            self._eyes = eyes
        return self._eyes

    @property
    def guard(self) -> Any:
        if self._guard is None:
            from neurox.desktop import guard

            self._guard = guard
        return self._guard

    @property
    def hands(self) -> Any:
        if self._hands is None:
            from neurox.desktop.input import Hands

            self._hands = Hands
        return self._hands

    @property
    def watch(self) -> Any:
        """Tek nesne: imleç NeuroX'in son bıraktığı yerdeyse sonraki işlem beklemeden başlar."""
        if self._watch is None:
            self._watch = self.guard.UserWatch()
        return self._watch

    # --- denetimler -------------------------------------------------------------------------

    def check_allowed(self) -> None:
        """FACEIT ya da oyun açıkken ekran okunmaz, fare ve klavye kullanılmaz. Hiçbir mod bunu aşmaz."""
        if reason := self.guard.game_running():
            raise ToolError(
                f"Masaüstü kontrolü kapalı: {reason}. Oyun hilesi korumaları bunu hile sanabilir. "
                "Kullanıcıya bunu söyle; oyunu kapatınca yeniden denenebilir."
            )

    def check_touchable(self, window: Window) -> None:
        self.check_allowed()
        if window.program in self.windows.TERMINALS:
            raise ToolError(
                f"{window.program} bir komut penceresi; orada fare ve klavye kullanılmaz. "
                "Komut için komut_calistir aracını kullan."
            )
        if window.handle in self.windows.own_windows():
            raise ToolError("Bu, NeuroX'in kendi penceresi; NeuroX kendi izin sorularını yanıtlayamaz.")
        if what := UNTOUCHABLE.get(window.program):
            raise ToolError(f"Bu bir {what}. Bunu kullanıcı kendisi yapmalı.")
        if window.program in LAUNCHERS:
            raise ToolError("Başlat menüsü kullanılmaz. Program açmak için uygulama_ac aracını kullan.")
        if self.windows.is_elevated(window.pid):
            raise ToolError(
                f"{window.program} yönetici olarak çalışıyor; Windows ona dışarıdan müdahale ettirmiyor. "
                "Bunu kullanıcı kendisi yapmalı."
            )

    # --- pencere seçme ----------------------------------------------------------------------

    def open_windows(self) -> list[Window]:
        self.check_allowed()
        return self.windows.list_windows()

    def pick(self, name: str = "") -> Window:
        """Adı geçen pencere; ad verilmezse yeni açılıp öne gelen, yoksa en son kullanılan.

        Kullanıcının o sırada öne getirdiği başka bir pencere seçilmez: model oraya yazmak istemiyordu.
        """
        own = self.windows.own_windows()
        listed = [w for w in self.open_windows() if w.handle not in own]
        window = self._find(name, listed) if name.strip() else self._usual(listed)
        self._use(window)
        self._known = {w.handle for w in listed}
        return window

    def current(self) -> Window:
        """``pick``in son seçtiği pencere: iş, kullanıcının onayladığı pencerede yapılır."""
        self.check_allowed()
        return self._refreshed(self._current)

    def _use(self, window: Window) -> None:
        self._current = window.handle

    def _refreshed(self, handle: int) -> Window:
        window = self.windows.window(handle)
        if window is None:
            raise ToolError("Pencere kapanmış. pencereler aracıyla açık olanlara bak.")
        return window

    def _usual(self, listed: list[Window]) -> Window:
        others = [w for w in listed if w.program not in self.windows.TERMINALS]
        front = next((w for w in others if w.front), None)
        current = self.windows.window(self._current) if self._current else None
        if front and (current is None or front.handle not in self._known):
            return front
        window = current or next((w for w in others if not w.minimized), None)
        if window is None:
            raise ToolError("Açık pencere yok. Önce uygulama_ac ile programı aç.")
        return window

    def _find(self, name: str, listed: list[Window]) -> Window:
        words = fold(name).removesuffix(".exe").split()
        titled = [w for w in listed if all(word in fold(w.title) for word in words)]
        named = [w for w in listed if fold(w.program).removesuffix(".exe") == " ".join(words)]
        if found := titled or named:
            return next((w for w in found if w.handle == self._current), found[0])
        titles = ", ".join(f"«{w.title}»" for w in listed[:15]) or "yok"
        raise ToolError(
            f"'{name}' adında açık pencere yok. Açık olanlar: {titles}. Kapalıysa uygulama_ac ile aç."
        )

    # --- okuma ------------------------------------------------------------------------------

    def look(self, window: Window, find: str = "") -> str:
        """Pencerenin numaralı öğeleri; ``find`` verilirse yalnızca uyanlar."""
        return self.listing(self.read(window), find)

    def read(self, window: Window) -> View:
        dialog = self.windows.dialog_of(window.handle)
        main = dialog or window
        if main.minimized:
            raise ToolError(
                f"«{main.title}» simge durumunda, içeriği okunamıyor. Önce pencereler(one_getir=...) çağır."
            )
        parts = [p for p in self.windows.popups(main.handle) if p.handle != main.handle] + [main]
        # Açılır liste ve iletişim kutusu, sahibi olan pencerenin içinde de görünebilir; bir kez yazılır.
        found: dict[Hashable, Shown] = {}
        places: dict[tuple[str, str, Box], int] = {}
        complete = True
        for part in parts:
            reading = self.automation.read(part.handle)
            if not reading.complete and not reading.elements:  # çok büyük pencere ikinci okumada yetişir
                reading = self.automation.read(part.handle)
            complete &= reading.complete
            owner = part if part.title else main  # menülerin başlığı olmaz
            for element in reading.elements:
                place = element.role, element.name, element.box
                if element.key in found or places.get(place, part.handle) != part.handle:
                    continue
                if not element.box.is_empty:
                    places[place] = part.handle
                found[element.key] = self._number(owner, element)
        shown = list(found.values())
        if sum(s.element.visible for s in shown) < FEW_ELEMENTS:
            shown += self._read_texts(main, [s.element for s in shown])
        return View(main, shown, complete, dialog is not None)

    def _read_texts(self, window: Window, known: Sequence[Element]) -> list[Shown]:
        """UI Automation'ın görmediği yazılar, görüntüden tanınarak."""
        try:
            picture = self.eyes.grab(window.handle, window.box)
            lines = self.eyes.read_text(picture)
        except (ValueError, OSError, RuntimeError):
            return []  # pencere o anda kapandı ya da yazı tanıma dili kurulu değil; öğe listesi yine geçerli
        names = {fold(e.name) for e in known} | {fold(e.value) for e in known}
        return [self._seen(window, n.text, n.box, picture) for n in lines if fold(n.text) not in names]

    def _seen(self, window: Window, name: str, box: Box, picture: Picture) -> Shown:
        """Görüntüde bulunan şey. Aynı yerdeki aynı yazı aynı numarayı alır."""
        element = Element(("görüntü", window.handle, name, box), Role.TEXT, name, box)
        return self._number(window, element, crop(picture, box))

    def _number(self, window: Window, element: Element, picture: Picture | None = None) -> Shown:
        number = self._numbers.setdefault(element.key, len(self._numbers) + 1)
        return Shown(number, window, element, picture)

    def show(self, item: Shown) -> str:
        """Modele giden satır. Model yalnızca kendisine gösterilen hâldeki öğeye basabilir."""
        self._shown[item.number] = item
        return f"{item.number} {describe(item.element)}"

    def listing(self, view: View, find: str = "") -> str:
        head = f"Pencere: «{view.window.title}» ({view.window.program})"
        if view.locked:
            head += "\nBu iletişim kutusu cevaplanmadan arkasındaki pencere kullanılamaz."
        shown = [s for s in view.shown if s.element.visible]
        hidden = len(view.shown) - len(shown)
        if find.strip():
            words = fold(find).split()
            shown = [s for s in view.shown if all(w in fold(describe(s.element)) for w in words)]
            if not shown:
                hint = "Aramasız ekrani_oku ya da ekran_goruntusu(bul=...) dene."
                return f"{head}\n'{find}' geçen öğe yok. {hint}"
        lines: list[str] = []
        for item in shown:
            if len(lines) >= MAX_LINES or sum(map(len, lines)) > MAX_CHARS:
                break
            lines.append(self.show(item))
        notes = []
        if rest := len(shown) - len(lines):
            notes.append(f"{rest} öğe daha var; aradığını ekrani_oku(ara=...) ile bul.")
        if hidden and not find.strip():
            notes.append(
                f"Ekranda görünmeyen {hidden} öğe daha var; kaydir ya da ekrani_oku(ara=...) ile bul."
            )
        if not view.complete:
            notes.append("Pencere tam okunamadı; liste eksik olabilir.")
        if not lines:
            notes.append("Okunabilen öğe yok. ekran_goruntusu ile bak.")
        return "\n".join([head, *lines, *(f"[{note}]" for note in notes)])

    def changes(self, before: View, after: View) -> list[str] | None:
        """Değişen öğelerin satırları; farkı anlatmaya değmeyecek kadar çoksa ``None``."""
        old = {s.number: s.element for s in before.shown if s.element.visible}
        new = {s.number: s for s in after.shown if s.element.visible}
        notes = {}
        for number, item in new.items():
            if number not in old:
                notes[number] = "yeni"
            elif describe(item.element) != (then := describe(old[number])):
                notes[number] = f"önce: {then}"
        if len(notes) > MANY_CHANGES:
            return None
        lines = [f"{self.show(new[number])} ({note})" for number, note in notes.items()]
        gone = [f"{number} {label(old[number])}" for number in old if number not in new]
        if gone:
            more = f" ve {len(gone) - 5} öğe daha" if len(gone) > 5 else ""
            lines.append(f"Kaybolanlar: {'; '.join(gone[:5])}{more}")
        return lines

    # --- numarayı çözme ---------------------------------------------------------------------

    def item(self, number: int) -> Shown:
        if number not in self._shown:
            raise ToolError(f"{number} numaralı öğe yok. Numaraları ekrani_oku verir; önce onu çağır.")
        return self._shown[number]

    def _live(self, item: Shown) -> Element:
        """Öğenin şu anki hâli. Gösterilenden başka bir şeye dönüştüyse işlem yapılmaz."""
        if item.picture is not None:
            now = self.eyes.grab(item.window.handle, item.element.box)
            if difference(item.picture, now) > _CHANGED_PIXELS:
                raise ToolError(
                    "Ekranın o bölümü değişmiş. ekrani_oku ya da ekran_goruntusu ile yeniden bak."
                )
            return item.element
        live = self.automation.current(item.element.key)
        if live is None:
            raise ToolError(f"{item.number} numaralı öğe artık yok. ekrani_oku ile yeniden bak.")
        if (live.role, live.name) != (item.element.role, item.element.name):
            now_shown = self.show(self._number(item.window, live))
            raise ToolError(
                f"{item.number} numaralı öğe değişmiş. Önce {describe(item.element)} idi, şimdi: "
                f"{now_shown}. Hâlâ gerekiyorsa yeniden çağır."
            )
        if not live.enabled:
            raise ToolError(f"{label(live)} şu anda basılamaz durumda (soluk). Önce ne gerektiğine bak.")
        return live

    # --- işlemler ---------------------------------------------------------------------------

    def press(self, number: int, button: Button, stop: threading.Event) -> Outcome:
        item = self.item(number)
        work = _Work(self, item.window, stop)
        live = self._live(item)
        before = self.read(work.window)
        done = False
        if live.role in (Role.EDIT, Role.DOCUMENT):
            work.activate()  # yazı alanına basmak klavyeyi oraya götürür; arkadaki pencereye gidemez
        if button != "sag" and item.picture is None:
            work.check()
            try:
                done = (self.automation.open if button == "cift" else self.automation.press)(live.key)
            except ValueError as error:
                raise ToolError(str(error)) from None
        if not done:
            work.click(live, button)
        verb = {"sol": "Basıldı", "cift": "Çift tıklandı", "sag": "Sağ tıklandı"}[button]
        return work.report(f"{verb}: {number} {label(live)}.", before)

    def bring_front(self, window: Window, stop: threading.Event) -> Outcome:
        work = _Work(self, window, stop)
        work.activate()
        fresh = self._refreshed(window.handle)
        return Outcome(f"Öne getirildi.\n{self.look(fresh)}", fresh)

    def write(
        self, text: str, window: Window, item: Shown | None, clear: bool, enter: bool, stop: threading.Event
    ) -> Outcome:
        work = _Work(self, window, stop)
        live = self._live(item) if item else None
        if item and live:
            refuse_field(text, live, work.window, seen=item.picture is not None)
        before = self.read(work.window)
        work.check()
        if item is None or live is None:
            work.type(text)
        elif not self._set_directly(live, item, text, clear):
            self._focus(work, live, item)
            if clear:
                work.keys("ctrl+a")
                work.keys("delete")
            elif item.picture is None:
                work.keys("ctrl+end")
            work.type(text)
        note = "Yazıldı."
        if item and live and item.picture is None:
            now = self.automation.value(live.key)
            if now is not None and _flat(text) not in _flat(now):
                note = "Yazı gönderildi ama alanda tam görünmüyor; içeriğini kontrol et."
        if enter:
            if item and live:
                self._focus(work, live, item)
            work.keys("enter")
            note += " Enter'a basıldı."
        return work.report(note, before)

    def _set_directly(self, live: Element, item: Shown, text: str, clear: bool) -> bool:
        """Klavyesiz yazma: odak gerekmez, araya başka tuş karışmaz. Dolu belge baştan yazılmaz."""
        if item.picture is not None or live.role is Role.COMBO:
            return False
        old = self.automation.value(live.key)
        if old is None or (live.role is Role.DOCUMENT and old and not clear):
            return False
        return self.automation.set_value(live.key, text if clear else old + text)

    def _focus(self, work: _Work, live: Element, item: Shown) -> None:
        work.activate()
        if item.picture is not None or not self.automation.focus(live.key):
            work.click(live, "sol")

    def keys(self, keys: str, window: Window, stop: threading.Event) -> Outcome:
        work = _Work(self, window, stop)
        before = self.read(work.window)
        work.keys(keys)
        return work.report(f"Basıldı: {keys}.", before)

    def scroll(
        self, direction: Direction, pages: int, window: Window, item: Shown | None, stop: threading.Event
    ) -> Outcome:
        work = _Work(self, window, stop)
        before = self.read(work.window)
        down = pages if direction == "asagi" else -pages
        live = self._live(item) if item else None
        if live is not None:
            areas = [live]
        else:  # numara verilmediyse pencerenin en büyük kaydırılabilir bölümü
            areas = sorted((s.element for s in before.shown if s.element.visible), key=_area, reverse=True)[
                :6
            ]
        work.check()
        if not any(self.automation.scroll(area.key, down) for area in areas):
            work.wheel(live.box if live else work.window.box, _NOTCHES * down)
        return work.report("Aşağı kaydırıldı." if down > 0 else "Yukarı kaydırıldı.", before, full=True)

    # --- görüntü ----------------------------------------------------------------------------

    def photograph(self, window: Window) -> tuple[Picture, Image]:
        if window.minimized:
            raise ToolError(f"«{window.title}» simge durumunda. Önce pencereler(one_getir=...) çağır.")
        try:
            picture = self.eyes.grab(window.handle, window.box)
        except ValueError as error:
            raise ToolError(str(error)) from None
        return picture, self.eyes.to_jpeg(picture)

    def add_found(self, window: Window, picture: Picture, what: str, values: Sequence[float]) -> int | None:
        """Modelin görüntüde gösterdiği yere numara verir; kutu anlamsızsa ``None``."""
        box = self.eyes.from_relative(values, picture.box)
        if box.width < 3 or box.height < 3:
            return None
        found = self._seen(window, what, box, picture)
        self.show(found)
        return found.number


class _Work:
    """Tek bir işlem: kullanıcı fareyi bırakana kadar bekler, her adımdan önce durdurma koşullarına bakar."""

    def __init__(self, desktop: Desktop, window: Window, stop: threading.Event) -> None:
        self.window = desktop._refreshed(window.handle)
        desktop.check_touchable(self.window)
        desktop._use(self.window)
        self._desktop, self._stop = desktop, stop
        desktop.watch.wait_until_still(stop)
        self._hands = desktop.hands(self.check, moved=desktop.watch.moved_to)
        self._touched = False  # fare ya da klavye kullanıldı mı
        windows = desktop.windows
        listed = [w.handle for w in windows.list_windows()]
        self._open = {*listed, window.handle}
        # Kutu kapanınca kullanılacak pencere: sahibi, sahibi belirtilmemişse kilitlediği pencere
        self._owner = windows.owner_of(window.handle) or next(
            (h for h in listed if (box := windows.dialog_of(h)) and box.handle == window.handle), 0
        )

    def check(self) -> None:
        if self._stop.is_set():
            raise Halted("Durduruldu.")
        self._desktop.watch.check()
        if reason := self._desktop.guard.game_running():
            raise Halted(f"Masaüstü kontrolü kapandı: {reason}.")
        if self._touched and not self._is_ours(self._front()):
            raise Halted("Öne başka bir pencere geldi; yanlış yere yazılmasın diye durduruldu.")

    def _front(self) -> int:
        front = self._desktop.windows.front_window()
        return front.handle if front else 0

    def _is_ours(self, handle: int) -> bool:
        if handle == self.window.handle:
            return True
        return any(handle == popup.handle for popup in self._desktop.windows.popups(self.window.handle))

    # --- fare ve klavye ---

    def activate(self) -> None:
        if self._is_ours(self._front()):
            return
        activate = self._desktop.windows.activate
        if not activate(self.window.handle):
            self._hands.nudge()  # Windows öne getirme iznini son girdiyi üretene verir
            if activate(self.window.handle):
                return
            raise ToolError(
                f"«{self.window.title}» öne getirilemedi. Kullanıcıdan pencereye bir kez tıklamasını iste."
            )

    def click(self, element: Element, button: Button) -> None:
        self._desktop.automation.show(element.key)
        self.activate()
        live = self._desktop.automation.current(element.key) or element
        point = self._point_in(live.box, label(live))
        self._touched = True
        self._hands.click(point, "sag" if button == "sag" else "sol", 2 if button == "cift" else 1)

    def wheel(self, box: Box, notches: int) -> None:
        self.activate()
        point = self._point_in(box, "Kaydırılacak bölüm")
        self._touched = True
        self._hands.scroll(point, notches)

    def _point_in(self, box: Box, what: str) -> tuple[int, int]:
        """Kutunun görünen bölümünün ortası; orada gerçekten bu pencere duruyorsa."""
        window = self._desktop._refreshed(self.window.handle)
        inside = box.clip(window.box)
        if box.is_empty:
            raise ToolError(f"{what} ekranda görünmüyor. Önce kaydir ile görünür yap.")
        point = (box if inside.is_empty else inside).center  # menüler pencereden taşabilir
        if not self._is_ours(self._desktop.windows.window_at(point)):
            raise ToolError(f"{what} başka bir pencerenin altında kalıyor ya da pencerenin dışında.")
        return point

    def type(self, text: str) -> None:
        focused = self._before_keyboard()
        refuse_secret(text, focused.name if focused else "", self.window, known=focused is not None)
        self._hands.type_text(text)

    def keys(self, keys: str) -> None:
        """Yapıştırılan ya da önceden yazılmış metin de Enter ile gidebilir; aynı yasaklar geçerlidir."""
        from neurox.desktop.input import parse_keys

        focused = self._before_keyboard()
        name = focused.name if focused else ""
        presses = {key.name for key in parse_keys(keys)} & {"enter", "space"}
        refuse_secret(
            focused.value if focused and presses else "", name, self.window, known=focused is not None
        )
        if focused and presses and focused.role not in TYPABLE and risk_of(self.window, name)[0]:
            raise ToolError(f"Klavye {label(focused)} üzerinde. Ona tuşla değil, numarasıyla tikla ile bas.")
        self._hands.press(keys)

    def _before_keyboard(self) -> Element | None:
        self.activate()
        self._touched = True
        focused = self._desktop.automation.focused()
        if focused is not None and focused.password:
            raise ToolError("Klavye bir parola alanında. Parolayı kullanıcı kendisi yazmalı.")
        return focused

    # --- sonuç ---

    def report(self, done: str, before: View, full: bool = False) -> Outcome:
        """Pencere durulana kadar bekler, neyin değiştiğini yazar."""
        desktop = self._desktop
        after = self._settle(before)
        front = desktop.windows.front_window()
        if (
            front
            and front.handle not in self._open
            and (after is None or front.handle != after.window.handle)
        ):
            # Başka programın penceresi; içeriği ancak ekrani_oku'nun izniyle okunur.
            done += f" Öne yeni bir pencere geldi: «{front.title}» ({front.program})."
        if after is None or desktop.windows.window(self.window.handle) is None:
            done += " Pencere kapandı."
        if after is None:
            return Outcome(done, self.window)
        if after.window.handle != before.window.handle:
            return Outcome(f"{done} Şimdiki pencere:\n{desktop.listing(after)}", after.window)
        changes = desktop.changes(before, after)
        if full or changes is None:
            return Outcome(f"{done} Pencerenin yeni hâli:\n{desktop.listing(after)}", after.window)
        if not changes:
            return Outcome(f"{done} Pencerede görünür bir değişiklik olmadı.", after.window)
        return Outcome(f"{done} Değişenler:\n" + "\n".join(changes), after.window)

    def _settle(self, before: View) -> View | None:
        """İki okuma birbirini tutana kadar bekler; pencere kapandıysa sahibine bakar, o da yoksa ``None``."""
        desktop, first = self._desktop, _state(before)
        started = time.monotonic()
        last, view = None, before
        while True:
            self._stop.wait(_POLL)
            front = desktop.windows.front_window()
            window = desktop.windows.window(self.window.handle) or desktop.windows.window(self._owner)
            if window is None:
                return None
            opened = front is not None and front.pid == window.pid and front.handle not in self._open
            target = front if opened else window
            waited = time.monotonic() - started
            if not target.minimized:
                view = desktop.read(target)
                state = _state(view)
                # Hiç değişmemiş görüntü "bitti" demek değildir; değişiklik gecikmiş olabilir.
                if state == last and (state != first or waited > SETTLE_SECONDS / 2):
                    break
                last = state
            if waited > SETTLE_SECONDS or self._stop.is_set():
                break
        desktop._use(view.window)
        return view


# --- anlatım --------------------------------------------------------------------------------


def label(element: Element) -> str:
    return f"{element.role} «{_cut(element.name)}»"


def describe(element: Element) -> str:
    """``onay kutusu «Otomatik güncelle» [açık]``"""
    text = label(element)
    if element.password:
        text += " (parola; kullanıcı doldurur)"
    elif element.value and element.value != element.name:
        text += f" = «{_cut(element.value)}»"
    marks = [
        {True: "açık", False: "kapalı", None: ""}[element.checked],
        "seçili" if element.selected else "",
        {True: "genişletilmiş", False: "daraltılmış", None: ""}[element.expanded],
        "klavye burada" if element.focused and element.role in TYPABLE else "",
        "" if element.enabled else "soluk, basılamaz",
        "" if element.visible else "ekranda görünmüyor",
    ]
    marks = [mark for mark in marks if mark]
    return f"{text} [{', '.join(marks)}]" if marks else text


def _state(view: View) -> tuple[Any, ...]:
    return view.window.handle, *(describe(s.element) for s in view.shown)


def _area(element: Element) -> int:
    return element.box.width * element.box.height


def _cut(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[: limit // 2]} … {text[-limit // 2 :]}"


def _flat(text: str) -> str:
    return "".join(text.split())


# --- görüntü karşılaştırma ------------------------------------------------------------------


def crop(picture: Picture, box: Box) -> Picture:
    box = box.clip(picture.box)
    if box.is_empty:
        return Picture(b"", box)
    stride = picture.box.width * 4
    first = (box.left - picture.box.left) * 4
    rows = range(box.top - picture.box.top, box.bottom - picture.box.top)
    lines = (picture.pixels[y * stride + first : y * stride + first + box.width * 4] for y in rows)
    return Picture(b"".join(lines), box)


def difference(one: Picture, other: Picture) -> float:
    """Farklı piksellerin oranı; boyutları tutmuyorsa 1."""
    if one.box != other.box or len(one.pixels) != len(other.pixels) or not one.pixels:
        return 1.0
    a, b = memoryview(one.pixels).cast("I"), memoryview(other.pixels).cast("I")
    return sum(x != y for x, y in zip(a, b, strict=True)) / len(a)
