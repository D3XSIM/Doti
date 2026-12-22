from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from neurox.core import paths
from neurox.core.paths import display_path, fold, is_protected, known_folder, resolve_path
from neurox.tools.base import ToolError


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Gerçek ev klasörünün yerine; Masaüstü OneDrive'a taşınmış gibi durur."""
    root = Path(os.path.realpath(tmp_path)) / "Ali"
    places = {name: root / fallback for name, (_, fallback) in paths._KNOWN_FOLDERS.items()}
    places["Masaüstü"] = root / "OneDrive" / "Desktop"
    for place in places.values():
        place.mkdir(parents=True)
    monkeypatch.setattr(paths, "known_folder", places.__getitem__)
    monkeypatch.setenv("USERPROFILE", str(root))
    return root


@pytest.fixture
def cwd(home: Path) -> Path:
    folder = home / "calisma"
    folder.mkdir()
    return folder


@pytest.mark.parametrize("text", ["MASAÜSTÜ", "masaüstü", "Masaustu", "masau\u0308stu\u0308"])
def test_fold_ignores_case_and_diacritics(text: str) -> None:
    assert fold(text) == "masaustu"


def test_fold_handles_turkish_i() -> None:
    assert fold("İNDİRİLENLER") == fold("INDIRILENLER") == fold("ındirilenler") == "indirilenler"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Masaüstü/a.txt", r"OneDrive\Desktop\a.txt"),
        (r"MASAUSTU\a.txt", r"OneDrive\Desktop\a.txt"),
        ('"Desktop\\a.txt"', r"OneDrive\Desktop\a.txt"),
        ("İNDİRİLENLER", "Downloads"),
        ("belgelerim/iş/x.md", r"Documents\iş\x.md"),
        ("Müzik", "Music"),
        ("~/x", "x"),
        ("ev", ""),
        ("~/Masaüstü/a.txt", r"OneDrive\Desktop\a.txt"),
        ("%USERPROFILE%/x", "x"),
        (r"Belgeler\..\x", "x"),
        ("proje/x.txt", r"calisma\proje\x.txt"),
        (".", "calisma"),
    ],
)
def test_resolves(home: Path, cwd: Path, text: str, expected: str) -> None:
    assert resolve_path(text, cwd) == home / expected


def test_localized_folder_name_in_absolute_path(home: Path, cwd: Path) -> None:
    assert resolve_path(f"{home}\\Masaüstü\\a.txt", cwd) == home / "OneDrive/Desktop/a.txt"
    assert resolve_path(f"{home}\\ev\\a.txt", cwd) == home / "ev/a.txt"
    (home / "Masaüstü").mkdir()
    assert resolve_path(f"{home}\\Masaüstü\\a.txt", cwd) == home / "Masaüstü/a.txt"


def test_alias_beats_local_folder_unless_dot_slash(home: Path, cwd: Path) -> None:
    (cwd / "Masaüstü").mkdir()
    assert resolve_path("Masaüstü/a", cwd) == home / "OneDrive/Desktop/a"
    assert resolve_path("./Masaüstü/a", cwd) == cwd / "Masaüstü/a"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "  ",
        "CON",
        "nul.txt",
        "a/COM1/b",
        "lpt9.log",
        r"\\.\PhysicalDrive0",
        r"\\?\C:\x",
        "//?/C:/x",
        r"\\localhost\c$\x",
        "a.txt:gizli",
        r"C:\a.txt::$DATA",
        "a.txt.",
        "klasör /x",
        "...",
        "a*b",
        "a?b",
        "a|b",
        "a\x00b",
        "C:a.txt",
        "%YOK_BOYLE_BIR_SEY%/a",
    ],
)
def test_rejects(cwd: Path, text: str) -> None:
    with pytest.raises(ToolError):
        resolve_path(text, cwd)


def test_junction_is_resolved_even_for_missing_file(home: Path, cwd: Path) -> None:
    secret = home / "gizli"
    secret.mkdir()
    link = ["cmd", "/c", "mklink", "/J", str(cwd / "masum"), str(secret)]
    subprocess.run(link, check=True, stdout=subprocess.DEVNULL)
    assert resolve_path("masum/yeni/a.txt", cwd) == secret / "yeni/a.txt"


def test_display_path_round_trips(home: Path, cwd: Path) -> None:
    for path, shown in [
        (home / "OneDrive/Desktop/notlar.txt", r"Masaüstü\notlar.txt"),
        (home / "OneDrive/Desktop", "Masaüstü"),
        (home / "x/y", r"~\x\y"),
    ]:
        assert display_path(path) == shown
        assert resolve_path(shown, cwd) == path
    assert display_path(Path(r"C:\Windows\x")) == r"C:\Windows\x"


def test_protected(home: Path) -> None:
    assert is_protected(home)
    assert is_protected(home.parent)
    assert is_protected(home / "Documents")
    assert is_protected(Path("C:\\"))
    assert not is_protected(home / "Documents" / "a")


def test_real_known_folder_is_absolute() -> None:
    assert known_folder("Masaüstü").is_absolute()
