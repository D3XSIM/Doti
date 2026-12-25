"""``neurox`` komutu."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

from neurox import __version__
from neurox.cli.view import DenyAll, View
from neurox.core.config import Settings, SettingsError, undo_dir
from neurox.core.events import Notice
from neurox.core.permissions import Mode, Rule

if TYPE_CHECKING:
    from prompt_toolkit import PromptSession

    from neurox.core.agent import Agent

_CLOUD = ["openai", "gemini", "claude", "grok"]
_KEYS = [*_CLOUD, "uyumlu", "tavily"]  # tavily: isteğe bağlı arama servisi


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="neurox", description="Bilgisayarında çalışan yapay zekâ ajanı")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-p", "--istek", help="tek bir isteği yap ve çık")
    parser.add_argument("--saglayici", choices=["yerel", *_CLOUD, "uyumlu"])
    parser.add_argument("--model", default="")
    parser.add_argument("--mod", choices=["plan", "normal", "düzenleme", "atla"], default="normal")
    parser.add_argument("--klasor", type=Path, default=None, help="çalışma klasörü")
    commands = parser.add_subparsers(dest="komut")
    commands.add_parser("kur", help="yerel motoru ve modeli indirip kur")
    key = commands.add_parser("anahtar", help="API anahtarlarını yönet")
    key.add_argument("eylem", choices=["ekle", "sil", "liste"])
    key.add_argument("saglayici_adi", nargs="?", choices=_KEYS, metavar="sağlayıcı")
    address = commands.add_parser("adres", help="OpenAI uyumlu başka bir sunucu kullan")
    address.add_argument("url")
    address.add_argument("model_adi", metavar="model")
    return parser


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    options = _parser().parse_args()
    console = Console(emoji=False)
    try:
        settings = Settings.load()
    except SettingsError as error:
        console.print(str(error), style="red", markup=False)
        sys.exit(1)
    if options.komut == "anahtar":
        sys.exit(_keys(options, console))
    if options.komut == "adres":
        sys.exit(_set_address(options, settings, console))
    try:
        sys.exit(asyncio.run(_run(options, settings, console)))
    except KeyboardInterrupt:
        sys.exit(130)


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


_NO_CONSOLE = (
    "Sohbet için gerçek bir Windows konsolu gerekiyor. PowerShell ya da Windows Terminal'de çalıştır. "
    'Tek bir istek için: neurox -p "isteğin"'
)


def _open_prompt() -> PromptSession[str] | None:
    """Klavyeden soru sorulamıyorsa (Git Bash, yönlendirilmiş çıktı) ``None``; sorular hayır sayılır."""
    from prompt_toolkit import PromptSession

    if not sys.stdin.isatty():
        return None
    try:
        return PromptSession()
    except Exception as error:  # prompt_toolkit'in konsol hatası yalnızca Windows'ta tanımlı
        if type(error).__name__ != "NoConsoleScreenBufferError":
            raise
        return None


async def _run_once(agent: Agent, view: View, text: str) -> int:
    """Tek isteği yapar. Ctrl+Alt+Esc işi durdurur; dinlenemiyorsa fare ve klavye kullanılmaz."""
    from neurox.desktop.guard import EmergencyStop

    async def turn() -> int:
        failed = False
        async for event in agent.run(text):
            view.show(event)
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


async def _run(options: argparse.Namespace, settings: Settings, console: Console) -> int:
    # Ağır modüller burada yüklenir ki `neurox --help` ve anahtar komutları hızlı açılsın.
    from neurox.browser.session import Browser
    from neurox.cli.backend import Backend, BackendError
    from neurox.cli.chat import Chat
    from neurox.core.agent import Agent, AgentConfig
    from neurox.core.permissions import PermissionEngine
    from neurox.core.undo import UndoStore
    from neurox.engine.catalog import EngineError
    from neurox.providers.base import ProviderError
    from neurox.providers.keys import KeyStoreError
    from neurox.tools.base import ToolContext
    from neurox.tools.core_set import default_registry

    asker = None if options.istek is not None else _open_prompt()
    if asker is None and options.istek is None and options.komut is None:
        console.print(_NO_CONSOLE, style="red", markup=False)
        return 1

    async def ask(question: str) -> str:
        return await asker.prompt_async(question) if asker else ""

    view = View(console, ask)
    backend, browser = Backend(settings, view), Browser()
    interactive = options.istek is None
    agent: Agent | None = None
    cwd = (options.klasor or Path.cwd()).resolve()
    try:
        if options.komut == "kur":
            await backend.open("yerel")
            console.print("Yerel model hazır.", style="green")
            return 0
        permissions = PermissionEngine(settings.permissions, cwd, Mode(options.mod), settings.local_only_dirs)
        provider = await backend.open(
            options.saglayici or settings.provider, options.model, interactive=interactive
        )

        def save_rules(rules: list[Rule]) -> None:
            settings.permissions.allow += [str(r) for r in rules if str(r) not in settings.permissions.allow]
            settings.save()

        agent = Agent(
            provider,
            default_registry(browser),
            permissions,
            ToolContext(cwd, UndoStore(undo_dir()), uuid.uuid4().hex),
            view if interactive else DenyAll(view),
            AgentConfig(
                max_steps=settings.max_steps,
                thinking=settings.thinking,
                cloud_token_limit=settings.cloud_token_limit,
            ),
            save_rules,
        )
        chat = Chat(agent, backend, view, settings) if interactive else None
        if chat:
            await chat.run()
            return 0
        return await _run_once(agent, view, options.istek)
    except (BackendError, EngineError, KeyStoreError, ProviderError, SettingsError, ValueError) as error:
        console.print(str(error), style="red", markup=False)
        return 1
    finally:
        await asyncio.to_thread(browser.close)
        if agent:
            await agent.provider.close()
        await backend.close()


if __name__ == "__main__":
    main()
