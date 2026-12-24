"""Uygulama, dosya, klasör ve internet adresi açma."""

from __future__ import annotations

import contextlib
import ctypes
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import winreg
from collections.abc import Iterable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from neurox.core.paths import DOCUMENT_SUFFIXES, alias_folder, fold, known_folder, resolve_existing
from neurox.desktop.session import place
from neurox.tools._job import finish_in_thread
from neurox.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult
from neurox.tools.shell import child_environment

if TYPE_CHECKING:
    from neurox.desktop.types import Window

CACHE_SECONDS = 300
WINDOW_WAIT_SECONDS = 5.0
LAUNCH_WAIT_SECONDS = 30.0
MAX_CANDIDATES = 8
MAX_TITLES = 5  # modele adı söylenen açık pencere
TYPO_RATIO = 0.8

# Ayrı süreç: os.startfile, açılan programa çağıranın ortamını (API anahtarları dahil) verir.
_LAUNCHER = (
    "import os, sys\n"
    "try: os.startfile(sys.argv[1], cwd=sys.argv[2])\n"
    "except OSError as error: sys.exit(error.strerror or str(error))"
)
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]+):")
_BARE_DOMAIN = re.compile(
    r"(www\.[\w-]+(\.[\w-]+)+|[\w-]+(\.[\w-]+)*\.(com|net|org|edu|gov|io|dev|tr))(/\S*)?", re.IGNORECASE
)
_APPS_FOLDER = "shell:appsfolder\\"
_UNINSTALLER = re.compile(r"uninstall|\bkaldir\b|kaldirma")

# fold edilmiş ad -> (gösterilecek ad, Windows klasöründeki program ya da ms-settings adresi)
_BUILTIN = {
    name: (label, target)
    for label, target, names in (
        ("Hesap Makinesi", r"System32\calc.exe", ("hesap makinesi", "hesap makinasi", "calculator", "calc")),
        ("Not Defteri", r"System32\notepad.exe", ("not defteri", "notepad")),
        ("Ayarlar", "ms-settings:", ("ayarlar", "windows ayarlari", "settings")),
        (
            "Dosya Gezgini",
            "explorer.exe",
            ("dosya gezgini", "gezgin", "explorer", "file explorer"),
        ),
        ("Bu Bilgisayar", "explorer.exe", ("bilgisayarim", "bu bilgisayar")),
        ("Görev Yöneticisi", r"System32\taskmgr.exe", ("gorev yoneticisi", "task manager", "taskmgr")),
        ("Denetim Masası", r"System32\control.exe", ("denetim masasi", "control panel")),
        ("Windows Hakkında", r"System32\winver.exe", ("winver", "windows hakkinda", "about windows")),
        ("Sistem Bilgisi", r"System32\msinfo32.exe", ("msinfo32", "sistem bilgisi", "system information")),
    )
    for name in names
}
# Her açışta yeni penceresi çıkanlar. "Açık klasörde..." denince ikinci pencere açılsa iş orada yapılırdı.
_CALCULATOR, _NOTEPAD = "Hesap Makinesi", "Not Defteri"
_OPEN_NOTES = {
    _CALCULATOR: " (zaten açıksa penceresini öne getir)",
    "Dosya Gezgini": " (zaten açıksa penceresini öne getir)",
    _NOTEPAD: " (açık pencerelerinin adına da bakılır)",
}
_EMPTY_NOTE = re.compile(r"\*?(adsiz|untitled)\b")
_BROWSER_NAMES = {"tarayici", "internet tarayicisi", "web tarayicisi", "browser", "internet"}
_SYNONYMS = {"mspaint": "paint", "resim cizme": "paint", "chrome": "google chrome", "edge": "microsoft edge"}


@dataclass(frozen=True, slots=True)
class App:
    name: str
    launch: str  # ShellExecute'a verilecek metin


@dataclass(frozen=True, slots=True)
class _Target:
    kind: ActionKind
    label: str
    launch: str
    path: Path | None = None  # hedef diskteki bir öğeyse


