import asyncio
import io

import pytest
from fakes import FakeApprover, FakeProvider, FakeTool, calls, says
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from neurox.cli.chat import Chat
from neurox.cli.view import View
from neurox.core.agent import Agent
from neurox.core.config import PermissionRules, Settings
from neurox.core.messages import ToolCall
from neurox.core.permissions import Mode, PermissionEngine
from neurox.core.undo import UndoStore
from neurox.tools.base import ActionKind, ToolContext, ToolRegistry

SHIFT_TAB = "\x1b[Z"


@pytest.fixture
def terminal():
    with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
        yield keys


def make(tmp_path, script, answers=(), tools=(), mode=Mode.NORMAL, cloud=False):
    replies = list(answers)

    async def ask(_question):
        return replies.pop(0)

    view = View(Console(file=io.StringIO(), width=120), ask)
    agent = Agent(
        FakeProvider(script, cloud),
        ToolRegistry(list(tools)),
        PermissionEngine(PermissionRules(), tmp_path, mode),
        ToolContext(tmp_path, UndoStore(tmp_path / "undo"), "t"),
        FakeApprover(),
    )
    return Chat(agent, None, view, Settings()), view.console.file


async def test_messages_and_exit(tmp_path, terminal):
    chat, out = make(tmp_path, [says("selam!")])
    terminal.send_text("merhaba\r/yardım\r/uçur\r/çık\r")
    await asyncio.wait_for(chat.run(), 10)
    text = out.getvalue()
    assert "selam!" in text and "/geri-al" in text and "/uçur diye bir komut yok" in text


async def test_shift_tab_cycles_without_reaching_bypass(tmp_path, terminal):
    chat, _ = make(tmp_path, [says("a"), says("b"), says("c")], answers=["3"])
    seen = []
    original = chat._stream

    async def spy(text):
        seen.append(chat.agent.permissions.mode)
        return await original(text)

    chat._stream = spy
    terminal.send_text(f"{SHIFT_TAB}x\r{SHIFT_TAB}y\r{SHIFT_TAB}z\r/çık\r")
    await asyncio.wait_for(chat.run(), 10)
    assert seen == [Mode.EDITS, Mode.PLAN, Mode.NORMAL]


async def test_bypass_needs_confirmation(tmp_path, terminal):
    chat, _ = make(tmp_path, [], answers=["h", "e"])
    await chat._run_command("mod", "atla")
    assert chat.agent.permissions.mode is Mode.NORMAL
    await chat._run_command("mod", "atla")
    assert chat.agent.permissions.mode is Mode.BYPASS


async def test_approved_plan_is_carried_out(tmp_path, terminal):
    tool = FakeTool(ActionKind.WRITE)
    script = [says("1. a.txt yaz"), calls(ToolCall("sahte_arac", {"yol": "a.txt"})), says("yazdım")]
    chat, _ = make(tmp_path, script, answers=["2"], tools=[tool], mode=Mode.PLAN)
    await chat.turn("a.txt yaz")
    assert tool.ran == ["a.txt"]
    assert chat.agent.permissions.mode is Mode.EDITS


async def test_declined_plan_changes_nothing(tmp_path, terminal):
    chat, _ = make(tmp_path, [says("1. a.txt yaz")], answers=["3"], mode=Mode.PLAN)
    await chat.turn("a.txt yaz")
    assert chat.agent.permissions.mode is Mode.PLAN


async def test_interrupt_stops_the_job_not_the_app(tmp_path, terminal):
    tool = FakeTool(hang=True)
    chat, out = make(tmp_path, [calls(ToolCall("sahte_arac", {"yol": "a"})), says("buradayım")], tools=[tool])
    turn = asyncio.create_task(chat.turn("uzun iş"))
    await asyncio.wait_for(tool.started.wait(), 5)
    turn.cancel()  # asyncio.run, Ctrl+C'yi ana göreve iptal olarak iletir
    await asyncio.wait_for(turn, 5)
    assert "Durduruldu" in out.getvalue()
    await chat.turn("orada mısın")
    assert "buradayım" in out.getvalue()


async def test_cloud_badge(tmp_path, terminal):
    chat, _ = make(tmp_path, [], cloud=True)
    assert any("BULUT" in text for _, text in chat._toolbar())
