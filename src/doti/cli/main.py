"""``doti`` komutu."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import getpass
import msvcrt
import os
import sys
from ctypes import wintypes
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.console import Console

from doti import __version__
from doti.cli.names import canonical, english, shown
from doti.cli.view import DenyAll, View
from doti.core.config import Settings, SettingsError, logs_dir, speak
from doti.core.events import Notice
from doti.core.language import current, later, t
from doti.core.paths import fold
from doti.core.permissions import Mode

if TYPE_CHECKING:
    from prompt_toolkit import PromptSession

    from doti.app.session import Session
    from doti.core.store import Store

_CLOUD = ["openai", "gemini", "claude", "grok"]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="doti", description=t("Bilgisayarında çalışan yapay zekâ ajanı"))
    parser.add_argument("--version", action="version", version=__version__)
    _add_option(parser, "istek", "request", "-p", help=t("tek bir isteği yap ve çık"))
    _add_option(parser, "saglayici", "provider", **_one_of(["yerel", *_CLOUD, "uyumlu"]))
    parser.add_argument("--model", default="")
    _add_option(parser, "mod", "mode", default="normal", **_one_of([fold(mode) for mode in Mode]))
    _add_option(parser, "klasor", "folder", type=Path, help=t("çalışma klasörü"))
    _add_option(parser, "devam", "resume", action="store_true", help=t("bu klasördeki son sohbeti sürdür"))
    commands = parser.add_subparsers(dest="komut")
    _command(commands, "kur", help=t("yerel motoru ve modeli indirip kur"))
    _command(commands, "pencere", help=t("Doti penceresini aç"))
    key = _command(commands, "anahtar", help=t("API anahtarlarını yönet"))
    key.add_argument("eylem", **_one_of(["ekle", "sil", "liste"]))
    key.add_argument("saglayici_adi", nargs="?", type=_key_name, metavar=t("sağlayıcı"))
    address = _command(commands, "adres", help=t("OpenAI uyumlu başka bir sunucu kullan"))
    address.add_argument("url")
    address.add_argument("model_adi", metavar="model")
    mcp = commands.add_parser("mcp", help=t("MCP sunucularını yönet"))
    mcp = mcp.add_subparsers(dest="eylem", required=True)
    _command(mcp, "liste")
    add = _command(mcp, "ekle")
    add.add_argument("ad", metavar=t("ad"))
    add.add_argument("hedef", metavar=t("komut-ya-da-url"))
    add.add_argument("argumanlar", nargs=argparse.REMAINDER, metavar="...")
    _command(mcp, "sil").add_argument("ad", metavar=t("ad"))
    jobs = _command(commands, "görev", "gorev", help=t("zamanlanmış görevler"))
    jobs = jobs.add_subparsers(dest="eylem", required=True)
    _command(jobs, "liste")
    _command(jobs, "sil").add_argument("no", type=int)
    run = _command(jobs, "calistir", help=t("görevi şimdi çalıştır (Windows bunu kullanır)"))
    run.add_argument("no", type=int)
    run.add_argument("--veri", help=argparse.SUPPRESS)
    return parser


def _command(commands: Any, name: str, *others: str, **options: Any) -> argparse.ArgumentParser:
    """Yardımda kullanıcının dilindeki ad görünür; öteki adlar da her zaman çalışır."""
    own = shown(name)
    names = dict.fromkeys([name, *others, english(fold(name))])
    return commands.add_parser(own, aliases=[each for each in names if each != own], **options)


def _add_option(parser: argparse.ArgumentParser, name: str, other: str, *short: str, **options: Any) -> None:
    """``other``: İngilizcesi. İkisi de her dilde çalışır, yardımda kullanıcınınki önde yazar."""
    names = [name, other] if current() == "tr" else [other, name]
    if "action" not in options:
        options.setdefault("metavar", names[0].upper())
    parser.add_argument(*short, *(f"--{each}" for each in names), dest=name, **options)


def _one_of(choices: list[str]) -> dict[str, Any]:
    def chosen(text: str) -> str:
        if (name := canonical(text)) in choices:
            return name
        raise argparse.ArgumentTypeError(
            t("şunlardan biri olmalı: {names}", names=", ".join(map(shown, choices)))
        )

    return {"type": chosen, "metavar": "|".join(map(shown, choices))}


def _key_name(name: str) -> str:
    from doti.app.manage import KEY_NAMES, is_key_name

    if is_key_name(wanted := canonical(name)):
        return wanted
    if is_key_name(name):
        return name
    raise argparse.ArgumentTypeError(
        t("şunlardan biri olmalı: {names}, mcp:AD", names=", ".join(map(shown, KEY_NAMES)))
    )


def main() -> None:
    if sys.stdout is None:  # Windows görevi penceresiz başlattı
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    speak()
    options = _parser().parse_args()
    options.komut = canonical(options.komut or "")
    options.eylem = canonical(getattr(options, "eylem", ""))
    if getattr(options, "veri", None):
        os.environ["DOTI_HOME"] = options.veri
    if options.komut == "pencere":
        from doti.gui.app import open_window

        sys.exit(open_window(options.klasor))
    console = Console(emoji=False)
    try:
        settings = Settings.load()
    except SettingsError as error:
        _show_error(error, options, console)
        sys.exit(1)
    if options.komut == "anahtar":
        sys.exit(_keys(options, console))
    if options.komut == "adres":
        sys.exit(_set_address(options, settings, console))
    if options.komut == "mcp":
        sys.exit(_mcp(options, settings, console))
    if options.komut == "gorev":
        sys.exit(_jobs(options, settings, console))
    try:
        sys.exit(asyncio.run(_run(options, settings, console)))
    except KeyboardInterrupt:
        sys.exit(130)


def _show_error(error: Exception, options: argparse.Namespace, console: Console) -> None:
    """Windows'un penceresiz başlattığı görevin hatası da görünmeli."""
    console.print(str(error), style="red", markup=False)
    if getattr(options, "eylem", "") == "calistir":
        from doti.core.schedule import show_message

        show_message(t("Doti: görev çalışmadı"), str(error))