class OpenArgs(BaseModel):
    hedef: str = Field(
        description=r"Ne açılacak. Örnek: hesap makinesi, Masaüstü\rapor.pdf, https://www.google.com"
    )
    yeni: bool = Field(False, description="Program zaten açıksa da yeni bir pencere aç")


class OpenTool(Tool[OpenArgs]):
    name = "uygulama_ac"
    description = "Uygulama, dosya, klasör ya da internet adresi açar."
    args_model = OpenArgs

    def describe(self, args: OpenArgs, ctx: ToolContext) -> list[Action]:
        target = _find_target(args.hedef, ctx)
        if target.path and ctx.may_read(target.path):  # yoksa hata, yasak dosyanın varlığını söylerdi
            _require_exists(target.path)
        if target.kind is ActionKind.COMMAND and target.path:
            summary, cwd = f"Aç (açılınca kod çalıştırabilir): {target.label}", target.path.parent
        else:
            note = "" if args.yeni else _OPEN_NOTES.get(target.label, "")
            summary, cwd = f"Aç{note}: {target.label}", None
        # Açık pencerelerin adları modele gider: ekranı okumakla aynı izne bağlıdır.
        opened = _to_reuse(target, args, ctx)[:MAX_TITLES]
        # Soru açıkken pencerelerin sırası değişebilir; izin yine aynı izindir.
        seen = [Action(ActionKind.SCREEN, name, summary) for name in sorted(map(place, opened))]
        return [Action(target.kind, target.label, summary, target.launch, cwd=cwd), *seen]

    async def run(self, args: OpenArgs, ctx: ToolContext) -> ToolResult:
        text = await finish_in_thread(
            lambda stop: self._open(args, ctx, stop), lambda text: f"İptal geldiğinde iş bitmişti. {text}"
        )
        return ToolResult(text, quoted=True)  # pencerenin başlığını açılan sayfa ya da belge yazar

    def _open(self, args: OpenArgs, ctx: ToolContext, stop: threading.Event) -> str:
        target = _find_target(args.hedef, ctx)
        if target.path:
            _require_exists(target.path)
        if stop.is_set():
            raise ToolError("durduruldu, hiçbir şey açılmadı")
        # Not Defteri her zaman yeni açılır: model, açık duran belge gösterilince ona yazıyor, onu siliyordu.
        opened = _to_reuse(target, args, ctx)
        if opened and target.label != _NOTEPAD:
            return _use_open(target.label, opened, ctx)
        before = visible_windows()
        front = foreground_window()
        try:
            launch(target.launch)
        except OSError as exc:
            raise ToolError(f"Açılamadı: {target.label} ({exc.strerror or exc})") from exc
        window = _wait_for_window(before, front, stop)
        ctx.new_windows[:] = [window.handle if window else 0]
        older = (
            f" Önceden açık pencereleri: {_titles(opened)}. Kullanıcı bunlardan birini söylediyse "
            "ekrani_oku(pencere=...) ile onu seç."
            if opened
            else ""
        )
        if not window:
            return (
                f"Açma isteği Windows'a iletildi: {target.label}. Yeni bir pencere görülmedi; "
                f"açıldığı doğrulanamadı. Kullanıcıya ekranda görüp görmediğini sor.{older}"
            )
        note, name = "", f"'{window.title}'" if ctx.may_name(place(window)) else "(başlığının okunması yasak)"
        if target.label == _NOTEPAD and not _EMPTY_NOTE.match(fold(window.title)):
            note = (
                " İçinde kullanıcının eski bir belgesi olabilir; yeni metin yazacaksan önce tus(ctrl+n) bas."
            )
        opening = f"Açma isteği iletildi: {target.label}. Öne gelen pencere: {name} ({window.program})."
        return f"{opening}{note}{older}"


def _to_reuse(target: _Target, args: OpenArgs, ctx: ToolContext) -> list[Window]:
    many = target.label in _OPEN_NOTES and not args.yeni
    return program_windows(target.label, ctx) if many else []


