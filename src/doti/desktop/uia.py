"""Windows UI Automation: penceredeki öğeleri okur ve onlara kendi yöntemleriyle basar, yazar.

Her çağrı kendi iş parçacığında yürür ve süresi sınırlıdır: yanıt vermeyen bir program çağıranı kilitleyemez,
çağıranın COM kipi de değişmez.
"""

from __future__ import annotations

import contextlib
import ctypes
import itertools
import math
import os
import re
import sys
import threading
import time
from _ctypes import COMError
from collections import Counter
from collections.abc import Callable, Hashable, Iterator
from concurrent.futures import Future
from ctypes import wintypes
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

from doti.core.language import t
from doti.core.paths import fold
from doti.desktop.types import Box, Element, Role

READ_SECONDS = 3.0
CALL_SECONDS = 3.0
PRESS_SECONDS = 1.0
SETUP_SECONDS = 30.0  # comtypes, Windows'un tür kitaplığını ilk kullanımda Python'a çevirir
SETTLE_SECONDS = 0.5  # programın yazılan değeri, odağı, kaydırmayı işlemesi için
MAX_VALUE = 20_000
MAX_DOCUMENTS = 3  # tek okumada metni ayrıca istenen belge sayısı
MAX_KNOWN = 5_000


@dataclass(frozen=True, slots=True)
class Reading:
    elements: list[Element]  # ağaç sırasında
    complete: bool  # yanlışsa sınır ya da süre dolduğu için eksik


# --- okunan ağacı ayıklama ------------------------------------------------------------------

# UIA_*ControlTypeId
_COMBO, _GROUP, _HEADER, _LIST, _ROW = 50003, 50026, 50034, 50008, 50007
_MENU, _MENU_ITEM = 50009, 50011
_PROGRESS, _SLIDER, _TREE, _WINDOW = 50012, 50015, 50023, 50032
_ROLES = {
    50000: Role.BUTTON,
    50002: Role.CHECK,
    _COMBO: Role.COMBO,
    50004: Role.EDIT,
    50005: Role.LINK,
    50006: Role.IMAGE,
    _ROW: Role.ITEM,
    _MENU_ITEM: Role.MENU,
    50013: Role.RADIO,
    _SLIDER: Role.SLIDER,
    50019: Role.TAB,
    50020: Role.TEXT,
    50022: Role.TEXT,  # araç ipucu
    50024: Role.TREE,
    50029: Role.ITEM,  # tablo satırı
    50030: Role.DOCUMENT,
    50031: Role.BUTTON,  # bölünmüş düğme
    50035: Role.BUTTON,  # sütun başlığı
}
_IGNORED = {50014, 50027, 50037, 50038}  # kaydırma çubuğu, tutamaç, başlık çubuğu, ayraç; içindekilerle
_CLIPPING = {_LIST, _TREE, 50028, 50036}  # taşan satırları göstermeyen kapsayıcılar
_COMBO_PARTS = {50000, 50004, 50007, _LIST, 50016, 50020}

_FIELDS = {Role.EDIT, Role.COMBO, Role.SLIDER, Role.DOCUMENT}
_ROWS = {Role.ITEM, Role.TREE, Role.MENU, Role.TAB}
_LABELS = {Role.TEXT, Role.IMAGE}
# Sekmenin ve ağaç dalının içindekiler onun etiketi değil içeriğidir.
_LABELLED = {Role.BUTTON, Role.LINK, Role.CHECK, Role.RADIO, Role.ITEM, Role.MENU}
_PLAIN = {Role.BUTTON, Role.LINK, Role.CHECK, Role.RADIO, Role.TEXT, Role.IMAGE}


@dataclass(frozen=True, slots=True)
class Node:
    element: Element
    kind: int  # UIA_*ControlTypeId
    parent: int  # listedeki sırası; pencerenin kendisinde -1
    actionable: bool = False  # basma, seçme, açma ya da yazma yöntemi var
    clips: bool = False  # içindekilerin taşanı görünmez


def tidy(nodes: list[Node], limit: int) -> Reading:
    """İlki pencerenin kendisi olan ağaçtan işe yarayanlar; sığmazsa önce ekranda görünenler kalır."""
    plain = [_plain(node.element.name) for node in nodes]
    inner: list[set[str]] = [set() for _ in nodes]  # içindeki basılabilir öğelerin adları
    for index, node in enumerate(nodes):
        if node.actionable and plain[index]:
            for above in _ancestors(nodes, index):
                inner[above].add(plain[index])

    kept: dict[int, Element] = {}
    places: dict[tuple[str, Box], int] = {}
    for index, node in enumerate(nodes):
        if not index or not _is_useful(nodes, node) or _is_repeated(nodes, plain, inner, index):
            continue
        element = node.element
        if not element.box.is_empty:
            place = plain[index], element.box
            twin = places.get(place)
            if twin is not None and (nodes[twin].actionable or not node.actionable):
                continue
            if twin is not None:
                del kept[twin]
            places[place] = index
        last = next(reversed(kept), None)
        is_label = last is not None and kept[last].role is Role.TEXT and plain[last] == plain[index]
        if is_label and element.role in _FIELDS:  # alanın hemen önündeki etiketi
            del kept[last]
        kept[index] = element

    order = sorted(kept, key=lambda index: not kept[index].visible)[:limit]
    return Reading([kept[index] for index in sorted(order)], len(kept) <= limit)


def _is_useful(nodes: list[Node], node: Node) -> bool:
    element, parent = node.element, nodes[node.parent]
    if node.kind == _HEADER:  # sütun başlıklarının kapsayıcısı
        return False
    if parent.kind == _COMBO:
        if element.role in (Role.BUTTON, Role.TEXT):  # listeyi açan ok ve seçili değerin kendisi
            return False
        if element.role is Role.EDIT and element.value == parent.element.value:
            return False
    if _is_cell(node, parent):
        return False
    if node.actionable or element.role in _FIELDS:
        return True
    if element.role in _LABELS or element.role in _ROWS or node.kind in (_GROUP, _PROGRESS):
        return bool(element.name)
    return element.role is not Role.OTHER


def _is_cell(node: Node, row: Node) -> bool:
    """Dosya listesindeki satırın sütunu. Ad sütunu yazılabilir ama oraya yazmak dosyanın adını değiştirir."""
    cell = node.element
    if cell.role is not Role.EDIT or row.element.role is not Role.ITEM or cell.focused:
        return False  # odaktaki, açılmış ad değiştirme kutusudur
    return not node.actionable or (cell.value != "" and cell.value == row.element.name)


def _is_repeated(nodes: list[Node], plain: list[str], inner: list[set[str]], index: int) -> bool:
    """Adı, içindeki ya da üstündeki öğede zaten geçiyor (düğmenin içindeki etiketi gibi)."""
    node, name = nodes[index], plain[index]
    if not name or node.element.value:
        return False
    if name in inner[index] and (not node.actionable or node.element.role is Role.OTHER):
        return True
    if node.actionable or node.element.role not in _LABELS:
        return False
    words = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")
    for above in _ancestors(nodes, index):
        role = nodes[above].element.role
        # Salt okunur tablonun hücresi listeye girmez; içindeki yazı da atılırsa içerik hiç görünmez.
        if name == plain[above] and _is_useful(nodes, nodes[above]):
            return True
        if role in _LABELLED and words.search(plain[above]):
            return True
        if role is Role.EDIT and name in _plain(nodes[above].element.value):
            return True
    return False


