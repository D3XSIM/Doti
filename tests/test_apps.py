from __future__ import annotations

import json
from pathlib import Path

import pytest
from fake_desktop import window

from doti.core.config import PermissionRules
from doti.core.permissions import Mode, PermissionEngine, Verdict
from doti.core.undo import UndoStore
from doti.desktop import guard, windows
from doti.tools import apps
from doti.tools.apps import App, OpenArgs, OpenTool
from doti.tools.base import ActionKind, ToolContext, ToolError

TOOL = OpenTool()
REAL_LAUNCH = apps.launch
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
    monkeypatch.setattr(windows, "list_windows", lambda: [])
    monkeypatch.setattr(guard, "game_running", lambda: "")
    monkeypatch.setattr(apps, "bring_front", lambda _: True)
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
        ("winver", "Windows Hakkında"),
        ("Sistem Bilgisi", "Sistem Bilgisi"),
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


def test_known_address_is_opened_in_one_spelling(ctx: ToolContext) -> None:
    ctx.spelled = {"https://www.a.test/x/": "https://a.test/x", "https://a.com": "http://a.com"}.get
    assert describe(ctx, "https://www.a.test/x/")[1] == "https://a.test/x"
    assert describe(ctx, "a.com")[1] == "http://a.com"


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


@pytest.mark.parametrize(
    "name",
    [
        *("kur.EXE", "a.bat", "a.ps1", "a.lnk", "a.url", "a.reg", "a.hta", "rapor.pdf.scr", "a.ahk"),
        *("a.html", "a.svg", "a.xml", "a.doc", "a.xlsm", "a.ipynb", "uzantisiz"),
    ],
)
def test_what_may_run_code_is_a_command(ctx: ToolContext, name: str) -> None:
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


async def test_unreadable_file_is_not_revealed_before_the_decision(
    ctx: ToolContext, launched: list[str]
) -> None:
    ctx.may_read = lambda _: False
    path = ctx.cwd / "maas.pdf"
    missing = describe(ctx, str(path))
    with pytest.raises(ToolError, match="Bulunamadı"):
        await TOOL.run(OpenArgs(hedef=str(path)), ctx)
    path.touch()
    assert describe(ctx, str(path)) == missing == (ActionKind.APP, str(path), None)
    with pytest.raises(ToolError, match="kurulu bir uygulama"):  # yalın ad dosyanın varlığını söylemez
        describe(ctx, "maas.pdf")
    assert launched == []


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("https://www.google.com/search?q=a", "https://www.google.com/search?q=a"),
        ("www.trt.net.tr", "https://www.trt.net.tr"),
        ("youtube.com", "https://youtube.com"),
        ("mercadolivre.com.br", "https://mercadolivre.com.br"),
        ("spiegel.de", "https://spiegel.de"),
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
    monkeypatch.setattr(windows, "window", lambda handle: window(handle, "Adsız - Paint", "mspaint.exe"))
    result = await TOOL.run(OpenArgs(hedef="paint"), ctx)
    assert "'Adsız - Paint' (mspaint.exe)" in result.text


FOLDERS = {"program": "explorer.exe", "class_name": "CabinetWClass"}
OPEN = [
    window(7, "deneme", **FOLDERS),
    window(8, "resimler", **FOLDERS),
    window(9, "%40 tamamlandı", program="explorer.exe", class_name="OperationStatusWindow"),
    window(5, "Calculator", program="calculatorapp.exe"),
    window(6, "vergi.txt - Notepad", program="notepad.exe"),
]


