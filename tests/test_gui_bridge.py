"""Köprü: sayfadan gelen gerçek JSON ile ajanın yaptığı iş arasındaki her şey. Pencere sahtedir."""

import _winapi
import asyncio
import contextlib
import json
import sys
import threading
from datetime import datetime

import pytest
from fakes import FakeProvider, FakeTool, calls, says

from doti import __version__
from doti.app import backend as backend_module
from doti.app import manage, update
from doti.app.update import Release
from doti.core import language
from doti.core.config import Settings, updates_dir
from doti.core.instructions import FILE_NAME
from doti.core.messages import Message, ToolCall
from doti.core.permissions import Mode
from doti.core.prompt import PLAN_NOTE
from doti.core.store import MAX_NOTES, Job, Store
from doti.engine import setup
from doti.engine.catalog import LOCAL_MODELS, EngineError, RemoteFile
from doti.engine.download import Phase, Progress
from doti.gui import bridge as bridge_module
from doti.gui import front
from doti.gui import voice as voice_module
from doti.gui.bridge import Bridge
from doti.gui.protocol import MAX_TEXT
from doti.providers import keys
from doti.providers.base import Completed, TextDelta
from doti.tools import core_set
from doti.tools.base import Action, ActionKind, ToolRegistry
from doti.tools.memory import MemoryTool
from doti.voice.microphone import MicrophoneError


class FakeWindow:
    stop_key = "Ctrl+Alt+Esc"
    show_key = "Ctrl+Alt+N"

    def __init__(self):
        self.events, self.notified, self.picked = [], [], None
        self.themes, self.left = [], 0

    def post(self, text):
        self.events += json.loads(text)

    def notify(self, title, text):
        self.notified.append((title, text))

    def pick_folder(self, start):
        return self.picked

    def translate(self):
        self.translated = language.current()

    def set_theme(self, theme):
        self.themes.append(theme)

    def leave(self):
        self.left += 1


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

    async def wait_for_note(self, words):
        for _ in range(400):
            if any(words in note["text"] for note in self.all("note")):
                return
            await asyncio.sleep(0.005)
        raise AssertionError(f"{words!r} yazılmadı: {self.all('note')}")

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


async def test_model_panel_offers_only_what_can_be_used(page, monkeypatch, stored_keys):
    nine, four = LOCAL_MODELS.values()
    page.send("set_key", name="gemini", key="k")
    lists = await page.wait("lists")
    assert [(m["provider"], m["id"]) for m in lists["models"]] == [("gemini", "")]
    assert [m["id"] for m in lists["downloads"]] == [nine.id, four.id]
    assert lists["downloads"][0]["about"].endswith("6,1 GB")

    monkeypatch.setattr(setup, "installed_models", lambda: [nine])
    page.send("use_model", provider="yerel", model=nine.id)
    await page.idle()
    lists = await page.wait("lists")
    assert [(m["provider"], m["id"], m["about"]) for m in lists["models"]] == [
        ("yerel", nine.id, "6,1 GB"),
        ("gemini", "", ""),
    ]
    assert [m["id"] for m in lists["downloads"]] == [four.id]


async def test_panel_sees_what_changed_outside_the_window(page, monkeypatch):
    saved = Settings.load()  # terminaldeki Doti
    saved.compat_base_url, saved.models["uyumlu"] = "http://127.0.0.1:1234/v1", "kendi"
    saved.save()
    monkeypatch.setattr(setup, "installed_models", lambda: [LOCAL_MODELS["qwen3.5-4b"]])
    page.send("refresh_lists")
    lists = await page.wait("lists")
    assert [(m["provider"], m["about"]) for m in lists["models"]][1:] == [("uyumlu", "kendi")]
    assert lists["models"][0]["id"] == "qwen3.5-4b"
    assert (lists["address"], lists["address_model"]) == ("http://127.0.0.1:1234/v1", "kendi")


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


KEPT = {"number": 1, "text": "Kedisinin adı Pamuk.", "about": "Doti not aldı, az önce"}
NOTED = [says("NOT: Kedisinin adı Pamuk."), says("hayvan")]


