"""Kurulu Doti'nin giriş noktası. ``doti.exe`` ve ``doti-pencere.exe`` aynı betiktir, adlarına bakar."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from doti.core import program
from doti.core.config import speak
from doti.core.language import later, t
from doti.core.program import FORGET, OPEN, WINDOW

_INFORMATION = 0x40
_INSTALLING = later("Doti şu an güncelleniyor. Birkaç saniye sonra yeniden aç.")
_JOB_SKIPPED = later("Çalışmadı: Doti o sırada güncelleniyordu.")


def main() -> None:
    _drop_package_traces()
    speak()
    match sys.argv[1:]:
        case [command, target, folder] if command == OPEN:
            sys.exit(_open(target, folder))
        case [command, *rest] if command == FORGET:
            # Kaldırıcı buraya Doti kapanınca gelir; modelin çalıştırdığı bir komut ise Doti açıkken.
            if program.is_held(program.RUNNING):
                sys.exit(t("Doti açıkken çalışmaz."))
            from doti.app.manage import forget_windows_records

            sys.exit(forget_windows_records(with_keys="anahtarlar" in rest))
    if sys.argv[1:2] == [program.UPDATED]:
        del sys.argv[1]
    elif program.is_held(program.INSTALLING):
        # Açık kalsaydı kullandığı dosyalar değiştirilemez, kurulum yarım kalırdı.
        match sys.argv[1:]:
            case ["gorev", "calistir", number]:
                from doti.core.store import Store

                Store().finish_job(int(number), t(_JOB_SKIPPED))  # sonraki açılışta söylenir
            case _:
                _tell(t(_INSTALLING))
        sys.exit(1)
    program.mark_running()
    if Path(sys.executable).stem.casefold() == WINDOW and sys.argv[1:2] != ["gorev"]:
        from doti.gui.app import main as start
    else:
        from doti.cli.main import main as start
    start()


def _tell(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "Doti", _INFORMATION)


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
