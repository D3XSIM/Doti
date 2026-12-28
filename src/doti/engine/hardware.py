"""Donanımı algılar; uygun motoru ve modeli Türkçe gerekçesiyle önerir."""

from __future__ import annotations

import os
import subprocess
import winreg
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path

import psutil

from doti.core.language import t
from doti.engine.catalog import QWEN_4B, QWEN_9B, Backend, LocalModel, format_size

GIB = 1024**3
# CUDA 12.x programlarının Windows'ta istediği en eski sürücü.
_MIN_CUDA_DRIVER = (528, 33)
# Paylaşımlı bellekli tümleşik kartlarda Vulkan, işlemciden hızlı değil; onları elemek için sınır.
_MIN_VULKAN_VRAM = int(3.5 * GIB)
# 9B model + görüntü eki + 32K bağlam yaklaşık bu kadar ekran belleği istiyor.
_VRAM_FOR_9B = int(7.5 * GIB)
_LOW_RAM = int(7.5 * GIB)
_DISPLAY_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


@dataclass(frozen=True, slots=True)
class Gpu:
    name: str
    total_vram: int
    free_vram: int | None = None  # yalnızca NVIDIA'da bilinir
    driver: str = ""
    is_nvidia: bool = False


@dataclass(frozen=True, slots=True)
class Hardware:
    gpus: tuple[Gpu, ...]
    total_ram: int
    free_ram: int
    has_vulkan: bool


@dataclass(frozen=True, slots=True)
class Recommendation:
    backend: Backend
    model: LocalModel
    reason: str


def detect_hardware() -> Hardware:
    """Birkaç yüz milisaniye sürebilir (nvidia-smi); arayüzden ayrı iş parçacığında çağrılmalı."""
    memory = psutil.virtual_memory()
    registry = _registry_gpus()
    try:
        nvidia = _nvidia_gpus()
    except subprocess.TimeoutExpired:
        # Bilgisayar çok yavaşladı; kart yerinde, sürücüsü kayıt defterinden bilinir.
        nvidia = [gpu for gpu in registry if gpu.is_nvidia]
    # nvidia-smi kart bulamadıysa kayıt defterindeki NVIDIA sökülmüş olabilir, sürücüsüne güvenilmez.
    others = [replace(gpu, driver="") for gpu in registry if not (nvidia and gpu.is_nvidia)]
    return Hardware(
        gpus=(*nvidia, *others),
        total_ram=memory.total,
        free_ram=memory.available,
        has_vulkan=(_system32() / "vulkan-1.dll").exists(),
    )


def recommend(hardware: Hardware) -> Recommendation:
    backend, gpu, backend_reason = _choose_backend(hardware)
    model, model_reason = _choose_model(hardware, gpu)
    return Recommendation(backend, model, f"{backend_reason} {model_reason}")


def _choose_backend(hardware: Hardware) -> tuple[Backend, Gpu | None, str]:
    gpus = sorted(hardware.gpus, key=lambda gpu: gpu.total_vram, reverse=True)
    nvidia = next((gpu for gpu in gpus if gpu.is_nvidia), None)
    if nvidia and _driver_version(nvidia.driver) >= _MIN_CUDA_DRIVER:
        return (
            Backend.CUDA,
            nvidia,
            t("{nvidia} bulundu, CUDA ile en hızlı böyle çalışır.", nvidia=_describe(nvidia)),
        )

    strongest = gpus[0] if gpus else None
    if hardware.has_vulkan and strongest and strongest.total_vram >= _MIN_VULKAN_VRAM:
        note = t(" NVIDIA sürücüsü CUDA için eski, güncellersen hızlanır.") if strongest.is_nvidia else ""
        return (
            Backend.VULKAN,
            strongest,
            t("{strongest} bulundu, Vulkan kullanılacak.{note}", strongest=_describe(strongest), note=note),
        )
    return Backend.CPU, None, t("Uygun bir ekran kartı bulunamadı, model işlemcide çalışacak; yavaş olur.")