async def test_a_note_is_taken_after_the_answer_and_shown(page, models):
    models.script += [says("ne güzel"), *NOTED]
    await page.ask("kedimin adı Pamuk")
    await page.wait("lists", notes=[KEPT])
    [shown] = page.all("remembered")
    assert (shown["number"], shown["text"], shown["before"]) == (1, KEPT["text"], "")
    models.script += [says("oldu"), says("DÜZELT #1: Kedisinin adı Duman."), says("hayvan")]
    await page.ask("kedimin adı artık Duman")
    await page.wait("lists", notes=[{**KEPT, "text": "Kedisinin adı Duman."}])
    assert page.all("remembered")[1]["before"] == KEPT["text"]
    page.send("undo_note", number=1, text="Kedisinin adı Duman.", before=KEPT["text"])
    assert (await page.wait("note_undone"))["done"]
    await page.wait("lists", notes=[KEPT])
    models.script += [says("rica ederim"), says("DÜZELT #1: Kedisinin adı Duman."), says("hayvan")]
    await page.ask("tamam teşekkürler")  # geri alınan yeniden not edilmez, sorulmaz da
    await asyncio.wait([page.bridge._learning], timeout=5)
    assert len(models.script) == 2 and len(page.all("remembered")) == 2
    assert [note.text for note in page.bridge._app.store.notes()] == [KEPT["text"]]


async def test_a_needless_memory_call_is_not_shown_as_an_error(page, models):
    page.agent.tools.add(MemoryTool(page.bridge._app.store))
    call = ToolCall("hafiza", {"eylem": "kaydet", "metin": "Arabası B katında."})
    models.script += [calls(call), says("Tamam."), says("YOK")]
    await page.ask("arabamı B katına park ettim")
    [end] = page.all("tool_end")
    assert (end["outcome"], end["text"]) == ("again", "")
    chat = page.all("state")[-1]["chat"]
    page.send("new_chat")
    await page.wait("history", items=[])
    await page.idle()
    page.send("open_chat", id=chat)
    [tool] = [item for item in (await page.wait("history"))["items"] if item["kind"] == "tool"]
    assert (tool["outcome"], tool["text"]) == ("again", "")


@pytest.mark.parametrize("way", ["delete_note", "delete_notes"])
async def test_a_deleted_note_does_not_come_back(page, models, way):
    models.script += [says("ne güzel"), *NOTED]
    await page.ask("kedimin adı Pamuk")
    await page.wait("lists", notes=[KEPT])
    if way == "delete_note":
        page.send(way, number=1)
    else:
        page.send(way)
        page.send("reply", id=(await page.wait("question"))["id"], yes=True)
    await page.wait("lists", notes=[])
    models.script += [says("rica ederim"), *NOTED]
    await page.ask("tamam teşekkürler")
    await asyncio.wait([page.bridge._learning], timeout=5)
    assert page.bridge._app.store.notes() == []


async def test_undoing_a_note_does_not_lose_the_newer_message(page, models, monkeypatch):
    models.script += [says("ne güzel"), *NOTED]
    await page.ask("kedimin adı Pamuk")
    await page.wait("lists", notes=[KEPT])
    asked, go = pause_learning(page, monkeypatch)
    teacher = "Kullanıcı lisede öğretmen."
    models.script += [says("hazır"), says("rica ederim"), says(f"NOT: {teacher}"), says("meslek")]
    await page.ask("ben lisede öğretmenim, sınav sorusu yaz")
    await asyncio.wait_for(asked.wait(), 5)
    page.send("undo_note", number=1, text=KEPT["text"], before="")
    assert (await page.wait("note_undone"))["done"]
    go.set()
    await page.ask("tamam teşekkürler")
    await asyncio.wait([page.bridge._learning], timeout=5)
    assert [note.text for note in page.bridge._app.store.notes()] == [teacher]


