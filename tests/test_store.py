import sqlite3
from datetime import datetime, timedelta

import pytest

from doti.core import store as store_module
from doti.core.messages import Image, Message, ProviderState, ToolCall
from doti.core.store import MAX_NOTES, Job, Store, StoreError, dump_messages, load_messages


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "doti.db")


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


def test_chats_saved_in_the_same_instant_keep_their_order(store, tmp_path, monkeypatch):
    monkeypatch.setattr(store_module.time, "time", lambda: 1_000_000.0)
    for name in ("a", "b", "c", "a"):
        store.save_chat(name, name, tmp_path, {})
    assert [chat.id for chat in store.chats()] == ["a", "c", "b"]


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


def test_undoing_a_note_leaves_later_changes_alone(store):
    note = store.add_note("Öğretmen.", learned=True)
    store.change_note(note.number, "Lisede öğretmen.")
    assert not store.undo_note(note.number, "Öğretmen.", "") and len(store.notes()) == 1
    assert store.undo_note(note.number, "Lisede öğretmen.", "Öğretmen.")
    assert store.notes()[0].text == "Öğretmen."
    assert store.undo_note(note.number, "Öğretmen.", "") and store.notes() == []
    assert not store.undo_note(note.number, "Öğretmen.", "")


def test_a_note_cannot_become_a_copy_of_another(store):
    store.add_note("Kısa yaz.")
    other = store.add_note("Uzun yaz.")
    with pytest.raises(StoreError, match="#1"):
        store.change_note(other.number, "kısa yaz.")
    assert store.change_note(other.number, "Uzun  yaz.") and len(store.notes()) == 2


def test_notes_can_be_changed_and_deleted_at_once(store):
    learned = store.add_note("Ankara'da yaşıyor.", learned=True)
    assert learned.learned and learned.when is not None
    assert store.change_note(learned.number, " İzmir'de\nyaşıyor. ")
    assert [(n.number, n.text, n.learned) for n in store.notes()] == [(1, "İzmir'de yaşıyor.", False)]
    assert not store.change_note(99, "yok")
    with pytest.raises(StoreError):
        store.change_note(1, " ")
    store.add_note("ikinci")
    assert store.delete_notes() == 2 and store.notes() == []


def test_notes_of_an_older_version_are_kept(tmp_path):
    store = Store(tmp_path / "eski.db")
    store.add_note("eski not")
    with sqlite3.connect(store.path) as db:
        db.execute("alter table hafiza drop column zaman")
        db.execute("alter table hafiza drop column ogrenildi")
    db.close()
    [note] = Store(store.path).notes()
    assert (note.text, note.when, note.learned) == ("eski not", None, False)
    assert Store(store.path).add_note("yeni").when is not None


def test_instructions_are_accepted_per_content(store, tmp_path):
    path = tmp_path / "DOTI.md"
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


def test_two_saves_in_one_clock_tick_differ(tmp_path, monkeypatch):
    """Öteki pencerenin kaydı bu farktan anlaşılıyor; Windows saati 15 ms adımla ilerler."""
    store = Store(tmp_path / "doti.db")
    monkeypatch.setattr("doti.core.store.time.time", lambda: 1_800_000_000.0)
    moments = [store.save_chat("a", "sohbet", tmp_path, {}) for _ in range(3)]
    assert len(set(moments)) == 3 and store.saved_at("a") == moments[-1]
