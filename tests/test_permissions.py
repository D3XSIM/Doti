import os
from pathlib import Path

import pytest

from neurox.core.config import PermissionRules, home_dir
from neurox.core.paths import resolve_path
from neurox.core.permissions import Mode, PermissionEngine, Rule, Verdict
from neurox.tools.base import Action, ActionKind

ALLOW, ASK, DENY = Verdict.ALLOW, Verdict.ASK, Verdict.DENY
HOME = Path.home()
DESKTOP = resolve_path("Masaüstü", HOME)


def engine(tmp_path, mode=Mode.NORMAL, local_only=(), **rules):
    return PermissionEngine(PermissionRules(**rules), tmp_path, mode, local_only)


def verdict(eng, kind, target, cloud=False):
    return eng.decide([Action(kind, str(target), "")], cloud=cloud).verdict


# Plandaki izin tablosunun her hücresi.
TABLE = [
    (Mode.PLAN, dict(READ=ALLOW, SEARCH=ALLOW, WRITE=DENY, APP=DENY, DELETE=DENY, COMMAND=DENY, INPUT=DENY)),
    (Mode.NORMAL, dict(READ=ALLOW, SEARCH=ALLOW, WRITE=ASK, APP=ASK, DELETE=ASK, COMMAND=ASK, INPUT=ASK)),
    (Mode.EDITS, dict(READ=ALLOW, SEARCH=ALLOW, WRITE=ALLOW, APP=ALLOW, DELETE=ASK, COMMAND=ASK, INPUT=ASK)),
    (
        Mode.BYPASS,
        dict(READ=ALLOW, SEARCH=ALLOW, WRITE=ALLOW, APP=ALLOW, DELETE=ALLOW, COMMAND=ALLOW, INPUT=ALLOW),
    ),
]


@pytest.mark.parametrize(("mode", "kind", "want"), [(m, k, v) for m, row in TABLE for k, v in row.items()])
def test_mode_table(tmp_path, mode, kind, want):
    target = "git status" if kind == "COMMAND" else tmp_path / "not.txt"
    assert verdict(engine(tmp_path, mode), ActionKind[kind], target) is want


def test_edits_mode_only_covers_known_folders(tmp_path):
    eng = engine(tmp_path, Mode.EDITS)
    assert verdict(eng, ActionKind.WRITE, DESKTOP / "a.txt") is ALLOW
    assert verdict(eng, ActionKind.WRITE, r"D:\başka\a.txt") is ASK
    assert verdict(eng, ActionKind.WRITE, tmp_path / ".git" / "hooks" / "pre-commit") is ASK
    assert verdict(eng, ActionKind.WRITE, tmp_path / ".env") is ASK
    startup = HOME / r"AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\x.bat"
    assert verdict(eng, ActionKind.WRITE, startup) is ASK


@pytest.mark.parametrize("path", [HOME / ".ssh" / "id_rsa", Path("C:/proje/.env"), Path("C:/x/sunucu.pem")])
def test_secret_files_are_asked_even_for_reading(tmp_path, path):
    eng = engine(tmp_path)
    assert verdict(eng, ActionKind.READ, path) is ASK
    assert eng.suggest_rules([Action(ActionKind.READ, str(path), "")]) == []


def test_deny_rule_beats_everything(tmp_path):
    eng = engine(tmp_path, Mode.BYPASS, allow=["Yaz(**)"], deny=["Yaz(Masaüstü/**)", "Komut(git push*)"])
    assert verdict(eng, ActionKind.WRITE, DESKTOP / "a.txt") is DENY
    assert verdict(eng, ActionKind.WRITE, tmp_path / "a.txt") is ALLOW
    for command in ("git push", "GIT PUSH origin", "echo a; git push", "cd x && git push -f", "& {git push}"):
        assert verdict(eng, ActionKind.COMMAND, command) is DENY, command


def test_ask_rule_beats_allow_rule(tmp_path):
    eng = engine(tmp_path, allow=["Yaz(**)"], ask=["Yaz(Masaüstü/**)"])
    assert verdict(eng, ActionKind.WRITE, DESKTOP / "a.txt") is ASK
    assert verdict(eng, ActionKind.WRITE, tmp_path / "a.txt") is ALLOW


