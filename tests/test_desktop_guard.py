from __future__ import annotations

import contextlib
import os
import queue
import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import psutil
import pytest

from neurox.desktop import guard
from neurox.desktop.guard import EmergencyStop, Hotkey, UserWatch
from neurox.desktop.types import Halted

STEAM = r"C:\Program Files (x86)\Steam\steam.exe"
LIBRARY = r"D:\SteamLibrary\steamapps\common"
ROBLOX = r"C:\Users\a\AppData\Local\Roblox\Versions\version-0123456789abcdef"

# --- oyun denetimi --------------------------------------------------------------------------


@pytest.fixture
def reason(monkeypatch: pytest.MonkeyPatch) -> Callable[..., str]:
    """Verilen süreçlerin çalıştığı bir bilgisayarda ``game_running()``."""

    def ask(*paths: str, steam: int = 0, service: str = "stopped", screen: int = 5) -> str:
        def registry(key: str, name: str) -> tuple[object, int]:
            values = {(guard._STEAM_KEY, "RunningAppID"): steam}
            values[rf"{guard._STEAM_KEY}\Apps\730", "Name"] = "Counter-Strike 2"
            if (key, name) not in values:
                raise FileNotFoundError(name)
            return values[key, name], 1

        running = dict(enumerate([r"C:\Windows\explorer.exe", *paths]))
        names = {pid: path.split("\\")[-1].lower() for pid, path in running.items()}
        monkeypatch.setattr(guard, "_checked", (float("-inf"), ""))
        monkeypatch.setattr(guard, "_processes", lambda: names)
        # Klasörü yazılmamış süreç, yolu okunamayan süreçtir.
        monkeypatch.setattr(guard, "_process_path", lambda pid: running[pid] if "\\" in running[pid] else "")
        monkeypatch.setattr(guard, "_notification_state", lambda: screen)
        monkeypatch.setattr(psutil, "win_service_get", lambda name: SimpleNamespace(status=lambda: service))
        monkeypatch.setattr(guard.winreg, "OpenKey", lambda root, key: contextlib.nullcontext(key))
        monkeypatch.setattr(guard.winreg, "QueryValueEx", registry)
        return guard.game_running()

    return ask


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("faceitclient.exe", "FACEIT açık (faceitclient.exe)"),
        ("FACEITService.exe", "FACEIT açık (faceitservice.exe)"),
        ("vgc.exe", "Riot Vanguard açık (vgc.exe)"),
        ("EasyAntiCheat_EOS.exe", "EasyAntiCheat açık (easyanticheat_eos.exe)"),
        ("BEService.exe", "BattlEye açık (beservice.exe)"),
        ("EAAntiCheat.GameService.exe", "EA AntiCheat açık (eaanticheat.gameservice.exe)"),
        (LIBRARY + r"\Counter-Strike Global Offensive\game\bin\win64\cs2.exe", "oyun açık (cs2.exe)"),
        (r"C:\Program Files\Epic Games\Fortnite\Fortnite.exe", "oyun açık (fortnite.exe)"),
        (r"C:\Riot Games\League of Legends\LeagueClient.exe", "oyun açık (leagueclient.exe)"),
        (r"C:\XboxGames\Forza Horizon 5\Content\Forza.exe", "oyun açık (forza.exe)"),
        ("GameMon64.des", "nProtect GameGuard açık (gamemon64.des)"),
        ("SGuard64.exe", "AntiCheat Expert açık (sguard64.exe)"),
        (r"D:\Overwatch\_retail_\Overwatch.exe", "oyun açık (overwatch.exe)"),
        (r"C:\Program Files (x86)\Call of Duty\_retail_\cod.exe", "oyun açık (cod.exe)"),
        (r"D:\World of Warcraft\_classic_era_\WowClassic.exe", "oyun açık (wowclassic.exe)"),
        (ROBLOX + r"\RobloxPlayerBeta.exe", "Roblox açık (robloxplayerbeta.exe)"),
        (
            r"C:\Program Files\HoYoPlay\games\Genshin Impact game\GenshinImpact.exe",
            "oyun açık (genshinimpact.exe)",
        ),
        (r"C:\Battlestate Games\EFT\EscapeFromTarkov.exe", "oyun açık (escapefromtarkov.exe)"),
    ],
)
def test_open_game_closes_the_control(reason: Callable[..., str], path: str, expected: str) -> None:
    assert reason(STEAM, path) == expected


