"""Sohbetin saklanması ve sürdürülmesi."""

from __future__ import annotations

import uuid
from datetime import datetime

from doti.app.front import Front
from doti.core.agent import Agent
from doti.core.events import AgentEvent, Notice, ToolFinished, TurnFinished
from doti.core.language import t
from doti.core.store import SavedChat, Store, StoreError


class ChatLog:
    """Her adımdan sonra saklar: pencere kapatılsa bile en son biten araca kadar olan kalır."""

    def __init__(self, agent: Agent, store: Store, front: Front) -> None:
        self.agent = agent
        self.store = store
        self.front = front
        self.chat_id = uuid.uuid4().hex
        self._saved_at = 0.0
        self._warned = False

    def follow(self, event: AgentEvent) -> None:
        if isinstance(event, ToolFinished | TurnFinished):
            self.save()

    def save(self) -> None:
        if not self.agent.history:
            return
        cwd = self.agent.context.cwd
        try:
            if self.store.saved_at(self.chat_id) != self._saved_at:  # başka bir pencere sürdürdü ya da sildi
                self.chat_id = uuid.uuid4().hex
            state = self.agent.snapshot()
            self._saved_at = self.store.save_chat(self.chat_id, self.agent.title, cwd, state)
        except StoreError as error:
            if not self._warned:
                self.front.show(Notice(t("Sohbet saklanamıyor. {error}", error=error), "uyarı"))
            self._warned = True

    def start_new(self) -> None:
        self.agent.reset()
        self.agent.context.session_id = uuid.uuid4().hex  # /geri-al eski sohbetin işine dokunmasın
        self.chat_id, self._saved_at = uuid.uuid4().hex, 0.0

    def recent(self, limit: int = 10) -> list[SavedChat]:
        """Bu klasördeki sohbetler; açık olan sayılmaz."""
        found = self.store.chats(self.agent.context.cwd, limit + 1)
        return [chat for chat in found if chat.id != self.chat_id][:limit]

    def resume(self, chat: SavedChat) -> None:
        saved_at = self.store.saved_at(chat.id)
        self.agent.restore(self.store.load_chat(chat.id))
        self.chat_id, self._saved_at = chat.id, saved_at
        self.front.show_history(chat.title, self.agent.history)


def chat_line(chat: SavedChat) -> str:
    return f"{chat.title}  ({ago(chat.when)})"


def ago(moment: datetime, now: datetime | None = None) -> str:
    seconds = ((now or datetime.now()) - moment).total_seconds()
    if seconds >= 86400:
        return t("{count} gün önce", count=int(seconds // 86400))
    if seconds >= 3600:
        return t("{count} saat önce", count=int(seconds // 3600))
    if seconds >= 60:
        return t("{count} dakika önce", count=int(seconds // 60))
    return t("az önce")
