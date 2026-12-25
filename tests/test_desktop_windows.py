from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import psutil
import pytest
from hidden_desktop import run_hidden

from neurox.desktop import windows
from neurox.desktop.types import Box, Window

# Gizli masaüstünde kendi pencerelerini açıp ne okunduğunu yazar.
_HIDDEN = r"""
import json
from ctypes import wintypes
from neurox.desktop import windows

user32 = ctypes.WinDLL("user32")
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *[ctypes.c_int] * 4,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.FindWindowExW.restype = wintypes.HWND
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
for name in ("EnableWindow", "ShowWindow"):
    getattr(user32, name).argtypes = [wintypes.HWND, ctypes.c_int]
user32.DestroyWindow.argtypes = [wintypes.HWND]
ctypes.WinDLL("comctl32").InitCommonControls()

class WindowClass(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("proc", ctypes.c_void_p), ("extra", ctypes.c_int * 2),
                ("instance", wintypes.HINSTANCE), ("icon", wintypes.HICON), ("cursor", wintypes.HANDLE),
                ("brush", wintypes.HBRUSH), ("menu", wintypes.LPCWSTR), ("name", wintypes.LPCWSTR)]

procedure = ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p)
for name in ("Deneme", "ConsoleWindowClass", "Progman"):
    assert user32.RegisterClassW(ctypes.byref(WindowClass(proc=procedure.value, name=name)))

FRAME, POPUP, VISIBLE = 0xCF0000, 0x80000000, 0x10000000
CLICK_THROUGH, TOOL = 0x80020, 0x80

def create(title, owner=None, class_name="Deneme", style=FRAME | VISIBLE, ex=0, box=(100, 100, 400, 300)):
    handle = user32.CreateWindowExW(ex, class_name, title, style, *box, owner, None, None, None)
    assert handle, (title, ctypes.get_last_error())
    return handle

def titles(found):
    return [each.title or each.class_name for each in found]

result = {}
main = create("ana")
result["at"] = windows.window_at(windows.window(main).box.center) == main
create("", box=(100, 100, 300, 300))
create("görünmez", style=FRAME)
create("araç", style=FRAME | VISIBLE, ex=TOOL)
create("kutusuz", style=POPUP | VISIBLE, box=(10, 10, 0, 0))
create("arkası tıklanan", style=POPUP | VISIBLE, ex=CLICK_THROUGH)
create("konsol", class_name="ConsoleWindowClass")
create("Program Manager", class_name="Progman")
result["list"] = [each.title for each in windows.list_windows()]
result["console"] = [each.program for each in windows.list_windows() if each.title == "konsol"]
result["box"] = [windows.window(form).box.width, windows.window(form).box.height]
result["form"] = [windows.window(form).title, windows.window(form).program, windows.window(form).minimized]
result["own"] = [main in windows.own_windows(), form in windows.own_windows()]
result["alone"] = [titles(windows.popups(main)), windows.dialog_of(main)]

dialog = create("Kaydet", main, box=(150, 150, 200, 200))
nested = create("Üzerine yazılsın mı?", dialog, box=(160, 160, 200, 200))
create("ipucu", main, "tooltips_class32", POPUP | VISIBLE)
create("", main, style=POPUP | VISIBLE, box=(100, 100, 400, 4))
create("", None, "ComboLBox", POPUP | VISIBLE, box=(200, 200, 100, 100))
other = create("öbür pencere")
create("", other, "ComboLBox", POPUP | VISIBLE, box=(300, 300, 100, 100))
result["popups"] = titles(windows.popups(main))
result["other"] = titles(windows.popups(other))
user32.EnableWindow(main, False)
user32.EnableWindow(dialog, False)
result["nested"] = windows.dialog_of(main).title
user32.DestroyWindow(nested)
user32.EnableWindow(dialog, True)
result["dialog"] = windows.dialog_of(main).title
user32.DestroyWindow(dialog)
result["gone"] = windows.window(dialog)
user32.ShowWindow(other, 0)
result["unowned"] = windows.dialog_of(main) is not None
user32.EnableWindow(main, True)

user32.ShowWindow(main, 6)
small = windows.window(main)
listed = [each.handle for each in windows.list_windows()]
result["minimized"] = [small.minimized, small.box.is_empty, main in listed]

button = user32.FindWindowExW(form, None, None, "İletişim kutusu aç")
user32.PostMessageW(button, 0xF5, 0, 0)  # BM_CLICK
until = time.monotonic() + 10
while not (box := windows.dialog_of(form)) and time.monotonic() < until:
    time.sleep(0.05)
result["message box"] = [box.title, box.class_name, titles(windows.popups(form))]

below = create("alttaki", box=(100, 100, 400, 300))
area = windows.window(below).box
create("kendi kutusu", below, box=(150, 150, 200, 200))
create("ipucu", below, "tooltips_class32", POPUP | VISIBLE, box=(150, 150, 50, 50))
create("", None, "ComboLBox", POPUP | VISIBLE, box=(200, 200, 100, 100))
result["not covered"] = windows.covering(below, area)
create("örten", style=POPUP | VISIBLE, box=(120, 120, 50, 50))
create("arkası tıklanan örten", style=POPUP | VISIBLE, ex=CLICK_THROUGH, box=(120, 120, 50, 50))
create("görünmez örten", style=POPUP, box=(120, 120, 50, 50))
create("uzaktaki", style=POPUP | VISIBLE, box=(900, 600, 50, 50))
cover = lambda area: [windows.window(each).title for each in windows.covering(below, area)]
result["covered"] = [cover(area), cover(windows.Box(300, 300, 350, 350))]

# form bizimki olsaydı: kendi sayfamızın açtığı listeler de başka süreçtendir, sahipleri penceremizdir.
windows._host_pids = lambda: {_form.pid}
opened = create("başka süreçten", form)
result["own"] += [opened in windows.own_windows(), main in windows.own_windows()]

result["hung"] = [windows.is_hung(form), windows.is_hung(main), windows.is_hung(999_999)]
import psutil
program = psutil.Process(_form.pid)
program.suspend()
try:
    began = time.monotonic()
    result["frozen"] = [windows.is_hung(form), windows.activate(form)]
    result["frozen for"] = time.monotonic() - began
finally:
    program.resume()
print(json.dumps(result))
"""


