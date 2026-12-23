"""Masaüstü araçları: izin sorusunda ne yazdığı, onaylanan pencere, set açma, ajanla birlikte çalışma."""

import pytest
from fake_desktop import World, element, window
from fakes import FakeApprover, FakeProvider, calls, says

from neurox.core.agent import Agent
from neurox.core.config import PermissionRules
from neurox.core.events import Answer, ToolFinished
from neurox.core.messages import ToolCall
from neurox.core.permissions import Mode, PermissionEngine
from neurox.core.undo import UndoStore
from neurox.desktop import session
from neurox.desktop.types import Role
from neurox.tools.base import ActionKind, ToolContext, ToolError, ToolRegistry
from neurox.tools.core_set import core_tools
from neurox.tools.desktop import OpenSetTool, desktop_set


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(session, "_POLL", 0.001)
    monkeypatch.setattr(session, "SETTLE_SECONDS", 0.02)


@pytest.fixture
def world():
    world = World(window(1, "Hesap Makinesi", "calc.exe"), window(2, "Adsız", "notepad.exe"))
    keys = [element(name, name) for name in ("Beş", "Artı", "Eşittir", "Temizle")]
    world.elements[1] = [
        element("ekran", "Görüntü 0", Role.TEXT),
        *keys,
        *(element(f"d{i}") for i in range(9)),
    ]
    world.elements[2] = [element("yazı", "Metin", Role.DOCUMENT), *(element(f"m{i}") for i in range(9))]

    def five():
        shown = world.current("ekran").name.removeprefix("Görüntü ")
        world.change("ekran", name=f"Görüntü {shown.lstrip('0')}5")

    world.on_press["Beş"] = five
    return world


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(tmp_path, UndoStore(tmp_path / "undo"), "test", can_stop=True)


def tools_of(world):
    return {tool.name: tool for tool in desktop_set(world.desktop()).tools}


def make(tmp_path, world, script, mode=Mode.BYPASS, approver=None, cloud=False, rules=None, local_only=()):
    provider = FakeProvider(script, cloud)
    engine = PermissionEngine(rules or PermissionRules(), tmp_path, mode, local_only)
    context = ToolContext(tmp_path, UndoStore(tmp_path / "undo"), "test", can_stop=True)
    registry = ToolRegistry([*core_tools(), OpenSetTool()])
    registry.add_set(desktop_set(world.desktop()))
    return Agent(provider, registry, engine, context, approver or FakeApprover()), provider


async def results(agent, text):
    return [e.result for e in [e async for e in agent.run(text)] if isinstance(e, ToolFinished)]


# --- izin sorusu


def act(tools, ctx, name, **args):
    tool = tools[name]
    return tool.describe(tool.args_model(**args), ctx)[0]


def test_actions_say_what_will_happen(world, ctx):
    tools = tools_of(world)
    assert act(tools, ctx, "pencereler").kind is ActionKind.SCREEN
    look = act(tools, ctx, "ekrani_oku", pencere="hesap")
    assert (look.kind, look.target) == (ActionKind.SCREEN, "calc.exe: Hesap Makinesi")
    desktop = tools["tikla"].desktop
    desktop.look(world.windows[1])
    click = act(tools, ctx, "tikla", no=2)
    assert (click.kind, click.target) == (ActionKind.INPUT, "calc.exe: düğme «Beş»")
    assert "Tıkla: «Beş»" in click.summary and "Hesap Makinesi" in click.summary
    typed = act(tools, ctx, "yaz", metin="5+5", enter=True)
    assert typed.detail == "5+5" and "Enter" in typed.summary and typed.target == "calc.exe: Hesap Makinesi"
    assert "ctrl+c" in act(tools, ctx, "tus", tuslar="Ctrl+C").summary


def test_input_needs_a_working_stop_key(world, ctx):
    tools = tools_of(world)
    tools["tikla"].desktop.look(world.windows[1])
    ctx.can_stop = False
    for name, args in [
        ("tikla", {"no": 2}),
        ("yaz", {"metin": "a"}),
        ("kaydir", {}),
        ("pencereler", {"one_getir": "ad"}),
    ]:
        with pytest.raises(ToolError, match="Acil durdurma"):
            act(tools, ctx, name, **args)
    act(tools, ctx, "ekrani_oku")  # okumak zararsız


async def test_work_is_done_in_the_approved_window(world, ctx):
    """Onaydan sonra öne gelen pencereye yazılmaz."""
    tools = tools_of(world)
    typing = tools["yaz"]
    args = typing.args_model(metin="gizli not")
    typing.desktop.pick("adsız")
    assert "notepad.exe" in typing.describe(args, ctx)[0].target
    world.add(window(9, "Sohbet", "discord.exe"), element("ileti", "Mesaj", Role.EDIT))
    await typing.run(args, ctx)
    assert ("öne", 2) in world.log and world.front == 2


