"""Köprü: sayfadan gelen gerçek JSON ile ajanın yaptığı iş arasındaki her şey. Pencere sahtedir."""

import _winapi
import asyncio
import contextlib
import json
from datetime import datetime

import pytest
from fakes import FakeProvider, FakeTool, calls, says

from doti.app import backend as backend_module
from doti.app import manage
from doti.core.config import Settings
from doti.core.instructions import FILE_NAME
from doti.core.messages import Message, ToolCall
from doti.core.permissions import Mode
from doti.core.prompt import PLAN_NOTE
from doti.core.store import Job, Store
from doti.engine.download import Progress
from doti.gui import bridge as bridge_module
from doti.gui import front
from doti.gui.bridge import Bridge
from doti.gui.protocol import MAX_TEXT
from doti.providers import keys
from doti.providers.base import Completed, TextDelta
from doti.tools import core_set
from doti.tools.base import Action, ActionKind, ToolRegistry


class FakeWindow:
    stop_key = "Ctrl+Alt+Esc"
    show_key = "Ctrl+Alt+N"

    def __init__(self):
        self.events, self.notified, self.picked = [], [], None

    def post(self, text):
        self.events += json.loads(text)

    def notify(self, title, text):
        self.notified.append((title, text))

    def pick_folder(self, start):
        return self.picked


class Page:
    """Sayfanın yerine geçer: istek yollar, gelen olayları bekler."""

    def __init__(self, bridge, window):
        self.bridge, self.window, self.seen = bridge, window, 0

    def send(self, type_, **fields):
        self.bridge.receive(json.dumps({"type": type_, **fields}))

    async def wait(self, type_, **expected):
        """Son bakıştan sonra gelen ilk uygun olay."""
        for _ in range(400):
            for index in range(self.seen, len(self.window.events)):
                event = self.window.events[index]
                if event["type"] == type_ and all(event.get(k) == v for k, v in expected.items()):
                    self.seen = index + 1
                    return event
            await asyncio.sleep(0.005)
        raise AssertionError(
            f"{type_} {expected} gelmedi: {[e['type'] for e in self.window.events[self.seen :]]}"
        )

    async def idle(self):
        return await self.wait("state", busy="")

    async def ask(self, text):
        """İsteği yollar, tur bitip iş boşa çıkana kadar bekler; bitiş olayını döndürür."""
        self.send("send", text=text)
        end = await self.wait("turn_end")
        await self.idle()
        return end

    def all(self, type_):
        return [event for event in self.window.events if event["type"] == type_]

    @property
    def agent(self):
        return self.bridge._session.agent


@pytest.fixture
def models(monkeypatch):
    """Açılan sağlayıcılar: ``models.script`` sıradaki modelin cevapları."""

    class Models:
        script, tools, opened, cloud, error = [], [], [], False, None

    found = Models()
    found.script, found.tools, found.opened = [], [], []

    async def open_model(self, provider_id, model="", *, interactive=True):
        if found.error:
            raise found.error
        provider = FakeProvider(found.script, found.cloud)
        provider.id, provider.model = provider_id, model or "sahte"
        provider.script = found.script
        found.opened.append(provider)
        return provider

    monkeypatch.setattr(backend_module.Backend, "open", open_model)
    monkeypatch.setattr(core_set, "default_registry", lambda *_a: ToolRegistry(list(found.tools)))
    return found


@pytest.fixture
def stored_keys(monkeypatch):
    saved = {}
    monkeypatch.setattr(keys, "set_key", saved.__setitem__)
    monkeypatch.setattr(keys, "get_key", saved.get)
    monkeypatch.setattr(keys, "has_key", saved.__contains__)
    monkeypatch.setattr(keys, "delete_key", lambda name: saved.pop(name, None) is not None)
    return saved


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "is").mkdir()
    return tmp_path / "is"


@pytest.fixture
async def page(models, stored_keys, folder):
    async with opened(folder) as found:
        yield found


@contextlib.asynccontextmanager
async def opened(folder, ready=True):
    window = FakeWindow()
    bridge = Bridge(Settings.load(), folder, window)
    running = asyncio.create_task(bridge.run())
    page = Page(bridge, window)
    async with asyncio.timeout(5):
        while not bridge.started.is_set():
            assert not running.done(), running.exception()
            await asyncio.sleep(0.005)
    try:
        if ready:
            page.send("ready")
            await page.idle()
            page.seen = len(window.events)
        yield page
    finally:
        bridge.quit()
        await asyncio.wait_for(running, 5)


