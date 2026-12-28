"""Etkileşimli sohbet."""

from __future__ import annotations

import asyncio
import ctypes
import signal
from collections.abc import Awaitable, Callable, Coroutine

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings

from doti.app.backend import PROVIDERS
from doti.app.display import BYPASS_WARNING, clean
from doti.app.log import chat_line
from doti.app.session import EXPECTED, Session
from doti.cli.names import canonical, shown
from doti.cli.view import View
from doti.core.events import Notice
from doti.core.language import labelled, later, t
from doti.core.permissions import Mode, shown_rule
from doti.core.prompt import plan_approval
from doti.core.store import StoreError
from doti.desktop.guard import EmergencyStop
from doti.engine import setup
from doti.engine.catalog import LOCAL_MODELS
from doti.providers.cloud import CLOUD_SERVICES
from doti.tools.schedule import delete_job, job_line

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
    "duzenleme": Mode.EDITS,
    "atla": Mode.BYPASS,
}

HELP = later("""/model [sağlayıcı] [model]   modeli değiştir (yerel, openai, gemini, claude, grok, uyumlu)
/mod [plan|normal|düzenleme|atla]   izin modu (Shift+Tab ile de geçilir)
/geri-al     son dosya değişikliğini geri al
/izinler     izin kurallarını göster
/düşünme     modelin düşünmesini aç/kapat
/yeni        yeni sohbet
/devam       bu klasördeki son sohbeti sürdür
/sohbetler [sil]   eski sohbetlerden birini aç ya da sil
/hafıza [ekle METİN | düzelt NO METİN | sil NO | aç | kapat]
             hatırlananlar; aç ve kapat, kendiliğinden not almayı değiştirir
/görevler [sil NO]   zamanlanmış görevler
/mcp         bağlı MCP sunucuları
/çık         kapat
Çalışırken Ctrl+C işi durdurur. Ctrl+Alt+Esc hangi pencerede olursan ol durdurur; masaüstü
kontrolü sürerken fareyi oynatman da onu durdurur.""")


