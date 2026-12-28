"""Masaüstü oturumu: öğelere numara verir, işlemi en güvenli yoldan yapar ve sonucunda ne değiştiğini söyler.

Model ham koordinat yazmaz. Numaralar okumalar arasında aynı kalır; numaranın gösterdiği öğe o arada
değiştiyse ya da kaybolduysa işlem yapılmaz. Buradaki yöntemler eşzamanlıdır, iş parçacığında çalıştırılır.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

from doti.core import words
from doti.core.language import later, t
from doti.core.messages import Image
from doti.core.paths import DOCUMENT_SUFFIXES, fold, resolve_path
from doti.desktop.documents import (
    CARET_KEYS,
    OpenDocuments,
    changes_text,
    edits,
    place_of,
    replaces_text,
)
from doti.desktop.rules import (
    LAUNCHERS,
    PROGRAM_NAMES,
    TYPABLE,
    UNTOUCHABLE,
    confirms_loss,
    is_address_bar,
    is_file_view,
    is_foreign,
    is_path_field,
    is_window_of,
    may_commit,
    may_send_form,
    path_fields,
    plain,
    refuse_field,
    refuse_secret,
    risk_of,
    steady,
)
from doti.desktop.types import Box, Element, Halted, Picture, Role, Window
from doti.tools.base import AskAgain, ToolError

MAX_LINES = 150
MAX_CHARS = 7000
MAX_HIDDEN = 40  # ekranın dışında kalıp yine de listelenen öğe
_SKIPPED_UNSEEN = (Role.MENU, Role.OTHER, Role.IMAGE)  # kapalı menüye basılamaz; ötekiler bir şey anlatmaz
FIRST_NUMBER = 101  # 1'den başlasaydı model "25. satır" için 25 numaralı öğeye basardı
FEW_ELEMENTS = 10  # bundan az öğesi olan pencere yazı tanımayla da okunur
MANY_CHANGES = 25  # daha çok şey değiştiyse fark yerine yeni liste verilir
SETTLE_SECONDS = 2.0  # hiçbir şey değişmediyse yarısı kadar daha beklenir
QUICK_SECONDS = 0.5  # ekranda iz bırakmayan tuşlardan sonra
_POLL = 0.15
_CHANGED_PIXELS = 0.01
_NOTCHES = 5  # tekerlekle bir sayfa
_LONG_VALUE = 4000  # klasik yazı alanları içeriklerinin ancak ilk 4096 karakterini verir
_LINE, _WHOLE = 160, 3000  # listede ve tek başına aranan alanda gösterilen en uzun içerik
_MAX_MENUS = 4  # iç içe menü
_HEAD_HEIGHT = 22  # açık ağaç dalının kendi satırı
_ONE_LINE = 64  # tek satırlık yazı alanının en çok piksel yüksekliği; büyütülmüş ekranda da
_MASK = re.compile(r"(?=.*_)[\W_]+")  # boş telefon alanı: (___) ___ __ __
_QUIET_KEYS = {"ctrl+c", "ctrl+a", "ctrl+insert"}
_MOVES = CARET_KEYS | {"tab", "esc"}
_NOWHERE = 0, ""
# Kullanıcının dolu belgesine dokunulmadan önce sorulan soru
_SAME_CALL = later(
    "Bu belge dolu, ona dokunulmadı. Kullanıcı bu belgeyi söylediyse aynı çağrıyı yinele: içindeki yazı "
    "değişir ya da silinir."
)
_SAME_CALL_ERASES = later(
    "Bu belge dolu, ona dokunulmadı. Kullanıcı bu belgeyi söylediyse aynı çağrıyı yinele: içindeki bütün "
    "yazı silinir. Yalnızca ekleyeceksen temizle olmadan çağır."
)
_SAME_CALL_ADDS = later(
    "Bu belge dolu, ona dokunulmadı. Kullanıcı bu belgeyi söylediyse aynı çağrıyı yinele. {end}"
)
_CALL_WITH_NUMBER = later(
    "Bu belge dolu, ona dokunulmadı. Kullanıcı bu belgeyi söylediyse no={no} ile yeniden çağır. {end}"
)
_UNKNOWN_FOCUS = later(
    "Klavyenin neyin üzerinde olduğu bilinmiyor. Tuş yerine öğenin numarasıyla tikla ya da yaz kullan."
)
_NEEDS_PATH = later(
    "Dosya kutusuna ve adres çubuğuna tuşla yazılmaz, yapıştırılmaz. yaz(no=..., metin=...) ile o alanın "
    "numarasını ve tam yolu ver."
)
_CLICK_IT = later("Kutuda bir dosya yolu hazır duruyor. Düğmesine tuşla değil, tikla(no=...) ile bas.")
_BEHIND = later("Önünde bir iletişim kutusu açık. Önce ekrani_oku ile onu oku ve cevapla.")
NO_PATH: tuple[str, str, int] = "", "", 0
_SEPARATORS = {"\n": "enter", "\t": "tab"}
_FRAMES = (Role.DOCUMENT, Role.TEXT, Role.IMAGE, Role.OTHER)  # basınca ne olacağı adından anlaşılmayanlar
_MINIMIZED = later("Pencere simge durumunda, içeriği okunamıyor. Önce pencereler(one_getir=...) çağır.")
_NOT_THERE = later("Klavye alana geçmedi, yazılmadı. Önce tikla ile alana bas.")
_SILENT = later("Program şu anda yanıt vermiyor; biraz sonra ekrani_oku ile bak.")

Button = Literal["sol", "cift", "sag"]
Direction = Literal["asagi", "yukari"]
Place = tuple[Window, Element]  # belge ve durduğu pencere


@dataclass(frozen=True, slots=True)
class Shown:
    """Numaralı öğe."""

    number: int
    window: Window
    element: Element
    picture: Picture | None = None  # yalnızca görüntüde bulunan öğenin o andaki görünüşü
    part: int = 0  # okunduğu pencere: ``window``un kendisi ya da onun açılır listesi, menüsü
    guessed: bool = False  # yerini model görüntüde gösterdi; ne olduğu bilinmiyor

    @property
    def target(self) -> str:
        """İzin sorusunda ve kurallarda geçen hedef: ``notepad.exe: Adsız - Not Defteri: düğme «Kaydet»``."""
        return f"{place(self.window)}: {label(self.element)}"


@dataclass(frozen=True, slots=True)
class View:
    """Bir pencerenin ve ona bağlı açılır pencerelerin okunmuş hâli."""

    window: Window
    shown: list[Shown]
    complete: bool = True
    locked: bool = False  # bu, arkasındaki pencereyi kilitleyen bir iletişim kutusu
    withheld: frozenset[int] = frozenset()  # programın, okunması ayrı izin isteyen öteki pencereleri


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
        shell: Any = None,
    ) -> None:
        self._windows, self._guard, self._shell = windows, guard, shell
        self._automation, self._eyes, self._hands = automation, eyes, hands
        self._watch: Any = None
        self.approved = ""  # kullanıcının okunmasına izin verdiği pencere (``place``)
        self.approved_path = ""  # yazılması ya da açılması için izin sorulan dosya yolu
        self.typed_path = NO_PATH  # izniyle kutuya yazılan yol: (izin türü, yol, pencere)
        self.may_press: Callable[[str], bool] = lambda _element: True  # reddetme kuralı yok mu
        self.may_see: Callable[[str], bool] = lambda _window: True  # sorulmadan okunabilir mi
        self.may_read: Callable[[Path], bool] = lambda _path: True  # klasör sorulmadan açılabilir mi
        self.may_name: Callable[[str], bool] = lambda _window: True  # başlığı söylenebilir mi
        self._current = 0  # en son kullanılan pencere
        self._owner = 0  # o kapanınca dönülecek pencere
        self._expected = 0  # uygulama_ac'ın ya da bir basışın öne getirdiği pencere
        self._known: set[int] = set()  # son bakışta açık olan pencereler
        self._numbers: dict[Hashable, int] = {}
        self._shown: dict[int, Shown] = {}
        self._openers: dict[Hashable, tuple[Shown, Button]] = {}  # menü öğesi -> menüyü açan basış
        self.documents = OpenDocuments()
        self._keyboard: tuple[int, Hashable] = _NOWHERE  # son işlemden sonra klavyenin kaldığı pencere ve öğe
        self._placed = _NOWHERE  # son işlemi imleci oynatan bir tuş olan pencere ve o andaki belgesi

    def forget(self) -> None:
        """Yeni sohbet: eski numaralar geçmez. Sayaç sürer, eski bir numara başka öğeyi göstermez."""
        self._current = self._owner = self._expected = 0
        self._known.clear()
        self.documents.forget()
        self._keyboard = _NOWHERE
        self._shown.clear()
        self._openers.clear()
        self._placed = _NOWHERE
        self.approved_path, self.typed_path = "", NO_PATH

    # --- parçalar: ağır modüller ilk kullanımda yüklenir ------------------------------------

    @property
    def windows(self) -> Any:
        if self._windows is None:
            from doti.desktop import windows

            self._windows = windows
        return self._windows

    @property
    def automation(self) -> Any:
        if self._automation is None:
            from doti.desktop.uia import Automation

            self._automation = Automation()
        return self._automation

    @property
    def eyes(self) -> Any:
        if self._eyes is None:
            from doti.desktop import eyes

            self._eyes = eyes
        return self._eyes

    @property
    def guard(self) -> Any:
        if self._guard is None:
            from doti.desktop import guard

            self._guard = guard
        return self._guard

    @property
    def shell(self) -> Any:
        if self._shell is None:
            from doti.desktop import shell

            self._shell = shell
        return self._shell

    @property
    def hands(self) -> Any:
        if self._hands is None:
            from doti.desktop.input import Hands

            self._hands = Hands
        return self._hands

    @property
    def watch(self) -> Any:
        """Tek nesne: imleç Doti'nin son bıraktığı yerdeyse sonraki işlem beklemeden başlar."""
        if self._watch is None:
            self._watch = self.guard.UserWatch()
        return self._watch

    # --- denetimler -------------------------------------------------------------------------

    def check_allowed(self) -> None:
        """FACEIT ya da oyun açıkken ekran okunmaz, fare ve klavye kullanılmaz. Hiçbir mod bunu aşmaz."""
        if reason := self.guard.game_running():
            raise ToolError(
                t(
                    "Masaüstü kontrolü kapalı: {reason}. Oyun hilesi korumaları bunu hile "
                    "sanabilir. Kullanıcıya bunu söyle; oyunu kapatınca yeniden denenebilir.",
                    reason=reason,
                )
            )

    def check_touchable(self, window: Window) -> None:
        self.check_allowed()
        if window.program in self.windows.TERMINALS:
            raise ToolError(
                t(
                    "{program} bir komut penceresi; orada fare ve klavye kullanılmaz. Komut için "
                    "komut_calistir aracını kullan.",
                    program=window.program,
                )
            )
        if window.handle in self.windows.own_windows():
            raise ToolError(t("Bu, Doti'nin kendi penceresi; Doti kendi izin sorularını yanıtlayamaz."))
        if what := UNTOUCHABLE.get(window.program):
            raise ToolError(t("Bu bir {what}. Bunu kullanıcı kendisi yapmalı.", what=t(what)))
        if window.program in LAUNCHERS:
            raise ToolError(t("Başlat menüsü kullanılmaz. Program açmak için uygulama_ac aracını kullan."))
        if self.windows.is_elevated(window.pid):
            raise ToolError(
                t(
                    "{program} yönetici olarak çalışıyor; Windows ona dışarıdan müdahale "
                    "ettirmiyor. Bunu kullanıcı kendisi yapmalı.",
                    program=window.program,
                )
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
        named = [*listed, *self.tool_windows(listed)]
        window = self.dialog(self._find(name, named) if name.strip() else self._usual(listed))
        self._use(window)
        self._known = {w.handle for w in listed}
        return window

    def tool_windows(self, listed: Sequence[Window]) -> list[Window]:
        """Kullanılan programın, görev çubuğunda düğmesi olmadığı için ``listed``da bulunmayan pencereleri."""
        if not (main := self._current):
            return []
        while owner := self.windows.owner_of(main):  # kullanılan pencere de bir araç penceresi olabilir
            main = owner
        found = {p.handle: p for p in self.windows.popups(main)}
        if current := self.windows.window(self._current):
            found.setdefault(current.handle, current)
        known = {w.handle for w in listed} | self.windows.own_windows()
        menus = self.windows.POPUP_CLASSES
        return [p for p in found.values() if p.title and p.handle not in known and p.class_name not in menus]

    def dialog(self, window: Window) -> Window:
        """Pencereyi kilitleyen iletişim kutusu, yoksa kendisi."""
        return self.windows.dialog_of(window.handle) or window

    def is_file_box(self, window: Window, *, strict: bool = False) -> bool:
        """Dosya adı sorulan Aç/Kaydet kutusu mu? Okunamayan kutu öyle sayılır.

        ``strict``: içinde yalnızca "Geçici klasör" gibi bir alan olan ayar kutusu sayılmaz.
        """
        if window.class_name != "#32770":
            return False
        reading = self.automation.read(window.handle)
        if not reading.complete or not reading.elements:
            return True
        return bool(path_fields(reading.elements)) if strict else any(map(_takes_path, reading.elements))

    def takes_path(self, focused: Element | None, window: Window) -> bool:
        """Buraya yazılan, Enter'la kaydedilecek ya da açılacak dosyanın yolu mu olur?"""
        if focused is None:
            return self.is_file_box(window)
        if focused.role not in TYPABLE:
            return False
        if is_address_bar(focused.name, window):
            return True
        if focused.name and not is_path_field(focused.name):
            return False
        return self.is_file_box(window, strict=not focused.name)

    def waiting_path(self, window: Window) -> str:
        """Enter'ın ya da Kaydet'in kullanacağı, kutunun ad alanında duran yol.

        Yalnızca ad yazıyorsa boş döner: programın önerdiği ad ya da seçilen dosyadır.
        """
        if window.class_name != "#32770":
            return ""
        fields = path_fields(self.automation.read(window.handle).elements)
        return next((e.value.strip() for e in fields if re.search(r"[\\/]", e.value)), "")

    def field_numbers(self, window: Window) -> list[int]:
        """Ekranda görünen yazı alanları. Listede yer kalmadığı için modele gösterilmemiş olabilirler."""
        fields = [s for s in self.read(window).shown if s.element.visible and s.element.role in TYPABLE]
        for item in fields:
            self._shown.setdefault(item.number, item)
        return [item.number for item in fields]

    def is_unseen(self, item: Shown) -> bool:
        """Öğe şu anda ekranın dışında mı? Listelendikten sonra sayfa kaydırılmış olabilir."""
        key = item.element.key
        # Görüntüde bulunanın kendi öğesi yoktur; kapanmış menü ise işlemden önce yeniden açılır.
        is_known = item.picture is None and key not in self._openers
        live = self.automation.current(key) if is_known else None
        return not (live or item.element).visible

    def is_approved(self, path: str, window: Window) -> bool:
        """Bu yolun izni bu pencere için soruldu mu? Harf büyüklüğü ve bağlantılar fark etmez."""
        path = os.path.expandvars(path.strip().strip('"'))
        if not os.path.isabs(path):
            return False
        try:
            wanted = os.path.normcase(resolve_path(path, Path.cwd()))
        except ToolError:
            return False
        _, typed, handle = self.typed_path
        asked = [self.approved_path, typed if handle == window.handle else ""]
        return wanted in [os.path.normcase(each) for each in asked if each]

    def in_address_bar(self, window: Window) -> bool:
        focused = self.automation.focused()
        front = self.windows.front_window()
        is_front = front is not None and front.handle == window.handle
        return is_front and focused is not None and is_address_bar(focused.name, window)

    def typing_window(self, window: Window) -> Window:
        """Tuşların gittiği pencere: ``window`` ya da onun önde duran, kendi başlığı olan aracı."""
        front = self.windows.front_window()
        owned = {p.handle for p in self.windows.popups(window.handle)}
        is_own = (
            front is not None and front.handle in owned and front.class_name not in self.windows.POPUP_CLASSES
        )
        return front if is_own and front.title else window

    def _is_front(self, window: Window) -> bool:
        front = self.windows.front_window()
        owned = (p.handle for p in self.windows.popups(window.handle))
        return front is not None and front.handle in (window.handle, *owned)

    def _keyboard_in(self, window: Window, *, behind_menu: bool = False) -> Element | None:
        """Klavyenin durduğu öğe; pencere arkadaysa son bırakıldığı yer. ``behind_menu``: menüden önceki."""
        focused = self.automation.focused() if self._is_front(window) else None
        if focused is not None and (focused.role in TYPABLE or not behind_menu):
            return focused
        handle, key = self._keyboard
        return self.automation.current(key) if handle == window.handle else None

    def _visible(self, window: Window, view: View | None = None) -> list[Element]:
        if view is not None and view.window.handle == window.handle:
            return [s.element for s in view.shown if s.element.visible]
        return [e for e in self.automation.read(window.handle).elements if e.visible]

    def documents_at(self, window: Window, at: Element | None, view: View | None = None) -> list[Place]:
        """Yazının değiştireceği belge: ``at`` belgeyse o, klavyenin yeri okunamadıysa görünenlerin hepsi.

        Web sayfası belge sayılmaz.
        """
        if is_foreign(window) or (at is None and window.program == "explorer.exe"):
            return []
        found = [at] if at is not None else self._visible(window, view)
        documents = [e for e in found if e.role is Role.DOCUMENT]
        if (
            at is None
            and not self._is_front(window)
            and any(e.role in TYPABLE and e.role is not Role.DOCUMENT for e in found)
        ):
            return []  # yazının hangi alana gideceği pencere öne gelince anlaşılır, o zaman bakılır
        # Yanıt vermeyen belge dolu sayılır.
        return [
            (window, self.automation.current(e.key) or replace(e, value=e.value or "?")) for e in documents
        ]

    def documents_under(self, element: Element, window: Window, view: View | None = None) -> list[Place]:
        """Menü öğesine ya da düğmeye basmanın değiştireceği belgeler."""
        if window.program == "explorer.exe":
            return []
        if replaces_text(element):
            owner = self.windows.window(self.windows.owner_of(window.handle))  # ayrı bir Değiştir kutusu
            shown = [(w, e) for w in (window, owner) if w for e in self._visible(w, view)]
            return [each for w, e in shown if e.role is Role.DOCUMENT for each in self.documents_at(w, e)]
        if not changes_text(element):
            return []
        at = self._keyboard_in(window, behind_menu=True)
        if at is not None:
            return self.documents_at(window, at)
        return [each for e in self._visible(window, view) for each in self.documents_at(window, e)]

    def documents_of_keys(
        self, window: Window, focused: Element | None, last: str, held: set[str], view: View | None = None
    ) -> list[Place]:
        if focused and last in ("enter", "space") and focused.role in (Role.MENU, Role.BUTTON):
            return self.documents_under(focused, window, view)
        if last == "enter" and held & {"ctrl", "alt"}:  # Bul kutusunda "tümünü değiştir"
            return [each for e in self._visible(window, view) for each in self.documents_at(window, e)]
        return self.documents_at(window, focused, view) if edits(last, held) else []

    def check_documents(self, found: Sequence[Place], again: str) -> None:
        """``again``: soru; model gerçekten bu belgeyi kastediyorsa ne yapacağını da söyler."""
        for window, document in found:
            if self.documents.may_change(window, document):
                continue
            shown = self._number(window, document, window.handle)
            self._shown.setdefault(shown.number, shown)
            new = t("Yeni bir metin istediyse önce tus(ctrl+n) ile boş belge aç.")
            if self.documents.wanted_new:
                new = t("Yeni boş belge açılmamış; kullanıcı yeni bir metin istediyse ona bunu söyle.")
            raise AskAgain(f"{t(again, no=shown.number, end=_end_of(document))} {new}")

    def check_typing(self, window: Window, item: Shown | None, clear: bool) -> None:
        """İzin sorulmadan önce: yazı kullanıcının dolu belgesine mi gidecek?"""
        again = _typing_again(item, clear)
        if item is None:
            window = self.typing_window(window)
            focused = self._keyboard_in(window)
            self.check_documents(self.documents_at(window, focused), again)
            if focused is not None and not clear:
                self.check_caret(window, focused)
        elif item.picture is None:
            self.check_documents(self.documents_at(window, item.element), again)
        else:  # görüntüdeki yer belgenin içinde olabilir
            over = [e for e in self._visible(window) if e.box.contains(item.element.box.center)]
            self.check_documents([each for e in over for each in self.documents_at(window, e)], again)

    def check_keys(self, window: Window, last: str, held: set[str]) -> None:
        window = self.typing_window(window)
        focused = self._keyboard_in(window)
        self.check_documents(self.documents_of_keys(window, focused, last, held), _SAME_CALL)
        if focused is not None and _puts_text(last, held):
            self.check_caret(window, focused)

    def check_press(self, item: Shown) -> None:
        self.check_documents(self.documents_under(item.element, item.window), _SAME_CALL)

    def check_caret(self, window: Window, focused: Element) -> None:
        """Yeni açılan dolu belgede imleç baştadır; oraya kendiliğinden yazılsaydı metin başa eklenirdi.

        Sona da kendiliğinden gidilmez: imleci oraya kullanıcı koymuş olabilir. Yerini model söyler.
        """
        if self._placed == place_of(window):
            return
        for _, document in self.documents_at(window, focused):
            if document.value.strip() and self.automation.is_at_start(document.key):
                shown = self._number(window, document, window.handle)
                self._shown.setdefault(shown.number, shown)
                raise AskAgain(
                    t(
                        "İmleç dolu bir belgenin en başında, hiçbir şey yazılmadı. Metnin sonuna "
                        "eklemek için yaz ile no={number} ver. {end} Başına yazmak için önce "
                        "tus(ctrl+home) bas.",
                        number=shown.number,
                        end=_end_of(document),
                    )
                )

    def current(self) -> Window:
        """``pick``in son seçtiği pencere: iş, kullanıcının onayladığı pencerede yapılır."""
        self.check_allowed()
        return self._refreshed(self._current)

    def expect(self, handle: int) -> None:
        """Bu pencereyi Doti öne getirdi; sıradaki adsız seçim onu alır."""
        self._expected = handle

    def _use(self, window: Window, opener: int = 0) -> None:
        if window.handle != self._current:
            self._current = window.handle
            self._owner = self.windows.owner_of(window.handle) or opener
        self._expected = 0  # model başka bir pencereye geçti

    def _refreshed(self, handle: int) -> Window:
        window = self.windows.window(handle)
        if window is None:
            raise ToolError(t("Pencere kapanmış. pencereler aracıyla açık olanlara bak."))
        return window

    def _usual(self, listed: list[Window]) -> Window:
        closed = {*self.windows.TERMINALS, *UNTOUCHABLE, *LAUNCHERS}
        others = [w for w in listed if w.program not in closed]
        expected, self._expected = self._expected, 0
        if window := next((w for w in others if w.handle == expected), None):
            return window
        front = next((w for w in others if w.front), None)
        if front and (not self._current or front.handle not in self._known):
            return front
        if self._current:
            # Kapandıysa öndekine geçilmez: kullanıcının kendi yazdığı pencere olabilir.
            if window := self.windows.window(self._current) or self.windows.window(self._owner):
                return window
            raise ToolError(
                t(
                    "Kullanılan pencere kapandı. Hangi pencereyi kullanacağını adıyla yaz; açık "
                    "olanları pencereler aracı verir."
                )
            )
        window = next((w for w in others if not w.minimized), None)
        if window is None:
            raise ToolError(t("Açık pencere yok. Önce uygulama_ac ile programı aç."))
        return window

    def _find(self, name: str, listed: list[Window]) -> Window:
        words = fold(name).removesuffix(".exe").split()
        titled = [w for w in listed if all(word in fold(w.title) for word in words)]
        if program := PROGRAM_NAMES.get(" ".join(words)):
            named = [w for w in listed if is_window_of(w, program)]
        else:
            named = [w for w in listed if fold(w.program).removesuffix(".exe") == " ".join(words)]
        if found := titled or named:
            return next((w for w in found if w.handle == self._current), found[0])
        # Başlıkları web sayfaları da yazar; hata metni alıntı sayılmadığı için burada verilmez.
        raise ToolError(
            t(
                "'{name}' adında açık pencere yok. pencereler aracıyla açık olanlara bak; "
                "program kapalıysa uygulama_ac ile aç.",
                name=name,
            )
        )

    # --- okuma ------------------------------------------------------------------------------

    def look(self, window: Window, find: str = "") -> str:
        """Pencerenin numaralı öğeleri; ``find`` verilirse yalnızca uyanlar."""
        return self.listing(self.read(window), find)

    def read(self, window: Window) -> View:
        dialog = self.windows.dialog_of(window.handle)
        main = dialog or window
        if main.minimized:
            raise ToolError(t(_MINIMIZED))
        parts = [p for p in self.windows.popups(main.handle) if p.handle != main.handle] + [main]
        # Açılır liste ve iletişim kutusu, sahibi olan pencerenin içinde de görünebilir; bir kez yazılır.
        found: dict[Hashable, Shown] = {}
        places: dict[tuple[str, str, Box], int] = {}
        withheld: set[Hashable] = set()
        hidden: set[int] = set()
        complete = True
        for part in parts:
            reading = self.automation.read(part.handle)
            if not reading.complete and not reading.elements:  # çok büyük pencere ikinci okumada yetişir
                reading = self.automation.read(part.handle)
            complete &= reading.complete
            is_popup = part.class_name in self.windows.POPUP_CLASSES or not part.title
            owner = main if is_popup else part
            # Araç penceresinin kendi başlığı vardır; ana pencereye verilen izin onu kapsamaz.
            is_shown = owner is main or place(part) == self.approved or self.may_see(place(part))
            if not is_shown:
                hidden.add(part.handle)
            for element in reading.elements:
                spot = element.role, element.name, element.box
                known = element.key in found or element.key in withheld
                if known or places.get(spot, part.handle) != part.handle:
                    continue
                if not element.box.is_empty:
                    places[spot] = part.handle
                if is_shown:
                    found[element.key] = self._number(owner, element, part.handle)
                else:
                    withheld.add(element.key)
        shown = list(found.values())
        if sum(s.element.visible for s in shown) < FEW_ELEMENTS:
            shown += self._read_texts(main, [s.element for s in shown])
        return View(main, shown, complete, dialog is not None, frozenset(hidden))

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
        return self._number(window, element, window.handle, crop(picture, box))

    def _number(self, window: Window, element: Element, part: int, picture: Picture | None = None) -> Shown:
        number = self._numbers.setdefault(element.key, len(self._numbers) + FIRST_NUMBER)
        return Shown(number, window, element, picture, part)

    def show(self, item: Shown, limit: int = _LINE) -> str:
        """Modele giden satır. Model yalnızca kendisine gösterilen hâldeki öğeye basabilir."""
        self._shown[item.number] = item
        return f"{item.number} {describe(item.element, limit)}"

    def listing(self, view: View, find: str = "") -> str:
        head = t("Pencere: «{title}» ({program})", title=view.window.title, program=view.window.program)
        if view.locked:
            head += t("\nBu iletişim kutusu cevaplanmadan arkasındaki pencere kullanılamaz.")
        shown = [s for s in view.shown if s.element.visible]
        hidden = len(view.shown) - len(shown)
        if find.strip():
            words = fold(find).split()
            shown = [s for s in view.shown if all(w in _searched(s.element) for w in words)]
            if not shown:
                rows = any(s.element.role in (Role.ITEM, Role.TREE) for s in view.shown)
                hint = t("Aramasız ekrani_oku ya da ekran_goruntusu(bul=...) dene.")
                if rows or not view.complete:
                    hint = t("Okunan bölümde yok; kaydir ile ilerleyip yeniden ara.")
                if any(s.element.role is Role.COMBO and not s.element.expanded for s in view.shown):
                    hint += t(" Kapalı bir açılır listenin seçeneğiyse önce o listeyi tikla ile aç.")
                return f"{head}\n{t("'{find}' geçen öğe yok. {hint}", find=find, hint=hint)}"
        lines: list[str] = []
        limit = _WHOLE if find.strip() and len(shown) == 1 else _LINE
        for item in shown:
            if len(lines) >= MAX_LINES or sum(map(len, lines)) > MAX_CHARS:
                break
            lines.append(self.show(item, limit))
        notes = []
        if rest := len(shown) - len(lines):
            notes.append(t("{rest} öğe daha var; aradığını ekrani_oku(ara=...) ile bul.", rest=rest))
        if hidden and not find.strip():
            if below := self._unseen(view, MAX_CHARS - sum(map(len, lines))):
                lines += [t("Ekranın dışında kalanlar (kaydırmadan da kullanılır):"), *below]
            if rest := hidden - len(below):
                notes.append(
                    t(
                        "Ekranda görünmeyen {rest} öğe daha var; kaydir ya da ekrani_oku(ara=...) ile bul.",
                        rest=rest,
                    )
                )
        if not view.complete:
            notes.append(t("Pencere tam okunamadı; liste eksik olabilir."))
        if view.withheld:
            notes.append(
                t("Programın okunması ayrı izin isteyen bir penceresi daha açık; pencereler ile bak.")
            )
        if not lines:
            notes.append(t("Okunabilen öğe yok. ekran_goruntusu ile bak."))
        return "\n".join([head, *lines, *(f"[{note}]" for note in notes)])

    def _unseen(self, view: View, room: int) -> list[str]:
        """Yalnızca sayıları yazılınca model aradığının aşağıda olduğunu anlamıyor, başka sayfaya gidiyordu.

        Web sayfasında uzundur, gizli metin de taşıyabilir; orada yalnızca aranınca gösterilir.
        """
        lines: list[str] = []
        for item in [] if is_foreign(view.window) else view.shown:
            element = item.element
            if element.visible or not element.name or element.role in _SKIPPED_UNSEEN:
                continue
            if len(lines) >= MAX_HIDDEN or room <= 0:
                break
            self._shown[item.number] = item
            lines.append(f"{item.number} {describe(replace(element, visible=True))}")
            room -= len(lines[-1])
        return lines

    def changes(self, before: View, after: View) -> list[str] | None:
        """Değişen öğelerin satırları; farkı anlatmaya değmeyecek kadar çoksa ``None``."""
        old = {s.number: s.element for s in before.shown if s.element.visible}
        new = {s.number: s for s in after.shown if s.element.visible}
        unseen = {s.number: s for s in after.shown if not s.element.visible}
        for was in before.shown:  # modele gösterilmişse ekranın dışındakine de basılmış olabilir
            number, item = was.number, unseen.get(was.number)
            known = number in self._shown and not was.element.visible
            if known and item and _facts(item.element) != _facts(was.element):
                old[number], new[number] = was.element, item
        notes = {}
        for number, item in new.items():
            unread = item.element.role is Role.DOCUMENT and not item.element.value and not after.complete
            if number not in old:
                notes[number] = t("yeni")
            elif unread and old[number].value:
                continue  # metni bu kez yetişmedi; boşalmış gibi anlatılmaz
            elif _facts(item.element) != _facts(old[number]):
                then = describe(old[number])
                same = then == describe(item.element)
                notes[number] = (
                    t("burada görünmeyen bölümü değişti") if same else t("önce: {then}", then=then)
                )
        if len(notes) > MANY_CHANGES:
            return None
        lines = [f"{self.show(new[number])} ({note})" for number, note in notes.items()]
        gone = [f"{number} {shown_label(old[number])}" for number in old if number not in new]
        if gone and after.complete:
            more = t(" ve {count} öğe daha", count=len(gone) - 5) if len(gone) > 5 else ""
            lines.append(t("Kaybolanlar: {gone}{more}", gone="; ".join(gone[:5]), more=more))
        return lines

    # --- numarayı çözme ---------------------------------------------------------------------

    def item(self, number: int) -> Shown:
        """Numaranın modele gösterilen hâli; penceresi şu andaki başlığıyla."""
        if number not in self._shown:
            raise ToolError(
                t("{number} numaralı öğe yok. Numaraları ekrani_oku verir; önce onu çağır.", number=number)
            )
        item = self._shown[number]
        return replace(item, window=self._refreshed(item.window.handle))

    def _live(self, item: Shown) -> Shown:
        """Öğenin şu anki hâli. Gösterilenden başka bir şeye dönüştüyse işlem yapılmaz."""
        shown, number = item.element, item.number  # hatalarda ad geçmez: adı web sayfası yazmış olabilir
        if item.picture is not None:
            if self.windows.dialog_of(item.window.handle):
                raise ToolError(t(_BEHIND))
            now = self.eyes.grab(item.window.handle, shown.box)
            if difference(item.picture, now) > _CHANGED_PIXELS:
                raise ToolError(
                    t("Ekranın o bölümü değişmiş. ekrani_oku ya da ekran_goruntusu ile yeniden bak.")
                )
            return item
        live = self.automation.current(shown.key)
        if live is None and self.windows.is_hung(item.window.handle):
            raise ToolError(t(_SILENT))
        if shown.role is Role.MENU and (live is None or not live.visible):
            raise ToolError(
                t(
                    "O menü kapanmış, öğeye basılmadı. Menüyü yeniden aç ya da öğeyi seçip "
                    "kısayolunu kullan (ör. f2: yeniden adlandır, delete: sil)."
                )
            )
        if live is None:
            raise ToolError(t("{number} numaralı öğe artık yok. ekrani_oku ile yeniden bak.", number=number))
        if not _is_same(live, shown):
            raise ToolError(
                t(
                    "{number} numaralı öğe değişmiş, işlem yapılmadı. ekrani_oku ile yeniden bak.",
                    number=number,
                )
            )
        if not live.enabled:
            raise ToolError(
                t(
                    "{number} numaralı {role} soluk, basılamaz. Önce ne gerektiğine bak.",
                    number=number,
                    role=t(live.role),
                )
            )
        return replace(item, element=live)

    def risk(self, window: Window, element: Element, texts: Sequence[str] = ()) -> tuple[str, bool]:
        """Öğeye basmanın riski. Onay kutusunda düğmenin adı ("Evet") değil kutunun yazısı önemlidir.

        ``texts``: kutuda yazanlar; verilmezse okunur.
        """
        found = risk_of(window, element.name, role=element.role)
        if found[1]:
            return found
        if element.role is Role.MENU and element.expanded is not None:
            return "", False  # "Gönder" gibi: basınca yalnızca alt menüsü açılır
        if window.class_name == "#32770" and element.role in (Role.BUTTON, Role.LINK):
            texts = texts or [e.name for e in self.automation.read(window.handle).elements]
            if confirms_loss(element.name, texts):
                return t("Bu düğme dosyaların geri dönüşümsüz silinmesini onaylıyor."), True
        return found

    def opening_risk(self, window: Window, element: Element) -> tuple[str, bool]:
        """Çift tıklamanın ya da Enter'ın riski. Dosya Gezgini'nde görünen ada değil dosyaya bakılır."""
        name = element.value if element.role is Role.EDIT else element.name  # satırın ad sütunu olabilir
        risk = self.risk(window, replace(element, name=name))
        if not risk[0]:
            risk = risk_of(window, name, role=element.role, opens=True)
        in_explorer = window.program == "explorer.exe" and window.class_name != "#32770"
        if risk[0] or not in_explorer or element.role not in (Role.ITEM, Role.EDIT):
            return risk
        files = self.shell.files_named(window.handle, window.class_name, name)
        if files and all(is_dir or f.suffix.lower() in DOCUMENT_SUFFIXES for f, is_dir in files.items()):
            return "", False
        return t("Açılacak öğe bir program olabilir; açılınca çalışır."), False

    # --- işlemler ---------------------------------------------------------------------------

    def press(self, number: int, button: Button, stop: threading.Event) -> Outcome:
        item = self.item(number)
        work = _Work(self, item.window, stop)
        try:
            return self._press_and_tell(work, item, button)
        finally:
            work.leave()

    def _press_and_tell(self, work: _Work, item: Shown, button: Button) -> Outcome:
        number = item.number
        work.look_first()
        work.touch(self.documents_under(item.element, item.window, work.now))
        if re.match(rf"(yeni|new{words.NEW})\b", plain(item.element.name)):
            self.documents.expect_new()
        live = self._press(work, item, button)
        self._placed = _NOWHERE
        verb = {"sol": t("Basıldı"), "cift": t("Çift tıklandı"), "sag": t("Sağ tıklandı")}[button]
        outcome = work.report(f"{verb}: {number} {shown_label(live.element)}.")
        self._remember_menu(work, item, live.element, button)
        stayed = outcome.window is not None and outcome.window.title == item.window.title
        if button == "sol" and live.element.role is Role.ITEM and is_file_view(item.window) and stayed:
            # Klasöre tek tıklayan model onu açtığını sanıp içindekileri aynı listede arıyordu.
            hint = t("[Öğe yalnızca seçildi; açmak için tikla(no={number}, tur='cift').]", number=number)
            return replace(outcome, text=f"{outcome.text}\n{hint}")
        return outcome

    def _press(self, work: _Work, item: Shown, button: Button, depth: int = 0) -> Shown:
        live = self._live(self._reopened(work, item, depth))
        key, done = live.element.key, False
        if live.element.role in (Role.EDIT, Role.DOCUMENT):
            work.activate()  # yazı alanına basmak klavyeyi oraya götürür; arkadaki pencereye gidemez
        if button != "sag" and live.picture is None:
            work.check()
            try:
                done = self.automation.open(key) if button == "cift" else self.automation.press(key)
            except ValueError as error:
                raise ToolError(str(error)) from None
        if not done:
            work.click(live, button)
        return live

    def _remember_menu(self, work: _Work, item: Shown, opener: Element, button: Button) -> None:
        """Açılan menünün öğelerini onu açan basışla eşler; yinelenmesi zararlı olabilecek basış tutulmaz."""
        before, after, is_menu = work.before, work.after, opener.role is Role.MENU
        opens = button == "sag" or opener.role in (Role.MENU, Role.COMBO) or opener.expanded is not None
        if after is None or after.window.handle != before.window.handle or not opens:
            return
        if button == "cift" or self.risk(item.window, opener)[0]:
            return
        popups = self.windows.popups(after.window.handle)
        lists = {p.handle for p in popups if p.class_name in self.windows.POPUP_CLASSES}
        old = {s.element.key for s in before.shown if s.element.visible}
        for new in after.shown:
            # Menü öğesine basınca çıkan bildirimdeki düğme menü değildir.
            in_menu = new.element.role is Role.MENU or (new.part in lists and not is_menu)
            if in_menu and new.element.visible and new.element.key not in old:
                self._openers[new.element.key] = item, button

    def _reopened(self, work: _Work, item: Shown, depth: int) -> Shown:
        """Menü, kullanıcı izin sorusunu yanıtlarken kapanır; onu açan (izni alınmış) basış yinelenir."""
        shown, opener = item.element, self._openers.get(item.element.key)
        now = self.automation.current(shown.key)
        if opener is None or depth > _MAX_MENUS or (now is not None and now.visible):
            return item
        self._press(work, *opener, depth + 1)
        deadline = time.monotonic() + SETTLE_SECONDS
        while time.monotonic() < deadline:
            work.pause()
            view = self.read(work.window)
            same = [s for s in view.shown if s.element.visible and _is_same(s.element, shown)]
            if len(same) == 1:
                work.before = view
                return same[0]
        return item

    def bring_front(self, window: Window, stop: threading.Event) -> Outcome:
        work = _Work(self, window, stop)
        work.activate(itself=True)
        fresh = self._refreshed(window.handle)
        return Outcome(t("Öne getirildi.\n{view}", view=self.look(fresh)), self.dialog(fresh))

    def write(
        self, text: str, window: Window, item: Shown | None, clear: bool, enter: bool, stop: threading.Event
    ) -> Outcome:
        """``text`` boşsa ve ``clear`` ise alan yalnızca boşaltılır."""
        from doti.desktop.input import check_text

        work = _Work(self, window, stop)
        try:
            return self._write(work, check_text(text) if text else "", item, clear, enter)
        finally:
            work.leave()

    def _write(self, work: _Work, text: str, item: Shown | None, clear: bool, enter: bool) -> Outcome:
        work.again = _typing_again(item, clear)
        work.look_first()
        live = self._live(item) if item else None
        ending = ""
        if live:
            refuse_field(text, live.element, work.window, seen=live.picture is not None)
        one_line = live is not None and (live.element.role is Role.COMBO or _is_one_line(live.element))
        if (enter or one_line) and text.endswith("\n") and text.strip("\n"):
            # Yoksa adın sonunda görünmeyen bir satır sonu kalır ya da Enter'a iki kez basılırdı.
            text = text.rstrip("\n")
            ending = "" if enter else t(" Sondaki satır sonu yazılmadı; gerekiyorsa tus(enter) ile bas.")
        clear = clear or bool(self.approved_path)  # önerilen adın sonuna eklenen yol geçersiz olurdu
        chosen = ""
        work.check()
        if live and live.picture is None:
            work.touch(self.documents_at(work.window, live.element))
        if live or clear:
            self._placed = _NOWHERE
        if live is None:
            chosen = "" if clear else self._type_here(work, text)
            if clear:
                work.type_over(text)
        elif live.element.role is Role.SLIDER:
            self._slide(live, text)
        elif self._chooses(live):
            chosen = self._choose(live, text)
        elif not self._set_directly(live, text, clear):
            self._type_into(work, live, text, clear)
        note, arrived = (chosen, True) if chosen else self._written(live, text)
        if enter:
            note += self._enter(work, live) if arrived else t(" Enter'a basılmadı.")
        return work.report(note + ending)

    def _type_here(self, work: _Work, text: str) -> str:
        """Klavye neredeyse oraya yazar."""
        work.look_at_document()
        self._placed = _NOWHERE
        work.type(text)
        return t("Yazıldı: imlecin olduğu yere, seçili yazı varsa onun yerine.")

    def _enter(self, work: _Work, live: Shown | None) -> str:
        """Yazı artık alanda; Enter'a basılamaması onu yazılmamış gibi göstermemeli."""
        try:
            if live and live.picture is None:
                self._focus(work, live)
            work.look_again()
            work.keys("enter")
        except ToolError as error:
            return t(" Enter'a basılmadı: {error}", error=error)
        return t(" Enter'a basıldı.")

    def _set_directly(self, live: Shown, text: str, clear: bool) -> bool:
        """Klavyesiz yazma: odak gerekmez, araya başka tuş karışmaz."""
        key, role = live.element.key, live.element.role
        # Dosya kutusunda klavyeyle yazılsaydı Windows'un öneri listesi açılır, Enter'ı o alırdı.
        if live.picture is not None or (role is Role.COMBO and not self.approved_path):
            return False
        old = self.automation.value(key)
        # Dolu belge ve sonu okunamayan uzun alan baştan yazılmaz: biçimi ya da sonu kaybolurdu.
        if old is None or (not clear and old and (role is Role.DOCUMENT or len(old) >= _LONG_VALUE)):
            return False
        # Kalıplı alan doğrudan yazılanı almaz; tek satırlık alan da satır sonunu Enter saymaz, saklar.
        if _MASK.fullmatch(old) or ("\n" in text and _is_one_line(live.element)):
            return False
        if self.automation.set_value(key, text if clear else old + text):
            return True
        return self.automation.value(key) not in (old, None)  # program yazılanı biçimlemiş; yeniden yazılmaz

    def _chooses(self, live: Shown) -> bool:
        """Yazı yazılamayan, yalnızca seçim yapılan açılır liste mi?"""
        is_list = live.picture is None and live.element.role is Role.COMBO
        return is_list and not self.automation.takes_text(live.element.key)

    def _choose(self, live: Shown, text: str) -> str:
        if not (chosen := self.automation.choose(live.element.key, text)):
            raise ToolError(
                t(
                    "Bu listeye yazı yazılmaz, yalnızca seçim yapılır; bu yazıyla seçilemedi. "
                    "Listeyi tikla ile aç, sonra istediğin öğeye bas."
                )
            )
        return t("Listede «{chosen}» seçildi.", chosen=chosen)

    def _slide(self, live: Shown, text: str) -> None:
        number = re.sub(r"[%\s]", "", text).replace(",", ".")
        if not self.automation.set_value(live.element.key, number):
            raise ToolError(t("Kaydırıcı bu değere getirilemedi; sınırları dışında olabilir."))

    def _type_into(self, work: _Work, live: Shown, text: str, clear: bool) -> None:
        self._focus(work, live)
        if live.picture is None and not work.is_in_field():
            raise ToolError(t(_NOT_THERE))
        if clear or _MASK.fullmatch(live.element.value):
            work.type_over(text)
            return
        if live.picture is None:
            work.keys("ctrl+end")
        work.type(text)

    def _focus(self, work: _Work, live: Shown) -> None:
        key = live.element.key
        work.activate()
        if live.picture is not None:
            work.click(live, "sol")
        elif not self.automation.focus(key):
            work.click(live, "sol")
            # Program odağı bırakmayabilir; yazı ve silme o zaman başka bir alana giderdi.
            if not (self.automation.focus(key) or work.is_inside(live)):
                raise ToolError(t(_NOT_THERE))

    def _written(self, live: Shown | None, text: str) -> tuple[str, bool]:
        """Alanı geri okur: (ne oldu, yazı yerinde mi). Okunamayan alanda yazıldı sayılır."""
        note = t("Yazıldı.") if text else t("Alan boşaltıldı.")
        if live is None or live.picture is not None or live.element.role is Role.SLIDER:
            return note, True
        now = self.automation.value(live.element.key)
        if now is None:
            return note, True
        if len(now) >= _LONG_VALUE:
            return t("Yazı gönderildi; alan uzun olduğu için sonu okunamadı."), True
        if (_flat(text) in _flat(now)) if text else not now:
            return note, True
        return t("Yazı gönderildi ama alanda tam görünmüyor; içeriğini kontrol et."), False

    def keys(self, keys: str, window: Window, stop: threading.Event) -> Outcome:
        from doti.desktop.input import parse_keys

        *held, last = (key.name for key in parse_keys(keys))
        work = _Work(self, window, stop)
        try:
            return self._keys(work, keys, last, set(held))
        finally:
            work.leave()

    def _keys(self, work: _Work, keys: str, last: str, held: set[str]) -> Outcome:
        window = work.window
        work.look_first()
        work.keys(keys)
        if "ctrl" in held and last in ("n", "t"):
            self.documents.expect_new()
        # Sekme ya da pencere değiştiren kısayollar
        switches = {"alt", "win"} & held or ("ctrl" in held and last.startswith("page"))
        self._placed = place_of(window) if last in CARET_KEYS and not switches else _NOWHERE
        outcome = work.report(t("Basıldı: {keys}.", keys=keys), keys=keys)
        focused = self.automation.focused() if work.is_front() else None
        if focused is None:
            return outcome
        now = t("Klavye şimdi: {element}", element=shown_label(focused))
        return replace(outcome, text=f"{outcome.text}\n{now}")

    def scroll(
        self, direction: Direction, pages: int, window: Window, item: Shown | None, stop: threading.Event
    ) -> Outcome:
        work = _Work(self, window, stop)
        before = work.look_first()
        down = pages if direction == "asagi" else -pages
        live = self._live(item) if item else None
        if live is not None:
            areas = [live.element]
        else:  # numara verilmediyse pencerenin en büyük kaydırılabilir bölümü, yoksa listesi
            visible = [s.element for s in before.shown if s.element.visible]
            rows = [e for e in visible if e.role in (Role.ITEM, Role.TREE)]
            areas = sorted(visible, key=_area, reverse=True)[:6] + rows[:1]
        work.check()
        if not any(self.automation.scroll(area.key, down) for area in areas):
            work.wheel(live, _NOTCHES * down)
        return work.report(t("Aşağı kaydırıldı.") if down > 0 else t("Yukarı kaydırıldı."), scrolled=True)

    # --- görüntü ----------------------------------------------------------------------------

    def photograph(self, window: Window) -> tuple[Picture, Image]:
        if window.minimized:
            raise ToolError(t(_MINIMIZED))
        try:
            picture = self.eyes.grab(window.handle, window.box)
        except ValueError as error:
            raise ToolError(str(error)) from None
        return picture, self.eyes.to_jpeg(picture)

    def add_found(self, window: Window, picture: Picture, what: str, values: Sequence[float]) -> Shown | None:
        """Modelin görüntüde gösterdiği yerdeki öğe; kutu anlamsızsa ``None``.

        Orada tıklanacak öğe biliniyorsa kendi adı ve numarasıyla döner: "mavi düğme" diye bulunan
        «Satın al» düğmesinin ne olduğu ancak böyle anlaşılır.
        """
        box = self.eyes.from_relative(values, picture.box)
        if box.width < 3 or box.height < 3:
            return None
        found = self._pressed_at(window, box.center)
        if found is None:
            found = replace(self._seen(window, self._named(what, picture, box), box, picture), guessed=True)
        self.show(found)
        return found

    def _pressed_at(self, window: Window, point: tuple[int, int]) -> Shown | None:
        known = [s for s in self.read(window).shown if s.picture is None and s.element.visible]
        if self.windows.window_at(point) == window.handle and (hit := self.automation.at(point)):
            if hit.role in _FRAMES:
                return None
            same = (s for s in known if s.element.key == hit.key)
            return next(same, None) or self._number(window, hit, window.handle)
        inside = [s for s in known if s.element.role not in _FRAMES and s.element.box.contains(point)]
        return min(inside, key=lambda s: _area(s.element), default=None)

    def _named(self, what: str, picture: Picture, box: Box) -> str:
        try:
            text = " ".join(line.text for line in self.eyes.read_text(crop(picture, box)))
        except (ValueError, OSError, RuntimeError):
            text = ""  # yazı tanıma dili kurulu değil
        return t("{what} (üstünde yazan: {text})", what=what, text=text) if text else what


class _Work:
    """Tek bir işlem: kullanıcı fareyi bırakana kadar bekler, her adımdan önce durdurma koşullarına bakar."""

    before: View  # işlemden önceki okuma
    now: View  # en son okuma; Enter'ın hangi düğmeye basabileceğine buna göre bakılır
    after: View | None = None  # işlemden sonraki
    again = _SAME_CALL

    def __init__(self, desktop: Desktop, window: Window, stop: threading.Event) -> None:
        self.window = desktop._refreshed(window.handle)
        desktop.check_touchable(self.window)
        desktop._use(self.window)
        self._desktop, self._stop = desktop, stop
        desktop.watch.wait_until_still(stop)
        self._hands = desktop.hands(self.check, moved=desktop.watch.moved_to)
        self._touched = False  # fare ya da klavye kullanıldı mı
        self._focus: Hashable = None  # son tuştan önce klavyenin bulunduğu öğe
        # Bu işlemin dokunduğu belgeler: anahtar -> (penceresi, tümüyle modelin mi)
        self._documents: dict[Hashable, tuple[Window, bool]] = {}
        windows = desktop.windows
        listed = [w.handle for w in windows.list_windows()]
        self._open = {*listed, window.handle}
        self._first_front = self._front()
        # Kutu kapanınca kullanılacak pencere: sahibi, sahibi belirtilmemişse kilitlediği pencere
        self._owner = windows.owner_of(window.handle) or next(
            (h for h in listed if (box := windows.dialog_of(h)) and box.handle == window.handle), 0
        )

    def look_first(self) -> View:
        self.before = self.now = self._desktop.read(self.window)
        if self.before.window.handle != self.window.handle:
            raise ToolError(t(_BEHIND))  # izin, açılan kutu için değil bu pencere için verildi
        return self.before

    def look_again(self) -> None:
        """Yazılan metin sayfadaki bir düğmeyi açmış ya da öne bir kutu getirmiş olabilir."""
        self.now = self._desktop.read(self.window)
        if self.now.window.handle != self.window.handle:
            raise ToolError(t(_BEHIND))

    def check(self) -> None:
        if self._stop.is_set():
            raise Halted(t("Durduruldu."))
        if reason := self._desktop.guard.game_running():
            raise Halted(t("Masaüstü kontrolü kapandı: {reason}.", reason=reason))
        if self._touched and not self.is_front():
            raise Halted(t("Öne başka bir pencere geldi; yanlış yere yazılmasın diye durduruldu."))
        self._desktop.watch.check()  # sonda: öncekiler sürerken oynatılan fare de görülsün

    def pause(self) -> None:
        self._stop.wait(_POLL)
        self.check()

    def _front(self) -> int:
        front = self._desktop.windows.front_window()
        return front.handle if front else 0

    def is_front(self) -> bool:
        front, windows = self._front(), self._desktop.windows
        return front == self.window.handle or any(
            front == p.handle for p in windows.popups(self.window.handle)
        )

    def _target(self) -> Window:
        return self._desktop.typing_window(self.window)

    # --- fare ve klavye ---

    def activate(self, *, itself: bool = False) -> None:
        """``itself``: önünde kendi araç penceresi duruyorsa da asıl pencere öne gelir."""
        if self._front() == self.window.handle or (not itself and self.is_front()):
            return
        activate = self._desktop.windows.activate
        if not activate(self.window.handle):
            self._hands.nudge()  # Windows öne getirme iznini son girdiyi üretene verir
            if activate(self.window.handle):
                return
            if self._desktop.windows.is_hung(self.window.handle):
                raise ToolError(t(_SILENT))
            raise ToolError(
                t(
                    "Pencere öne getirilemedi. ekrani_oku, tikla ve yaz çoğu pencerede "
                    "arkadayken de çalışır, önce onları dene. Onlar da olmazsa kullanıcıdan "
                    "pencereye bir kez tıklamasını iste."
                )
            )

    def click(self, item: Shown, button: Button) -> None:
        if item.picture is None:
            self._desktop.automation.show(item.element.key)
        self.activate()
        live = self._desktop._live(item).element  # öne gelirken ya da kayarken yerine başkası geçmiş olabilir
        if item.picture is None:
            point = self._point_on(live, item.part)
        else:
            point = self._point_in(live.box, t("Öğe"), item.part)
        self._touched = True
        self._hands.click(point, "sag" if button == "sag" else "sol", 2 if button == "cift" else 1)

    def wheel(self, item: Shown | None, notches: int) -> None:
        self.activate()
        window = self._desktop._refreshed(self.window.handle)
        box, part = (item.element.box, item.part) if item else (window.box, window.handle)
        point = self._point_in(box, t("Kaydırılacak bölüm"), part)
        under = item.element if item else self._desktop.automation.at(point)
        if under and (under.role is Role.SLIDER or (under.role is Role.COMBO and not under.expanded)):
            raise ToolError(  # tekerlek burada sayfayı kaydırmaz, sessizce başka bir değer seçer
                t(
                    "Burada kaydırmak değeri değiştirir. Açılır listeyi tikla ile aç, "
                    "kaydırıcıya sayıyı yaz ile ver; sayfayı kaydırmak için başka bir öğenin "
                    "numarasını kullan."
                )
            )
        self._touched = True
        self._hands.scroll(point, notches)

    def _point_on(self, wanted: Element, part: int) -> tuple[int, int]:
        """Tıklaması başka bir öğeye gitmeyen nokta.

        Satırın ortasında ayrı bir düğme, açık ağaç dalının ortasında onun alt dalı durabilir.
        """
        ui, box = self._desktop.automation, wanted.box
        head = replace(box, bottom=min(box.bottom, box.top + _HEAD_HEIGHT))
        for strip in (box, *_thirds(box), *_thirds(head)):
            try:
                point = self._point_in(strip, t("Öğe"), part)
            except ToolError:
                if strip is box:
                    raise
                continue
            if ui.is_at(wanted.key, point) is False:
                continue
            hit = ui.at(point)
            if hit is None or hit.key == wanted.key or hit.role in (Role.TEXT, Role.IMAGE):
                return point
            inner_field = hit.role in TYPABLE and wanted.role in TYPABLE
            if inner_field or (_is_same(hit, wanted) and hit.box == box):
                return point
        raise ToolError(
            t(
                "Öğe, başka bir öğenin altında kalıyor; tıklama ona giderdi. Kaydir ile yer aç "
                "ya da onun numarasını ver."
            )
        )

    def _point_in(self, box: Box, what: str, part: int) -> tuple[int, int]:
        """Kutunun görünen bölümünün ortası; orada gerçekten öğenin okunduğu pencere duruyorsa."""
        desktop = self._desktop
        inside = box.clip(desktop._refreshed(self.window.handle).box)
        if box.is_empty:
            raise ToolError(t("{what} ekranda görünmüyor. Önce kaydir ile görünür yap.", what=what))
        point = (box if inside.is_empty else inside).center  # menüler pencereden taşabilir
        under = desktop.windows.window_at(point)
        popups = {p.handle: p.class_name for p in desktop.windows.popups(self.window.handle)}
        if under not in (part, self.window.handle) and popups.get(under) not in desktop.windows.POPUP_CLASSES:
            raise ToolError(
                t("{what} başka bir pencerenin altında kalıyor ya da pencerenin dışında.", what=what)
            )
        return point

    def touch(self, found: Sequence[Place]) -> None:
        """Yazılacak ya da silinecek yer kullanıcının dolu belgesiyse durur."""
        new = [(window, document) for window, document in found if document.key not in self._documents]
        self._desktop.check_documents(new, self.again)
        for window, document in new:
            self._documents[document.key] = window, self._desktop.documents.is_own(window, document)

    def _touch_at(self, focused: Element | None, window: Window) -> None:
        if focused is None or focused.key not in self._documents:
            self.touch(self._desktop.documents_at(window, focused, self.now))

    def look_at_document(self) -> None:
        """Numarasız yazmadan önce: klavye nerede, imleç belgenin başında mı?"""
        focused, window = self._before_keyboard(), self._target()
        self._touch_at(focused, window)
        if focused is not None:
            self._desktop.check_caret(window, focused)

    def leave(self) -> None:
        """Yarıda kesilen işlemden sonra da çağrılır; yoksa model kendi yazdığını sürdüremezdi."""
        desktop = self._desktop
        for key, (window, is_own) in self._documents.items():
            now, document = desktop.windows.window(window.handle), desktop.automation.current(key)
            if now is not None and document is not None:
                desktop.documents.leave(now, document, is_own)
        focused = desktop.automation.focused() if self.is_front() else None
        if focused is not None and focused.role is not Role.MENU:
            desktop._keyboard = self._target().handle, focused.key

    def type(self, text: str) -> None:
        """Satır sonu ve sekme odağı değiştirebilir; nereye yazıldığına her parçadan önce yeniden bakılır."""
        done = ""
        for piece in re.split(r"([\n\t])", text):
            try:
                if key := _SEPARATORS.get(piece):
                    self.keys(key)
                elif piece:
                    self._type_piece(piece)
            except ToolError as error:
                if not done:
                    raise
                raise ToolError(
                    t(
                        "Yalnızca ilk {count} karakter yazıldı, baştan yazma. Kalanı yazılmadı: {error}",
                        count=len(done),
                        error=error,
                    )
                ) from None
            done += piece

    def _type_piece(self, piece: str) -> None:
        focused, window = self._before_keyboard(), self._target()
        if focused is None and is_file_view(window):
            raise ToolError(t(_UNKNOWN_FOCUS))  # adres çubuğuna yazılan komut çalışır
        if self._is_menu_open(focused.role if focused else None):
            raise ToolError(t("Bir menü açık; harf tuşu menüdeki işi yapar. Öğeye tikla ile bas."))
        if not self._desktop.approved_path and self._desktop.takes_path(focused, window):
            raise ToolError(t(_NEEDS_PATH))
        self._check_rules(focused)
        self._check_letters(piece, focused, window)
        refuse_secret(piece, _field_name(focused, window), window, known=focused is not None)
        self._touch_at(focused, window)
        self._hands.type_text(piece)

    def _check_letters(self, piece: str, focused: Element | None, window: Window) -> None:
        """Klavye yazı alanında değilse yazılan harf bir düğmenin kısayolu olabilir."""
        role = focused.role if focused else None
        if role in TYPABLE:
            return
        if role in (Role.BUTTON, Role.LINK) and (
            window.class_name == "#32770" or (" " in piece and self._desktop.risk(window, focused)[0])
        ):
            raise ToolError(
                t(
                    "Klavye bir {role} üzerinde, yazı alanında değil. Alanın numarasını (no) ver.",
                    role=t(role),
                )
            )
        for letter in sorted(set(piece)):
            self._check_shortcut(letter, set(), role, window)

    def _check_rules(self, focused: Element | None) -> None:
        target = place(self._target())
        if not self._desktop.may_press(f"{target}: {label(focused)}" if focused else target):
            raise ToolError(t("Kullanıcının reddetme kuralı klavyenin üzerinde durduğu öğeyi kapsıyor."))

    def type_over(self, text: str) -> None:
        """Odaktaki alanın eski yazısını siler. Alan olduğu bilinmeyen yerde silmek dosyaları silebilirdi."""
        focused = self._before_keyboard()
        if focused is None or focused.role not in TYPABLE:
            raise ToolError(
                t("Klavyenin hangi alanda olduğu bilinmiyor, silinmedi. Alanın numarasını (no) ver.")
            )
        self._check_rules(focused)
        refuse_secret(text, focused.name, self._target())  # yazılamayacaksa eskisi de silinmesin
        self._touch_at(focused, self._target())
        self.keys("ctrl+a")
        self.keys("delete")
        self.type(text)

    def is_in_field(self) -> bool:
        focused = self._before_keyboard()
        return focused is not None and focused.role in TYPABLE

    def is_inside(self, item: Shown) -> bool:
        """Klavye bu öğede ya da onun içindeki alanda mı?"""
        focused, live = self._before_keyboard(), self._desktop.automation.current(item.element.key)
        if focused is None or live is None:
            return False
        return focused.key == live.key or (
            focused.role in TYPABLE and not focused.box.is_empty and live.box.clip(focused.box) == focused.box
        )

    def keys(self, keys: str) -> None:
        """Yapıştırılan ya da önceden yazılmış metin de Enter ile gidebilir; aynı yasaklar geçerlidir."""
        from doti.desktop.input import parse_keys

        focused, names = self._before_keyboard(), [key.name for key in parse_keys(keys)]
        window, desktop, last, held = self._target(), self._desktop, names[-1], set(names[:-1])
        role = focused.role if focused else None
        presses = last in ("enter", "space")
        types = len(last) == 1 and not held & {"ctrl", "alt", "win"}
        types |= {"ctrl", "alt"} <= held  # AltGr
        pastes = (last == "v" and "ctrl" in held) or (last == "insert" and "shift" in held)
        if presses and focused is None and (is_foreign(window) or is_file_view(window)):
            raise ToolError(t(_UNKNOWN_FOCUS))
        if types and self._is_menu_open(role):
            raise ToolError(t("Bir menü açık; harf tuşu menüdeki işi yapar. Öğeye tikla ile bas."))
        moves = last in _MOVES and role not in (Role.SLIDER, Role.COMBO)
        if not moves and "".join(keys.lower().split()) not in _QUIET_KEYS:
            self._check_rules(focused)
        self._check_shortcut(last, held, role, window)
        if (types or pastes or last == "space") and desktop.takes_path(focused, window):
            raise ToolError(t(_NEEDS_PATH))
        if focused is None or focused.key not in self._documents:
            self.touch(desktop.documents_of_keys(window, focused, last, held, self.now))
            if focused is not None and _puts_text(last, held):
                desktop.check_caret(window, focused)
        if last == "enter":
            self._check_enter(focused, window)
        if focused and presses and role is Role.BUTTON and last != "enter":
            self._check_commit(focused.name, window)
        if presses or types or pastes or last in ("backspace", "delete"):
            value = focused.value if focused and presses else ""
            refuse_secret(value, _field_name(focused, window), window, known=focused is not None)
        if focused and presses and role not in TYPABLE:
            opens = last == "enter" and role is Role.ITEM
            risk = desktop.opening_risk(window, focused) if opens else desktop.risk(window, focused)
            if risk[0]:
                kind = ", tur='cift'" if opens else ""
                raise ToolError(
                    t(
                        "Klavye bir {role} üzerinde. {risk} Tuşla değil, tikla(no=...{kind}) ile bas.",
                        role=t(focused.role),
                        risk=risk[0],
                        kind=kind,
                    )
                )
        self._hands.press(keys)

    def _check_commit(self, button: str, window: Window) -> None:
        """Yolun izni yalnızca tikla ile Enter'da sorulur."""
        if may_commit(button) and self._desktop.waiting_path(window):
            raise ToolError(t(_CLICK_IT))

    def _is_menu_open(self, role: Role | None) -> bool:
        """Fareyle açılan menüde klavye odağı eski yerinde görünebilir; harf yine menüye gider."""
        if role is Role.MENU:
            return True
        rows = (s for s in self.now.shown if s.element.role is Role.MENU and s.element.visible)
        return role not in TYPABLE and any(s.part != s.window.handle for s in rows)

    def _check_shortcut(self, last: str, held: set[str], role: Role | None, window: Window) -> None:
        """Alt+harf o harfli düğmeye basar; klavye yazı alanında değilse harfin kendisi de basar."""
        in_box, held = window.class_name == "#32770", held - {"shift"}  # Shift düğmenin harfini değiştirmez
        may_be_text = (*TYPABLE, *(() if in_box else (Role.OTHER, None)))
        if len(last) != 1 or not (held == {"alt"} or (not held and role not in may_be_text)):
            return
        letter, texts = fold(last), [s.element.name for s in self.now.shown]
        for item in self.now.shown:
            element = item.element
            if element.role not in (Role.BUTTON, Role.LINK, Role.MENU) or not element.enabled:
                continue
            marked = element.shortcut or fold("".join(re.findall(r"&(\w)", element.name)[:1]))
            if not marked and in_box:  # harfini bildirmeyen kutu düğmesi; hangi harf olduğu bilinmiyor
                marked = "".join(word[0] for word in plain(element.name).split())
            if not letter.strip() or letter not in marked:
                continue
            if in_box:
                self._check_commit(element.name, window)
            if self._desktop.risk(item.window, element, texts)[0] or not self._desktop.may_press(item.target):
                raise ToolError(
                    t(
                        "Bu tuş, sorulması gereken bir düğmenin kısayolu olabilir. Gerçekten o "
                        "düğme gerekiyorsa numarasıyla tikla."
                    )
                )
            self.touch(self._desktop.documents_under(element, item.window, self.now))

    def _check_enter(self, focused: Element | None, window: Window) -> None:
        """Enter, klavye başka bir yerdeyken de formu gönderir ya da kutunun varsayılan düğmesine basar."""
        desktop, name = self._desktop, focused.name if focused and focused.role in TYPABLE else ""
        is_button = focused is not None and focused.role in (Role.BUTTON, Role.LINK, Role.MENU)
        if focused and name and is_address_bar(name, window):
            folder = focused.value.strip()
            if not desktop.is_approved(folder, window) and not desktop.may_read(_resolved(folder)):
                raise ToolError(
                    t("Bu klasörü açmak ayrı izin istiyor. {needs_path}", needs_path=t(_NEEDS_PATH))
                )
        elif not (is_button and focused and not may_commit(focused.name)):
            path = desktop.waiting_path(window)
            if path and not desktop.is_approved(path, window):
                raise ToolError(t(_NEEDS_PATH))
        if is_button:
            return  # yalnızca kendi işini yapar
        shown = [s.element for s in self.now.shown]
        texts, buttons = [e.name for e in shown], [e.name for e in shown if e.role is Role.BUTTON]
        loses = window.class_name == "#32770" and any(confirms_loss(name, texts) for name in buttons)
        if loses or may_send_form(name, buttons):
            raise ToolError(
                t(
                    "Buradaki Enter, para harcatan ya da geri dönüşü olmayan bir düğmeye "
                    "basabilir. Formu kendi düğmesiyle gönder (ör. Ara, Giriş yap): "
                    "tikla(no=...)."
                )
            )

    def _before_keyboard(self) -> Element | None:
        self.activate()
        self._touched = True
        if self._target().handle in self.now.withheld:
            raise ToolError(
                t(
                    "Tuşlar, programın okunması ayrı izin isteyen öteki penceresine gider. Orada "
                    "çalışacaksan pencereler ile adına bak, ekrani_oku(pencere=...) ile onu seç. "
                    "Asıl pencerede çalışacaksan önce onu pencereler(one_getir=...) ile öne "
                    "getir."
                )
            )
        focused = self._desktop.automation.focused()
        if focused is not None and focused.password:
            raise ToolError(t("Klavye bir parola alanında. Parolayı kullanıcı kendisi yazmalı."))
        self._focus = focused.key if focused else None
        return focused

    # --- sonuç ---

    def report(self, done: str, *, keys: str = "", scrolled: bool = False) -> Outcome:
        """Pencere durulana kadar bekler, neyin değiştiğini yazar. ``keys``: yalnızca tuşa basıldıysa."""
        desktop, before = self._desktop, self.before
        after, moved = self._settle(keys)
        self.after = after
        done += self._new_front(after)
        if after is None or desktop.windows.window(self.window.handle) is None:
            done += t(" Pencere kapandı.")
        if after is None:
            return Outcome(done, self.window)
        window = desktop.windows.window(after.window.handle) or after.window
        if window.minimized:
            return Outcome(t("{done} Pencere simge durumuna küçüldü.", done=done), window)
        if not after.shown and not after.complete:
            return Outcome(f"{done} {t(_SILENT)}", window)
        if window.handle != before.window.handle:
            return Outcome(
                t("{done} Şimdiki pencere:\n{after}", done=done, after=desktop.listing(after)), window
            )
        if scrolled and _state(after) == _state(before):
            text = t("Kaydırma görünenleri değiştirmedi; bu yönde sona gelinmiş olabilir.")
            return Outcome(text, window)
        if window.title != before.window.title:
            done += t(
                " Pencere başlığı: «{title}» → «{title2}».", title=before.window.title, title2=window.title
            )
        changes = desktop.changes(before, after)
        if scrolled or changes is None:
            return Outcome(
                t("{done} Pencerenin yeni hâli:\n{after}", done=done, after=desktop.listing(after)), window
            )
        if changes:
            return Outcome(t("{done} Değişenler:\n", done=done) + "\n".join(changes), window)
        if moved or window.title != before.window.title:
            return Outcome(done, window)
        quiet = t(
            "{done} Henüz görünür bir değişiklik yok; yineleme, gerekirse ekrani_oku ile bak.", done=done
        )
        return Outcome(quiet, window)

    def _new_front(self, after: View | None) -> str:
        """İşlemin öne getirdiği başka pencere; içeriği ancak ekrani_oku'nun izniyle okunur."""
        desktop = self._desktop
        front = desktop.windows.front_window()
        known = {self._first_front, after.window.handle if after else 0, *desktop.windows.own_windows()}
        if front is None or front.handle in known or self.is_front():
            return ""
        hidden = is_foreign(front) or not desktop.may_name(place(front))
        name = f"({front.program})" if hidden else f"«{front.title}» ({front.program})"
        text = t(" Öne başka bir pencere geldi: {name}.", name=name)
        if front.handle in self._open and front.pid != self.window.pid:
            return t(
                "{text} Orada çalışacaksan pencerenin adını yaz.", text=text
            )  # kullanıcı geçmiş olabilir
        desktop.expect(front.handle)
        return text

    def _settle(self, keys: str = "") -> tuple[View | None, bool]:
        """İki okuma birbirini tutana kadar bekler; pencere kapandıysa sahibine bakar, o da yoksa ``None``.

        İkinci değer: tuş klavyeyi başka bir öğeye taşıdı mı?
        """
        desktop, first = self._desktop, (_state(self.before), self._focus)
        most = QUICK_SECONDS if "".join(keys.lower().split()) in _QUIET_KEYS else SETTLE_SECONDS * 1.5
        started = time.monotonic()
        last, view, focus = None, self.before, self._focus
        while True:
            self._stop.wait(_POLL)
            front = desktop.windows.front_window()
            window = desktop.windows.window(self.window.handle) or desktop.windows.window(self._owner)
            if window is None:
                return None, False
            opened = front is not None and front.pid == window.pid and front.handle not in self._open
            target = front if opened else window
            if not target.minimized:
                view = desktop.read(target)
            if keys:
                focused = desktop.automation.focused()
                focus = focused.key if focused else self._focus
            state = ((target.handle, "küçük") if target.minimized else _state(view)), focus
            # Hiç değişmemiş görüntü "bitti" demek değildir; değişiklik gecikmiş olabilir.
            limit = SETTLE_SECONDS if state != first else most
            settled = state == last and state != first
            if settled or time.monotonic() - started > limit or self._stop.is_set():
                break
            last = state
        desktop._use(view.window, self.window.handle)
        return view, focus != self._focus


# --- anlatım --------------------------------------------------------------------------------


def place(window: Window) -> str:
    """Kurallarda ve izin sorusunda geçen hedef: ``notepad.exe: Adsız - Not Defteri``."""
    return f"{window.program}: {steady(window.title)}"


def label(element: Element) -> str:
    """Kural hedefindeki yazılışı; ayarlardaki kural dil değişince de geçerli kalsın diye çevrilmez."""
    return f"{element.role} «{_cut(element.name)}»"


def shown_label(element: Element) -> str:
    return f"{t(element.role)} «{_cut(element.name)}»"


def describe(element: Element, limit: int = _LINE) -> str:
    """``onay kutusu «Otomatik güncelle» [açık]``"""
    text = shown_label(element)
    if element.password:
        text += t(" (parola; kullanıcı doldurur)")
    elif element.value and element.value != element.name:
        text += f" = «{_cut(element.value, limit)}»"
    marks = [
        {True: t("açık"), False: t("kapalı"), None: ""}[element.checked],
        t("seçili") if element.selected else "",
        {True: t("genişletilmiş"), False: t("daraltılmış"), None: ""}[element.expanded],
        t("klavye burada") if element.focused and element.role in TYPABLE else "",
        "" if element.enabled else t("soluk, basılamaz"),
        "" if element.visible else t("ekranda görünmüyor"),
    ]
    marks = [mark for mark in marks if mark]
    return f"{text} [{', '.join(marks)}]" if marks else text


def _typing_again(item: Shown | None, clear: bool) -> str:
    if clear:
        return _SAME_CALL_ERASES
    return _SAME_CALL_ADDS if item else _CALL_WITH_NUMBER


def _end_of(document: Element) -> str:
    """Sona eklenen yazı nereye gelir? Küçük model yeni satıra eklendiğini sanıyordu."""
    if document.value.endswith(("\n", "\r")):
        return t("Yazı sondaki boş satıra eklenir.")
    return t("Yazı son satırın devamına eklenir; yeni satır istiyorsan metin satır sonuyla (\\n) başlasın.")


def _puts_text(last: str, held: set[str]) -> bool:
    """İmlecin olduğu yere yeni bir şey ekleyen tuş: harf, boşluk, Enter, yapıştırma."""
    pastes = (last == "v" and held == {"ctrl"}) or (last == "insert" and held == {"shift"})
    return pastes or (not held & {"ctrl", "alt", "win"} and (len(last) == 1 or last in ("enter", "space")))


def _field_name(focused: Element | None, window: Window) -> str:
    """Alan olmayan öğenin adı içeriğidir: «Parolalar.txt» satırı ya da başlığında "terminal" geçen sayfa."""
    if focused is None or focused.role not in (*TYPABLE, Role.OTHER):
        return ""
    return "" if focused.role is Role.DOCUMENT and is_foreign(window) else focused.name


def _takes_path(element: Element) -> bool:
    return element.role in TYPABLE and is_path_field(element.name)


def _resolved(folder: str) -> Path:
    """Adres çubuğunda yol yerine "Bu bilgisayar" gibi bir ad da durabilir."""
    try:
        return resolve_path(folder, Path.cwd()) if os.path.isabs(folder) else Path(folder)
    except ToolError:
        return Path(folder)


def _is_same(one: Element, other: Element) -> bool:
    return (one.role, one.name, one.checked) == (other.role, other.name, other.checked)


def _thirds(box: Box) -> list[Box]:
    edges = [box.left + box.width * step // 3 for step in range(4)]
    return [replace(box, left=left, right=right) for left, right in pairwise(edges)]


def _is_one_line(element: Element) -> bool:
    return element.role is Role.EDIT and "\n" not in element.value and 0 < element.box.height < _ONE_LINE


def _searched(element: Element) -> str:
    """Aranan metin; satırda kesilen bölüm de bulunur."""
    return fold(f"{describe(element)} {element.name} {element.value}")


def _facts(element: Element) -> tuple[Any, ...]:
    """Modele anlatılan her şey, kesilmeden."""
    focused = element.focused and element.role in TYPABLE
    marks = element.enabled, element.checked, element.selected, element.expanded, element.visible, focused
    return element.role, element.name, element.value, *marks


def _state(view: View) -> tuple[Any, ...]:
    return view.window.handle, view.window.title, *(_facts(s.element) for s in view.shown)


def _area(element: Element) -> int:
    return element.box.width * element.box.height


def _cut(text: str, limit: int = _LINE) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return t(
        "{start} … ({count} karakter daha) … {end}",
        start=text[: limit // 2],
        count=len(text) - limit,
        end=text[-(limit // 2) :],
    )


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
