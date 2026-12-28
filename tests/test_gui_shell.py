"""Gerçek pencere ve gerçek WebView2, kullanıcının görmediği bir masaüstünde (``hidden_desktop``)."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from hidden_desktop import run_hidden

from doti.gui.shell import _DARK, _LIGHT, _background
from doti.gui.single import SingleInstance

_PAGE = """<!doctype html><meta charset="utf-8"><title>Deneme</title>
<select><option>bir<option>iki</select>
<script>
const say = message => chrome.webview.postMessage(message)
const add = (tag, rest) => document.body.appendChild(Object.assign(document.createElement(tag), rest))
const seen = () => new Promise(done => setTimeout(() => done(document.visibilityState), 200))
chrome.webview.addEventListener('message', async ({data}) => {
  if ('echo' in data) return say(data)
  try { say({value: await eval(data.run) ?? null}) } catch (error) { say({value: error.name}) }
})
say({ready: typeof window.pywebview})
</script>"""

_HIDDEN = r"""
import ctypes, json, os, queue, threading, time
from pathlib import Path
import psutil

# Başka bir programın kurduğu değişken, izin penceresine hata ayıklama kapısı açamamalı.
os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = "--remote-debugging-port=48123"

from doti.desktop import guard, windows
from doti.gui import shell as module

user32 = windows._user32
# Gerçek kısayollar açık bir Doti'de olabilir. Her test dosyası başka tuş alır, birlikte koşarlar.
guard._STOP_KEY, module._SHOW_KEY = 0x83, 0x82
page = Path(__file__).parent / "sayfa ğ"
page.mkdir()
(page / "index.html").write_text(PAGE, encoding="utf-8")
result = {}

class Trial:
    def __init__(self, work, port=None):
        self.inbox, self.calls = queue.Queue(), []
        on_stop, on_exit = (lambda: self.calls.append("dur")), (lambda: self.calls.append("çık"))
        # Kapanmakta olan tarayıcı süreci, aynı klasörü başka ayarla açtırmaz.
        data = page.with_name(f"veri {port}")
        self.shell = module.Shell(page, data, self.receive, on_stop, on_exit, port)
        thread = threading.Thread(target=self.guide, args=(work,))
        thread.start()
        self.error = ""
        try:
            self.shell.run()
        except module.ShellError as error:
            self.error = str(error)
        self.returned = time.monotonic()
        thread.join()

    def guide(self, work):
        try:
            self.ready = self.inbox.get(timeout=20)["ready"]
            self.keys = [self.shell.stop_key, self.shell.show_key]
            self.handle = self.shell._form.Handle.ToInt64()
            work(self)
        finally:
            self.asked = time.monotonic()
            self.shell.close()
            self.shell.close()  # kapanırken gelen ikinci istek pencereyi kilitlememeli

    def receive(self, text):
        if "patla" in text:
            raise ValueError(text)
        self.inbox.put(json.loads(text))

    def gui(self, work):
        done = []
        self.shell._on_gui(lambda: done.append(work()), wait=True)
        return done[0]

    def ask(self, script):
        self.shell.post(json.dumps({"run": script}))
        return self.inbox.get(timeout=10)["value"]

    def echo(self, value):
        self.shell.post(json.dumps({"echo": value}))
        return self.inbox.get(timeout=10)["echo"] == value

    def browser(self):
        return psutil.Process(self.gui(lambda: self.shell._core.BrowserProcessId))

    def is_shown(self):
        return bool(user32.IsWindowVisible(self.handle))

def shown_windows():
    classes = {each: windows._text(user32.GetClassNameW, each) for each in windows._shown_handles()}
    return {each for each, name in classes.items() if not name.startswith("UAC")}  # Windows'un göstergesi

def until(find):
    limit = time.monotonic() + 10
    while not (found := find()) and time.monotonic() < limit:
        time.sleep(0.02)
    return found

def debug_ports(trial):
    return [each for each in trial.browser().cmdline() if "debugging" in each]

# --- olağan kullanım ---

def talk(trial):
    texts = ["ĞÜŞİÖÇ ğüşıöç 🎉 \u2028 </script>", None, 1.5], "ğ🎉ı\n" * 260_000
    result["echo"] = [trial.echo(text) for text in texts]
    for number in range(200):
        trial.shell.post(json.dumps({"echo": number}))
    result["order"] = [trial.inbox.get(timeout=10)["echo"] for _ in range(200)] == list(range(200))
    trial.ask("say({patla: 'anahtar-123'})")
    result["after error"] = trial.ask("1 + 1")

