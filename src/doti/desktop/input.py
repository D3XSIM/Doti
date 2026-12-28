"""Fare ve klavye girdisi. Her küçük parçadan hemen önce ``check`` çağrılır; o durdurursa kalan yapılmaz."""

from __future__ import annotations

import contextlib
import ctypes
import re
import time
import unicodedata
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import Literal

from doti.core import words
from doti.core.language import current, later, t
from doti.core.paths import fold
from doti.desktop.types import Box, Halted
from doti.desktop.windows import physical_pixels

MAX_TYPE_CHARS = 5000
CHUNK_CHARS = 10
CHUNK_PAUSE = 0.01
SETTLE_SECONDS = 0.03  # program, imlecin üstüne geldiğini fark etsin
CLICK_PAUSE = 0.05
RELEASE_SECONDS = 1.5  # kullanıcının bastığı tuşu bırakması için beklenen süre

_MOVE, _WHEEL, _VIRTUALDESK, _ABSOLUTE = 0x1, 0x800, 0x4000, 0x8000
_BUTTONS = {"sol": (0x2, 0x4), "sag": (0x8, 0x10)}  # basma, bırakma
_BUTTON_UPS = 0x4 | 0x10
_WHEEL_STEP = 120
_KEY_EXTENDED, _KEY_UP, _KEY_UNICODE = 0x1, 0x2, 0x4
_SM_SWAPBUTTON = 23
_SM_VIRTUAL_SCREEN = (76, 77, 78, 79)  # sol, üst, genişlik, yükseklik


@dataclass(frozen=True, slots=True)
class Key:
    name: str
    code: int  # Windows sanal tuş kodu
    extended: bool = False  # sayı takımındakiyle aynı kodu taşıyan ok, sil, home gibi tuşlar


@dataclass(frozen=True, slots=True)
class KeyInput:
    code: int
    up: bool = False
    extended: bool = False
    text: bool = False  # doğruysa ``code`` tuş değil, yazılacak UTF-16 birimidir


@dataclass(frozen=True, slots=True)
class MouseInput:
    flags: int
    x: int = 0
    y: int = 0
    wheel: int = 0

    @property
    def up(self) -> bool:
        return bool(self.flags & _BUTTON_UPS)


type Input = KeyInput | MouseInput


# --- Windows'a gönderme ---------------------------------------------------------------------


