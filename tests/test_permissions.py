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


@pytest.mark.parametrize(
    "command",
    ["git  push", "git.exe push", "git -C . push", "git --no-pager push", "cmd /c git push", "& 'git' push",
     'powershell -c "git push"', "powershell -NoProfile -Command git push", r"C:\Git\bin\git.exe push"],
)  # fmt: skip
def test_command_deny_rule_sees_other_spellings(tmp_path, command):
    eng = engine(tmp_path, Mode.BYPASS, deny=["Komut(git push*)"])
    assert verdict(eng, ActionKind.COMMAND, command) is DENY
    assert verdict(eng, ActionKind.COMMAND, "git log push") is ALLOW


@pytest.mark.parametrize(
    ("rule", "path", "denied"),
    [
        ("Masaüstü/Gizli", DESKTOP / "Gizli" / "alt" / "a.txt", True),
        ("Masaüstü/Gizli/", DESKTOP / "Gizli", True),
        ("Masaüstü/Gizli", DESKTOP / "Gizli2" / "a.txt", False),
        ("**/.env", Path(r"C:\baska\alt\.env"), True),
        ("**/.env", Path(r"C:\.env"), True),
        ("**/.env", Path(r"C:\baska\x.env"), False),
        ("Masaüstü/**/*.docx", DESKTOP / "a.docx", True),
        ("Masaüstü/**/*.docx", DESKTOP / "a" / "b" / "c.docx", True),
        ("Masaüstü/*/a.txt", DESKTOP / "x" / "y" / "a.txt", False),
        ("*", Path(r"D:\a"), True),
    ],
)
def test_deny_rules_work_the_way_they_read(tmp_path, rule, path, denied):
    eng = engine(tmp_path, Mode.BYPASS, deny=[f"Oku({rule})"])
    assert (verdict(eng, ActionKind.READ, path) is DENY) is denied


def test_deny_rule_with_an_unknown_path_is_an_error(tmp_path):
    for rule in ("Oku(%YOKBOYLE%/**)", r"Oku(\\\\sunucu\\x)"):
        with pytest.raises(ValueError, match="çözülemedi"):
            engine(tmp_path, deny=[rule])
    engine(tmp_path, allow=["Oku(%YOKBOYLE%/**)"])


def test_allow_rule_for_a_folder_name_stays_narrow(tmp_path):
    eng = engine(tmp_path, allow=["Yaz(Masaüstü/Proje)", "Yaz(**/*.txt)"])
    assert verdict(eng, ActionKind.WRITE, DESKTOP / "Proje" / "a") is ASK
    assert verdict(eng, ActionKind.WRITE, r"D:\a.txt") is ASK
    assert verdict(eng, ActionKind.WRITE, tmp_path / "a.txt") is ALLOW


def test_file_deny_rules_also_cover_commands(tmp_path):
    rules = ["Oku(Masaüstü/Gizli)", "Oku(**/.env)", "Sil(Masaüstü/Önemli)"]
    eng = engine(tmp_path, Mode.BYPASS, deny=rules)
    for command in (f'Get-Content "{DESKTOP}\\Gizli\\a.txt"', "type .env", f"cd {DESKTOP}\\gizli; dir"):
        assert verdict(eng, ActionKind.COMMAND, command) is DENY, command
    assert verdict(eng, ActionKind.COMMAND, f'Remove-Item "{DESKTOP}\\Önemli" -Recurse') is ASK
    assert verdict(eng, ActionKind.COMMAND, "git status") is ALLOW