async def test_what_was_written_while_notes_were_off_stays_unread(page, models):
    page.agent.tools.add(FakeTool(hang=True))
    page.send("set_memory", learns=False, recalls=True)
    models.script += [calls(ToolCall("sahte_arac", {"yol": "a"}, "1"))]
    page.send("send", text="kedimin adı Pamuk, a dosyasını oku")
    await page.wait("tool_start", id="1")
    page.send("stop")
    await page.wait("turn_end")
    await page.idle()
    page.send("set_memory", learns=True, recalls=True)
    models.script += [says("rica ederim"), *NOTED]
    await page.ask("tamam teşekkürler")
    await asyncio.wait([page.bridge._learning], timeout=5)
    assert page.bridge._app.store.notes() == [] and len(models.script) == 2


async def test_undo_leaves_a_note_the_user_rewrote(page, models):
    models.script += [says("ne güzel"), *NOTED]
    await page.ask("kedimin adı Pamuk")
    await page.wait("lists", notes=[KEPT])
    page.send("change_note", number=1, text="Pamuk 3 yaşında bir kedi.")
    page.send("undo_note", number=1, text=KEPT["text"], before="")
    assert not (await page.wait("note_undone"))["done"]
    assert [note.text for note in page.bridge._app.store.notes()] == ["Pamuk 3 yaşında bir kedi."]


async def test_nothing_is_noted_after_a_stop(page, models):
    page.agent.tools.add(FakeTool(hang=True))
    models.script += [calls(ToolCall("sahte_arac", {"yol": "a"}, "1")), *NOTED]
    page.send("send", text="kedimin adı Pamuk, a dosyasını oku")
    await page.wait("tool_start", id="1")
    page.send("stop")
    assert (await page.wait("turn_end"))["note"] == "Durduruldu."
    await page.idle()
    assert page.bridge._learning is None and len(models.script) == 2


def pause_learning(page, monkeypatch):
    """Not alma, dönen olay kurulana kadar modelin cevabını bekler."""
    asked, go = asyncio.Event(), asyncio.Event()
    ask = type(page.agent)._ask_plainly

    async def slow(self, question, limit):
        asked.set()
        await go.wait()
        return await ask(self, question, limit)

    monkeypatch.setattr(type(page.agent), "_ask_plainly", slow)
    return asked, go


@pytest.mark.parametrize("way", ["new", "open", "folder"])
@pytest.mark.parametrize("waits", [True, False])
async def test_leaving_the_chat_does_not_lose_the_last_message(
    page, models, monkeypatch, tmp_path, way, waits
):
    models.script += [says("selam"), says("ne güzel"), *NOTED, says("Pamuk")]
    await page.ask("selam")
    first = page.bridge._session.log.chat_id
    page.send("new_chat")
    await page.wait("history")
    await page.idle()
    asked, go = pause_learning(page, monkeypatch)
    await page.ask("kedimin adı Pamuk")
    await asyncio.wait_for(asked.wait(), 5)
    if way == "folder":
        page.window.picked = tmp_path
    page.send(
        **{"new": {"type_": "new_chat"}, "folder": {"type_": "pick_folder"}}.get(
            way, {"type_": "open_chat", "id": first}
        )
    )
    await page.wait("history")
    await page.idle()
    if waits:
        go.set()
        await page.wait("lists", notes=[KEPT])
    page.send("send", text="ne biliyorsun")  # beklemeden yazarsa cevap notu bekler
    await page.wait("said", text="ne biliyorsun")
    go.set()
    await page.wait("turn_end")
    await page.idle()
    assert KEPT["text"] in models.opened[-1].requests[-1][0].text  # yeni sohbet de bilir


@pytest.mark.parametrize("own", [False, True])
async def test_deleting_a_chat_while_learning(page, models, monkeypatch, own):
    models.script += [says("selam"), says("ne güzel"), *NOTED]
    await page.ask("selam")
    first = page.bridge._session.log.chat_id
    page.send("new_chat")
    await page.wait("history")
    await page.idle()
    asked, go = pause_learning(page, monkeypatch)
    await page.ask("kedimin adı Pamuk")
    await asyncio.wait_for(asked.wait(), 5)
    page.send("delete_chat", id=page.bridge._learning_chat if own else first)
    await page.idle()
    go.set()
    await asyncio.wait([page.bridge._learning], timeout=5)
    assert len(page.bridge._app.store.notes()) == (0 if own else 1)


