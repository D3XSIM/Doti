"""Doti kendini ya da bir yardımcı süreci başlatırken hangi programı çağırır.

Kaynaktan çalışırken Python'u, kurulu sürümde Doti'nin kendi ``.exe`` dosyalarını: orada Python yoktur.
"""

from __future__ import annotations

import ctypes
import re
import sys
from pathlib import Path

import doti

CONSOLE, WINDOW = "doti", "doti-pencere"  # kurulu iki program; ikincisi konsol penceresi açmaz
# Doti'nin yalnızca kendine verdiği komutlar
OPEN = "--ac"  # hedefi Windows'a açtır ve çık
FORGET = "--kaldir"  # kaldırıcı verir: Windows'ta Doti'den kalan görevleri (ve istenirse anahtarları) sil
RUNNING = "DotiAcik"  # Doti çalıştıkça var olan kilit; kurulum ve kaldırma buna bakıp bekler
INSTALLING = "DotiKuruluyor"  # kurulum sürdükçe var olan kilit; Doti buna bakıp açılmaz
UPDATED = "--guncellendi"  # kurulum verir: bitmek üzere olduğu için INSTALLING'e bakılmaz

_SYNCHRONIZE = 0x00100000

_running: int | None = None


def installed() -> bool:
    return bool(getattr(sys, "frozen", False))


def mark_running() -> None:
    """Kilit, süreç bitene ya da ``let_setup_in`` çağrılana kadar durur."""
    global _running
    _running = ctypes.windll.kernel32.CreateMutexW(None, False, RUNNING)


def is_held(lock: str) -> bool:
    handle = ctypes.windll.kernel32.OpenMutexW(_SYNCHRONIZE, False, lock)
    if handle:
        ctypes.windll.kernel32.CloseHandle(handle)
    return bool(handle)


def let_setup_in() -> None:
    """Doti kapanmak üzere: başlattığı kurulum onu açık sanıp beklemesin."""
    global _running
    if _running:
        ctypes.windll.kernel32.CloseHandle(_running)
        _running = None


def version_numbers(version: str) -> tuple[int, ...]:
    """Tanınmayan biçim en eski sayılır: "3.2.0-deneme" kendiliğinden kurulmaz."""
    return tuple(map(int, version.split("."))) if re.fullmatch(r"\d{1,6}(\.\d{1,6}){2}", version) else ()


def own_folder() -> Path:
    """Doti'nin kendi kodunun durduğu klasör; kurulu sürümde kurulum klasörünün tamamı."""
    return Path(sys.executable if installed() else doti.__file__).resolve().parent


def job_command(number: int) -> list[str]:
    """Zamanlanmış görevi konsol penceresi açmadan çalıştıran komut."""
    if installed():
        return [_installed(WINDOW), "gorev", "calistir", str(number)]
    program = Path(sys.executable).with_name("pythonw.exe")
    # -I: çalışma klasöründeki bir .py dosyası Doti'nin modülü sanılmaz.
    return [str(program), "-I", "-m", "doti.cli.main", "gorev", "calistir", str(number)]


def open_command(code: str, target: str, folder: str) -> list[str]:
    """``target``ı ayrı süreçte açan komut. ``code``: kaynaktan çalışırken aynı işi yapan Python kodu."""
    if installed():
        return [_installed(CONSOLE), OPEN, target, folder]
    # Sanal ortamın python.exe'si asıl yorumlayıcıyı başlatan bir ara programdır; doğrudan asıl olan.
    python = getattr(sys, "_base_executable", None) or sys.executable
    return [python, "-I", "-S", "-X", "utf8", "-c", code, target, folder]


def _installed(name: str) -> str:
    return str(Path(sys.executable).with_name(f"{name}.exe"))