@pytest.fixture(scope="module")
def seen() -> dict:
    return json.loads(run_hidden(_HIDDEN, form=True))


def test_lists_only_what_the_user_sees(seen: dict) -> None:
    assert set(seen["list"]) == {"ana", "konsol", "NeuroX form denemesi"}


def test_reads_one_window(seen: dict) -> None:
    title, program, minimized = seen["form"]
    assert (title, program, minimized) == ("NeuroX form denemesi", "powershell.exe", False)
    assert min(seen["box"]) >= 420
    assert seen["at"]
    assert seen["gone"] is None
    assert seen["minimized"] == [True, True, True]


def test_any_program_in_a_console_is_a_terminal(seen: dict) -> None:
    assert seen["console"] == ["conhost.exe"]
    assert "conhost.exe" in windows.TERMINALS


def test_popups_belong_to_their_window(seen: dict) -> None:
    assert seen["alone"] == [[], None]
    assert set(seen["popups"]) == {"Kaydet", "Üzerine yazılsın mı?", "ComboLBox"}
    assert seen["popups"].index("Üzerine yazılsın mı?") < seen["popups"].index("Kaydet")
    assert seen["other"] == ["ComboLBox", "ComboLBox"]


def test_finds_the_dialog_that_locks_the_window(seen: dict) -> None:
    assert seen["nested"] == "Üzerine yazılsın mı?"
    assert seen["dialog"] == "Kaydet"
    assert seen["unowned"]
    assert seen["message box"] == ["Onay", "#32770", ["Onay"]]


def test_finds_what_stands_over_a_window(seen: dict) -> None:
    assert seen["not covered"] == []  # kendi kutusu, ipucu ve açılır listesi örtmez
    assert seen["covered"] == [["örten"], []]


def test_frozen_program_is_noticed_quickly(seen: dict) -> None:
    assert seen["hung"] == [False, False, False]
    assert seen["frozen"] == [True, False]
    assert seen["frozen for"] < 1


