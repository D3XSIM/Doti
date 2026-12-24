"""Dosya Gezgini'nde görünen adın arkasındaki dosya. Gerçek Gezgin'e sorulmaz."""

import time

import pytest

from neurox.desktop import shell


@pytest.fixture
def folder(tmp_path, monkeypatch):
    (tmp_path / "kur").mkdir()
    for name in ("kur.exe", "kurulum.txt", "not.txt"):
        (tmp_path / name).touch()
    monkeypatch.setattr(shell, "_open_folders", lambda handle: [tmp_path, tmp_path / "yok"])
    return tmp_path


def test_every_file_shown_with_that_name_is_found(folder):
    found = shell.files_named(1, "CabinetWClass", "kur")
    assert found == {folder / "kur": True, folder / "kur.exe": False}
    assert shell.files_named(1, "CabinetWClass", "not.txt") == {folder / "not.txt": False}
    assert shell.files_named(1, "CabinetWClass", "başka") == {}


def test_icons_on_the_desktop_are_looked_up_in_the_desktop_folders(tmp_path, monkeypatch):
    (tmp_path / "Desktop").mkdir()
    (tmp_path / "Desktop" / "oyun.lnk").touch()
    monkeypatch.setenv("PUBLIC", str(tmp_path))
    monkeypatch.setattr(shell, "known_folder", lambda name: tmp_path)
    assert shell.files_named(1, "Progman", "oyun") == {tmp_path / "Desktop" / "oyun.lnk": False}


def test_folder_that_does_not_answer_counts_as_unknown(folder, monkeypatch):
    monkeypatch.setattr(shell, "_SECONDS", 0.05)
    monkeypatch.setattr(shell, "_named", lambda *_: time.sleep(0.5))
    started = time.monotonic()
    assert shell.files_named(1, "CabinetWClass", "kur") == {}
    assert time.monotonic() - started < 0.4