class _Mouse(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _Keyboard(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MouseOrKeyboard(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("keyboard", _Keyboard)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("data", _MouseOrKeyboard)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT
_user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
_user32.MapVirtualKeyW.restype = wintypes.UINT
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int
_user32.GetDoubleClickTime.argtypes = []
_user32.GetDoubleClickTime.restype = wintypes.UINT
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
_user32.GetKeyboardLayout.restype = wintypes.HKL
_user32.VkKeyScanExW.argtypes = [wintypes.WCHAR, wintypes.HKL]
_user32.VkKeyScanExW.restype = ctypes.c_short


def send_input(events: Sequence[Input]) -> None:
    native = (_Input * len(events))(*map(_native, events))
    if _user32.SendInput(len(events), native, ctypes.sizeof(_Input)) != len(events):
        raise Halted(
            t(
                "Windows fare ve klavye girdisini kabul etmedi. Pencere yönetici olarak "
                "çalışıyor olabilir ya da ekran kilitlidir."
            )
        )


def _native(event: Input) -> _Input:
    if isinstance(event, MouseInput):
        mouse = _Mouse(event.x, event.y, event.wheel & 0xFFFFFFFF, event.flags)
        return _Input(0, _MouseOrKeyboard(mouse=mouse))
    flags = _KEY_UP * event.up | _KEY_EXTENDED * event.extended | _KEY_UNICODE * event.text
    if event.text:
        keyboard = _Keyboard(0, event.code, flags)
    else:
        # Bazı programlar (ör. VS Code) kısayolu sanal koda değil, tuşun klavyedeki yerine bakarak tanır.
        keyboard = _Keyboard(event.code, _user32.MapVirtualKeyW(event.code, 0), flags)
    return _Input(1, _MouseOrKeyboard(keyboard=keyboard))


def absolute(point: tuple[int, int], screen: Box) -> tuple[int, int]:
    """Pikselin ``SendInput``daki 0-65535 ölçeğindeki yeri. ``screen`` bütün ekranları saran kutudur."""
    if not screen.contains(point):
        raise ValueError(t("Nokta ekranın dışında: {point}", point=point))
    # Pikselin kenarı değil ortası: Windows geri çevirirken nasıl yuvarlarsa yuvarlasın aynı piksel çıkar.
    return (
        (2 * (point[0] - screen.left) + 1) * 65536 // (2 * screen.width),
        (2 * (point[1] - screen.top) + 1) * 65536 // (2 * screen.height),
    )


def _virtual_screen() -> Box:
    left, top, width, height = map(_user32.GetSystemMetrics, _SM_VIRTUAL_SCREEN)
    return Box(left, top, left + width, top + height)


# --- tuş adları -----------------------------------------------------------------------------

_MODIFIERS = {"ctrl", "alt", "shift", "win"}
# Ad, kod, "extended" mı, öbür adları (``fold`` edilmiş, boşluksuz).
_NAMED = (
    ("ctrl", 0x11, False, ("control", "ctl", "kontrol", "denetim")),
    ("alt", 0x12, False, ()),
    ("shift", 0x10, False, ("ustkarakter",)),
    ("win", 0x5B, True, ("windows", "super", "meta", "cmd", "command", "baslat")),
    ("enter", 0x0D, False, ("return", "giris", "gir")),
    ("tab", 0x09, False, ("sekme",)),
    ("esc", 0x1B, False, ("escape", "kacis", "cikis")),
    ("space", 0x20, False, ("spacebar", "bosluk")),
    ("backspace", 0x08, False, ("back", "bksp", "geri", "gerisil")),
    ("delete", 0x2E, True, ("del", "sil")),
    ("insert", 0x2D, True, ("ins", "ekle")),
    ("home", 0x24, True, ("bas",)),
    ("end", 0x23, True, ("son",)),
    ("pageup", 0x21, True, ("pgup", "sayfayukari")),
    ("pagedown", 0x22, True, ("pgdn", "pgdown", "sayfaasagi")),
    ("up", 0x26, True, ("yukari", "yukariok", "uparrow", "arrowup")),
    ("down", 0x28, True, ("asagi", "asagiok", "downarrow", "arrowdown")),
    ("left", 0x25, True, ("sol", "solok", "leftarrow", "arrowleft")),
    ("right", 0x27, True, ("sag", "sagok", "rightarrow", "arrowright")),
    ("menu", 0x5D, True, ("apps", "contextmenu")),
    *((f"f{number}", 0x6F + number, False, ()) for number in range(1, 25)),
)
_KEYS = {
    alias: Key(name, code, extended)
    for name, code, extended, aliases in _NAMED
    for alias in (name, *aliases, *words.KEYS.get(name, ()))
}
_VALID_NAMES = later(
    "ctrl, alt, shift, win, enter, tab, esc, boşluk, geri, sil, insert, yukarı, aşağı, sol, sağ, "
    "home, end, pageup, pagedown, menu, f1-f24, harfler ve rakamlar"
)
# Ada değil koda bakılır: başka bir alfabenin harfi de aynı tuş olabilir (Rusça düzende "к", R tuşudur).
_FORBIDDEN = (
    ({0x5B, ord("R")}, later("Win+R kullanılamaz. Programı uygulama_ac ile aç.")),
    ({0x5B, ord("X")}, later("Win+X kullanılamaz. Programı uygulama_ac ile aç.")),
    ({0x5B, ord("L")}, later("Win+L kullanılamaz: ekranı kilitler.")),
    ({0x11, 0x12, 0x2E}, later("Ctrl+Alt+Delete kullanılamaz: Windows bunu programlardan kabul etmez.")),
    ({0x11, 0x12, 0x1B}, later("Ctrl+Alt+Esc kullanılamaz: kullanıcının acil durdurma kısayolu.")),
    ({0x11, 0x12, ord("N")}, later("Ctrl+Alt+N kullanılamaz: Doti'nin penceresini gizler.")),
)


def parse_keys(text: str) -> tuple[Key, ...]:
    """``ctrl+shift+t``, ``enter``, ``alt+f4``, ``ctrl++``, ``yukarı``. Basılma sırasıyla döner.

    Bilinmeyen tuşta ve yasak birleşimde nedeni söyleyen ``ValueError`` atar.
    """
    written = re.sub(r"\s*\+\s*", "+", unicodedata.normalize("NFC", text).strip())
    if written == "+" or written.endswith("++"):
        parts = [*written[:-2].split("+"), "+"] if len(written) > 2 else ["+"]
    else:
        parts = written.split("+")
    combo = [key for part in parts for key in _find_key(part.strip())]
    last = parts[-1].strip()
    if last in ("i", "İ", "I", "ı") and not {"ctrl", "win"} & {key.name for key in combo}:
        # Kısayolda ikisi de I tuşudur; harf olarak Türkçe klavyede ayrı tuşlardır.
        combo[-1:] = _layout_key("ı" if last == "ı" else "i") or combo[-1:]
    if any(key.name not in _MODIFIERS for key in combo[:-1]):
        raise ValueError(
            t(
                "Geçersiz birleşim: '{text}'. Son tuştan önce yalnızca ctrl, alt, shift ve win "
                "yazılabilir. Art arda basılacak tuşları ayrı ayrı gönder. Örnek: ctrl+shift+t",
                text=text,
            )
        )
    codes = {key.code for key in combo}
    for forbidden, reason in _FORBIDDEN:
        if forbidden <= codes:
            raise ValueError(t(reason))
    return tuple(dict.fromkeys(combo))


def _find_key(name: str) -> tuple[Key, ...]:
    if name in ("ı", "İ"):
        name = "i"
    if re.fullmatch(r"[A-Za-z0-9]", name):
        return (Key(name.lower(), ord(name.upper())),)
    if name in ("+", "-"):
        # Sayı takımındaki tuşlar: düzene göre değişmez ve yakınlaştırma kısayolunda her programda çalışır.
        return (Key(name, 0x6B if name == "+" else 0x6D),)
    if len(name) == 1 and (keys := _layout_key(name.lower())):
        return keys
    alias = re.sub(r"[\s_-]", "", fold(name))
    if alias == "altgr":
        return _KEYS["ctrl"], _KEYS["alt"]
    if alias == "bas" and current() == "fr":
        return (_KEYS["down"],)  # Türkçe "baş" ile aynı yazılır, orada aşağı ok demektir
    if alias in _KEYS:
        return (_KEYS[alias],)
    raise ValueError(
        t(
            "Bilinmeyen tuş: '{name}'. Geçerli adlar: {valid_names}. Örnek: ctrl+shift+t",
            name=name,
            valid_names=t(_VALID_NAMES),
        )
    )


def _layout_key(character: str) -> tuple[Key, ...]:
    """Noktalama işareti ve Türkçe harf, öndeki pencerenin klavye düzeninde hangi tuşsa o; yoksa boş."""
    thread = _user32.GetWindowThreadProcessId(_user32.GetForegroundWindow(), None)
    found = _user32.VkKeyScanExW(character, _user32.GetKeyboardLayout(thread))
    if found == -1:
        return ()
    held = [_KEYS[name] for bit, name in ((2, "ctrl"), (4, "alt"), (1, "shift")) if found >> 8 & bit]
    return (*held, Key(character, found & 0xFF))


def check_text(text: str) -> str:
    """``type_text``in yazacağı metin: satır sonları tek biçimde. Yazılamayacak metinde ``ValueError``."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        raise ValueError(t("Yazılacak metin boş."))
    if len(text) > MAX_TYPE_CHARS:
        raise ValueError(
            t(
                "Metin çok uzun: {count} karakter, en çok {max_type_chars} olabilir.",
                count=len(text),
                max_type_chars=MAX_TYPE_CHARS,
            )
        )
    if any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\t" for c in text):
        raise ValueError(t("Metinde yazılamayan bir denetim karakteri var."))
    return text


def _tap(*keys: Key) -> list[Input]:
    downs = [KeyInput(key.code, extended=key.extended) for key in keys]
    ups = [KeyInput(key.code, up=True, extended=key.extended) for key in reversed(keys)]
    return [*downs, *ups]


def _characters(text: str) -> list[Input]:
    units = memoryview(text.encode("utf-16-le")).cast("H")  # emoji iki birimdir
    return [KeyInput(unit, up=up, text=True) for unit in units for up in (False, True)]


# --- kullanma -------------------------------------------------------------------------------

_HOLDABLE = {
    **{0x11: later("Ctrl tuşunu"), 0x12: later("Alt tuşunu"), 0x10: later("Shift tuşunu")},
    **{
        0x5B: later("Windows tuşunu"),
        0x5C: later("Windows tuşunu"),
        0x01: later("fare düğmesini"),
        0x02: later("fare düğmesini"),
    },
}


def held_by_user() -> str:
    """Basılı tutulan ve girdinin anlamını değiştirecek tuş; yoksa boş metin."""
    return next((t(name) for code, name in _HOLDABLE.items() if _user32.GetAsyncKeyState(code) & 0x8000), "")


class Hands:
    """``moved``, imleç bir noktaya götürülünce o noktayla çağrılır (ör. ``UserWatch.moved_to``)."""

    def __init__(
        self,
        check: Callable[[], None],
        send: Callable[[Sequence[Input]], None] = send_input,
        moved: Callable[[tuple[int, int]], None] = lambda point: None,
    ) -> None:
        self._check = check
        self._send = send
        self._moved = moved
        self._clicked_at = float("-inf")

    @physical_pixels()
    def click(self, point: tuple[int, int], button: Literal["sol", "sag"] = "sol", count: int = 1) -> None:
        if not 1 <= count <= 3:
            raise ValueError(t("Tıklama sayısı 1, 2 ya da 3 olabilir."))
        if _user32.GetSystemMetrics(_SM_SWAPBUTTON):  # solak kullanıcı düğmelerin yerini değiştirmiş
            button = "sag" if button == "sol" else "sol"
        down, up = _BUTTONS[button]
        # Windows art arda iki ayrı tıklamayı çift tıklama saymasın.
        apart = _user32.GetDoubleClickTime() / 1000 + CLICK_PAUSE
        time.sleep(max(0.0, self._clicked_at + apart - time.perf_counter()))
        place = self._move(point)
        for number in range(count):
            if number:
                time.sleep(CLICK_PAUSE)
            # Yeri de taşır: kullanıcı fareyi tam o anda oynatsa bile başka bir yere basılmaz.
            self._act([place, MouseInput(down), MouseInput(up)])
            self._clicked_at = time.perf_counter()

    @physical_pixels()
    def scroll(self, point: tuple[int, int], notches: int) -> None:
        """Artı sayı aşağı, eksi sayı yukarı kaydırır."""
        self._move(point)
        step = -_WHEEL_STEP if notches > 0 else _WHEEL_STEP
        for _ in range(abs(notches)):
            self._act([MouseInput(_WHEEL, wheel=step)])
            time.sleep(CHUNK_PAUSE)

    def type_text(self, text: str) -> None:
        """Metni odaktaki alana yazar; klavye düzeninden etkilenmez. Satır sonu Enter, sekme Tab olur."""
        text = check_text(text)
        special = {"\n": _tap(_KEYS["enter"]), "\t": _tap(_KEYS["tab"])}
        for piece in re.findall(rf"[\n\t]|[^\n\t]{{1,{CHUNK_CHARS}}}", text):
            self._act(special.get(piece) or _characters(piece))
            time.sleep(CHUNK_PAUSE)

    def press(self, keys: str) -> None:
        self._act(_tap(*parse_keys(keys)))

    def nudge(self) -> None:
        """İmleci oynatmayan boş bir fare girdisi.

        Windows, pencere öne getirme iznini son girdiyi üreten programa verir. ``windows.activate`` başarısız
        olursa bundan sonra yeniden denenir.
        """
        self._act([MouseInput(0)])

    def _move(self, point: tuple[int, int]) -> MouseInput:
        place = MouseInput(_MOVE | _ABSOLUTE | _VIRTUALDESK, *absolute(point, _virtual_screen()))
        self._act([place])
        self._moved(point)
        time.sleep(SETTLE_SECONDS)
        return place

    def _act(self, events: list[Input]) -> None:
        """Basma ve bırakma tek seferde gider: arada ne kullanıcının tuşu ne de bir kesinti girebilir."""
        self._check_until_released()
        try:
            self._send(events)
        except BaseException:
            # Windows yalnızca baştaki basmaları almış olabilir.
            if releases := [event for event in events if event.up]:
                with contextlib.suppress(Exception):
                    self._send(releases)
            raise

    def _check_until_released(self) -> None:
        """Tuşlara denetimden sonra bakılır: o sürerken basılan bir Ctrl gönderilenin anlamını değiştirir."""
        until = time.monotonic() + RELEASE_SECONDS
        self._check()
        while held := held_by_user():
            if time.monotonic() >= until:
                raise Halted(t("Kullanıcı {held} basılı tutuyor, bu yüzden girdi gönderilmedi.", held=held))
            time.sleep(0.02)
            self._check()  # basılı tutulan, acil durdurma kısayolu olabilir
