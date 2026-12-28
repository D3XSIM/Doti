"""``doti-pencere``: pencereyi açar, ajanı arkasında ayrı bir iş parçacığında çalıştırır."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
import threading
from pathlib import Path

from doti.app.update import Setup, UpdateError
from doti.core.config import Settings, home_dir, speak
from doti.core.language import t
from doti.core.paths import known_folder
from doti.core.schedule import show_message
from doti.gui.bridge import Bridge
from doti.gui.shell import Shell, ShellError
from doti.gui.single import SingleInstance

_PAGE = Path(__file__).with_name("web")
_CLOSING = 20  # saniye; bu sürede kapanmayan işler beklenmez

_log = logging.getLogger("doti")


def main() -> None:
    if sys.stdout is None:  # penceresiz Python'da çıktı yeri yoktur, yazan kitaplık çökmesin
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    speak()
    parser = argparse.ArgumentParser(prog="doti-pencere", description=t("Doti penceresi"))
    parser.add_argument("--klasor", type=Path, default=None, help=t("çalışma klasörü"))
    status = open_window(parser.parse_args().klasor)
    logging.shutdown()
    # Her şey kapandı. Python'un olağan bitişi .NET'i boşaltırken 3 saniye sürer, kurulumu bekletirdi.
    os._exit(status)


def open_window(folder: Path | None) -> int:
    """Pencere kapanınca döner. Bir sorun çıkarsa nedenini Windows'un küçük penceresinde gösterir."""
    try:
        run(folder)
    except Exception as error:  # penceresiz başlatılınca hatanın görüneceği başka yer yok
        show_message(t("Doti çalışamıyor"), str(error) or type(error).__name__)
        return 1
    return 0


def run(folder: Path | None = None, debug_port: int | None = None) -> None:
    """``debug_port`` yalnızca testler içindir: oradan onay düğmesine basılabilir."""
    instance = SingleInstance(home_dir())
    setup = None
    try:
        if instance.first:
            setup = _run_window(instance, folder, debug_port)
        elif not instance.wake():
            raise ShellError(t("Doti yönetici olarak zaten açık. Saatin yanındaki simgesinden açabilirsin."))
    finally:
        instance.close()
    _install(setup)


def _install(setup: Setup | None) -> None:
    """Çıkarken kurulamayan sürüm sonraki çıkışa kalır; kullanıcı yalnızca kendi istediğini duyar."""
    if not setup:
        return
    try:
        setup.start()
    except UpdateError as error:
        if setup.reopen:
            raise
        _log.warning("Güncelleme kurulmadı: %s", error)


def _run_window(instance: SingleInstance, folder: Path | None, debug_port: int | None) -> Setup | None:
    """Pencere kapandıktan sonra kurulması gereken güncellemeyi döndürür."""
    settings = Settings.load()
    failures: list[BaseException] = []
    shell = Shell(
        _PAGE,
        home_dir() / "pencere",
        on_message=lambda text: bridge.receive(text),
        on_stop=lambda: bridge.stop(),
        on_exit=lambda: leave(by_user=True),
        debug_port=debug_port,
        theme=settings.theme,
        on_hide=lambda: bridge.hidden(),
    )
    bridge = Bridge(settings, _folder(settings, folder), shell)

    # Takılan bir iş kapanışı sonsuza kadar bekletmesin; model sunucusu süreçle birlikte kapanır.
    def give_up() -> None:
        try:
            _install(bridge.setup)
        finally:
            os._exit(1)

    last_resort = threading.Timer(_CLOSING, give_up)
    last_resort.daemon = True

    def leave(*, by_user: bool = False) -> None:
        bridge.quit(may_update=by_user)  # Windows kapanırken kurulum başlatılmaz, yarıda kesilirdi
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
    return bridge.setup


def _folder(settings: Settings, asked: Path | None) -> Path:
    remembered = Path(settings.window_folder) if settings.window_folder else None
    for folder in (asked, remembered):
        if folder and folder.is_dir():
            return folder.resolve()
    return known_folder("Masaüstü")


if __name__ == "__main__":
    main()
