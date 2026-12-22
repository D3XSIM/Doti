from __future__ import annotations

from pathlib import Path

import pytest

from neurox.core.undo import UndoStore
from neurox.tools import apps
from neurox.tools.apps import App, OpenArgs, OpenTool
from neurox.tools.base import ActionKind, ToolContext, ToolError

TOOL = OpenTool()
FOLDER = "shell:AppsFolder\\"
INSTALLED = [
    App("Google Chrome", FOLDER + "Chrome"),
    App("Chrome Uzaktan Masaüstü", FOLDER + "Crd"),
    App("Paint", FOLDER + "Paint"),
    App("Paint 3D", FOLDER + "Paint3D"),
    App("Word", FOLDER + "Word"),
    App("Visual Studio Code", FOLDER + "Code"),
    App("WhatsApp", FOLDER + "WhatsApp"),
    App("İşlem Günlüğü", FOLDER + "Islem"),
    App("Kopya", FOLDER + "Bir"),
    App("Kopya", FOLDER + "Iki"),
]


@pytest.fixture(autouse=True)
def launched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Hiçbir test gerçekten bir şey açmaz."""
    calls: list[str] = []
    monkeypatch.setattr(apps, "launch", calls.append)
    monkeypatch.setattr(apps, "installed_apps", lambda: INSTALLED)
    monkeypatch.setattr(apps, "visible_windows", lambda: {1: "Eski"})
    monkeypatch.setattr(apps, "foreground_window", lambda: 1)
    monkeypatch.setattr(apps, "WINDOW_WAIT_SECONDS", 0.05)
    return calls


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(tmp_path.resolve(), UndoStore(tmp_path / "geri-al"))


def describe(ctx: ToolContext, text: str) -> tuple[ActionKind, str, Path | None]:
    (action,) = TOOL.describe(OpenArgs(hedef=text), ctx)
    return action.kind, action.target, action.cwd


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("Hesap Makinesi", "Hesap Makinesi"),
        ("NOT DEFTERİ", "Not Defteri"),
        ("gorev yoneticisi", "Görev Yöneticisi"),
        ("ayarlar", "Ayarlar"),
        ("Dosya Gezgini", "Dosya Gezgini"),
        ("paint", "Paint"),
        ("chrome", "Google Chrome"),
        ("visual studio", "Visual Studio Code"),
        ("whats app", "WhatsApp"),
        ("İŞLEM GÜNLÜĞÜ", "İşlem Günlüğü"),
        ("whatsap", "WhatsApp"),
        (FOLDER + "Iki", "Kopya"),
    ],
)
def test_finds_app(ctx: ToolContext, text: str, label: str) -> None:
    assert describe(ctx, text) == (ActionKind.APP, label, None)


def test_builtin_uses_full_path(ctx: ToolContext) -> None:
    (ctx.cwd / "calc.exe").touch()
    (action,) = TOOL.describe(OpenArgs(hedef="calc"), ctx)
    assert action.detail.lower().endswith(r"windows\system32\calc.exe")


def test_ambiguous_and_unknown_names_are_refused(ctx: ToolContext) -> None:
    with pytest.raises(ToolError, match="Google Chrome, Chrome Uzaktan"):
        apps.find_app("chrome", INSTALLED)
    with pytest.raises(ToolError, match=r"AppsFolder\\Bir, .*AppsFolder\\Iki"):
        describe(ctx, "kopya")
    with pytest.raises(ToolError, match="bulunamadı"):
        describe(ctx, "photoshop")


@pytest.mark.parametrize("name", ["kur.EXE", "a.bat", "a.ps1", "a.lnk", "a.url", "a.reg", "a.hta"])
def test_executables_are_commands(ctx: ToolContext, name: str) -> None:
    path = ctx.cwd / name
    path.touch()
    assert describe(ctx, name) == describe(ctx, str(path)) == (ActionKind.COMMAND, str(path), ctx.cwd)


def test_document_folder_and_missing_path(ctx: ToolContext) -> None:
    (ctx.cwd / "rapor.pdf").touch()
    (ctx.cwd / "foto.exe").mkdir()
    assert describe(ctx, "rapor.pdf") == (ActionKind.APP, str(ctx.cwd / "rapor.pdf"), None)
    assert describe(ctx, r".\foto.exe") == (ActionKind.APP, str(ctx.cwd / "foto.exe"), None)
    with pytest.raises(ToolError, match="Bulunamadı"):
        describe(ctx, r"yok\a.pdf")


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("https://www.google.com/search?q=a", "https://www.google.com/search?q=a"),
        ("www.trt.net.tr", "https://www.trt.net.tr"),
        ("youtube.com", "https://youtube.com"),
        ("ms-settings:bluetooth", "ms-settings:bluetooth"),
    ],
)
def test_urls(ctx: ToolContext, text: str, url: str) -> None:
    assert describe(ctx, text) == (ActionKind.APP, url, None)


@pytest.mark.parametrize(
    "text",
    [
        "file:///C:/Windows/System32/cmd.exe",
        "javascript:alert(1)",
        "shell:startup",
        "search-ms:query=x",
        "https://",
        "https://google.com@kotu.example/",
        "ms-settings:x?y=z",
        "",
    ],
)
def test_other_addresses_are_refused(ctx: ToolContext, text: str) -> None:
    with pytest.raises(ToolError):
        describe(ctx, text)


async def test_reports_only_what_was_seen(
    ctx: ToolContext, launched: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await TOOL.run(OpenArgs(hedef="paint"), ctx)
    assert launched == [FOLDER + "Paint"]
    assert "doğrulanamadı" in result.text

    snapshots = iter([{1: "Eski"}, {1: "Eski", 2: "Adsız - Paint"}])
    monkeypatch.setattr(apps, "visible_windows", lambda: next(snapshots))
    monkeypatch.setattr(apps, "_process_name", lambda _: "mspaint.exe")
    result = await TOOL.run(OpenArgs(hedef="paint"), ctx)
    assert "'Adsız - Paint' (mspaint.exe)" in result.text


async def test_launch_failure_is_an_error(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_: str) -> None:
        raise OSError("olmadı")

    monkeypatch.setattr(apps, "launch", fail)
    with pytest.raises(ToolError, match="Açılamadı: Paint"):
        await TOOL.run(OpenArgs(hedef="paint"), ctx)


def test_uninstallers_are_not_offered() -> None:
    merged = apps._merge(
        [App("Node.js", "a"), App("Uninstall Node.js", "b")], [App("node.js", "c"), App("X Kaldır", "d")]
    )
    assert merged == [App("Node.js", "a")]
