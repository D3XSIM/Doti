"""Pencere listesi, pencerenin kime ait olduğu ve öne getirme. Fare ya da klavye girdisi üretilmez."""

from __future__ import annotations

import contextlib
import ctypes
import functools
import itertools
import os
import time
from collections.abc import Callable, Iterator
from ctypes import wintypes

import psutil

from neurox.desktop.types import Box, Window

# Yazılan metni komut olarak çalıştıran programlar.
TERMINALS = frozenset(
    {
        *("cmd.exe", "powershell.exe", "pwsh.exe", "powershell_ise.exe", "bash.exe", "sh.exe", "zsh.exe"),
        *("windowsterminal.exe", "wt.exe", "conhost.exe", "openconsole.exe"),
        *("wsl.exe", "ubuntu.exe", "debian.exe", "kali.exe", "git-bash.exe", "git-cmd.exe"),
        *("wezterm.exe", "wezterm-gui.exe", "alacritty.exe", "mintty.exe", "hyper.exe", "tabby.exe"),
        *("warp.exe", "rio.exe", "conemu.exe", "conemu64.exe", "cmder.exe", "fluentterminal.app.exe"),
        *("putty.exe", "kitty.exe", "plink.exe", "ssh.exe", "mobaxterm.exe", "securecrt.exe", "termius.exe"),
    }
)

_SHELL_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})
_TOOLTIP_CLASS = "tooltips_class32"
# Sahibi olmadan da açılabilen menü ve açılır liste sınıfları.
POPUP_CLASSES = frozenset(
    {
        *("#32768", "ComboLBox", "Auto-Suggest Dropdown"),
        *("Xaml_WindowedPopupClass", "PopupHost", "Microsoft.UI.Content.PopupWindowSiteBridge"),
    }
)
_MIN_POPUP_SIDE = 10  # bazı programların gölgesi ve kenarlığı, ince şerit pencerelerdir
_CONSOLE_CLASS = "ConsoleWindowClass"
_STORE_FRAME, _STORE_CONTENT = "ApplicationFrameWindow", "Windows.UI.Core.CoreWindow"
# Üst süreç zinciri burada biter: bunların pencereleri NeuroX'i taşımaz.
_SESSION_PROGRAMS = frozenset(
    {"explorer.exe", "sihost.exe", "svchost.exe", "services.exe", "userinit.exe", "winlogon.exe"}
)

