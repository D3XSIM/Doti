"""Yerel motorun kurulumu: önce neyin eksik olduğunu söyler, onay gelirse indirip kurar."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

import httpx

from doti.core.config import Settings, downloads_dir, home_dir
from doti.core.language import t
from doti.engine.catalog import (
    ENGINE_BUILDS,
    LOCAL_MODELS,
    SERVER_EXE,
    Backend,
    EngineBuild,
    EngineError,
    LocalModel,
    RemoteFile,
    find_model,
)
from doti.engine.download import (
    ProgressCallback,
    download,
    ensure_free_space,
    extract_zips,
    is_intact,
    new_client,
    part_path,
    replace_with_retry,
)
from doti.engine.hardware import Hardware, detect_hardware, recommend
from doti.engine.server import LlamaServer


@dataclass(frozen=True, slots=True)
class Installation:
    """Kurulu motorun ve modelin yolları."""

    backend: Backend
    executable: Path
    model: LocalModel

    @property
    def weights_path(self) -> Path:
        return self.model.weights_path

    @property
    def mmproj_path(self) -> Path:
        return self.model.mmproj_path


@dataclass(frozen=True, slots=True)
class PendingDownload:
    file: RemoteFile
    already: int  # önceki denemeden kalan, yeniden inmeyecek bayt

    @property
    def remaining(self) -> int:
        return self.file.size - self.already


@dataclass(frozen=True, slots=True)
class SetupPlan:
    installation: Installation
    build: EngineBuild
    downloads: tuple[PendingDownload, ...]  # kullanıcıya sorulacak olanlar
    reusable: tuple[RemoteFile, ...]  # indirilenler klasöründe hazır bekleyen, doğrulanmış dosyalar
    engine_missing: bool
    reason: str = ""  # modeli Doti seçtiyse nedeni

    @property
    def is_ready(self) -> bool:
        return not (self.downloads or self.reusable or self.engine_missing)

    @property
    def remaining_bytes(self) -> int:
        return sum(item.remaining for item in self.downloads)


def installed_models() -> list[LocalModel]:
    """Bütün dosyaları bu bilgisayarda olanlar."""
    return [model for model in LOCAL_MODELS.values() if not _missing(model)]


def remaining_bytes(model: LocalModel) -> int:
    """İnmemiş ya da indirmesi yarıda kalmış modelin daha ineceği."""
    return sum(file.size - _partial_size(_download_target(model, file), file) for file in _missing(model))


async def prepare(
    settings: Settings,
    progress: ProgressCallback | None = None,
    *,
    hardware: Hardware | None = None,
) -> SetupPlan:
    """Neyin kurulu, neyin eksik olduğuna bakar. İndirmez, kurulu dosyalara dokunmaz.

    ``progress`` yalnızca indirilenler klasöründe bulunan büyük dosyalar doğrulanırken çağrılır.
    """
    chosen = find_model(settings.local_model) if settings.local_model else None
    suggestion = recommend(hardware or await asyncio.to_thread(detect_hardware))
    model, build = chosen or suggestion.model, ENGINE_BUILDS[suggestion.backend]

    engine_missing = not build.executable.exists()
    wanted = [*build.archives] if engine_missing else []
    wanted += _missing(model)

    downloads: list[PendingDownload] = []
    reusable: list[RemoteFile] = []
    for file in wanted:
        if await is_intact(downloads_dir() / file.name, file, progress):
            reusable.append(file)
        else:
            downloads.append(PendingDownload(file, _partial_size(_download_target(model, file), file)))
    return SetupPlan(
        installation=Installation(build.backend, build.executable, model),
        build=build,
        downloads=tuple(downloads),
        reusable=tuple(reusable),
        engine_missing=engine_missing,
        reason="" if chosen else suggestion.reason,
    )


async def install(
    plan: SetupPlan,
    progress: ProgressCallback | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> Installation:
    """Eksikleri indirir ve kurar. İptal edilirse yeniden ``prepare`` + ``install`` kaldığı yerden sürer."""
    model = plan.installation.model
    home = home_dir()
    await asyncio.to_thread(home.mkdir, parents=True, exist_ok=True)
    unpacked = plan.build.unpacked_size if plan.engine_missing else 0
    ensure_free_space(home, plan.remaining_bytes + unpacked)

    await asyncio.to_thread(_adopt_models, plan)
    if plan.downloads:
        async with nullcontext(client) if client else new_client() as session:
            for item in plan.downloads:
                target = _download_target(model, item.file)
                await download(item.file, target, client=session, progress=progress)
    if plan.engine_missing:
        await _install_engine(plan.build, progress)
    return plan.installation


def create_server(
    installation: Installation,
    settings: Settings,
    *,
    vision: bool = True,
    on_notice: Callable[[str], None] | None = None,
) -> LlamaServer:
    """``vision=False``: görüntü dosyası yüklenmeden başlar, ``enable_vision`` gerekince yükler."""
    return LlamaServer(
        installation.executable,
        installation.weights_path,
        model_id=installation.model.id,
        mmproj_path=installation.mmproj_path,
        vision=vision,
        context_length=settings.context_length,
        on_notice=on_notice,
    )


def _missing(model: LocalModel) -> list[RemoteFile]:
    return [file for file in (model.weights, model.mmproj) if not _is_installed(model, file)]


def _is_installed(model: LocalModel, file: RemoteFile) -> bool:
    """Hedef ad ancak özet doğrulandıktan sonra oluştuğu için açılışta boyuta bakmak yeter."""
    path = model.folder / file.name
    return path.exists() and path.stat().st_size == file.size


def _download_target(model: LocalModel, file: RemoteFile) -> Path:
    # Modeller doğrudan yerine iner; gigabaytlarca dosya sonradan taşınmaz.
    if file in (model.weights, model.mmproj):
        return model.folder / file.name
    return downloads_dir() / file.name


def _partial_size(target: Path, file: RemoteFile) -> int:
    part = part_path(target)
    return min(part.stat().st_size, file.size) if part.exists() else 0


def _adopt_models(plan: SetupPlan) -> None:
    model = plan.installation.model
    for file in plan.reusable:
        target = _download_target(model, file)
        source = downloads_dir() / file.name
        if target == source:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            replace_with_retry(source, target)
        except OSError as error:
            raise EngineError(
                t("{name} yerine taşınamadı: {reason}", name=file.name, reason=error.strerror or error)
            ) from error


async def _install_engine(build: EngineBuild, progress: ProgressCallback | None) -> None:
    archives = [downloads_dir() / file.name for file in build.archives]
    await extract_zips(archives, build.folder, progress)
    if not build.executable.exists():
        raise EngineError(t("Motor arşivinde {server_exe} bulunamadı.", server_exe=SERVER_EXE))
    for archive in archives:
        await asyncio.to_thread(archive.unlink, missing_ok=True)