def test_folder_rule_does_not_cover_files_that_run_or_hold_secrets(tmp_path):
    documents = resolve_path("Belgeler", HOME)
    eng = engine(tmp_path, allow=["Yaz(~/**)", "Yaz(Belgeler/**)", "Oku(~/**)", "Yaz(Belgeler/x/.env)"])
    for path in (
        r"WindowsPowerShell\Microsoft.PowerShell_profile.ps1",
        r"p\.git\hooks\pre-commit",
        r"p\.env",
    ):
        assert verdict(eng, ActionKind.WRITE, documents / path) is ASK, path
    assert verdict(eng, ActionKind.WRITE, HOME / ".ssh" / "authorized_keys") is ASK
    assert verdict(eng, ActionKind.READ, HOME / ".ssh" / "id_rsa") is ASK
    assert verdict(eng, ActionKind.WRITE, documents / "x" / ".env") is ALLOW  # tam adıyla izinli
    assert verdict(eng, ActionKind.WRITE, documents / "a.txt") is ALLOW


@pytest.mark.parametrize("cwd", [HOME, Path("C:\\"), HOME / "AppData" / "Local"])
def test_wide_working_folder_is_not_editable(cwd):
    eng = PermissionEngine(PermissionRules(), cwd, Mode.EDITS)
    for path in (".gitconfig", ".bashrc", r"AppData\Local\Microsoft\WindowsApps\git.cmd", "not.txt", r".x\a"):
        assert verdict(eng, ActionKind.WRITE, HOME / path) is ASK, path
    assert verdict(eng, ActionKind.WRITE, DESKTOP / "a.txt") is ALLOW


@pytest.mark.parametrize(
    "path",
    [r".claude\.credentials.json", r".codex\auth.json", r"AppData\Roaming\GitHub CLI\hosts.yml",
     "rclone.conf", r"x\credentials.json", r"x\prod.env", r"x\client_secret_1.json", r"Desktop\şifreler.docx",
     r"AppData\Roaming\Microsoft\Windows\PowerShell\PSReadLine\ConsoleHost_history.txt"],
)  # fmt: skip
def test_credential_files_are_asked(tmp_path, path):
    assert verdict(engine(tmp_path), ActionKind.READ, HOME / path) is ASK


@pytest.mark.parametrize("name", ["env", "environment.md", "secretary.txt", "hosts.txt", "keyboard.txt"])
def test_ordinary_names_are_not_taken_for_credentials(tmp_path, name):
    assert verdict(engine(tmp_path), ActionKind.READ, tmp_path / name) is ALLOW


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
    # boru hattı ve bloklar
    r"Get-ChildItem C:\ -Recurse -Force | ForEach-Object { Remove-Item $_.FullName -Recurse -Force }",
    r"gci C:\Windows | % { ri $_ -Recurse -Force }", f"gci {HOME} -Recurse | ? {{ $_.Length }} | Remove-Item",
    f'Get-ChildItem "{DESKTOP}" -Recurse | ForEach-Object {{ Remove-Item $_.FullName }}',
    r"gci C:\ | % { $p = 1; Remove-Item $_ }", r"foreach ($f in gci C:\) { Remove-Item $f }",
    r"'C:\' | Remove-Item -Recurse", "Remove-Item $_.FullName", r"if (1) { cd C:\; rm * -r }",
    r"echo Ali'nin; Remove-Item C:\ -Recurse",
    # hedefi dolaylı yazılanlar
    "$d = [Environment]::GetFolderPath('Desktop'); Set-Location $d; Remove-Item * -Recurse -Force",
    "Remove-Item ([Environment]::GetFolderPath('Desktop')) -Recurse -Force",
    f"Remove-Item {HOME}\\D* -Recurse -Force", r"Remove-Item C:\Users\*\Desktop\* -Recurse -Force",
    f"Remove-Item -Path:{HOME} -Recurse -Force", r"robocopy C:\bos $HOME\Desktop /MIR",
    # onay penceresinde görünmeyecek metin
    "Get-Date #\x1b]\ncalc\n#\x07 tarih", "Get-Date # not: \rcalc", "dir \u202e",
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
    f"Remove-Item {DESKTOP}\\*.tmp", "gci .\\log | % { Remove-Item $_.FullName }", "git rm eski.txt",
    r"if (Test-Path C:\Windows) { Remove-Item .\a.txt }", "Remove-Item a.txt -Force:$true -ErrorAction Stop",
    "Get-Process | Where-Object { $_.CPU -gt 5 }", "echo Ali'nin", "dir\r\ndir", "docker rm kutu",
]  # fmt: skip


