"""``neurox`` komutu."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
import uuid
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

from neurox import __version__
from neurox.cli.view import DenyAll, View
from neurox.core.config import Settings, SettingsError, logs_dir, undo_dir
from neurox.core.events import Notice
from neurox.core.permissions import Mode, Rule

if TYPE_CHECKING:
    from prompt_toolkit import PromptSession

    from neurox.cli.log import ChatLog
    from neurox.core.agent import Agent
    from neurox.core.instructions import Instructions
    from neurox.core.permissions import PermissionEngine
    from neurox.core.store import Store

_CLOUD = ["openai", "gemini", "claude", "grok"]
_KEYS = [*_CLOUD, "uyumlu", "tavily"]  # tavily: isteğe bağlı arama servisi
_TOOL_SETS = ("masaustu", "tarayici", "zamanli")
_JOB_NOTE = "[Zamanlanmış görev: kullanıcı başında değil, soru sorma.]"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="neurox", description="Bilgisayarında çalışan yapay zekâ ajanı")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-p", "--istek", help="tek bir isteği yap ve çık")
    parser.add_argument("--saglayici", choices=["yerel", *_CLOUD, "uyumlu"])
    parser.add_argument("--model", default="")
    parser.add_argument("--mod", choices=["plan", "normal", "düzenleme", "atla"], default="normal")
    parser.add_argument("--klasor", type=Path, default=None, help="çalışma klasörü")
    parser.add_argument("--devam", action="store_true", help="bu klasördeki son sohbeti sürdür")
    commands = parser.add_subparsers(dest="komut")
    commands.add_parser("kur", help="yerel motoru ve modeli indirip kur")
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
    from neurox.providers.keys import MCP_KEY

    if name in _KEYS or MCP_KEY.fullmatch(name):
        return name
    raise argparse.ArgumentTypeError(f"şunlardan biri olmalı: {', '.join(_KEYS)}, mcp:AD")


def main() -> None:
    if sys.stdout is None:  # Windows görevi penceresiz başlattı
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    options = _parser().parse_args()
    if getattr(options, "veri", None):
        os.environ["NEUROX_HOME"] = options.veri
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
        from neurox.core.schedule import show_message

        show_message("NeuroX: görev çalışmadı", str(error))


def _set_address(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    from neurox.cli.backend import server_of
    from neurox.providers import keys

    old = settings.compat_base_url
    try:
        # Eski sunucunun anahtarı yeni sunucuya gönderilmesin.
        if old and server_of(old) != server_of(options.url) and keys.delete_key("uyumlu"):
            console.print("Önceki sunucunun API anahtarı silindi. Gerekiyorsa: neurox anahtar ekle uyumlu")
    except keys.KeyStoreError as error:
        console.print(f"Adres değiştirilmedi: {error}", style="red", markup=False)
        return 1
    settings.compat_base_url = options.url
    settings.models["uyumlu"] = options.model_adi
    try:
        settings.save()
    except SettingsError as error:
        console.print(str(error), style="red", markup=False)
        return 1
    console.print("Kaydedildi. Kullanmak için: neurox --saglayici uyumlu", markup=False)
    return 0


def _keys(options: argparse.Namespace, console: Console) -> int:
    from neurox.providers import keys

    try:
        return _key_command(options, console)
    except keys.KeyStoreError as error:
        console.print(str(error), style="red", markup=False)
        return 1


def _key_command(options: argparse.Namespace, console: Console) -> int:
    from neurox.providers import keys

    if options.eylem == "liste":
        for provider in _KEYS:
            console.print(f"{provider:<8} {'var' if keys.has_key(provider) else '-'}", markup=False)
        return 0
    provider = options.saglayici_adi
    if not provider:
        console.print("Sağlayıcı adını yaz: openai, gemini, claude, grok, tavily", style="red")
        return 2
    if options.eylem == "sil":
        console.print("Silindi." if keys.delete_key(provider) else "Kayıtlı anahtar yok.")
        return 0
    if not sys.stdin.isatty():
        console.print("Anahtar yalnızca klavyeden, gizli girişle alınır.", style="red")
        return 2
    key = getpass.getpass(f"{provider} API anahtarı (yazarken görünmez): ").strip()
    if not key:
        console.print("Vazgeçildi.")
        return 1
    keys.set_key(provider, key)
    console.print(f"Windows Kimlik Bilgileri Yöneticisi'ne kaydedildi: {keys.mask(key)}", markup=False)
    return 0


def _mcp(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    from pydantic import ValidationError

    from neurox.core.config import McpServer

    servers = settings.mcp_servers
    if options.eylem == "liste":
        for name, server in servers.items():
            console.print(f"{name}: {server.url or ' '.join([server.command, *server.args])}", markup=False)
        if not servers:
            console.print("Kayıtlı MCP sunucusu yok.")
        return 0
    if options.eylem == "sil":
        if servers.pop(options.ad, None) is None:
            console.print(f"{options.ad} adında MCP sunucusu yok.", style="red", markup=False)
            return 1
    else:
        is_url = "://" in options.hedef
        if is_url and options.argumanlar:
            console.print(
                "Adresten sonra bir şey yazılmaz. Başlık gerekiyorsa ayarlar.json: headers", style="red"
            )
            return 1
        fields = {"url": options.hedef} if is_url else {"command": options.hedef, "args": options.argumanlar}
        if options.ad in _TOOL_SETS:
            console.print(f"{options.ad} NeuroX'in kendi araç setinin adı. Başka ad seç.", style="red")
            return 1
        try:
            servers[options.ad] = McpServer(**fields)
            Settings.model_validate(settings.model_dump())
        except ValidationError as error:
            first = error.errors()[0]
            wrong_name = "[key]" in first["loc"]
            why = "Ad küçük İngiliz harfi, rakam, - ve _ içerebilir." if wrong_name else first["msg"]
            console.print(f"Eklenmedi: {why}", style="red", markup=False)
            return 1
    try:
        settings.save()
    except SettingsError as error:
        console.print(str(error), style="red", markup=False)
        return 1
    console.print("Kaydedildi." if options.eylem == "ekle" else "Silindi.")
    return 0


def _jobs(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    from neurox.core.schedule import ScheduleError
    from neurox.core.store import Store, StoreError
    from neurox.tools.schedule import delete_job, job_line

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
    from neurox.core import schedule
    from neurox.desktop.guard import game_running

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
    schedule.show_message(f"NeuroX: {job.request[:60]}", text[:1000])
    return code


_NO_CONSOLE = (
    "Sohbet için gerçek bir Windows konsolu gerekiyor. PowerShell ya da Windows Terminal'de çalıştır. "
    'Tek bir istek için: neurox -p "isteğin"'
)


def _open_prompt() -> PromptSession[str] | None:
    """Klavyeden soru sorulamıyorsa (Git Bash, yönlendirilmiş çıktı) ``None``; sorular hayır sayılır."""
    from prompt_toolkit import PromptSession

    if sys.stdin is None or not sys.stdin.isatty():
        return None
    try:
        return PromptSession()
    except Exception as error:  # prompt_toolkit'in konsol hatası yalnızca Windows'ta tanımlı
        if type(error).__name__ != "NoConsoleScreenBufferError":
            raise
        return None


async def _run_once(agent: Agent, view: View, log: ChatLog, text: str) -> int:
    """Tek isteği yapar. Ctrl+Alt+Esc işi durdurur; dinlenemiyorsa fare ve klavye kullanılmaz."""
    from neurox.desktop.guard import EmergencyStop

    async def turn() -> int:
        failed = False
        async for event in agent.run(text):
            view.show(event)
            log.follow(event)
            failed = getattr(event, "reason", "tamam") != "tamam"
        return int(failed)

    loop, job = asyncio.get_running_loop(), asyncio.create_task(turn())
    emergency = EmergencyStop()
    agent.context.can_stop = emergency.start(lambda: loop.call_soon_threadsafe(job.cancel))
    try:
        return await job
    except asyncio.CancelledError:
        if (current := asyncio.current_task()) and current.cancelling():
            raise  # Ctrl+C
        view.show(Notice("Durduruldu.", "uyarı"))
        return 1
    finally:
        emergency.close()
        log.save()


async def _instructions(
    cwd: Path, store: Store, permissions: PermissionEngine, view: View
) -> Instructions | None:
    """``NEUROX.md``: başkasının klasöründe başkasının talimatı olabilir, içeriği bir kez onaylatılır."""
    from neurox.core.instructions import FILE_NAME, read_instructions

    found = read_instructions(cwd)
    if found is None or not permissions.may_read(found.path):
        return None
    accepted = store.instructions_accepted(found.path, found.digest)
    if accepted is None:
        view.show_text(f"{FILE_NAME}: bu klasördeki proje talimatı", found.text)
        if found.cut:
            view.show(Notice("Dosya uzun; yalnızca gösterilen bölümü kullanılır.", "uyarı"))
        try:
            reply = (await view.ask("Bu klasörde model bu talimata uysun mu? [e/H] ")).strip().casefold()
        except EOFError:
            reply = ""
        if not reply:  # sorulamadı ya da geçildi: karar verilmiş sayılmaz
            view.show(Notice(f"{FILE_NAME} onaylanmadığı için kullanılmıyor.", "uyarı"))
            return None
        accepted = reply in ("e", "evet")
        store.accept_instructions(found.path, found.digest, accepted)
    return found if accepted else None


async def _run(
    options: argparse.Namespace,
    settings: Settings,
    console: Console,
    answers: list[str] | None = None,
    job_title: str = "",
) -> int:
    """``answers`` verilirse tek isteğin son cevabı ona eklenir."""
    # Ağır modüller burada yüklenir ki `neurox --help` ve anahtar komutları hızlı açılsın.
    from neurox.browser.session import Browser
    from neurox.cli.backend import Backend, BackendError
    from neurox.cli.chat import Chat
    from neurox.cli.log import ChatLog
    from neurox.core.agent import Agent, AgentConfig, LocalOnlyError
    from neurox.core.permissions import PermissionEngine
    from neurox.core.prompt import lasting_notes
    from neurox.core.side import run_side
    from neurox.core.store import Store, StoreError
    from neurox.core.undo import UndoStore
    from neurox.engine.catalog import EngineError
    from neurox.providers.base import ProviderError
    from neurox.providers.keys import KeyStoreError
    from neurox.tools.base import ToolContext
    from neurox.tools.core_set import default_registry
    from neurox.tools.mcp import McpServers

    asker = None if options.istek is not None else _open_prompt()
    if asker is None and options.istek is None and options.komut is None:
        console.print(_NO_CONSOLE, style="red", markup=False)
        return 1

    async def ask(question: str) -> str:
        return await asker.prompt_async(question) if asker else ""

    view = View(console, ask)
    backend, browser, servers = Backend(settings, view), Browser(), McpServers(settings.mcp_servers)
    interactive = options.istek is None
    agent: Agent | None = None
    cwd = (options.klasor or Path.cwd()).resolve()
    try:
        if options.komut == "kur":
            await backend.open("yerel")
            console.print("Yerel model hazır.", style="green")
            return 0
        store = Store()
        rules = settings.permissions
        if job_title:  # görev, onaylanırken yazandan fazlasını yapamaz
            rules = rules.model_copy(update={"allow": [], "deny": [*rules.deny, "Uygulama(*)"]})
        permissions = PermissionEngine(rules, cwd, Mode(options.mod), settings.local_only_dirs)
        instructions = await _instructions(cwd, store, permissions, view)
        provider = await backend.open(
            options.saglayici or settings.provider, options.model, interactive=interactive
        )

        def save_rules(rules: list[Rule]) -> None:
            settings.permissions.allow += [str(r) for r in rules if str(r) not in settings.permissions.allow]
            settings.save()

        def notes(cloud: bool) -> str:
            text = instructions.text if instructions else ""
            if instructions and permissions.is_local_only(instructions.path):
                permissions.touched_local_only |= not cloud
                text = "" if cloud else text
            try:
                return lasting_notes(store.notes(), text, list(settings.mcp_servers))
            except StoreError:
                return lasting_notes([], text, list(settings.mcp_servers))

        def current_model() -> tuple[str, str]:
            return agent.provider.id, agent.provider.model

        agent = Agent(
            provider,
            default_registry(browser, store, current_model, servers.sets()),
            permissions,
            ToolContext(cwd, UndoStore(undo_dir()), uuid.uuid4().hex),
            view if interactive else DenyAll(view),
            AgentConfig(
                max_steps=settings.max_steps,
                thinking=settings.thinking,
                cloud_token_limit=settings.cloud_token_limit,
            ),
            save_rules,
            notes,
        )
        agent.context.delegate = partial(run_side, agent)
        agent.on_side_event = view.show_side
        log = ChatLog(agent, store, view)
        if options.devam:
            if chats := log.recent(1):
                log.resume(chats[0])
            else:
                view.show(Notice("Bu klasörde sürdürülecek sohbet yok.", "uyarı"))
        if interactive:
            await Chat(agent, backend, view, settings, log, servers.connections()).run()
            return 0
        agent.title = job_title or agent.title
        code = await _run_once(agent, view, log, options.istek)
        if answers is not None and agent.history and agent.history[-1].role == "assistant":
            answers.append(agent.history[-1].text)
        return code
    except (
        BackendError, EngineError, KeyStoreError, LocalOnlyError, ProviderError, SettingsError, StoreError,
        ValueError,
    ) as error:  # fmt: skip
        console.print(str(error), style="red", markup=False)
        return 1
    finally:
        await asyncio.to_thread(browser.close)
        await servers.close()
        if agent:
            await agent.provider.close()
        await backend.close()


if __name__ == "__main__":
    main()
