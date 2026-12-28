"""Kaynaktan çalışan Doti Python'u, kurulu Doti kendi programlarını başlatır."""

import ast
import ctypes
import runpy
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from doti import installed
from doti.core import program
from doti.core.store import Job, Store

FOLDER = r"C:\Programs\Doti"


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    # Kilitler gerçekten açık duran Doti'ninkilerle karışmasın.
    monkeypatch.setattr(program, "RUNNING", f"{tmp_path.name}-acik")
    monkeypatch.setattr(program, "INSTALLING", f"{tmp_path.name}-kuruluyor")

    def as_program(name):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", rf"{FOLDER}\{name}.exe")

    yield as_program
    program.let_setup_in()


def test_installed_doti_starts_its_own_programs(frozen):
    for name in (program.CONSOLE, program.WINDOW):
        frozen(name)
        assert str(program.own_folder()) == FOLDER
        # Görev saatinde konsol penceresi açılmamalı.
        assert program.job_command(7) == [rf"{FOLDER}\doti-pencere.exe", "gorev", "calistir", "7"]
        assert program.open_command("kod", "a.txt", "C:\\") == [
            rf"{FOLDER}\doti.exe",
            "--ac",
            "a.txt",
            "C:\\",
        ]


@pytest.mark.parametrize(
    ("name", "arguments", "started"),
    [
        ("doti", [], "cli"),
        ("doti", ["-p", "selam"], "cli"),
        ("doti-pencere", [], "gui"),
        ("Doti-Pencere", ["--klasor", "x"], "gui"),
        ("doti-pencere", ["gorev", "calistir", "7"], "cli"),
    ],
)
def test_each_program_starts_its_own_part(frozen, monkeypatch, name, arguments, started):
    calls = []
    monkeypatch.setattr("doti.cli.main.main", lambda: calls.append("cli"))
    monkeypatch.setattr("doti.gui.app.main", lambda: calls.append("gui"))
    frozen(name)
    monkeypatch.setattr(sys, "argv", [name, *arguments])
    installed.main()
    assert calls == [started]


def test_reason_reaches_the_waiting_doti():
    run = subprocess.run(
        [sys.executable, installed.__file__, program.OPEN, r"C:\yok\boyle.txt", "C:\\"], capture_output=True
    )
    assert run.returncode == 1
    assert run.stderr.decode() in [ctypes.FormatError(code).rstrip(".") for code in (2, 3)]


def test_entry_script_runs_by_itself(monkeypatch):
    """PyInstaller dosyayı modül olarak değil, betik olarak çalıştırır."""
    monkeypatch.setattr(sys, "argv", ["doti", "--version"])
    with pytest.raises(SystemExit) as end:
        runpy.run_path(installed.__file__, run_name="__main__")
    assert end.value.code == 0


def test_started_programs_do_not_inherit_the_package():
    """PyInstaller'ın DLL klasörü alt sürece geçseydi açılan programlar Doti'nin DLL'lerini yüklerdi."""
    code = (
        "import ctypes, os; from doti import installed; k = ctypes.windll.kernel32\n"
        "k.SetDllDirectoryW(r'C:\\Windows'); os.environ['_PYI_ARCHIVE_FILE'] = 'x'\n"
        "installed._drop_package_traces()\n"
        "print(k.GetDllDirectoryW(0, None), [n for n in os.environ if n.startswith('_PYI')])"
    )
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert run.stdout.split() == ["1", "[]"]  # yalnızca metin sonu: klasör yok


def test_setup_can_see_that_doti_is_running(frozen, monkeypatch):
    seen = []
    monkeypatch.setattr("doti.gui.app.main", lambda: seen.append(program.is_held(program.RUNNING)))
    frozen("doti-pencere")
    assert not program.is_held(program.RUNNING)
    monkeypatch.setattr(sys, "argv", ["doti-pencere"])
    installed.main()
    assert seen == [True]
    program.let_setup_in()  # kapanırken başlattığı kurulum onu açık sanmaz
    assert not program.is_held(program.RUNNING)


def test_setup_recipe_knows_the_same_words():
    recipe = (Path(__file__).parent.parent / "paket" / "kurulum.iss").read_text("utf-8-sig")
    assert f"AppMutex={program.RUNNING}\n" in recipe
    assert f"SetupMutex={program.INSTALLING}\n" in recipe
    assert recipe.count(f'doti-pencere.exe"; Parameters: "{program.UPDATED}"') == 2
    assert "{param:YENIDENAC|0}') = '1'" in recipe


