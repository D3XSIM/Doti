"""Büyük dosyaları kaldığı yerden sürdürerek indirir, doğrular ve güvenle açar."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import threading
import time
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PureWindowsPath
from typing import BinaryIO
from uuid import uuid4

import httpx

from doti.core.language import later, t
from doti.core.paths import disk_error
from doti.engine.catalog import EngineError, RemoteFile, format_size

_CHUNK = 1024 * 1024
_HASH_BLOCK = 8 * 1024 * 1024
_MAX_ATTEMPTS = 6
_MAX_WAIT = 30.0
_DISK_MARGIN = 512 * 1024 * 1024
_TIMEOUT = httpx.Timeout(60.0, connect=20.0)


class DownloadError(EngineError):
    pass


class _RetryableError(Exception):
    """Geçici sorun; biraz bekleyip kaldığı yerden sürdürmek mantıklı."""


class Phase(StrEnum):
    DOWNLOADING = later("indiriliyor")
    VERIFYING = later("doğrulanıyor")
    EXTRACTING = later("açılıyor")


@dataclass(frozen=True, slots=True)
class Progress:
    name: str
    phase: Phase
    done: int
    total: int


ProgressCallback = Callable[[Progress], None]


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(follow_redirects=True, timeout=_TIMEOUT)


def part_path(target: Path) -> Path:
    return target.with_name(target.name + ".part")


def ensure_free_space(folder: Path, needed: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < needed + _DISK_MARGIN:
        raise DownloadError(
            t(
                "Diskte yer yetmiyor: {needed} gerekli, {free} boş ({anchor}).",
                needed=format_size(needed + _DISK_MARGIN),
                free=format_size(free),
                anchor=folder.anchor,
            )
        )


# --- indirme -------------------------------------------------------------------------------


async def download(
    file: RemoteFile,
    target: Path,
    *,
    client: httpx.AsyncClient,
    progress: ProgressCallback | None = None,
    backoff: float = 1.0,
) -> None:
    """``file``'ı ``target``'a indirir. Hedef ad ancak boyut ve SHA-256 tutunca ortaya çıkar.

    İptal edilirse ``.part`` dosyası kalır ve sonraki çağrı oradan sürer.
    """
    part = part_path(target)
    try:
        await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
        await _fetch_all(file, part, client, progress, backoff)
        if await sha256_of(part, file.name, progress) != file.sha256:
            await asyncio.to_thread(part.unlink)
            raise DownloadError(
                t(
                    "{name} bozuk indi (SHA-256 özeti tutmuyor), yarım dosya silindi. Yeniden dene.",
                    name=file.name,
                )
            )
        await asyncio.to_thread(replace_with_retry, part, target)
    except OSError as error:
        raise DownloadError(
            t("{name} diske yazılamadı: {reason}", name=file.name, reason=disk_error(error))
        ) from error


async def _fetch_all(
    file: RemoteFile,
    part: Path,
    client: httpx.AsyncClient,
    progress: ProgressCallback | None,
    backoff: float,
) -> None:
    failures = 0
    while (start := _resume_offset(part, file.size)) < file.size:
        ensure_free_space(part.parent, file.size - start)
        try:
            await _fetch_once(file, part, start, client, progress)
        except (httpx.TransportError, _RetryableError) as error:
            # İlerleme olduysa bağlantı çalışıyor demektir; sayaç baştan başlar.
            failures = 1 if _file_size(part) > start else failures + 1
            if failures >= _MAX_ATTEMPTS:
                kept = t("; inen kısım duruyor, kaldığı yerden sürer") if _file_size(part) else ""
                raise DownloadError(
                    t(
                        "{name} indirilemedi: {error} İnternetini kontrol edip yeniden dene{kept}.",
                        name=file.name,
                        error=_describe(error),
                        kept=kept,
                    )
                ) from error
            await asyncio.sleep(min(backoff * 2 ** (failures - 1), _MAX_WAIT))


async def _fetch_once(
    file: RemoteFile,
    part: Path,
    start: int,
    client: httpx.AsyncClient,
    progress: ProgressCallback | None,
) -> None:
    headers = {"Accept-Encoding": "identity"}
    if start:
        headers["Range"] = f"bytes={start}-"
    async with client.stream("GET", file.url, headers=headers) as response:
        offset = _accepted_offset(response, file, start)
        if offset is None:
            await asyncio.to_thread(part.unlink, missing_ok=True)
            raise _RetryableError(t("sunucu dosyanın kalanını veremedi."))
        output = await asyncio.to_thread(part.open, "ab" if offset else "wb")
        try:
            await _write_body(response, output, file, offset, progress)
        finally:
            output.close()


async def _write_body(
    response: httpx.Response,
    output: BinaryIO,
    file: RemoteFile,
    done: int,
    progress: ProgressCallback | None,
) -> None:
    waiting = bytearray()  # şifreli bağlantıda 16 KB'lık gelen parçaları tek tek yazmak hızı yarıya indiriyor
    try:
        async for chunk in response.aiter_raw():
            done += len(chunk)
            if done > file.size:
                raise DownloadError(
                    t("{name} beklenenden büyük geliyor, indirme durduruldu.", name=file.name)
                )
            waiting += chunk
            if len(waiting) >= _CHUNK or done == file.size:
                block, waiting = waiting, bytearray()  # iptalde aynı parça iki kez yazılmasın
                await asyncio.to_thread(output.write, block)
                _report(progress, file.name, Phase.DOWNLOADING, done, file.size)
    finally:
        output.write(waiting)  # bağlantı koptuysa inen kısım boşa gitmesin
    if done < file.size:
        raise _RetryableError(t("bağlantı yarıda kesildi."))


def _accepted_offset(response: httpx.Response, file: RemoteFile, start: int) -> int | None:
    """Gelen gövdenin dosyada nereye yazılacağı; ``None`` ise yarım dosya kullanılamaz."""
    status = response.status_code
    if status in (408, 429) or status >= 500:
        raise _RetryableError(t("sunucu şu an yanıt veremiyor (HTTP {status}).", status=status))
    if status == 416:
        return None
    if status == 206:
        match = re.fullmatch(r"bytes (\d+)-\d+/(\d+|\*)", response.headers.get("Content-Range", ""))
        if match is None or int(match[1]) != start:
            return None
        if match[2] != "*":
            _require_size(file, int(match[2]))
        return start
    if status != 200:
        raise DownloadError(
            t("{name} indirilemedi: sunucu HTTP {status} döndürdü.", name=file.name, status=status)
        )
    if length := response.headers.get("Content-Length"):
        _require_size(file, int(length))
    return 0  # sunucu Range'i yok saydı ya da baştan başlıyoruz


def _require_size(file: RemoteFile, actual: int) -> None:
    if actual != file.size:
        raise DownloadError(
            t(
                "{name} sunucuda değişmiş: {size} bayt bekleniyordu, {actual} bayt var. Doti'yi güncelle.",
                name=file.name,
                size=file.size,
                actual=actual,
            )
        )


def _resume_offset(part: Path, size: int) -> int:
    offset = _file_size(part)
    if offset > size:
        part.unlink()
        return 0
    return offset


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def _describe(error: Exception) -> str:
    if isinstance(error, _RetryableError):
        return str(error)
    if isinstance(error, httpx.TimeoutException):
        return t("sunucu zamanında yanıt vermedi.")
    return t("bağlantı kurulamadı ya da koptu.")


# --- doğrulama -----------------------------------------------------------------------------


async def is_intact(path: Path, file: RemoteFile, progress: ProgressCallback | None = None) -> bool:
    """Dosya yerinde mi, tam mı? Boyutu tutmayan dosyanın özeti boşuna hesaplanmaz."""
    if _file_size(path) != file.size:
        return False
    try:
        return await sha256_of(path, file.name, progress) == file.sha256
    except OSError:
        return False


async def sha256_of(path: Path, name: str, progress: ProgressCallback | None = None) -> str:
    cancelled = threading.Event()
    loop = asyncio.get_running_loop()
    total = _file_size(path)

    def report(done: int) -> None:
        loop.call_soon_threadsafe(_report, progress, name, Phase.VERIFYING, done, total)

    try:
        return await asyncio.to_thread(_hash_file, path, report, cancelled)
    finally:
        # İptalde iş parçacığı kendiliğinden durmaz; gigabaytlarca okumaya devam etmesin.
        cancelled.set()


def _hash_file(path: Path, report: Callable[[int], None], cancelled: threading.Event) -> str:
    digest = hashlib.sha256()
    done = 0
    with path.open("rb") as source:
        while not cancelled.is_set() and (block := source.read(_HASH_BLOCK)):
            digest.update(block)
            done += len(block)
            if not cancelled.is_set():
                report(done)
    return digest.hexdigest()


def _report(progress: ProgressCallback | None, name: str, phase: Phase, done: int, total: int) -> None:
    if progress:
        progress(Progress(name, phase, done, total))


# --- arşiv ---------------------------------------------------------------------------------


async def extract_zips(
    archives: Sequence[Path], target: Path, progress: ProgressCallback | None = None
) -> None:
    """Arşivleri tek klasörde birleştirir. Yarım kalırsa ``target`` hiç oluşmaz."""
    cancelled = threading.Event()
    loop = asyncio.get_running_loop()

    def report(name: str, done: int, total: int) -> None:
        loop.call_soon_threadsafe(_report, progress, name, Phase.EXTRACTING, done, total)

    try:
        await asyncio.to_thread(_extract_all, archives, target, report, cancelled)
    except (OSError, zipfile.BadZipFile) as error:
        raise DownloadError(t("Arşiv açılamadı: {error}", error=error)) from error
    finally:
        cancelled.set()


def _extract_all(
    archives: Sequence[Path],
    target: Path,
    report: Callable[[str, int, int], None],
    cancelled: threading.Event,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    for leftover in target.parent.glob(f".{target.name}-*"):  # açarken öldürülen kurulumdan
        if leftover.is_dir() and not _in_use_mark(leftover).exists():
            shutil.rmtree(leftover, ignore_errors=True)
    staging = target.with_name(f".{target.name}-{uuid4().hex[:12]}")
    # O_TEMPORARY: süreç nasıl biterse bitsin Windows işareti siler.
    mark = os.open(_in_use_mark(staging), os.O_CREAT | os.O_EXCL | os.O_TEMPORARY)
    with os.fdopen(mark):
        try:
            staging.mkdir()
            for archive in archives:
                _extract_one(archive, staging, report, cancelled)
            if cancelled.is_set():
                return
            if target.exists():
                shutil.rmtree(target)
            replace_with_retry(staging, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def _in_use_mark(staging: Path) -> Path:
    return staging.with_name(f"{staging.name}.acik")


def _extract_one(
    archive: Path,
    staging: Path,
    report: Callable[[str, int, int], None],
    cancelled: threading.Event,
) -> None:
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        # Tek bir kötü yol varsa hiçbir şey açılmasın diye hepsi önceden denetlenir.
        for member in members:
            _reject_unsafe_name(member.filename, archive.name)
        total = sum(member.file_size for member in members)
        ensure_free_space(staging, total)
        done = 0
        for member in members:
            if cancelled.is_set():
                return
            bundle.extract(member, staging)
            done += member.file_size
            report(archive.name, done, total)


def _reject_unsafe_name(name: str, archive: str) -> None:
    # PureWindowsPath iki tür bölü çizgisini de ayırır; ':' sürücü harfini ve gizli akışları yakalar.
    path = PureWindowsPath(name)
    if path.is_absolute() or path.root or ".." in path.parts or ":" in name:
        raise DownloadError(
            t(
                "{archive} güvenli değil: klasörün dışına yazmaya çalışıyor ({name}).",
                archive=archive,
                name=name,
            )
        )


def replace_with_retry(source: Path, target: Path) -> None:
    """Virüs tarayıcı yeni dosyayı kısa süre açık tutabilir; o yüzden birkaç kez denenir."""
    for _ in range(10):
        try:
            source.replace(target)
            return
        except PermissionError:
            time.sleep(0.2)
    source.replace(target)
