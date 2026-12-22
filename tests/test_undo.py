from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from neurox.core import undo
from neurox.core.undo import UndoError, UndoStore, atomic_write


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
    with pytest.raises(UndoError, match="Geri Dönüşüm Kutusu"):
        store.undo_last("s1")
    store.undo_last("s1")
    assert not earlier.exists()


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
