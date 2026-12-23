"""``only_reads`` ile PowerShell'in kendi ayrıştırıcısı aynı şeyi mi anlıyor?

Tanıyıcının "yalnızca okur" dediği rastgele komutlar PowerShell'e ayrıştırılır, çalıştırılmaz. Ağaçta bilinen
komut, parametre ve metotlardan başka bir şey çıkarsa iki taraf komutu farklı okuyor demektir.
"""

import json
import os
import random
import re
import subprocess
from pathlib import Path

import pytest

from neurox.core.readonly import only_reads

POWERSHELL = Path(os.environ["SYSTEMROOT"], "System32/WindowsPowerShell/v1.0/powershell.exe")
SEEDS = [
    'gci a', 'echo $x', 'echo "$(gci)"', '$x.a', 'gci | ? { $_.a -gt 1 }', 'if ($x) { 1 } else { 2 }',
    'echo @{a=1}', '(gci).a', "gci | select @{n='b';e={$_.x}}", '1 + 2', '$x = gci', 'gci 2>$null',
    'echo "a $x $(1)"', 'ls | % { $_ }', 'echo \'a\' "b"', 'gsv; gci', '[math]::Round(1.5, 1)',
    "$x[0].ToString('a')", '-not $x', '1..5 | % { $_ }', 'foreach ($f in gci) { $f.Name }',
    'gc a.txt -Tail 5 # son', "gci $env:TEMP\\a, 'b' -Recurse | sort Length",
    '"{0:N2} GB" -f ($x.Free / 1GB)', '$n += $_.Length', 'gci -File:$true *>$null', 'tree /f C:\\a',
    'ipconfig /all', 'findstr /C:"a b" x.txt', 'wmic logicaldisk get size,freespace', "[int]'5' * 2",
    '[datetime]::Now.AddDays(-7)', "[pscustomobject]@{Ad='x'; Boy=2} | ft",
    'gwmi Win32_BIOS | select -First 1', "Get-Date -Format 'dd.MM'", 'gwmi Win32_BIOS -Property Name',
    """echo "a $('b') c" ')'""", 'echo "$home\\a $("b")"', "'ab' -match 'a(.)'; $matches.1", 'netstat -ano',
    'echo "$(($x.a + 1))"', 'Get-Command python, b 2>$null', 'Get-Command "a b"',
    "(Get-Command -Name 'a').Source",
    'gwmi "Win32_BIOS" 2>$null', '$d = "C:\\a"; gc "$d\\b"', 'gci "C:\\a\\$x"',
    "wmic logicaldisk where \"a=3 and b='c'\" get size", "(gci | measure Length -Sum).Sum",
]  # fmt: skip
PIECES = [
    "'", '"', "''", '""', "'q'", '"q"', '"$x"', '"$(gci)"', "'ri z'", '(', ')', '{', '}', '[', ']', '$(',
    '@(', '@{', 'a=1', '.', '..', '.Delete', '.Length', '.Delete()', '.ToString(', '::', '::Now',
    '[datetime]', '[string]', '|', ';', '\n', '\r', '\r\n', ' ', ' ', ' ', '\t', '\x0b', '\x0c', '\xa0',
    '\x85', '\u2028', '\u3000', '\x1c', 'ri z', 'calc', 'ri', 'z', '1', '5', '1kb', '0x1', '1e3', '1.5',
    '-', '--', '-f', '-eq', '-join', '-split', '-not', '-Path', '-X', '+', '*', '/', '\\', ',', '!', '~',
    '^', ':', '=', '==', '>', '>$null', '2>$null', '2>&1', '*>$null', '2>', '#', '<#', '#>', '--%', '&',
    '&&', '||', "@'", "'@", '`', '$x', '$_', '$env:A', '$variable:x', '$x?', '$$', '$?', '$^', '@x', '%',
    '?', '\u0663', '\xb2', '\u0131', '\u212a', '\u017f', '\u2013', '\u2015', '\u2019', '\u201c', '\u200b',
    '\x00', '\u011f', '\\\\h', "'--%'", "'('", "')'", '`"', "')\"; ri z #'", '.Delete{}', ':a',
    '$global:x', '-EA',
]  # fmt: skip


def _mutant(rng: random.Random) -> str:
    if rng.random() < 0.15:
        return "".join(rng.choice(PIECES) for _ in range(rng.randint(2, 6)))
    parts = re.findall(r"\w+|\s|\W", rng.choice(SEEDS))
    for _ in range(rng.randint(1, 3)):
        at = rng.randrange(len(parts) + 1)
        parts[at : at + (rng.random() < 0.3)] = [rng.choice(PIECES)]
    return "".join(parts)


def _misread(commands: list[str], folder: Path) -> list[str]:
    given, found = folder / "komutlar.json", folder / "bulunan.txt"
    given.write_text(json.dumps(commands), encoding="utf-8")
    script = Path(__file__).with_name("ayristir.ps1")
    policy = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
    subprocess.run([str(POWERSHELL), *policy, str(script), str(given), str(found)], check=True, timeout=100)
    return list(filter(None, found.read_text(encoding="utf-8").split("\0")))


def test_parser_check_itself_notices_changes(tmp_path) -> None:
    changing = [
        "ri a",
        ". 'a.ps1'",
        "..'\\a.bat'",
        "$x.Delete()",
        "gci > a",
        "$x++",
        "$x.y = 1",
        "gci -X",
        "& $x",
        "gci @x",
    ]
    assert len(_misread(changing, tmp_path)) == len(changing)
    assert _misread(SEEDS, tmp_path) == []


@pytest.mark.parametrize("seed", range(int(os.environ.get("NEUROX_FUZZ", "1"))))
def test_accepted_commands_mean_the_same_to_powershell(seed, tmp_path) -> None:
    assert all(map(only_reads, SEEDS))
    rng = random.Random(seed)
    accepted = {c for c in (_mutant(rng) for _ in range(40_000)) if only_reads(c)}
    assert len(accepted) > 1000
    assert _misread(sorted(accepted), tmp_path) == []