@pytest.mark.parametrize("way", ["off", "edit", "stop"])
async def test_the_users_own_action_wins_over_learning(page, models, monkeypatch, way):
    asked, go = pause_learning(page, monkeypatch)
    page.bridge._app.store.add_note("Ankara'da yaşıyor.")
    models.script += [says("hayırlı olsun"), says("DÜZELT #1: İzmir'de yaşıyor."), says("şehir")]
    await page.ask("ben artık İzmir'de yaşıyorum")
    await asyncio.wait_for(asked.wait(), 5)
    if way == "off":
        page.send("set_memory", learns=False, recalls=True)
        await page.wait("lists", learns=False)
    elif way == "edit":
        page.send("change_note", number=1, text="Bursa'da yaşıyor.")
        await page.wait_for_note("değiştirildi")
    else:
        page.bridge._stop_job()
    learning = page.bridge._learning
    go.set()
    await asyncio.wait([learning], timeout=5)
    [note] = page.bridge._app.store.notes()
    assert note.text == ("Bursa'da yaşıyor." if way == "edit" else "Ankara'da yaşıyor.")
    assert page.all("remembered") == []


async def test_a_correction_fits_into_a_full_memory(page, models):
    store = page.bridge._app.store
    store.add_note("Ankara'da yaşıyor.")
    for number in range(MAX_NOTES - 1):
        store.add_note(f"not {number}")
    found = says("NOT: Kedisinin adı Pamuk.\nDÜZELT #1: İzmir'de yaşıyor.")
    models.script += [says("ne güzel"), found, says("hayvan"), says("şehir")]
    await page.ask("kedimin adı Pamuk, artık İzmir'de yaşıyorum")
    await page.wait_for_note("Hafıza dolu")
    assert store.notes()[0].text == "İzmir'de yaşıyor."


async def test_a_new_message_does_not_wait_for_notes(page, models, monkeypatch):
    started = asyncio.Event()

    cut = []

    async def slow(_self):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cut.append(1)
            raise

    monkeypatch.setattr(bridge_module.Session, "learn", slow)
    models.script += [says("bir"), says("iki")]
    await page.ask("kedimin adı Pamuk")
    await asyncio.wait_for(started.wait(), 5)
    assert (await page.ask("devam"))["note"] == "" and cut
    assert "Vazgeçildi." not in [note["text"] for note in page.all("note")]


async def test_memory_settings(page, models):
    page.send("set_memory", learns=False, recalls=False)
    lists = await page.wait("lists")
    assert (lists["learns"], lists["recalls"]) == (False, False)
    kept = Settings.load()
    assert (kept.auto_memory, kept.recall_chats) == (False, False)
    models.script += [says("ne güzel"), says("tamam")]
    await page.ask("kedimin adı Pamuk")
    page.send("add_note", text="Kısa yaz.")
    await page.wait("lists")
    await page.ask("selam")
    first, second = models.opened[-1].requests  # not için ayrıca sorulmadı
    assert "Kısa yaz." not in first[0].text and "Kısa yaz." in second[0].text  # açık sohbet de bilir

    page.send("change_note", number=99, text="yok")
    await page.wait_for_note("artık yok")
    page.send("delete_notes")
    page.send("reply", id=(await page.wait("question"))["id"], yes=False)
    page.send("delete_notes")
    page.send("reply", id=(await page.wait("question"))["id"], yes=True)
    await page.wait_for_note("Bütün notlar silindi")
    assert page.all("lists")[-1]["notes"] == []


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


async def test_warnings_and_progress_are_written_in_the_language_of_the_user(page):
    language.use("de")
    page.send("set_mode", mode="atla")
    asked = await page.wait("question")
    assert "ohne Nachfrage" in asked["about"]
    page.send("reply", id=asked["id"], yes=False)
    with page.bridge._front.progress() as report:
        report(Progress("model", Phase.EXTRACTING, 1, 100))
    assert (await page.wait("progress"))["phase"] == "Entpacken"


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


# --- görünüm ve güncelleme -------------------------------------------------------------------


