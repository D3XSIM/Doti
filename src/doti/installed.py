"""Kurulu Doti'nin giriş noktası. ``doti.exe`` ve ``doti-pencere.exe`` aynı betiktir, adlarına bakar."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from doti.core.program import FORGET, OPEN, RUNNING, WINDOW

_SYNCHRONIZE = 0x00100000


def main() -> None:
    _drop_package_traces()
    match sys.argv[1:]:
        case [command, target, folder] if command == OPEN:
            sys.exit(_open(target, folder))
        case [command, *rest] if command == FORGET:
            # Kaldırıcı buraya Doti kapanınca gelir; modelin çalıştırdığı bir komut ise Doti açıkken.
            if ctypes.windll.kernel32.OpenMutexW(_SYNCHRONIZE, False, RUNNING):
                sys.exit("Doti açıkken çalışmaz.")
            from doti.app.manage import forget_windows_records

            sys.exit(forget_windows_records(with_keys="anahtarlar" in rest))
    # Tutamaç bilerek kapatılmaz: kilit, süreç bitene kadar durur.
    ctypes.windll.kernel32.CreateMutexW(None, False, RUNNING)
    if Path(sys.executable).stem.casefold() == WINDOW and sys.argv[1:2] != ["gorev"]:
        from doti.gui.app import main as start
    else:
        from doti.cli.main import main as start
    start()


def _drop_package_traces() -> None:
    """PyInstaller'ın bıraktıkları alt süreçlere de geçer: açılan programlar Doti'nin DLL'lerini yüklerdi."""
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    for name in [name for name in os.environ if name.startswith("_PYI_")]:
        del os.environ[name]


def _open(target: str, folder: str) -> int:
    """Açılamazsa nedenini, bekleyen Doti'nin okuduğu hata çıktısına yazar."""
    try:
        os.startfile(target, cwd=folder)
    except OSError as error:
        os.write(2, (error.strerror or str(error)).encode())
        return 1
    return 0


if __name__ == "__main__":
    main()