# --- sohbet ---------------------------------------------------------------------------------


async def test_a_message_becomes_an_answer(page, models):
    models.script += [says("selam <b>sana</b>")]
    end = await page.ask("merhaba")
    assert [e["text"] for e in page.all("said")] == ["merhaba"]
    assert "".join(e["text"] for e in page.all("text")) == "selam <b>sana</b>"
    assert end == {"type": "turn_end", "note": "", "plan": False}
    assert page.all("state")[-1]["tokens"] == 15
    assert page.all("lists")[-1]["chats"][0]["title"] == "merhaba"
    assert page.window.notified == [("Doti", "İş bitti.")]


async def test_streamed_pieces_are_joined_before_they_are_sent(page, models):
    class Talkative(FakeProvider):
        async def stream(self, messages, tools, options):
            for _ in range(500):
                yield TextDelta("a")
            yield Completed(Message("assistant", "a" * 500), "end")

    page.agent.provider = Talkative([])
    await page.ask("yaz")
    pieces = page.all("text")
    assert "".join(e["text"] for e in pieces) == "a" * 500
    assert len(pieces) < 20


async def test_nothing_else_starts_while_a_turn_is_running(page, models):
    slow = FakeTool(hang=True)
    page.agent.tools.add(slow)
    models.script += [calls(ToolCall("sahte_arac", {"yol": "a"}, "1"))]
    page.send("send", text="a dosyasını oku")
    await page.wait("tool_start", id="1")
    chat = page.agent
    for command in ({"type_": "new_chat"}, {"type_": "send", "text": "b"}, {"type_": "undo"}):
        page.send(**command)
        await page.wait("note", level="uyarı")
    assert page.agent is chat and len(page.all("said")) == 1
    page.send("add_note", text="kahveyi sade içer")  # sohbete dokunmayan iş ise beklemez
    assert (await page.wait("lists"))["notes"][0]["text"] == "kahveyi sade içer"
    page.send("stop")
    assert (await page.wait("turn_end"))["note"] == "Durduruldu."
    await page.idle()


async def test_stop_before_the_first_step_does_not_lock_the_window(page, models):
    page.send("send", text="ilk")
    page.send("stop")  # iş daha başlamadan iptal edilir
    assert (await page.wait("note"))["text"] == "Vazgeçildi."
    await page.idle()
    models.script += [says("buradayım")]
    assert (await page.ask("orada mısın"))["note"] == ""


async def test_the_page_can_be_rebuilt_in_the_middle_of_a_turn(page, models):
    page.agent.tools.add(FakeTool(ActionKind.WRITE))
    models.script += [calls(ToolCall("sahte_arac", {"yol": "a.txt"}, "1")), says("yazdım")]
    page.send("send", text="a.txt yaz")
    asked = await page.wait("approval")
    page.send("ready")
    again = await page.wait("approval")
    assert again == asked
    history = page.all("history")[-1]["items"]
    assert [(i["kind"], i["text"]) for i in history] == [("user", "a.txt yaz")]
    page.send("approve", id=asked["id"], answer="once")
    await page.wait("turn_end")


async def test_without_a_model_the_window_still_works(models, stored_keys, folder):
    models.error = backend_module.BackendError("Yerel model kurulu değil.", "Kurmak için `doti kur`")
    async with opened(folder) as page:
        note = page.all("note")[-1]
        assert note["text"] == "Yerel model kurulu değil." and note["level"] == "hata"
        assert page.all("state")[-1]["provider"] == "yok"
        page.send("send", text="merhaba")
        assert "model seç" in (await page.wait("note", level="hata", text="Önce bir model seç."))["text"]
        assert not page.all("said")
        models.error = None
        page.send("use_model", provider="claude", model="yeni")
        await page.wait("state", provider="claude", model="yeni", busy="")
    assert Settings.load().provider == "claude"


async def test_desktop_control_needs_a_working_stop_key(models, stored_keys, folder, monkeypatch):
    monkeypatch.setattr(FakeWindow, "stop_key", "")  # pencere açılana kadar bilinmez
    async with opened(folder, ready=False) as page:
        assert not page.agent.context.can_stop
        page.window.stop_key = "Ctrl+Alt+Esc"
        page.send("ready")
        await page.idle()
        assert page.agent.context.can_stop
    async with opened(folder) as page:
        assert not page.agent.context.can_stop


