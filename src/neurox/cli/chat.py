"""Etkileşimli sohbet."""

from __future__ import annotations

import asyncio
import ctypes
import signal
from collections.abc import Awaitable, Callable, Coroutine, Sequence

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings

from neurox.cli.backend import Backend, BackendError
from neurox.cli.log import ChatLog, chat_line
from neurox.cli.view import View, clean
from neurox.core.agent import Agent, LocalOnlyError
from neurox.core.config import Settings, SettingsError
from neurox.core.events import Notice, TurnFinished
from neurox.core.paths import fold
from neurox.core.permissions import Mode
from neurox.core.schedule import ScheduleError
from neurox.core.store import StoreError
from neurox.core.undo import UndoError
from neurox.desktop.guard import EmergencyStop
from neurox.engine.catalog import LOCAL_MODELS, EngineError
from neurox.providers.base import ProviderError
from neurox.providers.cloud import CLOUD_SERVICES
from neurox.providers.keys import KeyStoreError
from neurox.tools._job import finish_in_thread
from neurox.tools.mcp import Connection
from neurox.tools.schedule import delete_job, job_line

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
_EXPECTED = (
    BackendError, EngineError, KeyStoreError, LocalOnlyError, ProviderError, ScheduleError, SettingsError,
    StoreError, UndoError
)  # fmt: skip

HELP = """/model [sağlayıcı] [model]   modeli değiştir (yerel, openai, gemini, claude, grok, uyumlu)
/mod [plan|normal|düzenleme|atla]   izin modu (Shift+Tab ile de geçilir)
/geri-al     son dosya değişikliğini geri al
/izinler     izin kurallarını göster
/düşünme     modelin düşünmesini aç/kapat
/yeni        yeni sohbet
/devam       bu klasördeki son sohbeti sürdür
/sohbetler [sil]   eski sohbetlerden birini aç ya da sil
/hafıza [ekle METİN | sil NO]   sonraki sohbetlerde de hatırlananlar
/görevler [sil NO]   zamanlanmış görevler
/mcp         bağlı MCP sunucuları
/çık         kapat
Çalışırken Ctrl+C işi durdurur. Ctrl+Alt+Esc hangi pencerede olursan ol durdurur; masaüstü
kontrolü sürerken fareyi oynatman da onu durdurur."""