_PER_MONITOR_V2 = -4
_GW_OWNER, _GA_ROOT, _GA_ROOTOWNER = 4, 2, 3
_GWL_EXSTYLE = -20
_EX_TRANSPARENT, _EX_TOOLWINDOW, _EX_APPWINDOW, _EX_LAYERED = 0x20, 0x80, 0x40000, 0x80000
_DWMWA_EXTENDED_FRAME_BOUNDS, _DWMWA_CLOAKED = 9, 14
_SW_RESTORE = 9
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_ASYNC = 0x1, 0x2, 0x4000
_WM_NULL, _SMTO_ABORTIFHUNG, _ERROR_ACCESS_DENIED = 0x0, 0x2, 5
_PROCESS_QUERY_LIMITED_INFORMATION, _TOKEN_QUERY, _TOKEN_ELEVATION = 0x1000, 0x8, 20
_POLL_SECONDS = 0.02
_ANSWER_SECONDS = 0.3  # yanıt veren program boş iletiyi bu sürede karşılar

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi")
_HWND, _BOOL, _DWORD, _HANDLE = wintypes.HWND, wintypes.BOOL, wintypes.DWORD, wintypes.HANDLE
_PDWORD = ctypes.POINTER(_DWORD)
_EnumProc = ctypes.WINFUNCTYPE(_BOOL, _HWND, wintypes.LPARAM)
for _function, _result, *_arguments in (
    (_user32.SetThreadDpiAwarenessContext, ctypes.c_void_p, ctypes.c_void_p),
    (_user32.EnumWindows, _BOOL, _EnumProc, wintypes.LPARAM),
    (_user32.IsWindow, _BOOL, _HWND),
    (_user32.IsWindowVisible, _BOOL, _HWND),
    (_user32.IsWindowEnabled, _BOOL, _HWND),
    (_user32.IsIconic, _BOOL, _HWND),
    (_user32.IsHungAppWindow, _BOOL, _HWND),
    (_user32.GetWindowTextW, ctypes.c_int, _HWND, wintypes.LPWSTR, ctypes.c_int),
    (_user32.GetClassNameW, ctypes.c_int, _HWND, wintypes.LPWSTR, ctypes.c_int),
    (_user32.GetWindowRect, _BOOL, _HWND, ctypes.POINTER(wintypes.RECT)),
    (_user32.GetWindowLongW, wintypes.LONG, _HWND, ctypes.c_int),
    (_user32.GetWindowThreadProcessId, _DWORD, _HWND, _PDWORD),
    (_user32.GetWindow, _HWND, _HWND, wintypes.UINT),
    (_user32.GetAncestor, _HWND, _HWND, wintypes.UINT),
    (_user32.FindWindowExW, _HWND, _HWND, _HWND, wintypes.LPCWSTR, wintypes.LPCWSTR),
    (_user32.WindowFromPoint, _HWND, wintypes.POINT),
    (_user32.GetForegroundWindow, _HWND),
    (_user32.SetForegroundWindow, _BOOL, _HWND),
    (_user32.SetWindowPos, _BOOL, _HWND, _HWND, *[ctypes.c_int] * 4, wintypes.UINT),
    (
        *(_user32.SendMessageTimeoutW, wintypes.LPARAM, _HWND, wintypes.UINT, wintypes.WPARAM),
        *(wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)),
    ),
    (_user32.ShowWindowAsync, _BOOL, _HWND, ctypes.c_int),
    (_user32.AttachThreadInput, _BOOL, _DWORD, _DWORD, _BOOL),
    (_kernel32.GetCurrentThreadId, _DWORD),
    (_kernel32.GetConsoleWindow, _HWND),
    (_kernel32.OpenProcess, _HANDLE, _DWORD, _BOOL, _DWORD),
    (_kernel32.CloseHandle, _BOOL, _HANDLE),
    (_advapi32.OpenProcessToken, _BOOL, _HANDLE, _DWORD, ctypes.POINTER(_HANDLE)),
    (_advapi32.GetTokenInformation, _BOOL, _HANDLE, ctypes.c_int, wintypes.LPVOID, _DWORD, _PDWORD),
    (_dwmapi.DwmGetWindowAttribute, ctypes.c_long, _HWND, _DWORD, wintypes.LPVOID, _DWORD),
):
    _function.restype, _function.argtypes = _result, _arguments


@contextlib.contextmanager
def physical_pixels() -> Iterator[None]:
    """İçinde bu iş parçacığı ekranı gerçek pikselle görür. ``@physical_pixels()`` diye de kullanılır."""
    before = _user32.SetThreadDpiAwarenessContext(_PER_MONITOR_V2)
    try:
        yield
    finally:
        if before:
            _user32.SetThreadDpiAwarenessContext(before)


# --- pencereleri okuma ----------------------------------------------------------------------


@physical_pixels()
def list_windows() -> list[Window]:
    """Kullanıcının gördüğü pencereler, öndekinden arkadakine. Küçültülmüş olanlar da vardır."""
    found = [window(handle) for handle in _shown_handles() if not _is_tool_window(handle)]
    return [
        each
        for each in found
        if each
        and each.title.strip()
        and each.class_name not in _SHELL_CLASSES
        and (each.minimized or not each.box.is_empty)
    ]


