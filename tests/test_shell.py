from __future__ import annotations

import asyncio
import time
from pathlib import Path

import psutil
import pytest

from doti.core.undo import UndoStore
from doti.tools.base import ActionKind, ToolContext, ToolError, ToolResult
from doti.tools.shell import CommandArgs, CommandTool, child_environment

TOOL = CommandTool()


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(tmp_path.resolve(), UndoStore(tmp_path / "geri-al"))


async def run(ctx: ToolContext, command: str, **options: object) -> ToolResult:
    return await TOOL.run(CommandArgs(komut=command, **options), ctx)


def test_describe_shows_whole_command(ctx: ToolContext) -> None:
    command = "Get-Date;\nRemove-Item *"
    (ctx.cwd / "alt").mkdir()
    (action,) = TOOL.describe(CommandArgs(komut=command, klasor="alt"), ctx)
    assert (action.kind, action.target, action.detail) == (ActionKind.COMMAND, command, command)
    assert action.cwd == ctx.cwd / "alt"
    for bad in (
        CommandArgs(komut=" "),
        CommandArgs(komut="x" * 30_000),
        CommandArgs(komut="x", klasor="yok"),
    ):
        with pytest.raises(ToolError):
            TOOL.describe(bad, ctx)


async def test_unreadable_folder_is_not_revealed_before_the_decision(ctx: ToolContext) -> None:
    ctx.may_read = lambda _: False
    args = CommandArgs(komut="Get-Date", klasor="yok")
    (action,) = TOOL.describe(args, ctx)
    assert action.cwd == ctx.cwd / "yok"
    with pytest.raises(ToolError, match="Çalışma klasörü yok"):
        await TOOL.run(args, ctx)


async def test_turkish_text_survives_both_ways(ctx: ToolContext) -> None:
    folder = ctx.cwd / "Işık Ğ"
    folder.mkdir()
    command = "\"İstanbul 'ığüşöç' 😀\"; cmd /c 'echo ÇŞĞİ'; 'ş' | findstr '^'; (Get-Location).Path"
    result = await run(ctx, command, klasor="Işık Ğ")
    assert not result.is_error
    output = result.text.split("Çıktı:\n")[1]
    assert output.splitlines() == ["İstanbul 'ığüşöç' 😀", "ÇŞĞİ", "ş", str(folder)]


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("cmd /c exit 3", 3),
        ("exit 5", 5),
        ("cmd /c exit 3; 'devam'", 0),
        ("Get-Item yok-boyle-dosya", 1),
        ("throw 'olmadı'", 1),
        ("'kapanmamış", 1),
        ("if ($true) { 'var'; return }; 'yok'", 0),
        ("cmd /c exit 3; return", 3),
    ],
)
async def test_exit_code(ctx: ToolContext, command: str, code: int) -> None:
    result = await run(ctx, command)
    assert f"Çıkış kodu: {code} " in result.text
    assert result.is_error == (code != 0)
    assert "CLIXML" not in result.text


@pytest.mark.parametrize(
    ("ending", "code"), [("", 0), ("; cmd /c exit 7", 7), ("; Get-Item yok-boyle-dosya", 1), ("; return", 0)]
)
async def test_table_is_not_lost_at_the_end(ctx: ToolContext, ending: str, code: int) -> None:
    result = await run(ctx, f"[pscustomobject]@{{Sayı=12345; Ad='Işık'}} | Select-Object Sayı, Ad{ending}")
    assert result.text.startswith(f"Çıkış kodu: {code} ")
    header, line, row = (part.rstrip() for part in result.text.split("Çıktı:\n")[1].splitlines()[:3])
    assert (header, line, row) == (" Sayı Ad", " ---- --", "12345 Işık")


async def test_error_text_is_readable(ctx: ToolContext) -> None:
    assert "olmadı ğ" in (await run(ctx, "throw 'olmadı ğ'")).text