def test_own_windows_are_those_of_the_process_and_its_hosts(
    seen: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert seen["own"] == [True, False, True, False]
    chain = ["python.exe", "pwsh.exe", "WindowsTerminal.exe", "explorer.exe", "winlogon.exe"]
    parents = [SimpleNamespace(pid=pid, name=lambda name=name: name) for pid, name in enumerate(chain, 1)]
    monkeypatch.setattr(psutil.Process, "parents", lambda self: parents)
    assert windows._host_pids.__wrapped__() == {os.getpid(), 1, 2, 3}


def test_store_app_is_named_after_the_program_inside(monkeypatch: pytest.MonkeyPatch) -> None:
    frame, content = 5, 77
    monkeypatch.setattr(windows, "_pid", {frame: 4, content: os.getpid()}.get)
    monkeypatch.setattr(windows, "_text", lambda read, handle: "ApplicationFrameWindow")
    monkeypatch.setattr(windows._user32, "FindWindowExW", lambda *_: content)
    found = windows.window(frame)
    assert found is not None
    assert (found.pid, found.program) == (os.getpid(), psutil.Process().name().lower())


@pytest.mark.parametrize(("contents", "known"), [([77], True), ([], False), ([77, 88], False)])
def test_minimized_store_app_keeps_its_name(
    monkeypatch: pytest.MonkeyPatch, contents: list[int], known: bool
) -> None:
    """Küçültülünce içerik çerçeveden ayrılır; başka programın penceresi sanılıp izni yeniden sorulurdu."""
    frame, host = 5, os.getppid()

    def find(parent: int | None, after: int | None, _class: str, title: str | None) -> int | None:
        if parent is not None:
            return None
        assert title  # başlıksız aransaydı her mağaza uygulaması bulunurdu
        left = contents[contents.index(after) + 1 :] if after else contents
        return left[0] if left else None

    monkeypatch.setattr(windows, "_pid", {frame: host, 77: os.getpid(), 88: host}.get)
    monkeypatch.setattr(windows, "_text", lambda read, handle: "ApplicationFrameWindow")
    monkeypatch.setattr(windows._user32, "FindWindowExW", find)
    found = windows.window(frame)
    assert found is not None
    assert found.pid == (os.getpid() if known else host)


def test_closed_window_and_empty_place() -> None:
    assert windows.window(0) is None
    assert windows.popups(0) == []
    assert windows.dialog_of(0) is None
    assert windows.window_at((-99999, -99999)) == 0
    assert not windows.activate(0)


def test_thread_dpi_is_restored() -> None:
    before = windows._user32.GetThreadDpiAwarenessContext()
    with windows.physical_pixels():
        assert windows._user32.GetThreadDpiAwarenessContext() != before
    assert windows._user32.GetThreadDpiAwarenessContext() == before


class FakeUser32:
    """Öne getirme iznini verip vermediği seçilebilen Windows. 1: hedef, 9: o anda öndeki pencere."""

    def __init__(self, allow: str = "always", minimized: bool = False, hung: int = 0) -> None:
        self.allow, self.minimized, self.hung = allow, minimized, hung
        self.front, self.attached = 9, False
        self.calls: list[str] = []

    def IsWindow(self, handle: int) -> bool:
        return handle in (1, 2, 9)

    def IsIconic(self, handle: int) -> bool:
        return self.minimized

    def IsHungAppWindow(self, handle: int) -> bool:
        return handle == self.hung

    def SendMessageTimeoutW(self, handle: int, *_: object) -> bool:
        return handle != self.hung

    def GetForegroundWindow(self) -> int:
        return self.front

    def GetWindowThreadProcessId(self, handle: int, pid: object) -> int:
        return handle * 100

    def ShowWindowAsync(self, handle: int, command: int) -> None:
        self.calls.append(f"show {command}")
        self.minimized = False

    def SetForegroundWindow(self, handle: int) -> None:
        self.calls.append(f"front {handle}")
        if self.allow == "always" or (self.allow == "attached" and self.attached):
            self.front = handle

    def SetWindowPos(self, handle: int, after: object, *place: int) -> None:
        assert place == (0, 0, 0, 0, 0x4003)  # yeri ve boyu değişmez, yanıtı beklenmez
        self.calls.append("top")

    def AttachThreadInput(self, mine: int, thread: int, attach: bool) -> bool:
        assert thread == 900
        self.attached = attach
        self.calls.append("attach" if attach else "detach")
        return True


@pytest.fixture
def pretend(monkeypatch: pytest.MonkeyPatch):
    def install(dialog: int = 0, **options: object) -> FakeUser32:
        fake = FakeUser32(**options)
        monkeypatch.setattr(windows, "_user32", fake)
        box = Window(dialog, "Onay", "a.exe", "#32770", 1, Box(0, 0, 9, 9)) if dialog else None
        monkeypatch.setattr(windows, "dialog_of", lambda handle: box)
        return fake

    return install


def test_activate(pretend) -> None:
    fake = pretend()
    assert windows.activate(1)
    assert windows.activate(1)  # zaten önde
    assert fake.calls == ["front 1"]

    fake = pretend(minimized=True)
    assert windows.activate(1)
    assert fake.calls == ["show 9", "front 1"]

    fake = pretend(dialog=2)
    assert windows.activate(1)
    assert fake.front == 2


def test_activate_shares_the_right_of_the_front_window(pretend) -> None:
    fake = pretend(allow="attached")
    assert windows.activate(1, timeout=0.1)
    assert fake.calls == ["front 1", "attach", "top", "front 1", "detach"]


def test_activate_reports_failure_in_time(pretend) -> None:
    fake = pretend(allow="never", hung=9)
    began = time.monotonic()
    assert not windows.activate(1, timeout=0.2)
    assert 0.2 <= time.monotonic() - began < 1
    assert fake.calls == ["front 1"]  # donmuş pencereye bağlanılmadı


def test_frozen_window_is_not_brought_to_the_front(pretend) -> None:
    for minimized in (False, True):
        fake = pretend(allow="attached", hung=1, minimized=minimized)
        assert not windows.activate(1)
        assert fake.calls == []


@pytest.mark.parametrize(
    ("mine", "theirs", "blocked"),
    [
        (False, True, True),
        (False, None, True),
        (False, False, False),
        (True, True, False),
        (True, None, False),
    ],
)
def test_elevation(monkeypatch: pytest.MonkeyPatch, mine: bool, theirs: bool | None, blocked: bool) -> None:
    monkeypatch.setattr(windows, "_has_admin_token", {os.getpid(): mine, 1: theirs}.get)
    assert windows.is_elevated(1) is blocked


def test_reads_real_tokens() -> None:
    assert windows._has_admin_token(os.getpid()) in (True, False)
    assert windows._has_admin_token(3) is None  # süreç numaraları dördün katıdır
    assert not windows.is_elevated(os.getpid())