@physical_pixels()
def window(handle: int) -> Window | None:
    """Pencere kapandıysa ``None``. ``box`` görünen çerçevedir; küçültülmüş pencerede boştur."""
    pid = _pid(handle)
    class_name = _text(_user32.GetClassNameW, handle)
    if class_name == _STORE_FRAME:
        pid = _store_pid(handle) or pid
    try:
        program = psutil.Process(pid).name().lower() if pid else ""
    except psutil.AccessDenied:
        program = ""
    except psutil.NoSuchProcess:
        pid = 0
    if not pid:
        return None
    if class_name == _CONSOLE_CLASS and program not in TERMINALS:
        # Windows konsol penceresinin sahibi olarak içinde çalışan programı (ör. python.exe) bildirir.
        program = "conhost.exe"
    minimized = bool(_user32.IsIconic(handle))
    return Window(
        handle=handle,
        title=_text(_user32.GetWindowTextW, handle),
        program=program,
        class_name=class_name,
        pid=pid,
        box=Box(0, 0, 0, 0) if minimized else _box(handle),
        minimized=minimized,
        front=_user32.GetForegroundWindow() == handle,
    )


def _store_pid(frame: int) -> int:
    """Çerçevesi Windows'un olan mağaza uygulamasının kendi süreci; anlaşılamazsa 0.

    Pencere küçültülünce içerik çerçeveden ayrılır, aynı başlıkla tek başına durur.
    """
    if content := _user32.FindWindowExW(frame, None, _STORE_CONTENT, None):
        return _pid(content)
    title, content, pids = _text(_user32.GetWindowTextW, frame), None, set()
    while title and (content := _user32.FindWindowExW(None, content, _STORE_CONTENT, title)):
        pids.add(_pid(content))
    return pids.pop() if len(pids) == 1 else 0


def front_window() -> Window | None:
    handle = _user32.GetForegroundWindow()
    return window(handle) if handle else None


@physical_pixels()
def popups(handle: int) -> list[Window]:
    """Pencereye ait açık menü, açılır liste, iletişim kutusu ve araç pencereleri; üstteki önce."""
    main = window(handle)
    if main is None:
        return []
    pids = {main.pid, _pid(handle)}
    found = [window(other) for other in _shown_handles() if other != handle and _belongs(other, handle, pids)]
    return [each for each in found if each and min(each.box.width, each.box.height) >= _MIN_POPUP_SIDE]


def owner_of(handle: int) -> int:
    """Kutunun ya da araç penceresinin ait olduğu görünen pencere; yoksa 0."""
    owner = _user32.GetWindow(handle, _GW_OWNER)
    while owner and not _user32.IsWindowVisible(owner):
        owner = _user32.GetWindow(owner, _GW_OWNER)
    return owner or 0


@physical_pixels()
def dialog_of(handle: int) -> Window | None:
    """Pencereyi kilitleyen iletişim kutusu. Pencere kilitli değilse ``None``."""
    if not _user32.IsWindow(handle) or _user32.IsWindowEnabled(handle):
        return None
    thread = _user32.GetWindowThreadProcessId(handle, None)
    # Sahibi belirtilmeden açılan kutu yalnızca iş parçacığından tanınır.
    unowned = [
        window(other)
        for other in _shown_handles()
        if other != handle and _user32.GetWindowThreadProcessId(other, None) == thread
    ]
    found = [
        each
        for each in (*popups(handle), *unowned)
        if each
        and _user32.IsWindowEnabled(each.handle)
        and each.class_name not in POPUP_CLASSES | {_TOOLTIP_CLASS}
        and not each.box.is_empty
    ]
    # Başlıksız olan, kutunun kendi açtığı bir menü olabilir.
    return next((each for each in found if each.title), found[0] if found else None)


@physical_pixels()
def window_at(point: tuple[int, int]) -> int:
    """O noktaya basılınca tıklamayı alacak üst pencere; yoksa 0."""
    handle = _user32.WindowFromPoint(wintypes.POINT(*point))
    return (_user32.GetAncestor(handle, _GA_ROOT) or 0) if handle else 0


@physical_pixels()
def covering(handle: int, area: Box) -> list[int]:
    """``area``da pencerenin üstünde duran, ona ait olmayan pencereler; üstteki önce."""
    top = _user32.GetAncestor(handle, _GA_ROOT) or handle
    owner, pids = _user32.GetAncestor(top, _GA_ROOTOWNER), {_pid(top), _pid(handle)}
    return [
        other
        for other in itertools.takewhile(lambda other: other != top, _shown_handles())
        if not _box(other).clip(area).is_empty
        and _user32.GetAncestor(other, _GA_ROOTOWNER) != owner
        and not _belongs(other, top, pids)
    ]


