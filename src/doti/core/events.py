"""Ajanın arayüze yayınladığı olaylar ve arayüzden beklediği cevaplar."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

from doti.core.messages import ToolCall, Usage
from doti.core.permissions import Rule
from doti.providers.base import TextDelta, ThinkingDelta, ToolCallStarted
from doti.tools.base import Action, ToolResult


@dataclass(frozen=True, slots=True)
class ToolStarted:
    call: ToolCall
    actions: list[Action]


@dataclass(frozen=True, slots=True)
class ToolFinished:
    call: ToolCall
    result: ToolResult
    denied: bool = False
    held: bool = False  # çalıştırılmadı: modele bunun gerçekten istenip istenmediği soruldu


@dataclass(frozen=True, slots=True)
class Notice:
    text: str
    level: Literal["bilgi", "uyarı", "hata"] = "bilgi"


@dataclass(frozen=True, slots=True)
class Remembered:
    """Kullanıcının sözünden kendiliğinden not alındı."""

    number: int
    text: str
    before: str = ""  # doluysa yeni not değil, bunun yerine geçti


@dataclass(frozen=True, slots=True)
class UsageUpdated:
    turn: Usage
    session: Usage


@dataclass(frozen=True, slots=True)
class TurnFinished:
    reason: Literal["tamam", "adım_sınırı", "hata", "döngü", "bütçe"]


AgentEvent = (
    TextDelta
    | ThinkingDelta
    | ToolCallStarted
    | ToolStarted
    | ToolFinished
    | Notice
    | Remembered
    | UsageUpdated
    | TurnFinished
)


class Answer(StrEnum):
    ONCE = "bir kez"
    SESSION = "bu oturumda"
    ALWAYS = "her zaman"
    DENY = "reddet"


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    call: ToolCall
    actions: list[Action]
    reason: str
    rules: list[Rule]  # boşsa yalnızca "bir kez" sunulur
    foreign: str = ""  # kullanıcının mesajlarında olmayan, yalnızca okunan metinde geçen hedef adı
    unasked: bool = False  # kullanıcının isteğinde görünmüyor, model yine de ısrar etti


@dataclass(frozen=True, slots=True)
class ApprovalAnswer:
    answer: Answer
    note: str = ""  # reddederken modele iletilecek neden


class Approver(Protocol):
    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer: ...

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool: ...
