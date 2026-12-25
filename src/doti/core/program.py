"""Doti kendini ya da bir yardımcı süreci başlatırken hangi programı çağırır.

Kaynaktan çalışırken Python'u, kurulu sürümde Doti'nin kendi ``.exe`` dosyalarını: orada Python yoktur.
"""

from __future__ import annotations

import sys
from pathlib import Path

import doti

CONSOLE, WINDOW = "doti", "doti-pencere"  # kurulu iki program; ikincisi konsol penceresi açmaz
# Doti'nin yalnızca kendine verdiği komutlar
OPEN = "--ac"  # hedefi Windows'a açtır ve çık
FORGET = "--kaldir"  # kaldırıcı verir: Windows'ta Doti'den kalan görevleri (ve istenirse anahtarları) sil
RUNNING = "DotiAcik"  # Doti çalıştıkça var olan kilit; kurulum ve kaldırma buna bakıp bekler


def installed() -> bool:
    return bool(getattr(sys, "frozen", False))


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
