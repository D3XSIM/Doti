import asyncio
import io
import signal
import threading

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
from neurox.engine.catalog import LOCAL_MODELS
from neurox.providers.base import ErrorKind, ProviderError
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


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 (çıktıya yazılmasını bekliyor, olay yok)
            await asyncio.sleep(0.01)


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


async def test_ctrl_c_stops_the_job_not_the_app(tmp_path, terminal):
    tool = FakeTool(hang=True)
    call = calls(ToolCall("sahte_arac", {"yol": "a"}))
    chat, out = make(tmp_path, [call, call, call, says("buradayım")], tools=[tool])
    running = asyncio.create_task(chat.run())
    for round_ in range(1, 4):  # asyncio.run'ın kendi yakalayıcısı ikinci basışta uygulamayı kapatırdı
        tool.started.clear()
        terminal.send_text("uzun iş\r")
        await asyncio.wait_for(tool.started.wait(), 5)
        signal.raise_signal(signal.SIGINT)
        await until(lambda n=round_: out.getvalue().count("Durduruldu") == n)
    terminal.send_text("orada mısın\r/çık\r")
    await asyncio.wait_for(running, 5)
    assert "buradayım" in out.getvalue()


async def test_ctrl_c_pressed_twice_quickly(tmp_path, terminal):
    tool = FakeTool(hang=True)
    chat, out = make(tmp_path, [calls(ToolCall("sahte_arac", {"yol": "a"})), says("tamamdır")], tools=[tool])
    running = asyncio.create_task(chat.run())
    terminal.send_text("uzun iş\r")
    await asyncio.wait_for(tool.started.wait(), 5)
    signal.raise_signal(signal.SIGINT)
    signal.raise_signal(signal.SIGINT)
    await until(lambda: "Durduruldu" in out.getvalue())
    signal.raise_signal(signal.SIGINT)  # boştayken basılan da kapatmaz
    terminal.send_text("devam\r/çık\r")
    await asyncio.wait_for(running, 5)
    assert "tamamdır" in out.getvalue()


async def test_ctrl_c_at_a_question_cancels_only_the_job(tmp_path, terminal):
    chat, out = make(tmp_path, [says("buradayım")])

    async def ask(_question):
        raise KeyboardInterrupt

    chat.view.ask = ask
    terminal.send_text("/mod atla\rorada mısın\r/çık\r")
    await asyncio.wait_for(chat.run(), 10)
    assert chat.agent.permissions.mode is Mode.NORMAL
    assert "Vazgeçildi" in out.getvalue() and "buradayım" in out.getvalue()


async def test_signal_handler_is_restored(tmp_path, terminal):
    before = signal.getsignal(signal.SIGINT)
    chat, _ = make(tmp_path, [])
    terminal.send_text("/çık\r")
    await asyncio.wait_for(chat.run(), 10)
    assert signal.getsignal(signal.SIGINT) is before


async def test_unexpected_errors_do_not_close_the_chat(tmp_path, terminal):
    chat, out = make(tmp_path, [RuntimeError("patladı"), says("buradayım")])

    def locked(_session):
        raise PermissionError(13, "dosya kilitli")

    chat.agent.context.undo.undo_last = locked
    terminal.send_text("selam\r/geri-al\rorada mısın\r/çık\r")
    await asyncio.wait_for(chat.run(), 10)
    text = out.getvalue()
    assert "patladı" in text and "dosya kilitli" in text and "buradayım" in text


async def test_stopping_an_undo_tells_what_really_happened(tmp_path, terminal):
    chat, out = make(tmp_path, [])
    started, release = threading.Event(), threading.Event()

    def slow(_session):
        started.set()
        release.wait(5)
        return "Eski içerik geri geldi: a.txt"

    chat.agent.context.undo.undo_last = slow
    terminal.send_text("/geri-al\r")
    running = asyncio.create_task(chat.run())
    await until(started.is_set)
    chat._job.cancel()
    await asyncio.sleep(0.05)
    release.set()
    await until(lambda: "geri geldi" in out.getvalue())
    terminal.send_text("/çık\r")
    await asyncio.wait_for(running, 10)
    assert "Vazgeçildi" not in out.getvalue()


class FakeBackend:
    def __init__(self, *providers):
        self.providers = list(providers)
        self.opened = []

    async def open(self, provider_id, model=""):
        self.opened.append((provider_id, model))
        provider = self.providers.pop(0)
        provider.closed = False

        async def close():
            provider.closed = True

        provider.close = close
        return provider


async def test_local_models_are_listed_before_loading_one(tmp_path, terminal):
    chat, _ = make(tmp_path, [], answers=["2"])
    chat.backend = FakeBackend(FakeProvider([]))
    await chat._run_command("model", "yerel")
    assert chat.backend.opened == [("yerel", list(LOCAL_MODELS)[1])]


async def test_failed_model_switch_keeps_the_old_one(tmp_path, terminal):
    chat, out = make(tmp_path, [says("buradayım")], answers=["2"])
    old = chat.agent.provider
    new = FakeProvider([], cloud=True)

    async def broken():
        raise ProviderError(ErrorKind.NETWORK, "bağlantı yok")

    new.list_models = broken
    chat.backend = FakeBackend(new)
    await chat._run_command("model", "")
    assert new.closed and chat.agent.provider is old
    assert "bağlantı yok" in out.getvalue()
    assert chat.settings.provider == "yerel"


async def test_private_chat_does_not_leave_an_open_cloud_client(tmp_path, terminal):
    chat, _ = make(tmp_path, [])
    chat.agent.permissions.touched_local_only = True
    new = FakeProvider([], cloud=True)
    chat.backend = FakeBackend(new)
    await chat._run_command("model", "openai m")
    assert new.closed and not chat.agent.provider.is_cloud


async def test_cloud_badge(tmp_path, terminal):
    chat, _ = make(tmp_path, [], cloud=True)
    assert any("BULUT" in text for _, text in chat._toolbar())