ESCAPES = {
    "adres": "location.href = 'https://kotu.example/'",
    "benzer adres": "location.href = 'https://doti.example.kotu.example/'",
    "şifresiz": "location.href = 'http://doti.example/index.html'",
    "program": "location.href = 'doti-deneme:x'",
    "yeni pencere": "window.open('https://kotu.example/')",
    "yeni pencereden program": "window.open('doti-deneme:x')",
    "çerçeve": "add('iframe', {src: 'https://kotu.example/'})",
    "çerçeveden program": "add('iframe', {src: 'doti-deneme:x'})",
    "indirme": "add('a', {href: URL.createObjectURL(new Blob(['x'])), download: 'doti.txt'}).click()",
}
REQUESTS = {
    "bildirim": "Notification.requestPermission()",
    "pano": "navigator.clipboard.readText().then(() => 'okundu')",
    "mikrofon": "navigator.mediaDevices.getUserMedia({audio: true}).then(() => 'açıldı')",
    "kutu": "confirm('x')",
}

def escape(trial):
    seen, before = [], shown_windows()
    def watch():
        core = trial.shell._core  # sonradan eklenen işleyici, bizimkinin kararını görür
        core.NavigationStarting += lambda _, args: seen.append(args.Cancel)
        core.FrameNavigationStarting += lambda _, args: seen.append(args.Cancel)
        core.NewWindowRequested += lambda _, args: seen.append(args.Handled)
        core.DownloadStarting += lambda _, args: seen.append(args.Cancel)
    trial.gui(watch)
    result["escapes"] = {}
    for name, script in ESCAPES.items():
        seen.clear()
        trial.ask(f"{script}; 1")
        until(lambda: seen)
        result["escapes"][name] = seen == [True] and trial.ask("document.URL")
    result["requests"] = {name: trial.ask(script) for name, script in REQUESTS.items()}
    result["new windows"] = len(shown_windows() - before)

def open_menu(trial):
    before = shown_windows()
    show = {"expression": "document.querySelector('select').showPicker()", "userGesture": True}
    trial.gui(lambda: trial.shell._core.CallDevToolsProtocolMethodAsync("Runtime.evaluate", json.dumps(show)))
    menu = until(lambda: shown_windows() - before)
    result["menu"] = [len(menu), menu <= windows.own_windows(), windows.window(menu.pop()).program]
    trial.ask("document.querySelector('select').remove()")

def hide(trial):
    user32.PostMessageW(trial.handle, 0x112, 0xF060, 0)  # kapatma düğmesi
    until(lambda: not trial.is_shown())
    result["closed"] = [trial.is_shown(), trial.ask("seen()")]
    trial.shell.show()
    until(trial.is_shown)
    result["shown"] = [trial.is_shown(), trial.ask("seen()")]
    user32.ShowWindow(trial.handle, 3)  # ekranı kaplasın, sonra küçülsün
    user32.ShowWindow(trial.handle, 6)
    trial.shell.show()
    until(lambda: not user32.IsIconic(trial.handle))
    result["restored"] = [bool(user32.IsIconic(trial.handle)), bool(user32.IsZoomed(trial.handle))]

def notify(trial):
    # Gizli masaüstünde önde duran pencere olmaz, görünende de önde bizimki durabilir.
    shell, balloons, foreground = trial.shell, [], module._user32.GetForegroundWindow
    balloon, shell._balloon = shell._balloon, lambda *text: balloons.append(text) or balloon(*text)
    pretend = lambda read: trial.gui(lambda: setattr(module._user32, "GetForegroundWindow", read))
    pretend(lambda: 0)
    shell.notify("Başlık", "arkada")
    pretend(lambda: trial.handle)
    shell.notify("Başlık", "önde")
    shell.toggle()
    pretend(foreground)
    result["toggled"] = [trial.is_shown()]
    shell.toggle()
    trial.gui(lambda: None)
    result["toggled"].append(trial.is_shown())
    result["balloons"] = balloons

