"""Ajanı kurar ve bir sohbette yapılabilenleri toplar. Terminal de pencere de bunun üstündedir."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from doti.app.backend import Backend
from doti.app.errors import AppError
from doti.app.front import Front
from doti.app.log import ChatLog
from doti.browser.session import Browser
from doti.core.agent import Agent, AgentConfig, LocalOnlyError
from doti.core.config import McpServer, Settings, SettingsError, undo_dir
from doti.core.events import Approver, Notice, Remembered, TurnFinished
from doti.core.instructions import FILE_NAME, read_instructions
from doti.core.language import t
from doti.core.messages import Message
from doti.core.permissions import Mode, PermissionEngine, Rule
from doti.core.prompt import lasting_notes
from doti.core.schedule import ScheduleError
from doti.core.side import run_side
from doti.core.store import MAX_NOTES, Store, StoreError
from doti.core.undo import UndoError, UndoStore
from doti.engine.catalog import EngineError
from doti.providers.base import (
    ErrorKind,
    GenOptions,
    ModelInfo,
    Provider,
    ProviderError,
    StreamEvent,
    ToolSpec,
)
from doti.providers.keys import KeyStoreError
from doti.tools import core_set
from doti.tools._job import finish_in_thread
from doti.tools.base import ToolContext
from doti.tools.mcp import Connection, McpServers

EXPECTED = (
    AppError, EngineError, KeyStoreError, LocalOnlyError, ProviderError, ScheduleError, SettingsError,
    StoreError, UndoError,
)  # fmt: skip


class NoModel(Provider):
    """Henüz model yok: pencere, model yüklenirken ya da açılamazsa da kullanılabilsin diye durur."""

    id = "yok"
    model = ""
    is_cloud = False

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> AsyncIterator[StreamEvent]:
        raise ProviderError(ErrorKind.BAD_REQUEST, t("Önce bir model seç."))
        yield

    async def list_models(self) -> list[ModelInfo]:
        return []


@dataclass(slots=True)
class Session:
    """Bir klasördeki sohbet."""

    agent: Agent
    backend: Backend
    front: Front
    settings: Settings
    log: ChatLog
    servers: Sequence[Connection] = ()
    instructions: str = ""  # onaylanmış DOTI.md

    @property
    def store(self) -> Store:
        return self.log.store

    async def turn(self, text: str) -> str:
        """Bir isteği yapar, her adımda saklar. Bitiş nedenini döndürür; durdurulursa iptal dışarı çıkar."""
        reason = "hata"
        learns = self.settings.auto_memory
        try:
            async for event in self.agent.run(text):
                self.front.show(event)
                self.log.follow(event)
                if isinstance(event, TurnFinished):
                    reason = event.reason
        finally:
            self.log.save()  # durdurulan tur bitiş olayı göndermez
            if not learns:
                self.agent.skip_learning()  # sonradan açılsa da: bunu yazarken kapalıydı
        return reason

    async def learn(self) -> None:
        """Kullanıcının son sözlerinden kalıcı olanları not eder ve neyi not ettiğini gösterir."""
        if not self.settings.auto_memory:
            self.agent.skip_learning()
            return
        notes = self.store.notes()
        found = await self.agent.learn(notes)
        for finding in sorted(found, key=lambda each: not each.number):  # düzeltmeye dolu hafızada da yer var
            old = next((note.text for note in notes if note.number == finding.number), "")
            if old:
                if self.store.change_note(finding.number, finding.text, learned=True):
                    self.front.show(Remembered(finding.number, finding.text, old))
            elif len(notes) >= MAX_NOTES:
                self.front.show(Notice(t("Hafıza dolu olduğu için yeni not alınamadı."), "uyarı"))
                return
            else:
                note = self.store.add_note(finding.text, learned=True)
                notes.append(note)
                self.front.show(Remembered(note.number, note.text))

    async def use(self, provider_id: str, provider: Provider) -> None:
        """Açılmış modele geçer; geçilemezse onu kapatır, eskisi kalır."""
        old = self.agent.provider
        try:
            self.agent.set_provider(provider)
        except BaseException:
            await provider.close()
            raise
        await old.close()
        self.settings.provider = provider_id  # type: ignore[assignment]
        self.settings.models[provider_id] = provider.model
        if provider_id == "yerel":
            self.settings.local_model = provider.model
        self.settings.save()

    def flip_thinking(self) -> bool:
        self.agent.config.thinking = self.agent.config.thinking is False  # ayarsızken açıktır
        self.settings.thinking = self.agent.config.thinking
        self.settings.save()
        return self.agent.config.thinking

    async def undo(self) -> str:
        context = self.agent.context
        try:
            return await finish_in_thread(lambda _stop: context.undo.undo_last(context.session_id), str)
        except asyncio.CancelledError as cancelled:
            # Başlayan geri alma yarıda kesilmez; "Vazgeçildi" demek yanlış olurdu.
            return " ".join(getattr(cancelled, "__notes__", []))


class App:
    """Klasör ve sohbet değişse de açık kalanlar: model sunucusu, tarayıcı, MCP bağlantıları, kayıtlar."""

    def __init__(self, settings: Settings, front: Front) -> None:
        self.settings = settings
        self.front = front
        self.store = Store()
        self.backend = Backend(settings, front)
        self.browser = Browser()
        self.servers = McpServers(settings.mcp_servers)
        self._loaded: dict[str, McpServer] | None = dict(settings.mcp_servers)

    def forget_servers(self) -> None:
        """Bir sunucunun anahtarı değişti: listesi aynı olsa da sonraki sohbette yeniden bağlanılır."""
        self._loaded = None

    async def refresh_servers(self) -> bool:
        """Sunucu listesi değiştiyse yeni listeye geçer; bundan sonra başlatılan sohbetler onu görür."""
        if self._loaded == self.settings.mcp_servers:
            return False
        await self.servers.close()
        self.servers = McpServers(self.settings.mcp_servers)
        self._loaded = dict(self.settings.mcp_servers)
        return True

    async def close(self) -> None:
        await asyncio.to_thread(self.browser.close)
        await self.servers.close()
        await self.backend.close()

    def start(
        self,
        cwd: Path,
        mode: Mode,
        *,
        provider: Provider | None = None,
        approver: Approver | None = None,
        is_job: bool = False,
    ) -> Session:
        """``is_job``: zamanlanmış görev, onaylanırken yazandan fazlasını yapamaz."""
        settings, store = self.settings, self.store
        rules = settings.permissions
        if is_job:
            rules = rules.model_copy(update={"allow": [], "deny": [*rules.deny, "Uygulama(*)"]})
        permissions = PermissionEngine(rules, cwd, mode, settings.local_only_dirs)

        def save_rules(rules: Sequence[Rule]) -> None:
            settings.permissions.allow += [str(r) for r in rules if str(r) not in settings.permissions.allow]
            settings.save()

        def notes(cloud: bool) -> str:
            text = session.instructions if session else ""
            if text and permissions.is_local_only(cwd / FILE_NAME):
                permissions.touched_local_only |= not cloud
                text = "" if cloud else text
            try:
                return lasting_notes(store.notes(), text, list(settings.mcp_servers))
            except StoreError:
                return lasting_notes([], text, list(settings.mcp_servers))

        def current_model() -> tuple[str, str]:
            return agent.provider.id, agent.provider.model

        session: Session | None = None  # notes, ajan kurulurken de çağrılır
        agent = Agent(
            provider or NoModel(),
            core_set.default_registry(
                self.browser, store, current_model, self.servers.sets(), lambda: settings.recall_chats
            ),
            permissions,
            ToolContext(cwd, UndoStore(undo_dir()), uuid.uuid4().hex),
            approver or self.front,
            AgentConfig(
                max_steps=settings.max_steps,
                thinking=settings.thinking,
                cloud_token_limit=settings.cloud_token_limit,
            ),
            save_rules,
            notes,
        )
        agent.context.delegate = partial(run_side, agent)
        agent.on_side_event = self.front.show_side
        log = ChatLog(agent, store, self.front)
        session = Session(agent, self.backend, self.front, settings, log, self.servers.connections())
        return session

    async def ask_instructions(self, session: Session) -> None:
        """``DOTI.md``: başkasının klasöründe başkasının talimatı olabilir, içeriği bir kez onaylatılır."""
        found = read_instructions(session.agent.context.cwd)
        if found is None or not session.agent.permissions.may_read(found.path):
            return
        accepted = self.store.instructions_accepted(found.path, found.digest)
        if accepted is None:
            accepted = await self.front.confirm_text(
                t("{file_name}: bu klasördeki proje talimatı", file_name=FILE_NAME),
                found.text,
                t("Bu klasörde model bu talimata uysun mu?"),
                t("Dosya uzun; yalnızca gösterilen bölümü kullanılır.") if found.cut else "",
            )
            if accepted is None:  # sorulamadı ya da geçildi: karar verilmiş sayılmaz
                self.front.show(
                    Notice(t("{file_name} onaylanmadığı için kullanılmıyor.", file_name=FILE_NAME), "uyarı")
                )
                return
            self.store.accept_instructions(found.path, found.digest, accepted)
        if accepted:
            session.instructions = found.text
            session.agent.set_provider(session.agent.provider)  # sistem metni yeniden kurulsun
