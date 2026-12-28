"""Fare ve klavyenin kullanılmayacağı durumlar: açık oyun, acil durdurma, fareyi oynatan kullanıcı."""

from __future__ import annotations

import ctypes
import threading
import time
import winreg
from collections.abc import Callable
from ctypes import wintypes

import psutil

from doti.core.language import t
from doti.desktop.types import Halted
from doti.desktop.windows import physical_pixels

CACHE_SECONDS = 1.0  # denetim ~30 ms sürüyor ve her küçük girdiden önce soruluyor
MOVE_TOLERANCE = 4  # piksel; masaya dokunmakla oluşan titreme kullanıcı hareketi sayılmaz

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32")

# --- oyun denetimi --------------------------------------------------------------------------

# Çekirdek sürücüleri (FACEIT_AC.sys, vgk.sys) ve vgtray.exe oyun kapalıyken de yüklüdür, sayılmaz.
_ANTICHEATS = {
    **dict.fromkeys(("faceitclient.exe", "faceit.exe", "faceitservice.exe"), "FACEIT"),
    "vgc.exe": "Riot Vanguard",
    **dict.fromkeys(("easyanticheat.exe", "easyanticheat_eos.exe"), "EasyAntiCheat"),
    **dict.fromkeys(("beservice.exe", "beservice_x64.exe"), "BattlEye"),
    "eaanticheat.gameservice.exe": "EA AntiCheat",
    **dict.fromkeys(("gamemon.des", "gamemon64.des"), "nProtect GameGuard"),
    "sguard64.exe": "AntiCheat Expert",
    # Koruması oyunun içindedir. Klasöründen tanınmaz: Roblox Studio ve yardımcıları da orada durur.
    "robloxplayerbeta.exe": "Roblox",
}
_FACEIT_SERVICE = "FACEITService"
# Oyun klasörü -> içindeki, adı böyle başlayan ve oyun olmayan klasörler.
_GAME_FOLDERS = {
    "\\steamapps\\common\\": (
        *("wallpaper_engine", "steamworks shared", "blender", "obs studio"),
        *("krita", "aseprite", "soundpad"),
    ),
    "\\epic games\\": ("launcher", "epic online services", "directxredist", "ue_"),
    "\\riot games\\": ("riot client",),
    "\\rockstar games\\": ("launcher", "social club"),
    "\\xboxgames\\": ("minecraft launcher",),
    "\\gog galaxy\\games\\": (),
    "\\gog games\\": (),
    "\\ubisoft game launcher\\games\\": (),
    "\\ea games\\": (),
    "\\origin games\\": (),
    # Battle.net oyunları bu alt klasördedir; World of Warcraft'ın _classic_, _ptr_ gibi eşleri de vardır.
    "\\_retail_\\": (),
    "\\world of warcraft\\_": (),
    "\\hoyoplay\\games\\": (),
    "\\battlestate games\\": ("bsglauncher",),
}
# Windows'un kendi oyun kaydı (GameConfigStore) kullanılmaz: tarayıcı, düzenleyici gibi programlar da oraya
# giriyor ve kayıtta onları oyundan ayıran bir şey yok.
# Yukarıdaki Steam programlarının numaraları; Steam bunları da "çalışan oyun" diye bildirir.
_STEAM_PROGRAMS = {431960, 365670, 1905180, 280680, 431730, 629520}
_STEAM_KEY = r"Software\Valve\Steam"
_RUNNING_D3D_FULL_SCREEN = 3
_TH32CS_SNAPPROCESS = 0x2
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
_kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD
_shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
_shell32.SHQueryUserNotificationState.restype = ctypes.HRESULT  # hata kodunda OSError atar

_checked: tuple[float, str] = (float("-inf"), "")


def game_running() -> str:
    """Kontrolün kapalı olması gereken neden, ör. ``oyun açık (cs2.exe)``; yoksa boş metin.

    Hile korumaları yapay girdiyi hile sayıp hesabı kapatabilir.
    """
    global _checked
    checked_at, reason = _checked
    if time.monotonic() - checked_at > CACHE_SECONDS:
        try:
            reason = _find_game()
        except Exception:  # denetlenemiyorsa oyun açık olabilir
            reason = t("oyun denetimi yapılamadı")
        _checked = (time.monotonic(), reason)
    return reason


def _find_game() -> str:
    processes = _processes()
    for name in processes.values():
        if name in _ANTICHEATS:
            return t("{game} açık ({name})", game=_ANTICHEATS[name], name=name)
    if _service_runs(_FACEIT_SERVICE):
        return t("FACEIT açık ({faceit_service} hizmeti)", faceit_service=_FACEIT_SERVICE)
    for pid, name in processes.items():
        if _is_game(_process_path(pid)):
            return t("oyun açık ({name})", name=name)
    # Steam çökerse kayıttaki sayı eski kalır; yalnızca Steam açıkken anlamlıdır.
    if "steam.exe" in processes.values() and (game := _steam_game()):
        return t("oyun açık ({game})", game=game)
    return t("tam ekran oyun açık") if _notification_state() == _RUNNING_D3D_FULL_SCREEN else ""


def _processes() -> dict[int, str]:
    """Süreç numarası -> program adı. Yolu okunamayanların da adı vardır."""
    # psutil.process_iter kapanan sürecin numarasını alan yeni süreci eskisi sanabiliyor.
    snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        found: dict[int, str] = {}
        entry = _ProcessEntry(dwSize=ctypes.sizeof(_ProcessEntry))
        more = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found[entry.th32ProcessID] = entry.szExeFile.lower()
            more = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    if not found:
        raise OSError(t("süreç listesi boş"))
    return found


