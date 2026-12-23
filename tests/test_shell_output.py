"""Komut çalıştırıcı (run_command.ps1): çıkış kodu doğru mu, çıktının tamamı sırayla geliyor mu?"""

from __future__ import annotations

import asyncio
from pathlib import Path

import psutil
import pytest

from neurox.core.undo import UndoStore
from neurox.tools import files
from neurox.tools.base import ToolContext, ToolError
from neurox.tools.shell import MAX_COMMAND_BYTES, CommandArgs, CommandTool

A = "[pscustomobject]@{Ad='Işık';Boy=12} | Select-Object Ad, Boy"
B = "[pscustomobject]@{Durum='ikinci';Say=7} | Select-Object Durum, Say"
WARNS = "cmd /c 'echo uyarı 1>&2' 2>&1"
STRICT = "Set-StrictMode -Version Latest; "

# (komut, çıkış kodu, çıktıda bu sırayla geçenler, çıktıda geçmeyenler)
Case = tuple[str, int, list[str], list[str]]

EARLY_END: list[Case] = [
    ("Get-Item yok-dosya; return", 1, ["yok-dosya"], []),
    ("return Get-Item yok", 1, ["yok"], []),
    ("Write-Error 'dosya yok'; return", 1, ["komut : dosya yok"], []),
    ("if (-not (Test-Path a.txt)) { Write-Error 'bulunamadı'; return }; 'var'", 1, ["bulunamadı"], ["var\n"]),
    ("if ($true) { 'erken'; return }; 'geç'", 0, ["erken"], ["geç"]),
    ("Write-Error 'yok'; break", 1, ["yok"], []),
    ("cmd /c exit 3; return", 3, [], []),
    ("cmd /c exit 3; break", 3, [], []),
    ("cmd /c exit 3; 'devam'; return", 0, ["devam"], []),
    ("cmd /c exit 1; if ($LASTEXITCODE -lt 8) { 'tamam'; return }", 0, ["tamam"], []),
    ('1..3 | % { if ($_ -eq 2) { return }; "n$_" }', 0, ["n1", "n3"], ["n2"]),
    ("trap { 'tuzak'; continue }; throw 'x'; 'sonra'", 0, ["tuzak", "sonra"], []),
    ("[Environment]::Exit(9)", 9, [], []),
]
TABLES: list[Case] = [
    (f"{A}; {B}; cmd /c echo yerli", 0, ["Işık", "ikinci", "yerli"], []),
    (f"{A}; 'ara'; {B}; 'son'", 0, ["Işık", "ara", "ikinci", "son"], []),
    (f"if ($true) {{ {A} }}; {B}", 0, ["Ad   Boy", "Işık  12", "Durum", "ikinci"], []),
    (f"try {{ {A} }} finally {{ {B} }}", 0, ["Işık", "ikinci"], []),
    (f"'Bir:'; foreach ($i in 1..2) {{ [pscustomobject]@{{Ad=\"d$i\";No=$i}} }}; 'İki:'; {B}", 0,
     ["Bir:", "Ad No", "d1", "d2", "İki:", "ikinci"], []),
    (f"do {{ 'bir kez' }} while ($false); {A}", 0, ["bir kez", "Işık"], []),
    (f"function F {{ cmd /c echo içeriden; {A} }}; F; F", 0, ["içeriden", "Işık", "Işık"], []),
    (f"{A}; exit 0", 0, ["Işık"], []),
    (f"if ($true) {{ {A}; exit 0 }}", 0, ["Işık"], []),
    (f"{A}; break", 0, ["Işık"], []),
    (f"{A}; throw 'olmadı'", 1, ["Işık", "olmadı"], []),
    (f"$ErrorActionPreference='Stop'; {A}; Get-Item yok", 1, ["Işık", "yok"], []),
    ("[pscustomobject]@{Yol='a'*200;Ad='son'} | select Yol, Ad", 0, ["a" * 200 + " son"], []),
    ("1..60 | % { New-Item \"uzunca-bir-dosya-adı-$_.txt\" } | Out-Null; Get-ChildItem", 0,
     ["adı-1.txt", "adı-9.txt"], ["çıkarıldı", " \n"]),
    (f"function F {{ {A} }}\nfunction G {{ {B} }}\n'Bir:'; F; 'İki:'; G; 'son'", 0,
     ["Bir:", "Işık", "İki:", "ikinci", "son"], []),
    (f"function F {{ {A} }}; F; exit 0", 0, ["Işık"], []),
    ("foreach ($i in 1..2) { $r = cmd /c echo d$i; [pscustomobject]@{Ad=$r;No=$i} }; 'Tarama bitti'", 0,
     ["Ad No", "d1", "d2", "Tarama bitti"], []),
    (f"& {{ {A} }}; 'son'", 0, ["Işık", "son"], []),
    ("function F($n) { if ($n) { $n; F ($n-1) } }; F 3; 'son'", 0, ["3", "2", "1", "son"], []),
]  # fmt: skip
LOOPS: list[Case] = [
    ("foreach ($i in 1..3) { Get-Item yok$i }", 1, ["yok1", "yok3"], []),
    ("foreach ($i in 1..3) { Get-Item yok$i }; 'son'", 0, ["yok3", "son"], []),
    ("foreach ($i in 1) { Get-Item yok }; if ($?) { 'iyi' } else { 'kötü' }", 0, ["kötü"], ["iyi"]),
    ("foreach ($i in 1..3) { if ($i -eq 2) { 'iki'; return }; \"n$i\" }; 'geç'", 0, ["n1", "iki"], ["geç"]),
    ("foreach ($i in 1..3) { if ($i -eq 2) { continue }; \"n$i\" }", 0, ["n1", "n3"], ["n2"]),
    (":dis foreach ($i in 1,2) { foreach ($j in 1,2) { if ($j -eq 2) { continue dis }; \"n$i$j\" } }", 0,
     ["n11", "n21"], ["n12"]),
    ("foreach ($i in 1..2) { cmd /c echo d$i }; cmd /c exit 4", 4, ["d1", "d2"], []),
    ("foreach ($i in 1..2) { $t += $i }; \"t=$t\"", 0, ["t=3"], []),
    ("$i = 0; while ($true) { $i++; if ($i -gt 3) { break } }; \"i=$i\"", 0, ["i=4"], []),
    ("switch (2) { 1 { 'bir' } 2 { 'iki'; break } default { 'x' } }; 'son'", 0, ["iki", "son"], ["bir"]),
    ("\"toplam $(foreach ($i in 1..3) { $i })\"", 0, ["toplam 1 2 3"], []),
]  # fmt: skip
PROGRAMS: list[Case] = [
    (WARNS, 0, ["uyarı"], []),
    (f'$x = {WARNS}; "[$x]"', 0, ["[uyarı"], []),
    (f"{WARNS}; Get-Item yok", 1, ["uyarı", "yok"], []),
    ("cmd /c 'echo uyarı 1>&2 & exit 4' 2>&1", 4, ["uyarı"], []),
    ("cmd /c exit -1", -1, [], []),
    ("cmd /c start /b ping -n 4 127.0.0.1; 'son'", 0, ["son"], []),
    ("function F { cmd /c start /b ping -n 4 127.0.0.1 }; F; 'son'", 0, ["son"], []),
]
SYNTAX: list[Case] = [
    ("Set-Content not.txt 'x' `", 1, ["Söz dizimi hatası, komut çalıştırılmadı"], []),
    ("cmd /c echo merhaba `", 1, ["Söz dizimi hatası"], ["merhaba"]),
    ("$x =", 1, ["Söz dizimi hatası", "1. satır"], []),
    ("Write-Output a,", 1, ["Söz dizimi hatası"], ["\na"]),
    ("Get-ChildItem |", 1, ["Söz dizimi hatası"], ["Create"]),
    ("'bir'\n'kapanmamış", 1, ["Söz dizimi hatası", "2. satır"], ["bir\n"]),
]
LANGUAGE: list[Case] = [
    ('param($a=5); "a=$a"', 0, ["a=5"], []),
    ("begin { 'baş' } process { } end { 'son' }", 0, ["baş", "son"], []),
    ("using namespace System.IO; [Path]::GetFileName('C:\\a\\b.txt')", 0, ["b.txt"], []),
    ('$i=1; $i++; "i=$i"', 0, ["i=2"], []),
    ("$i=1; $i++", 0, ["(çıktı yok)"], []),
    ("-not $true; !$false; -5", 0, ["False", "True", "-5"], []),
    ("@'\nçok\nsatır\n'@\n'son' # açıklama", 0, ["çok", "satır", "son"], ["açıklama"]),
    ("$x = if ($true) { 'dal' }; \"x=$x\"", 0, ["x=dal"], []),
    ("'metin' > cikti.txt; Get-Content cikti.txt", 0, ["metin"], []),
    ("[int]'x'; 'devam'", 0, ["devam"], []),
    ("[void](New-Item a.txt); Test-Path a.txt", 0, ["True"], []),
    (
        "$l = New-Object Collections.ArrayList; [void]$l.Add('elma'); if ($true) { [void]$l.Add('nar') }; $l",
        0,
        ["elma", "nar"],
        [],
    ),
    ("param([Parameter(Mandatory=$true)][string]$Yol)\n'gövde'", 1, ["Yol"], ["gövde"]),
    ("begin { $t=0 } end { Get-Item yok }", 1, ["yok"], []),
    ("begin { 'a' } end { 'b' # açıklama\n}", 0, ["a", "b"], ["açıklama"]),
    ("begin { 'a' }", 0, ["a"], ["Exception"]),
    ("process { cmd /c exit 3 }", 3, [], ["Exception"]),
    (STRICT + "'x'; return", 0, ["x"], ["LASTEXITCODE"]),
    (STRICT + "Get-Item yok", 1, ["yok"], ["LASTEXITCODE"]),
]


