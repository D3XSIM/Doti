"""Pencere denemelerini kullanıcının görmediği ayrı bir Windows masaüstünde çalıştırır.

Oradaki pencereler ekranda görünmez, öne geçmez ve kullanıcının faresini, klavyesini etkilemez. O masaüstünde
ön pencere ve imleç yoktur; UI Automation, ``PrintWindow`` ve pencere listesi çalışır.

    output = run_hidden("from doti.desktop import ...; print(...)", form=True)
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

from doti.tools._job import Job
from doti.tools._job import _kernel32 as _jobs

FORM_TITLE = "Doti form denemesi"
_FORM = Path(__file__).with_name("deneme_formu.ps1")
_GENERIC_ALL = 0x10000000
_CREATE_SUSPENDED, _CREATE_NO_WINDOW = 0x4, 0x08000000
_USE_HANDLES = 0x100

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.CreateDesktopW.restype = wintypes.HANDLE
_user32.CreateDesktopW.argtypes = [
    wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p
]  # fmt: skip
_user32.CloseDesktop.argtypes = [wintypes.HANDLE]


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("reserved", wintypes.LPWSTR),
        ("desktop", wintypes.LPWSTR),
        ("title", wintypes.LPWSTR),
        *((name, wintypes.DWORD) for name in ("x", "y", "cx", "cy", "columns", "rows", "fill", "flags")),
        ("show", wintypes.WORD),
        ("reserved_size", wintypes.WORD),
        ("reserved_data", ctypes.c_void_p),
        ("stdin", wintypes.HANDLE),
        ("stdout", wintypes.HANDLE),
        ("stderr", wintypes.HANDLE),
    ]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [
        ("process", wintypes.HANDLE),
        ("thread", wintypes.HANDLE),
        ("pid", wintypes.DWORD),
        ("tid", wintypes.DWORD),
    ]


_FORM_STARTER = f"""
import subprocess, time, ctypes
_form = subprocess.Popen(
    ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", {str(_FORM)!r}],
    creationflags={_CREATE_NO_WINDOW},
)
_find = ctypes.WinDLL("user32").FindWindowW
_find.restype = ctypes.c_void_p
_until = time.monotonic() + 30
while not (form := _find(None, {FORM_TITLE!r})) and time.monotonic() < _until:
    time.sleep(0.1)
assert form, "deneme penceresi açılmadı"
_text = ctypes.WinDLL("user32").MB_GetString
_text.restype = ctypes.c_wchar_p
YES = _text(5).replace("&", "")  # ileti kutusundaki "Evet" düğmesinin Windows'un dilindeki adı
time.sleep(0.3)
"""


def run_hidden(code: str, *, form: bool = False, web: bool = False, timeout: float = 60) -> str:
    """``code``u gizli masaüstünde ayrı bir Python süreciyle çalıştırır, çıktısını döndürür.

    ``form`` verilirse önce ``deneme_formu.ps1`` penceresi açılır; tanıtıcısı ``form`` değişkenindedir.
    ``web``: WebView2, yönetici olarak çalışan süreçte gizli masaüstünde açılmaz. GitHub'ın bilgisayarı
    böyledir; ekranına bakan olmadığı için pencere orada görünür masaüstünde açılır.
    Süreç hata verirse çıktısıyla birlikte ``AssertionError`` atar. Bittiğinde başlattığı her şey kapanır.
    """
    name = f"doti-{os.getpid()}"
    desktop = _user32.CreateDesktopW(name, None, None, 0, _GENERIC_ALL, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # Kapanan süreç çıktı dosyasını bir an daha tutabilir.
        temporary = tempfile.TemporaryDirectory(prefix="doti-gizli-", ignore_cleanup_errors=True)
        place = None if web and os.environ.get("GITHUB_ACTIONS") else f"winsta0\\{name}"
        with Job() as job, temporary as folder:
            script = Path(folder, "deneme.py")
            script.write_text((_FORM_STARTER if form else "") + code, encoding="utf-8")
            output = Path(folder, "cikti.txt")
            with output.open("wb") as out:
                command = [sys.executable, "-X", "utf8", str(script)]
                status = _run(job, command, out.fileno(), timeout, place)
            text = output.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            job.kill()
            _wait_until_free(output)
        assert status == 0, f"gizli masaüstündeki deneme başarısız ({status}):\n{text}"
        return text
    finally:
        _user32.CloseDesktop(desktop)


def _wait_until_free(file: Path) -> None:
    until = time.monotonic() + 3
    while file.exists() and time.monotonic() < until:
        try:
            file.unlink()
        except PermissionError:
            time.sleep(0.05)


def _run(job: Job, command: list[str], output: int, timeout: float, desktop: str | None) -> int | str:
    import msvcrt

    handle = msvcrt.get_osfhandle(output)
    os.set_handle_inheritable(handle, True)
    info = _StartupInfo(cb=ctypes.sizeof(_StartupInfo), desktop=desktop)
    info.flags, info.stdout, info.stderr = _USE_HANDLES, handle, handle
    process = _ProcessInfo()
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    flags = _CREATE_NO_WINDOW | _CREATE_SUSPENDED
    if not _kernel32.CreateProcessW(
        None, line, None, None, True, flags, None, None, ctypes.byref(info), ctypes.byref(process)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not _jobs.AssignProcessToJobObject(job._handle, process.process):
            raise ctypes.WinError(ctypes.get_last_error())
        _kernel32.ResumeThread(wintypes.HANDLE(process.thread))
        if _kernel32.WaitForSingleObject(wintypes.HANDLE(process.process), int(timeout * 1000)):
            return "süre doldu"
        status = wintypes.DWORD()
        _kernel32.GetExitCodeProcess(wintypes.HANDLE(process.process), ctypes.byref(status))
        return status.value
    finally:
        _kernel32.CloseHandle(wintypes.HANDLE(process.thread))
        _kernel32.CloseHandle(wintypes.HANDLE(process.process))