class Chat:
    def __init__(
        self,
        agent: Agent,
        backend: Backend,
        view: View,
        settings: Settings,
        log: ChatLog,
        servers: Sequence[Connection] = (),
    ) -> None:
        self.agent = agent
        self.log = log
        self.store = log.store
        self.servers = servers
        self.backend = backend
        self.view = view
        self.settings = settings
        self._bypass_accepted = False
        self._job: asyncio.Task[None] | None = None
        self._prompt: PromptSession[str] = PromptSession(
            history=InMemoryHistory(), key_bindings=self._keys(), bottom_toolbar=self._toolbar
        )
        # fold ile aranır: /YARDIM ve /yardım da olur.
        self._commands: dict[str, Callable[[str], Awaitable[None]]] = {
            "yardim": self._help,
            "model": self._model,
            "mod": self._mode,
            "geri-al": self._undo,
            "izinler": self._rules,
            "dusunme": self._thinking,
            "yeni": self._new,
            "devam": self._resume,
            "sohbetler": self._chats,
            "hafiza": self._memory,
            "gorevler": self._jobs,
            "mcp": self._mcp,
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
        # asyncio'nun kendi yakalayıcısı yalnızca ilk Ctrl+C'yi iptale çevirir, ikincisi uygulamayı kapatır.
        loop = asyncio.get_running_loop()
        # Başlatan program Ctrl+C'yi kapatmışsa bu ayar buraya da geçer; o zaman hiçbir iş durdurulamazdı.
        ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(None, False)
        previous = signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(self._interrupt))
        emergency = EmergencyStop()
        self.agent.context.can_stop = emergency.start(lambda: loop.call_soon_threadsafe(self._interrupt))
        try:
            await self._read_lines()
        finally:
            emergency.close()
            signal.signal(signal.SIGINT, previous)

    def _interrupt(self) -> None:
        if self._job:
            self._job.cancel()

    async def _read_lines(self) -> None:
        self._greet()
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
            if fold(name) in ("cik", "exit"):
                return
            await self._run_command(name, rest.strip())

    def _greet(self) -> None:
        self.view.console.print("NeuroX hazır. Ne yapayım? (/yardım)", style="bold")
        try:
            for job in self.store.unseen_jobs():
                self._say(f"Sen yokken çalışan görev: {job_line(job)}")
            if not self.agent.history and (chats := self.log.recent(1)):
                self._say(f"Son sohbet: {chat_line(chats[0])}. Sürdürmek için /devam")
        except StoreError as error:
            self._say(str(error), "uyarı")

    async def _run_command(self, name: str, rest: str) -> None:
        command = self._commands.get(fold(name))
        if command is None:
            self._say(f"/{name} diye bir komut yok. /yardım yaz.", "uyarı")
            return
        await self._guard(command(rest), "Vazgeçildi.")

    async def _guard(self, work: Coroutine[None, None, None], stopped: str) -> None:
        """İşi ayrı görevde yürütür: Ctrl+C ya da bir hata uygulamayı değil yalnızca işi bitirir."""

        async def job() -> None:
            try:
                await work
            except (KeyboardInterrupt, EOFError):
                # Soru sorulurken basılan Ctrl+C; görevden böyle çıkarsa olay döngüsünü de durdurur.
                raise asyncio.CancelledError from None

        self._job = asyncio.create_task(job())
        try:
            await self._job
        except asyncio.CancelledError:
            if (current := asyncio.current_task()) and current.cancelling():
                self._job.cancel()
                await asyncio.gather(self._job, return_exceptions=True)
                raise
            self._say(stopped, "uyarı")
        except _EXPECTED as error:
            self._say(str(error), "hata")
        except Exception as error:  # sohbet beklenmedik bir hatayla kaybolmasın
            self._say(f"Beklenmeyen hata: {type(error).__name__}: {error}", "hata")
        finally:
            self._job = None

    def _say(self, text: str, level: str = "bilgi") -> None:
        self.view.show(Notice(text, level))  # type: ignore[arg-type]

    # --- tur --------------------------------------------------------------------------------

    async def turn(self, text: str) -> None:
        planning = self.agent.permissions.mode is Mode.PLAN
        finished = await self._stream(text)
        if planning and finished == "tamam" and self.agent.permissions.mode is Mode.PLAN:
            await self._offer_plan()

    async def _stream(self, text: str) -> str:
        reason = "durduruldu"

        async def consume() -> None:
            nonlocal reason
            async for event in self.agent.run(text):
                self.view.show(event)
                self.log.follow(event)
                if isinstance(event, TurnFinished):
                    reason = event.reason

        await self._guard(consume(), "Durduruldu.")
        self.log.save()  # durdurulan tur bitiş olayı göndermez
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
        self.log.start_new()
        self._say("Yeni sohbet.")

    async def _resume(self, _: str) -> None:
        if chats := self.log.recent(1):
            self.log.resume(chats[0])
        else:
            self._say("Bu klasörde sürdürülecek sohbet yok.")

    async def _chats(self, action: str) -> None:
        chats = self.log.recent()
        if not chats:
            self._say("Bu klasörde başka sohbet yok.")
            return
        deleting = fold(action) == "sil"
        lines = [clean(chat_line(chat)) for chat in chats]
        if deleting:
            lines.append("Bütün klasörlerdeki bütün sohbetler")
        choice = await self.view.choose(
            "Silinecek (boş: vazgeç): " if deleting else "Aç (boş: vazgeç): ", lines
        )
        if choice is None:
            return
        if not deleting:
            self.log.resume(chats[choice])
        elif choice < len(chats):
            self.store.delete_chats(chats[choice].id)
            self._say("Sohbet silindi.")
        elif await self.view.confirm("Bütün sohbetler kalıcı olarak silinsin mi?"):
            self._say(f"{self.store.delete_chats()} sohbet silindi.")

    async def _memory(self, rest: str) -> None:
        action, _, value = rest.partition(" ")
        if fold(action) == "ekle" and value.strip():
            note = self.store.add_note(value)
            self._say(f"Kaydedildi: #{note.number} {note.text}. Yeni sohbette geçerli olur.")
        elif fold(action) == "sil" and value.strip().lstrip("#").isdecimal():
            done = self.store.delete_note(int(value.strip().lstrip("#")))
            self._say("Silindi. Açık sohbet onu hâlâ görüyor olabilir." if done else "Bu numarada not yok.")
        elif rest:
            self._say("Kullanım: /hafıza, /hafıza ekle METİN, /hafıza sil NO", "uyarı")
        else:
            self._say("\n".join(f"#{n.number} {n.text}" for n in self.store.notes()) or "Hafıza boş.")

    async def _jobs(self, rest: str) -> None:
        action, _, value = rest.partition(" ")
        if fold(action) == "sil" and value.strip().isdecimal():
            await asyncio.to_thread(delete_job, self.store, int(value))
            self._say("Görev iptal edildi.")
        elif rest:
            self._say("Kullanım: /görevler, /görevler sil NO", "uyarı")
        else:
            self._say("\n".join(map(job_line, self.store.jobs())) or "Zamanlanmış görev yok.")

    async def _mcp(self, _: str) -> None:
        for connection in self.servers:
            where = connection.server.url or connection.server.command
            self._say(
                f"{connection.name}: {where} ({'bağlı' if connection.is_open else 'gerekince bağlanır'})"
            )
        if not self.servers:
            self._say("Bağlı MCP sunucusu yok. Eklemek için: neurox mcp ekle AD KOMUT")

    async def _undo(self, _: str) -> None:
        context = self.agent.context
        try:
            done = await finish_in_thread(lambda _stop: context.undo.undo_last(context.session_id), str)
        except asyncio.CancelledError as cancelled:
            # Başlayan geri alma yarıda kesilmez; "Vazgeçildi" demek yanlış olurdu.
            done = " ".join(getattr(cancelled, "__notes__", []))
        self._say(done)

    async def _thinking(self, _: str) -> None:
        self.agent.config.thinking = self.agent.config.thinking is False  # ayarsızken açıktır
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
                "Bu modda dosya silme ve komut çalıştırma dahil işler sorulmadan yapılır; yalnızca çok "
                "riskli ya da isteğinde görünmeyen birkaç durumda sorulur. "
                "Küçük modeller hata yapabilir. Reddetme kuralların geçerli kalır ama bir komut, "
                "yasakladığın dosyaya başka bir yazımla yine de ulaşabilir.",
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
        model = model.strip()
        if provider_id == "yerel" and not model:
            # Listeden önce varsayılanı açmak, kurulu değilse onu indirmeyi dayatırdı.
            model = await self._choose_model(self.settings.local_model, list(LOCAL_MODELS))
        provider = await self.backend.open(provider_id, model)
        try:
            if not rest and provider_id != "yerel":
                chosen = await self._choose_model(
                    provider.model, [m.id for m in await provider.list_models()]
                )
                if chosen != provider.model:
                    await provider.close()
                    provider = await self.backend.open(provider_id, chosen)
            old = self.agent.provider
            self.agent.set_provider(provider)
        except BaseException:
            await provider.close()
            raise
        await old.close()
        self.settings.provider = provider_id  # type: ignore[assignment]
        self.settings.models[provider_id] = provider.model
        self.settings.save()
        self._say(f"Model: {provider.model}")

    async def _choose_model(self, current: str, models: list[str]) -> str:
        choice = await self.view.choose(f"Model (boş: {current}): ", models)
        return current if choice is None else models[choice]