def test_allow_rules_for_paths(tmp_path):
    eng = engine(tmp_path, allow=["Yaz(Masaüstü/**)", "Yaz(veri/*.txt)"])
    assert verdict(eng, ActionKind.WRITE, DESKTOP / "alt" / "a.txt") is ALLOW
    assert verdict(eng, ActionKind.WRITE, str(DESKTOP) + "2\\a.txt") is ASK
    assert verdict(eng, ActionKind.WRITE, tmp_path / "veri" / "a.txt") is ALLOW
    assert verdict(eng, ActionKind.WRITE, tmp_path / "veri" / "alt" / "a.txt") is ASK
    assert verdict(eng, ActionKind.DELETE, DESKTOP / "a.txt") is ASK


def test_wildcard_command_rule_does_not_cover_compound_commands(tmp_path):
    eng = engine(tmp_path, allow=["Komut(git status *)", "Komut(dir)"])
    assert verdict(eng, ActionKind.COMMAND, "git status -s") is ALLOW
    assert verdict(eng, ActionKind.COMMAND, "git status") is ALLOW
    assert verdict(eng, ActionKind.COMMAND, "dir") is ALLOW
    bad = [
        "git status; calc",
        "git status | iex",
        "git status $(calc)",
        "git status\ncalc",
        "git status & calc",
    ]
    for command in [*bad, "dir; calc", "git statusx", "git status > C:\\x"]:
        assert verdict(eng, ActionKind.COMMAND, command) is ASK, command


def test_web_content_makes_saved_command_rules_ask_again(tmp_path):
    eng = engine(tmp_path, allow=["Komut(git status)", "Yaz(Masaüstü/**)"])
    eng.tainted = True
    assert verdict(eng, ActionKind.COMMAND, "git status") is ASK
    assert verdict(eng, ActionKind.WRITE, DESKTOP / "a.txt") is ALLOW
    eng.mode = Mode.BYPASS
    assert verdict(eng, ActionKind.COMMAND, "git status") is ALLOW


BLOCKED = [
    "format D:", "format.com /q D:", "Format-Volume -DriveLetter D", "diskpart /s x.txt", "bcdedit /set x",
    r"Remove-Item C:\ -Recurse -Force", r"rm -r -fo C:\*", "del /s /q C:\\", r"rd /s /q C:\Windows",
    r'Remove-Item "C:\Windows\System32" -Recurse', f'Remove-Item "{HOME}" -Recurse', f"rm {HOME}\\* -Recurse",
    "Remove-Item $env:USERPROFILE -Recurse", "Remove-Item $HOME -Recurse", "rm ~ -r", r"rm ~\* -r",
    r"Remove-Item $env:USERPROFILE\Desktop -Recurse", f'Remove-Item "{DESKTOP}\\*"',
    r"cd C:\; Remove-Item * -Recurse", r"cd C:\Windows; rm *", r"Get-ChildItem C:\ | Remove-Item -Recurse",
    r'cmd /c "rd /s /q C:\"', r'cmd /c "del /s /q C:\*"', r'powershell -Command "Remove-Item C:\ -Recurse"',
    "$x='C:\\'; Remove-Item $x -Recurse", "Remove-Item $hedef -Recurse", "R`emove-Item C:\\ -Recurse",
    r"[IO.Directory]::Delete('C:\Users', $true)", "python -c \"import shutil; shutil.rmtree('C:/')\"",
    f"python -c \"import shutil; shutil.rmtree(r'{HOME}')\"", r"rm C:\Us*rs -r",
    "vssadmin delete shadows /all",
    "powershell -enc UgBlAG0AbwB2AGUALQBJAHQAZQBtAA==",
    "iex ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('eA==')))",
    "cmdkey /list", "neurox anahtar liste", r"Remove-Item Microsoft.PowerShell.Core\FileSystem::C:\ -Recurse",
    r"rm C:\Users\..\ -r", r"robocopy C:\bos C:\Windows /MIR",
]  # fmt: skip


