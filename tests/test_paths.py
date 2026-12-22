from __future__ import annotations

import _winapi
import os
import subprocess
from pathlib import Path

import pytest

from neurox.core import paths
from neurox.core.paths import display_path, fold, is_protected, known_folder, resolve_entry, resolve_path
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
        ("~", ""),
        ("ev/a.txt", r"calisma\ev\a.txt"),
        ("home", r"calisma\home"),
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


@pytest.mark.parametrize("value", ["sk-ant-gizli_1", "/gizli+anahtar=", r"C:\a;Password=gizli"])
def test_only_folder_variables_are_expanded(cwd: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("BIR_ANAHTAR", value)
    # Yolun ortasında da hata: olduğu gibi kalsaydı o klasörü koruyan kural sessizce işlemezdi.
    for text in ("%BIR_ANAHTAR%", "a/%BIR_ANAHTAR%/b", "a_%bir_anahtar%.txt"):
        with pytest.raises(ToolError, match=r"(?i)%BIR_ANAHTAR%") as error:
            resolve_path(text, cwd)
        assert "gizli" not in str(error.value)
    assert resolve_path("a/%BOYLE_BIR_SEY_YOK%", cwd) == cwd / "a" / "%BOYLE_BIR_SEY_YOK%"


def test_folder_variables(home: Path, cwd: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    drive, folder = os.path.splitdrive(home)
    for name, value in [("HOMEDRIVE", drive), ("HOMEPATH", folder), ("PROJELER", home.as_posix())]:
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("USERNAME", home.name)
    for text in ("%HOMEDRIVE%%HOMEPATH%/x", "%projeler%/x", f"{home.parent}/%USERNAME%/x"):
        assert resolve_path(text, cwd) == home / "x"
    for name in ("COMPUTERNAME", "USERDOMAIN"):
        monkeypatch.setenv(name, "EV-PC")
        assert resolve_path(f"Yedek/%{name}%/a", cwd) == cwd / "Yedek" / "EV-PC" / "a"


def test_junction_is_resolved_even_for_missing_file(home: Path, cwd: Path) -> None:
    secret = home / "gizli"
    secret.mkdir()
    link = ["cmd", "/c", "mklink", "/J", str(cwd / "masum"), str(secret)]
    subprocess.run(link, check=True, stdout=subprocess.DEVNULL)
    assert resolve_path("masum/yeni/a.txt", cwd) == secret / "yeni/a.txt"


def test_entry_is_the_link_itself_but_its_folder_is_resolved(home: Path, cwd: Path) -> None:
    target = home / "asil"
    (target / "ic").mkdir(parents=True)
    _winapi.CreateJunction(str(target), str(cwd / "link"))
    (home / "yok").mkdir()
    _winapi.CreateJunction(str(home / "yok"), str(cwd / "kopuk"))
    (home / "yok").rmdir()
    assert resolve_path("link", cwd) == target
    assert resolve_entry("link", cwd) == cwd / "link"
    assert resolve_entry("link\\", cwd) == cwd / "link"
    assert resolve_entry("kopuk", cwd) == cwd / "kopuk"
    assert resolve_entry("link/ic", cwd) == target / "ic"
    assert resolve_entry("Masaüstü", cwd) == home / "OneDrive" / "Desktop"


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


def test_known_folder_that_is_a_link_is_protected(home: Path) -> None:
    (home / "Music").rmdir()
    (home / "baska").mkdir()
    _winapi.CreateJunction(str(home / "baska"), str(home / "Music"))
    assert is_protected(home / "Music")
    assert is_protected(home / "baska")


def test_real_known_folder_is_absolute() -> None:
    assert known_folder("Masaüstü").is_absolute()
