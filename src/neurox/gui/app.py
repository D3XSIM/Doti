"""``neurox-pencere``: pencereyi açar, ajanı arkasında ayrı bir iş parçacığında çalıştırır."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import threading
from pathlib import Path

from neurox.core.config import Settings, home_dir
from neurox.core.paths import known_folder
from neurox.core.schedule import show_message
from neurox.gui.bridge import Bridge
from neurox.gui.shell import Shell, ShellError
from neurox.gui.single import SingleInstance

_PAGE = Path(__file__).with_name("web")
_CLOSING = 20  # saniye; bu sürede kapanmayan işler beklenmez


def main() -> None:
    if sys.stdout is None:  # penceresiz Python'da çıktı yeri yoktur, yazan kitaplık çökmesin
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    parser = argparse.ArgumentParser(prog="neurox-pencere", description="NeuroX penceresi")
    parser.add_argument("--klasor", type=Path, default=None, help="çalışma klasörü")
    sys.exit(open_window(parser.parse_args().klasor))


def open_window(folder: Path | None) -> int:
    """Pencere kapanınca döner. Bir sorun çıkarsa nedenini Windows'un küçük penceresinde gösterir."""
    try:
        run(folder)
    except Exception as error:  # penceresiz başlatılınca hatanın görüneceği başka yer yok
        show_message("NeuroX çalışamıyor", str(error) or type(error).__name__)
        return 1
    return 0


def run(folder: Path | None = None, debug_port: int | None = None) -> None:
    """``debug_port`` yalnızca testler içindir: oradan onay düğmesine basılabilir."""
    instance = SingleInstance(home_dir())
    try:
        if instance.first:
            _run_window(instance, folder, debug_port)
        elif not instance.wake():
            raise ShellError("NeuroX yönetici olarak zaten açık. Saatin yanındaki simgesinden açabilirsin.")
    finally:
        instance.close()


def _run_window(instance: SingleInstance, folder: Path | None, debug_port: int | None) -> None:
    settings = Settings.load()
    failures: list[BaseException] = []
    shell = Shell(
        _PAGE,
        home_dir() / "pencere",
        on_message=lambda text: bridge.receive(text),
        on_stop=lambda: bridge.stop(),
        on_exit=lambda: leave(),
        debug_port=debug_port,
    )
    bridge = Bridge(settings, _folder(settings, folder), shell)

    # Takılan bir iş kapanışı sonsuza kadar bekletmesin; model sunucusu süreçle birlikte kapanır.
    last_resort = threading.Timer(_CLOSING, os._exit, (1,))
    last_resort.daemon = True

    def leave() -> None:
        bridge.quit()
        with contextlib.suppress(RuntimeError):  # "Çık"a ikinci kez basıldı
            last_resort.start()

    def work() -> None:
        try:
            asyncio.run(bridge.run())
        except Exception as error:
            failures.append(error)
        finally:
            bridge.started.set()
            shell.close()

    agent = threading.Thread(target=work, name="ajan", daemon=True)
    agent.start()
    bridge.started.wait()
    if not failures:
        instance.listen(shell.show)
        try:
            shell.run()
        finally:
            leave()  # Windows kapanırken "Çık" denmeden gelinir
            agent.join()
            last_resort.cancel()
    if failures:
        raise failures[0]


def _folder(settings: Settings, asked: Path | None) -> Path:
    remembered = Path(settings.window_folder) if settings.window_folder else None
    for folder in (asked, remembered):
        if folder and folder.is_dir():
            return folder.resolve()
    return known_folder("Masaüstü")


if __name__ == "__main__":
    main()
