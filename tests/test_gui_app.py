"""``doti-pencere`` baştan sona: gerçek pencere, köprü ve sayfa bir arada (``hidden_desktop``)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from hidden_desktop import run_hidden

from doti.app.backend import Backend
from doti.app.errors import AppError
from doti.app.update import UpdateError
from doti.core.config import Settings, home_dir
from doti.core.paths import known_folder
from doti.gui import app
from doti.gui.shell import ShellError
from doti.gui.single import SingleInstance

_WHOLE = r"""
import json, os, socket, sys, threading, time, urllib.request
from pathlib import Path

folder = Path(__file__).resolve().parent / "iş ğ"  # geçici klasörün adı kısa (RUNNER~1) olabilir
folder.mkdir()
os.environ["DOTI_HOME"] = str(folder.with_name("ev"))
del os.environ["DOTI_DIL"]  # kullanıcıda yoktur: Python da sayfa da Windows'un dilinde açılır

from playwright.sync_api import sync_playwright
from doti.core import language
from doti.desktop import guard, windows
from doti.gui import app, shell

guard._STOP_KEY, shell._SHOW_KEY = 0x85, 0x84  # gerçek kısayollar kullanıcının açık Doti'sinde olabilir
made = []

class Bridge(app.Bridge):
    def __init__(self, *args):
        super().__init__(*args)
        made.append(self)

class Shell(app.Shell):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        made.append(self)

app.Bridge, app.Shell = Bridge, Shell
result = {}
with socket.create_server(("127.0.0.1", 0)) as free:
    port = free.getsockname()[1]

def until(find):
    limit = time.monotonic() + 15
    while time.monotonic() < limit:
        try:
            if found := find():
                return found
        except OSError:
            pass
        time.sleep(0.05)
    raise TimeoutError

def drive():
    until(lambda: urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read())
    with sync_playwright() as playwright:
        context = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}").contexts[0]
        # yavaş bilgisayarda kapı, pencerenin sayfasından önce açılır
        page = context.pages[0] if context.pages else context.wait_for_event("page", timeout=15_000)
        page.set_default_timeout(15_000)
        errors = []
        page.on("console", lambda message: message.type == "error" and errors.append(message.text))
        page.locator("dialog button").first.wait_for()
        result["language"] = page.locator("html").get_attribute("lang") == language.of_windows()
        os.environ["DOTI_DIL"] = "tr"  # aşağıdaki metinler Türkçedir, GitHub'ın Windows'u değil
        language.of_windows.cache_clear()
        page.evaluate("localStorage.setItem('dil', 'tr')")
        page.reload()  # cevap bekleyen soru yenilenen sayfada da çıkar
        page.locator("dialog button", has_text="Hayır").click()
        page.locator(".note", has_text="Yerel model kurulu değil").wait_for()
        result["folder"] = page.locator("#folder").get_attribute("aria-label") == f"Klasör: {folder}"
        handle = made[0]._form.Handle.ToInt64()
        made[0]._on_gui(made[0]._form.Close, wait=True)
        result["hidden"] = not windows._user32.IsWindowVisible(handle)
        app.run(folder)  # ikinci kez açılmak istendi
        result["woken"] = bool(until(lambda: windows._user32.IsWindowVisible(handle)))
        result["windows"] = len(made)
        result["errors"] = errors

def guide():
    try:
        drive()
    except Exception as error:
        result["failed"] = repr(error)
    finally:
        made[1].quit()

thread = threading.Thread(target=guide)
thread.start()
app.run(folder, debug_port=port)
thread.join()
result["left"] = [each.name for each in threading.enumerate() if each.name in ("ajan", "doti-tek-pencere")]
print("SONUÇ", json.dumps(result))
"""


def test_whole_window() -> None:
    found = json.loads(run_hidden(_WHOLE, web=True).split("SONUÇ ", 1)[1])
    assert found == {
        "language": True,
        "folder": True,
        "hidden": True,
        "woken": True,
        "windows": 2,  # bir köprü, bir kabuk: ikinci açılış yenisini kurmadı
        "errors": [],
        "left": [],
    }


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Windows'un küçük penceresinde gösterilenler."""
    shown: list[str] = []
    monkeypatch.setattr(app, "show_message", lambda _title, text: shown.append(text))
    return shown


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda home: (home / "doti.db").mkdir(), "doti.db"),
        (lambda home: write_settings(home, {"deny": ["Yazz(x)"]}), "Geçersiz izin kuralı"),
        (lambda home: write_settings(home, 5), "Ayar dosyası okunamadı"),
    ],
)
def test_failure_before_the_window_is_told(
    monkeypatch: pytest.MonkeyPatch, told: list[str], make: Callable[[Path], object], reason: str
) -> None:
    home_dir().mkdir(exist_ok=True)
    make(home_dir())
    monkeypatch.setattr(app.Shell, "run", lambda self: pytest.fail("pencere açıldı"))
    assert app.open_window(None) == 1
    assert reason in told[0]