def pressed_at(nodes: list[Node], point: tuple[int, int]) -> int | None:
    """Noktadaki en içteki öğeden pencereye doğru dizilenlerden hangisi tıklamayı alır."""
    for index, node in enumerate(nodes):
        if node.kind == _WINDOW:
            break
        if index + 1 < len(nodes):
            above = nodes[index + 1]
            if above.kind in (_COMBO, _SLIDER) and node.element.role is not Role.ITEM:
                continue  # açılır listenin yazı alanı ve oku, kaydırıcının parçaları
            if _is_cell(node, above):
                continue
        if _takes_clicks(node) and node.element.box.contains(point):
            return index
    is_label = nodes and nodes[0].element.role in _LABELS and nodes[0].element.name
    return 0 if is_label else None


def _takes_clicks(node: Node) -> bool:
    return node.actionable or node.element.role in _FIELDS or node.element.role in _ROWS


def _ancestors(nodes: list[Node], index: int) -> Iterator[int]:
    """İçten dışa; pencerenin kendisi hariç."""
    while (index := nodes[index].parent) > 0:
        yield index


def _plain(name: str) -> str:
    """Karşılaştırma için: kısayol işaretleri ve sondaki iki nokta, yıldız olmadan."""
    return name.replace("_", "").replace("&", "").rstrip(" :*").casefold()


# Simge yazı tiplerinin harfleri ve görünmeyen yön işaretleri; modele bir şey anlatmaz.
_INVISIBLE = re.compile("[\ue000-\uf8ff\u200b-\u200f\u202a-\u202e\ufeff]")


def _clean(name: str | None) -> str:
    return " ".join(_INVISIBLE.sub("", name or "").split())


def _lines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


# --- Windows iletileri ----------------------------------------------------------------------

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_ole32 = ctypes.OleDLL("ole32")
_ole32.CoIncrementMTAUsage.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
_user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
_user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
for _name in ("IsWindow", "IsWindowEnabled", "IsWindowVisible", "GetDlgCtrlID"):
    getattr(_user32, _name).argtypes = [wintypes.HWND]
_user32.GetParent.argtypes = [wintypes.HWND]
_user32.GetParent.restype = wintypes.HWND
_user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetAncestor.restype = wintypes.HWND
_user32.IsChild.argtypes = [wintypes.HWND, wintypes.HWND]
_user32.GetDesktopWindow.restype = wintypes.HWND
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_user32.MapWindowPoints.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.POINTER(wintypes.RECT),
    wintypes.UINT,
]
_user32.PhysicalToLogicalPointForPerMonitorDPI.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_user32.GetWindowDpiAwarenessContext.argtypes = [wintypes.HWND]
_user32.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
_user32.WindowFromPoint.argtypes = [wintypes.POINT]
_user32.WindowFromPoint.restype = wintypes.HWND
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
_user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
_user32.FindWindowExW.restype = wintypes.HWND
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.SendMessageTimeoutW.argtypes = [
    *(wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM),
    *(wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)),
]

_PER_MONITOR_V2 = -4
_GWL_STYLE, _ES_MULTILINE, _WS_CAPTION = -16, 0x4, 0xC00000
_GA_ROOT, _EM_GETSEL = 2, 0xB0
_WM_NULL, _WM_COMMAND, _WM_LBUTTONDOWN, _WM_LBUTTONUP, _MK_LBUTTON = 0x0, 0x111, 0x201, 0x202, 0x1
_BM_CLICK, _CB_SHOWDROPDOWN, _CB_GETDROPPEDSTATE, _LB_SETTOPINDEX = 0xF5, 0x14F, 0x157, 0x197
_CBN_SELCHANGE, _EN_CHANGE, _CBS_DROPDOWNLIST = 1, 0x300, 0x3
_CB_GETCOUNT, _CB_GETLBTEXT, _CB_GETLBTEXTLEN = 0x146, 0x148, 0x149
_MAX_OPTIONS, _MAX_OPTION = 2000, 1000  # açılır listede en çok seçenek ve bir seçeneğin en uzun adı
_SMTO_ABORTIFHUNG = 0x2

# Windows'un kendi aracılığıyla görünen eski denetimler. Bunlarda UI Automation'ın seçmesi programa haber
# vermez (seçili görünür ama program bilmez), basması ise açılan kutu kapanana kadar o programın bütün
# okumalarını kilitler. Bırakılan tıklama iletisinde ikisi de olmaz.
_CLICKED_BY_MESSAGE = re.compile(
    r"listbox|combolbox|systabcontrol32|toolbarwindow32|sysheader32|^windowsforms\d+\.window", re.IGNORECASE
)
# Bunların öğelerinde Windows'un "aç" yöntemi gerçek fareyi kendisi oynatır.
_OPENED_BY_MOUSE = re.compile(r"listbox|syslistview32|systreeview32", re.IGNORECASE)