async def test_opening_the_model_can_be_stopped(monkeypatch, models, stored_keys, folder):
    async def slow(self, provider_id, model="", *, interactive=True):
        await asyncio.sleep(60)

    monkeypatch.setattr(backend_module.Backend, "open", slow)
    async with opened(folder, ready=False) as page:
        page.send("ready")
        await page.wait("state", busy="Model açılıyor")
        page.send("stop")
        await page.wait("state", busy="", provider="yok")


# --- izin -----------------------------------------------------------------------------------


async def ask_to_write(page, models, name="a.txt", **behaviour):
    if not page.agent.tools.get("sahte_arac"):
        page.agent.tools.add(FakeTool(ActionKind.WRITE, **behaviour))
    models.script += [calls(ToolCall("sahte_arac", {"yol": name}, "1")), says("tamam")]
    page.send("send", text=f"{name} dosyasını yaz")
    return await page.wait("approval")


async def test_the_question_shows_everything_and_waits_for_its_own_answer(page, models, folder):
    asked = await ask_to_write(page, models, summary="yaz\x1b[2J\u202e")
    [card] = asked["cards"]
    assert card["kinds"] == ["Yaz"] and card["targets"] == [str(folder / "a.txt")]
    assert card["summary"] == "yaz\\x1b[2J\\u202e"  # gizli karakter görünür yazılır
    assert asked["rules"]
    assert page.window.notified[-1][0] == "Doti izin istiyor"
    tool = page.agent.tools.get("sahte_arac")
    page.send("reply", id=asked["id"], yes=True)  # evet/hayır cevabı izin sayılmaz
    page.send("approve", id=asked["id"] + 1, answer="once")  # başka sorunun cevabı
    page.send("approve", id=asked["id"], answer="evet")
    await page.wait("note", level="hata")
    assert not tool.ran
    page.send("approve", id=asked["id"], answer="once")
    await page.wait("closed", id=asked["id"])
    await page.wait("tool_end", outcome="ok")
    await page.idle()
    assert tool.ran == ["a.txt"]


def test_a_command_is_shown_with_its_folder():
    summary = r"Komut çalıştır (klasör: C:\Ev)"
    command = Action(ActionKind.COMMAND, "git\x1b[2J status", summary, "git status")
    read = Action(ActionKind.READ, r"C:\Ev\a.txt", r"Dosyayı oku: C:\Ev\a.txt")
    assert front._lines([command, command, read]) == [summary, "git status", read.summary]


async def test_deny_carries_the_reason_to_the_model(page, models):
    asked = await ask_to_write(page, models)
    page.send("approve", id=asked["id"], answer="deny", note="başka ada yaz")
    await page.wait("tool_end", outcome="denied")
    await page.idle()
    assert not page.agent.tools.get("sahte_arac").ran
    assert "başka ada yaz" in page.agent.history[-2].text


async def test_always_is_remembered_and_listed(page, models):
    asked = await ask_to_write(page, models)
    page.send("approve", id=asked["id"], answer="always")
    lists = await page.wait("lists")
    assert lists["allow"] == asked["rules"] == Settings.load().permissions.allow


async def test_lasting_permission_is_refused_when_it_was_not_offered(page, models):
    asked = page.bridge._front
    from doti.core.events import Answer, ApprovalRequest

    request = ApprovalRequest(ToolCall("x", {}, "1"), [], "", [])
    waiting = asyncio.create_task(asked.approve(request))
    number = (await page.wait("approval"))["id"]
    page.send("approve", id=number, answer="always")
    page.send("approve", id=number, answer="session")
    await asyncio.sleep(0.05)
    assert not waiting.done()
    page.send("approve", id=number, answer="once")
    assert (await waiting).answer is Answer.ONCE


async def test_stopping_closes_the_question_and_nothing_runs(page, models):
    asked = await ask_to_write(page, models)
    page.bridge.stop()  # acil durdurma kısayolu da buraya gelir
    await page.wait("closed", id=asked["id"])
    await page.wait("turn_end", note="Durduruldu.")
    await page.idle()
    page.send("approve", id=asked["id"], answer="once")
    await asyncio.sleep(0.05)
    assert not page.agent.tools.get("sahte_arac").ran


# --- modlar ---------------------------------------------------------------------------------