@pytest.mark.parametrize("command", BLOCKED)
def test_destructive_commands_are_blocked_in_every_mode(tmp_path, command):
    for mode in Mode:
        assert verdict(engine(tmp_path, mode), ActionKind.COMMAND, command) is DENY


HARMLESS = [
    "git status", "Get-ChildItem C:\\", "dir C:\\Windows", "Get-Date -Format yyyy", "git log --format=%H",
    "Remove-Item eski.txt", r"Remove-Item .\build -Recurse", "rm *.tmp", "del rapor.txt",
    r'Remove-Item "C:\projeler\x\cikti" -Recurse', "echo 'format C: yapma'  ", "npm run format",
    'Get-ChildItem | Where-Object Name -like "*.log" | Remove-Item', "ls -e", "python -m pytest",
    r"Remove-Item $env:TEMP\deneme.txt", "Get-ChildItem *.txt -Exclude rm",
]  # fmt: skip


@pytest.mark.parametrize("command", HARMLESS)
def test_ordinary_commands_are_not_blocked(tmp_path, command):
    got = engine(tmp_path, Mode.BYPASS).decide([Action(ActionKind.COMMAND, command, "")])
    if "format C:" in command:  # tırnak içindeki örnek metin de engellenir: güvenli tarafta kalan yanılgı
        assert got.verdict is DENY
    else:
        assert got.verdict is ALLOW, got.reason


def test_command_folder_is_part_of_the_check(tmp_path):
    eng = engine(tmp_path, Mode.BYPASS, local_only=[str(tmp_path / "Ozel")])
    for folder in ("C:\\", r"C:\Windows", HOME, DESKTOP):
        action = Action(ActionKind.COMMAND, "Remove-Item * -Recurse", "", cwd=Path(folder))
        assert eng.decide([action]).verdict is DENY, folder
    assert eng.decide([Action(ActionKind.COMMAND, "rm *", "", cwd=tmp_path)]).verdict is ALLOW
    read = Action(ActionKind.COMMAND, "type a.txt", "", cwd=tmp_path / "Ozel")
    assert eng.decide([read], cloud=True).verdict is DENY


def test_urls_are_asked_after_web_content(tmp_path):
    eng = engine(tmp_path, Mode.EDITS)
    assert verdict(eng, ActionKind.APP, "https://ornek.com/?q=1") is ALLOW
    eng.tainted = True
    assert verdict(eng, ActionKind.APP, "https://ornek.com/?q=1") is ASK
    assert verdict(eng, ActionKind.APP, "Hesap Makinesi") is ALLOW


def test_own_data_is_protected(tmp_path):
    eng = engine(tmp_path, Mode.BYPASS)
    settings = home_dir() / "ayarlar.json"
    assert verdict(eng, ActionKind.WRITE, settings) is DENY
    assert verdict(eng, ActionKind.DELETE, settings) is DENY
    assert verdict(eng, ActionKind.COMMAND, f'Set-Content "{settings}" x') is DENY
    assert verdict(eng, ActionKind.COMMAND, r"notepad $env:LOCALAPPDATA\NeuroX\v3\ayarlar.json") is DENY


@pytest.mark.parametrize(
    "path", ["C:\\", HOME, DESKTOP, r"C:\Windows\System32", r"C:\Users", HOME / "AppData"]
)
def test_bulk_delete_is_blocked(tmp_path, path):
    assert verdict(engine(tmp_path, Mode.BYPASS), ActionKind.DELETE, path) is DENY


def test_local_only_folder_never_goes_to_cloud(tmp_path):
    secret = tmp_path / "Ozel"
    eng = engine(tmp_path, Mode.BYPASS, local_only=[str(secret)])
    read = Action(ActionKind.READ, str(secret / "a.txt"), "")
    assert eng.decide([read], cloud=False).verdict is ALLOW
    assert eng.decide([read], cloud=True).verdict is DENY
    assert verdict(eng, ActionKind.COMMAND, "type ozel\\a.txt", cloud=True) is DENY
    assert not eng.touched_local_only
    eng.note_executed([read])
    assert eng.touched_local_only


