from __future__ import annotations

import ctypes
import itertools
import re
import time
from collections.abc import Callable, Sequence

import pytest

from doti.core import words
from doti.core.language import use
from doti.core.paths import fold
from doti.desktop import input as desktop_input
from doti.desktop.input import Hands, Input, KeyInput, MouseInput, absolute, check_text, parse_keys
from doti.desktop.types import Box, Halted

HELD_BY_USER = desktop_input.held_by_user
SCREEN = Box(-1920, -200, 1920, 1080)


@pytest.fixture(autouse=True)
def no_real_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hiçbir test gerçek girdi üretmez ve testi çalıştıranın bastığı tuşlardan etkilenmez."""

    def refuse(*_: object) -> None:
        raise AssertionError("gerçek girdi gönderilmek istendi")

    monkeypatch.setattr(desktop_input._user32, "SendInput", refuse)
    monkeypatch.setattr(desktop_input._user32, "GetSystemMetrics", lambda index: 0)
    monkeypatch.setattr(desktop_input._user32, "GetDoubleClickTime", lambda: 0)
    monkeypatch.setattr(desktop_input, "held_by_user", lambda: "")
    monkeypatch.setattr(desktop_input, "_virtual_screen", lambda: SCREEN)
    for pause in ("CHUNK_PAUSE", "CLICK_PAUSE", "SETTLE_SECONDS"):
        monkeypatch.setattr(desktop_input, pause, 0)


class Desk:
    """Gönderilenleri ve denetimleri sırasıyla kaydeder; ``halt_at`` numaralı denetimde durdurur."""

    def __init__(self, halt_at: int = 0, fail_at: int = 0) -> None:
        self.log: list[object] = []
        self.sent: list[list[Input]] = []
        self.checks = 0
        self._halt_at, self._fail_at = halt_at, fail_at

    def check(self) -> None:
        self.checks += 1
        self.log.append("denetim")
        if self.checks == self._halt_at:
            raise Halted("Durduruldu.")

    def send(self, events: Sequence[Input]) -> None:
        self.sent.append(list(events))
        self.log.append("girdi")
        if len(self.sent) == self._fail_at:
            raise Halted("yarıda kaldı")

    def hands(self) -> Hands:
        return Hands(self.check, self.send, lambda point: self.log.append(point))


# --- fareyi götürme -------------------------------------------------------------------------


@pytest.mark.parametrize("width", [800, 1080, 1366, 1920, 2560, 3440, 3840, 5760, 7680, 10240, 15360])
def test_every_pixel_survives_the_conversion(width: int) -> None:
    left = -width // 3
    screen = Box(left, left, left + width, left + width)
    for pixel in range(left, left + width):
        x, y = absolute((pixel, pixel), screen)
        assert x == y
        assert 0 <= x <= 65535
        # Windows'un geri çevirmesi için bilinen iki yol: aşağı yuvarlama ve en yakına yuvarlama.
        assert left + (x * width >> 16) == pixel
        assert left + round(x * (width - 1) / 65535) == pixel


@pytest.mark.parametrize("point", [(-1921, 0), (1920, 0), (0, -201), (0, 1080)])
def test_point_outside_the_screens_is_refused(point: tuple[int, int]) -> None:
    desk = Desk()
    with pytest.raises(ValueError, match="dışında"):
        desk.hands().click(point)
    assert desk.sent == []


# --- tıklama ve kaydırma --------------------------------------------------------------------


def test_click_moves_then_presses(monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk()
    desk.hands().click((-1500, 40))
    # Tıklama yerini kendisi de taşır: o anda oynatılan fare onu başka bir yere kaydıramaz.
    place = MouseInput(0x1 | 0x4000 | 0x8000, *absolute((-1500, 40), SCREEN))
    assert desk.sent == [[place], [place, MouseInput(0x2), MouseInput(0x4)]]
    assert desk.log == ["denetim", "girdi", (-1500, 40), "denetim", "girdi"]

    desk = Desk()
    desk.hands().click((5, 5), "sag", count=2)
    assert [events[1:] for events in desk.sent[1:]] == [[MouseInput(0x8), MouseInput(0x10)]] * 2
    assert desk.checks == 3

    monkeypatch.setattr(desktop_input._user32, "GetSystemMetrics", lambda index: index == 23)
    desk = Desk()
    desk.hands().click((5, 5))
    assert desk.sent[1][1:] == [MouseInput(0x8), MouseInput(0x10)]  # düğmeleri yer değiştirmiş fare


def test_click_count_is_limited() -> None:
    for count in (0, 4):
        with pytest.raises(ValueError, match="1, 2 ya da 3"):
            Desk().hands().click((5, 5), count=count)


def test_halt_before_the_click_leaves_it_undone() -> None:
    desk = Desk(halt_at=2)
    with pytest.raises(Halted):
        desk.hands().click((5, 5))
    assert len(desk.sent) == 1  # yalnızca imleç gitti


def test_separate_clicks_do_not_become_a_double_click(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_input._user32, "GetDoubleClickTime", lambda: 80)
    hands = Desk().hands()
    began = time.perf_counter()
    hands.click((5, 5), count=2)
    assert time.perf_counter() - began < 0.08
    hands.click((5, 5))
    assert time.perf_counter() - began >= 0.08


def test_scroll() -> None:
    desk = Desk()
    desk.hands().scroll((5, 5), 2)
    assert desk.sent[1:] == [[MouseInput(0x800, wheel=-120)]] * 2
    desk = Desk(halt_at=3)
    with pytest.raises(Halted):
        desk.hands().scroll((5, 5), -9)
    assert desk.sent[1:] == [[MouseInput(0x800, wheel=120)]]


# --- yazma ----------------------------------------------------------------------------------


def typed(desk: Desk) -> str:
    """Gönderilen olaylardan ortaya çıkan metin; her basmanın bırakıldığını da doğrular."""
    units: list[int] = []
    for down, up in itertools.batched(itertools.chain.from_iterable(desk.sent), 2):
        assert isinstance(down, KeyInput)
        assert not down.up
        assert up == KeyInput(down.code, up=True, extended=down.extended, text=down.text)
        units.append(down.code if down.text else {0x0D: 0x0A, 0x09: 0x09}[down.code])
    return b"".join(unit.to_bytes(2, "little") for unit in units).decode("utf-16-le")


@pytest.mark.parametrize(
    "text",
    ["çığ öşü İSTANBUL ĞÜŞIÖÇ", "a", "👍🏽 tamam 𝄞 " * 5, "bir\n\niki\tüç\n", "€ @ # $ { } [ ] \\ | ~ \" '"],
)
def test_types_any_text(text: str) -> None:
    desk = Desk()
    desk.hands().type_text(text)
    assert typed(desk) == text
    assert desk.log == ["denetim", "girdi"] * len(desk.sent)
    assert all(len(events) <= 2 * 2 * 10 for events in desk.sent)


def test_line_endings_are_one_enter() -> None:
    desk = Desk()
    desk.hands().type_text("a\r\nb\rc")
    assert typed(desk) == "a\nb\nc"


def test_halt_while_typing_leaves_the_rest() -> None:
    desk = Desk(halt_at=3)
    with pytest.raises(Halted):
        desk.hands().type_text("0123456789" * 5)
    assert typed(desk) == "0123456789" * 2


@pytest.mark.parametrize(
    ("text", "message"), [("", "boş"), ("a" * 5001, "çok uzun"), ("a\x1b", "denetim"), ("\ud83d", "denetim")]
)
def test_untypable_text_is_refused(text: str, message: str) -> None:
    desk = Desk()
    with pytest.raises(ValueError, match=message):
        desk.hands().type_text(text)
    assert desk.sent == []
    with pytest.raises(ValueError, match=message):
        check_text(text)


def test_checked_text_has_one_kind_of_line_ending() -> None:
    assert check_text("a\r\nb\rc\td" + "e" * 4990) == "a\nb\nc\td" + "e" * 4990


# --- tuşlar ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("ctrl+shift+t", "ctrl shift t"),
        ("Ctrl + C", "ctrl c"),
        ("CTRL+İ", "ctrl i"),
        ("ctrl+ı", "ctrl i"),
        ("enter", "enter"),
        ("GİRİŞ", "enter"),
        ("alt+f4", "alt f4"),
        ("ctrl++", "ctrl +"),
        ("ctrl + +", "ctrl +"),
        ("+", "+"),
        ("ctrl+-", "ctrl -"),
        ("yukarı", "up"),
        ("Aşağı ok", "down"),
        ("sağ", "right"),
        ("sayfa aşağı", "pagedown"),
        ("page_up", "pageup"),
        ("sil", "delete"),
        ("geri", "backspace"),
        ("boşluk", "space"),
        ("sekme", "tab"),
        ("control+escape", "ctrl esc"),
        ("shift+F24", "shift f24"),
        ("altgr+7", "ctrl alt 7"),
        ("ctrl+ctrl+c", "ctrl c"),
        ("win", "win"),
    ],
)
def test_parse_keys(text: str, names: str) -> None:
    assert [key.name for key in parse_keys(text)] == names.split()


@pytest.mark.parametrize(
    ("text", "names"),
    [("Strg+S", "ctrl s"), ("Strg+Umschalt+Esc", "ctrl shift esc"), ("Eingabe", "enter"), ("Pos1", "home"),
     ("Bild ab", "pagedown"), ("Rücktaste", "backspace"), ("Mayús+Supr", "shift delete"),
     ("Maj+Fin", "shift end"),
     ("Entrée", "enter"), ("Échap", "esc"), ("Espaço", "space"), ("Início", "home"), ("Ввод", "enter"),
     ("вверх", "up"), ("Ctrl+回车", "ctrl enter"), ("上", "up"), ("baş", "home")],
)  # fmt: skip
def test_keys_have_the_names_on_the_keyboard(text: str, names: str) -> None:
    assert [key.name for key in parse_keys(text)] == names.split()


def test_down_in_french_is_not_home() -> None:
    """Fransızca "bas" ile Türkçe "baş" aynı yazılır."""
    use("fr")
    assert parse_keys("Bas")[0].name == "down"
    use("tr")
    assert parse_keys("Baş")[0].name == "home"


def test_no_name_belongs_to_two_keys() -> None:
    own = {alias for name, _, _, aliases in desktop_input._NAMED for alias in (name, *aliases)}
    others = [alias for names in words.KEYS.values() for alias in names]
    assert len(others) == len(set(others)) and own.isdisjoint(others)
    assert all(alias == re.sub(r"[\s_-]", "", fold(alias)) for alias in others)


@pytest.mark.parametrize("text", ["", "ctrl+", "ctrl+kopyala", "enterr", "f25", "ctrl++c", "ctrl-c"])
def test_unknown_key_names_the_valid_ones(text: str) -> None:
    with pytest.raises(ValueError, match=r"Geçerli adlar: ctrl, alt, shift, win, enter.*yukarı.*f1-f24"):
        parse_keys(text)


def test_keys_in_a_row_are_not_a_combination() -> None:
    with pytest.raises(ValueError, match="ayrı ayrı"):
        parse_keys("a+b")


def test_punctuation_comes_from_the_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    assert parse_keys("ctrl+,")[-1].name == ","  # testi çalıştıran bilgisayarın düzeninde
    layout = {"?": 0x1DC, "ş": 0xBA, "к": 0x52}
    monkeypatch.setattr(desktop_input._user32, "VkKeyScanExW", lambda character, _: layout.get(character, -1))
    question = [(key.name, key.code) for key in parse_keys("ctrl+?")]
    assert question == [("ctrl", 0x11), ("shift", 0x10), ("?", 0xDC)]
    assert parse_keys("ctrl+Ş")[1].code == 0xBA
    with pytest.raises(ValueError, match="Bilinmeyen tuş: '€'"):
        parse_keys("ctrl+€")
    with pytest.raises(ValueError, match=r"Win\+R"):
        parse_keys("win+к")


def test_i_alone_is_the_key_that_writes_that_letter(monkeypatch: pytest.MonkeyPatch) -> None:
    turkish = {"i": 0xDE, "ı": 0x49}
    monkeypatch.setattr(
        desktop_input._user32, "VkKeyScanExW", lambda character, _: turkish.get(character, -1)
    )
    for text, code in (("i", 0xDE), ("İ", 0xDE), ("ı", 0x49), ("alt+i", 0xDE), ("shift+ı", 0x49)):
        assert parse_keys(text)[-1].code == code, text
    for text in ("ctrl+i", "ctrl+ı", "win+i", "ctrl+shift+İ"):
        assert parse_keys(text)[-1].code == 0x49, text
    monkeypatch.setattr(desktop_input._user32, "VkKeyScanExW", lambda character, _: -1)
    assert [parse_keys(text)[-1].code for text in ("i", "ı", "alt+ı")] == [0x49] * 3


def test_press_releases_in_reverse() -> None:
    desk = Desk()
    desk.hands().press("ctrl+shift+sol")
    ctrl, shift, left = 0x11, 0x10, 0x25
    assert desk.sent == [
        [
            KeyInput(ctrl),
            KeyInput(shift),
            KeyInput(left, extended=True),
            KeyInput(left, up=True, extended=True),
            KeyInput(shift, up=True),
            KeyInput(ctrl, up=True),
        ]
    ]
    assert desk.log == ["denetim", "girdi"]


@pytest.mark.parametrize(
    ("keys", "reason"),
    [
        ("win+r", "uygulama_ac"),
        ("Windows+X", "uygulama_ac"),
        ("win+l", "kilitler"),
        ("ctrl+alt+sil", "kabul etmez"),
        ("alt+ctrl+esc", "acil durdurma"),
        ("altgr+esc", "acil durdurma"),
        ("ctrl+alt+n", "Doti'nin penceresi"),
        ("ctrl+shift+alt+delete", "kabul etmez"),
    ],
)
def test_forbidden_combinations(keys: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        parse_keys(keys)
    desk = Desk()
    with pytest.raises(ValueError, match=reason):
        desk.hands().press(keys)
    assert desk.log == []


# --- kesilme --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("use", "releases"),
    [
        (lambda hands: hands.press("ctrl+c"), [KeyInput(ord("C"), up=True), KeyInput(0x11, up=True)]),
        (lambda hands: hands.click((5, 5)), [MouseInput(0x4)]),
    ],
)
def test_nothing_stays_pressed_after_an_error(use: Callable[[Hands], None], releases: list[Input]) -> None:
    desk = Desk(fail_at=2 if isinstance(releases[0], MouseInput) else 1)
    with pytest.raises(Halted, match="yarıda"):
        use(desk.hands())
    assert desk.sent[-1] == releases


def test_sees_the_keys_the_user_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    down: set[int] = set()
    monkeypatch.setattr(
        desktop_input._user32, "GetAsyncKeyState", lambda code: -0x8000 if code in down else 1
    )
    assert HELD_BY_USER() == ""  # en düşük bit yalnızca "daha önce basıldı" demektir
    down.add(0x5C)
    assert HELD_BY_USER() == "Windows tuşunu"


def test_waits_for_the_users_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    held = iter(["Ctrl tuşunu", "Ctrl tuşunu", ""])
    monkeypatch.setattr(desktop_input, "held_by_user", lambda: next(held))
    desk = Desk()
    desk.hands().type_text("a")
    assert typed(desk) == "a"

    monkeypatch.setattr(desktop_input, "held_by_user", lambda: "Ctrl tuşunu")
    monkeypatch.setattr(desktop_input, "RELEASE_SECONDS", 0.05)
    desk = Desk()
    with pytest.raises(Halted, match="Ctrl tuşunu basılı tutuyor"):
        desk.hands().type_text("a")
    assert desk.sent == []

    desk = Desk(halt_at=1)  # beklerken de durdurulabilir
    with pytest.raises(Halted, match="Durduruldu"):
        desk.hands().press("a")


def test_key_pressed_during_the_check_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    held = ""

    def check() -> None:
        nonlocal held
        held = "" if held else "Ctrl tuşunu"  # ilk denetim sürerken basılır, ikincisinde bırakılır

    sent: list[str] = []
    monkeypatch.setattr(desktop_input, "held_by_user", lambda: held)
    Hands(check, lambda events: sent.append(held)).press("a")
    assert sent == [""]


def test_nudge_does_not_move_the_cursor() -> None:
    desk = Desk()
    desk.hands().nudge()
    assert desk.sent == [[MouseInput(0)]]


# --- Windows'a çevirme ----------------------------------------------------------------------


def test_native_events() -> None:
    assert ctypes.sizeof(desktop_input._Input) == 40
    wheel = desktop_input._native(MouseInput(0x800, wheel=-120))
    assert (wheel.type, wheel.data.mouse.mouseData) == (0, 0xFFFFFF88)
    letter = desktop_input._native(KeyInput(ord("ş"), up=True, text=True)).data.keyboard
    assert (letter.wVk, letter.wScan, letter.dwFlags) == (0, ord("ş"), 0x4 | 0x2)
    arrow = desktop_input._native(KeyInput(0x25, extended=True))
    assert (arrow.type, arrow.data.keyboard.wVk, arrow.data.keyboard.dwFlags) == (1, 0x25, 0x1)
    assert arrow.data.keyboard.wScan == 0x4B


def test_refused_input_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    taken = []

    def take(count: int, events: object, size: int) -> int:
        taken.append((count, size))
        return len(taken) - 1

    monkeypatch.setattr(desktop_input._user32, "SendInput", take)
    with pytest.raises(Halted, match="yönetici olarak"):
        desktop_input.send_input([MouseInput(0)])
    desktop_input.send_input([MouseInput(0)])
    assert taken == [(1, 40), (1, 40)]
