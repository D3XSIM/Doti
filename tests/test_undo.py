from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path

import pytest

from neurox.core import undo
from neurox.core.undo import MoveError, UndoError, UndoStore, atomic_write, move_item


@pytest.fixture
def store(tmp_path: Path) -> UndoStore:
    return UndoStore(tmp_path / "geri-al")


def write(store: UndoStore, path: Path, new: bytes, session: str = "s1") -> None:
    old = path.read_bytes() if path.exists() else None
    with store.writing(session, path, old, new):
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, new)


def test_undo_goes_back_step_by_step(store: UndoStore, tmp_path: Path) -> None:
    path = tmp_path / "yeni" / "alt" / "a.txt"
    write(store, path, b"bir")
    write(store, path, "iki ğ".encode())
    store.undo_last("s1")
    assert path.read_bytes() == b"bir"
    store.undo_last("s1")
    assert not (tmp_path / "yeni").exists()
    with pytest.raises(UndoError, match="geri alınacak"):
        store.undo_last("s1")


def test_undo_survives_restart_and_keeps_sessions_apart(store: UndoStore, tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    write(store, a, b"1", "s1")
    write(store, b, b"1", "")
    UndoStore(store.root).undo_last("")
    assert a.exists()
    assert not b.exists()


@pytest.mark.parametrize("existed", [True, False])
def test_refuses_when_file_changed_since(store: UndoStore, tmp_path: Path, existed: bool) -> None:
    path = tmp_path / "a.txt"
    if existed:
        path.write_bytes(b"eski")
    write(store, path, b"ajan")
    path.write_bytes(b"kullanici")
    with pytest.raises(UndoError, match="sonradan değişmiş"):
        store.undo_last("s1")
    assert path.read_bytes() == b"kullanici"


def test_undoing_a_renamed_new_file_says_it_is_still_there(store: UndoStore, tmp_path: Path) -> None:
    path = tmp_path / "yeni" / "a.txt"
    write(store, path, b"x")
    path.rename(path.with_name("b.txt"))
    message = store.undo_last("s1")
    assert "zaten yerinde değildi" in message and "kaldırıldı" not in message
    assert path.with_name("b.txt").exists()
    with pytest.raises(UndoError, match="geri alınacak"):
        store.undo_last("s1")


def test_failed_change_leaves_no_record(store: UndoStore, tmp_path: Path) -> None:
    with pytest.raises(OSError), store.writing("s1", tmp_path / "a", None, b"x"):
        raise OSError
    with pytest.raises(UndoError, match="geri alınacak"):
        store.undo_last("s1")


def test_crash_before_write_is_harmless(store: UndoStore, tmp_path: Path) -> None:
    path = tmp_path / "a"
    path.write_bytes(b"eski")
    with store.writing("s1", path, b"eski", b"yeni"):
        pass
    store.undo_last("s1")
    assert path.read_bytes() == b"eski"


def test_move_undo(store: UndoStore, tmp_path: Path) -> None:
    source, target = tmp_path / "a", tmp_path / "k" / "b"
    source.write_bytes(b"x")
    with store.moving("s1", source, target):
        target.parent.mkdir()
        source.rename(target)
    source.write_bytes(b"baska")
    with pytest.raises(UndoError, match="eski yerinde"):
        store.undo_last("s1")
    source.unlink()
    store.undo_last("s1")
    assert source.read_bytes() == b"x"
    assert not target.parent.exists()


def test_delete_undo_restores_file(store: UndoStore, tmp_path: Path) -> None:
    path = tmp_path / "a"
    path.write_bytes(b"x")
    with store.deleting("s1", path) as undoable:
        path.unlink()
    assert undoable
    store.undo_last("s1")
    assert path.read_bytes() == b"x"


def test_deleted_folder_is_reported_and_does_not_block_earlier_steps(
    store: UndoStore, tmp_path: Path
) -> None:
    earlier, folder = tmp_path / "a", tmp_path / "k"
    write(store, earlier, b"x")
    folder.mkdir()
    with store.deleting("s1", folder) as undoable:
        folder.rmdir()
    assert not undoable
    with pytest.raises(UndoError, match=r"Geri Dönüşüm Kutusu'nda duruyorsa.*yoksa kalıcı silinmiştir"):
        store.undo_last("s1")
    store.undo_last("s1")
    assert not earlier.exists()


def test_second_try_skips_what_cannot_be_undone(store: UndoStore, tmp_path: Path) -> None:
    first, changed = tmp_path / "a", tmp_path / "b"
    write(store, first, b"1")
    write(store, changed, b"1")
    changed.write_bytes(b"kullanici")
    with pytest.raises(UndoError, match=r"sonradan değişmiş[\s\S]*atlanır"):
        store.undo_last("s1")
    assert first.exists()
    assert "atlandı" in store.undo_last("s1")
    assert not first.exists()
    assert changed.read_bytes() == b"kullanici"
    with pytest.raises(UndoError, match="geri alınacak"):
        store.undo_last("s1")


def test_every_blocked_step_is_explained_before_it_is_skipped(store: UndoStore, tmp_path: Path) -> None:
    paths = [tmp_path / name for name in "abc"]
    for path in paths:
        write(store, path, b"1")
    for path in paths[1:]:
        path.write_bytes(b"kullanici")
    with pytest.raises(UndoError, match=r"değişmiş.*c"):
        store.undo_last("s1")
    with pytest.raises(UndoError, match=r"atlandı\.\n.*değişmiş.*b"):
        store.undo_last("s1")
    store.undo_last("s1")
    assert [path.exists() for path in paths] == [False, True, True]


def test_new_change_is_explained_even_after_a_skip(store: UndoStore, tmp_path: Path) -> None:
    for name in "ab":  # ilki atlanınca ikincisinin kaydı aynı numarayı alır
        write(store, tmp_path / name, b"1")
        (tmp_path / name).write_bytes(b"kullanici")
        with pytest.raises(UndoError, match="değişmiş"):
            store.undo_last("s1")
        with pytest.raises(UndoError, match="geri alınacak"):
            store.undo_last("s1")


def test_corrupt_record_can_be_skipped(store: UndoStore, tmp_path: Path) -> None:
    for name in "ab":
        write(store, tmp_path / name, b"1")
    max(store.root.rglob("*.json")).write_text("{bozuk")
    with pytest.raises(UndoError, match="bozuk"):
        store.undo_last("s1")
    store.undo_last("s1")
    assert not (tmp_path / "a").exists()


@pytest.fixture
def two_drives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(undo, "_same_drive", lambda *_: False)


def make_tree(root: Path) -> Path:
    (root / "alt").mkdir(parents=True)
    (root / "a.txt").write_bytes(b"1")
    (root / "alt" / "b.txt").write_bytes(b"2")
    return root


def files_in(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.usefixtures("two_drives")
def test_move_between_drives_handles_read_only_files(store: UndoStore, tmp_path: Path) -> None:
    source, target = make_tree(tmp_path / "k"), tmp_path / "hedef"
    before = files_in(source)
    Path(f"{source / 'a.txt'}:Zone.Identifier").write_text("[ZoneTransfer]")
    (source / "alt" / "b.txt").chmod(stat.S_IREAD)
    with store.moving("s1", source, target):
        assert move_item(source, target) == ""
    assert files_in(target) == before
    assert Path(f"{target / 'a.txt'}:Zone.Identifier").read_text() == "[ZoneTransfer]"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["geri-al", "hedef"]
    store.undo_last("s1")
    assert files_in(source) == before
    assert not target.exists()
    (source / "alt" / "b.txt").chmod(stat.S_IWRITE)


@pytest.mark.usefixtures("two_drives")
def test_move_between_drives_is_all_or_nothing(tmp_path: Path) -> None:
    source, target = make_tree(tmp_path / "k"), tmp_path / "hedef"
    before = files_in(source)
    with (source / "alt" / "b.txt").open("rb"), pytest.raises(MoveError, match="yerinde duruyor"):
        move_item(source, target)
    assert files_in(source) == before
    assert not target.exists()

    target.mkdir()
    (target / "onceki").touch()
    with pytest.raises(FileExistsError):
        move_item(source, target)
    assert (target / "onceki").exists()


@pytest.mark.usefixtures("two_drives")
def test_stopped_copy_leaves_only_the_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, target, stop = make_tree(tmp_path / "k"), tmp_path / "hedef", threading.Event()
    before = files_in(source)
    copy = undo._copy_file

    def copy_then_stop(*args: Path, **kwargs: threading.Event) -> None:
        copy(*args, **kwargs)
        stop.set()

    monkeypatch.setattr(undo, "_copy_file", copy_then_stop)
    with pytest.raises(MoveError, match="durduruldu"):
        move_item(source, target, stop)
    with pytest.raises(MoveError, match="durduruldu"):  # tek dosyanın ortasında
        move_item(source / "a.txt", target, stop)
    assert files_in(source) == before
    assert not target.exists()


def test_large_deleted_file_has_no_copy(
    store: UndoStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(undo, "MAX_BLOB_BYTES", 3)
    path = tmp_path / "a"
    path.write_bytes(b"1234")
    with store.deleting("s1", path) as undoable:
        path.unlink()
    assert not undoable


def test_folder_undo_only_when_empty(store: UndoStore, tmp_path: Path) -> None:
    folder = tmp_path / "x" / "y"
    with store.making_folder("s1", folder):
        folder.mkdir(parents=True)
    (folder / "f").touch()
    with pytest.raises(UndoError, match="boş değil"):
        store.undo_last("s1")
    (folder / "f").unlink()
    store.undo_last("s1")
    assert not (tmp_path / "x").exists()


def test_prunes_by_age_and_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "geri-al"
    now = time.time()
    for name, age in [("cok-eski", undo.MAX_AGE_SECONDS + 60), ("eski", 200), ("yeni", 100)]:
        (root / name).mkdir(parents=True)
        blob = root / name / "blob"
        blob.write_bytes(b"x" * 100)
        os.utime(blob, (now - age, now - age))
    write(UndoStore(root), tmp_path / "a", b"x", "simdi")
    assert {p.name for p in root.iterdir()} == {"eski", "yeni", "simdi"}
    monkeypatch.setattr(undo, "MAX_TOTAL_BYTES", 150)
    UndoStore(root).prune(root / "simdi")
    left = {p.name for p in root.iterdir()}
    assert "eski" not in left
    assert "simdi" in left


def test_atomic_write_leaves_no_temp_on_failure(tmp_path: Path) -> None:
    path = tmp_path / "a"
    path.write_bytes(b"eski")
    path.chmod(0o444)
    with pytest.raises(PermissionError):
        atomic_write(path, b"yeni")
    assert [p.name for p in tmp_path.iterdir()] == ["a"]
    assert path.read_bytes() == b"eski"
    path.chmod(0o666)


def test_saved_download_is_removed_on_undo(tmp_path):
    store, source, target = UndoStore(tmp_path / "geri"), tmp_path / "gelen", tmp_path / "yeni" / "a.pdf"
    source.write_bytes(b"veri")
    with store.saving("s", source, target):
        target.parent.mkdir()
        source.rename(target)
    store.undo_last("s")
    assert not target.parent.exists()