class Chat:
    def __init__(self, session: Session, view: View) -> None:
        self.session = session
        self.view = view
        self.agent, self.log, self.store = session.agent, session.log, session.store
        self.settings = session.settings
        self._bypass_accepted = False
        self._job: asyncio.Task[None] | None = None
        self._prompt: PromptSession[str] = PromptSession(
            history=InMemoryHistory(), key_bindings=self._keys(), bottom_toolbar=self._toolbar
        )
        # canonical ile aranır: /YARDIM, /yardım ve /help da olur.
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
        where = (
            ("bg:ansired fg:ansiwhite", f" {t('BULUT')} ") if provider.is_cloud else ("", f" {t('yerel')} ")
        )
        return [
            (f"bold {_MODE_COLOR[mode]}", f" {mode.label} "),
            ("", "|"),
            where,
            ("", f"{clean(provider.model)} | "),
            ("", t("{tokens} token", tokens=usage.input_tokens + usage.output_tokens)),
            ("", t(" | Shift+Tab: mod, /yardım")),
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
            if canonical(name) == "cik":
                return
            await self._run_command(name, rest.strip())

    def _greet(self) -> None:
        self.view.console.print(t("Doti hazır. Ne yapayım? (/yardım)"), style="bold")
        try:
            for job in self.store.unseen_jobs():
                self._say(t("Sen yokken çalışan görev: {job}", job=job_line(job)))
            if not self.agent.history and (chats := self.log.recent(1)):
                self._say(t("Son sohbet: {chat}. Sürdürmek için /devam", chat=chat_line(chats[0])))
        except StoreError as error:
            self._say(str(error), "uyarı")

    async def _run_command(self, name: str, rest: str) -> None:
        command = self._commands.get(canonical(name))
        if command is None:
            self._say(t("/{name} diye bir komut yok. /yardım yaz.", name=name), "uyarı")
            return
        await self._guard(command(rest), t("Vazgeçildi."))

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
        except EXPECTED as error:
            self._say(str(error), "hata")
        except Exception as error:  # sohbet beklenmedik bir hatayla kaybolmasın
            self._say(t("Beklenmeyen hata: {name}: {error}", name=type(error).__name__, error=error), "hata")
        finally:
            self._job = None

    def _say(self, text: str, level: str = "bilgi") -> None:
        self.view.show(Notice(text, level))  # type: ignore[arg-type]

    # --- tur --------------------------------------------------------------------------------

    async def turn(self, text: str) -> None:
        planning = self.agent.permissions.mode is Mode.PLAN
        finished = await self._stream(text)
        if finished not in ("durduruldu", "hata"):
            await self._guard(self.session.learn(), t("Vazgeçildi."))
        if planning and finished == "tamam" and self.agent.permissions.mode is Mode.PLAN:
            await self._offer_plan()

    async def _stream(self, text: str) -> str:
        reason = "durduruldu"

        async def work() -> None:
            nonlocal reason
            reason = await self.session.turn(text)

        await self._guard(work(), t("Durduruldu."))
        return reason

    async def _offer_plan(self) -> None:
        options = [
            t("Uygula, her adımda sor"),
            t("Uygula, dosya düzenlemelerini sorma"),
            t("Uygulama, planda kal"),
        ]
        try:
            choice = await self.view.choose(t("Plan uygulansın mı? "), options)
        except (KeyboardInterrupt, EOFError):
            return
        if choice in (0, 1):
            self.agent.permissions.mode = Mode.NORMAL if choice == 0 else Mode.EDITS
            await self.turn(plan_approval())

    # --- komutlar ---------------------------------------------------------------------------

    async def _help(self, _: str) -> None:
        self.view.console.print(t(HELP), markup=False, highlight=False)

    async def _new(self, _: str) -> None:
        self.log.start_new()
        self._say(t("Yeni sohbet."))

    async def _resume(self, _: str) -> None:
        if chats := self.log.recent(1):
            self.log.resume(chats[0])
        else:
            self._say(t("Bu klasörde sürdürülecek sohbet yok."))

    async def _chats(self, action: str) -> None:
        chats = self.log.recent()
        if not chats:
            self._say(t("Bu klasörde başka sohbet yok."))
            return
        deleting = canonical(action) == "sil"
        lines = [clean(chat_line(chat)) for chat in chats]
        if deleting:
            lines.append(t("Bütün klasörlerdeki bütün sohbetler"))
        choice = await self.view.choose(
            t("Silinecek (boş: vazgeç): ") if deleting else t("Aç (boş: vazgeç): "), lines
        )
        if choice is None:
            return
        if not deleting:
            self.log.resume(chats[choice])
        elif choice < len(chats):
            self.store.delete_chats(chats[choice].id)
            self._say(t("Sohbet silindi."))
        elif await self.view.confirm(t("Bütün sohbetler kalıcı olarak silinsin mi?")):
            self._say(t("{count} sohbet silindi.", count=self.store.delete_chats()))

    async def _memory(self, rest: str) -> None:
        action, _, value = rest.partition(" ")
        action, value = canonical(action), value.strip()
        number, _, text = value.lstrip("#").partition(" ")
        exists = number.isdecimal() and int(number) in {note.number for note in self.store.notes()}
        if action in ("duzelt", "sil", "kapat"):  # son yazdıklarından aynısı yeniden not edilmesin
            self.agent.skip_learning(keep_new=action == "sil")
        if action == "ekle" and value:
            note = self.store.add_note(value)
            said = t("Kaydedildi: #{number} {text}", number=note.number, text=note.text)
        elif action == "duzelt" and number.isdecimal() and text.strip():
            done = exists and self.store.change_note(int(number), text)
            said = t("Not değiştirildi.") if done else t("Bu numarada not yok.")
        elif action == "sil" and number.isdecimal() and not text:
            done = exists and self.store.delete_note(int(number))
            said = t("Hafızadan silindi.") if done else t("Bu numarada not yok.")
        elif action in ("ac", "kapat") and not value:
            self.settings.auto_memory = action == "ac"
            self.settings.save()
            said = self._learns()
        elif rest:
            usage = t(
                "Kullanım: /hafıza, /hafıza ekle METİN, /hafıza düzelt NO METİN, /hafıza sil NO, /hafıza aç, "
                "/hafıza kapat"
            )
            self._say(usage, "uyarı")
            return
        else:
            notes = "\n".join(f"#{n.number} {n.text}" for n in self.store.notes()) or t("Hafıza boş.")
            said = f"{notes}\n{self._learns()}"
        self.agent.renew_instructions()
        self._say(said)

    def _learns(self) -> str:
        if self.settings.auto_memory:
            return t("Kendiliğinden not alıyor. Kapatmak için: /hafıza kapat")
        return t("Kendiliğinden not almıyor. Açmak için: /hafıza aç")

    async def _jobs(self, rest: str) -> None:
        action, _, value = rest.partition(" ")
        if canonical(action) == "sil" and value.strip().isdecimal():
            await asyncio.to_thread(delete_job, self.store, int(value))
            self._say(t("Görev iptal edildi."))
        elif rest:
            self._say(t("Kullanım: /görevler, /görevler sil NO"), "uyarı")
        else:
            self._say("\n".join(map(job_line, self.store.jobs())) or t("Zamanlanmış görev yok."))

    async def _mcp(self, _: str) -> None:
        for connection in self.session.servers:
            where = connection.server.url or connection.server.command
            state = t("bağlı") if connection.is_open else t("gerekince bağlanır")
            self._say(labelled(connection.name, f"{where} ({state})"))
        if not self.session.servers:
            self._say(t("Bağlı MCP sunucusu yok. Eklemek için: doti mcp ekle AD KOMUT"))

    async def _undo(self, _: str) -> None:
        self._say(await self.session.undo())

    async def _thinking(self, _: str) -> None:
        self._say(t("Düşünme açık.") if self.session.flip_thinking() else t("Düşünme kapalı."))

    async def _rules(self, _: str) -> None:
        rules = self.settings.permissions
        session = map(str, self.agent.permissions.session_rules)
        for title, items in (
            (t("İzinli"), rules.allow),
            (t("Sor"), rules.ask),
            (t("Yasak"), rules.deny),
            (t("Oturum"), session),
        ):
            self._say(labelled(title, ", ".join(shown_rule(item) for item in items) or "-"))

    async def _mode(self, name: str) -> None:
        if not name:
            choice = await self.view.choose(t("Mod: "), [m.label for m in Mode])
            mode = None if choice is None else list(Mode)[choice]
        else:
            mode = _MODE_NAMES.get(canonical(name))
        if mode is None:
            self._say(t("Modlar: plan, normal, düzenleme, atla"), "uyarı")
            return
        if mode is Mode.BYPASS and not self._bypass_accepted:
            if not await self.view.confirm(t("Açılsın mı?"), t(BYPASS_WARNING)):
                return
            self._bypass_accepted = True
        self.agent.permissions.mode = mode
        self._say(t("Mod: {label}", label=mode.label))

    async def _model(self, rest: str) -> None:
        written, _, model = rest.partition(" ")
        provider_id = canonical(written)
        if not provider_id:
            choice = await self.view.choose(
                t("Sağlayıcı: "),
                [CLOUD_SERVICES[p].name if p in CLOUD_SERVICES else shown(p) for p in PROVIDERS],
            )
            if choice is None:
                return
            provider_id = PROVIDERS[choice]
        if provider_id not in PROVIDERS:
            self._say(t("Sağlayıcılar: {names}", names=", ".join(map(shown, PROVIDERS))), "uyarı")
            return
        model = model.strip()
        if provider_id == "yerel" and not model:
            # Listeden önce varsayılanı açmak, kurulu değilse onu indirmeyi dayatırdı.
            here = [each.id for each in setup.installed_models()]
            if others := [name for name in LOCAL_MODELS if name not in here]:
                names = ", ".join(others)
                self._say(
                    t(
                        "İnik olmayanlar: {names}. İndirmek için: /model {local} AD",
                        names=names,
                        local=shown("yerel"),
                    )
                )
            model = self.settings.local_model
            if here:
                model = await self._choose_model(model if model in here else here[0], here)
        backend = self.session.backend
        provider = await backend.open(provider_id, model)
        if not rest and provider_id != "yerel":
            try:
                chosen = await self._choose_model(
                    provider.model, [m.id for m in await provider.list_models()]
                )
            except BaseException:
                await provider.close()
                raise
            if chosen != provider.model:
                await provider.close()
                provider = await backend.open(provider_id, chosen)
        await self.session.use(provider_id, provider)
        self._say(t("Model: {model}", model=provider.model))

    async def _choose_model(self, current: str, models: list[str]) -> str:
        shown = current or t("bu bilgisayara uygun olan")
        choice = await self.view.choose(t("Model (boş: {shown}): ", shown=shown), models)
        return current if choice is None else models[choice]