async def test_theme_is_remembered(page):
    assert page.all("state")[-1]["theme"] == "sistem"
    page.send("set_theme", theme="koyu")
    await page.wait("state", theme="koyu")
    assert page.window.themes == ["koyu"] and Settings.load().theme == "koyu"
    page.send("set_theme", theme="mor")
    await page.wait("note", level="hata")


async def test_language_is_remembered_and_spoken_at_once(page):
    assert page.all("state")[-1]["language"] == "tr"
    page.send("set_language", language="de")
    state = await page.wait("state", language="de", language_choice="de")
    assert page.window.translated == "de" and Settings.load().language == "de"
    assert {"id": "normal", "name": "Normal"} in state["modes"]
    assert [each["name"] for each in state["languages"]][1:] == list(language.LANGUAGES.values())
    page.send("set_language", language="xx")
    await page.wait("note", level="hata")
    assert Settings.load().language == "de"


async def test_open_chat_answers_in_the_new_language(page, models):
    models.script += [says("tamam"), says("gut")]
    await page.ask("selam")
    page.send("set_language", language="de")
    await page.wait("state", language="de")
    await page.ask("hallo")
    systems = [messages[0].text for messages in models.opened[-1].requests]
    assert "Deutsch" not in systems[0] and "in Deutsch" in systems[1]


@pytest.fixture
def release(monkeypatch):
    """Yayında 9.0.0 var ve hemen iner; ``release.asked``: kaç kez bakıldığı."""

    class Found:
        asked = 0

    async def look(self):
        found.asked += 1
        self._enter("checking")
        self.release = Release("9.0.0", "https://github.com/x", RemoteFile("a.exe", "", 1, ""))
        self._enter("ready")

    found = Found()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(update.Updater, "_look", look)
    monkeypatch.setattr(update.Setup, "check", lambda self: None)
    return found


async def test_new_version_waits_for_the_user_and_is_installed_on_exit(release, models, stored_keys, folder):
    async with opened(folder) as page:
        found = page.all("update")[-1]
        assert (found["stage"], found["version"], found["automatic"]) == ("ready", "9.0.0", True)
        assert page.bridge.setup is None and release.asked == 1
        page.bridge.quit(may_update=True)
    assert page.bridge.setup.release.version == "9.0.0" and not page.bridge.setup.reopen


async def test_nothing_is_installed_unless_the_user_leaves(release, models, stored_keys, folder):
    async with opened(folder) as page:  # Windows kapanıyor
        pass
    assert page.bridge.setup is None


async def test_automatic_update_can_be_turned_off(release, models, stored_keys, folder):
    settings = Settings.load()
    settings.auto_update = False
    settings.save()
    async with opened(folder) as page:
        assert page.all("update")[-1]["stage"] == "idle" and release.asked == 0
        page.send("check_update")  # elle bakılabilir
        assert not (await page.wait("update", stage="ready"))["automatic"]
        page.bridge.quit(may_update=True)
    assert page.bridge.setup is None and release.asked == 1
    async with opened(folder) as page:
        page.send("set_auto_update", on=True)
        await page.wait("update", stage="ready", automatic=True)
        assert Settings.load().auto_update


async def test_restart_button_closes_doti_and_reopens_it(release, models, stored_keys, folder, monkeypatch):
    async with opened(folder) as page:
        slow = FakeTool(hang=True)
        page.agent.tools.add(slow)
        models.script += [calls(ToolCall("sahte_arac", {"yol": "a"}, "1"))]
        page.send("send", text="a dosyasını oku")
        await page.wait("tool_start")
        page.send("install_update")  # süren iş yarıda kesilmez
        await page.wait("note", level="uyarı")
        page.send("stop")
        await page.idle()

        def refuse(self):
            raise update.UpdateError("Doti başka bir yerde daha açık.")

        with monkeypatch.context() as patch:
            patch.setattr(update.Setup, "check", refuse)
            page.send("install_update")
            await page.wait("note", level="hata", text="Doti başka bir yerde daha açık.")
            await page.idle()
        assert page.window.left == 0 and page.bridge.setup is None

        page.send("install_update")
        await page.wait("state", busy="Güncelleme başlatılıyor")
        async with asyncio.timeout(5):
            while not page.window.left:  # noqa: ASYNC110
                await asyncio.sleep(0.005)
        page.bridge.quit(may_update=True)
    assert page.bridge.setup.reopen


