"""PowerShell komutu çalıştırma."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO

from pydantic import BaseModel, Field

from doti.core.language import decimal, later, t
from doti.core.paths import resolve_path
from doti.core.readonly import only_reads
from doti.tools._job import Job, finish_in_thread
from doti.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult

MAX_TIMEOUT = 600
MAX_COMMAND_BYTES = 20_000  # base64 hali Windows'un 32767 karakterlik komut satırına sığmalı
HEAD_BYTES = 5_000
TAIL_BYTES = 7_000
SAMPLE_BYTES = 1_000_000  # baştan ve sondan okunan; boşluklar atıldıktan sonra yukarıdakilere kısaltılır
MAX_OUTPUT_FILE_BYTES = 200 * 1024 * 1024
POLL_SECONDS = 0.1

_SECRET_NAME = re.compile(
    r"API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|ACCESS_?KEY|PRIVATE_?KEY|CONNECTION_?STRING"
    r"|_(?:PAT|PWD|PASS|DSN)$",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(r"://[^/?#\s:@]*:[^/?#\s@]+@")  # postgres://ad:parola@sunucu
# Parolalı olsa da kalır: onsuz git, pip ve go internete çıkamaz ya da yanlış yerden indirir.
_NEEDED_ADDRESS = re.compile(r"(?:PROXY|_INDEX_URL)$", re.IGNORECASE)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_PADDING = re.compile(rb"[ \t]+(?=\r?\n)")  # PowerShell tablo satırlarını pencerenin sonuna kadar doldurur
_CUT_END = re.compile(rb"[\xc0-\xff][\x80-\xbf]{0,2}\Z")
_CUT_START = re.compile(rb"\A[\x80-\xbf]{1,3}")
# "tasklist | select -First 5" yeterince satır alınca programı öldürür, onun da çıkış kodu -1 olur.
_CUT_SHORT = re.compile(r"\|\s*select(?:-object)?\s[^|;]*-[fi]", re.IGNORECASE)
_CUT_NOTE = later(
    "PowerShell istenen satırları alınca programı yarıda durdurdu; program işini bitirmemiş olabilir."
)

# Komut base64 içinde gider: Türkçe karakter ve tırnak bozulmaz, sözdizimi hatası da UTF-8 yazılır.
# -EncodedCommand kullanılmıyor, çünkü hataları okunmaz XML (CLIXML) olarak basıyor.
_RUNNER = "\n".join(
    line
    for line in Path(__file__).with_name("run_command.ps1").read_text(encoding="utf-8").splitlines()
    if not line.startswith("#")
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
    note: str = ""


class CommandTool(Tool[CommandArgs]):
    name = "komut_calistir"
    description = (
        "Windows PowerShell 5.1 komutu çalıştırır ve çıktısını verir. Soru soran, giriş bekleyen "
        "komut çalışmaz. Dosya bulmak, saymak, okumak ve yazmak için dosya araçlarını kullan. "
        "Get-Content Türkçe harfleri bozarsa -Encoding UTF8 ekle."
    )
    args_model = CommandArgs

    def describe(self, args: CommandArgs, ctx: ToolContext) -> list[Action]:
        folder = resolve_path(args.klasor or ".", ctx.cwd)
        if ctx.may_read(folder):  # yoksa hata metni, yasak klasörün var olup olmadığını söylerdi
            _require_dir(folder)
        _payload(args.komut)
        summary = t("Komut çalıştır (klasör: {folder})", folder=folder)
        return [Action(ActionKind.COMMAND, args.komut, summary, args.komut, cwd=folder)]

    async def run(self, args: CommandArgs, ctx: ToolContext) -> ToolResult:
        folder = resolve_path(args.klasor or ".", ctx.cwd)
        _require_dir(folder)
        command = [str(_powershell()), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command"]
        command.append(_RUNNER.replace("{payload}", _payload(args.komut)))
        try:
            outcome = await finish_in_thread(
                lambda stop: _execute(command, folder, args.zaman_asimi, stop), _status
            )
        except OSError as exc:
            raise ToolError(t("Komut başlatılamadı: {reason}", reason=exc.strerror or exc)) from exc
        if outcome.exit_code == -1 and _CUT_SHORT.search(args.komut):
            only_looked = only_reads(args.komut)
            outcome = replace(
                outcome, exit_code=0 if only_looked else -1, note="" if only_looked else t(_CUT_NOTE)
            )
        return ToolResult(
            _report(outcome, folder), is_error=outcome.exit_code != 0, quoted=bool(outcome.output)
        )


def _require_dir(folder: Path) -> None:
    if not folder.is_dir():
        raise ToolError(t("Çalışma klasörü yok: {folder}", folder=folder))


def _payload(command: str) -> str:
    if not command.strip():
        raise ToolError(t("komut boş olamaz."))
    data = command.encode("utf-8", "replace")
    if len(data) > MAX_COMMAND_BYTES:
        raise ToolError(
            t("Komut çok uzun. Daha kısa adımlara böl; dosya içeriği yazmak için dosya_yaz kullan.")
        )
    return base64.b64encode(data).decode("ascii")


def _powershell() -> Path:
    root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    return root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def child_environment() -> dict[str, str]:
    """Anahtar ve parola taşıyan değişkenler çıkarılmış ortam."""
    return {
        name: value
        for name, value in os.environ.items()
        if not _SECRET_NAME.search(name) and (_NEEDED_ADDRESS.search(name) or not _SECRET_VALUE.search(value))
    }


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
        code = process.returncode
        code = code - 2**32 if code >= 2**31 else code  # Windows "exit -1"i 4294967295 olarak verir
        return _Outcome(None if reason else code, _read_output(output.name), seconds, reason)


def _wait(process: subprocess.Popen[bytes], output: IO[bytes], deadline: float, stop: threading.Event) -> str:
    """Komut kendi bittiyse boş metin, durdurulması gerekiyorsa nedeni."""
    while True:
        try:
            process.wait(POLL_SECONDS)
            return ""
        except subprocess.TimeoutExpired:
            pass
        if stop.is_set():
            return t("İptal edildi")
        if time.monotonic() > deadline:
            return t("Zaman aşımı")
        if os.fstat(output.fileno()).st_size > MAX_OUTPUT_FILE_BYTES:
            return t("Çıktı çok büyüdü")


def _read_output(path: str) -> str:
    # Komutun açtığı dosya konumu, arkada kalan süreçle ortaktır; ayrı açılmazsa araya onun yazdığı girer.
    with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_TEMPORARY)) as output:
        size = output.seek(0, os.SEEK_END)
        output.seek(0)
        if size <= 2 * SAMPLE_BYTES:
            head = tail = _to_utf8(output.read(size))
            size = len(head)
        else:
            head = _to_utf8(_CUT_END.sub(b"", output.read(SAMPLE_BYTES)))
            output.seek(size - SAMPLE_BYTES)
            tail = _to_utf8(_CUT_START.sub(b"", output.read(SAMPLE_BYTES)))
    skipped = size - HEAD_BYTES - TAIL_BYTES
    if skipped <= 0:
        return _clean(head)
    return t(
        "{head}\n[… ortadan {skipped} bayt çıkarıldı …]\n{tail}",
        head=_clean(head[:HEAD_BYTES]),
        skipped=skipped,
        tail=_clean(tail[-TAIL_BYTES:]),
    )


def _to_utf8(data: bytes) -> bytes:
    """net, robocopy gibi programlar konsol UTF-8 iken de OEM kod sayfasıyla yazar; o satırlar çevrilir."""
    lines = _PADDING.sub(b"", data).split(b"\n")
    for number, line in enumerate(lines):
        try:
            line.decode("utf-8")
        except UnicodeDecodeError:
            lines[number] = line.decode("mbcs" if max(line) >= 0xC0 else "oem", "replace").encode("utf-8")
    return b"\n".join(lines)


def _clean(data: bytes) -> str:
    # Baştan ya da sondan yarım kesilmiş karakter gösterilmez.
    text = data.decode("utf-8", "replace").strip("\ufffd")
    text = _ANSI.sub("", text).replace("\r\n", "\n")
    # İlk satırın başındaki boşluk kalır: sağa yaslı tablo başlığı sütunundan kaymasın.
    return re.sub(r"\A(?:[ \t]*\n)+", "", text).rstrip()


def _status(outcome: _Outcome) -> str:
    duration = t("{seconds} sn", seconds=decimal(f"{outcome.seconds:.1f}"))
    if outcome.stopped:
        return t(
            "{stopped}: komut ve başlattığı bütün süreçler {duration} sonra durduruldu.",
            stopped=outcome.stopped,
            duration=duration,
        )
    return " ".join(
        filter(
            None,
            [
                t("Çıkış kodu: {exit_code} ({duration})", exit_code=outcome.exit_code, duration=duration),
                outcome.note,
            ],
        )
    )


def _report(outcome: _Outcome, folder: Path) -> str:
    return t(
        "{outcome}\nKlasör: {folder}\nÇıktı:\n{output}",
        outcome=_status(outcome),
        folder=folder,
        output=outcome.output or t("(çıktı yok)"),
    )