async def test_bypass_is_confirmed_once(page):
    page.send("set_mode", mode="atla")
    asked = await page.wait("question")
    assert "sorulmadan" in asked["about"]
    page.send("reply", id=asked["id"], yes=False)
    await page.wait("state", mode="normal")
    page.send("set_mode", mode="atla")
    page.send("reply", id=(await page.wait("question"))["id"], yes=True)
    await page.wait("state", mode="atla")
    page.send("set_mode", mode="plan")
    await page.wait("state", mode="plan")
    page.send("set_mode", mode="atla")
    await page.wait("state", mode="atla")
    assert len(page.all("question")) == 2


async def test_a_finished_plan_is_offered_and_then_applied(page, models):
    models.script += [says("1. şunu yap"), says("yaptım")]
    page.send("set_mode", mode="plan")
    assert (await page.ask("masaüstünü düzenle"))["plan"]
    page.send("run_plan", mode="düzenleme")
    assert not (await page.wait("turn_end"))["plan"]
    await page.idle()
    assert page.agent.permissions.mode is Mode.EDITS
    page.send("run_plan", mode="düzenleme")  # bekleyen plan kalmadı
    page.send("ready")
    items = (await page.wait("history"))["items"]
    assert [i["text"] for i in items if i["kind"] == "user"] == [
        "masaüstünü düzenle",
        "Planı onaylıyorum, uygula.",
    ]
    assert PLAN_NOTE in page.agent.history[0].text  # nota sayfada yer yok ama modele gitti


async def test_a_waiting_plan_survives_the_thinking_switch_and_a_new_page(page, models):
    models.script += [says("1. şunu yap"), says("yaptım")]
    page.send("set_mode", mode="plan")
    await page.ask("masaüstünü düzenle")
    page.send("set_thinking", on=False)
    await page.wait("state", thinking=False)
    page.send("ready")
    assert (await page.wait("turn_end"))["plan"]
    page.send("run_plan", mode="normal")
    assert not (await page.wait("turn_end"))["plan"]
    assert page.agent.permissions.mode is Mode.NORMAL


# --- sohbetler, klasör, listeler -------------------------------------------------------------


async def test_chats_can_be_opened_and_deleted(page, models):
    models.script += [says("bir"), says("iki")]
    await page.ask("ilk")
    first = page.all("state")[-1]["chat"]
    page.send("new_chat")
    assert (await page.wait("history"))["items"] == []
    await page.idle()
    await page.ask("ikinci")
    page.send("open_chat", id=first)
    items = (await page.wait("history"))["items"]
    assert [i["text"] for i in items] == ["ilk", "bir"]
    assert (await page.idle())["chat"] == first
    page.send("delete_chat", id=first)  # açık olan silinince yerine yenisi açılır
    assert (await page.wait("history"))["items"] == []
    assert [c["title"] for c in (await page.wait("lists"))["chats"]] == ["ikinci"]
    page.send("delete_chat")
    asked = await page.wait("question")
    assert Store().chats()
    page.send("reply", id=asked["id"], yes=True)
    await page.idle()
    assert not Store().chats()


async def test_a_new_folder_starts_clean_but_keeps_the_model_and_the_spending(page, models, tmp_path):
    models.script += [says("bir")]
    await page.ask("ilk")
    page.send("set_mode", mode="düzenleme")
    await page.wait("state", mode="düzenleme")
    page.window.picked = tmp_path / "yeni"
    page.window.picked.mkdir()
    page.send("pick_folder")
    state = await page.wait("state", folder=str(page.window.picked), busy="")
    assert (state["mode"], state["model"], state["tokens"]) == ("normal", "sahte", 15)
    assert page.agent._cloud_tokens == 0 and page.agent.context.can_stop
    assert not page.agent.history and len(models.opened) == 1
    assert Settings.load().window_folder == str(page.window.picked)


async def test_folder_rules_hold_when_the_folder_is_picked_through_a_link(page, tmp_path):
    real, link = tmp_path / "gerçek", tmp_path / "bağlantı"
    real.mkdir()
    _winapi.CreateJunction(str(real), str(link))
    page.window.picked = link
    page.send("pick_folder")
    await page.wait("state", folder=str(real.resolve()), busy="")
    assert page.agent.context.cwd == real.resolve()


async def test_project_instructions_are_shown_before_they_are_used(models, stored_keys, folder):
    (folder / FILE_NAME).write_text("hep kısa yaz\u202e", encoding="utf-8")
    async with opened(folder, ready=False) as page:
        page.send("ready")
        asked = await page.wait("question")
        assert asked["body"] == "hep kısa yaz\\u202e" and FILE_NAME in asked["about"]
        page.send("reply", id=asked["id"], yes=True)
        await page.wait("state", provider="yerel", busy="")
        assert "hep kısa yaz" in page.agent._system.text
    async with opened(folder) as page:
        assert not page.all("question") and "hep kısa yaz" in page.agent._system.text


