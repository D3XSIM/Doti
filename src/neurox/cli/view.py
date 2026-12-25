"""Terminal görünümü: olayları yazar, onay ister."""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections.abc import Awaitable, Callable

import httpx
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text

from neurox.core.events import (
    AgentEvent,
    Answer,
    ApprovalAnswer,
    ApprovalRequest,
    Notice,
    ToolFinished,
    ToolStarted,
    TurnFinished,
    UsageUpdated,
)
from neurox.providers.base import TextDelta, ThinkingDelta, ToolCallStarted
from neurox.tools.base import ActionKind

Ask = Callable[[str], Awaitable[str]]

# Model ya da bir dosya, ekrana sahte onay penceresi çizebilecek terminal kodları yazamasın.
_CONTROL = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")

# Harf ya da işaret sayılan ama ekranda görünmeyen karakterler. U+FE0F emojilerin parçasıdır, orada kalır.
_BLANK = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\U000e0100-\U000e01ef]"
    "|(?<=[\x00-\x7f\\w\ufe0f])(?<!\u2139)\ufe0f(?!\u20e3)"  # ℹ harf sayılır ama emojidir
)
_HIDDEN = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")

_FINISH = {
    "adım_sınırı": "Adım sınırına ulaşıldı. Devam etmek için “devam et” yaz.",
    "döngü": "Model aynı yerde döndüğü için durduruldu.",
    "bütçe": "Bulut token sınırında duruldu.",
}
_LEVEL_STYLE = {"bilgi": "dim", "uyarı": "yellow", "hata": "red"}


def clean(text: str) -> str:
    return _BIDI.sub("", _CONTROL.sub("", text.replace("\r\n", "\n")))