@pytest.mark.parametrize(
    "path",
    [
        "vgtray.exe",
        "steamservice.exe",
        r"C:\Program Files (x86)\Steam\bin\cef\cef.win64\steamwebhelper.exe",
        LIBRARY + r"\wallpaper_engine\wallpaper64.exe",
        LIBRARY + r"\Blender\blender.exe",
        r"C:\Program Files (x86)\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe",
        r"C:\Program Files\Epic Games\UE_5.4\Engine\Binaries\Win64\UnrealEditor.exe",
        r"C:\Riot Games\Riot Client\RiotClientServices.exe",
        r"C:\Users\a\Desktop\cs2.exe",
        r"C:\Program Files (x86)\Battle.net\Battle.net.exe",
        r"D:\World of Warcraft\World of Warcraft Launcher.exe",
        ROBLOX + r"\RobloxStudioBeta.exe",
        ROBLOX + r"\RobloxCrashHandler.exe",
        r"C:\Program Files\HoYoPlay\launcher\HYP.exe",
        r"C:\Battlestate Games\BsgLauncher\BsgLauncher.exe",
    ],
)
def test_launchers_and_other_programs_do_not(reason: Callable[..., str], path: str) -> None:
    assert reason(STEAM, path) == ""


def test_steam_reports_the_running_game(reason: Callable[..., str]) -> None:
    assert reason(STEAM, steam=730) == "oyun açık (Counter-Strike 2)"
    assert reason(STEAM, steam=12345) == "oyun açık (Steam numarası 12345)"
    assert reason(STEAM, steam=431960) == ""  # Wallpaper Engine
    assert reason(steam=730) == ""  # Steam kapalı: kayıtta kalmış eski sayı


def test_service_and_full_screen(reason: Callable[..., str]) -> None:
    assert reason(service="running") == "FACEIT açık (FACEITService hizmeti)"
    assert reason(screen=3) == "tam ekran oyun açık"
    assert reason(screen=2) == ""  # tam ekran video ya da sunum


