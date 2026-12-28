"""Doti'nin kendini güncellemesi: yeni sürümü GitHub'da arar, indirir, doğrular ve kurulumunu başlatır.

Çalışan program kendi dosyalarının üstüne yazamaz. Kurulum bu yüzden Doti kapanırken ayrı bir süreç olarak
başlatılır; istenirse bitince Doti'yi yeniden açar.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
import psutil
from pydantic import BaseModel, ValidationError

from doti import __version__
from doti.core import program
from doti.core.config import updates_dir
from doti.core.language import later, t
from doti.core.paths import disk_error
from doti.core.program import version_numbers
from doti.engine.catalog import EngineError, RemoteFile
from doti.engine.download import Phase, Progress, download, ensure_free_space, is_intact, new_client

_LATEST = "https://api.github.com/repos/D3XSIM/Doti/releases/latest"
_DOWNLOADS = "https://github.com/"
_MAX_SIZE = 1024**3
_UNPACKED = 400 * 1024 * 1024  # kurulan dosyaların kapladığı yerden fazlası
_EVERY, _RETRY = 6 * 60 * 60, 15 * 60  # saniye
_SETUP_LEAVES = 50  # Doti'yi yeniden açan kurulumun kapanması için beklenen 0,2 saniyeler
_SETUP_NAME = "Doti-Kurulum-{}.exe"  # paket/kurulum.iss: OutputBaseFilename
_DOTI_OPEN = later(
    "Doti başka bir yerde daha açık: terminalde ya da çalışan bir zamanlanmış görevde. "
    "O kapanınca yeniden dene."
)
_SETUP_OPEN = later("Başka bir Doti kurulumu açık. O bitince yeniden dene.")

Stage = Literal["source", "idle", "checking", "current", "downloading", "ready", "failed"]


class UpdateError(EngineError):
    pass


class SetupLostError(UpdateError):
    """İnmiş dosya artık yok ya da değişmiş; ``Updater.check`` yeniden indirir."""


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    notes: str  # yeniliklerin yazdığı sayfa
    file: RemoteFile

    @property
    def setup(self) -> Path:
        return updates_dir() / self.file.name


class _Asset(BaseModel):
    name: str
    size: int
    browser_download_url: str
    digest: str | None = None


class _Latest(BaseModel):
    tag_name: str
    html_url: str
    assets: list[_Asset]


class Updater:
    """``on_change`` durum her değiştiğinde çağrılır. Kaynaktan çalışan Doti kendini güncellemez."""

    def __init__(self, on_change: Callable[[], None]) -> None:
        self.stage: Stage = "idle" if program.installed() else "source"
        self.release: Release | None = None  # inen ya da kurulmayı bekleyen sürüm
        self.percent = 0
        self.error = ""
        self._on_change = on_change
        self._at_work = asyncio.Lock()
        self._waiting: Release | None = None  # kurulmayı bekleyen; yenisi inene kadar kurulabilir kalır

    @property
    def ready(self) -> Release | None:
        return self.release if self.stage == "ready" else None

    async def watch(self, is_on: Callable[[], bool]) -> None:
        """İptal edilene kadar arada bir bakar."""
        while self.stage != "source":
            if is_on():
                await self.check()
            await asyncio.sleep(_RETRY if self.stage == "failed" else _EVERY)

    async def check(self) -> None:
        """Yeni sürüm varsa indirir. Bir sorun çıkarsa atmaz, ``error``a yazar."""
        if self.stage == "source" or self._at_work.locked():
            return
        async with self._at_work:
            self._waiting = self.ready
            try:
                await self._look()
            except asyncio.CancelledError:
                self._settle("idle")
                raise
            except Exception as error:  # beklenmedik bir hata sonraki denemeleri de bitirmesin
                self.error = _reason(error)
                self._settle("failed")

    async def _look(self) -> None:
        if self._waiting and not await is_intact(self._waiting.setup, self._waiting.file):
            self._waiting = None
        if not self._waiting:
            self._enter("checking")
        async with new_client() as client:
            found = await _find_newer(client)
            if self._waiting and (not found or _is_older(found, self._waiting)):  # yayından çekilmiş
                self._waiting = None
            if not found:
                await asyncio.to_thread(_clear_except, None)
                return self._settle("current")
            if not await is_intact(found.setup, found.file):
                self.release, self.percent = found, 0
                self._enter("downloading")
                await asyncio.to_thread(found.setup.parent.mkdir, parents=True, exist_ok=True)
                ensure_free_space(found.setup.parent, found.file.size + _UNPACKED)
                await download(found.file, found.setup, client=client, progress=self._report)
            await asyncio.to_thread(_clear_except, found)
            self.release = found
            self._enter("ready")

    def _settle(self, stage: Stage) -> None:
        self.release = self._waiting
        self._enter("ready" if self._waiting else stage)

    def _enter(self, stage: Stage) -> None:
        self.stage = stage
        self._on_change()

    def _report(self, progress: Progress) -> None:
        percent = 100 * progress.done // progress.total
        if progress.phase is Phase.DOWNLOADING and percent != self.percent:
            self.percent = percent
            self._on_change()


def _is_older(one: Release, other: Release) -> bool:
    return version_numbers(one.version) < version_numbers(other.version)


def _reason(error: Exception) -> str:
    if isinstance(error, EngineError):
        return error.message
    if isinstance(error, OSError):
        return t("İnen dosya diske yazılamadı: {reason}", reason=disk_error(error))
    if isinstance(error, httpx.HTTPError):
        return t("GitHub'a ulaşılamadı. İnternetini kontrol edip yeniden dene.")
    return t("Beklenmeyen hata: {name}", name=type(error).__name__)


async def _find_newer(client: httpx.AsyncClient) -> Release | None:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"Doti/{__version__}"}
    response = await client.get(_LATEST, headers=headers)
    if response.status_code != 200:
        raise UpdateError(
            t("GitHub şu an sürüm bilgisini vermiyor (HTTP {status_code}).", status_code=response.status_code)
        )
    try:
        latest = _Latest.model_validate_json(response.content)
    except ValidationError:
        raise UpdateError(t("GitHub'dan anlaşılmayan bir cevap geldi.")) from None
    version = latest.tag_name.removeprefix("v")
    if version_numbers(version) <= version_numbers(__version__):
        return None
    name = _SETUP_NAME.format(version)
    asset = next((each for each in latest.assets if each.name == name), None)
    if asset is None:
        raise UpdateError(t("Doti {version} yayınlanmış ama kurulum dosyası henüz yok.", version=version))
    digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.digest or "")
    is_ours = asset.browser_download_url.startswith(_DOWNLOADS)
    if not digest or not is_ours or not 0 < asset.size <= _MAX_SIZE:
        raise UpdateError(
            t("Doti {version} indirilmedi: kurulum dosyasının bilgileri eksik ya da hatalı.", version=version)
        )
    file = RemoteFile(name, asset.browser_download_url, asset.size, digest[1])
    return Release(version, latest.html_url, file)


def _clear_except(release: Release | None) -> None:
    keep = {_SETUP_NAME.format(__version__), release and release.file.name}  # ilki ``finish_previous``ın işi
    for file in updates_dir().glob("*"):
        if file.name not in keep:
            with contextlib.suppress(OSError):
                file.unlink()


async def finish_previous() -> bool:
    """Kurulmuş sürümlerin dosyalarını siler. Doti son açılışından beri güncellendiyse ``True``."""
    is_updated = False
    for file in await asyncio.to_thread(lambda: list(updates_dir().glob(_SETUP_NAME.format("*")))):
        version = file.name.removeprefix("Doti-Kurulum-").removesuffix(".exe")
        if version_numbers(version) > version_numbers(__version__):
            continue
        for _ in range(_SETUP_LEAVES):
            try:
                file.unlink(missing_ok=True)
                is_updated |= version == __version__
                break
            except OSError:
                await asyncio.sleep(0.2)
    return is_updated


# --- kurulum ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Setup:
    """Doti kapanırken başlatılacak kurulum."""

    release: Release
    reopen: bool  # bitince Doti açılsın

    def check(self) -> None:
        """Kurulum başlayamayacaksa nedenini ``UpdateError`` ile söyler."""
        if reason := _in_the_way():
            raise UpdateError(reason)
        path = self.release.setup
        try:
            with path.open("rb") as file:
                is_same = hashlib.file_digest(file, "sha256").hexdigest() == self.release.file.sha256
        except OSError:
            is_same = False
        if not is_same:
            raise SetupLostError(t("İnen kurulum dosyası silinmiş ya da değişmiş; yeniden indiriliyor."))

    def start(self) -> None:
        self.check()
        program.let_setup_in()
        # Başka bir Doti sürümünün kurulumu da bu sözcükleri tanımalı: paket/kurulum.iss
        command = [str(self.release.setup), "/SILENT", "/NORESTART", f"/YENIDENAC={int(self.reopen)}"]
        nothing = subprocess.DEVNULL
        try:
            subprocess.Popen(command, cwd=updates_dir(), stdin=nothing, stdout=nothing, stderr=nothing)
        except OSError as error:
            raise UpdateError(
                t("Güncelleme başlatılamadı: {reason}", reason=error.strerror or error)
            ) from error


def _in_the_way() -> str:
    """Kurulumun beklemesine ya da çakışmasına yol açacak bir program açıksa söylenecek neden."""
    if program.is_held(program.INSTALLING):
        return t(_SETUP_OPEN)
    folder = program.own_folder()
    for process in psutil.process_iter(["exe"]):
        path = Path(process.info["exe"] or "")
        if path.parent == folder and process.pid != os.getpid():
            return t(_DOTI_OPEN)
        if path.name.startswith(_SETUP_NAME.partition("{")[0]):  # Doti'nin kapanmasını bekliyor olabilir
            return t(_SETUP_OPEN)
    return ""