def _titles(opened: list[Window]) -> str:
    titles = ", ".join(
        f"«{w.title}»{' (simge durumunda)' if w.minimized else ''}" for w in opened[:MAX_TITLES]
    )
    more = len(opened) - MAX_TITLES
    return f"{titles} ve {more} pencere daha" if more > 0 else titles


def _use_open(label: str, opened: list[Window], ctx: ToolContext) -> str:
    ctx.new_windows[:] = [opened[0].handle]
    where = "öne getirildi" if bring_front(opened[0].handle) else "arkada ya da görev çubuğunda duruyor"
    unfinished = " Ekranında yarım bir işlem olabilir; hesaba başlamadan tus(esc) bas."
    return (
        f"{label} zaten açık, «{opened[0].title}» penceresi {where}. Açık pencereleri: {_titles(opened)}. "
        "Yeni pencere açılmadı; ayrı bir pencere gerekiyorsa yeni=true ile çağır."
        f"{unfinished if label == _CALCULATOR else ''}"
    )


# --- hedefi bulma ---------------------------------------------------------------------------


def _find_target(text: str, ctx: ToolContext) -> _Target:
    """Ne açılacağı. Yolu yazılan dosyanın var olup olmadığına bakmaz."""
    wanted = text.strip().strip("\"'“”").strip()
    if not wanted:
        raise ToolError("hedef boş olamaz. Örnek: hesap makinesi")
    name = " ".join(fold(wanted).split())
    if name in _BROWSER_NAMES:
        return _Target(ActionKind.APP, "Varsayılan tarayıcı", default_browser())
    if name in _BUILTIN:
        label, program = _BUILTIN[name]
        return _Target(ActionKind.APP, label, _system_program(program))
    if name.startswith(_APPS_FOLDER):  # aynı adlı uygulamaları ayırmak için verdiğimiz kimlik
        app = find_app(name, installed_apps())
        return _Target(ActionKind.APP, app.name, app.launch)
    if not re.match(r"[A-Za-z]:", wanted) and (scheme := _SCHEME.match(wanted)):
        return _url_target(ctx.spelled(wanted), scheme[1].lower())
    if (path := _named_path(wanted, ctx)) is not None:
        return _path_target(path)
    if _BARE_DOMAIN.fullmatch(wanted):
        return _url_target(ctx.spelled(f"https://{wanted}"), "https")
    app = find_app(_SYNONYMS.get(name, name), installed_apps())
    return _Target(ActionKind.APP, app.name, app.launch)


def _system_program(program: str) -> str:
    # Tam yol verilir: yalın ad, çalışma klasöründeki aynı adlı bir programı açabilir.
    if program.startswith("ms-settings:"):
        return program
    return str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / program)


def _url_target(url: str, scheme: str) -> _Target:
    if scheme == "ms-settings":
        if not re.fullmatch(r"ms-settings:[\w-]*", url, re.IGNORECASE):
            raise ToolError(f"Geçersiz ayar adresi: {url}. Örnek: ms-settings:bluetooth")
        return _Target(ActionKind.APP, url, url)
    if scheme not in ("http", "https"):
        raise ToolError(f"Yalnızca http ve https adresleri açılır: {url}")
    try:
        parts = urlsplit(url)
        host, user = parts.hostname, parts.username
    except ValueError:
        host = user = None
    if not host or user is not None or re.search(r"[\s\"<>\x00-\x1f\\]", url):
        raise ToolError(f"Geçersiz internet adresi: {url}. Örnek: https://www.google.com")
    return _Target(ActionKind.APP, url, url)


def _require_exists(path: Path) -> None:
    if not path.exists():
        raise ToolError(f"Bulunamadı: {path}. Yerini bilmiyorsan dosya_ara kullan.")


def _named_path(text: str, ctx: ToolContext) -> Path | None:
    """Yol gibi yazılan metin dosyadır; yalın bir ad, ancak öyle bir dosya varsa ve okunabiliyorsa."""
    first = re.split(r"[\\/]", text)[0]
    explicit = first != text or re.match(r"[A-Za-z]:", text) or alias_folder(text) is not None
    if explicit:
        return resolve_existing(text, ctx.cwd, ctx.may_read, ctx.removed)
    with contextlib.suppress(ToolError):
        path = resolve_existing(text, ctx.cwd, ctx.may_read, ctx.removed)
        if ctx.may_read(path) and (path.is_file() or (path.is_dir() and not Path(text).suffix)):
            return path
    return None