def test_recursive_read_above_local_only_folder(tmp_path):
    eng = engine(tmp_path, local_only=[str(tmp_path / "Ozel")])
    listing = Action(ActionKind.READ, str(tmp_path), "")
    search = Action(ActionKind.READ, str(tmp_path), "", recursive=True)
    assert eng.decide([listing], cloud=True).verdict is ALLOW
    assert eng.decide([search], cloud=True).verdict is DENY
    assert eng.decide([search], cloud=False).verdict is ALLOW


def test_filtered_search_leaves_local_only_to_the_tool(tmp_path):
    eng = engine(tmp_path, local_only=[str(tmp_path / "Ozel")])
    search = Action(ActionKind.READ, str(tmp_path), "", recursive=True, filtered=True)
    assert eng.decide([search], cloud=True).verdict is ALLOW
    assert not eng.may_read(tmp_path / "Ozel", cloud=True)
    assert eng.may_read(tmp_path / "Ozel", cloud=False)
    eng.note_executed([search], cloud=True)
    assert not eng.touched_local_only
    eng.note_executed([search], cloud=False)
    assert eng.touched_local_only


def test_may_read_refuses_what_would_be_asked(tmp_path):
    eng = engine(tmp_path, ask=[f"Oku({tmp_path}/sor/**)"], deny=[f"Oku({tmp_path}/yasak/**)"])
    assert eng.may_read(tmp_path / "a.txt")
    assert not eng.may_read(tmp_path / ".env")
    assert not eng.may_read(tmp_path / "sor")
    assert not eng.may_read(tmp_path / "yasak" / "alt" / "a.txt")


@pytest.mark.parametrize(
    ("rule", "blocked"),
    [
        ("{0}/proje/gizli/**", True),
        ("{0}/proje/gizli/a.txt", True),
        ("{0}/proje/**", True),
        ("{0}/**/*.docx", True),
        ("{0}/proje2/**", False),
        ("{0}/*.docx", False),
    ],
)
def test_deny_rule_below_a_folder_stops_the_whole_folder(tmp_path, rule, blocked):
    eng = engine(tmp_path, Mode.BYPASS, deny=[f"Sil({rule.format(tmp_path)})"])
    folder = Action(ActionKind.DELETE, str(tmp_path / "proje"), "", recursive=True)
    assert (eng.decide([folder]).verdict is DENY) is blocked


def test_strictest_action_wins(tmp_path):
    eng = engine(tmp_path, allow=["Yaz(**)"])
    move = [
        Action(ActionKind.WRITE, str(tmp_path / "b"), ""),
        Action(ActionKind.DELETE, str(tmp_path / "a"), ""),
    ]
    assert eng.decide(move).verdict is ASK
    move.append(Action(ActionKind.DELETE, "C:\\", ""))
    assert eng.decide(move).verdict is DENY


def test_suggested_rules_cover_the_action(tmp_path):
    eng = engine(tmp_path)
    write = Action(ActionKind.WRITE, str(DESKTOP / "a.txt"), "")
    rules = eng.suggest_rules([write])
    assert [str(r) for r in rules] == ["Yaz(Masaüstü/**)"]
    eng.allow_for_session(rules)
    assert eng.decide([write]).verdict is ALLOW
    assert Rule.parse(str(rules[0])) == rules[0]
    assert eng.suggest_rules([Action(ActionKind.DELETE, str(tmp_path / "a"), "")]) == []
    assert eng.suggest_rules([Action(ActionKind.COMMAND, "rm *.tmp", "")]) == []


@pytest.mark.parametrize("text", ["", "Yaz", "Yaz()", "Uçur(x)", "Yaz Masaüstü"])
def test_bad_rules_are_rejected(text):
    with pytest.raises(ValueError):
        Rule.parse(text)


def test_paths_are_compared_case_insensitively(tmp_path):
    eng = engine(tmp_path, deny=[f"Oku({tmp_path}/Gizli/**)"])
    assert verdict(eng, ActionKind.READ, str(tmp_path / "GIZLI" / "a").swapcase()) is DENY
    assert os.path.normcase("A") == "a"
