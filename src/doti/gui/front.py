"""``Front``un pencere hâli: olayları sayfaya yollar, sorularının cevabını sayfadan bekler."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from doti.app.display import cards, clean, spoken, token_question, visible, warnings
from doti.core.context import SUMMARY_TITLE
from doti.core.events import (
    AgentEvent,
    Answer,
    ApprovalAnswer,
    ApprovalRequest,
    Notice,
    TextDelta,
    ThinkingDelta,
    ToolCallStarted,
    ToolFinished,
    ToolStarted,
    TurnFinished,
    UsageUpdated,
)
from doti.core.messages import Message
from doti.engine import download
from doti.engine.catalog import format_size
from doti.engine.setup import SetupPlan
from doti.gui import protocol as page
from doti.tools.base import ActionKind

_DELAY = 0.03  # saniye; cevabın parçaları bu aralıkla birleştirilip gönderilir
_TOOL_CHARS = 4000  # araç çıktısının ekranda gösterileni; modele giden kısalmaz
_ANSWERS = {"once": Answer.ONCE, "session": Answer.SESSION, "always": Answer.ALWAYS, "deny": Answer.DENY}


class Window(Protocol):
    """Pencere kabuğundan (``Shell``) beklenenler. Hepsi her iş parçacığından çağrılabilir."""

    stop_key: str
    show_key: str

    def post(self, json_text: str) -> None: ...

    def notify(self, title: str, text: str) -> None: ...

    def pick_folder(self, start: Path) -> Path | None: ...


class WindowFront:
    def __init__(self, window: Window, on_usage: Callable[[], None]) -> None:
        self.partial = ""  # henüz geçmişe eklenmemiş cevap; sayfa yenilenirse kaybolmasın
        self._window = window
        self._on_usage = on_usage
        self._numbers = itertools.count(1)
        self._open: dict[
            int, tuple[page.Approval | page.Question, asyncio.Future[ApprovalAnswer | bool]]
        ] = {}
        self._queue: list[page.Event] = []
        self._timer: asyncio.TimerHandle | None = None
        self._is_ready = False

    # --- sayfaya ----------------------------------------------------------------------------

    def welcome(self, events: Sequence[page.Event]) -> None:
        """Sayfa açıldı ya da yenilendi: önce durum, sonra hâlâ cevap bekleyen sorular."""
        self._is_ready = True
        notes = [event for event in self._queue if isinstance(event, page.Note)]
        self._queue = [*events, *notes, *(event for event, _ in self._open.values())]
        self._flush()

    def send(self, event: page.Event) -> None:
        if not self._is_ready:
            if isinstance(event, page.Note):  # gerisini sayfa hazır olunca durumun tamamıyla alacak
                self._queue.append(event)
            return
        last = self._queue[-1] if self._queue else None
        if isinstance(event, page.Text) and isinstance(last, page.Text):
            self._queue[-1] = page.Text(last.text + event.text)
        elif isinstance(event, page.Thinking) and isinstance(last, page.Thinking):
            self._queue[-1] = page.Thinking(last.text + event.text)
        elif isinstance(event, page.Progress) and isinstance(last, page.Progress) and last.name == event.name:
            self._queue[-1] = event
        else:
            if isinstance(event, page.State | page.Lists):  # bütünüyle yenilenir, eskisi gereksiz
                self._queue = [e for e in self._queue if type(e) is not type(event)]
            self._queue.append(event)
        if self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(_DELAY, self._flush)

    def _flush(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self._queue:
            self._window.post(page.as_json(self._queue))
            self._queue = []

    def say(self, text: str, level: str = "bilgi") -> None:
        self.send(page.Note(clean(text), level))  # type: ignore[arg-type]

    # --- ajanın olayları --------------------------------------------------------------------

    def show(self, event: AgentEvent) -> None:
        match event:
            case TextDelta(text):
                self.partial += text
                self.send(page.Text(clean(text)))
            case ThinkingDelta(text):
                self.send(page.Thinking(clean(text)))
            case ToolCallStarted(name=name):
                self.send(page.ToolDraft(clean(name)))
            case ToolStarted(call, actions):
                self.partial = ""
                self.send(page.ToolStart(call.id, clean(call.name), _lines(actions)))
            case ToolFinished(call, result, denied, held):
                self.partial = ""
                outcome = "held" if held else "denied" if denied else "error" if result.is_error else "ok"
                self.send(page.ToolEnd(call.id, clean(call.name), outcome, _short(result.text)))
            case Notice(text, level):
                self.say(text, level)
            case UsageUpdated():
                self._on_usage()
            case TurnFinished():
                self.partial = ""

    def show_side(self, event: AgentEvent) -> None:
        match event:
            case ToolStarted(call, actions):
                self.send(page.ToolStart(call.id, clean(call.name), _lines(actions), side=True))
            case Notice():
                self.show(event)

    def show_history(self, title: str, history: Sequence[Message]) -> None:
        self.send(page.History(self.transcript(history)))

    def transcript(self, history: Sequence[Message]) -> list[page.HistoryItem]:
        items: list[page.HistoryItem] = []
        for message in history:
            text = spoken(message)
            if message.role == "tool":
                name, ok = clean(message.tool_name or ""), not message.is_error
                items.append(page.HistoryItem("tool", _short(message.text), name, ok))
            elif message.role == "user" and text:
                kind = "summary" if text.startswith(SUMMARY_TITLE) else "user"
                items.append(page.HistoryItem(kind, text))
            elif message.role == "assistant" and text:
                items.append(page.HistoryItem("assistant", text))
        last = next((m.text for m in reversed(history) if m.role == "assistant"), "")
        if rest := clean(self.partial.removeprefix(last)).strip():
            items.append(page.HistoryItem("assistant", rest))
        return items

    @contextmanager
    def progress(self) -> Iterator[download.ProgressCallback]:
        loop = asyncio.get_running_loop()

        def report(progress: download.Progress) -> None:  # özet hesabı ve açma başka iş parçacığında
            event = page.Progress(progress.name, progress.phase, progress.done, progress.total)
            loop.call_soon_threadsafe(self.send, event)

        try:
            yield report
        finally:
            loop.call_soon(self.send, page.ProgressEnd())  # sıradaki son ilerlemeden sonra

    # --- sorular ----------------------------------------------------------------------------

    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        found = cards(request)
        rules = [visible(str(rule)) for rule in request.rules]
        event = page.Approval(next(self._numbers), found, warnings(request), rules)
        return await self._ask(event, "Doti izin istiyor", found[0].summary if found else "")

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        return await self.confirm("Devam edilsin mi?", token_question(used_tokens, limit))

    async def confirm(self, question: str, about: str = "") -> bool:
        return await self._question(page.Question(next(self._numbers), clean(question), clean(about)))

    async def confirm_text(self, title: str, text: str, question: str, about: str = "") -> bool | None:
        note = f"{title}\n{about}".strip()
        return await self._question(page.Question(next(self._numbers), question, clean(note), visible(text)))

    async def offer_download(self, plan: SetupPlan) -> bool:
        files = [page.DownloadItem(d.file.name, format_size(d.remaining)) for d in plan.downloads]
        question = f"Toplam {format_size(plan.remaining_bytes)} indirilsin mi?"
        about = "Yerel model için indirilmesi gerekenler:"
        return await self._question(page.Question(next(self._numbers), question, about, files=files))

    async def _question(self, event: page.Question) -> bool:
        return await self._ask(event, "Doti bir şey soruyor", event.text)

    async def _ask[T: (ApprovalAnswer, bool)](
        self, event: page.Approval | page.Question, title: str, text: str
    ) -> T:
        answer: asyncio.Future[T] = asyncio.get_running_loop().create_future()
        self._open[event.id] = event, answer  # type: ignore[assignment]
        self.send(event)
        self._window.notify(title, text)
        try:
            return await answer
        finally:
            del self._open[event.id]
            self.send(page.Closed(event.id))

    def answer(self, command: page.Approve | page.Reply) -> None:
        """Kapanmış ya da başka türden bir sorunun cevabı işlenmez."""
        event, future = self._open.get(command.id, (None, None))
        if future is None or future.done():
            return
        if isinstance(command, page.Reply) and isinstance(event, page.Question):
            future.set_result(command.yes)
        elif isinstance(command, page.Approve) and isinstance(event, page.Approval):
            answer = _ANSWERS[command.answer]
            if answer in (Answer.SESSION, Answer.ALWAYS) and not event.rules:
                return  # bu iş için kalıcı izin sunulmadı
            future.set_result(ApprovalAnswer(answer, command.note.strip()))


def _lines(actions: Sequence) -> list[str]:
    """Komutun özeti yalnızca klasörünü söyler; kendisi de gösterilir."""
    lines = []
    for action in actions:
        lines.append(action.summary)
        if action.kind is ActionKind.COMMAND:
            lines.append(action.target)
    return [_short(line) for line in dict.fromkeys(lines)]


def _short(text: str) -> str:
    text = clean(text).strip()
    return text if len(text) <= _TOOL_CHARS else f"{text[:_TOOL_CHARS]}\n…"
