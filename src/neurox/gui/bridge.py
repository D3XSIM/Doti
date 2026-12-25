"""Sayfanın istediklerini ajana yaptırır; pencereden ayrı iş parçacığında, kendi asyncio döngüsündedir."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import webbrowser
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path

import httpx
from pydantic import ValidationError

from neurox import __version__
from neurox.app import manage
from neurox.app.backend import PROVIDERS
from neurox.app.display import BYPASS_WARNING, FINISH_NOTES, clean, real_host, visible
from neurox.app.errors import AppError
from neurox.app.log import ago
from neurox.app.session import EXPECTED, App, NoModel, Session
from neurox.core.config import Settings
from neurox.core.permissions import Mode
from neurox.core.store import StoreError
from neurox.gui import protocol as page
from neurox.gui.front import Window, WindowFront
from neurox.providers import keys
from neurox.providers.cloud import CLOUD_SERVICES
from neurox.tools.schedule import delete_job, job_line

_MODES = {"plan": Mode.PLAN, "normal": Mode.NORMAL, "düzenleme": Mode.EDITS, "atla": Mode.BYPASS}
_MODE_IDS = {mode: name for name, mode in _MODES.items()}
_NAMES = {"yerel": "Yerel model", "uyumlu": "Uyumlu sunucu", "tavily": "Tavily (web araması)"} | {
    service.id: service.name for service in CLOUD_SERVICES.values()
}
_TAVILY_KEYS = "https://app.tavily.com"
_CHATS = 100
_NEXT_CHAT = "Yeni sohbette geçerli olur."


class Bridge:
    def __init__(self, settings: Settings, folder: Path, window: Window) -> None:
        self.settings = settings
        self.started = threading.Event()  # bundan sonra her iş parçacığından çağrılabilir
        self._folder = folder
        self._window = window
        self._front = WindowFront(window, self._send_state)
        self._job: asyncio.Task[None] | None = None
        self._busy = ""
        self._asides: set[asyncio.Task[None]] = set()  # işle aynı anda sürebilen küçük istekler
        self._mode_change: asyncio.Task[None] | None = None
        self._bypass_accepted = False
        self._plan_waits = False
        self._is_outdated = False  # açık modelin anahtarı ya da adresi değişti
        self._greeted = False

    # --- her iş parçacığından ---------------------------------------------------------------

    def receive(self, text: str) -> None:
        self._call(lambda: self._receive(text))

    def stop(self) -> None:
        self._call(self._stop_job)

    def quit(self) -> None:
        self._call(self._leave)

    def _call(self, work: Callable[[], None]) -> None:
        with contextlib.suppress(RuntimeError):  # kapanırken gelen son mesaj
            self._loop.call_soon_threadsafe(work)

    # --- ömür -------------------------------------------------------------------------------

    async def run(self) -> None:
        """``quit`` çağrılana kadar sürer; dönünce model sunucusu ve bütün bağlantılar kapanmıştır."""
        self._loop = asyncio.get_running_loop()
        self._leaving = asyncio.Event()
        self._leave = self._leaving.set
        self._app = App(self.settings, self._front)
        self._session = self._start(self._folder, Mode.NORMAL)
        self._begin("Model açılıyor", self._open_first)
        self.started.set()
        try:
            await self._leaving.wait()
        finally:
            tasks = [task for task in (self._job, self._mode_change, *self._asides) if task]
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
            self._front.say("Sayfadan anlaşılmayan bir istek geldi.", "hata")
        except EXPECTED as error:
            self._fail(error)
        except Exception as error:
            self._front.say(f"Beklenmeyen hata: {type(error).__name__}", "hata")

    def _handle(self, command: page.Command) -> None:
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
            case page.ListModels(provider=provider):
                self._aside(self._list_models(provider))
            case page.DeleteJob(number=number):
                self._aside(self._delete_job(number))
            case page.AddNote(text=text):
                self._app.store.add_note(text)
                self._changed(f"Hafızaya yazıldı. {_NEXT_CHAT}")
            case page.DeleteNote(number=number):
                self._app.store.delete_note(number)
                self._changed("Hafızadan silindi. Açık sohbet onu hâlâ görüyor olabilir.")
            case page.AddServer(name=name, target=target, args=args):
                manage.add_server(self.settings, name, target, args)
                self._changed(f"{name} kaydedildi. {_NEXT_CHAT}")
            case page.DeleteServer(name=name):
                manage.remove_server(self.settings, name)
                self._changed(f"{name} silindi. {_NEXT_CHAT}")
            case page.SetKey(name=name, key=key):
                keys.set_key(_known_key(name), key.strip())
                self._changed("Anahtar Windows Kimlik Bilgileri Yöneticisi'ne kaydedildi.")
                self._access_changed(name)
            case page.DeleteKey(name=name):
                keys.delete_key(_known_key(name))
                self._changed("Anahtar silindi.")
                self._access_changed(name)
            case page.SetAddress(url=url, model=model):
                forgot = manage.set_address(self.settings, url, model)
                self._changed(
                    f"Adres kaydedildi.{' Önceki sunucunun API anahtarı silindi.' if forgot else ''}"
                )
                self._access_changed("uyumlu")
            case _ if self._busy:
                self._front.say("Önce çalışan işin bitmesini bekle ya da onu durdur.", "uyarı")
            case _:
                self._handle_alone(command)

    def _handle_alone(self, command: page.Command) -> None:
        """Sohbeti ya da modeli değiştirenler: başka iş çalışırken yapılmaz."""
        match command:
            case page.Send(text=text):
                if isinstance(self._session.agent.provider, NoModel):
                    raise AppError("Önce bir model seç.")
                self._begin("Çalışıyor", lambda: self._turn(text))
            case page.RunPlan(mode=mode):
                if self._plan_waits:
                    self._session.agent.permissions.mode = _MODES[mode]
                    self._begin("Çalışıyor", lambda: self._turn("Planı onaylıyorum, uygula."))
            case page.UseModel(provider=provider, model=model):
                self._begin("Model açılıyor", lambda: self._use_model(provider, model))
            case page.SetThinking(on=on):
                if on != self._thinks():
                    self._session.flip_thinking()
                self._send_state()
            case page.Undo():
                self._begin("Geri alınıyor", self._undo)
            case page.NewChat():
                self._begin("Yeni sohbet açılıyor", self._new_chat)
            case page.OpenChat(id=chat_id):
                self._begin("Sohbet açılıyor", lambda: self._open_chat(chat_id))
            case page.DeleteChat(id=chat_id):
                self._begin("Sohbet siliniyor", lambda: self._delete_chat(chat_id))
            case page.PickFolder():
                self._begin("Klasör seçiliyor", self._pick_folder)

    # --- iş yürütme -------------------------------------------------------------------------

    def _begin(self, name: str, work: Callable[[], Awaitable[None]]) -> None:
        async def job() -> None:
            await self._guard(work())

        self._busy, self._plan_waits = name, False
        self._job = asyncio.create_task(job())
        self._job.add_done_callback(self._finish)
        self._send_state()

    def _finish(self, job: asyncio.Task[None]) -> None:
        """``job``un kendi ``finally``si yetmez: ilk adımını atmadan durdurulan görevin içi hiç çalışmaz."""
        if job.cancelled():
            self._front.say("Vazgeçildi.", "uyarı")
        self._job, self._busy = None, ""
        self._send_state()
        self._send_lists()
        self._renew_model()

    def _stop_job(self) -> None:
        if self._job:
            self._job.cancel()

    def _aside(self, work: Coroutine[None, None, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(self._guard(work))
        self._asides.add(task)
        task.add_done_callback(self._asides.discard)
        return task

    async def _guard(self, work: Awaitable[None]) -> None:
        """Bir hata ya da durdurma yalnızca o işi bitirir."""
        try:
            await work
        except asyncio.CancelledError:
            self._front.say("Vazgeçildi.", "uyarı")
        except EXPECTED as error:
            self._fail(error)
        except Exception as error:  # sohbet beklenmedik bir hatayla kaybolmasın
            self._front.say(f"Beklenmeyen hata: {type(error).__name__}: {error}", "hata")

    def _fail(self, error: Exception) -> None:
        self._front.say(error.text if isinstance(error, AppError) else str(error), "hata")

    # --- sohbet -----------------------------------------------------------------------------

    async def _turn(self, text: str) -> None:
        permissions = self._session.agent.permissions
        planning = permissions.mode is Mode.PLAN
        self._front.send(page.Said(clean(text)))
        note = ""
        try:
            reason = await self._session.turn(text)
            note = FINISH_NOTES.get(reason, "")
            self._plan_waits = planning and reason == "tamam" and permissions.mode is Mode.PLAN
        except asyncio.CancelledError:
            note = "Durduruldu."
        finally:
            self._front.partial = ""
            self._front.send(page.TurnEnd(note, self._plan_waits))
        self._window.notify("NeuroX", note or "İş bitti.")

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
            raise AppError("Bu sohbet artık yok.")
        if chat.id != self._session.log.chat_id:
            self._session.log.resume(chat)

    async def _delete_chat(self, chat_id: str) -> None:
        if not chat_id and not await self._front.confirm(
            "Bütün sohbetler kalıcı olarak silinsin mi?", "Yalnızca bu klasördekiler değil, hepsi silinir."
        ):
            return
        self._app.store.delete_chats(chat_id)
        if chat_id in ("", self._session.log.chat_id):
            await self._new_chat()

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
            raise AppError(f"{provider_id} adında sağlayıcı yok.")
        provider = await self._app.backend.open(provider_id, model)
        await self._session.use(provider_id, provider)
        self._front.say(f"Model: {provider.model}")

    def _access_changed(self, name: str) -> None:
        if name.startswith("mcp:"):
            self._app.forget_servers()
        self._is_outdated |= name == self._session.agent.provider.id
        self._renew_model()

    def _renew_model(self) -> None:
        """Açık model yeni anahtarı ya da adresi kendiliğinden görmez. Çalışan iş eskisiyle biter."""
        if self._is_outdated and not self._busy and not self._leaving.is_set():
            self._is_outdated = False
            self._begin("Model açılıyor", self._reopen_model)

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
                if not await self._front.confirm("Açılsın mı?", BYPASS_WARNING):
                    return
                self._bypass_accepted = True
            permissions.mode = mode
        finally:
            self._send_state()  # vazgeçilince sayfadaki seçim de geri dönsün

    def _thinks(self) -> bool:
        return self._session.agent.config.thinking is not False

    # --- diğer ------------------------------------------------------------------------------

    async def _delete_job(self, number: int) -> None:
        await asyncio.to_thread(delete_job, self._app.store, number)
        self._changed("Görev iptal edildi.")

    async def _open_link(self, url: str) -> None:
        """Adresi model ya da okunan bir sayfa yazmış olabilir: yalnızca web sayfası açılır."""
        try:
            link = httpx.URL(url)
        except httpx.InvalidURL:
            raise AppError("Bu adres açılamıyor.") from None
        if link.scheme not in ("http", "https") or not link.host or link.userinfo:
            raise AppError("Bu adres açılamıyor.")
        about = "Adında İngiliz alfabesinde olmayan harf var; tanıdığın bir siteye benziyor olabilir."
        if (host := real_host(str(link))) and not await self._front.confirm(f"{host} açılsın mı?", about):
            return
        await asyncio.to_thread(webbrowser.open, str(link))

    # --- sayfanın gördüğü -------------------------------------------------------------------

    def _welcome(self) -> None:
        self._allow_desktop()  # kısayollar pencereyle birlikte, ilk sohbetten sonra kurulur
        lists = self._lists()
        history = page.History(self._front.transcript(self._session.agent.history))
        plan = [page.TurnEnd("", plan=True)] if self._plan_waits else []
        self._front.welcome([self._state(), *([lists] if lists else []), history, *plan])
        if not self._greeted:
            self._greeted = True
            for job in self._app.store.unseen_jobs():
                self._front.say(f"Sen yokken çalışan görev: {job_line(job)}")

    def _changed(self, text: str) -> None:
        self._front.say(text)
        self._send_lists()

    def _send_state(self) -> None:
        self._front.send(self._state())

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
            provider_name=_NAMES.get(agent.provider.id, ""),
            model=clean(agent.provider.model),
            providers=[page.Choice(name, _NAMES[name]) for name in PROVIDERS],
            is_cloud=agent.provider.is_cloud,
            thinking=self._thinks(),
            tokens=usage.input_tokens + usage.output_tokens,
            busy=self._busy,
            can_undo=agent.context.undo.has_changes(agent.context.session_id),
            stop_key=self._window.stop_key,
            show_key=self._window.show_key,
        )

    def _lists(self) -> page.Lists | None:
        store, rules = self._app.store, self.settings.permissions
        try:
            chats = store.chats(self._session.agent.context.cwd, _CHATS)
            notes, jobs = store.notes(), store.jobs()
        except StoreError as error:
            self._fail(error)
            return None
        is_open = {connection.name: connection.is_open for connection in self._app.servers.connections()}
        return page.Lists(
            chats=[page.ChatItem(chat.id, clean(chat.title), ago(chat.when)) for chat in chats],
            notes=[page.NoteItem(note.number, clean(note.text)) for note in notes],
            jobs=[page.JobItem(job.number, clean(job_line(job))) for job in jobs],
            servers=[
                page.ServerItem(name, clean(server.url or server.command), is_open.get(name, False))
                for name, server in self.settings.mcp_servers.items()
            ],
            keys=[_key_item(name) for name in self._key_names()],
            allow=[visible(rule) for rule in rules.allow],
            ask=[visible(rule) for rule in rules.ask],
            deny=[visible(rule) for rule in rules.deny],
            session=[visible(str(rule)) for rule in self._session.agent.permissions.session_rules],
            address=self.settings.compat_base_url,
            address_model=self.settings.models.get("uyumlu", ""),
        )

    def _key_names(self) -> list[str]:
        return [*manage.KEY_NAMES, *(f"mcp:{name}" for name in self.settings.mcp_servers)]


def _known_key(name: str) -> str:
    if not manage.is_key_name(name):
        raise AppError("Bu adda anahtar yok.")
    return name


def _key_item(name: str) -> page.KeyItem:
    service = CLOUD_SERVICES.get(name)
    url = service.key_url if service else _TAVILY_KEYS if name == "tavily" else ""
    return page.KeyItem(name, _NAMES.get(name, name), keys.has_key(name), url)
