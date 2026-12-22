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
from urllib.parse import urlsplit

import psutil
from pydantic import BaseModel, Field

from neurox.core.paths import alias_folder, fold, known_folder, resolve_existing
from neurox.tools._job import finish_in_thread
from neurox.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult
from neurox.tools.shell import child_environment

CACHE_SECONDS = 300
WINDOW_WAIT_SECONDS = 5.0
LAUNCH_WAIT_SECONDS = 30.0
MAX_CANDIDATES = 8
TYPO_RATIO = 0.8

# Açılınca kod çalıştırmayan biçimler. Çalıştıranları saymak yetmiyor: hangi uzantının neyle
# açılacağını kurulu programlar belirler. Makro taşıyabilen .doc ve .xls ile betik taşıyabilen
# .html, .svg ve .xml bu yüzden burada yok.
_DOCUMENT_SUFFIXES = frozenset(
    ".txt .md .log .csv .tsv .json .srt .rtf .pdf .epub .docx .xlsx .pptx .odt .ods .odp "  # noqa: SIM905
    ".png .jpg .jpeg .jfif .gif .webp .bmp .ico .tif .tiff .heic .avif "
    ".mp3 .wav .flac .ogg .opus .m4a .aac .wma .mp4 .m4v .mkv .avi .mov .webm .wmv .mpg .mpeg "
    ".zip .7z .rar".split()
)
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
            ("dosya gezgini", "gezgin", "explorer", "file explorer", "bilgisayarim", "bu bilgisayar"),
        ),
        ("Görev Yöneticisi", r"System32\taskmgr.exe", ("gorev yoneticisi", "task manager", "taskmgr")),
        ("Denetim Masası", r"System32\control.exe", ("denetim masasi", "control panel")),
    )
    for name in names
}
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
            summary, cwd = f"Aç: {target.label}", None
        return [Action(target.kind, target.label, summary, target.launch, cwd=cwd)]

    async def run(self, args: OpenArgs, ctx: ToolContext) -> ToolResult:
        text = await finish_in_thread(
            lambda stop: self._open(args.hedef, ctx, stop), lambda text: f"İptal geldiğinde açılmıştı. {text}"
        )
        return ToolResult(text)

    def _open(self, text: str, ctx: ToolContext, stop: threading.Event) -> str:
        target = _find_target(text, ctx)
        if target.path:
            _require_exists(target.path)
        if stop.is_set():
            raise ToolError("durduruldu, hiçbir şey açılmadı")
        before = visible_windows()
        front = foreground_window()
        try:
            launch(target.launch)
        except OSError as exc:
            raise ToolError(f"Açılamadı: {target.label} ({exc.strerror or exc})") from exc
        window = _wait_for_window(before, front, stop)
        if window is None:
            return (
                f"Açma isteği Windows'a iletildi: {target.label}. Yeni bir pencere görülmedi; "
                "açıldığı doğrulanamadı. Kullanıcıya ekranda görüp görmediğini sor."
            )
        return f"Açma isteği iletildi: {target.label}. Öne gelen pencere: {window}"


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
        return _url_target(wanted, scheme[1].lower())
    if (path := _named_path(wanted, ctx)) is not None:
        return _path_target(path)
    if _BARE_DOMAIN.fullmatch(wanted):
        return _url_target(f"https://{wanted}", "https")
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
    harmless = path.is_dir() or path.suffix.lower() in _DOCUMENT_SUFFIXES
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
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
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


def foreground_window() -> int:
    return _user32.GetForegroundWindow() or 0


def _wait_for_window(before: dict[int, str], front: int, stop: threading.Event) -> str | None:
    """Yeni açılan ya da öne gelen pencere; açık bir tarayıcı yeni pencere açmayıp öne gelebilir."""
    deadline = time.monotonic() + WINDOW_WAIT_SECONDS
    while time.monotonic() < deadline and not stop.is_set():
        windows = visible_windows()
        current = foreground_window()
        opened = [handle for handle in windows if handle not in before]
        if current != front and current in windows:
            opened.insert(0, current)
        if opened:
            return f"'{windows[opened[0]]}' ({_process_name(opened[0])})"
        time.sleep(0.2)
    return None


def _process_name(window: int) -> str:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    try:
        return psutil.Process(pid.value).name()
    except psutil.Error:
        return "program adı okunamadı"