def _set_address(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    from doti.app import manage
    from doti.app.errors import AppError
    from doti.providers.keys import KeyStoreError

    try:
        if manage.set_address(settings, options.url, options.model_adi):
            console.print(t("Önceki sunucunun API anahtarı silindi. Gerekiyorsa: doti anahtar ekle uyumlu"))
    except (AppError, KeyStoreError, SettingsError) as error:
        console.print(t("Adres değiştirilmedi: {error}", error=error), style="red", markup=False)
        return 1
    console.print(t("Kaydedildi. Kullanmak için: doti --saglayici uyumlu"), markup=False)
    return 0


def _keys(options: argparse.Namespace, console: Console) -> int:
    from doti.providers import keys

    try:
        return _key_command(options, console)
    except keys.KeyStoreError as error:
        console.print(str(error), style="red", markup=False)
        return 1


def _key_command(options: argparse.Namespace, console: Console) -> int:
    from doti.app.manage import KEY_NAMES
    from doti.providers import keys

    if options.eylem == "liste":
        for provider in KEY_NAMES:
            console.print(
                f"{shown(provider):<10} {t('var') if keys.has_key(provider) else '-'}", markup=False
            )
        return 0
    provider = options.saglayici_adi
    if not provider:
        console.print(t("Sağlayıcı adını yaz: openai, gemini, claude, grok, tavily"), style="red")
        return 2
    if options.eylem == "sil":
        console.print(t("Silindi.") if keys.delete_key(provider) else t("Kayıtlı anahtar yok."))
        return 0
    if not _has_keyboard():
        console.print(t("Anahtar yalnızca klavyeden, gizli girişle alınır."), style="red")
        return 2
    key = getpass.getpass(t("{provider} API anahtarı (yazarken görünmez): ", provider=provider)).strip()
    if not key:
        console.print(t("Vazgeçildi."))
        return 1
    keys.set_key(provider, key)
    console.print(
        t("Windows Kimlik Bilgileri Yöneticisi'ne kaydedildi: {key}", key=keys.mask(key)), markup=False
    )
    return 0


def _has_keyboard() -> bool:
    """``isatty`` yetmez: Windows ``NUL`` için de evet der, soru sonsuza dek beklerdi."""
    if sys.stdin is None or not sys.stdin.isatty():
        return False
    console = wintypes.HANDLE(msvcrt.get_osfhandle(sys.stdin.fileno()))
    return bool(ctypes.windll.kernel32.GetConsoleMode(console, ctypes.byref(wintypes.DWORD())))


def _mcp(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    from doti.app import manage
    from doti.app.errors import AppError

    if options.eylem == "liste":
        for name, server in settings.mcp_servers.items():
            console.print(f"{name}: {server.url or ' '.join([server.command, *server.args])}", markup=False)
        if not settings.mcp_servers:
            console.print(t("Kayıtlı MCP sunucusu yok."))
        return 0
    try:
        if options.eylem == "ekle":
            manage.add_server(settings, options.ad, options.hedef, options.argumanlar)
        else:
            manage.remove_server(settings, options.ad)
    except (AppError, SettingsError) as error:
        console.print(str(error), style="red", markup=False)
        return 1
    console.print(t("Kaydedildi.") if options.eylem == "ekle" else t("Silindi."))
    return 0


def _jobs(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    from doti.core.schedule import ScheduleError
    from doti.core.store import Store, StoreError
    from doti.tools.schedule import delete_job, job_line

    try:
        store = Store()
        if options.eylem == "liste":
            console.print("\n".join(map(job_line, store.jobs())) or t("Zamanlanmış görev yok."), markup=False)
        elif options.eylem == "sil":
            delete_job(store, options.no)
            console.print(t("Görev iptal edildi."))
        else:
            return _run_job(store, options, settings)
    except (StoreError, ScheduleError) as error:
        _show_error(error, options, console)
        return 1
    return 0


def _run_job(store: Store, options: argparse.Namespace, settings: Settings) -> int:
    """Görevi yapar, sonucunu saklar ve ekranda gösterir. Çıktısı günlük klasöründe kalır."""
    from doti.core import schedule
    from doti.core.prompt import JOB_NOTE
    from doti.desktop.guard import game_running

    job = store.job(options.no)
    if reason := game_running():  # model ekran kartını doldurur, sonuç penceresi oyunu böler
        store.finish_job(job.number, t("Çalışmadı: {reason}.", reason=reason))
        return 0
    options.istek = f"{JOB_NOTE} {job.request}"
    options.saglayici, options.model, options.mod, options.klasor = (
        job.provider,
        job.model,
        job.mode,
        job.folder,
    )
    answers: list[str] = []
    logs_dir().mkdir(parents=True, exist_ok=True)
    with (logs_dir() / f"gorev-{job.number}.txt").open("w", encoding="utf-8", errors="replace") as file:
        try:
            console = Console(file=file, width=120, emoji=False)
            code = asyncio.run(
                _run(options, settings, console, answers, t("Görev: {request}", request=job.request[:60]))
            )
        except Exception as error:  # penceresiz çalışıyor, hata başka yerde görünmezdi
            code, answers = 1, [f"{type(error).__name__}: {error}"]
    text = (
        answers[-1]
        if answers
        else t("Yapılamadı. Ayrıntısı: {logs_dir}", logs_dir=logs_dir() / f"gorev-{job.number}.txt")
    )
    store.finish_job(job.number, text[:500])
    schedule.show_message(t("Doti: {request}", request=job.request[:60]), text[:1000])
    return code


_NO_CONSOLE = later(
    "Sohbet için gerçek bir Windows konsolu gerekiyor. PowerShell ya da Windows Terminal'de çalıştır. "
    'Tek bir istek için: doti -p "isteğin"'
)


def _open_prompt() -> PromptSession[str] | None:
    """Klavyeden soru sorulamıyorsa (Git Bash, yönlendirilmiş çıktı) ``None``; sorular hayır sayılır."""
    from prompt_toolkit import PromptSession

    if not _has_keyboard():
        return None
    try:
        return PromptSession()
    except Exception as error:  # prompt_toolkit'in konsol hatası yalnızca Windows'ta tanımlı
        if type(error).__name__ != "NoConsoleScreenBufferError":
            raise
        return None


async def _run_once(session: Session, text: str) -> int:
    """Tek isteği yapar. Ctrl+Alt+Esc işi durdurur; dinlenemiyorsa fare ve klavye kullanılmaz."""
    from doti.desktop.guard import EmergencyStop

    loop, job = asyncio.get_running_loop(), asyncio.create_task(session.turn(text))
    emergency = EmergencyStop()
    session.agent.context.can_stop = emergency.start(lambda: loop.call_soon_threadsafe(job.cancel))
    try:
        return int(await job != "tamam")
    except asyncio.CancelledError:
        if (current := asyncio.current_task()) and current.cancelling():
            raise  # Ctrl+C
        session.front.show(Notice(t("Durduruldu."), "uyarı"))
        return 1
    finally:
        emergency.close()


async def _run(
    options: argparse.Namespace,
    settings: Settings,
    console: Console,
    answers: list[str] | None = None,
    job_title: str = "",
) -> int:
    """``answers`` verilirse tek isteğin son cevabı ona eklenir."""
    # Ağır modüller burada yüklenir ki `doti --help` ve anahtar komutları hızlı açılsın.
    from doti.app.backend import Backend
    from doti.app.session import EXPECTED, App
    from doti.cli.chat import Chat

    asker = None if options.istek is not None else _open_prompt()
    if asker is None and options.istek is None and not options.komut:
        console.print(t(_NO_CONSOLE), style="red", markup=False)
        return 1

    async def ask(question: str) -> str:
        return await asker.prompt_async(question) if asker else ""

    view = View(console, ask)
    interactive = options.istek is None
    app: App | None = None
    session: Session | None = None
    try:
        if options.komut == "kur":  # sohbet dosyası açılmasa da kurulabilir
            backend = Backend(settings, view)
            try:
                await backend.open("yerel")
            finally:
                await backend.close()
            console.print(t("Yerel model hazır."), style="green")
            return 0
        app = App(settings, view)
        session = app.start(
            (options.klasor or Path.cwd()).resolve(),
            next(mode for mode in Mode if fold(mode) == fold(options.mod)),
            approver=None if interactive else DenyAll(view),
            is_job=bool(job_title),
        )
        await app.ask_instructions(session)
        provider = await app.backend.open(
            options.saglayici or settings.provider, options.model, interactive=interactive
        )
        session.agent.set_provider(provider)
        if options.devam:
            if chats := session.log.recent(1):
                session.log.resume(chats[0])
            else:
                view.show(Notice(t("Bu klasörde sürdürülecek sohbet yok."), "uyarı"))
        if interactive:
            await Chat(session, view).run()
            return 0
        agent = session.agent
        agent.title = job_title or agent.title
        code = await _run_once(session, options.istek)
        if answers is not None and agent.history and agent.history[-1].role == "assistant":
            answers.append(agent.history[-1].text)
        return code
    except (*EXPECTED, ValueError) as error:
        console.print(str(error), style="red", markup=False)
        return 1
    finally:
        if session:
            await session.agent.provider.close()
        if app:
            await app.close()


if __name__ == "__main__":  # zamanlanmış görev kaynaktan çalışırken böyle başlar
    main()