def problem(case: Case, text: str) -> str:
    _, code, expected, absent = case
    status, output = text.split("\n", 1)[0], text.split("Çıktı:\n", 1)[1]
    if not status.startswith(f"Çıkış kodu: {code} "):
        return f"kod {code} değil: {text}"
    position = 0
    for part in expected:
        found = output.find(part, position)
        if found < 0:
            return f"{part!r} yok ya da sırası yanlış: {output}"
        position = found + len(part)
    # Çalıştırıcının kendi adları kullanıcıya görünmemeli.
    return next((f"{part!r} olmamalı: {output}" for part in [*absent, "__nx"] if part in output), "")


@pytest.mark.parametrize(
    "cases",
    [EARLY_END, TABLES, LOOPS, PROGRAMS, SYNTAX, LANGUAGE],
    ids=["erken-biten", "tablolar", "döngüler", "programlar", "söz-dizimi", "dil"],
)
async def test_exit_code_and_output(tmp_path: Path, cases: list[Case]) -> None:
    limit = asyncio.Semaphore(4)

    async def check(number: int, case: Case) -> str:
        folder = tmp_path / str(number)
        folder.mkdir()
        ctx = ToolContext(folder, UndoStore(folder / "geri-al"))
        async with limit:
            result = await CommandTool().run(CommandArgs(komut=case[0]), ctx)
        assert result.is_error == (case[1] != 0)
        found = problem(case, result.text)
        return f"{case[0]}\n   {found}" if found else ""

    results = await asyncio.gather(*(check(number, case) for number, case in enumerate(cases)))
    assert not (problems := list(filter(None, results))), "\n".join(problems)


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(tmp_path.resolve(), UndoStore(tmp_path / "geri-al"))


