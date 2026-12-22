"""Etkileşimli sohbet."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings

from neurox.cli.backend import Backend, BackendError
from neurox.cli.view import View, clean
from neurox.core.agent import Agent, LocalOnlyError
from neurox.core.config import Settings
from neurox.core.events import Notice, TurnFinished
from neurox.core.permissions import Mode
from neurox.core.undo import UndoError
from neurox.engine.catalog import EngineError
from neurox.providers.base import ProviderError
from neurox.providers.cloud import CLOUD_SERVICES
from neurox.providers.keys import KeyStoreError

# "İzinleri atla" yanlışlıkla açılmasın diye tuşla geçişte yok; /mod atla ile açılır.
_CYCLE = [Mode.NORMAL, Mode.EDITS, Mode.PLAN]
_MODE_COLOR = {
    Mode.PLAN: "ansiblue",
    Mode.NORMAL: "ansigreen",
    Mode.EDITS: "ansiyellow",
    Mode.BYPASS: "ansired",
}
_MODE_NAMES = {
    "plan": Mode.PLAN,
    "normal": Mode.NORMAL,
    "düzenleme": Mode.EDITS,
    "duzenleme": Mode.EDITS,
    "atla": Mode.BYPASS,
}
_PROVIDERS = ["yerel", *CLOUD_SERVICES, "uyumlu"]

HELP = """/model [sağlayıcı] [model]   modeli değiştir (yerel, openai, gemini, claude, grok, uyumlu)
/mod [plan|normal|düzenleme|atla]   izin modu (Shift+Tab ile de geçilir)
/geri-al     son dosya değişikliğini geri al
/izinler     izin kurallarını göster
/düşünme     modelin düşünmesini aç/kapat
/yeni        yeni sohbet
/çık         kapat
Çalışırken Ctrl+C işi durdurur."""


class Chat:
    def __init__(self, agent: Agent, backend: Backend, view: View, settings: Settings) -> None:
        self.agent = agent
        self.backend = backend
        self.view = view
        self.settings = settings
        self._bypass_accepted = False
        self._prompt: PromptSession[str] = PromptSession(
            history=InMemoryHistory(), key_bindings=self._keys(), bottom_toolbar=self._toolbar
        )
        self._commands: dict[str, Callable[[str], Awaitable[None]]] = {
            "yardım": self._help,
            "yardim": self._help,
            "model": self._model,
            "mod": self._mode,
            "geri-al": self._undo,
            "izinler": self._rules,
            "düşünme": self._thinking,
            "dusunme": self._thinking,
            "yeni": self._new,
        }

    # --- girdi ------------------------------------------------------------------------------

    def _keys(self) -> KeyBindings:
        keys = KeyBindings()

        @keys.add("s-tab")
        def _(event) -> None:
            mode = self.agent.permissions.mode
            index = _CYCLE.index(mode) if mode in _CYCLE else -1
            self.agent.permissions.mode = _CYCLE[(index + 1) % len(_CYCLE)]
            event.app.invalidate()

        return keys

    def _toolbar(self) -> StyleAndTextTuples:
        provider, mode, usage = self.agent.provider, self.agent.permissions.mode, self.agent.session_usage
        where = ("bg:ansired fg:ansiwhite", " BULUT ") if provider.is_cloud else ("", " yerel ")
        return [
            (f"bold {_MODE_COLOR[mode]}", f" {mode.label} "),
            ("", "|"),
            where,
            ("", f"{clean(provider.model)} | {usage.input_tokens + usage.output_tokens} token"),
            ("", " | Shift+Tab: mod, /yardım"),
        ]

    async def run(self) -> None:
        self.view.console.print("NeuroX hazır. Ne yapayım? (/yardım)", style="bold")
        while True:
            try:
                text = (await self._prompt.prompt_async("› ")).strip()
            except KeyboardInterrupt:
                continue
            except EOFError:
                return
            if not text:
                continue
            if not text.startswith("/"):
                await self.turn(text)
                continue
            name, _, rest = text[1:].partition(" ")
            if name.casefold() in ("çık", "cik", "exit"):
                return
            await self._run_command(name, rest.strip())

    async def _run_command(self, name: str, rest: str) -> None:
        command = self._commands.get(name)
        if command is None:
            self._say(f"/{name} diye bir komut yok. /yardım yaz.", "uyarı")
            return
        try:
            await command(rest)
        except (BackendError, EngineError, KeyStoreError, LocalOnlyError, ProviderError, UndoError) as error:
            self._say(str(error), "hata")
        except (KeyboardInterrupt, EOFError):
            self._say("Vazgeçildi.")

    def _say(self, text: str, level: str = "bilgi") -> None:
        self.view.show(Notice(text, level))  # type: ignore[arg-type]

    # --- tur --------------------------------------------------------------------------------

    async def turn(self, text: str) -> None:
        planning = self.agent.permissions.mode is Mode.PLAN
        finished = await self._stream(text)
        if planning and finished == "tamam" and self.agent.permissions.mode is Mode.PLAN:
            await self._offer_plan()

    async def _stream(self, text: str) -> str:
        """Turu ayrı görevde yürütür ki Ctrl+C uygulamayı değil yalnızca işi durdursun."""
        reason = "durduruldu"

        async def consume() -> None:
            nonlocal reason
            async for event in self.agent.run(text):
                self.view.show(event)
                if isinstance(event, TurnFinished):
                    reason = event.reason

        task = asyncio.create_task(consume())
        try:
            await task
        except (asyncio.CancelledError, KeyboardInterrupt, EOFError):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if current := asyncio.current_task():
                current.uncancel()
            self._say("Durduruldu.", "uyarı")
        return reason

    async def _offer_plan(self) -> None:
        options = ["Uygula, her adımda sor", "Uygula, dosya düzenlemelerini sorma", "Uygulama, planda kal"]
        try:
            choice = await self.view.choose("Plan uygulansın mı? ", options)
        except (KeyboardInterrupt, EOFError):
            return
        if choice in (0, 1):
            self.agent.permissions.mode = Mode.NORMAL if choice == 0 else Mode.EDITS
            await self._stream("Planı onaylıyorum, uygula.")

    # --- komutlar ---------------------------------------------------------------------------

    async def _help(self, _: str) -> None:
        self.view.console.print(HELP, markup=False, highlight=False)

    async def _new(self, _: str) -> None:
        self.agent.reset()
        self._say("Yeni sohbet.")

    async def _undo(self, _: str) -> None:
        self._say(await asyncio.to_thread(self.agent.context.undo.undo_last, self.agent.context.session_id))

    async def _thinking(self, _: str) -> None:
        self.agent.config.thinking = not self.agent.config.thinking
        self.settings.thinking = self.agent.config.thinking
        self.settings.save()
        self._say(f"Düşünme {'açık' if self.agent.config.thinking else 'kapalı'}.")

    async def _rules(self, _: str) -> None:
        rules = self.settings.permissions
        session = [str(r) for r in self.agent.permissions.session_rules]
        for title, items in (
            ("İzinli", rules.allow),
            ("Sor", rules.ask),
            ("Yasak", rules.deny),
            ("Oturum", session),
        ):
            self._say(f"{title}: {', '.join(items) or '-'}")

    async def _mode(self, name: str) -> None:
        if not name:
            choice = await self.view.choose("Mod: ", [m.label for m in Mode])
            mode = None if choice is None else list(Mode)[choice]
        else:
            mode = _MODE_NAMES.get(name.casefold())
        if mode is None:
            self._say("Modlar: plan, normal, düzenleme, atla", "uyarı")
            return
        if mode is Mode.BYPASS and not self._bypass_accepted:
            self._say(
                "Bu modda dosya silme ve komut çalıştırma dahil hiçbir şey sorulmaz. "
                "Küçük modeller hata yapabilir.",
                "uyarı",
            )
            if not await self.view.confirm("Açılsın mı?"):
                return
            self._bypass_accepted = True
        self.agent.permissions.mode = mode
        self._say(f"Mod: {mode.label}")

    async def _model(self, rest: str) -> None:
        provider_id, _, model = rest.partition(" ")
        if not provider_id:
            choice = await self.view.choose(
                "Sağlayıcı: ", [CLOUD_SERVICES[p].name if p in CLOUD_SERVICES else p for p in _PROVIDERS]
            )
            if choice is None:
                return
            provider_id = _PROVIDERS[choice]
        if provider_id not in _PROVIDERS:
            self._say(f"Sağlayıcılar: {', '.join(_PROVIDERS)}", "uyarı")
            return
        provider = await self.backend.open(provider_id, model.strip())
        if not rest:
            models = await self.backend.list_models(provider)
            choice = await self.view.choose(f"Model (boş: {provider.model}): ", [m.id for m in models])
            if choice is not None and models[choice].id != provider.model:
                await provider.close()
                provider = await self.backend.open(provider_id, models[choice].id)
        old = self.agent.provider
        self.agent.set_provider(provider)
        await old.close()
        self.settings.provider = provider_id  # type: ignore[assignment]
        self.settings.models[provider_id] = provider.model
        self.settings.save()
        self._say(f"Model: {provider.model}")