def visible(text: str) -> str:
    """Onay penceresi için: hiçbir karakter silinmez, görünmeyenler ``\\x1b`` gibi yazılır.

    ``clean`` burada kullanılamaz; sildiği parça yine de çalışırdı.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "␍\n")
    blanks = {match.start() for match in _BLANK.finditer(lines)}
    return "".join(
        c if c in "\n\t" or (unicodedata.category(c) not in _HIDDEN and i not in blanks)
        else c.encode("unicode_escape", "surrogatepass").decode("ascii")
        for i, c in enumerate(lines)
    )  # fmt: skip


def real_host(target: str) -> str:
    """Site adında başka alfabeden, benzer görünen harf olabilir; o zaman gerçekte bağlanılacak ad."""
    if not re.match("https?://", target, re.IGNORECASE):
        return ""
    try:
        host = httpx.URL(target).raw_host.decode("ascii")
    except (httpx.InvalidURL, UnicodeError):
        return ""
    return host if "xn--" in host else ""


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
                    self._line("düşünüyor…", "dim")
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
                self._line(f"  … {call.name}: istekte geçmiyor, modele yeniden soruldu", "yellow")
            case ToolFinished(call, result, denied):
                first = clean(result.text).strip().split("\n", 1)[0][:160]
                if denied or result.is_error:
                    self._line(f"  ✗ {call.name}: {first}", "yellow")
                else:
                    self._line(f"  ✓ {first}", "green")
            case Notice(text, level):
                self._line(clean(text), _LEVEL_STYLE[level])
            case UsageUpdated():
                pass
            case TurnFinished(reason):
                if note := _FINISH.get(reason):
                    self._line(note, "yellow")
                self._line("")
                self._thinking = False

    def show_side(self, event: AgentEvent) -> None:
        """Yardımcının (``alt_gorev``) yaptıkları; cevabı yazılmaz, onu asıl ajan kullanır."""
        match event:
            case ToolStarted(_, actions):
                for summary in list(dict.fromkeys(a.summary for a in actions))[:3]:
                    self._line(f"    ○ {clean(summary)}", "dim cyan")
            case Notice():
                self.show(event)

    def show_text(self, title: str, text: str) -> None:
        self._line("")
        self.console.print(Panel(Text(visible(text)), title=title, border_style="yellow", title_align="left"))

    # --- onay -------------------------------------------------------------------------------

    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        self._show_request(request)
        options = "[1] Bir kez izin ver"
        choices = {"1": Answer.ONCE, "e": Answer.ONCE}
        if request.rules:
            names = ", ".join(visible(str(r)) for r in request.rules)
            options += f"\n[2] Bu oturumda hep  ({names})\n[3] Her zaman  ({names})"
            choices |= {"2": Answer.SESSION, "3": Answer.ALWAYS}
        self._line(f"{options}\n[4] Reddet  (nedenini de yazabilirsin)")
        while True:
            reply = (await self.ask("Seçim: ")).strip()
            key, _, rest = reply.partition(" ")
            if key.casefold() in choices and not rest:
                return ApprovalAnswer(choices[key.casefold()])
            if key.casefold() in ("4", "h", "hayır", "hayir"):
                return ApprovalAnswer(
                    Answer.DENY, rest.strip() or (await self.ask("Neden (boş olabilir): ")).strip()
                )
            self._line("1, 4 veya listedeki bir sayıyı yaz.", "yellow")

    def _show_request(self, request: ApprovalRequest) -> None:
        self._line("")
        # Taşıma gibi tek bir iş birkaç etki bildirir; hepsi aynı kutuda gösterilir.
        for summary in dict.fromkeys(a.summary for a in request.actions):
            actions = [a for a in request.actions if a.summary == summary]
            title = "İzin gerekiyor: " + ", ".join(dict.fromkeys(a.kind.value for a in actions))
            targets = "\n".join(dict.fromkeys(visible(a.target) for a in actions))
            body = Text.assemble(visible(summary), "\n", (targets, "dim"))
            for beside in dict.fromkeys(a.beside for a in actions if a.beside):
                body.append(f"\nYanında yazan: {visible(beside)}")
            if folder := next((a.cwd for a in actions if a.kind is ActionKind.COMMAND and a.cwd), None):
                body.append(f"\nKlasör: {visible(str(folder))}", "dim")
            for host in dict.fromkeys(filter(None, (real_host(a.target) for a in actions))):
                body.append(
                    f"\nBağlanılacak site: {host} (adında İngiliz alfabesinde olmayan harf var)", "yellow"
                )
            self.console.print(Panel(body, title=title, border_style="yellow", title_align="left"))
            for action in actions:
                if action.detail and action.kind is not ActionKind.COMMAND:
                    lexer = "diff" if action.detail.startswith(("---", "@@")) else "text"
                    self.console.print(
                        Syntax(visible(action.detail), lexer, word_wrap=True, background_color="default")
                    )
        if request.reason:
            self._line(clean(request.reason), "yellow")
        if request.foreign:
            self._line(
                f"Dikkat: «{visible(request.foreign)}» senin mesajlarında yok, okunan bir metinde geçiyor.",
                "yellow",
            )
        elif request.unasked:
            self._line("Dikkat: bu iş isteğinde görünmüyor, model yine de yapmak istiyor.", "yellow")

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        self._line(
            f"Bu oturumda buluta {used_tokens:,} token gitti (sınır {limit:,}).".replace(",", "."), "yellow"
        )
        return await self.confirm("Devam edilsin mi?")

    async def confirm(self, question: str) -> bool:
        return (await self.ask(f"{question} [e/H] ")).strip().casefold() in ("e", "evet")

    async def choose(self, question: str, options: list[str]) -> int | None:
        for number, option in enumerate(options, 1):
            self._line(f"[{number}] {option}")
        reply = (await self.ask(question)).strip()
        return int(reply) - 1 if reply.isdecimal() and 0 < int(reply) <= len(options) else None


class DenyAll:
    """Etkileşimsiz kullanımda soracak kimse yok: sorulması gereken her şey reddedilir."""

    def __init__(self, view: View) -> None:
        self.view = view

    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        await asyncio.sleep(0)
        summary = "; ".join(dict.fromkeys(clean(a.summary) for a in request.actions))
        self.view.show(Notice(f"İzin gerekiyordu, sorulamadığı için reddedildi: {summary}", "uyarı"))
        return ApprovalAnswer(Answer.DENY, "Etkileşimsiz çalışıyor, onay alınamıyor.")

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        return False
