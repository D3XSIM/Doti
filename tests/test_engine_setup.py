from __future__ import annotations

import hashlib
import io
import subprocess
import zipfile
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from doti.core.config import Settings, downloads_dir
from doti.engine import catalog, hardware, setup
from doti.engine.catalog import Backend, EngineBuild, EngineError, LocalModel, RemoteFile
from doti.engine.download import part_path
from doti.engine.hardware import GIB, Gpu, Hardware, recommend


def _hardware(*gpus: Gpu, ram: int = 16, vulkan: bool = True) -> Hardware:
    return Hardware(gpus, ram * GIB, ram * GIB // 2, vulkan)


NVIDIA = Gpu("RTX 4070", 12 * GIB, 11 * GIB, "610.88", is_nvidia=True)
NO_GPU = _hardware()


@pytest.mark.parametrize(
    ("found", "backend", "model"),
    [
        (_hardware(NVIDIA), Backend.CUDA, "qwen3.5-9b"),
        (_hardware(replace(NVIDIA, total_vram=6 * GIB)), Backend.CUDA, "qwen3.5-4b"),
        (_hardware(replace(NVIDIA, driver="472.12")), Backend.VULKAN, "qwen3.5-9b"),
        (_hardware(Gpu("RX 7800", 16 * GIB)), Backend.VULKAN, "qwen3.5-9b"),
        (_hardware(Gpu("RX 7800", 16 * GIB), vulkan=False), Backend.CPU, "qwen3.5-4b"),
        (_hardware(Gpu("Intel UHD", GIB)), Backend.CPU, "qwen3.5-4b"),
        (_hardware(ram=4), Backend.CPU, "qwen3.5-4b"),
    ],
)
def test_recommendation(found: Hardware, backend: Backend, model: str) -> None:
    result = recommend(found)
    assert (result.backend, result.model.id) == (backend, model)
    assert result.reason


def test_nvidia_smi_output_is_parsed() -> None:
    output = "12282, 11092, 610.88, NVIDIA GeForce RTX 4070 SUPER\n[N/A], [N/A], 610.88, Garip Kart\n"
    gpus = hardware._parse_nvidia_smi(output)
    assert [gpu.name for gpu in gpus] == ["NVIDIA GeForce RTX 4070 SUPER"]
    assert gpus[0].total_vram == 12282 * 1024**2


def test_driver_version_is_read_from_the_registry_form() -> None:
    assert hardware._registry_driver("32.0.16.1088") == "610.88"
    assert hardware._registry_driver("27.21.14.5671") == "456.71"
    assert hardware._registry_driver("bozuk") == ""


def test_registry_tells_the_driver_of_the_card(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        "DriverDesc": "NVIDIA GeForce RTX 4070",
        "HardwareInformation.qwMemorySize": 12 * GIB,
        "DriverVersion": "32.0.16.1088",
    }
    monkeypatch.setattr(hardware.winreg, "OpenKey", lambda *_: nullcontext())
    monkeypatch.setattr(hardware.winreg, "QueryValueEx", lambda _, name: (values[name], 1))
    gpu = hardware._registry_gpu(None, "0000")
    assert gpu == Gpu("NVIDIA GeForce RTX 4070", 12 * GIB, driver="610.88", is_nvidia=True)


@pytest.mark.parametrize(
    ("failure", "backend"),
    [
        # Bilgisayar çok yavaşladıysa cevap gelmez: kart yerinde, kurulu CUDA motoru kullanılmalı.
        (subprocess.TimeoutExpired("nvidia-smi", 10), Backend.CUDA),
        # Sürücü "kart yok" derse kayıt defterindeki kart sökülmüş olabilir.
        (subprocess.CalledProcessError(9, "nvidia-smi"), Backend.VULKAN),
    ],
)
def test_card_is_known_when_nvidia_smi_does_not_answer(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, backend: Backend
) -> None:
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: Path("nvidia-smi.exe"))
    monkeypatch.setattr(hardware, "_registry_gpus", lambda: [NVIDIA])
    monkeypatch.setattr(hardware.subprocess, "run", Mock(side_effect=failure))
    found = replace(hardware.detect_hardware(), has_vulkan=True)
    assert recommend(found).backend is backend


def test_detection_works_on_this_machine() -> None:
    found = hardware.detect_hardware()
    assert found.total_ram > 0
    assert recommend(found).reason


def test_catalog_is_consistent() -> None:
    files = [file for build in catalog.ENGINE_BUILDS.values() for file in build.archives]
    files += [file for model in catalog.LOCAL_MODELS.values() for file in (model.weights, model.mmproj)]
    for file in files:
        assert file.url.startswith("https://") and file.url.endswith(file.name)
        assert len(file.sha256) == 64
        assert file.size > 0
    paths = {model.mmproj_path for model in catalog.LOCAL_MODELS.values()}
    assert len(paths) == len(catalog.LOCAL_MODELS)


# --- kurulum -------------------------------------------------------------------------------