async def test_long_output_keeps_head_and_tail(ctx: ToolContext) -> None:
    text = (await run(ctx, "'BAŞ'; 1..20000 | % { \"satır ş $_\" }; 'SON'")).text
    assert len(text) < 14_000
    assert "BAŞ" in text
    assert text.endswith("SON")
    assert "bayt çıkarıldı" in text
    assert "\ufffd" not in text


async def test_stdin_is_closed(ctx: ToolContext) -> None:
    started = time.monotonic()
    await run(ctx, "[Console]::In.ReadToEnd(); cmd /c pause", zaman_asimi=20)
    assert time.monotonic() - started < 15


def test_secrets_are_removed_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = ["OPENAI_API_KEY", "LLAMA_API_KEY", "GH_TOKEN", "app_secret", "DB_PASSWORD", "GH_PAT", "db_pwd"]
    monkeypatch.setenv("VERITABANI", "postgres://ali:gizli-parola@sunucu/db")
    plain = {
        "ADRES": "https://ornek.test:8080/a@b",
        "FORM": "https://ornek.test:8080?posta=ali@ornek.test",
        "HTTPS_PROXY": "http://ali:parola@vekil.test:8080",  # olmazsa git ve pip internete çıkamaz
        "GOPROXY": "https://ali:parola@go.test",
        "PIP_INDEX_URL": "https://ali:parola@paket.test/simple",
    }
    for name, value in plain.items():
        monkeypatch.setenv(name, value)
    for name in secrets:
        monkeypatch.setenv(name, "gizli")
    env = child_environment()
    assert not {name.upper() for name in env} & {name.upper() for name in secrets}
    assert "gizli" not in env.values()
    assert {"PATH", *plain} <= {name.upper() for name in env} and "VERITABANI" not in env


async def test_secret_is_invisible_to_command(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "cok-gizli-deger")
    assert "cok-gizli-deger" not in (await run(ctx, "Get-ChildItem env: | Out-String -Width 300")).text


# Torun süreç: PowerShell -> cmd -> ping; ikisinin numarası dosyaya yazılır.
_TREE = (
    "$p = Start-Process cmd -ArgumentList '/c ping -n 60 127.0.0.1' -NoNewWindow -PassThru;"
    "Start-Sleep -Milliseconds 500;"
    '$c = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($p.Id)" | ? Name -eq PING.EXE;'
    'Set-Content pid.txt "$($p.Id) $($c.ProcessId)"; '
)


def tree_pids(ctx: ToolContext) -> list[int]:
    return [int(part) for part in (ctx.cwd / "pid.txt").read_text().split()]


def assert_all_dead(pids: list[int]) -> None:
    assert len(pids) == 2
    deadline = time.monotonic() + 3
    while any(psutil.pid_exists(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not [pid for pid in pids if psutil.pid_exists(pid)]


async def test_timeout_kills_whole_tree(ctx: ToolContext) -> None:
    result = await run(ctx, _TREE + "Start-Sleep 60", zaman_asimi=5)
    assert result.is_error
    assert "Zaman aşımı" in result.text
    assert_all_dead(tree_pids(ctx))


async def test_cancel_kills_whole_tree(ctx: ToolContext) -> None:
    task = asyncio.create_task(run(ctx, _TREE + "Start-Sleep 60"))
    deadline = time.monotonic() + 15
    while not (ctx.cwd / "pid.txt").exists() and time.monotonic() < deadline:  # noqa: ASYNC110
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await task
    assert "durduruldu" in cancelled.value.__notes__[0]
    assert_all_dead(tree_pids(ctx))


async def test_background_program_survives_and_does_not_block(ctx: ToolContext) -> None:
    started = time.monotonic()
    result = await run(ctx, _TREE)
    pids = tree_pids(ctx)
    try:
        assert time.monotonic() - started < 15
        assert not result.is_error
        assert all(psutil.pid_exists(pid) for pid in pids)
    finally:
        for pid in reversed(pids):
            psutil.Process(pid).kill()