def _class_name(window: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(window, buffer, len(buffer))
    return buffer.value


def _window_box(window: int) -> Box:
    rect = wintypes.RECT()
    _user32.GetWindowRect(window, ctypes.byref(rect))
    return _box(rect)


def _box(rect: Any) -> Box:
    return Box(rect.left, rect.top, rect.right, rect.bottom)


def _send(window: int, message: int, first: int = 0, second: int = 0) -> int:
    """Yanıtı en çok ~1 saniye beklenen ileti; yanıt gelmezse 0."""
    result = ctypes.c_size_t()
    _user32.SendMessageTimeoutW(
        window, message, first, second, _SMTO_ABORTIFHUNG, int(PRESS_SECONDS * 1000), ctypes.byref(result)
    )
    return result.value


def _post(window: int, *messages: tuple[int, int, int]) -> bool:
    """İletileri bırakır, programın onları işlemesini ya da açtığı kutuyu göstermesini bekler."""
    if not all([_user32.PostMessageW(window, *message) for message in messages]):
        return False
    time.sleep(0.05)  # gönderilen ileti bırakılandan önce işlenir; programa ötekini alacak zaman tanınır
    _send(window, _WM_NULL)
    return True


def _click_message(host: int, box: Box, *, menu: bool = False) -> bool:
    """Fareyi oynatmadan, öğenin görünen bölümünün ortasına tıklama iletisi bırakır.

    Kutunun pencereden taşan yerinde başka bir denetim durabilir; oraya hiç basılmaz.
    """
    shown = box.clip(_client_box(host))
    # Açılmış menünün satırı menü çubuğuna bir piksel binebilir; yeri yine de kendi penceresidir.
    if (shown.is_empty or (menu and not shown.contains(box.center))) and (
        over := _opened_at(box.center, host)
    ):
        host, shown = over, box.clip(_client_box(over))
    inside = None if shown.is_empty else _to_client(host, shown.center)
    if inside is None:
        return False
    place = (inside.y & 0xFFFF) << 16 | inside.x & 0xFFFF
    return _post(host, (_WM_LBUTTONDOWN, _MK_LBUTTON, place), (_WM_LBUTTONUP, 0, place))


def _opened_at(point: tuple[int, int], host: int) -> int:
    """Noktadaki pencere, ``host``un programının ayrı bir pencerede açtığı menü ya da listeyse o; yoksa 0."""
    over = _user32.WindowFromPoint(wintypes.POINT(*point))
    if not over or _thread_of(over) != _thread_of(host) or _root(over) == _root(host):
        return 0
    return 0 if _user32.GetWindowLongW(_root(over), _GWL_STYLE) & _WS_CAPTION else over


def _root(window: int) -> int:
    return _user32.GetAncestor(window, _GA_ROOT) or 0


def _client_box(window: int) -> Box:
    """Pencerenin içinin (çerçevesi ve kaydırma çubukları hariç) ekrandaki yeri.

    Yüksek DPI'ı bilmeyen programın ölçüsü ekranınkinden küçüktür; oran iki ölçüdeki genişlikten çıkar.
    """
    outer, client = _window_box(window), wintypes.RECT()
    before = _user32.SetThreadDpiAwarenessContext(_user32.GetWindowDpiAwarenessContext(window))
    try:
        own = _window_box(window)
        _user32.GetClientRect(window, ctypes.byref(client))
        _user32.MapWindowPoints(window, None, ctypes.byref(client), 2)
    finally:
        _user32.SetThreadDpiAwarenessContext(before)
    scale = outer.width / own.width if own.width else 1
    return Box(
        outer.left + round((client.left - own.left) * scale),
        outer.top + round((client.top - own.top) * scale),
        outer.left + round((client.right - own.left) * scale),
        outer.top + round((client.bottom - own.top) * scale),
    )


def _to_client(window: int, point: tuple[int, int]) -> wintypes.POINT | None:
    """Ekrandaki noktanın pencerenin içindeki yeri; içinde değilse ``None``.

    Yüksek DPI'ı bilmeyen program kendi pencerelerini ölçeklenmemiş sayar; yer onun ölçüsüyle verilir.
    """
    local, client = wintypes.POINT(*point), wintypes.RECT()
    before = _user32.SetThreadDpiAwarenessContext(_user32.GetWindowDpiAwarenessContext(window))
    try:
        _user32.PhysicalToLogicalPointForPerMonitorDPI(window, ctypes.byref(local))
        _user32.ScreenToClient(window, ctypes.byref(local))
        _user32.GetClientRect(window, ctypes.byref(client))
    finally:
        _user32.SetThreadDpiAwarenessContext(before)
    return local if _box(client).contains((local.x, local.y)) else None


def _notify_parent(control: int, code: int) -> None:
    """Değeri dışarıdan değişen eski denetimin göndermediği haber: program değişikliği bununla öğrenir."""
    first = code << 16 | _user32.GetDlgCtrlID(control) & 0xFFFF
    _post(_user32.GetParent(control), (_WM_COMMAND, first, control))


def _thread_of(window: int) -> int:
    return _user32.GetWindowThreadProcessId(window, None)


def _has_open_list(window: int) -> bool:
    """Bu programda açık bir eski tip açılır liste var mı."""
    found = None
    while found := _user32.FindWindowExW(None, found, "ComboLBox", None):
        if _user32.IsWindowVisible(found) and _thread_of(found) == _thread_of(window):
            return True
    return False


# --- UI Automation --------------------------------------------------------------------------

_EXPANDED, _LEAF = 1, 3
_NO_AMOUNT, _PAGE_BACK, _PAGE_ON = 2, 0, 3  # ScrollAmount
# İşlem sırasında gelirse iş yapılmıştır: süre doldu (kutu açıldı) ya da öğe, programıyla birlikte gitti.
_DONE_ANYWAY = {
    error - (1 << 32)
    for error in (0x80131505, 0x80040201, 0x80010007, 0x80010012, 0x80010108, 0x800706BA, 0x800706BE)
}
_PRESS_WITH = {
    Role.CHECK: ("Toggle", "Invoke"),
    Role.RADIO: ("SelectionItem", "Invoke"),
    # Satırların varsayılan işlemi çift tıklamadır, o yüzden listede yok.
    Role.ITEM: ("SelectionItem", "Invoke"),
    Role.TREE: ("SelectionItem", "Invoke"),
    Role.TAB: ("SelectionItem", "Invoke"),
    Role.COMBO: ("ExpandCollapse",),
    Role.MENU: ("ExpandCollapse", "Toggle", "Invoke", "LegacyIAccessible"),
}
_PRESS_OTHERS = ("Invoke", "Toggle", "ExpandCollapse", "SelectionItem", "LegacyIAccessible")

_PROPERTIES = (
    *("Name", "ControlType", "BoundingRectangle", "IsEnabled", "IsOffscreen", "IsPassword"),
    *("HasKeyboardFocus", "HelpText", "NativeWindowHandle", "IsInvokePatternAvailable"),
    *("IsTogglePatternAvailable", "IsSelectionItemPatternAvailable", "IsValuePatternAvailable"),
    *("IsRangeValuePatternAvailable", "IsScrollPatternAvailable", "ToggleToggleState"),
    *("SelectionItemIsSelected", "ExpandCollapseExpandCollapseState", "ValueValue", "ValueIsReadOnly"),
    *("RangeValueValue", "AccessKey"),
)
# Yavaştır ve yalnızca adı boş öğelerde gerekir; onlar için ayrıca sorulur.
_OTHER_NAMES = ("LegacyIAccessibleName", "LegacyIAccessibleHelp", "LegacyIAccessibleDescription")


@dataclass(frozen=True, slots=True)
class _Client:
    api: Any  # comtypes'ın UI Automation için ürettiği modül
    root: Any  # IUIAutomation2
    alone: Any  # öğenin yalnızca kendi özelliklerini getiren istek
    whole: Any  # bütün alt ağacı tek seferde getiren istek
    names: Any  # adı boş öğenin eski tip adları


def _connect() -> _Client:
    # Çok iş parçacıklı COM bölmesi açık kaldıkça hiçbir iş parçacığının COM'u ayrıca başlatması gerekmez.
    _ole32.CoIncrementMTAUsage(ctypes.byref(ctypes.c_void_p()))
    sys.coinit_flags = 0  # comtypes içe aktarılırken bu iş parçacığını tek parçacıklı bölmeye sokmasın
    import comtypes.client

    # Tam yol: yalın ad önce çalışma klasöründe aranırdı.
    library = str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "UIAutomationCore.dll"))
    try:
        api = comtypes.client.GetModule(library)
    except OSError:  # kurulu uygulamanın klasörüne yazılamıyor: modül bellekte üretilir
        comtypes.client.gen_dir = None
        api = comtypes.client.GetModule(library)
    root = comtypes.client.CreateObject(api.CUIAutomation8, interface=api.IUIAutomation2)
    # Açık kalsa her basma önce odağı ister; pencere önde değilse bu, işlemden önce 2 saniye bekletir.
    root.AutoSetFocus = False
    root.ConnectionTimeout = 2000
    root.TransactionTimeout = 2500
    requests = []
    for scope, names in (
        (api.TreeScope_Element, _PROPERTIES),
        (api.TreeScope_Subtree, _PROPERTIES),
        (api.TreeScope_Element, _OTHER_NAMES),
    ):
        request = root.CreateCacheRequest()
        for name in names:
            request.AddProperty(getattr(api, f"UIA_{name}PropertyId"))
        request.TreeScope = scope
        request.TreeFilter = root.ControlViewCondition
        requests.append(request)
    return _Client(api, root, *requests)


