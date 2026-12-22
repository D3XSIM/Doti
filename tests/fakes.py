"""Ajan testleri için sahte model, araç ve onaylayıcı."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from neurox.core.events import Answer, ApprovalAnswer, ApprovalRequest
from neurox.core.messages import Message, ToolCall, Usage
from neurox.providers.base import Completed, GenOptions, ModelInfo, Provider, TextDelta, ToolSpec
from neurox.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult


def says(text: str, usage: Usage | None = None) -> Completed:
    return Completed(Message("assistant", text), "end", usage or Usage(10, 5))


def calls(*tool_calls: ToolCall, usage: Usage | None = None) -> Completed:
    return Completed(Message("assistant", tool_calls=list(tool_calls)), "tool_calls", usage or Usage(10, 5))


class FakeProvider(Provider):
    id = "yerel"
    model = "sahte"

    def __init__(
        self, script: Sequence[Completed | Exception], cloud: bool = False, window: int | None = None
    ):
        self.script = list(script)
        self.is_cloud = cloud
        self.window = window
        self.requests: list[list[Message]] = []
        self.options: list[GenOptions] = []

    @property
    def context_length(self) -> int | None:
        return self.window

    async def stream(self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions):
        self.requests.append(list(messages))
        self.options.append(options)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if step.message.text:
            yield TextDelta(step.message.text)
        yield step

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo("sahte")]


class PathArgs(BaseModel):
    yol: str


class FakeTool(Tool[PathArgs]):
    name = "sahte_arac"
    description = "Test aracı"
    args_model = PathArgs

    def __init__(self, kind: ActionKind = ActionKind.READ, name: str = "sahte_arac", **behaviour) -> None:
        self.kind = kind
        self.name = name  # type: ignore[misc]
        self.behaviour = behaviour
        self.ran: list[str] = []
        self.started = asyncio.Event()

    def describe(self, args: PathArgs, ctx: ToolContext) -> list[Action]:
        if args.yol == "bozuk":
            raise ToolError("yol çözülemedi")
        target = args.yol if self.kind is ActionKind.COMMAND else str(Path(ctx.cwd, args.yol))
        return [Action(self.kind, target, self.behaviour.get("summary", "test işlemi"))]

    async def run(self, args: PathArgs, ctx: ToolContext) -> ToolResult:
        self.ran.append(args.yol)
        self.started.set()
        if self.behaviour.get("hang"):
            await asyncio.sleep(60)
        if error := self.behaviour.get("error"):
            raise error
        return ToolResult(
            self.behaviour.get("text", "oldu"),
            untrusted=self.behaviour.get("untrusted", False),
            quoted=self.behaviour.get("quoted", False),
        )


class FakeApprover:
    def __init__(self, *answers: Answer, budget: bool = False, note: str = "") -> None:
        self.answers = list(answers)
        self.budget = budget
        self.note = note
        self.requests: list[ApprovalRequest] = []
        self.budget_asked = 0

    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        self.requests.append(request)
        return ApprovalAnswer(self.answers.pop(0), self.note)

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        self.budget_asked += 1
        return self.budget