def write_settings(home: Path, rules: object) -> None:
    (home / "ayarlar.json").write_text(json.dumps({"permissions": rules}), encoding="utf-8")


def test_window_failure_is_told(monkeypatch: pytest.MonkeyPatch, told: list[str]) -> None:
    def fail(self: object) -> None:
        raise ShellError("WebView2 yok.")

    monkeypatch.setattr(app.Shell, "run", fail)
    monkeypatch.setattr(Backend, "open", no_model)
    assert app.open_window(None) == 1
    assert told == ["WebView2 yok."]


async def no_model(*_args: object, **_kw: object) -> None:
    raise AppError("Model yok.")


def test_stuck_work_does_not_keep_it_open(monkeypatch: pytest.MonkeyPatch) -> None:
    picking, stuck, ended = threading.Event(), threading.Event(), threading.Event()
    codes: list[int] = []

    def exit_process(code: int) -> None:
        codes.append(code)
        stuck.set()  # gerçekte süreç burada biter

    def use(shell: app.Shell) -> None:
        shell._on_message('{"type": "ready"}')
        while not picking.wait(0.05):  # açılış işi bitince kabul edilir
            shell._on_message('{"type": "pick_folder"}')
        for _ in range(2):  # sabırsız kullanıcı "Çık"a iki kez basar
            shell._on_exit()
        assert ended.wait(10)

    def pick_folder(shell: app.Shell, start: Path) -> None:
        picking.set()
        stuck.wait(10)

    monkeypatch.setattr(app, "_CLOSING", 0.3)
    monkeypatch.setattr(app.os, "_exit", exit_process)
    monkeypatch.setattr(app.Shell, "run", use)
    monkeypatch.setattr(app.Shell, "close", lambda self: ended.set())
    monkeypatch.setattr(app.Shell, "pick_folder", pick_folder)
    monkeypatch.setattr(Backend, "open", no_model)
    app.run()
    assert codes == [1]


class FakeSetup:
    reopen = False

    def __init__(self, seen: list[str]) -> None:
        self.seen = seen

    def start(self) -> None:
        self.seen.append("kurulum")
        if "bozuk" in self.seen:
            raise UpdateError("Başlamadı.")


@pytest.fixture
def leaving(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Pencere açılır açılmaz kapanır; olanların sırası."""
    seen: list[str] = []

    def quit_bridge(bridge: app.Bridge, *, may_update: bool = False) -> None:
        seen.append("çık" if may_update else "kapan")
        if may_update:
            bridge.setup = FakeSetup(seen)  # type: ignore[assignment]
        leave(bridge)

    def close(instance: SingleInstance) -> None:
        seen.append("tek pencere kilidi")
        release(instance)

    leave, release = app.Bridge.quit, app.SingleInstance.close
    monkeypatch.setattr(app.Bridge, "quit", quit_bridge)
    monkeypatch.setattr(app.SingleInstance, "close", close)
    monkeypatch.setattr(app.Shell, "close", lambda self: None)
    monkeypatch.setattr(Backend, "open", no_model)
    return seen


def test_update_starts_only_after_everything_is_closed(
    monkeypatch: pytest.MonkeyPatch, leaving: list[str], told: list[str]
) -> None:
    monkeypatch.setattr(app.Shell, "run", lambda shell: shell.leave())
    assert app.open_window(None) == 0
    assert leaving == ["çık", "kapan", "tek pencere kilidi", "kurulum"]

    leaving[:] = ["bozuk"]
    assert app.open_window(None) == 0 and told == []  # kullanıcı yalnızca çıkmak istemişti
    monkeypatch.setattr(FakeSetup, "reopen", True)
    assert app.open_window(None) == 1 and told == ["Başlamadı."]


def test_update_does_not_start_while_windows_is_closing(
    monkeypatch: pytest.MonkeyPatch, leaving: list[str]
) -> None:
    monkeypatch.setattr(app.Shell, "run", lambda shell: None)
    assert app.open_window(None) == 0
    assert leaving == ["kapan", "tek pencere kilidi"]


def test_program_ends_without_the_slow_goodbye(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ended: list[int] = []
    monkeypatch.setattr(app.os, "_exit", ended.append)
    monkeypatch.setattr(app, "open_window", lambda folder: 3 if folder == tmp_path else 0)
    monkeypatch.setattr(app.sys, "argv", ["doti-pencere", "--klasor", str(tmp_path)])
    app.main()
    assert ended == [3]


def test_folder(tmp_path: Path) -> None:
    asked, remembered, gone = tmp_path / "istenen", tmp_path / "son", tmp_path / "silinmiş"
    asked.mkdir()
    remembered.mkdir()
    settings = Settings(window_folder=str(remembered))
    assert app._folder(settings, asked) == asked.resolve()
    assert app._folder(settings, gone) == remembered.resolve()
    assert app._folder(Settings(window_folder=str(gone)), None) == known_folder("Masaüstü")