def _in_thread[T](work: Callable[[], T], seconds: float) -> T:
    """``work``ü ayrı bir iş parçacığında yürütür; süre dolarsa onu bırakıp ``TimeoutError`` atar."""
    future: Future[T] = Future()

    def run() -> None:
        _user32.SetThreadDpiAwarenessContext(_PER_MONITOR_V2)
        try:
            future.set_result(work())
        except COMError as error:
            # İzdeki değişkenler COM nesneleri tutar; onlar çağıranın iş parçacığında bırakılmasın.
            future.set_exception(error.with_traceback(None))
        except BaseException as error:
            future.set_exception(error)

    threading.Thread(target=run, name="doti-uia", daemon=True).start()
    return future.result(seconds)


def _until(ready: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + SETTLE_SECONDS
    while not (done := ready()) and time.monotonic() < deadline:
        time.sleep(0.03)
    return done


class Automation:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connected: _Client | None = None
        # Anahtar -> (COM öğesi, ayrı pencerede açılan listede mi). En eski anahtar başta.
        self._known: dict[Hashable, tuple[Any, bool]] = {}
        self._large: set[int] = set()  # toplu okuması yetişmeyen pencereler

    # --- okuma ---

    def read(self, window: int, *, limit: int = 600) -> Reading:
        """Penceredeki işe yarar öğeler; pencerenin kendisi listede yoktur."""
        client = self._client()
        deadline = time.monotonic() + READ_SECONDS
        # Toplu istek hızlıdır ama yetişmezse eli boş döner; öyle bir pencere sonraki okumalarda öğe öğe
        # gezilir ve yetişen kadarı verilir. Eski tip açılır liste açıkken Windows, listenin kardeşi olarak
        # masaüstündeki bütün pencereleri (bu pencereyi de) gösterir; o sonsuz ağaç da öğe öğe gezilir.
        bulk = window not in self._large and not _has_open_list(window)
        for stepwise in (False, True) if bulk else (True,):
            left = deadline - time.monotonic()
            if left < 0.3:
                break
            early: list[Reading] = []
            work = partial(self._read, client, window, limit, deadline - 0.2, stepwise, early)
            try:
                return _in_thread(work, left)
            except (COMError, TimeoutError):
                if early:  # yalnızca belgelerin metni yetişmedi
                    return early[0]
                if _user32.IsWindow(window):
                    self._large.add(window)
        return Reading([], False)

    def current(self, key: Hashable) -> Element | None:
        """Öğenin şu anki hâli; kapandıysa ya da yerine başkası geldiyse ``None``.

        Uzun listeler satır öğelerini kaydırdıkça yeniden kullanabilir: aynı anahtarın adı değişmişse
        artık başka bir satırdır.
        """
        return self._with(key, lambda client, live, element: element)

    def focused(self) -> Element | None:
        """Klavye odağındaki öğe, hangi programda olursa olsun; belirlenemezse ``None``."""
        client = self._client()

        def find() -> Element | None:
            window = _user32.GetForegroundWindow()
            live = client.root.GetFocusedElementBuildCache(client.alone)
            if not window or not live:
                return None
            element = self._node(client, live, window, None, Counter(), -1).element
            if element.key not in self._known:
                self._remember({element.key: (live, True)})
            return element

        try:
            return _in_thread(find, CALL_SECONDS)
        except (COMError, TimeoutError):
            return None

    def at(self, point: tuple[int, int]) -> Element | None:
        """O noktaya tıklanınca basılacak öğe; anahtarı ``read``in verdiğiyle aynıdır.

        Basılabilir ya da yazılabilir bir öğe yoksa oradaki adlı yazı ya da resim, o da yoksa ``None``.
        """
        client = self._client()

        def find() -> Element | None:
            path = list(_upward(client, _hit(client, point)))
            if path and path[0].CachedControlType == _MENU:
                return self._menu_row(client, point)
            nodes = [self._node(client, live, 0, None, Counter(), -1) for live in path]
            index = pressed_at(nodes, point)
            return None if index is None else self._identify(client, path[index:], nodes[index].element)

        try:
            return _in_thread(find, CALL_SECONDS)
        except (COMError, TimeoutError):
            return None

    def is_at(self, key: Hashable, point: tuple[int, int]) -> bool | None:
        """O noktaya tıklama bu öğeye ya da içindekilere mi gider; belirlenemezse ``None``.

        İçindeki ayrı bir düğme de öğeden sayılır; tam olarak neye basılacağını ``at`` söyler.
        """

        def compare(client: _Client, live: Any, element: Element) -> bool | None:
            wanted = live.BuildUpdatedCache(client.alone)
            path = []
            for there in _upward(client, _hit(client, point)):
                if _mark(there) == _mark(wanted) or _is_twin(there, wanted, point, key[0]):  # type: ignore[index]
                    return True
                path.append(there)
            if not element.box.contains(point):
                return False
            if path and path[0].CachedControlType == _MENU and element.role is Role.MENU:
                row = self._menu_row(client, point)
                return row is not None and row.key == key
            if not _gets_click(client, live, key[0], point):  # type: ignore[index]
                return False
            # Üstüne bir şey çizilmiş olabilir: ikisini birlikte içeren en yakın öğeye kadar bakılır.
            marks = [_mark(there) for there in path]
            for step, above in enumerate(_upward(client, _parent(client, wanted))):
                if _mark(above) in marks:
                    over = path[: marks.index(_mark(above))]
                    nodes = [self._node(client, there, 0, None, Counter(), -1) for there in over]
                    if any(map(_takes_clicks, nodes)):
                        return False
                    if any(node.element.name for node in nodes):
                        labels = all(node.element.role in _LABELS for node in nodes)
                        return None if labels else False  # yazı tıklamayı altındakine bırakıyor olabilir
                    return True if over or not step else None
                holder = self._node(client, above, 0, None, Counter(), -1)
                if holder.clips and not holder.element.box.contains(point):
                    return False  # listenin kaydırılmamış bölümünde
            return None

        return self._with(key, compare)

    def value(self, key: Hashable) -> str | None:
        """Yazı alanının ya da belgenin metni; parola alanında ``None``."""

        def read(client: _Client, live: Any, element: Element) -> str | None:
            if element.password:
                return None
            # Tarayıcıda belgenin "değeri" sayfanın adresidir, metni değil.
            names = ("Text", "Value") if element.role is Role.DOCUMENT else ("Value", "Text")
            texts = (_content(client, live, name) for name in names)
            return next((text for text in texts if text is not None), None)

        return self._with(key, read)

    def is_at_start(self, key: Hashable) -> bool:
        """İmleç, içi dolu alanın en başında mı duruyor? Bilinemiyorsa ``False``."""

        def check(client: _Client, live: Any, element: Element) -> bool:
            if element.password:
                return False
            if not (pattern := _pattern(client, live, "Text")):
                handle = live.CurrentNativeWindowHandle  # klasik alan imlecin yerini yalnızca iletiyle söyler
                return (
                    bool(handle) and "edit" in _class_name(handle).lower() and not _send(handle, _EM_GETSEL)
                )
            chosen, start = pattern.GetSelection(), client.api.TextPatternRangeEndpoint_Start
            if not chosen or chosen.Length != 1:
                return False
            caret, whole = chosen.GetElement(0), pattern.DocumentRange
            ends = (start, client.api.TextPatternRangeEndpoint_End)
            return not any(caret.CompareEndpoints(end, whole, start) for end in ends)

        return self._with(key, check) or False

    # --- işlem ---

    def press(self, key: Hashable) -> bool:
        """Tek tıklamanın karşılığı; güvenilir bir yöntemi yoksa ``False``. Kapalı öğede ``ValueError``."""
        found = self._pressable(key)
        if found is None:
            return False
        if found[1].role in (Role.EDIT, Role.DOCUMENT):
            return self.focus(key)
        return self._act(_press, *found)

    def open(self, key: Hashable) -> bool:
        """Çift tıklamanın karşılığı; yöntemi yoksa ``False``. Kapalı öğede ``ValueError``."""
        found = self._pressable(key)
        return found is not None and self._act(_open, *found)

    def set_value(self, key: Hashable, text: str) -> bool:
        """Alanın bütün içeriğini değiştirir; ``True`` ancak yazılan geri okunduysa döner.

        ``False`` "alan değişmedi" demek değildir: program yazılanı alıp biçimini değiştirmiş (telefon
        numarası, büyük harf) ya da henüz işlememiş olabilir. Yeniden yazmadan önce ``value`` okunmalıdır.
        """

        def write(client: _Client, live: Any, element: Element) -> bool:
            if element.password or not element.enabled:
                return False
            if pattern := _pattern(client, live, "Value"):
                return not pattern.CurrentIsReadOnly and _write(live, pattern, text)
            if pattern := _pattern(client, live, "RangeValue"):
                return not pattern.CurrentIsReadOnly and _write_number(pattern, text)
            return False

        return self._with(key, write) or False

    def choose(self, key: Hashable, text: str) -> str | None:
        """Yalnızca seçim yapılan listede adı verileni seçer; seçili kalanın adı, olmadıysa ``None``."""

        def select(client: _Client, live: Any, element: Element) -> str | None:
            wanted = fold(text.strip())
            if element.password or not element.enabled or not wanted:
                return None
            pattern = _pattern(client, live, "Value")
            if pattern and not pattern.CurrentIsReadOnly:
                old, handle = pattern.CurrentValue, live.CurrentNativeWindowHandle
                names = _combo_names(handle) if handle and _is_classic_combo(handle) else []
                # Tam adı, yoksa öyle başlayan ilk seçenek; Windows'un kendi araması I/ı ayrımında yanılır.
                exact = [name for name in names if fold(name) == wanted]
                name = next(iter(exact or [n for n in names if fold(n).startswith(wanted)]), text.strip())
                _write(live, pattern, name, done=lambda now: fold(now).startswith(wanted) or now != old)
                now = pattern.CurrentValue or ""
                return now if fold(now).startswith(wanted) or now != old else None
            opener = _pattern(client, live, "ExpandCollapse")
            return _select_row(client, live, opener, wanted) if opener else None

        return self._with(key, select)

    def takes_text(self, key: Hashable) -> bool:
        """Açılır listeye yazı yazılabilir mi? Yalnızca seçim yapılanda her harf rastgele bir satır seçer."""

        def check(client: _Client, live: Any, element: Element) -> bool:
            handle = live.CurrentNativeWindowHandle
            if handle and _is_classic_combo(handle):
                return _user32.GetWindowLongW(handle, _GWL_STYLE) & 0x3 != _CBS_DROPDOWNLIST
            pattern = _pattern(client, live, "Value")
            return bool(pattern) and not pattern.CurrentIsReadOnly

        return self._with(key, check) or False

    def focus(self, key: Hashable) -> bool:
        """Klavye odağını öğeye (ya da içindeki alana) taşır; penceresi önde değilse ``False``.

        Arkadaki pencerede denenmez: UI Automation onu öne almak için ~2 saniye uğraşır ve çoğunlukla
        başaramaz.
        """

        def move(client: _Client, live: Any, element: Element) -> bool:
            # Mağaza uygulamasında öğenin penceresi öndeki çerçeve değil, onun içindeki penceredir.
            if _root(key[0]) != _root(_user32.GetForegroundWindow()):  # type: ignore[index]
                return False
            if not element.focused:
                live.SetFocus()
            return _until(lambda: _has_focus(client, live))

        return self._with(key, move) or False

    def scroll(self, key: Hashable, down: int, right: int = 0) -> bool:
        """Öğeyi ya da onu içeren en yakın kaydırılabilir öğeyi sayfa sayfa kaydırır."""
        return self._with(key, lambda client, live, element: _scroll(client, live, down, right)) or False

    def show(self, key: Hashable) -> bool:
        """Listeyi öğe görünene kadar kaydırır; ``True`` öğe artık ekranda demektir."""

        def reveal(client: _Client, live: Any, element: Element) -> bool:
            if pattern := _pattern(client, live, "ScrollItem"):
                pattern.ScrollIntoView()
            elif not element.visible:
                _show_row(client, live)
            return _until(lambda: (now := self._refresh(client, key)) is not None and now[1].visible)

        return self._with(key, reveal) or False

    # --- içerisi ---

    def _client(self) -> _Client:
        with self._lock:
            if self._connected is None:
                self._connected = _in_thread(_connect, SETUP_SECONDS)
            return self._connected

    def _with[T](self, key: Hashable, work: Callable[[_Client, Any, Element], T]) -> T | None:
        """``work``ü öğenin canlı hâliyle çağırır; öğe yoksa ya da program yanıt vermiyorsa ``None``."""
        client = self._client()

        def run() -> T | None:
            found = self._refresh(client, key)
            return work(client, *found) if found else None

        try:
            return _in_thread(run, CALL_SECONDS)
        except (COMError, TimeoutError):
            return None

    def _pressable(self, key: Hashable) -> tuple[Any, Element] | None:
        found = self._with(key, lambda client, live, element: (live, element))
        if found is None:
            return None
        element = found[1]
        if not _user32.IsWindowEnabled(key[0]):  # type: ignore[index]
            raise ValueError(t("Öğeye basılamaz, pencere açık bir iletişim kutusunun yanıtını bekliyor."))
        if not element.enabled:
            raise ValueError(t("Öğeye basılamaz, şu an kapalı (soluk)."))
        return found

    def _act(self, work: Callable[[_Client, Any, Element], bool], live: Any, element: Element) -> bool:
        client = self._client()
        try:
            return _in_thread(lambda: work(client, live, element), PRESS_SECONDS)
        except TimeoutError:  # açılan kutu kapanana kadar dönmeyen programlar var
            return True
        except COMError as error:
            return error.hresult in _DONE_ANYWAY

    def _refresh(self, client: _Client, key: Hashable) -> tuple[Any, Element] | None:
        with self._lock:
            live, popup = self._known.get(key, (None, False))
        if live is None or not _user32.IsWindow(key[0]):  # type: ignore[index]
            return None
        *same, repeat = key  # type: ignore[misc]
        area = None if popup else _window_box(same[0])
        fresh = live.BuildUpdatedCache(client.alone)
        element = self._node(client, fresh, same[0], area, Counter({tuple(same): repeat}), -1).element
        return (live, _with_text(client, live, element)) if element.key == key else None

    def _menu_row(self, client: _Client, point: tuple[int, int]) -> Element | None:
        """Windows Forms noktadaki menü satırını değil menüyü bildirir; satır okunmuş olanlardan bulunur."""
        with self._lock:
            known = [key for key in reversed(self._known) if key[1] == _MENU_ITEM]  # type: ignore[index]
        for key in known:
            with contextlib.suppress(COMError):
                if (found := self._refresh(client, key)) and found[1].box.contains(point):
                    return found[1]
        return None

    def _identify(self, client: _Client, path: list[Any], element: Element) -> Element:
        """``path``in başındaki öğe, daha önce okunduysa o zamanki anahtarıyla."""
        kind, identity = element.key[1:3]  # type: ignore[index]
        with self._lock:
            known = [key for key in reversed(self._known) if key[1:3] == (kind, identity)]  # type: ignore[index]
        for key in known:
            with contextlib.suppress(COMError):
                found = self._refresh(client, key)
                # Kimliği olmayan adaş satırları yalnızca yerleri ayırt eder.
                if found and (isinstance(identity, tuple) or found[1].box == element.box):
                    return found[1]
        handles = [live.CachedNativeWindowHandle for live in path]
        windows = [live.CachedNativeWindowHandle for live in path if live.CachedControlType == _WINDOW]
        window = next(filter(None, windows), 0) or _root(next(filter(None, handles), 0))
        same = window, kind, identity
        repeat = next(number for number in itertools.count() if (*same, number) not in known)
        element = self._node(client, path[0], window, None, Counter({same: repeat}), -1).element
        self._remember({element.key: (path[0], True)})
        return element

    def _remember(self, found: dict[Hashable, tuple[Any, bool]]) -> None:
        with self._lock:
            for key, live in found.items():
                self._known.pop(key, None)
                self._known[key] = live
            while len(self._known) > max(MAX_KNOWN, len(found)):
                del self._known[next(iter(self._known))]

    def _read(
        self,
        client: _Client,
        window: int,
        limit: int,
        deadline: float,
        stepwise: bool,
        early: list[Reading],
    ) -> Reading:
        """``early``: belgelerin metni istenmeden önceki okuma; metin yetişmezse o kullanılır."""
        target = window
        root = client.root.ElementFromHandleBuildCache(window, client.alone if stepwise else client.whole)
        nodes: list[Node] = []
        lives: dict[Hashable, tuple[Any, bool]] = {}
        seen: Counter[Hashable] = Counter()
        documents: list[tuple[int, Any]] = []
        stack: list[tuple[Any, int, int, Box | None]] = [(root, -1, window, _window_box(window))]
        while stack and time.monotonic() < deadline:
            live, parent, window, area = stack.pop()
            if stepwise and parent >= 0 and (sibling := _next(client, live, nodes[parent].kind)):
                stack.append((sibling, parent, window, area))
            if live.CachedControlType in _IGNORED:
                continue
            handle = live.CachedNativeWindowHandle
            if live.CachedControlType == _WINDOW and handle and handle != window:
                window, area = handle, _window_box(handle)  # sahibinin içinde görünen iletişim kutusu
            node = self._node(client, live, window, area, seen, parent)
            if node.element.role is Role.DOCUMENT and len(documents) < MAX_DOCUMENTS:
                documents.append((len(nodes), live))
            nodes.append(node)
            element = node.element
            lives[element.key] = live, area is None
            # Parola alanının içindeki yazılar parolayı gösterebilir; kaydırıcınınkiler onun parçalarıdır.
            if element.password or element.role is Role.SLIDER:
                continue
            if stepwise and element.name and element.role in _PLAIN:
                continue  # içinde yalnızca kendi etiketi olur
            index = len(nodes) - 1
            inner = _inner_area(node, area)
            children = _children(client, live, stepwise)
            stack.extend((child, index, window, inner) for child in reversed(children))
        if not stack:
            self._large.discard(target)

        def finish() -> Reading:
            reading = tidy(nodes, limit)
            self._remember({element.key: lives[element.key] for element in reading.elements})
            return Reading(reading.elements, reading.complete and not stack)

        if not documents:
            return finish()
        early.append(replace(finish(), complete=False))
        for index, live in documents:
            if time.monotonic() < deadline:
                nodes[index] = replace(nodes[index], element=_with_text(client, live, nodes[index].element))
        return finish()

    def _node(
        self, client: _Client, live: Any, window: int, area: Box | None, seen: Counter[Hashable], parent: int
    ) -> Node:
        """Önbelleğe alınmış öğe. ``area``: görünebileceği alan; ``None`` ise pencereyle sınırlı değil."""

        def get(name: str) -> Any:
            # Bazı özellikler desteklenmediğinde hata verir (ör. WPF).
            with contextlib.suppress(COMError):
                return live.GetCachedPropertyValue(getattr(client.api, f"UIA_{name}PropertyId"))
            return None

        kind = live.CachedControlType
        selectable = bool(get("IsSelectionItemPatternAvailable"))
        valued = bool(get("IsValuePatternAvailable"))
        role = _ROLES.get(kind, Role.OTHER)
        if kind == _TREE and selectable:  # Windows Forms ağaç dallarını da "ağaç" diye bildirir
            role = Role.TREE
        password = bool(live.CachedIsPassword)
        state = get("ExpandCollapseExpandCollapseState")
        expanded = None if state in (None, _LEAF) else state != 0
        handle = live.CachedNativeWindowHandle
        if role is Role.COMBO and expanded is None and handle and _is_classic_combo(handle):
            expanded = bool(_send(handle, _CB_GETDROPPEDSTATE))
        toggled = get("ToggleToggleState") if get("IsTogglePatternAvailable") else None
        actionable = (
            selectable
            or toggled is not None
            or expanded is not None
            or bool(get("IsInvokePatternAvailable"))
            or (valued and not get("ValueIsReadOnly"))
        )

        name = _clean(live.CachedName) or _clean(get("HelpText"))
        if not name and (actionable or role in _FIELDS):
            name = _other_name(client, live)

        value = ""
        if not password and role in (*_FIELDS, Role.ITEM, Role.OTHER):
            if valued:
                value = _lines(get("ValueValue") or "")[:MAX_VALUE]
            elif get("IsRangeValuePatternAvailable"):
                value = f"{get('RangeValueValue') or 0:g}"
            elif role is Role.COMBO:
                value = _selected_names(client, live)
            if value == name and role is Role.ITEM:
                value = ""

        # Kimliği (RuntimeId) olmayan öğeyi ancak adı ve sırası ayırt eder.
        identity = tuple(live.GetRuntimeId() or ()) or name
        key = (window, kind, identity)
        box = _box(live.CachedBoundingRectangle)
        # Windows Forms, açılmış menünün öğelerini de "ekran dışında" diye bildirir.
        shown = not live.CachedIsOffscreen or role is Role.MENU
        element = Element(
            key=(*key, seen[key]),
            role=role,
            name=name,
            box=box,
            value=value,
            enabled=bool(live.CachedIsEnabled),
            password=password,
            checked=bool(toggled) if toggled in (0, 1) else None,
            selected=bool(get("SelectionItemIsSelected")) if selectable else None,
            expanded=expanded,
            focused=bool(live.CachedHasKeyboardFocus),
            visible=shown and not box.is_empty and (area is None or not box.clip(area).is_empty),
            shortcut=_letter(get("AccessKey") or ""),
        )
        seen[key] += 1
        clips = kind in _CLIPPING or bool(get("IsScrollPatternAvailable"))
        return Node(element, kind, parent, actionable, clips)


def _inner_area(node: Node, area: Box | None) -> Box | None:
    """Öğenin içindekilerin görünebileceği alan."""
    element = node.element
    if element.role is Role.MENU or (element.role is Role.COMBO and element.expanded):
        return None  # ayrı bir pencerede açılır, bu pencerenin dışına taşabilir
    if node.clips and not element.box.is_empty:
        return element.box if area is None else element.box.clip(area)
    return area


def _children(client: _Client, live: Any, stepwise: bool) -> list[Any]:
    """Alt öğeler; öğe öğe gezerken yalnızca ilki (ötekiler ``_next`` ile gelir)."""
    if stepwise:
        first = client.root.ControlViewWalker.GetFirstChildElementBuildCache(live, client.alone)
        return [first] if first else []
    found = live.GetCachedChildren()
    return [found.GetElement(index) for index in range(found.Length)] if found else []


def _next(client: _Client, live: Any, parent_kind: int) -> Any:
    """Sonraki kardeş; açık listenin kardeşi gibi görünen pencereler atlanır."""
    sibling = client.root.ControlViewWalker.GetNextSiblingElementBuildCache(live, client.alone)
    if sibling and parent_kind == _COMBO and sibling.CachedControlType not in _COMBO_PARTS:
        return None
    return sibling


def _parent(client: _Client, live: Any) -> Any:
    return client.root.ControlViewWalker.GetParentElementBuildCache(live, client.alone)


def _upward(client: _Client, live: Any) -> Iterator[Any]:
    """Öğenin kendisi ve üstündekiler, içten dışa; masaüstü hariç."""
    desktop = _user32.GetDesktopWindow()
    while live and live.CachedNativeWindowHandle != desktop:
        yield live
        live = _parent(client, live)


def _hit(client: _Client, point: tuple[int, int]) -> Any:
    """Noktadaki en içteki öğe."""
    found = client.root.ElementFromPointBuildCache(wintypes.POINT(*point), client.alone)
    return found and client.root.ControlViewWalker.NormalizeElementBuildCache(found, client.alone)


def _mark(live: Any) -> tuple[Any, ...]:
    """Ayrı ayrı bulunan iki öğenin aynı olup olmadığı bununla anlaşılır."""
    return tuple(live.GetRuntimeId() or ()) or (
        live.CachedControlType,
        live.CachedName,
        _box(live.CachedBoundingRectangle),
    )


def _is_twin(there: Any, wanted: Any, point: tuple[int, int], window: int) -> bool:
    """Ayrı pencerede açılan listenin satırı; WPF ona noktadan bulununca başka bir kimlik verir."""
    if not _opened_at(point, window):
        return False
    one, other = (
        (e.CachedControlType, e.CachedName, _box(e.CachedBoundingRectangle)) for e in (there, wanted)
    )
    return one == other


def _gets_click(client: _Client, live: Any, window: int, point: tuple[int, int]) -> bool:
    """Noktadaki tıklamayı öğenin çizildiği pencere mi alır, onu örten başka bir pencere ya da denetim mi."""
    over = _user32.WindowFromPoint(wintypes.POINT(*point))
    if not over or _root(over) != _root(window):
        return False
    host = _host(client, live)
    return not host or over == host or bool(_user32.IsChild(host, over))


def _pattern(client: _Client, live: Any, name: str) -> Any:
    """Öğenin yöntemi; desteklemiyorsa ``None``."""
    found = live.GetCurrentPattern(getattr(client.api, f"UIA_{name}PatternId"))
    return found.QueryInterface(getattr(client.api, f"IUIAutomation{name}Pattern")) if found else None


def _content(client: _Client, live: Any, name: str) -> str | None:
    """Öğenin ``Value`` ya da ``Text`` yönteminin verdiği metin; yöntemi yoksa ``None``."""
    if not (pattern := _pattern(client, live, name)):
        return None
    text = pattern.CurrentValue if name == "Value" else pattern.DocumentRange.GetText(MAX_VALUE)
    return _lines(text or "")[:MAX_VALUE]


def _with_text(client: _Client, live: Any, element: Element) -> Element:
    """``Value`` yöntemi olmayan belgeye metnini değer olarak ekler (Word, zengin metin alanı)."""
    if element.role is Role.DOCUMENT and not element.value and not element.password:
        with contextlib.suppress(COMError):
            if not _pattern(client, live, "Value"):
                return replace(element, value=_content(client, live, "Text") or "")
    return element


def _other_name(client: _Client, live: Any) -> str:
    with contextlib.suppress(COMError):
        fresh = live.BuildUpdatedCache(client.names)
        for source in _OTHER_NAMES:
            if name := _clean(fresh.GetCachedPropertyValue(getattr(client.api, f"UIA_{source}PropertyId"))):
                return name
    return ""


def _selected_names(client: _Client, live: Any) -> str:
    with contextlib.suppress(COMError):
        if pattern := _pattern(client, live, "Selection"):
            chosen = pattern.GetCurrentSelection()
            return ", ".join(_clean(chosen.GetElement(index).CurrentName) for index in range(chosen.Length))
    return ""


def _is_classic_combo(handle: int) -> bool:
    return "combobox" in _class_name(handle).lower()


def _combo_names(handle: int) -> list[str]:
    """Klasik açılır listenin seçenekleri."""
    names, count = [], _send(handle, _CB_GETCOUNT)
    for index in range(count if count < _MAX_OPTIONS else 0):  # hata çok büyük bir sayıyla bildirilir
        size = _send(handle, _CB_GETLBTEXTLEN, index)
        if not 0 < size < _MAX_OPTION:
            continue
        text = ctypes.create_unicode_buffer(size + 8)  # metni olmayan listede ad yerine bir sayı yazılır
        _send(handle, _CB_GETLBTEXT, index, ctypes.addressof(text))
        names.append(text.value)
    return names


def _host(client: _Client, live: Any) -> int:
    """Eski denetimin öğesinin çizildiği pencere; öğe öyle bir denetimde değilse 0 olabilir."""
    if handle := live.CurrentNativeWindowHandle:
        return handle
    identity = live.GetRuntimeId()
    if identity:
        # Penceresi olan denetimlerin öğe kimliği 42 ve pencerenin tanıtıcısıyla başlar.
        return identity[1] if identity[0] == 42 and _user32.IsWindow(identity[1]) else 0
    while live and not (handle := live.CurrentNativeWindowHandle):
        live = client.root.RawViewWalker.GetParentElement(live)
    return handle


def _press(client: _Client, live: Any, element: Element) -> bool:
    host = _host(client, live)
    kind = _class_name(host).lower() if host else ""
    if live.CurrentNativeWindowHandle and "button" in kind:
        return _post(host, (_BM_CLICK, 0, 0))
    if element.role is Role.COMBO and "combobox" in kind:
        return _post(host, (_CB_SHOWDROPDOWN, not element.expanded, 0))
    if element.role is not Role.CHECK and _CLICKED_BY_MESSAGE.search(kind):
        if element.box.is_empty and (pattern := _pattern(client, live, "SelectionItem")):
            pattern.Select()  # satırı görünür yapar
        box = _box(live.CurrentBoundingRectangle)
        return not box.is_empty and _click_message(host, box, menu=element.role is Role.MENU)
    done = any(_use(client, live, name) for name in _PRESS_WITH.get(element.role, _PRESS_OTHERS))
    if done and element.role is Role.ITEM:
        _close_combo(client, live)
    return done


def _close_combo(client: _Client, item: Any) -> None:
    """Tıklanan satır açılır listeyi kapatır, seçme yöntemi kapatmaz (WPF)."""
    with contextlib.suppress(COMError):
        above = client.root.ControlViewWalker.GetParentElement(item)
        if above and above.CurrentControlType == _LIST:
            above = client.root.ControlViewWalker.GetParentElement(above)
        if above and above.CurrentControlType == _COMBO:
            pattern = _pattern(client, above, "ExpandCollapse")
            if pattern and pattern.CurrentExpandCollapseState == _EXPANDED:
                pattern.Collapse()


def _open(client: _Client, live: Any, element: Element) -> bool:
    if element.role is Role.TREE and _use(client, live, "ExpandCollapse"):
        return True
    host = _host(client, live)
    if host and _OPENED_BY_MOUSE.search(_class_name(host)):
        return False
    return _use(client, live, "Invoke")


def _use(client: _Client, live: Any, name: str) -> bool:
    pattern = _pattern(client, live, name)
    if pattern is None:
        return False
    match name:
        case "Invoke":
            pattern.Invoke()
        case "Toggle":
            pattern.Toggle()
        case "SelectionItem":
            pattern.Select()
        case "ExpandCollapse":
            state = pattern.CurrentExpandCollapseState
            if state == _LEAF:
                return False
            if state == _EXPANDED:
                pattern.Collapse()
            else:
                pattern.Expand()
        case "LegacyIAccessible":
            if not pattern.CurrentDefaultAction:
                return False
            pattern.DoDefaultAction()
    return True


def _select_row(client: _Client, live: Any, opener: Any, wanted: str) -> str | None:
    """Seçenekleri ancak açılınca oluşan liste (WPF): açar, adı uyanı seçer, kapatır."""
    is_row = client.root.CreatePropertyCondition(client.api.UIA_ControlTypePropertyId, _ROW)

    def rows() -> list[Any]:
        found = live.FindAll(client.api.TreeScope_Descendants, is_row)
        return [found.GetElement(index) for index in range(found.Length)]

    opener.Expand()
    try:
        _until(lambda: bool(rows()))
        row = next((row for row in rows() if fold(_clean(row.CurrentName)) == wanted), None)
        pattern = _pattern(client, row, "SelectionItem") if row else None
        if pattern is None:
            return None
        pattern.Select()
        chosen = _until(lambda: fold(_selected_names(client, live)) == wanted)
        return _selected_names(client, live) if chosen else None
    finally:
        with contextlib.suppress(COMError):
            opener.Collapse()


def _letter(access_key: str) -> str:
    """``Alt+S``, ``Alt, S`` ya da ``S`` diye bildirilen kısayolun harfi. ``Alt, H, S`` tek tuş değildir."""
    keys = [key for key in re.split(r"[+,\s]+", access_key.strip()) if fold(key) != "alt"]
    return fold(keys[0]) if len(keys) == 1 and len(keys[0]) == 1 else ""


def _write(live: Any, pattern: Any, text: str, done: Callable[[str], bool] | None = None) -> bool:
    # Eski Windows alanları yalnız \n'i satır sonu olarak göstermez; ötekiler \r\n'i de kabul eder.
    pattern.SetValue(_lines(text).replace("\n", "\r\n"))
    if handle := live.CurrentNativeWindowHandle:
        kind = _class_name(handle).lower()
        if "combobox" in kind:
            _notify_parent(handle, _CBN_SELCHANGE)
        elif "edit" in kind and _user32.GetWindowLongW(handle, _GWL_STYLE) & _ES_MULTILINE:
            _notify_parent(handle, _EN_CHANGE)
    # Zengin metin alanı sona kendi satır sonunu ekler.
    wanted = _lines(text).rstrip("\n")
    done = done or (lambda now: _lines(now).rstrip("\n") == wanted)
    return _until(lambda: done(pattern.CurrentValue or ""))


def _write_number(pattern: Any, text: str) -> bool:
    try:
        number = float(text.strip().rstrip("%").replace(",", "."))
    except ValueError:
        return False
    if not pattern.CurrentMinimum <= number <= pattern.CurrentMaximum:
        return False
    pattern.SetValue(number)
    return _until(lambda: math.isclose(pattern.CurrentValue, number, abs_tol=0.01))


def _has_focus(client: _Client, live: Any) -> bool:
    if live.CurrentHasKeyboardFocus:
        return True
    # Açılır liste gibi öğelerde odak içlerindeki yazı alanına gider.
    inner = client.root.GetFocusedElement()
    for _ in range(3):
        inner = inner and client.root.ControlViewWalker.GetParentElement(inner)
        if inner and client.root.CompareElements(inner, live):
            return True
    return False


def _scroll(client: _Client, live: Any, down: int, right: int) -> bool:
    while live:
        pattern = _pattern(client, live, "Scroll")
        if pattern and (
            (down and pattern.CurrentVerticallyScrollable)
            or (right and pattern.CurrentHorizontallyScrollable)
        ):
            break
        live = client.root.ControlViewWalker.GetParentElement(live)
    else:
        return False

    def place() -> tuple[float, float]:
        return pattern.CurrentHorizontalScrollPercent, pattern.CurrentVerticalScrollPercent

    before = place()
    across = right if pattern.CurrentHorizontallyScrollable else 0
    along = down if pattern.CurrentVerticallyScrollable else 0
    for page in range(max(abs(across), abs(along))):
        pattern.Scroll(_amount(across, page), _amount(along, page))
    return _until(lambda: place() != before)


def _show_row(client: _Client, live: Any) -> None:
    """Eski tip liste kutusunun satırları kendini gösteremez; kutuya hangi satırdan başlayacağı söylenir."""
    host = _host(client, live)
    if "listbox" in _class_name(host).lower():
        row = _pattern(client, live, "LegacyIAccessible").CurrentChildId
        _send(host, _LB_SETTOPINDEX, row - 1)


def _amount(pages: int, page: int) -> int:
    if page >= abs(pages):
        return _NO_AMOUNT
    return _PAGE_ON if pages > 0 else _PAGE_BACK