def _zip_bytes(name: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(name, b"sahte")
    return buffer.getvalue()


CONTENT = {
    "motor.zip": _zip_bytes("llama-server.exe"),
    "model.gguf": b"agirlik" * 1000,
    "mmproj.gguf": b"goz" * 1000,
}


def _file(name: str) -> RemoteFile:
    data = CONTENT[name]
    return RemoteFile(name, f"https://ornek.test/{name}", len(data), hashlib.sha256(data).hexdigest())


@pytest.fixture
def requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setenv("DOTI_HOME", str(tmp_path))
    build = EngineBuild(Backend.CPU, (_file("motor.zip"),), 5)
    model = LocalModel("kucuk", "Küçük", "", _file("model.gguf"), _file("mmproj.gguf"))
    monkeypatch.setitem(setup.ENGINE_BUILDS, Backend.CPU, build)
    monkeypatch.setitem(catalog.LOCAL_MODELS, "kucuk", model)
    return []


SETTINGS = Settings(local_model="kucuk")


async def _stream(data: bytes):
    yield data


async def _install(plan: setup.SetupPlan, requests: list[str]) -> setup.Installation:
    def serve(request: httpx.Request) -> httpx.Response:
        name = request.url.path.lstrip("/")
        requests.append(name)
        data = CONTENT[name]
        if wanted := request.headers.get("Range"):
            start = int(wanted[6:-1])
            headers = {"Content-Range": f"bytes {start}-{len(data) - 1}/{len(data)}"}
            return httpx.Response(206, headers=headers, content=_stream(data[start:]))
        return httpx.Response(200, content=_stream(data))

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        return await setup.install(plan, client=client)


async def test_full_install_then_ready(requests: list[str]) -> None:
    plan = await setup.prepare(SETTINGS, hardware=NO_GPU)
    assert [item.file.name for item in plan.downloads] == ["motor.zip", "model.gguf", "mmproj.gguf"]
    assert plan.remaining_bytes == sum(len(data) for data in CONTENT.values())
    assert not plan.is_ready
    assert requests == []

    installed = await _install(plan, requests)
    assert installed.executable.read_bytes() == b"sahte"
    assert installed.weights_path.read_bytes() == CONTENT["model.gguf"]
    assert installed.mmproj_path.parent.name == "kucuk"
    assert list(downloads_dir().iterdir()) == []
    assert (await setup.prepare(SETTINGS, hardware=NO_GPU)).is_ready


async def test_a_model_counts_as_installed_only_when_all_of_it_is_here(requests: list[str]) -> None:
    model = catalog.LOCAL_MODELS["kucuk"]
    assert model not in setup.installed_models() and setup.remaining_bytes(model) == model.size
    model.folder.mkdir(parents=True)
    model.weights_path.write_bytes(CONTENT["model.gguf"])
    part_path(model.mmproj_path).write_bytes(CONTENT["mmproj.gguf"][:100])
    assert model not in setup.installed_models()
    assert setup.remaining_bytes(model) == len(CONTENT["mmproj.gguf"]) - 100
    model.mmproj_path.write_bytes(CONTENT["mmproj.gguf"])
    assert model in setup.installed_models() and setup.remaining_bytes(model) == 0


async def test_verified_files_in_downloads_are_reused(requests: list[str]) -> None:
    downloads_dir().mkdir(parents=True)
    for name, data in CONTENT.items():
        (downloads_dir() / name).write_bytes(data)
    plan = await setup.prepare(SETTINGS, hardware=NO_GPU)
    assert plan.downloads == ()
    assert not plan.is_ready
    installed = await _install(plan, requests)
    assert requests == []
    assert installed.weights_path.exists()
    assert installed.executable.exists()


async def test_corrupt_and_partial_files_are_not_reused(requests: list[str]) -> None:
    downloads_dir().mkdir(parents=True)
    size = len(CONTENT["model.gguf"])
    (downloads_dir() / "model.gguf").write_bytes(b"0" * size)
    (downloads_dir() / "mmproj.gguf").write_bytes(CONTENT["mmproj.gguf"][:10])
    part = part_path(catalog.LOCAL_MODELS["kucuk"].weights_path)
    part.parent.mkdir(parents=True)
    part.write_bytes(CONTENT["model.gguf"][:100])

    plan = await setup.prepare(SETTINGS, hardware=NO_GPU)
    remaining = {item.file.name: item.remaining for item in plan.downloads}
    assert remaining["model.gguf"] == size - 100
    assert len(remaining) == 3
    installed = await _install(plan, requests)
    assert installed.weights_path.read_bytes() == CONTENT["model.gguf"]


async def test_model_fits_this_computer_until_one_is_chosen() -> None:
    """Ekran kartı olmayan bilgisayara 6 GB'lık model öneriliyordu."""

    async def offered(settings: Settings, hardware: Hardware) -> tuple[str, str]:
        plan = await setup.prepare(settings, hardware=hardware)
        assert plan.downloads[-2].file in (plan.installation.model.weights, plan.installation.model.mmproj)
        return plan.installation.model.id, plan.reason

    assert await offered(Settings(), NO_GPU) == ("qwen3.5-4b", recommend(NO_GPU).reason)
    assert (await offered(Settings(), _hardware(NVIDIA)))[0] == "qwen3.5-9b"
    assert await offered(Settings(local_model="qwen3.5-9b"), NO_GPU) == ("qwen3.5-9b", "")


async def test_unknown_model_is_explained(requests: list[str]) -> None:
    with pytest.raises(EngineError, match=r"yok.*qwen3\.5-9b"):
        await setup.prepare(Settings(local_model="olmayan"), hardware=NO_GPU)


async def test_create_server_uses_settings(requests: list[str]) -> None:
    plan = await setup.prepare(SETTINGS, hardware=NO_GPU)
    settings = Settings(local_model="kucuk", context_length=16384)
    server = setup.create_server(plan.installation, settings, vision=False)
    assert (server.model_id, server.context_length, server.vision) == ("kucuk", 16384, False)
    assert "--mmproj" not in server._build_command()
    assert setup.create_server(plan.installation, settings, vision=True).vision
    await _install(plan, requests)
    server._start = AsyncMock()
    assert await server.enable_vision()
    assert "--mmproj" in server._build_command()