def test_failed_check_closes_the_control(reason: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> None:
    assert reason() == ""

    def fail() -> dict[int, str]:
        raise OSError("olmadı")

    monkeypatch.setattr(guard, "_processes", fail)
    assert guard.game_running() == ""  # sonuç kısa süre saklanır
    monkeypatch.setattr(guard, "CACHE_SECONDS", -1.0)
    assert guard.game_running() == "oyun denetimi yapılamadı"


def test_missing_service_is_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not guard._service_runs("NeuroXYokBoyleBirHizmet")

    def deny(name: str) -> None:
        raise psutil.AccessDenied(1)

    monkeypatch.setattr(psutil, "win_service_get", deny)
    assert not guard._service_runs("FACEITService")


def test_reads_the_real_computer() -> None:
    processes = guard._processes()
    assert processes[os.getpid()] == psutil.Process().name().lower()
    assert guard._process_path(os.getpid()).lower().endswith("\\" + processes[os.getpid()])
    assert guard._process_path(3) == ""  # süreç numaraları dördün katıdır
    assert guard._notification_state() in range(1, 8)
    assert isinstance(guard.game_running(), str)


# --- acil durdurma --------------------------------------------------------------------------


@pytest.fixture
def stops(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[EmergencyStop]]:
    """Kullanıcının açık NeuroX'iyle çakışmasın diye gerçek kısayol yerine Ctrl+Alt+F24."""
    monkeypatch.setattr(guard, "_STOP_KEY", 0x87)
    made = [EmergencyStop(), EmergencyStop()]
    yield made
    for each in made:
        each.close()
    assert not [thread for thread in threading.enumerate() if thread.name == "neurox-acil-durdurma"]


def press_hotkey(stop: Hotkey) -> None:
    """Tuşa basmak yerine Windows'un yollayacağı iletiyi yollar."""
    assert guard._user32.PostThreadMessageW(stop._thread_id, guard._WM_HOTKEY, guard._HOTKEY_ID, 0)


def test_hotkey_calls_back_from_its_own_thread(stops: list[EmergencyStop]) -> None:
    called: list[str] = []
    done = threading.Semaphore(0)

    def on_stop() -> None:
        called.append(threading.current_thread().name)
        done.release()

    assert stops[0].start(on_stop)
    for _ in range(2):  # bir kez basılınca kısayol ölmez
        press_hotkey(stops[0])
        assert done.acquire(timeout=5)
    assert called == ["neurox-acil-durdurma"] * 2


def test_taken_hotkey_is_reported_and_released_on_close(stops: list[EmergencyStop]) -> None:
    first, second = stops
    assert first.start(lambda: None)
    assert not second.start(lambda: None)
    began = time.monotonic()
    first.close()
    first.close()
    assert time.monotonic() - began < 1
    assert second.start(lambda: None)
    assert second.start(lambda: None)  # yeniden başlatmak öncekini kapatır


def test_another_shortcut_works_beside_it(stops: list[EmergencyStop]) -> None:
    called: queue.Queue[str] = queue.Queue()
    show = Hotkey(0x86, "neurox-deneme")  # Ctrl+Alt+F23
    try:
        assert stops[0].start(lambda: called.put("dur"))
        assert show.start(lambda: called.put("göster"))
        for hotkey, expected in ((show, "göster"), (stops[0], "dur")):
            press_hotkey(hotkey)
            assert called.get(timeout=5) == expected
    finally:
        show.close()


def test_can_be_closed_by_the_callback(stops: list[EmergencyStop]) -> None:
    closed = threading.Event()

    def on_stop() -> None:
        stops[0].close()
        closed.set()

    assert stops[0].start(on_stop)
    thread = stops[0]._thread
    press_hotkey(stops[0])
    assert closed.wait(5)
    thread.join(5)
    assert not thread.is_alive()


# --- kullanıcının faresi --------------------------------------------------------------------


class Mouse:
    """Okunduğu her seferde sıradaki yerde olan imleç; sonuncusunda kalır."""

    def __init__(self, *places: tuple[int, int]) -> None:
        self.places = list(places)

    def __call__(self) -> tuple[int, int]:
        return self.places.pop(0) if len(self.places) > 1 else self.places[0]


def test_moved_mouse_halts() -> None:
    mouse = Mouse((10, 10))
    watch = UserWatch(mouse)
    watch.check()  # henüz bir yere götürülmedi
    watch.moved_to((10, 10))
    watch.check()
    mouse.places = [(14, 6)]  # titreme
    watch.check()
    for place in ((15, 10), (10, 5), (-900, 10)):
        mouse.places = [place]
        with pytest.raises(Halted, match="Kullanıcı fareyi oynattı"):
            watch.check()


def test_waits_until_the_mouse_is_still() -> None:
    watch = UserWatch(Mouse((0, 0), (5, 0), (9, 0), (9, 0)))
    began = time.perf_counter()
    watch.wait_until_still(threading.Event(), still=0.1)
    assert 0.18 <= time.perf_counter() - began < 1  # iki hareket, sonra 0,1 saniye sessizlik
    watch.check()

    began = time.perf_counter()
    watch.wait_until_still(threading.Event(), still=5)
    assert time.perf_counter() - began < 0.5  # imleç bıraktığımız yerde


def test_waiting_can_be_stopped_and_has_a_limit() -> None:
    moving = (place for number in range(10_000) for place in [(number, 0)])
    watch = UserWatch(lambda: next(moving))
    with pytest.raises(Halted, match="durmadı"):
        watch.wait_until_still(threading.Event(), limit=0.2)
    stop = threading.Event()
    threading.Timer(0.1, stop.set).start()
    began = time.monotonic()
    with pytest.raises(Halted, match="Durduruldu"):
        watch.wait_until_still(stop, limit=20)
    assert time.monotonic() - began < 2

    still = UserWatch(Mouse((1, 1)))
    still.moved_to((1, 1))
    with pytest.raises(Halted, match="Durduruldu"):
        still.wait_until_still(stop)


def test_unreadable_cursor_halts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard._user32, "GetCursorPos", lambda point: 0)
    with pytest.raises(Halted, match="kilitli"):
        guard.cursor_position()