@pytest.mark.parametrize("command", HARMLESS)
def test_ordinary_commands_are_not_blocked(tmp_path, command):
    got = engine(tmp_path, Mode.BYPASS).decide([Action(ActionKind.COMMAND, command, "")])
    if "format C:" in command:  # tırnak içindeki örnek metin de engellenir: güvenli tarafta kalan yanılgı
        assert got.verdict is DENY
    else:
        assert got.verdict is ALLOW, got.reason


@pytest.mark.parametrize(
    "command",
    [
        f'Get-ChildItem "{DESKTOP}" | Where-Object {{ $_.Length -gt 0 }} | Remove-Item -Force',
        f'Get-ChildItem "{DESKTOP}" -Filter *.tmp | Remove-Item',
        f'gci "{DESKTOP}" | % {{ if ($_.Length -eq 0) {{ Remove-Item $_.FullName }} }}',
    ],
)
def test_filtered_delete_in_a_personal_folder_is_always_asked(tmp_path, command):
    eng = engine(tmp_path, Mode.BYPASS, allow=["Komut(*)", f"Komut({command})"])
    assert verdict(eng, ActionKind.COMMAND, command) is ASK
    eng.mode = Mode.NORMAL
    assert verdict(eng, ActionKind.COMMAND, command) is ASK


def test_own_data_is_protected_from_commands_running_inside(tmp_path):
    eng = engine(tmp_path, Mode.BYPASS)
    home = home_dir()
    inside = Action(ActionKind.COMMAND, "Set-Content ayarlar.json '{}'", "", cwd=home)
    above = Action(ActionKind.COMMAND, rf"Set-Content {home.name}\ayarlar.json '{{}}'", "", cwd=home.parent)
    moved = Action(ActionKind.COMMAND, rf"cd {home.parent}; type {home.name}\geri-al\x", "", cwd=tmp_path)
    for action in (inside, above, moved):
        assert eng.decide([action]).verdict is DENY, action.target


def test_undo_copies_cannot_be_read(tmp_path):
    eng = engine(tmp_path, Mode.BYPASS)
    assert verdict(eng, ActionKind.READ, home_dir() / "geri-al" / "x") is DENY
    assert not eng.may_read(home_dir())


def test_program_files_of_neurox_are_protected(tmp_path):
    import neurox

    code = Path(neurox.__file__).parent / "core" / "permissions.py"
    for kind in (ActionKind.WRITE, ActionKind.DELETE):
        assert verdict(engine(tmp_path, Mode.BYPASS), kind, code) is DENY


def test_command_folder_is_part_of_the_check(tmp_path):
    eng = engine(tmp_path, Mode.BYPASS, local_only=[str(tmp_path / "Ozel")])
    for folder in ("C:\\", r"C:\Windows", HOME, DESKTOP):
        action = Action(ActionKind.COMMAND, "Remove-Item * -Recurse", "", cwd=Path(folder))
        assert eng.decide([action]).verdict is DENY, folder
    assert eng.decide([Action(ActionKind.COMMAND, "rm *", "", cwd=tmp_path)]).verdict is ALLOW
    read = Action(ActionKind.COMMAND, "type a.txt", "", cwd=tmp_path / "Ozel")
    assert eng.decide([read], cloud=True).verdict is DENY