async def test_unseen_jobs_are_told_once(models, stored_keys, folder):
    job = Job("su iç", folder, "normal", "yerel", "", datetime(2026, 1, 1, 9), "her gün")
    store = Store()
    store.finish_job(store.add_job(job), "bitti")
    async with opened(folder) as page:
        assert "su iç" in (await page.wait("note"))["text"]
        assert len(page.all("lists")[-1]["jobs"]) == 1
    async with opened(folder) as page:
        assert not page.all("note")


@pytest.mark.parametrize("way", ["new_chat", "pick_folder"])
async def test_a_new_server_reaches_the_next_chat(page, tmp_path, way):
    page.window.picked = tmp_path
    page.send("add_server", name="notlar", target="python", args=["-m", "sunucu"])
    lists = await page.wait("lists")
    assert lists["servers"] == [{"name": "notlar", "where": "python", "is_open": False}]
    before = page.agent
    page.send(way)
    await page.idle()
    assert page.agent is not before
    assert [c.name for c in page.bridge._app.servers.connections()] == ["notlar"]
    await page.wait("lists")
    page.send("delete_server", name="notlar")
    assert not (await page.wait("lists"))["servers"]
    page.send("add_server", name="tarayici", target="python")
    assert "kendi araç seti" in (await page.wait("note", level="hata"))["text"]


# --- anahtar, adres, bağlantı ----------------------------------------------------------------


async def test_a_key_goes_only_to_the_key_store(page, stored_keys, folder, doti_home, capfd):
    secret = "sk-gizli-1234567890"
    page.send("set_key", name="openai", key=f" {secret} ")
    lists = await page.wait("lists")
    assert stored_keys == {"openai": secret}
    assert next(k for k in lists["keys"] if k["name"] == "openai")["exists"]
    page.send("set_key", name="bilinmeyen", key=secret)
    page.send("set_key", name="openai", key=secret, fazla=1)
    for _ in range(2):
        await page.wait("note", level="hata")
    assert secret not in json.dumps(page.window.events)
    written = b"".join(f.read_bytes() for f in doti_home.rglob("*") if f.is_file())
    assert secret.encode() not in written
    assert secret not in "".join(capfd.readouterr())


async def test_open_model_uses_the_new_key(page, models, stored_keys):
    page.send("use_model", provider="openai", model="m1")
    await page.wait("state", provider="openai", busy="")
    page.send("set_key", name="gemini", key="başka")
    await page.wait("lists")
    assert len(models.opened) == 2  # ilki açılıştaki yerel model
    asked = await ask_to_write(page, models)
    page.send("set_key", name="openai", key="yeni")
    await page.wait("lists")
    assert len(models.opened) == 2  # çalışan iş bölünmez
    page.send("approve", id=asked["id"], answer="once")
    await page.wait("turn_end")
    await page.wait("note", text="Model: m1")
    await page.wait("state", provider="openai", model="m1", busy="")
    assert len(models.opened) == 3
    models.error = backend_module.BackendError("anahtar yok")
    page.send("delete_key", name="openai")
    await page.wait("note", text="anahtar yok")
    await page.wait("state", provider="yok", busy="")  # silinen anahtarla sürmez


async def test_a_servers_new_key_reaches_the_next_chat(page):
    page.send("add_server", name="notlar", target="python")
    page.send("new_chat")
    await page.idle()
    before = page.bridge._app.servers
    page.send("set_key", name="mcp:notlar", key="yeni")
    page.send("new_chat")
    await page.idle()
    assert page.bridge._app.servers is not before


async def test_address_changed_in_a_terminal_is_noticed(page, stored_keys):
    manage.set_address(Settings.load(), "https://bir.test/v1", "a")
    stored_keys["uyumlu"] = "birin anahtarı"
    page.send("set_address", url="https://iki.test/v1", model="b")
    assert "silindi" in (await page.wait("note", level="bilgi"))["text"]
    assert not stored_keys
    manage.set_address(Settings.load(), "https://üç.test/v1", "c")
    page.send("set_thinking", on=False)  # başka bir ayarı kaydetmek adresi geri çevirmez
    await page.wait("state", thinking=False)
    assert Settings.load().compat_base_url == "https://üç.test/v1"


