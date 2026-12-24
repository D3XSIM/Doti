"""Sahte masaüstü: pencereler, öğeler, fare ve klavye bellekte. Gerçek ekrana dokunmaz."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace

from neurox.core.messages import Image
from neurox.desktop.session import Desktop
from neurox.desktop.types import Box, Element, Picture, Role, TextLine, Window

SCREEN = Box(0, 0, 200, 100)
PLACE = Box(10, 10, 30, 20)


def window(handle: int, title: str, program: str = "ornek.exe", **changes) -> Window:
    values = dict(class_name="Ornek", pid=handle, box=SCREEN, minimized=False, front=False)
    return Window(handle=handle, title=title, program=program, **(values | changes))


def element(key: str, name: str = "", role: Role = Role.BUTTON, box: Box = PLACE, **rest) -> Element:
    return Element(key=key, role=role, name=name or key, box=box, **rest)


class World:
    """``Desktop``un gördüğü her şey. ``on_press`` öğeye basılınca ne olacağını söyler."""

    TERMINALS = frozenset({"cmd.exe"})
    POPUP_CLASSES = frozenset({"#32768"})

    def __init__(self, *windows: Window) -> None:
        self.windows = {w.handle: w for w in windows}
        self.order = [w.handle for w in windows]
        self.front = self.order[0] if windows else 0
        self.elements: dict[int, list[Element]] = {w.handle: [] for w in windows}
        self.owned: dict[int, list[int]] = {}  # pencere: açılır pencereleri
        self.dialogs: dict[int, int] = {}
        self.own: set[int] = set()
        self.elevated: set[int] = set()
        self.lines: list[TextLine] = []
        self.pixel = b"\x00\x00\x00\xff"
        self.game = ""
        self.focus_key: str | None = None
        self.can_activate = True
        self.patterns = True  # öğelerin kendi basma yöntemi var
        self.on_press: dict[str, Callable[[], None]] = {}
        self.hung: set[int] = set()
        self.silent: set[int] = set()  # içeriği okunamayan pencereler
        self.covered: set[str] = set()  # üstünde başka bir öğe duranlar
        self.at_start: set[str] = set()  # imleci metnin başında duran alanlar
        self.fixed: set[str] = set()  # yazı yazılamayan açılır listeler
        self.files: dict = {}  # Dosya Gezgini'nde o adla görünenler: klasör mü
        self.log: list[tuple] = []  # sırayla yapılanlar

    def desktop(self) -> Desktop:
        guard = SimpleNamespace(game_running=lambda: self.game, UserWatch=_Watch)
        shell = SimpleNamespace(files_named=lambda *_: self.files)
        return Desktop(self, self, self, guard, self.hands, shell)

    def add(self, new: Window, *elements: Element, front: bool = True) -> None:
        self.windows[new.handle] = new
        self.order.insert(0, new.handle)
        self.elements[new.handle] = list(elements)
        if front:
            self.front = new.handle

    def close(self, handle: int) -> None:
        del self.windows[handle]
        self.order.remove(handle)
        self.elements[handle] = []
        if self.front == handle:
            self.front = self.order[0] if self.order else 0

    def find(self, key) -> tuple[int, int] | None:
        for handle, items in self.elements.items():
            for index, item in enumerate(items):
                if item.key == key:
                    return handle, index
        return None

    def change(self, key: str, **changes) -> None:
        handle, index = self.find(key)
        self.elements[handle][index] = replace(self.elements[handle][index], **changes)

    # windows.py
    def list_windows(self) -> list[Window]:
        return [self.window(h) for h in self.order]

    def window(self, handle: int) -> Window | None:
        found = self.windows.get(handle)
        return replace(found, front=handle == self.front) if found else None

    def front_window(self) -> Window | None:
        return self.window(self.front)

    def popups(self, handle: int) -> list[Window]:
        return [self.windows[h] for h in self.owned.get(handle, []) if h in self.windows]

    def dialog_of(self, handle: int) -> Window | None:
        return self.windows.get(self.dialogs.get(handle, 0))

    def owner_of(self, handle: int) -> int:
        return next((h for h, owned in self.owned.items() if handle in owned), 0)

    def window_at(self, _point) -> int:
        return self.front

    def activate(self, handle: int) -> bool:
        self.log.append(("öne", handle))
        if self.can_activate:
            self.front = handle
        return self.can_activate

    def is_elevated(self, pid: int) -> bool:
        return pid in self.elevated

    def own_windows(self) -> set[int]:
        return self.own

    def is_hung(self, handle: int) -> bool:
        return handle in self.hung

    # uia.py
    def read(self, handle: int):
        if handle in self.silent:
            return SimpleNamespace(elements=[], complete=False)
        return SimpleNamespace(elements=list(self.elements[handle]), complete=True)

    def current(self, key) -> Element | None:
        place = self.find(key)
        return self.elements[place[0]][place[1]] if place and place[0] not in self.hung else None

    def at(self, point) -> Element | None:
        inside = [e for e in self.elements.get(self.front, []) if e.box.contains(point)]
        return min(inside, key=lambda e: e.box.width * e.box.height, default=None)

    def is_at(self, key, _point) -> bool | None:
        return key not in self.covered

    def press(self, key) -> bool:
        if not self.patterns:
            return False
        self.log.append(("bas", key))
        self.on_press.get(key, lambda: None)()
        return True

    def open(self, key) -> bool:
        self.log.append(("aç", key))
        return self.patterns

    def value(self, key) -> str | None:
        found = self.current(key)
        return found.value if found and found.role in (Role.EDIT, Role.DOCUMENT, Role.COMBO) else None

    def set_value(self, key, text: str) -> bool:
        if not self.patterns:
            return False
        self.log.append(("değer", key, text))
        self.change(key, value=text)
        return True

    def is_at_start(self, key) -> bool:
        return key in self.at_start

    def takes_text(self, key) -> bool:
        return key not in self.fixed

    def choose(self, key, text: str) -> str | None:
        return text if self.set_value(key, text) else None

    def focus(self, key) -> bool:
        self.focus_key = key
        return True

    def focused(self) -> Element | None:
        return self.current(self.focus_key) if self.focus_key else None

    def scroll(self, key, down: int, right: int = 0) -> bool:
        self.log.append(("kaydır", key, down))
        return self.patterns

    def show(self, key) -> bool:
        return False

    # eyes.py
    def grab(self, handle: int, box: Box) -> Picture:
        box = box.clip(self.windows[handle].box)
        return Picture(self.pixel * (box.width * box.height), box)

    def read_text(self, _picture) -> list[TextLine]:
        return self.lines

    def to_jpeg(self, _picture) -> Image:
        return Image(b"\xff\xd8", "image/jpeg")

    def from_relative(self, values, box: Box) -> Box:
        x1, y1, x2, y2 = values
        return Box(
            *(round(v * n / 1000) for v, n in zip((x1, y1, x2, y2), (box.width, box.height) * 2, strict=True))
        )

    # input.py
    def hands(self, check, moved):
        world = self

        class Hands:
            def nudge(self):
                check()
                world.log.append(("dürt",))

            def click(self, point, button="sol", count=1):
                check()
                world.log.append(("tık", point, button, count))

            def type_text(self, text):
                check()
                world.log.append(("yaz", text))
                if place := world.find(world.focus_key):
                    old = world.elements[place[0]][place[1]].value
                    world.change(world.focus_key, value=old + text)

            def press(self, keys):
                check()
                world.log.append(("tuş", keys))
                world.on_press.get(keys, lambda: None)()

            def scroll(self, point, notches):
                check()
                world.log.append(("tekerlek", point, notches))

        return Hands()


class _Watch:
    def wait_until_still(self, stop) -> None: ...
    def moved_to(self, point) -> None: ...
    def check(self) -> None: ...