def test_unfinished_setup_leaves_the_old_version_working():
    """Eski kitaplıklar, yenileri ve programlar yazıldıktan sonra silinir."""
    folder = Path(__file__).parent.parent / "paket"
    recipe = (folder / "kurulum.iss").read_text("utf-8-sig")
    assert "[InstallDelete]" not in recipe
    libraries, programs = recipe.index('Excludes: "\\*.exe"'), recipe.index("dist\\Doti\\*.exe")
    assert libraries < programs
    assert "Step = ssPostInstall" in recipe and "'_internal-{#Surum}'" in recipe
    assert 'contents_directory=f"_internal-{__version__}"' in (folder / "doti.spec").read_text("utf-8")


def test_job_that_meets_an_installation_is_not_lost(frozen, monkeypatch):
    store = Store()
    number = store.add_job(Job("haberler", Path("C:/"), "plan", "yerel", "", datetime(2030, 1, 1), "bir kez"))
    monkeypatch.setattr(installed, "_tell", lambda text: pytest.fail("görev pencere açmamalı"))
    frozen("doti-pencere")
    lock = ctypes.windll.kernel32.CreateMutexW(None, False, program.INSTALLING)
    monkeypatch.setattr(sys, "argv", ["doti-pencere", "gorev", "calistir", str(number)])
    try:
        with pytest.raises(SystemExit):
            installed.main()
    finally:
        ctypes.windll.kernel32.CloseHandle(lock)
    assert [each.outcome for each in store.unseen_jobs()] == ["Çalışmadı: Doti o sırada güncelleniyordu."]


def test_doti_does_not_open_while_it_is_being_installed(frozen, monkeypatch):
    """Kullandığı dosyalar değiştirilemez, kurulum yarım kalırdı."""
    opened, told = [], []
    monkeypatch.setattr("doti.gui.app.main", lambda: opened.append(sys.argv[1:]))
    monkeypatch.setattr(installed, "_tell", told.append)
    frozen("doti-pencere")
    lock = ctypes.windll.kernel32.CreateMutexW(None, False, program.INSTALLING)
    try:
        monkeypatch.setattr(sys, "argv", ["doti-pencere"])
        with pytest.raises(SystemExit):
            installed.main()
        assert opened == [] and "güncelleniyor" in told[0]
        # Kurulumun kendisi, bitmek üzereyken açar.
        monkeypatch.setattr(sys, "argv", ["doti-pencere", program.UPDATED, "--klasor", "x"])
        installed.main()
    finally:
        ctypes.windll.kernel32.CloseHandle(lock)
    assert opened == [["--klasor", "x"]] and len(told) == 1


@pytest.mark.parametrize(("arguments", "with_keys"), [([], False), (["anahtarlar"], True)])
def test_uninstaller_cleans_windows_records(frozen, monkeypatch, arguments, with_keys):
    asked = []
    monkeypatch.setattr("doti.app.manage.forget_windows_records", lambda **options: asked.append(options))
    frozen("doti")
    monkeypatch.setattr(sys, "argv", ["doti", program.FORGET, *arguments])
    with pytest.raises(SystemExit) as end:
        installed.main()
    assert end.value.code is None and asked == [{"with_keys": with_keys}]


def test_records_are_not_deleted_while_doti_runs(frozen, monkeypatch):
    """Modelin çalıştıracağı komut Doti açıkken gelir; kaldırıcı Doti'yi önce kapattırır."""
    asked = []
    monkeypatch.setattr("doti.app.manage.forget_windows_records", lambda **options: asked.append(options))
    frozen("doti")
    monkeypatch.setattr(sys, "argv", ["doti", program.FORGET, "anahtarlar"])
    lock = ctypes.windll.kernel32.CreateMutexW(None, False, program.RUNNING)
    try:
        with pytest.raises(SystemExit) as end:
            installed.main()
    finally:
        ctypes.windll.kernel32.CloseHandle(lock)
    assert end.value.code == "Doti açıkken çalışmaz." and asked == []


def test_every_child_process_gets_its_own_input():
    """Penceresiz programın girdisi geçersiz olabilir; onu miras alan süreç hiç açılmaz (WinError 6)."""
    missing = []
    for file in Path(program.__file__).parents[1].rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text("utf-8"))):
            if not isinstance(node, ast.Call) or ast.unparse(node.func) not in _STARTERS:
                continue
            if not {"stdin", "input", None} & {option.arg for option in node.keywords}:
                missing.append(f"{file.name}:{node.lineno}")
    assert missing == []


_STARTERS = {"subprocess.run", "subprocess.Popen", "job.start"}