def _path_target(path: Path) -> _Target:
    harmless = path.is_dir() or path.suffix.lower() in DOCUMENT_SUFFIXES
    return _Target(ActionKind.APP if harmless else ActionKind.COMMAND, str(path), str(path), path)


def find_app(query: str, apps: Iterable[App]) -> App:
    """Tek ve açık bir eşleşme yoksa tahmin etmez, adayları söyler."""
    index = [(fold(app.name), app) for app in apps]
    wanted = fold(query)
    squeezed = wanted.replace(" ", "")
    words = wanted.split()
    exact = [app for name, app in index if name.replace(" ", "") == squeezed or fold(app.launch) == wanted]
    partial = [app for name, app in index if _all_words_start(words, name)]
    for matches in (exact, partial):
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ToolError(f"'{query}' birden çok uygulamaya uyuyor: {_candidates(matches)}. Tam adını yaz.")
    names = {name: app for name, app in index}
    near = [names[n] for n in difflib.get_close_matches(wanted, names, n=MAX_CANDIDATES, cutoff=0.6)]
    certain = difflib.get_close_matches(wanted, names, n=2, cutoff=TYPO_RATIO)
    if len(certain) == 1:
        return names[certain[0]]
    hint = f" Benzerleri: {_candidates(near)}." if near else ""
    raise ToolError(
        f"Bu adda kurulu bir uygulama bulunamadı: {query}.{hint} "
        r"Bir dosyayı açmak istiyorsan yolunu yaz, ör. .\rapor.pdf."
    )


def _all_words_start(words: list[str], name: str) -> bool:
    parts = re.findall(r"\w+", name)
    return all(any(part.startswith(word) for part in parts) for word in words)


def _candidates(apps: list[App]) -> str:
    names = [app.name for app in apps]
    # Adları aynı olanlar ancak kimlikleriyle ayırt edilebilir.
    shown = [app.launch if names.count(app.name) > 1 else app.name for app in apps]
    more = f" ve {len(shown) - MAX_CANDIDATES} tane daha" if len(shown) > MAX_CANDIDATES else ""
    return ", ".join(shown[:MAX_CANDIDATES]) + more


# --- kurulu uygulamalar ---------------------------------------------------------------------

_cache_lock = threading.Lock()
_cached_apps: tuple[float, list[App]] = (0.0, [])


def installed_apps() -> list[App]:
    """Başlat menüsündeki uygulamalar. İlk çağrı PowerShell çalıştırdığı için 1-3 saniye sürer."""
    global _cached_apps
    with _cache_lock:
        loaded_at, apps = _cached_apps
        if not apps or time.monotonic() - loaded_at > CACHE_SECONDS:
            apps = _merge(_start_apps(), _start_menu_shortcuts())
            _cached_apps = (time.monotonic(), apps)
        return apps


def _merge(registered: list[App], shortcuts: list[App]) -> list[App]:
    known = {fold(app.name) for app in registered}
    merged = registered + [app for app in shortcuts if fold(app.name) not in known]
    return [app for app in merged if not _UNINSTALLER.search(fold(app.name))]


def _start_apps() -> list[App]:
    script = (
        "[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false;"
        "ConvertTo-Json -Compress @(Get-StartApps | Select-Object Name,AppID)"
    )
    powershell = _system_program(r"System32\WindowsPowerShell\v1.0\powershell.exe")
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
            env=child_environment(),
            check=True,
        )
        rows = json.loads(result.stdout.decode("utf-8"))
        return [App(row["Name"], f"shell:AppsFolder\\{row['AppID']}") for row in rows]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return []  # Başlat menüsü kısayolları yine de kullanılabilir