def pick(trial):
    picked = []
    for button in (1, 2):  # Klasör Seç, İptal
        picker = threading.Thread(target=lambda: picked.append(trial.shell.pick_folder(page)))
        picker.start()
        box = until(lambda: [each for each in shown_windows() if windows.owner_of(each) == trial.handle])
        time.sleep(0.5)
        user32.PostMessageW(box[0], 0x111, button, 0)
        picker.join(10)
    result["picked"] = [picked[0].samefile(page), picked[1]]  # biri kısa adla (RUNNER~1) yazılmış olabilir

def paint(trial):
    dark = "matchMedia('(prefers-color-scheme: dark)').matches"
    result["themes"] = []
    for theme in ("koyu", "açık", "sistem"):  # sayfa yeni temayı biraz sonra öğrenir
        trial.shell.set_theme(theme)
        is_dark = module._background(theme) == module._DARK
        result["themes"].append(until(lambda: trial.ask(dark) == is_dark))

def use_tray(trial):
    for item in list(trial.shell._tray.ContextMenuStrip.Items)[1:]:
        trial.gui(item.PerformClick)
    result["tray"] = [trial.calls, trial.ask("1 + 1")]  # Çık, pencereyi kendisi kapatmaz

def use(trial):
    result["ports"] = [debug_ports(trial)]
    for work in (talk, escape, open_menu, hide, notify, pick, paint, use_tray):
        work(trial)

trial = Trial(use)
result["start"] = [trial.ready, trial.keys, trial.error]
result["closed in"] = trial.returned - trial.asked
result["tray left"] = trial.shell._tray.Visible
trial.shell.post("{}")
trial.shell.show()
result["no window"] = trial.shell.pick_folder(page)

# --- çöken süreçler ---

def crash(trial):
    result["ports"].append(debug_ports(trial))
    module._CRASH_SECONDS = 0
    next(each for each in trial.browser().children() if "--type=renderer" in each.cmdline()).kill()
    result["page back"] = [trial.inbox.get(timeout=10), trial.ask("1 + 1")]
    trial.browser().kill()
    result["browser back"] = [trial.inbox.get(timeout=20), trial.ask("1 + 1")]
    trial.ask("location.href = 'https://kotu.example/'")
    result["still ours"] = trial.ask("document.URL")
    module._CRASH_SECONDS = 1000
    trial.browser().kill()
    until(lambda: trial.shell._error)

result["crash"] = Trial(crash, port=48124).error

# --- Windows kapanırken ---

def shut_down(trial):
    result["fits"] = trial.gui(lambda: is_whole(trial.shell._form))
    answer, result["shutdown"] = ctypes.c_size_t(), []
    for message, sure in ((0x11, 0), (0x16, 1)):  # WM_QUERYENDSESSION, WM_ENDSESSION
        user32.SendMessageTimeoutW(trial.handle, message, sure, 0, 2, 5000, ctypes.byref(answer))
        result["shutdown"].append(answer.value)
    until(lambda: not user32.IsWindow(trial.handle))
    result["shutdown"].append(bool(user32.IsWindow(trial.handle)))

def is_whole(form):
    from System.Windows.Forms import Screen
    return Screen.FromControl(form).WorkingArea.Contains(form.Bounds)

module._SIZE = 9000, 9000  # ekrana sığmayan pencere
Trial(shut_down)

# --- WebView2 yokken ---

from webview.platforms import winforms
winforms.is_chromium = False
try:
    module.Shell(page, page, print, print, print).run()
except module.ShellError as error:
    result["missing"] = str(error)