def is_hung(handle: int) -> bool:
    """Pencerenin programı donmuş: kısa bir yoklamaya yanıt vermiyor. Kapanmış pencere donmuş sayılmaz."""
    if not _user32.IsWindow(handle):
        return False
    if _user32.IsHungAppWindow(handle):  # Windows bunu ancak ~5 saniye sonra anlar
        return True
    answered = _user32.SendMessageTimeoutW(
        *(handle, _WM_NULL, 0, 0, _SMTO_ABORTIFHUNG, int(_ANSWER_SECONDS * 1000)),
        ctypes.byref(ctypes.c_size_t()),
    )
    return not answered and ctypes.get_last_error() != _ERROR_ACCESS_DENIED


def own_windows() -> set[int]:
    """NeuroX'in penceresi, konsolu ve onu taşıyan terminalin ya da düzenleyicinin bütün pencereleri."""
    pids = _host_pids()
    # Sayfamızdan açılan listeler ve ipuçları msedgewebview2.exe sürecinindir, ama sahipleri penceremizdir.
    own = {
        handle for handle in _top_handles() if any(_pid(each) in pids for each in (handle, *_owners(handle)))
    }
    if console := _kernel32.GetConsoleWindow():
        # Windows Terminal üst süreç olmayabilir, ama görünmeyen konsol penceresinin sahibidir.
        own |= {console, _user32.GetAncestor(console, _GA_ROOTOWNER) or console}
    return own


@functools.cache  # üst süreçler sonradan değişmez, zinciri çıkarmak ise 100 ms sürer
def _host_pids() -> frozenset[int]:
    pids = {os.getpid()}
    with contextlib.suppress(psutil.Error):
        for parent in psutil.Process().parents():
            if parent.name().lower() in _SESSION_PROGRAMS:
                break
            pids.add(parent.pid)
    return frozenset(pids)


def _top_handles() -> list[int]:
    handles: list[int] = []

    def collect(handle: int, _: int) -> bool:
        handles.append(handle)
        return True

    _user32.EnumWindows(_EnumProc(collect), 0)
    return handles


def _shown_handles() -> list[int]:
    """Ekranda duran ve tıklanabilen üst pencereler, üstteki önce."""
    return [handle for handle in _top_handles() if _user32.IsWindowVisible(handle) and _is_reachable(handle)]