@pytest.fixture
def brought(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Açık pencereler; dönen liste öne getirilenlerdir."""
    front: list[int] = []
    monkeypatch.setattr(windows, "list_windows", lambda: OPEN)
    monkeypatch.setattr(apps, "bring_front", lambda handle: not front.append(handle))
    return front


async def test_program_that_is_open_is_used_instead_of_a_second_window(
    ctx: ToolContext, launched: list[str], brought: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Yoksa "açık klasörde..." isteği, sonradan açılan boş pencerede yapılmaya çalışılıyordu."""
    opens, *reads = TOOL.describe(OpenArgs(hedef="dosya gezgini"), ctx)
    assert "öne getir" in opens.summary
    assert [(a.kind, a.target) for a in reads] == [
        (ActionKind.SCREEN, "explorer.exe: deneme"),
        (ActionKind.SCREEN, "explorer.exe: resimler"),
    ]
    assert len(TOOL.describe(OpenArgs(hedef="dosya gezgini", yeni=True), ctx)) == 1
    result = await TOOL.run(OpenArgs(hedef="dosya gezgini"), ctx)
    assert "zaten açık" in result.text and "«deneme», «resimler»." in result.text and result.quoted
    assert (launched, brought, ctx.new_windows) == ([], [7], [7])
    monkeypatch.setattr(apps, "bring_front", lambda _: False)
    assert "arkada" in (await TOOL.run(OpenArgs(hedef="hesap makinesi"), ctx)).text
    for args in (
        OpenArgs(hedef="dosya gezgini", yeni=True),
        OpenArgs(hedef="ayarlar"),  # tek penceresi vardır, Windows onu öne getirir
        OpenArgs(hedef="bu bilgisayar"),  # açık duran başka bir klasör onun yerine geçmez
        OpenArgs(hedef=str(ctx.cwd)),
    ):
        await TOOL.run(args, ctx)
    assert len(launched) == 4


async def test_what_is_said_about_the_open_windows_is_complete(
    ctx: ToolContext, brought: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    folders = [window(n, f"klasör {n}", minimized=n == 2, **FOLDERS) for n in range(1, 8)]
    panel = window(9, "Denetim Masası\\Programlar", **FOLDERS)
    monkeypatch.setattr(windows, "list_windows", lambda: [panel, *folders, *OPEN[3:]])
    text = (await TOOL.run(OpenArgs(hedef="dosya gezgini"), ctx)).text
    assert "«klasör 2» (simge durumunda)" in text and "ve 2 pencere daha" in text
    assert "Denetim" not in text and "klasör 6" not in text
    # Yarım kalmış "5" silinmezse 12*5 yerine 512*5 hesaplanırdı.
    assert "tus(esc)" in (await TOOL.run(OpenArgs(hedef="hesap makinesi"), ctx)).text


@pytest.mark.parametrize("mode", [Mode.NORMAL, Mode.BYPASS])
def test_names_of_open_windows_are_asked_before_they_go_to_the_cloud(
    ctx: ToolContext, brought: list[int], mode: Mode
) -> None:
    rules = PermissionRules(allow=["Uygulama(Dosya Gezgini)"])
    engine = PermissionEngine(rules, ctx.cwd, mode, [str(ctx.cwd / "gizli")])
    actions = TOOL.describe(OpenArgs(hedef="dosya gezgini"), ctx)
    assert engine.decide(actions, cloud=False).verdict is Verdict.ALLOW
    assert engine.decide(actions, cloud=True).verdict is Verdict.ASK


async def test_notepad_always_opens_a_new_window(
    ctx: ToolContext, launched: list[str], brought: list[int]
) -> None:
    """Açık belge gösterilince model "liste yaz" isteğinde bile onun içine yazıyordu."""
    ctx.new_windows.append(6)
    reads = TOOL.describe(OpenArgs(hedef="not defteri"), ctx)[1:]
    assert [a.target for a in reads] == ["notepad.exe: vergi.txt - Notepad"]
    result = await TOOL.run(OpenArgs(hedef="not defteri"), ctx)
    assert "Önceden açık pencereleri: «vergi.txt - Notepad»" in result.text
    assert (len(launched), brought, ctx.new_windows) == (1, [], [0])


@pytest.mark.parametrize(("title", "warns"), [("Adsız - Not Defteri", False), ("vergi.txt - Notepad", True)])
async def test_old_document_that_comes_back_is_mentioned(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch, title: str, warns: bool
) -> None:
    """Not Defteri açılırken önceki sekmelerini geri getirebilir."""
    snapshots = iter([{1: "Eski"}, {1: "Eski", 2: title}])
    monkeypatch.setattr(apps, "visible_windows", lambda: next(snapshots))
    monkeypatch.setattr(windows, "window", lambda handle: window(handle, title, "notepad.exe"))
    ctx.may_name = lambda target: target != "notepad.exe: vergi.txt - Notepad"
    text = (await TOOL.run(OpenArgs(hedef="not defteri"), ctx)).text
    assert ("ctrl+n" in text) is warns and "vergi" not in text
    assert ("okunması yasak" in text) is warns


async def test_windows_are_left_alone_while_a_game_runs_or_a_rule_forbids_them(
    ctx: ToolContext, launched: list[str], brought: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx.may_press = lambda target: not target.startswith("calculatorapp.exe")
    ctx.may_name = lambda target: "resimler" not in target
    assert "resimler" not in (await TOOL.run(OpenArgs(hedef="dosya gezgini"), ctx)).text
    await TOOL.run(OpenArgs(hedef="hesap makinesi"), ctx)
    assert (len(launched), brought) == (1, [7])
    ctx.may_press = ctx.may_name = lambda _: True
    monkeypatch.setattr(guard, "game_running", lambda: "FACEIT açık")
    await TOOL.run(OpenArgs(hedef="hesap makinesi"), ctx)
    assert (len(launched), brought) == (2, [7])


async def test_launch_failure_is_an_error(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_: str) -> None:
        raise OSError("olmadı")

    monkeypatch.setattr(apps, "launch", fail)
    with pytest.raises(ToolError, match="Açılamadı: Paint"):
        await TOOL.run(OpenArgs(hedef="paint"), ctx)


def test_opened_program_does_not_get_keys(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Açma adımının yerine, alt sürecin gördüğü ortamı yazan bir betik konur; bir şey açılmaz."""
    report = ctx.cwd / "çıktı.json"
    dump = "import json, os, sys; json.dump([sys.argv[1:], dict(os.environ)], open(sys.argv[1], 'w'))"
    monkeypatch.setattr(apps, "_LAUNCHER", dump)
    monkeypatch.setenv("OPENAI_API_KEY", "gizli")
    report.touch()
    REAL_LAUNCH(str(report))
    arguments, environment = json.loads(report.read_text())
    assert arguments == [str(report), str(ctx.cwd)]
    assert "OPENAI_API_KEY" not in environment
    assert "PATH" in environment

    monkeypatch.setattr(apps, "_LAUNCHER", "import sys; sys.exit('Erişim yok')")
    with pytest.raises(OSError, match=r"^Erişim yok$"):
        REAL_LAUNCH(str(report))


def test_remote_desktop_is_not_an_uninstaller() -> None:
    """Rusçada "удал" hem silme hem uzaktan demektir."""
    remote = App("Подключение к удалённому рабочему столу", "a")
    assert apps._merge([remote, App("Удалить Steam", "b"), App("卸载 X", "c")], []) == [remote]


def test_uninstallers_are_not_offered() -> None:
    merged = apps._merge(
        [App("Node.js", "a"), App("Uninstall Node.js", "b")], [App("node.js", "c"), App("X Kaldır", "d")]
    )
    assert merged == [App("Node.js", "a")]