async def test_refused_update_keeps_the_waiting_plan(release, models, stored_keys, folder, monkeypatch):
    def lost(self):
        raise update.SetupLostError("Dosya yok.")

    async with opened(folder) as page:
        page.send("set_mode", mode="plan")
        await page.wait("state", mode="plan")
        models.script += [says("Plan"), says("Uygulandı")]
        assert (await page.ask("planla"))["plan"]
        monkeypatch.setattr(update.Setup, "check", lost)
        page.send("install_update")
        await page.wait("note", level="hata", text="Dosya yok.")
        await page.wait("turn_end", plan=True)
        await page.idle()
        assert release.asked == 2  # silinen dosya yeniden iner
        page.send("run_plan", mode="normal")
        await page.wait("said", text="Planı onaylıyorum, uygula.")
        await page.idle()


async def test_nothing_starts_while_doti_is_closing(models, stored_keys, folder, monkeypatch):
    async with opened(folder) as page:
        slow = asyncio.Event()
        monkeypatch.setattr(page.agent.provider, "close", slow.wait)
        page.bridge.quit()
        await page.wait("state", busy="Kapanıyor")
        page.send("send", text="yetişir mi")
        page.send("ready")  # sayfa yenilenirse yine görür
        await page.wait("history")
        assert not page.all("said") and page.all("state")[-1]["busy"] == "Kapanıyor"
        slow.set()


async def test_new_version_is_announced_once(models, stored_keys, folder):
    updates_dir().mkdir(parents=True)
    (updates_dir() / f"Doti-Kurulum-{__version__}.exe").write_bytes(b"x")
    for expected in (1, 0):
        async with opened(folder) as page:
            await asyncio.sleep(0.05)
            told = [note for note in page.all("note") if "sürümüne güncellendi" in note["text"]]
            assert len(told) == expected


async def test_first_version_with_languages_says_where_turkish_is(models, stored_keys, folder, monkeypatch):
    monkeypatch.setattr(language, "of_windows", lambda: "en")
    updates_dir().mkdir(parents=True)
    for version, expected in (("3.2.0", ["Türkçe için: Settings > General"]), ("3.3.0", [])):
        monkeypatch.setattr(bridge_module, "__version__", version)
        monkeypatch.setattr(update, "__version__", version)
        (updates_dir() / f"Doti-Kurulum-{version}.exe").write_bytes(b"x")
        async with opened(folder) as page:
            await page.wait_for_note("Updated")
            assert [n["text"] for n in page.all("note") if "Türkçe" in n["text"]] == expected


async def test_doti_running_from_source_asks_nobody(page, monkeypatch):
    monkeypatch.setattr(update, "new_client", lambda: pytest.fail("internete çıktı"))
    page.send("check_update")
    page.send("install_update")
    await page.wait("note", level="hata")
    assert page.all("update")[-1]["stage"] == "source"


# --- mikrofon -------------------------------------------------------------------------------


@pytest.fixture
def talk(monkeypatch):
    """Kayıt ve yazıya çevirme sahtedir; sıraları ``log``da."""

    class Talk:
        log, text, missing, error, slow, broken = [], "Saat kaç?", [], None, False, None

    found = Talk()
    found.log, found.opens = [], threading.Event()
    found.opens.set()
    found.checked = threading.Event()
    found.checked.set()

    class Recording:
        def __init__(self, on_level, on_end):
            found.on_level, found.on_end = on_level, on_end

        def start(self):
            found.opens.wait(5)
            if found.error:
                raise found.error
            found.log.append("kayıt")

        def stop(self):
            found.log.append("dur")
            return b"WAV"

        def cancel(self):
            found.opens.set()
            found.log.append("kapat")

    class Transcription:
        def __init__(self, spoken):
            found.language, found.done = spoken, threading.Event()

        def start(self):
            found.log.append("motor")

        def check(self):
            found.checked.wait(5)
            if found.broken:
                raise found.broken

        def finish(self, sound):
            assert sound == b"WAV"
            if found.slow:
                found.done.wait(5)
            return found.text

        def cancel(self):
            found.done.set()
            found.log.append("bırak")

    async def install(progress):
        progress(Progress("model", Phase.DOWNLOADING, 1, 2))
        await asyncio.sleep(0.05)
        found.missing = []

    monkeypatch.setattr(voice_module, "Recording", Recording)
    monkeypatch.setattr(voice_module.speech, "Transcription", Transcription)
    monkeypatch.setattr(voice_module.speech, "missing", lambda: found.missing)
    monkeypatch.setattr(voice_module.speech, "install", install)
    return found