async def test_broken_address_neither_is_saved_nor_blocks_the_right_one(page, stored_keys):
    for wrong in ("http://[SUNUCU-IP]:1234/v1", "http://localhost：1234/v1", "ftp://a.test"):
        page.send("set_address", url=wrong, model="a")
        assert "geçersiz" in (await page.wait("note", level="hata"))["text"]
        assert not Settings.load().compat_base_url
    old = Settings.load()  # önceki sürüm kaydetmiş olabilir
    old.compat_base_url = "http://[SUNUCU-IP]:1234/v1"
    old.save()
    stored_keys["uyumlu"] = "eski"
    page.send("set_address", url="http://127.0.0.1:1234/v1", model="a")
    await page.wait("lists", address="http://127.0.0.1:1234/v1")
    assert not stored_keys and Settings.load().compat_base_url == "http://127.0.0.1:1234/v1"


async def test_unexpected_errors_do_not_repeat_the_message(page, monkeypatch):
    def broken(name, key):
        raise RuntimeError(key)

    monkeypatch.setattr(keys, "set_key", broken)
    page.send("set_key", name="openai", key="sk-gizli-1234567890")
    note = await page.wait("note", level="hata")
    assert "gizli" not in note["text"]


async def test_changing_the_address_forgets_the_old_servers_key(page, stored_keys):
    page.send("set_address", url="http://127.0.0.1:1234/v1", model="a")
    await page.wait("lists", address="http://127.0.0.1:1234/v1", address_model="a")
    stored_keys["uyumlu"] = "eski"
    page.send("set_address", url="https://baska.test/v1", model="b")
    assert "silindi" in (await page.wait("note", level="bilgi"))["text"]
    assert not stored_keys and manage.KEY_NAMES


@pytest.mark.parametrize(
    ("url", "opens"),
    [
        ("https://example.com/a?b=c", True),
        ("http://example.com", True),
        ("file:///C:/Windows/System32/calc.exe", False),
        ("javascript:alert(1)", False),
        ("ms-settings:privacy", False),
        ("C:\\Windows\\System32\\calc.exe", False),
        ("https://", False),
        ("https://google.com@kotu.test/", False),
        ("", False),
    ],
)
async def test_only_web_pages_are_opened(page, monkeypatch, url, opens):
    went, opened_one, loop = [], asyncio.Event(), asyncio.get_running_loop()

    def browse(address):
        went.append(address)
        loop.call_soon_threadsafe(opened_one.set)

    monkeypatch.setattr(bridge_module.webbrowser, "open", browse)
    page.send("open_link", url=url)
    if opens:
        await asyncio.wait_for(opened_one.wait(), 5)
    else:
        await page.wait("note", level="hata")
    assert len(went) == opens


async def test_a_lookalike_address_is_asked_first(page, monkeypatch):
    went = []
    monkeypatch.setattr(bridge_module.webbrowser, "open", went.append)
    page.send("open_link", url="https://аpple.com/")  # ilk harf Kiril
    asked = await page.wait("question")
    assert "xn--" in asked["text"]
    page.send("reply", id=asked["id"], yes=False)
    await page.wait("closed")
    assert not went


# --- sayfa ----------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["", "{", "[]", '{"type":"yok"}', '{"type":"approve","id":1}', "null"])
async def test_nonsense_from_the_page_is_refused(page, text):
    page.bridge.receive(text)
    await page.wait("note", level="hata", text="Sayfadan anlaşılmayan bir istek geldi.")


async def test_too_long_a_message_is_refused(page):
    page.send("send", text="a" * (MAX_TEXT + 1))
    await page.wait("note", level="hata")
    assert not page.all("said")


async def test_download_progress_comes_from_any_thread(page):
    front = page.bridge._front
    with front.progress() as report:
        await asyncio.to_thread(
            lambda: [report(Progress("model", "indiriliyor", i, 100)) for i in range(101)]
        )
    await page.wait("progress_end")
    shown = page.all("progress")
    assert shown[-1]["done"] == 100 and len(shown) < 20


async def test_closing_in_the_middle_of_a_turn_saves_the_chat(models, stored_keys, folder):
    models.script += [calls(ToolCall("sahte_arac", {"yol": "a"}, "1"))]
    models.tools = [FakeTool(hang=True)]
    async with opened(folder) as page:
        page.send("send", text="oku")
        await page.wait("tool_start")
    assert [c.title for c in Store().chats(folder)] == ["oku"]