print("SONUÇ" + json.dumps(result))
"""


@pytest.fixture(scope="module")
def output() -> str:
    return run_hidden(f"PAGE = {_PAGE!r}\n{_HIDDEN}", web=True)


@pytest.fixture(scope="module")
def seen(output: str) -> dict:
    return json.loads(output.split("SONUÇ")[1])


def test_opens_with_working_shortcuts(seen: dict) -> None:
    python_in_page, keys, error = seen["start"]
    assert python_in_page == "undefined"  # pywebview'in nesnesi sayfaya konmadı
    assert keys == ["Ctrl+Alt+Esc", "Ctrl+Alt+N"]
    assert error == ""


def test_chosen_theme_reaches_the_page(seen: dict) -> None:
    assert seen["themes"] == [True, True, True]
    assert [_background("koyu"), _background("açık")] == [_DARK, _LIGHT]


def test_messages_arrive_whole_and_in_order(seen: dict) -> None:
    assert seen["echo"] == [True, True]
    assert seen["order"]


def test_faulty_callback_is_survived_without_printing_the_message(seen: dict, output: str) -> None:
    assert seen["after error"] == 2
    assert "ValueError" in output
    assert "anahtar-123" not in output


def test_page_cannot_leave(seen: dict) -> None:
    assert len(seen["escapes"]) == 9
    assert set(seen["escapes"].values()) == {"https://doti.example/index.html"}, seen["escapes"]
    assert seen["new windows"] == 0


def test_page_gets_no_permission(seen: dict) -> None:
    microphone = seen["requests"].pop("mikrofon")
    assert microphone in ("NotAllowedError", "NotFoundError")  # ikincisi: bilgisayarda mikrofon yok
    assert seen["requests"] == {"bildirim": "denied", "pano": "NotAllowedError", "kutu": False}


def test_debug_port_is_opened_only_by_the_parameter(seen: dict) -> None:
    assert seen["ports"] == [[], ["--remote-debugging-port=48124"]]


def test_page_menus_are_own_windows(seen: dict) -> None:
    assert seen["menu"] == [1, True, "msedgewebview2.exe"]


def test_close_button_hides_and_show_brings_back(seen: dict) -> None:
    assert seen["closed"] == [False, "hidden"]
    assert seen["shown"] == [True, "visible"]
    assert seen["restored"] == [False, True]  # küçültülmeden önce ekranı kaplıyordu
    assert seen["toggled"] == [False, True]


def test_notifies_only_when_not_in_front(seen: dict) -> None:
    assert seen["balloons"] == [["Başlık", "arkada"]]


def test_picks_a_folder(seen: dict) -> None:
    assert seen["picked"] == [True, None]
    assert seen["no window"] is None


def test_whole_window_is_on_a_small_screen(seen: dict) -> None:
    assert seen["fits"]


def test_only_close_ends_it(seen: dict) -> None:
    assert seen["tray"] == [["dur", "çık"], 2]
    assert seen["closed in"] < 2
    assert not seen["tray left"]


def test_crashed_page_returns_unless_it_keeps_crashing(seen: dict) -> None:
    back = [{"ready": "undefined"}, 2]
    assert (seen["page back"], seen["browser back"]) == (back, back)
    assert seen["still ours"] == "https://doti.example/index.html"
    assert "üst üste çöktü" in seen["crash"]


def test_windows_shutdown_is_not_blocked(seen: dict) -> None:
    assert seen["shutdown"] == [1, 0, False]


def test_missing_webview_is_explained(seen: dict) -> None:
    assert "WebView2 Runtime" in seen["missing"]


# --- tek pencere ----------------------------------------------------------------------------


def test_second_start_wakes_the_first(tmp_path: Path) -> None:
    woken = threading.Semaphore(0)
    first = SingleInstance(tmp_path)
    code = (
        "import sys; from pathlib import Path; from doti.gui.single import SingleInstance;"
        "other = SingleInstance(Path(sys.argv[1])); print(other.first, other.wake()); other.close()"
    )
    try:
        assert first.first
        same_folder = str(tmp_path).upper() + "\\."
        ran = subprocess.run(
            [sys.executable, "-c", code, same_folder], capture_output=True, text=True, timeout=30
        )
        assert ran.stdout.split() == ["False", "True"], ran.stderr
        first.listen(woken.release)  # dinlemeden önce gelen istek de kaybolmaz
        assert woken.acquire(timeout=5)
        SingleInstance(tmp_path).wake()
        assert woken.acquire(timeout=5)
    finally:
        first.close()


def test_each_folder_has_its_own_window(tmp_path: Path) -> None:
    first, other = SingleInstance(tmp_path / "a"), SingleInstance(tmp_path / "b")
    assert first.first
    assert other.first
    again = SingleInstance(tmp_path / "a")
    assert not again.first
    first.listen(lambda: None)
    began = time.monotonic()
    first.close()
    first.close()
    assert time.monotonic() - began < 1
    after = SingleInstance(tmp_path / "a")  # kapanmamış ikinci süreç, yeni pencereyi engellemez
    assert after.first
    for each in (other, again, after):
        each.close()
    assert not [thread for thread in threading.enumerate() if thread.name == "doti-tek-pencere"]