def stages(page):
    names = [event["stage"] for event in page.all("voice")]
    return [name for name, last in zip(names, [None, *names], strict=False) if name != last]


async def test_speech_is_written_down_and_sent(page, talk):
    page.send("talk", action="start")
    await page.wait("voice", stage="listening", level=0)
    talk.on_level(0.514)
    await page.wait("voice", stage="listening", level=0.51)
    page.send("talk", action="start")  # ikinci kez başlamaz
    page.send("talk", action="finish")
    assert (await page.wait("heard")) == {"type": "heard", "text": "Saat kaç?", "sends": True}
    await page.wait("voice", stage="off")
    assert stages(page)[-4:] == ["preparing", "listening", "writing", "off"]
    assert talk.log == ["kayıt", "motor", "dur", "kapat", "bırak"] and talk.language == language.current()

    page.send("set_voice", sends=False)
    assert (await page.wait("lists"))["voice_sends"] is False
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    page.send("talk", action="finish")
    assert (await page.wait("heard"))["sends"] is False
    assert Settings.load().voice_sends is False


async def test_recording_that_ends_by_itself_is_not_sent(page, talk):
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    talk.on_end()  # süre doldu ya da mikrofon koptu
    assert (await page.wait("heard")) == {"type": "heard", "text": "Saat kaç?", "sends": False}
    await page.wait_for_note("kendiliğinden bitti")

    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    page.send("talk", action="finish")
    assert (await page.wait("heard"))["sends"] is True


async def test_words_do_not_go_to_another_chat(page, talk):
    talk.slow = True
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    page.send("talk", action="finish")
    await page.wait("voice", stage="writing")
    page.send("new_chat")
    await page.wait("history")
    talk.done.set()
    assert (await page.wait("heard"))["sends"] is False


async def test_nothing_is_lost_right_after_the_last_word(page, talk):
    """Konuşma bitti ama motorun denetimi sürüyor: gizlemek sözü silmez, yeni sohbet onu almaz."""
    for after in ("hidden", "new chat"):
        page.send("talk", action="start")
        await page.wait("voice", stage="listening")
        talk.checked.clear()
        page.send("talk", action="finish")
        if after == "hidden":
            page.bridge.hidden()
        else:
            page.send("new_chat")
            await page.wait("history")
        talk.checked.set()
        assert (await page.wait("heard"))["sends"] is (after == "hidden")
        await page.wait("voice", stage="off")


async def test_giving_up_twice_still_ends_the_engine(page, talk):
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    task = page.bridge._speaking
    task.cancel()
    while "kapat" not in talk.log:  # noqa: ASYNC110 - tam bir sonraki döngü turu gerekiyor
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0.1)
    assert talk.log[-1] == "bırak"


async def test_engine_that_dies_does_not_let_the_user_talk_in_vain(page, talk):
    talk.broken = EngineError("Konuşma yazıya çevrilemedi (kod 0x3).")
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    await page.wait("voice", stage="off")
    assert "0x3" in (await page.wait("note", level="hata"))["text"]
    assert talk.log[-2:] == ["kapat", "bırak"] and page.all("heard") == []


@pytest.mark.parametrize("give_up", ["cancel", "stop key", "hidden"])
async def test_giving_up_is_silent_and_closes_the_microphone(page, talk, give_up):
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    if give_up == "cancel":
        page.send("talk", action="cancel")
    elif give_up == "stop key":
        page.bridge.stop()
    else:
        page.bridge.hidden()
    await page.wait("voice", stage="off")
    assert talk.log[-2:] == ["kapat", "bırak"]
    assert page.all("heard") == [] and not any("Vazgeç" in note["text"] for note in page.all("note"))


