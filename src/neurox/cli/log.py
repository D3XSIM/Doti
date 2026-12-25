"""Sohbetin saklanması ve sürdürülmesi."""

from __future__ import annotations

import uuid
from datetime import datetime

from neurox.cli.view import View, clean
from neurox.core.agent import Agent
from neurox.core.events import AgentEvent, Notice, ToolFinished, TurnFinished
from neurox.core.store import SavedChat, Store, StoreError

_SHOWN_CHARS = 600


class ChatLog:
    """Her adımdan sonra saklar: pencere kapatılsa bile en son biten araca kadar olan kalır."""

    def __init__(self, agent: Agent, store: Store, view: View) -> None:
        self.agent = agent
        self.store = store
        self.view = view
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
                self.view.show(Notice(f"Sohbet saklanamıyor. {error}", "uyarı"))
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
        self.view.show(Notice(f"Sohbet sürdürülüyor: {chat.title}"))
        for message in self.agent.history[-6:]:
            if message.role in ("user", "assistant") and (text := message.text.strip()):
                cut = " …" if len(text) > _SHOWN_CHARS else ""
                who = "› " if message.role == "user" else ""
                self.view.show(Notice(f"{who}{clean(text[:_SHOWN_CHARS])}{cut}"))


def chat_line(chat: SavedChat) -> str:
    return f"{chat.title}  ({ago(chat.when)})"


def ago(moment: datetime, now: datetime | None = None) -> str:
    seconds = ((now or datetime.now()) - moment).total_seconds()
    for size, name in ((86400, "gün"), (3600, "saat"), (60, "dakika")):
        if seconds >= size:
            return f"{int(seconds // size)} {name} önce"
    return "az önce"