@pytest.mark.parametrize("exposure", ["", "tainted", "touched_local_only"])
def test_addresses_that_can_carry_data_are_asked(tmp_path, exposure):
    eng = engine(tmp_path, Mode.EDITS)
    if exposure:
        setattr(eng, exposure, True)
    simple = ASK if exposure else ALLOW
    assert verdict(eng, ActionKind.APP, "https://www.youtube.com") is simple
    assert verdict(eng, ActionKind.APP, tmp_path / "r.HTML") is simple
    for url in (
        "https://x.example/?q=1",
        "https://x.example/#a",
        "https://a@x.example",
        "mailto:a@b.example",
    ):
        assert verdict(eng, ActionKind.APP, url) is ASK, url
    assert verdict(eng, ActionKind.APP, "https://x.example/" + "a" * 60) is ASK
    for target in ("Hesap Makinesi", "ms-settings:display", r"C:\resim.png"):
        assert verdict(eng, ActionKind.APP, target) is ALLOW, target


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


@pytest.mark.parametrize(
    "command", ["Get-ChildItem -Recurse -File | Get-Content", r"Get-Content O*\*.txt", "gci .. -r | sls maas"]
)
def test_command_above_a_local_only_folder(tmp_path, command):
    folder = tmp_path / "is"
    eng = PermissionEngine(PermissionRules(), folder, Mode.BYPASS, [str(folder / "Ozel")])
    action = Action(ActionKind.COMMAND, command, "", cwd=folder)
    decision = eng.decide([action], cloud=True)
    assert decision.verdict is ASK
    assert "bulut" in decision.reason
    assert eng.decide([action], cloud=False).verdict is ALLOW
    eng.note_executed([action])
    assert eng.touched_local_only


def test_similar_word_is_not_a_local_only_folder(tmp_path):
    eng = engine(tmp_path, Mode.BYPASS, local_only=[str(tmp_path / "alt" / "Ev")])
    elsewhere = Action(ActionKind.COMMAND, "echo evet", "", cwd=Path(r"C:\projeler"))
    assert eng.decide([elsewhere], cloud=True).verdict is ALLOW


def test_downloading_with_a_command_counts_as_web_content(tmp_path):
    eng = engine(tmp_path)
    eng.note_executed([Action(ActionKind.COMMAND, "git status", "")])
    assert not eng.tainted
    eng.note_executed([Action(ActionKind.COMMAND, "iwr ornek.example -OutFile a", "")])
    assert eng.tainted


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
        ("{0}/*/onemli.txt", True),
        ("{0}/proje", True),
        ("**/onemli.txt", True),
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


@pytest.mark.parametrize("path", [HOME / "not.txt", Path(r"C:\not.txt"), HOME / ".gitconfig"])
def test_wide_folders_are_not_suggested(tmp_path, path):
    eng = engine(tmp_path)
    write = Action(ActionKind.WRITE, str(path), "")
    eng.allow_always(eng.suggest_rules([write]))
    assert eng.decide([write]).verdict is ALLOW
    assert verdict(eng, ActionKind.WRITE, path.parent / "baska.txt") is ASK


def test_saved_command_rule_belongs_to_its_folder(tmp_path):
    eng = engine(tmp_path)
    run = Action(ActionKind.COMMAND, "python main.py", "", cwd=tmp_path / "a")
    rules = [Rule.parse(str(r)) for r in eng.suggest_rules([run])]
    assert "/a]" in str(rules[0])
    eng.allow_always(rules)
    assert eng.decide([run]).verdict is ALLOW
    other = Action(ActionKind.COMMAND, "python main.py", "", cwd=tmp_path / "b")
    assert eng.decide([other]).verdict is ASK


@pytest.mark.parametrize("text", ["", "Yaz", "Yaz()", "Uçur(x)", "Yaz Masaüstü", "Yaz[C:/x](a)"])
def test_bad_rules_are_rejected(text):
    with pytest.raises(ValueError):
        Rule.parse(text)


def test_paths_are_compared_case_insensitively(tmp_path):
    eng = engine(tmp_path, deny=[f"Oku({tmp_path}/Gizli/**)"])
    assert verdict(eng, ActionKind.READ, str(tmp_path / "GIZLI" / "a").swapcase()) is DENY
    assert os.path.normcase("A") == "a"
