"""Terminal görünümü: olayları yazar, onay ister."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING

from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, DownloadColumn, Progress, TaskID, TextColumn, TransferSpeedColumn
from rich.syntax import Syntax
from rich.text import Text

from doti.app.display import FINISH_NOTES, cards, clean, spoken, token_question, visible, warnings
from doti.core import words
from doti.core.context import summary_in
from doti.core.events import (
    AgentEvent,
    Answer,
    ApprovalAnswer,
    ApprovalRequest,
    Notice,
    Remembered,
    ToolFinished,
    ToolStarted,
    TurnFinished,
    UsageUpdated,
)
from doti.core.language import current, t
from doti.core.messages import Message
from doti.core.paths import fold
from doti.engine.catalog import format_size
from doti.providers.base import TextDelta, ThinkingDelta, ToolCallStarted

if TYPE_CHECKING:
    from doti.engine import download
    from doti.engine.setup import SetupPlan

Ask = Callable[[str], Awaitable[str]]

_LEVEL_STYLE = {"bilgi": "dim", "uyarı": "yellow", "hata": "red"}
_SHOWN_CHARS = 600  # sürdürülen sohbetin her mesajından


class View:
    def __init__(self, console: Console, ask: Ask, show_thinking: bool = False) -> None:
        self.console = console
        self.ask = ask
        self.show_thinking = show_thinking
        self._mid_line = False
        self._thinking = False

    # --- olaylar ----------------------------------------------------------------------------

    def _write(self, text: str, style: str = "") -> None:
        self.console.print(
            text, style=style, end="", markup=False, highlight=False, emoji=False, soft_wrap=True
        )
        self._mid_line = not text.endswith("\n")

    def _line(self, text: str, style: str = "") -> None:
        if self._mid_line:
            self.console.print()
            self._mid_line = False
        self.console.print(text, style=style, markup=False, highlight=False, emoji=False)

    def show(self, event: AgentEvent) -> None:
        match event:
            case ThinkingDelta(text):
                if self.show_thinking:
                    self._write(clean(text), "dim italic")
                elif not self._thinking:
                    self._line(t("düşünüyor…"), "dim")
                self._thinking = True
            case TextDelta(text):
                if self._thinking and self.show_thinking:
                    self._line("")
                self._thinking = False
                self._write(clean(text))
            case ToolCallStarted():
                self._thinking = False
            case ToolStarted(_, actions):
                for summary in list(dict.fromkeys(a.summary for a in actions))[:3]:
                    self._line(f"● {clean(summary)}", "cyan")
            case ToolFinished(call, held=True):
                self._line(
                    t("  … {name}: istekte geçmiyor, modele yeniden soruldu", name=call.name), "yellow"
                )
            case ToolFinished(call, result, denied=False) if result.asks_again:
                self._line(t("  … {name}: atlandı", name=call.name), "dim")
            case ToolFinished(call, result, denied):
                first = clean(result.text).strip().split("\n", 1)[0][:160]
                if denied or result.is_error:
                    self._line(f"  ✗ {call.name}: {first}", "yellow")
                else:
                    self._line(f"  ✓ {first}", "green")
            case Notice(text, level):
                self._line(clean(text), _LEVEL_STYLE[level])
            case Remembered(number, text, before):
                self._line(_remembered(number, clean(text), clean(before)), "green")
            case UsageUpdated():
                pass
            case TurnFinished(reason):
                if note := t(FINISH_NOTES.get(reason, "")):
                    self._line(note, "yellow")
                self._line("")
                self._thinking = False

    def show_side(self, event: AgentEvent) -> None:
        match event:
            case ToolStarted(_, actions):
                for summary in list(dict.fromkeys(a.summary for a in actions))[:3]:
                    self._line(f"    ○ {clean(summary)}", "dim cyan")
            case Notice():
                self.show(event)

    def show_history(self, title: str, history: Sequence[Message]) -> None:
        self.show(Notice(t("Sohbet sürdürülüyor: {title}", title=title)))
        for message in history[-6:]:
            if message.role in ("user", "assistant") and (text := spoken(message)):
                if message.role == "user":
                    summary, request = summary_in(text) or ("", text)
                    text = request or summary
                cut = " …" if len(text) > _SHOWN_CHARS else ""
                who = "› " if message.role == "user" else ""
                self.show(Notice(f"{who}{text[:_SHOWN_CHARS]}{cut}"))

    @contextmanager
    def progress(self) -> Iterator[download.ProgressCallback]:
        """Dosya başına bir ilerleme çubuğu."""
        bars = Progress(
            TextColumn("{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            console=self.console,
        )
        tasks: dict[str, TaskID] = {}

        def report(progress: download.Progress) -> None:
            label = f"{t(progress.phase)} {progress.name}"
            if label not in tasks:
                tasks[label] = bars.add_task(label, total=progress.total or None)
            bars.update(tasks[label], completed=progress.done)

        with bars:
            yield report

    # --- onay -------------------------------------------------------------------------------

    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        self._show_request(request)
        options = t("[1] Bir kez izin ver")
        choices = {"1": Answer.ONCE}
        if request.rules:
            names = ", ".join(visible(r.shown) for r in request.rules)
            options += t("\n[2] Bu oturumda hep  ({names})\n[3] Her zaman  ({names})", names=names)
            choices |= {"2": Answer.SESSION, "3": Answer.ALWAYS}
        self._line(t("{options}\n[4] Reddet  (nedenini de yazabilirsin)", options=options))
        while True:
            reply = (await self.ask(t("Seçim: "))).strip()
            key, _, rest = reply.partition(" ")
            if key in choices and not rest:
                return ApprovalAnswer(choices[key])
            if _says_yes(key) and not rest:
                return ApprovalAnswer(Answer.ONCE)
            if key == "4" or fold(key) in words.SAYS_NO:
                return ApprovalAnswer(
                    Answer.DENY, rest.strip() or (await self.ask(t("Neden (boş olabilir): "))).strip()
                )
            self._line(t("1, 4 veya listedeki bir sayıyı yaz."), "yellow")

    def _show_request(self, request: ApprovalRequest) -> None:
        self._line("")
        for card in cards(request):
            body = Text.assemble(card.summary, "\n", ("\n".join(card.targets), "dim"))
            for beside in card.beside:
                body.append(t("\nYanında yazan: {beside}", beside=beside))
            if card.folder:
                body.append(t("\nKlasör: {folder}", folder=card.folder), "dim")
            for host in card.hosts:
                body.append(
                    t("\nBağlanılacak site: {host} (adında İngiliz alfabesinde olmayan harf var)", host=host),
                    "yellow",
                )
            title = t("İzin gerekiyor: {kinds}", kinds=", ".join(card.kinds))
            self.console.print(Panel(body, title=title, border_style="yellow", title_align="left"))
            for detail in card.details:
                lexer = "diff" if detail.startswith(("---", "@@")) else "text"
                self.console.print(Syntax(detail, lexer, word_wrap=True, background_color="default"))
        for warning in warnings(request):
            self._line(warning, "yellow")

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        return await self.confirm(t("Devam edilsin mi?"), token_question(used_tokens, limit))

    async def confirm(self, question: str, about: str = "") -> bool:
        if about:
            self._line(clean(about), "yellow")
        return _says_yes(await self.ask(f"{question} {t('[e/H]')} "))

    async def confirm_text(self, title: str, text: str, question: str, about: str = "") -> bool | None:
        self._line("")
        self.console.print(Panel(Text(visible(text)), title=title, border_style="yellow", title_align="left"))
        if about:
            self._line(about, "yellow")
        try:
            reply = (await self.ask(f"{question} {t('[e/H]')} ")).strip()
        except EOFError:
            return None
        return _says_yes(reply) if reply else None

    async def offer_download(self, plan: SetupPlan) -> bool:
        names = "\n".join(f"  {d.file.name}  {format_size(d.remaining)}" for d in plan.downloads)
        self._line(t("İndirilmesi gerekenler:\n{names}", names=names))
        return await self.confirm(t("Toplam {size} indirilsin mi?", size=format_size(plan.remaining_bytes)))

    async def choose(self, question: str, options: list[str]) -> int | None:
        for number, option in enumerate(options, 1):
            self._line(f"[{number}] {option}")
        reply = (await self.ask(question)).strip()
        return int(reply) - 1 if reply.isdecimal() and 0 < int(reply) <= len(options) else None


def _remembered(number: int, text: str, before: str) -> str:
    if before:
        return t(
            "Not değiştirildi: #{number} {text} (önce: {before})", number=number, text=text, before=before
        )
    return t(
        "Hafızaya eklendi: #{number} {text}  Silmek için: /hafıza sil {number}", number=number, text=text
    )


def _says_yes(reply: str) -> bool:
    return fold(reply.strip()) in words.SAYS_YES[current()]


class DenyAll:
    """Etkileşimsiz kullanımda soracak kimse yok: sorulması gereken her şey reddedilir."""

    def __init__(self, view: View) -> None:
        self.view = view

    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        await asyncio.sleep(0)
        summary = "; ".join(dict.fromkeys(clean(a.summary) for a in request.actions))
        self.view.show(
            Notice(t("İzin gerekiyordu, sorulamadığı için reddedildi: {summary}", summary=summary), "uyarı")
        )
        return ApprovalAnswer(Answer.DENY, t("Etkileşimsiz çalışıyor, onay alınamıyor."))

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        return False