@pytest.mark.parametrize("is_opening", [True, False])
async def test_microphone_does_not_open_in_a_hidden_window(page, talk, is_opening):
    talk.opens.clear()  # aygıtın açılması sürüyor
    page.send("talk", action="start")
    if is_opening:
        await page.wait("voice", stage="preparing")
    page.bridge.hidden()
    if is_opening:
        await page.wait("voice", stage="off")
    await asyncio.sleep(0.1)
    assert "listening" not in stages(page) and page.all("heard") == []
    assert "motor" not in talk.log and ("kapat" in talk.log) == is_opening


async def test_writing_goes_on_when_the_window_is_hidden_but_can_be_given_up(page, talk):
    talk.slow = True
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    page.send("talk", action="finish")
    await page.wait("voice", stage="writing")
    page.bridge.hidden()
    await asyncio.sleep(0.05)
    assert stages(page)[-1] == "writing"
    page.send("talk", action="cancel")
    await page.wait("voice", stage="off")
    assert page.all("heard") == []


async def test_microphone_problems_are_said(page, talk):
    talk.text = ""
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    page.send("talk", action="finish")
    await page.wait("voice", stage="off")
    assert "anlaşılamadı" in (await page.wait("note", level="hata"))["text"]

    talk.error = MicrophoneError("Mikrofon bulunamadı.")
    page.send("talk", action="start")
    await page.wait("voice", stage="off")
    assert (await page.wait("note", level="hata"))["text"] == "Mikrofon bulunamadı."


async def test_speech_model_is_offered_first(page, talk):
    talk.missing = [RemoteFile("model.bin", "https://ornek.test/m", 800 * 1024**2, "0" * 64)]
    page.send("talk", action="start")
    question = await page.wait("question")
    assert question["files"] == [{"name": "model.bin", "size": "800 MB"}] and "800 MB" in question["text"]
    page.send("reply", id=question["id"], yes=False)
    await page.wait("voice", stage="off")
    assert talk.missing and page.all("progress") == []

    page.send("talk", action="start")
    page.send("reply", id=(await page.wait("question"))["id"], yes=True)
    await page.wait("progress", name="model")
    await page.wait("voice", stage="off")
    await page.wait_for_note("Mikrofon hazır")
    assert talk.log == []  # indirme bitince mikrofon kendiliğinden açılmaz


async def test_stopped_speech_download_is_said(page, talk):
    talk.missing = [RemoteFile("model.bin", "https://ornek.test/m", 800 * 1024**2, "0" * 64)]
    page.send("talk", action="start")
    await page.wait("question")
    page.bridge.hidden()  # indirme gizli pencerede sürer
    await asyncio.sleep(0.05)
    assert stages(page)[-1] == "preparing"
    page.bridge.stop()
    await page.wait("voice", stage="off")
    await page.wait_for_note("Vazgeçildi.")


async def test_talking_while_the_model_works_and_after_a_reload(page, models, talk):
    gate = asyncio.Event()

    class Slow(FakeProvider):
        async def stream(self, messages, tools, options):
            await gate.wait()
            async for event in super().stream(messages, tools, options):
                yield event

    page.agent.set_provider(Slow([says("bitti")]))
    page.send("send", text="uzun iş")
    await page.wait("state", busy="Çalışıyor")
    page.send("talk", action="start")
    await page.wait("voice", stage="listening")
    page.send("ready")
    await page.wait("history")
    await page.wait("voice", stage="listening")
    page.send("talk", action="finish")
    await page.wait("heard", text="Saat kaç?")
    gate.set()
    await page.wait("turn_end")


async def test_microphone_closes_with_the_window(models, stored_keys, folder, talk):
    async with opened(folder) as page:
        page.send("talk", action="start")
        await page.wait("voice", stage="listening")
    assert talk.log[-2:] == ["kapat", "bırak"]