def _process_path(pid: int) -> str:
    """Yetki yetmiyorsa ya da süreç kapandıysa boş metin."""
    process = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return ""
    try:
        path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        read = _kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
        return path.value if read else ""
    finally:
        _kernel32.CloseHandle(process)


def _is_game(path: str) -> bool:
    for folder, others in _GAME_FOLDERS.items():
        _, inside, rest = path.lower().partition(folder)
        if inside:
            return not rest.startswith(others)
    return False


def _service_runs(name: str) -> bool:
    try:
        return psutil.win_service_get(name).status() == "running"
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def _steam_game() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STEAM_KEY) as steam:
            number, _ = winreg.QueryValueEx(steam, "RunningAppID")
    except OSError:
        return ""
    if not number or number in _STEAM_PROGRAMS:
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{_STEAM_KEY}\Apps\{number}") as app:
            return str(winreg.QueryValueEx(app, "Name")[0])
    except OSError:
        return t("Steam numarası {number}", number=number)


def _notification_state() -> int:
    state = ctypes.c_int()
    _shell32.SHQueryUserNotificationState(ctypes.byref(state))
    return state.value


# --- her pencerede çalışan kısayollar -------------------------------------------------------

_MOD_ALT, _MOD_CONTROL, _MOD_NOREPEAT = 0x1, 0x2, 0x4000
_STOP_KEY = 0x1B  # Esc
_HOTKEY_ID = 1
_WM_QUIT, _WM_HOTKEY = 0x12, 0x312
_CLOSE_SECONDS = 2.0

_user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
_user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]


class Hotkey:
    """Hangi pencere önde olursa olsun çalışan Ctrl+Alt+``key`` kısayolu."""

    def __init__(self, key: int, thread_name: str) -> None:
        self._key, self._thread_name = key, thread_name
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._registered = False

    def start(self, on_press: Callable[[], None]) -> bool:
        """Kısayolu başka bir program almışsa ``False``.

        ``on_press`` ayrı bir iş parçacığından çağrılır; kısa sürmeli ve hata atmamalıdır.
        """
        self.close()
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._listen, args=(on_press, ready), name=self._thread_name, daemon=True
        )
        self._thread.start()
        ready.wait()
        return self._registered

    def close(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None or not thread.is_alive():
            return
        _user32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
        if thread is not threading.current_thread():
            thread.join(_CLOSE_SECONDS)

    def _listen(self, on_press: Callable[[], None], ready: threading.Event) -> None:
        self._thread_id = _kernel32.GetCurrentThreadId()
        modifiers = _MOD_CONTROL | _MOD_ALT | _MOD_NOREPEAT
        # İleti kuyruğunu da bu çağrı oluşturur; close() ondan önce ileti yollayamaz.
        self._registered = bool(_user32.RegisterHotKey(None, _HOTKEY_ID, modifiers, self._key))
        ready.set()
        if not self._registered:
            return
        message = wintypes.MSG()
        try:
            while _user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == _WM_HOTKEY:
                    on_press()
        finally:
            _user32.UnregisterHotKey(None, _HOTKEY_ID)


class EmergencyStop(Hotkey):
    """Çalışan işi durduran Ctrl+Alt+Esc."""

    def __init__(self) -> None:
        super().__init__(_STOP_KEY, "doti-acil-durdurma")


# --- kullanıcının faresi --------------------------------------------------------------------


@physical_pixels()
def cursor_position() -> tuple[int, int]:
    point = wintypes.POINT()
    if not _user32.GetCursorPos(ctypes.byref(point)):
        raise Halted(
            t("İmlecin yeri okunamadı. Ekran kilitli ya da Windows yönetici onayı bekliyor olabilir.")
        )
    return point.x, point.y


class UserWatch:
    """İmleç, Doti'nin bıraktığı yerden kıpırdadıysa fareyi kullanıcı oynatmıştır."""

    def __init__(self, cursor: Callable[[], tuple[int, int]] = cursor_position) -> None:
        self._cursor = cursor
        self._expected: tuple[int, int] | None = None

    def wait_until_still(self, stop: threading.Event, still: float = 0.8, limit: float = 30.0) -> None:
        """İmleç ``still`` saniye kıpırdamayana dek bekler; zaten bıraktığımız yerdeyse hiç beklemez."""
        place = self._cursor()
        began = moved_at = time.monotonic()
        while place != self._expected and time.monotonic() - moved_at < still:
            if stop.wait(0.05):
                raise Halted(t("Durduruldu."))
            if time.monotonic() - began >= limit:
                raise Halted(
                    t("Kullanıcı fareyi kullanıyor; {limit:g} saniye beklendi, durmadı.", limit=limit)
                )
            if (now := self._cursor()) != place:
                place, moved_at = now, time.monotonic()
        if stop.is_set():
            raise Halted(t("Durduruldu."))
        self._expected = place

    def moved_to(self, point: tuple[int, int]) -> None:
        """Doti imleci buraya götürdü."""
        self._expected = point

    def check(self) -> None:
        if self._expected is None:
            return
        x, y = self._cursor()
        if max(abs(x - self._expected[0]), abs(y - self._expected[1])) > MOVE_TOLERANCE:
            raise Halted(t("Kullanıcı fareyi oynattı, fare ve klavye kullanımı durduruldu."))
