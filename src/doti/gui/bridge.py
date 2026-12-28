"""Sayfanın istediklerini ajana yaptırır; pencereden ayrı iş parçacığında, kendi asyncio döngüsündedir."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import webbrowser
from collections.abc import Awaitable, Callable, Coroutine
from functools import partial
from pathlib import Path

import httpx
from pydantic import ValidationError

from doti import __version__
from doti.app import manage
from doti.app.backend import PROVIDERS
from doti.app.display import BYPASS_WARNING, FINISH_NOTES, clean, real_host, visible
from doti.app.errors import AppError
from doti.app.log import ago
from doti.app.session import EXPECTED, App, NoModel, Session
from doti.app.update import Setup, SetupLostError, Updater, finish_previous
from doti.core import language
from doti.core.config import Settings, SettingsError
from doti.core.language import later, t
from doti.core.permissions import Mode, shown_rule
from doti.core.prompt import plan_approval
from doti.core.store import Note, StoreError
from doti.engine import setup
from doti.engine.catalog import LOCAL_MODELS, LocalModel, format_size
from doti.gui import protocol as page
from doti.gui.front import Window, WindowFront
from doti.gui.voice import VoiceInput
from doti.providers import keys
from doti.providers.cloud import CLOUD_SERVICES, PROVIDER_NAMES
from doti.tools.schedule import delete_job, job_line

_MODES = {"plan": Mode.PLAN, "normal": Mode.NORMAL, "düzenleme": Mode.EDITS, "atla": Mode.BYPASS}
_MODE_IDS = {mode: name for name, mode in _MODES.items()}
_NAMES = PROVIDER_NAMES | {"tavily": later("Tavily (web araması)")}
_TAVILY_KEYS = "https://app.tavily.com"
_CHATS = 100
_FIRST_MULTILINGUAL = "3.2.0"


class Bridge:
    def __init__(self, settings: Settings, folder: Path, window: Window) -> None:
        self.settings = settings
        self.started = threading.Event()  # bundan sonra her iş parçacığından çağrılabilir
        self.setup: Setup | None = None  # ``run`` döndükten sonra başlatılacak güncelleme
        self._folder = folder
        self._window = window
        self._front = WindowFront(window, self._send_state)
        self._job: asyncio.Task[None] | None = None
        self._busy = ""
        self._asides: set[asyncio.Task[None]] = set()  # işle aynı anda sürebilen küçük istekler
        self._learning: asyncio.Task[None] | None = None  # cevaptan sonra not alma; yeni iş onu keser
        self._learning_chat = ""  # hangi sohbetten
        self._mode_change: asyncio.Task[None] | None = None
        self._bypass_accepted = False
        self._plan_waits = False
        self._is_outdated = False  # açık modelin anahtarı ya da adresi değişti
        self._greeted = False
        self._update_check: asyncio.Task[None] | None = None
        self._voice = VoiceInput(self._front, settings, lambda: self._session.log.chat_id)
        self._speaking: asyncio.Task[None] | None = None

    # --- her iş parçacığından ---------------------------------------------------------------

    def receive(self, text: str) -> None:
        self._call(lambda: self._receive(text))

    def stop(self) -> None:
        def stop_all() -> None:
            self._stop_job()
            self._hush()

        self._call(stop_all)

    def hidden(self) -> None:
        """Pencere gizlendi: görünmeyen bir pencere dinlemeyi sürdürmesin."""

        def hush() -> None:
            if not self._voice.outlives_window:
                self._hush()

        self._call(hush)

    def quit(self, *, may_update: bool = False) -> None:
        """``may_update``: inmiş bir sürüm varsa Doti kapanınca kurulabilir."""

        def leave() -> None:
            release = self._updater.ready
            if may_update and release and self.settings.auto_update and not self.setup:
                self.setup = Setup(release, reopen=False)
            self._leaving.set()
            self._busy = later("Kapanıyor")  # sayfa yeni iş göndertmesin, yarıda kalırdı
            self._send_state()

        self._call(leave)

    def _call(self, work: Callable[[], None]) -> None:
        with contextlib.suppress(RuntimeError):  # kapanırken gelen son mesaj
            self._loop.call_soon_threadsafe(work)

    # --- ömür -------------------------------------------------------------------------------

    async def run(self) -> None:
        """``quit`` çağrılana kadar sürer; dönünce model sunucusu ve bütün bağlantılar kapanmıştır."""
        self._loop = asyncio.get_running_loop()
        self._leaving = asyncio.Event()
        self._updater = Updater(self._send_update)
        self._app = App(self.settings, self._front)
        self._session = self._start(self._folder, Mode.NORMAL)
        self._begin(later("Model açılıyor"), self._open_first)
        self._aside(self._greet_new_version())
        self._watch_updates()
        self.started.set()
        try:
            await self._leaving.wait()
        finally:
            running = (self._job, self._learning, self._mode_change, self._update_check, *self._asides)
            tasks = [task for task in running if task]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._session.agent.provider.close()
            await self._app.close()

    def _start(self, folder: Path, mode: Mode, old: Session | None = None) -> Session:
        session = self._app.start(folder, mode, provider=old.agent.provider if old else None)
        if old:
            session.agent.keep_spending(old.agent)
            session.agent.config.thinking = old.agent.config.thinking
            old.agent.tools.close_sets()
        return session

    def _allow_desktop(self) -> None:
        """Durdurma kısayolu çalışmıyorsa ajan fareyi ve klavyeyi kullanamaz."""
        self._session.agent.context.can_stop = bool(self._window.stop_key)

    async def _open_first(self) -> None:
        await self._app.ask_instructions(self._session)
        provider = await self._app.backend.open(self.settings.provider)
        await self._session.use(self.settings.provider, provider)

    # --- istekler ---------------------------------------------------------------------------

    def _receive(self, text: str) -> None:
        """Hata metinlerine gelen mesaj yazılmaz: içinde API anahtarı olabilir."""
        try:
            self._handle(page.parse(text))
        except ValidationError:
            self._front.say(t("Sayfadan anlaşılmayan bir istek geldi."), "hata")
        except EXPECTED as error:
            self._fail(error)
        except Exception as error:
            self._front.say(t("Beklenmeyen hata: {name}", name=type(error).__name__), "hata")

    def _handle(self, command: page.Command) -> None:
        if self._leaving.is_set() and not isinstance(command, page.Ready):
            return
        match command:
            case page.Ready():
                self._welcome()
            case page.Stop():
                self._stop_job()
            case page.Approve() | page.Reply():
                self._front.answer(command)
            case page.SetMode(mode=mode):
                if self._mode_change:
                    self._mode_change.cancel()
                self._mode_change = self._aside(self._set_mode(_MODES[mode]))
            case page.OpenLink(url=url):
                self._aside(self._open_link(url))
            case page.SetTheme(theme=theme):
                self.settings.theme = theme
                self.settings.save()
                self._window.set_theme(theme)
                self._send_state()
            case page.SetLanguage(language=choice):
                self.settings.language = choice
                self.settings.save()
                language.use(choice)
                self._session.agent.renew_instructions()
                self._window.translate()
                self._send_state()
            case page.SetAutoUpdate(on=on):
                self.settings.auto_update = on
                self.settings.save()
                self._watch_updates()  # kapatılınca süren indirme de durur
                self._send_update()
            case page.Talk(action="start"):
                if not self._speaking or self._speaking.done():
                    self._speaking = self._aside(self._voice.listen())
            case page.Talk(action="finish"):
                self._voice.finish()
            case page.Talk():
                self._hush()
            case page.SetVoice(sends=sends):
                self.settings.voice_sends = sends
                self.settings.save()
                self._send_lists()
            case page.RefreshLists():
                self._send_lists()
            case page.CheckUpdate():
                self._aside(self._updater.check())
            case page.ListModels(provider=provider):
                self._aside(self._list_models(provider))
            case page.DeleteJob(number=number):
                self._aside(self._delete_job(number))
            case page.AddNote(text=text):
                self._app.store.add_note(text)
                self._notes_changed(t("Hafızaya yazıldı."))
            case page.ChangeNote(number=number, text=text):
                done = self._app.store.change_note(number, text)
                self._forget_said()
                self._notes_changed(t("Not değiştirildi.") if done else t("Bu not artık yok."))
            case page.UndoNote(number=number, text=text, before=before):
                self._undo_note(number, text, before)
            case page.DeleteNote(number=number):
                self._app.store.delete_note(number)
                self._forget_said(keep_new=True)
                self._notes_changed(t("Hafızadan silindi."))
            case page.DeleteNotes():
                self._aside(self._delete_notes())
            case page.SetMemory(learns=learns, recalls=recalls):
                self.settings.auto_memory, self.settings.recall_chats = learns, recalls
                self.settings.save()
                if not learns:
                    self._forget_said()
                self._send_lists()
            case page.AddServer(name=name, target=target, args=args):
                manage.add_server(self.settings, name, target, args)
                self._changed(t("{name} kaydedildi. Yeni sohbette geçerli olur.", name=name))
            case page.DeleteServer(name=name):
                manage.remove_server(self.settings, name)
                self._changed(t("{name} silindi. Yeni sohbette geçerli olur.", name=name))
            case page.SetKey(name=name, key=key):
                keys.set_key(_known_key(name), key.strip())
                self._changed(t("Anahtar Windows Kimlik Bilgileri Yöneticisi'ne kaydedildi."))
                self._access_changed(name)
            case page.DeleteKey(name=name):
                keys.delete_key(_known_key(name))
                self._changed(t("Anahtar silindi."))
                self._access_changed(name)
            case page.SetAddress(url=url, model=model):
                forgot = manage.set_address(self.settings, url, model)
                saved = t("Adres kaydedildi.")
                if forgot:
                    saved = t("Adres kaydedildi. Önceki sunucunun API anahtarı silindi.")
                self._changed(saved)
                self._access_changed("uyumlu")
            case _ if self._busy:
                self._front.say(t("Önce çalışan işin bitmesini bekle ya da onu durdur."), "uyarı")
            case _:
                self._handle_alone(command)

    def _handle_alone(self, command: page.Command) -> None:
        """Sohbeti ya da modeli değiştirenler: başka iş çalışırken yapılmaz."""
        match command:
            case page.Send(text=text):
                if isinstance(self._session.agent.provider, NoModel):
                    raise AppError(t("Önce bir model seç."))
                self._begin(later("Çalışıyor"), lambda: self._turn(text))
            case page.RunPlan(mode=mode):
                if self._plan_waits:
                    self._session.agent.permissions.mode = _MODES[mode]
                    self._begin(later("Çalışıyor"), lambda: self._turn(plan_approval()))
            case page.UseModel(provider=provider, model=model):
                self._begin(later("Model açılıyor"), lambda: self._use_model(provider, model))
            case page.SetThinking(on=on):
                if on != self._thinks():
                    self._session.flip_thinking()
                self._send_state()
            case page.Undo():
                self._begin(later("Geri alınıyor"), self._undo)
            case page.NewChat():
                self._begin(later("Yeni sohbet açılıyor"), self._new_chat, keeps_learning=True)
            case page.OpenChat(id=chat_id):
                self._begin(later("Sohbet açılıyor"), lambda: self._open_chat(chat_id), keeps_learning=True)
            case page.DeleteChat(id=chat_id):
                if self._learning and chat_id in ("", self._learning_chat):
                    self._learning.cancel()
                work = partial(self._delete_chat, chat_id)
                self._begin(later("Sohbet siliniyor"), work, keeps_learning=True)
            case page.PickFolder():
                self._begin(later("Klasör seçiliyor"), self._pick_folder, keeps_learning=True)
            case page.InstallUpdate():
                self._begin(later("Güncelleme başlatılıyor"), self._install_update, keeps_plan=True)

    # --- iş yürütme -------------------------------------------------------------------------

    def _begin(
        self,
        name: str,
        work: Callable[[], Awaitable[None]],
        *,
        keeps_plan: bool = False,
        keeps_learning: bool = False,
    ) -> None:
        """``keeps_learning``: iş modeli kullanmıyor; son mesajdan not alma onunla birlikte sürebilir."""

        async def job() -> None:
            await self._guard(work())
            if keeps_plan and self._plan_waits:
                self._front.send(page.TurnEnd("", plan=True))

        # Kesilen mesaja sonraki turda yeniden bakılır. Bırakılmış sohbete ise dönülmez: o beklenir.
        if self._learning and not keeps_learning and self._learning_chat == self._session.log.chat_id:
            self._learning.cancel()
        self._busy, self._plan_waits = name, self._plan_waits and keeps_plan
        self._job = asyncio.create_task(job())
        self._job.add_done_callback(self._finish)
        self._send_state()

    def _finish(self, job: asyncio.Task[None]) -> None:
        """``job``un kendi ``finally``si yetmez: ilk adımını atmadan durdurulan görevin içi hiç çalışmaz."""
        self._job = None
        if self._leaving.is_set() or self.setup:  # kapanıyor
            return
        if job.cancelled():
            self._front.say(t("Vazgeçildi."), "uyarı")
        self._busy = ""
        self._send_state()
        self._send_lists()
        self._renew_model()

    async def _finish_learning(self) -> None:
        """Sonraki istek notu bilsin ve model iki isteği aynı anda almasın."""
        if self._learning:
            await asyncio.wait([self._learning])

    def _stop_job(self) -> None:
        for task in (self._job, self._learning):
            if task:
                task.cancel()

    def _hush(self) -> None:
        if self._speaking:
            self._speaking.cancel()

    def _aside(self, work: Coroutine[None, None, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(self._guard(work))
        self._asides.add(task)
        task.add_done_callback(self._asides.discard)
        task.add_done_callback(lambda _: work.close())  # başlamadan iptal edildiyse Python uyarırdı
        return task

    async def _guard(self, work: Awaitable[None]) -> None:
        """Bir hata ya da durdurma yalnızca o işi bitirir."""
        try:
            await work
        except asyncio.CancelledError:
            self._front.say(t("Vazgeçildi."), "uyarı")
        except EXPECTED as error:
            self._fail(error)
        except Exception as error:  # sohbet beklenmedik bir hatayla kaybolmasın
            self._front.say(
                t("Beklenmeyen hata: {name}: {error}", name=type(error).__name__, error=error), "hata"
            )

    def _fail(self, error: Exception) -> None:
        self._front.say(error.text if isinstance(error, AppError) else str(error), "hata")

    # --- sohbet -----------------------------------------------------------------------------

    async def _turn(self, text: str) -> None:
        permissions = self._session.agent.permissions
        planning = permissions.mode is Mode.PLAN
        self._front.send(page.Said(clean(text)))
        note = reason = ""
        try:
            await self._finish_learning()
            reason = await self._session.turn(text)
            note = t(FINISH_NOTES.get(reason, ""))
            self._plan_waits = planning and reason == "tamam" and permissions.mode is Mode.PLAN
        except asyncio.CancelledError:
            reason, note = "durduruldu", t("Durduruldu.")
        finally:
            self._front.partial = ""
            self._front.send(page.TurnEnd(note, self._plan_waits))
        self._window.notify("Doti", note or t("İş bitti."))
        if reason not in ("durduruldu", "hata"):
            self._learning_chat = self._session.log.chat_id
            self._learning = asyncio.create_task(self._learn(self._session))

    async def _learn(self, session: Session) -> None:
        """Cevap bittikten sonra, kullanıcıyı bekletmeden. Not alınamaması sohbeti ilgilendirmez."""
        chat = session.log.chat_id
        with contextlib.suppress(*EXPECTED):
            await session.learn()
        if self._session is not session or session.log.chat_id != chat:
            self._session.agent.renew_instructions()  # bu arada açılan sohbet notu bilmiyor
        self._send_lists()
        self._send_state()

    async def _new_chat(self) -> None:
        agent = self._session.agent
        if await self._app.refresh_servers():
            await self._move(agent.context.cwd, agent.permissions.mode)
        else:
            self._session.log.start_new()
            self._send_history()

    async def _move(self, folder: Path, mode: Mode) -> None:
        """Açık model aynı kalır, sohbet yeniden başlar."""
        await self._app.refresh_servers()
        self._session = self._start(folder, mode, self._session)
        self._allow_desktop()
        self._send_history()
        self._send_state()
        await self._app.ask_instructions(self._session)

    async def _open_chat(self, chat_id: str) -> None:
        cwd = self._session.agent.context.cwd
        chat = next((c for c in self._app.store.chats(cwd, _CHATS) if c.id == chat_id), None)
        if chat is None:
            raise AppError(t("Bu sohbet artık yok."))
        if chat.id != self._session.log.chat_id:
            self._session.log.resume(chat)

    async def _delete_chat(self, chat_id: str) -> None:
        if not chat_id and not await self._front.confirm(
            t("Bütün sohbetler kalıcı olarak silinsin mi?"),
            t("Yalnızca bu klasördekiler değil, hepsi silinir."),
        ):
            return
        self._app.store.delete_chats(chat_id)
        if chat_id in ("", self._session.log.chat_id):
            await self._new_chat()

    async def _delete_notes(self) -> None:
        if await self._front.confirm(t("Hafızadaki bütün notlar kalıcı olarak silinsin mi?")):
            self._app.store.delete_notes()
            self._forget_said()
            self._notes_changed(t("Bütün notlar silindi."))

    async def _undo(self) -> None:
        self._front.say(await self._session.undo())

    async def _pick_folder(self) -> None:
        picked = await asyncio.to_thread(self._window.pick_folder, self._session.agent.context.cwd)
        if picked is None:
            return
        picked = picked.resolve()  # yoksa klasör kuralları bağlantıyla açılan klasörü tanımaz
        self.settings.window_folder = str(picked)
        self.settings.save()
        await self._move(picked, Mode.NORMAL)

    # --- model ve mod -----------------------------------------------------------------------

    async def _use_model(self, provider_id: str, model: str) -> None:
        if provider_id not in PROVIDERS:
            raise AppError(t("{provider_id} adında sağlayıcı yok.", provider_id=provider_id))
        await self._finish_learning()
        provider = await self._app.backend.open(provider_id, model)
        await self._session.use(provider_id, provider)
        self._front.say(t("Model: {model}", model=provider.model))

    def _access_changed(self, name: str) -> None:
        if name.startswith("mcp:"):
            self._app.forget_servers()
        self._is_outdated |= name == self._session.agent.provider.id
        self._renew_model()

    def _renew_model(self) -> None:
        """Açık model yeni anahtarı ya da adresi kendiliğinden görmez. Çalışan iş eskisiyle biter."""
        if self._is_outdated and not self._busy and not self._leaving.is_set():
            self._is_outdated = False
            self._begin(later("Model açılıyor"), self._reopen_model)

    async def _reopen_model(self) -> None:
        old = self._session.agent.provider
        self._session.agent.set_provider(NoModel())  # yenisi açılamazsa da eskisi kullanılmasın
        await old.close()
        await self._use_model(old.id, "" if old.id == "uyumlu" else old.model)

    async def _list_models(self, provider_id: str) -> None:
        found = await self._app.backend.list_models(provider_id)
        current = (
            self.settings.local_model if provider_id == "yerel" else self.settings.models.get(provider_id)
        )
        items = [page.Choice(model, clean(model)) for model in found]
        self._front.send(page.Models(provider_id, current or "", items))

    async def _set_mode(self, mode: Mode) -> None:
        permissions = self._session.agent.permissions  # soru sorulurken başka klasöre geçilebilir
        try:
            if mode is Mode.BYPASS and not self._bypass_accepted:
                if not await self._front.confirm(t("Açılsın mı?"), t(BYPASS_WARNING)):
                    return
                self._bypass_accepted = True
            permissions.mode = mode
        finally:
            self._send_state()  # vazgeçilince sayfadaki seçim de geri dönsün

    def _thinks(self) -> bool:
        return self._session.agent.config.thinking is not False

    # --- güncelleme -------------------------------------------------------------------------

    def _watch_updates(self) -> None:
        if self._update_check:
            self._update_check.cancel()
        self._update_check = asyncio.create_task(self._updater.watch(lambda: self.settings.auto_update))

    async def _greet_new_version(self) -> None:
        if await finish_previous():
            self._front.say(t("Doti {__version__} sürümüne güncellendi.", __version__=__version__))
            if __version__ == _FIRST_MULTILINGUAL and language.current() != "tr":
                self._front.say(f"Türkçe için: {t('Ayarlar')} > {t('Genel')}")  # önceki sürüm hep Türkçeydi

    async def _install_update(self) -> None:
        if not (release := self._updater.ready):
            raise AppError(t("Kurulmayı bekleyen bir güncelleme yok."))
        update = Setup(release, reopen=True)
        try:
            await asyncio.to_thread(update.check)  # sorun varsa kapanmadan önce söylensin
        except SetupLostError:
            self._aside(self._updater.check())
            raise
        self.setup = update
        self._window.leave()

    # --- diğer ------------------------------------------------------------------------------

    async def _delete_job(self, number: int) -> None:
        await asyncio.to_thread(delete_job, self._app.store, number)
        self._changed(t("Görev iptal edildi."))

    async def _open_link(self, url: str) -> None:
        """Adresi model ya da okunan bir sayfa yazmış olabilir: yalnızca web sayfası açılır."""
        try:
            link = httpx.URL(url)
        except httpx.InvalidURL:
            raise AppError(t("Bu adres açılamıyor.")) from None
        if link.scheme not in ("http", "https") or not link.host or link.userinfo:
            raise AppError(t("Bu adres açılamıyor."))
        about = t("Adında İngiliz alfabesinde olmayan harf var; tanıdığın bir siteye benziyor olabilir.")
        if (host := real_host(str(link))) and not await self._front.confirm(
            t("{host} açılsın mı?", host=host), about
        ):
            return
        await asyncio.to_thread(webbrowser.open, str(link))

    # --- sayfanın gördüğü -------------------------------------------------------------------

    def _welcome(self) -> None:
        self._allow_desktop()  # kısayollar pencereyle birlikte, ilk sohbetten sonra kurulur
        lists = self._lists()
        history = page.History(self._front.transcript(self._session.agent.history))
        plan = [page.TurnEnd("", plan=True)] if self._plan_waits else []
        parts = [self._state(), self._update(), *([lists] if lists else []), history, *plan]
        self._front.welcome([*parts, self._voice.stage])
        if not self._greeted:
            self._greeted = True
            for job in self._app.store.unseen_jobs():
                self._front.say(t("Sen yokken çalışan görev: {job}", job=job_line(job)))

    def _undo_note(self, number: int, shown: str, before: str) -> None:
        """Sohbete not yazılmaz: süren cevabı ikiye bölerdi. Sonucu geri al satırının kendisi gösterir."""
        now = next((n.text for n in self._app.store.notes() if n.number == number), "")
        done = clean(now) == shown and self._app.store.undo_note(number, now, before)
        self._forget_said(keep_new=True)
        self._session.agent.renew_instructions()
        self._front.send(page.NoteUndone(number, shown, done))
        self._send_lists()

    def _forget_said(self, *, keep_new: bool = False) -> None:
        """Kullanıcı notlarla kendisi ilgilendi: son yazdıklarına bakılıp aynısı yeniden not edilmesin.

        ``keep_new``: silinen not, henüz bakılmamış mesajdan alınmış olamaz; ona yine bakılır.
        """
        if self._learning:
            self._learning.cancel()
        self._session.agent.skip_learning(keep_new=keep_new)

    def _notes_changed(self, text: str) -> None:
        self._session.agent.renew_instructions()
        self._changed(text)

    def _changed(self, text: str) -> None:
        self._front.say(text)
        self._send_lists()

    def _send_state(self) -> None:
        self._front.send(self._state())

    def _send_update(self) -> None:
        self._front.send(self._update())

    def _send_lists(self) -> None:
        if lists := self._lists():
            self._front.send(lists)

    def _send_history(self) -> None:
        self._front.send(page.History(self._front.transcript(self._session.agent.history)))

    def _state(self) -> page.State:
        agent, log = self._session.agent, self._session.log
        usage = agent.session_usage
        return page.State(
            version=__version__,
            folder=str(agent.context.cwd),
            title=clean(agent.title),
            chat=log.chat_id,
            mode=_MODE_IDS[agent.permissions.mode],
            modes=[page.Choice(name, mode.label) for name, mode in _MODES.items()],
            provider=agent.provider.id,
            provider_name=t(_NAMES.get(agent.provider.id, "")),
            model=clean(agent.provider.model),
            providers=[page.Choice(name, t(_NAMES[name])) for name in PROVIDERS],
            is_cloud=agent.provider.is_cloud,
            thinking=self._thinks(),
            tokens=usage.input_tokens + usage.output_tokens,
            busy=self._busy,
            busy_text=t(self._busy),
            can_undo=agent.context.undo.has_changes(agent.context.session_id),
            stop_key=language.key_name(self._window.stop_key),
            show_key=language.key_name(self._window.show_key),
            theme=self.settings.theme,
            language=language.current(),
            language_choice=self.settings.language,
            languages=[
                page.Choice("", t("Windows'un dili")),
                *(page.Choice(code, name) for code, name in language.LANGUAGES.items()),
            ],
        )

    def _update(self) -> page.Update:
        found = self._updater
        version, notes = (found.release.version, found.release.notes) if found.release else ("", "")
        return page.Update(
            found.stage, self.settings.auto_update, version, notes, found.percent, clean(found.error)
        )

    def _lists(self) -> page.Lists | None:
        store, rules = self._app.store, self.settings.permissions
        try:
            chats = store.chats(self._session.agent.context.cwd, _CHATS)
            notes, jobs = store.notes(), store.jobs()
        except StoreError as error:
            self._fail(error)
            return None
        installed, saved = setup.installed_models(), self._saved()
        is_open = {connection.name: connection.is_open for connection in self._app.servers.connections()}
        return page.Lists(
            chats=[page.ChatItem(chat.id, clean(chat.title), ago(chat.when)) for chat in chats],
            notes=[page.NoteItem(note.number, clean(note.text), _about(note)) for note in reversed(notes)],
            jobs=[page.JobItem(job.number, clean(job_line(job))) for job in jobs],
            servers=[
                page.ServerItem(name, clean(server.url or server.command), is_open.get(name, False))
                for name, server in self.settings.mcp_servers.items()
            ],
            keys=[_key_item(name) for name in self._key_names()],
            allow=[visible(shown_rule(rule)) for rule in rules.allow],
            ask=[visible(shown_rule(rule)) for rule in rules.ask],
            deny=[visible(shown_rule(rule)) for rule in rules.deny],
            session=[visible(rule.shown) for rule in self._session.agent.permissions.session_rules],
            address=saved.compat_base_url,
            address_model=saved.models.get("uyumlu", ""),
            models=[
                *(page.ModelItem("yerel", m.id, m.title, format_size(m.size)) for m in installed),
                *_connected_models(saved),
            ],
            downloads=[
                page.ModelItem("yerel", m.id, m.title, _download_about(m))
                for m in LOCAL_MODELS.values()
                if m not in installed
            ],
            learns=self.settings.auto_memory,
            recalls=self.settings.recall_chats,
            voice_sends=self.settings.voice_sends,
        )

    def _saved(self) -> Settings:
        """Diskteki ayarlar: sunucunun adresi terminalden de kaydedilir ve model onunla açılır."""
        try:
            return Settings.read()
        except SettingsError:
            return self.settings

    def _key_names(self) -> list[str]:
        return [*manage.KEY_NAMES, *(f"mcp:{name}" for name in self.settings.mcp_servers)]


def _connected_models(settings: Settings) -> list[page.ModelItem]:
    """Anahtarı ya da adresi girilmiş servisler, en son kullanılan modelleriyle."""
    ready = [name for name in CLOUD_SERVICES if keys.has_key(name)]
    if settings.compat_base_url:
        ready.append("uyumlu")
    last = settings.models
    return [page.ModelItem(name, "", t(_NAMES[name]), clean(last.get(name, ""))) for name in ready]


def _about(note: Note) -> str:
    if note.when is None:
        return ""
    when = ago(note.when)
    return t("Doti not aldı, {when}", when=when) if note.learned else t("Sen ekledin, {when}", when=when)


def _download_about(model: LocalModel) -> str:
    left = setup.remaining_bytes(model)
    size = format_size(left)
    return f"{t(model.about)} {size if left == model.size else t('{size} kaldı.', size=size)}"


def _known_key(name: str) -> str:
    if not manage.is_key_name(name):
        raise AppError(t("Bu adda anahtar yok."))
    return name


def _key_item(name: str) -> page.KeyItem:
    service = CLOUD_SERVICES.get(name)
    url = service.key_url if service else _TAVILY_KEYS if name == "tavily" else ""
    return page.KeyItem(name, t(_NAMES.get(name, name)), keys.has_key(name), url)