async def test_browser_text_is_marked_untrusted(world, ctx):
    world.add(window(4, "Haberler - Edge", "msedge.exe"), *(element(f"s{i}") for i in range(12)))
    look = tools_of(world)["ekrani_oku"]
    for name, foreign in [("haberler", True), ("hesap", False)]:
        args = look.args_model(pencere=name)
        look.describe(args, ctx)
        result = await look.run(args, ctx)
        assert (result.untrusted, result.quoted) == (foreign, True)


# --- set


def test_set_is_opened_and_closed():
    registry = ToolRegistry([OpenSetTool()])
    registry.add_set(desktop_set(World().desktop()))
    assert registry.names() == ["arac_seti_ac"] and registry.set_of("tikla") == "masaustu"
    guide = registry.open_set("masaustu")
    assert all(name in guide for name in registry.names() if name != "arac_seti_ac")
    assert "tikla" in registry.names() and not registry.set_of("tikla")
    registry.close_sets()
    assert registry.names() == ["arac_seti_ac"]
    with pytest.raises(ToolError, match="masaustu"):
        registry.open_set("yok")


# --- ajanla


def call(name, **args):
    return calls(ToolCall(name, args))


async def test_calculator_from_start_to_end(tmp_path, world):
    script = [
        call("arac_seti_ac", set="masaustu"),
        call("ekrani_oku", pencere="hesap"),
        *[call("tikla", no=2) for _ in range(5)],
        says("Ekranda 55555 yazıyor."),
    ]
    agent, _ = make(tmp_path, world, script)
    done = await results(agent, "hesap makinesinde beş kere 5'e bas")
    assert not any(r.is_error for r in done) and "Görüntü 55555" in done[-1].text


async def test_useless_repeats_are_still_cut(tmp_path, world):
    script = [call("ekrani_oku", pencere="hesap"), *[call("tikla", no=3) for _ in range(4)], says("olmadı")]
    agent, _ = make(tmp_path, world, script)
    done = await results(agent, "artıya bas")
    assert "üst üste" in done[-1].text
    assert sum(step == ("bas", "Artı") for step in world.log) < 4


async def test_tool_remembered_from_an_old_chat_opens_its_set(tmp_path, world):
    agent, _ = make(tmp_path, world, [call("pencereler"), says("tamam")])
    done = await results(agent, "hangi pencereler açık")
    assert "«Hesap Makinesi» (calc.exe) (önde)" in done[0].text
    agent.reset()
    assert "pencereler" not in agent.tools.names()


async def test_normal_mode_asks_once_per_program(tmp_path, world):
    approver = FakeApprover(Answer.SESSION)
    script = [call("ekrani_oku", pencere="hesap"), call("tikla", no=2), call("tikla", no=3), says("tamam")]
    agent, _ = make(tmp_path, world, script, Mode.NORMAL, approver)
    await results(agent, "5'e ve artıya bas")
    assert [step[1] for step in world.log] == ["Beş", "Artı"]
    assert len(approver.requests) == 1
    assert [str(rule) for rule in approver.requests[0].rules] == ["Kontrol(calc.exe: *)"]


async def test_payment_button_is_asked_even_when_permissions_are_skipped(tmp_path, world):
    world.elements[1].append(element("öde", "Satın al"))
    approver = FakeApprover(Answer.DENY)
    script = [call("ekrani_oku", pencere="hesap", ara="satın"), call("tikla", no=15), says("tamam")]
    agent, _ = make(tmp_path, world, script, Mode.BYPASS, approver)
    await results(agent, "satın al düğmesine bas")
    assert len(approver.requests) == 1 and "para" in approver.requests[0].reason
    assert not world.log


async def test_plan_mode_reads_but_does_not_press(tmp_path, world):
    script = [call("ekrani_oku", pencere="hesap"), call("tikla", no=2), says("plan")]
    agent, _ = make(tmp_path, world, script, Mode.PLAN)
    done = await results(agent, "5'e bas")
    assert not done[0].is_error and done[1].is_error and not world.log


async def test_picture_question_gives_a_number(tmp_path, world):
    script = [
        call("ekran_goruntusu", pencere="adsız", bul="mavi düğme"),
        says('```json\n{"bbox_2d": [100, 200, 300, 400]}\n```'),
        call("ekran_goruntusu", pencere="adsız", bul="yok"),
        says('{"bbox_2d": null}'),
        says("tamam"),
    ]
    agent, _ = make(tmp_path, world, script)
    done = await results(agent, "mavi düğmeyi bul")
    assert "Bulundu" in done[0].text and "bulunamadı" in done[1].text and done[1].is_error
