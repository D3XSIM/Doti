import sqlite3
from datetime import datetime, timedelta

import pytest

from neurox.core import store as store_module
from neurox.core.messages import Image, Message, ProviderState, ToolCall
from neurox.core.store import MAX_NOTES, Job, Store, StoreError, dump_messages, load_messages


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "neurox.db")


def test_messages_survive_being_saved(store, tmp_path):
    messages = [
        Message("user", "bak", images=[Image(b"\x89PNG\x00", "image/png")]),
        Message(
            "assistant",
            "olur",
            tool_calls=[ToolCall("dosya_oku", {"yol": "ş.txt"})],
            provider_state=ProviderState("claude", "x", {"imza": b"\x00\x01", "liste": [1, None]}),
        ),
    ]
    store.save_chat("a", "ilk", tmp_path, {"history": dump_messages(messages)})
    assert load_messages(store.load_chat("a")["history"]) == messages


def test_chats_are_listed_per_folder_newest_first(store, tmp_path, monkeypatch):
    clock = iter(range(1_000_000, 1_000_100))
    monkeypatch.setattr(store_module.time, "time", lambda: next(clock))
    for name in ("a", "b", "a"):
        store.save_chat(name, name, tmp_path, {})
    store.save_chat("c", "c", tmp_path / "baska", {})
    assert [chat.id for chat in store.chats(tmp_path)] == ["a", "b"]
    assert len(store.chats()) == 3
    assert store.delete_chats("a") == 1
    with pytest.raises(StoreError, match="silinmiş"):
        store.load_chat("a")
    assert store.delete_chats() == 2


def test_old_chats_are_forgotten_and_deleted_text_leaves_the_file(store, tmp_path, monkeypatch):
    store.save_chat("eski", "benzersizbaslik", tmp_path, {"history": ["benzersizmetin"]})
    now = store_module.time.time()
    monkeypatch.setattr(store_module.time, "time", lambda: now + 91 * 86400)
    store.save_chat("yeni", "yeni", tmp_path, {})
    assert [chat.id for chat in store.chats()] == ["yeni"]
    store.save_chat("sil", "x", tmp_path, {"history": ["baskabenzersiz"]})
    store.delete_chats("sil")
    data = store.path.read_bytes()
    assert b"benzersizmetin" not in data and b"baskabenzersiz" not in data


def test_notes(store):
    first = store.add_note("  Kedisinin adı\n Pamuk ")
    assert first.text == "Kedisinin adı Pamuk"
    assert store.add_note("kedisinin adı pamuk") == first
    for number in range(MAX_NOTES - 1):
        store.add_note(f"not {number}")
    with pytest.raises(StoreError, match="dolu"):
        store.add_note("bir fazla")
    assert store.delete_note(first.number) and not store.delete_note(first.number)
    assert store.add_note("yeni").number > MAX_NOTES  # silinen numara başka nota verilmez
    with pytest.raises(StoreError):
        store.add_note("a" * 301)


def test_instructions_are_accepted_per_content(store, tmp_path):
    path = tmp_path / "NEUROX.md"
    assert store.instructions_accepted(path, "1") is None
    store.accept_instructions(path, "1", True)
    assert store.instructions_accepted(path, "1") is True
    assert store.instructions_accepted(path, "2") is None
    store.accept_instructions(path, "2", False)
    assert store.instructions_accepted(path, "2") is False


def test_jobs_are_announced_once(store, tmp_path):
    start = datetime(2027, 1, 4, 9, 30)
    daily, once = (
        store.add_job(Job("bak", tmp_path, "normal", "yerel", "m", start, repeat))
        for repeat in ("her gün", "bir kez")
    )
    assert store.job(daily).start == start and store.unseen_jobs() == []
    for number in (daily, once):
        store.finish_job(number, "tamam")
    assert [(job.number, job.outcome) for job in store.unseen_jobs()] == [(daily, "tamam"), (once, "tamam")]
    assert store.unseen_jobs() == []
    assert [job.number for job in store.jobs()] == [daily]
    assert store.job(daily).last_run > datetime.now() - timedelta(minutes=1)
    with pytest.raises(StoreError, match="yok"):
        store.job(once)


def test_newer_or_broken_file_is_not_touched(tmp_path):
    path = tmp_path / "yeni.db"
    with sqlite3.connect(path) as db:
        db.execute("pragma user_version=99")
    with pytest.raises(StoreError, match="daha yeni"):
        Store(path)
    broken = tmp_path / "bozuk.db"
    broken.write_bytes(b"bu bir veritabani degil" * 100)
    with pytest.raises(StoreError, match="kullanılamadı"):
        Store(broken)
    assert broken.read_bytes().startswith(b"bu bir")