def _choose_model(hardware: Hardware, gpu: Gpu | None) -> tuple[LocalModel, str]:
    if gpu and gpu.total_vram >= _VRAM_FOR_9B:
        return QWEN_9B, t("Ekran belleği {title} için yeterli.", title=QWEN_9B.title)
    if hardware.total_ram < _LOW_RAM:
        ram = format_size(hardware.total_ram)
        return QWEN_4B, t(
            "Bellek az ({ram}); küçük model bile zorlanabilir, bulut modeli daha rahat olur.", ram=ram
        )
    if gpu:
        return QWEN_4B, t("Ekran belleğine sığması için küçük model ({title}) uygun.", title=QWEN_4B.title)
    return QWEN_4B, t("İşlemcide beklemeyi azaltmak için küçük model ({title}) uygun.", title=QWEN_4B.title)


def _describe(gpu: Gpu) -> str:
    return f"{gpu.name} ({format_size(gpu.total_vram)})"


def _driver_version(text: str) -> tuple[int, ...]:
    with suppress(ValueError):
        return tuple(int(part) for part in text.split("."))
    return ()


def _system32() -> Path:
    return Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"


def _nvidia_smi() -> Path | None:
    # PATH aranmaz: Windows'ta arama bulunulan klasörden başlar, orada sahte bir exe olabilir.
    program_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    candidates = (
        _system32() / "nvidia-smi.exe",
        program_files / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe",
    )
    return next((path for path in candidates if path.exists()), None)


def _nvidia_gpus() -> list[Gpu]:
    """Zamanında cevap gelmezse ``subprocess.TimeoutExpired`` yükselir."""
    executable = _nvidia_smi()
    if executable is None:
        return []
    command = [
        str(executable),
        "--query-gpu=memory.total,memory.free,driver_version,name",
        "--format=csv,noheader,nounits",
    ]
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,  # pencereli programın girdisi geçersiz olabilir, süreç hiç açılmazdı
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    return _parse_nvidia_smi(result.stdout)


def _parse_nvidia_smi(output: str) -> list[Gpu]:
    gpus = []
    for line in output.splitlines():
        parts = [part.strip() for part in line.split(",", 3)]
        # Bazı kartlar bellek yerine "[N/A]" yazar; belleği bilinmeyen kart öneride kullanılamaz.
        if len(parts) != 4 or not parts[0].isdigit():
            continue
        free = int(parts[1]) * 1024**2 if parts[1].isdigit() else None
        gpus.append(Gpu(parts[3], int(parts[0]) * 1024**2, free, parts[2], is_nvidia=True))
    return gpus


def _registry_gpus() -> list[Gpu]:
    """Sürücülerin kayıt defterine yazdığı ad ve bellek; WMI'dan hızlı ve 4 GB'ta takılmıyor."""
    gpus = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS) as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                if gpu := _registry_gpu(root, winreg.EnumKey(root, index)):
                    gpus.append(gpu)
    except OSError:
        return gpus
    return gpus


def _registry_gpu(root: winreg.HKEYType, name: str) -> Gpu | None:
    try:
        with winreg.OpenKey(root, name) as key:
            title = str(winreg.QueryValueEx(key, "DriverDesc")[0])
            memory = winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")[0]
            version = str(winreg.QueryValueEx(key, "DriverVersion")[0])
    except OSError:
        return None
    if not isinstance(memory, int):
        return None
    is_nvidia = "nvidia" in title.lower()
    return Gpu(title, memory, driver=_registry_driver(version) if is_nvidia else "", is_nvidia=is_nvidia)


def _registry_driver(version: str) -> str:
    """Windows NVIDIA sürümünü ``32.0.16.1088`` diye yazar; bilinen adı son beş rakamdır: ``610.88``."""
    parts = version.split(".")
    if len(parts) != 4 or not all(part.isdecimal() for part in parts):
        return ""
    digits = (parts[2] + parts[3].zfill(4))[-5:]
    return f"{digits[:3]}.{digits[3:]}"