async def test_syntax_error_runs_nothing(ctx: ToolContext) -> None:
    result = await CommandTool().run(CommandArgs(komut="Set-Content a.txt 'x'; Get-ChildItem |"), ctx)
    assert result.is_error
    assert not (ctx.cwd / "a.txt").exists()


async def test_table_is_shown_before_a_timeout(ctx: ToolContext) -> None:
    result = await CommandTool().run(CommandArgs(komut=f"{A}; Start-Sleep 60", zaman_asimi=4), ctx)
    assert "Zaman aşımı" in result.text
    assert "Işık" in result.text


async def test_program_cut_short_by_select_first(ctx: ToolContext) -> None:
    """``select -First`` programı yarıda öldürür: yalnızca bakan komut başarılı, ötekinde durum söylenir."""
    for choice in ("-First 4", "-Index 1"):
        looked = await CommandTool().run(CommandArgs(komut=f"tasklist | Select-Object {choice}"), ctx)
        assert (looked.is_error, "PID" in looked.text, "yarıda" in looked.text) == (False, True, False)
    command = "cmd /c 'for /L %i in (1,1,20000) do @echo satır %i' | select -f 2"
    worked = await CommandTool().run(CommandArgs(komut=command), ctx)
    assert worked.is_error
    assert "yarıda durdurdu" in worked.text
    assert "satır 2" in worked.text


async def test_longest_command_fits(ctx: ToolContext) -> None:
    command = "'" + "ş" * ((MAX_COMMAND_BYTES - 12) // 2) + "'.Length"
    result = await CommandTool().run(CommandArgs(komut=command), ctx)
    assert result.text.endswith(str((MAX_COMMAND_BYTES - 12) // 2))


async def test_background_writer_does_not_shift_the_output(ctx: ToolContext) -> None:
    """Arkada sürekli yazan süreç, bizim okuduğumuz yeri kaydırmaz."""
    command = (
        "'BAŞ'; $p = Start-Process cmd -NoNewWindow -PassThru -ArgumentList "
        "'/c for /L %i in (1,0,2) do @echo dolgu'; Start-Sleep -Milliseconds 300; Set-Content pid.txt $p.Id"
    )
    try:
        result = await CommandTool().run(CommandArgs(komut=command), ctx)
        assert result.text.split("Çıktı:\n")[1].startswith("BAŞ\n")
    finally:
        pid = int((ctx.cwd / "pid.txt").read_text())
        for process in [*psutil.Process(pid).children(recursive=True), psutil.Process(pid)]:
            process.kill()


@pytest.mark.parametrize(("codec", "hinted"), [("utf-8", True), ("cp1254", False), ("utf-16", False)])
async def test_big_file_hint_reads_turkish_correctly(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch, codec: str, hinted: bool
) -> None:
    monkeypatch.setattr(files, "MAX_EDIT_BYTES", 10)
    path = ctx.cwd / "büyük.txt"
    path.write_text("İstanbul ışık ğüşöç\n" * 3, encoding=codec)
    args = files.EditArgs(yol=str(path), eski="ışık", yeni="x")
    with pytest.raises(ToolError) as error:
        await files.EditTool().run(args, ctx)
    hint = str(error.value).split("komut_calistir ile al: ")[1]
    assert ("-Encoding UTF8" in hint) == hinted
    if codec != "cp1254":  # ANSI dosyanın nasıl okunacağı bilgisayarın bölge ayarına bağlı
        assert "İstanbul ışık ğüşöç" in (await CommandTool().run(CommandArgs(komut=hint), ctx)).text
