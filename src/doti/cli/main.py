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
from typing import TYPE_CHECKING

from rich.console import Console

from doti import __version__
from doti.cli.view import DenyAll, View
from doti.core.config import Settings, SettingsError, logs_dir
from doti.core.events import Notice
from doti.core.permissions import Mode

if TYPE_CHECKING:
    from prompt_toolkit import PromptSession

    from doti.app.session import Session
    from doti.core.store import Store

_CLOUD = ["openai", "gemini", "claude", "grok"]
_JOB_NOTE = "[Zamanlanmış görev: kullanıcı başında değil, soru sorma.]"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="doti", description="Bilgisayarında çalışan yapay zekâ ajanı")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-p", "--istek", help="tek bir isteği yap ve çık")
    parser.add_argument("--saglayici", choices=["yerel", *_CLOUD, "uyumlu"])
    parser.add_argument("--model", default="")
    parser.add_argument("--mod", choices=["plan", "normal", "düzenleme", "atla"], default="normal")
    parser.add_argument("--klasor", type=Path, default=None, help="çalışma klasörü")
    parser.add_argument("--devam", action="store_true", help="bu klasördeki son sohbeti sürdür")
    commands = parser.add_subparsers(dest="komut")
    commands.add_parser("kur", help="yerel motoru ve modeli indirip kur")
    commands.add_parser("pencere", help="Doti penceresini aç")
    key = commands.add_parser("anahtar", help="API anahtarlarını yönet")
    key.add_argument("eylem", choices=["ekle", "sil", "liste"])
    key.add_argument("saglayici_adi", nargs="?", type=_key_name, metavar="sağlayıcı")
    address = commands.add_parser("adres", help="OpenAI uyumlu başka bir sunucu kullan")
    address.add_argument("url")
    address.add_argument("model_adi", metavar="model")
    mcp = commands.add_parser("mcp", help="MCP sunucularını yönet").add_subparsers(
        dest="eylem", required=True
    )
    mcp.add_parser("liste")
    add = mcp.add_parser("ekle")
    add.add_argument("ad")
    add.add_argument("hedef", metavar="komut-ya-da-url")
    add.add_argument("argumanlar", nargs=argparse.REMAINDER)
    mcp.add_parser("sil").add_argument("ad")
    jobs = commands.add_parser("görev", aliases=["gorev"], help="zamanlanmış görevler")
    jobs = jobs.add_subparsers(dest="eylem", required=True)
    jobs.add_parser("liste")
    jobs.add_parser("sil").add_argument("no", type=int)
    run = jobs.add_parser("calistir", help="görevi şimdi çalıştır (Windows bunu kullanır)")
    run.add_argument("no", type=int)
    run.add_argument("--veri", help=argparse.SUPPRESS)
    return parser


def _key_name(name: str) -> str:
    from doti.app.manage import KEY_NAMES, is_key_name

    if is_key_name(name):
        return name
    raise argparse.ArgumentTypeError(f"şunlardan biri olmalı: {', '.join(KEY_NAMES)}, mcp:AD")


def main() -> None:
    if sys.stdout is None:  # Windows görevi penceresiz başlattı
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    options = _parser().parse_args()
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
    if options.komut in ("görev", "gorev"):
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

        show_message("Doti: görev çalışmadı", str(error))


def _set_address(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    from doti.app import manage
    from doti.app.errors import AppError
    from doti.providers.keys import KeyStoreError

    try:
        if manage.set_address(settings, options.url, options.model_adi):
            console.print("Önceki sunucunun API anahtarı silindi. Gerekiyorsa: doti anahtar ekle uyumlu")
    except (AppError, KeyStoreError, SettingsError) as error:
        console.print(f"Adres değiştirilmedi: {error}", style="red", markup=False)
        return 1
    console.print("Kaydedildi. Kullanmak için: doti --saglayici uyumlu", markup=False)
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
            console.print(f"{provider:<8} {'var' if keys.has_key(provider) else '-'}", markup=False)
        return 0
    provider = options.saglayici_adi
    if not provider:
        console.print("Sağlayıcı adını yaz: openai, gemini, claude, grok, tavily", style="red")
        return 2
    if options.eylem == "sil":
        console.print("Silindi." if keys.delete_key(provider) else "Kayıtlı anahtar yok.")
        return 0
    if not _has_keyboard():
        console.print("Anahtar yalnızca klavyeden, gizli girişle alınır.", style="red")
        return 2
    key = getpass.getpass(f"{provider} API anahtarı (yazarken görünmez): ").strip()
    if not key:
        console.print("Vazgeçildi.")
        return 1
    keys.set_key(provider, key)
    console.print(f"Windows Kimlik Bilgileri Yöneticisi'ne kaydedildi: {keys.mask(key)}", markup=False)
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
            console.print("Kayıtlı MCP sunucusu yok.")
        return 0
    try:
        if options.eylem == "ekle":
            manage.add_server(settings, options.ad, options.hedef, options.argumanlar)
        else:
            manage.remove_server(settings, options.ad)
    except (AppError, SettingsError) as error:
        console.print(str(error), style="red", markup=False)
        return 1
    console.print("Kaydedildi." if options.eylem == "ekle" else "Silindi.")
    return 0


def _jobs(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    from doti.core.schedule import ScheduleError
    from doti.core.store import Store, StoreError
    from doti.tools.schedule import delete_job, job_line

    try:
        store = Store()
        if options.eylem == "liste":
            console.print("\n".join(map(job_line, store.jobs())) or "Zamanlanmış görev yok.", markup=False)
        elif options.eylem == "sil":
            delete_job(store, options.no)
            console.print("Görev iptal edildi.")
        else:
            return _run_job(store, options, settings)
    except (StoreError, ScheduleError) as error:
        _show_error(error, options, console)
        return 1
    return 0


def _run_job(store: Store, options: argparse.Namespace, settings: Settings) -> int:
    """Görevi yapar, sonucunu saklar ve ekranda gösterir. Çıktısı günlük klasöründe kalır."""
    from doti.core import schedule
    from doti.desktop.guard import game_running

    job = store.job(options.no)
    if reason := game_running():  # model ekran kartını doldurur, sonuç penceresi oyunu böler
        store.finish_job(job.number, f"Çalışmadı: {reason}.")
        return 0
    options.istek = f"{_JOB_NOTE} {job.request}"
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
            code = asyncio.run(_run(options, settings, console, answers, f"Görev: {job.request[:60]}"))
        except Exception as error:  # penceresiz çalışıyor, hata başka yerde görünmezdi
            code, answers = 1, [f"{type(error).__name__}: {error}"]
    text = answers[-1] if answers else f"Yapılamadı. Ayrıntısı: {logs_dir() / f'gorev-{job.number}.txt'}"
    store.finish_job(job.number, text[:500])
    schedule.show_message(f"Doti: {job.request[:60]}", text[:1000])
    return code


_NO_CONSOLE = (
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
        session.front.show(Notice("Durduruldu.", "uyarı"))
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
    if asker is None and options.istek is None and options.komut is None:
        console.print(_NO_CONSOLE, style="red", markup=False)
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
            console.print("Yerel model hazır.", style="green")
            return 0
        app = App(settings, view)
        session = app.start(
            (options.klasor or Path.cwd()).resolve(),
            Mode(options.mod),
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
                view.show(Notice("Bu klasörde sürdürülecek sohbet yok.", "uyarı"))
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