def _start_menu_shortcuts() -> list[App]:
    roots = [os.environ.get("PROGRAMDATA"), os.environ.get("APPDATA")]
    menus = [Path(root) / "Microsoft/Windows/Start Menu/Programs" for root in roots if root]
    found = {fold(link.stem): App(link.stem, str(link)) for menu in menus for link in menu.rglob("*.lnk")}
    return list(found.values())


def default_browser() -> str:
    choice = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, choice) as key:
            prog_id, _ = winreg.QueryValueEx(key, "ProgId")
        command = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command")
    except OSError as exc:
        raise ToolError("Varsayılan tarayıcı bulunamadı. Tarayıcının adını yaz, ör. chrome.") from exc
    program = re.match(r'"([^"]+\.exe)"|(\S+\.exe)', command, re.IGNORECASE)
    if program is None:
        raise ToolError("Varsayılan tarayıcı bulunamadı. Tarayıcının adını yaz, ör. chrome.")
    return program[1] or program[2]


# --- açma ve doğrulama ----------------------------------------------------------------------

_user32 = ctypes.WinDLL("user32")
_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_EnumProc, wintypes.LPARAM]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetForegroundWindow.restype = wintypes.HWND


def launch(target: str) -> None:
    """Windows'un "aç" işlemi. Açılamazsa ``OSError`` atar; izin penceresi bekliyorsa beklemez."""
    folder = Path(target).parent if Path(target).is_file() else known_folder("Belgeler")
    # Sanal ortamın python.exe'si asıl yorumlayıcıyı başlatan bir ara programdır; doğrudan asıl olan.
    python = getattr(sys, "_base_executable", None) or sys.executable
    # Boru yerine dosya: açılan program boruyu devralırsa okuma o kapanana kadar bitmezdi.
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            [python, "-I", "-S", "-X", "utf8", "-c", _LAUNCHER, target, str(folder)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=errors,
            env=child_environment(),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        with contextlib.suppress(subprocess.TimeoutExpired):
            if process.wait(LAUNCH_WAIT_SECONDS):
                errors.seek(0)
                raise OSError(errors.read().decode("utf-8", "replace").strip() or "bilinmeyen neden")


def visible_windows() -> dict[int, str]:
    """Başlığı olan görünür pencereler: tanıtıcı -> başlık."""
    windows: dict[int, str] = {}

    def collect(handle: int, _: int) -> bool:
        if _user32.IsWindowVisible(handle):
            title = ctypes.create_unicode_buffer(256)
            if _user32.GetWindowTextW(handle, title, len(title)):
                windows[handle] = title.value
        return True

    _user32.EnumWindows(_EnumProc(collect), 0)
    return windows


def program_windows(label: str, ctx: ToolContext) -> list[Window]:
    """Programın açık ve kuralların izin verdiği pencereleri, öndekinden arkadakine."""
    from neurox.desktop.guard import game_running
    from neurox.desktop.rules import PROGRAM_NAMES, is_window_of
    from neurox.desktop.windows import list_windows

    if game_running():  # pencere öne getirmek, öndeki oyunun girdisine bağlanabiliyor
        return []
    opened = [w for w in list_windows() if is_window_of(w, PROGRAM_NAMES[fold(label)])]
    return [w for w in opened if ctx.may_press(place(w)) and ctx.may_name(place(w))]


def bring_front(window: int) -> bool:
    from neurox.desktop.windows import activate

    return activate(window)


def foreground_window() -> int:
    return _user32.GetForegroundWindow() or 0


def _wait_for_window(before: dict[int, str], front: int, stop: threading.Event) -> Window | None:
    """Yeni açılan ya da öne gelen pencere; açık bir tarayıcı yeni pencere açmayıp öne gelebilir."""
    from neurox.desktop.windows import window

    deadline = time.monotonic() + WINDOW_WAIT_SECONDS
    while time.monotonic() < deadline and not stop.is_set():
        windows = visible_windows()
        current = foreground_window()
        opened = [handle for handle in windows if handle not in before]
        if current != front and current in windows:
            opened.insert(0, current)
        if opened and (found := window(opened[0])):
            return found
        time.sleep(0.2)
    return None