def _is_reachable(handle: int) -> bool:
    cloaked = _DWORD()  # askıdaki mağaza uygulaması, başka sanal masaüstündeki pencere
    _dwmapi.DwmGetWindowAttribute(handle, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    click_through = _EX_TRANSPARENT | _EX_LAYERED
    return not cloaked.value and _user32.GetWindowLongW(handle, _GWL_EXSTYLE) & click_through != click_through


def _is_tool_window(handle: int) -> bool:
    style = _user32.GetWindowLongW(handle, _GWL_EXSTYLE)
    return style & (_EX_TOOLWINDOW | _EX_APPWINDOW) == _EX_TOOLWINDOW


def _belongs(other: int, handle: int, pids: set[int]) -> bool:
    class_name = _text(_user32.GetClassNameW, other)
    if class_name == _TOOLTIP_CLASS:
        return False
    owners = _owners(other)
    if handle in owners:
        return True
    # Görünen bir sahibi varsa aynı programın başka penceresinindir.
    return (
        class_name in POPUP_CLASSES
        and _pid(other) in pids
        and not any(_user32.IsWindowVisible(owner) for owner in owners)
    )


def _owners(handle: int) -> list[int]:
    """Sahibi, onun sahibi... ``GA_ROOTOWNER`` yalnızca ``WS_POPUP`` pencerelerin sahibine bakar."""
    owners: list[int] = []
    while handle := _user32.GetWindow(handle, _GW_OWNER):
        owners.append(handle)
    return owners


def _box(handle: int) -> Box:
    rect = wintypes.RECT()
    # GetWindowRect, Windows 10'dan beri görünmeyen 7 piksellik kenarları da sayar.
    if _dwmapi.DwmGetWindowAttribute(
        handle, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
    ):
        _user32.GetWindowRect(handle, ctypes.byref(rect))
    return Box(rect.left, rect.top, rect.right, rect.bottom)


def _pid(handle: int) -> int:
    pid = _DWORD()
    _user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    return pid.value


def _text(read: Callable[..., int], handle: int) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    read(handle, buffer, len(buffer))
    return buffer.value


# --- öne getirme ----------------------------------------------------------------------------


def activate(handle: int, timeout: float = 1.0) -> bool:
    """Pencereyi, bir iletişim kutusu onu kilitlediyse o kutuyu öne getirir. Gerçekten geldiyse ``True``.

    Program donmuşsa beklemeden ``False`` döner.

    Windows, son girdiyi başka bir program aldıysa öne geçmeye izin vermeyebilir. O zaman ``Hands.nudge``
    çağrılıp yeniden denenir.
    """
    began = time.monotonic()
    if not _user32.IsWindow(handle):
        return False
    if _is_front(handle):
        return True
    if is_hung(handle):
        return False
    if _user32.IsIconic(handle):
        _user32.ShowWindowAsync(handle, _SW_RESTORE)  # eşzamanlı olanı, donmuş pencerede hiç dönmez
    for bring, until in ((_bring, began + timeout / 2), (_bring_attached, began + timeout)):
        bring(_front_target(handle))
        if _comes_front(handle, until):
            return True
    return False


def _front_target(handle: int) -> int:
    dialog = dialog_of(handle)
    return dialog.handle if dialog else handle


def _is_front(handle: int) -> bool:
    return not _user32.IsIconic(handle) and _user32.GetForegroundWindow() == _front_target(handle)


def _comes_front(handle: int, until: float) -> bool:
    while not _is_front(handle):
        if time.monotonic() >= until:
            return False
        time.sleep(_POLL_SECONDS)
    return True


def _bring(handle: int) -> None:
    _user32.SetForegroundWindow(handle)


def _bring_attached(handle: int) -> None:
    """Öndeki pencerenin girdi kuyruğuna bağlanan iş parçacığı, onun öne getirme iznini de paylaşır."""
    front = _user32.GetForegroundWindow()
    if not front or is_hung(front):  # donmuş programa bağlanmak bizi de dondurur
        return
    thread, mine = _user32.GetWindowThreadProcessId(front, None), _kernel32.GetCurrentThreadId()
    if not _user32.AttachThreadInput(mine, thread, True):
        return
    try:
        # BringWindowToTop donmuş pencerede hiç dönmez; bu, isteği bırakıp geçer.
        _user32.SetWindowPos(handle, None, 0, 0, 0, 0, _SWP_NOSIZE | _SWP_NOMOVE | _SWP_ASYNC)
        _user32.SetForegroundWindow(handle)
    finally:
        _user32.AttachThreadInput(mine, thread, False)


# --- yönetici yetkisi -----------------------------------------------------------------------


def is_elevated(pid: int) -> bool:
    """Süreç yönetici olarak çalışıyor, NeuroX çalışmıyor: Windows girdilerimizi ona ulaştırmaz.

    Yetkisi okunamayan süreç de yönetici sayılır.
    """
    return not _has_admin_token(os.getpid()) and _has_admin_token(pid) is not False


def _has_admin_token(pid: int) -> bool | None:
    process = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    token = _HANDLE()
    try:
        if not _advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        elevated, size = _DWORD(), _DWORD()
        read = _advapi32.GetTokenInformation(
            token, _TOKEN_ELEVATION, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(size)
        )
        return bool(elevated.value) if read else None
    finally:
        if token:
            _kernel32.CloseHandle(token)
        _kernel32.CloseHandle(process)
