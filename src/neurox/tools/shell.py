"""PowerShell komutu çalıştırma."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from pydantic import BaseModel, Field

from neurox.core.paths import resolve_path
from neurox.tools._job import Job, finish_in_thread
from neurox.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult

MAX_TIMEOUT = 600
MAX_COMMAND_BYTES = 20_000  # base64 hali Windows'un 32767 karakterlik komut satırına sığmalı
HEAD_BYTES = 5_000
TAIL_BYTES = 7_000
MAX_OUTPUT_FILE_BYTES = 200 * 1024 * 1024
POLL_SECONDS = 0.1

_SECRET_NAME = re.compile(
    r"API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|ACCESS_?KEY|PRIVATE_?KEY|CONNECTION_?STRING",
    re.IGNORECASE,
)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# Komut base64 içinde gider: Türkçe karakter ve tırnak bozulmaz, sözdizimi hatası da UTF-8 yazılır.
# -EncodedCommand kullanılmıyor, çünkü hataları okunmaz XML (CLIXML) olarak basıyor.
_BOOTSTRAP = (
    "$ProgressPreference='SilentlyContinue';"
    "$OutputEncoding=[Console]::OutputEncoding=[Console]::InputEncoding=New-Object Text.UTF8Encoding $false;"
    "$global:__nxOk=$null;"
    ". ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}'))));"
    # Komut ``return`` ile bittiyse sonuna eklenen satır hiç çalışmamıştır.
    "if($? -and $null -eq $global:__nxOk){{$global:__nxOk=-not $LASTEXITCODE}};"
    # ``exit`` burada kullanılmaz: PowerShell'in henüz ekrana dökmediği tabloyu da atar.
    "$host.SetShouldExit($(if($global:__nxOk){{0}}elseif($LASTEXITCODE){{$LASTEXITCODE}}else{{1}}))"
)


class CommandArgs(BaseModel):
    komut: str = Field(description="PowerShell komutu. Örnek: Get-ChildItem | Measure-Object")
    klasor: str = Field(".", description="Komutun çalışacağı klasör")
    zaman_asimi: int = Field(60, ge=1, le=MAX_TIMEOUT, description="En çok kaç saniye sürsün")


@dataclass(frozen=True, slots=True)
class _Outcome:
    exit_code: int | None
    output: str
    seconds: float
    stopped: str = ""  # komut bizim tarafımızdan durdurulduysa nedeni


class CommandTool(Tool[CommandArgs]):
    name = "komut_calistir"
    description = (
        "Windows PowerShell 5.1 komutu çalıştırır ve çıktısını verir. Soru soran, giriş bekleyen "
        "komut çalışmaz. Dosya bulmak, saymak, okumak ve yazmak için dosya araçlarını kullan."
    )
    args_model = CommandArgs

    def describe(self, args: CommandArgs, ctx: ToolContext) -> list[Action]:
        folder = resolve_path(args.klasor or ".", ctx.cwd)
        if ctx.may_read(folder):  # yoksa hata metni, yasak klasörün var olup olmadığını söylerdi
            _require_dir(folder)
        _payload(args.komut)
        summary = f"Komut çalıştır (klasör: {folder})"
        return [Action(ActionKind.COMMAND, args.komut, summary, args.komut, cwd=folder)]

    async def run(self, args: CommandArgs, ctx: ToolContext) -> ToolResult:
        folder = resolve_path(args.klasor or ".", ctx.cwd)
        _require_dir(folder)
        command = [str(_powershell()), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command"]
        command.append(_BOOTSTRAP.format(payload=_payload(args.komut)))
        try:
            outcome = await finish_in_thread(
                lambda stop: _execute(command, folder, args.zaman_asimi, stop), _status
            )
        except OSError as exc:
            raise ToolError(f"Komut başlatılamadı: {exc.strerror or exc}") from exc
        return ToolResult(
            _report(outcome, folder), is_error=outcome.exit_code != 0, quoted=bool(outcome.output)
        )


def _require_dir(folder: Path) -> None:
    if not folder.is_dir():
        raise ToolError(f"Çalışma klasörü yok: {folder}")


def _payload(command: str) -> str:
    if not command.strip():
        raise ToolError("komut boş olamaz.")
    # Komutun başarısı bloğun içinde okunmalı; dışarıda $? bloğun kendisini gösterir.
    data = f"{command}\n$global:__nxOk=$?".encode("utf-8", "replace")
    if len(data) > MAX_COMMAND_BYTES:
        raise ToolError("Komut çok uzun. Daha kısa adımlara böl; dosya içeriği yazmak için dosya_yaz kullan.")
    return base64.b64encode(data).decode("ascii")


def _powershell() -> Path:
    root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    return root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def child_environment() -> dict[str, str]:
    """Anahtar ve parola taşıyan değişkenler çıkarılmış ortam."""
    return {name: value for name, value in os.environ.items() if not _SECRET_NAME.search(name)}


def _execute(command: list[str], folder: Path, timeout: float, stop: threading.Event) -> _Outcome:
    started = time.monotonic()
    # Boru yerine dosya: arka planda kalan bir alt süreç boruyu açık tutup bizi bekletemez.
    with tempfile.TemporaryFile() as output, Job() as job:
        process = job.start(
            command,
            cwd=folder,
            env={"PYTHONIOENCODING": "utf-8"} | child_environment(),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        with process:
            reason = _wait(process, output, started + timeout, stop)
            if reason:
                job.kill()
                process.wait()
            else:
                job.release()
        seconds = time.monotonic() - started
        return _Outcome(None if reason else process.returncode, _read_output(output), seconds, reason)


def _wait(process: subprocess.Popen[bytes], output: IO[bytes], deadline: float, stop: threading.Event) -> str:
    """Komut kendi bittiyse boş metin, durdurulması gerekiyorsa nedeni."""
    while True:
        try:
            process.wait(POLL_SECONDS)
            return ""
        except subprocess.TimeoutExpired:
            pass
        if stop.is_set():
            return "İptal edildi"
        if time.monotonic() > deadline:
            return "Zaman aşımı"
        if os.fstat(output.fileno()).st_size > MAX_OUTPUT_FILE_BYTES:
            return "Çıktı çok büyüdü"


def _read_output(output: IO[bytes]) -> str:
    size = output.seek(0, os.SEEK_END)
    output.seek(0)
    if size <= HEAD_BYTES + TAIL_BYTES:
        return _clean(output.read(size))
    head = output.read(HEAD_BYTES)
    output.seek(size - TAIL_BYTES)
    tail = output.read(TAIL_BYTES)
    skipped = size - HEAD_BYTES - TAIL_BYTES
    return f"{_clean(head)}\n[… ortadan {skipped} bayt çıkarıldı …]\n{_clean(tail)}"


def _clean(data: bytes) -> str:
    # Baştan ya da sondan yarım kesilmiş karakter gösterilmez.
    text = data.decode("utf-8", "replace").strip("\ufffd")
    text = _ANSI.sub("", text).replace("\r\n", "\n")
    # İlk satırın başındaki boşluk kalır: sağa yaslı tablo başlığı sütunundan kaymasın.
    return re.sub(r"\A(?:[ \t]*\n)+", "", text).rstrip()


def _status(outcome: _Outcome) -> str:
    duration = f"{outcome.seconds:.1f} sn".replace(".", ",")
    if outcome.stopped:
        return f"{outcome.stopped}: komut ve başlattığı bütün süreçler {duration} sonra durduruldu."
    return f"Çıkış kodu: {outcome.exit_code} ({duration})"


def _report(outcome: _Outcome, folder: Path) -> str:
    return f"{_status(outcome)}\nKlasör: {folder}\nÇıktı:\n{outcome.output or '(çıktı yok)'}"
