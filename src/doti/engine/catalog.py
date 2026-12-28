"""Motorun ve yerel modellerin kataloğu: nereden iner, boyutu ve özeti nedir, nereye kurulur."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from doti.core.config import engine_dir, models_dir
from doti.core.language import decimal, later, t

ENGINE_VERSION = "b13368"
SERVER_EXE = "llama-server.exe"

_ENGINE_URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{ENGINE_VERSION}"
_MODEL_URL = "https://huggingface.co/unsloth"
_REVISIONS = {
    "Qwen3.5-9B-GGUF": "3885219b6810b007914f3a7950a8d1b469d598a5",
    "Qwen3.5-4B-GGUF": "e87f176479d0855a907a41277aca2f8ee7a09523",
}


class EngineError(Exception):
    """Kurulum ve motor hatalarının kökü. Mesajı kullanıcıya gösterilebilir Türkçedir."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class Backend(StrEnum):
    CUDA = "cuda"
    VULKAN = "vulkan"
    CPU = "cpu"


@dataclass(frozen=True, slots=True)
class RemoteFile:
    name: str
    url: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class EngineBuild:
    backend: Backend
    archives: tuple[RemoteFile, ...]
    unpacked_size: int

    @property
    def folder(self) -> Path:
        return engine_dir() / f"{ENGINE_VERSION}-{self.backend}"

    @property
    def executable(self) -> Path:
        return self.folder / SERVER_EXE


@dataclass(frozen=True, slots=True)
class LocalModel:
    id: str
    title: str
    about: str  # hangi bilgisayara uygun
    weights: RemoteFile
    mmproj: RemoteFile

    @property
    def folder(self) -> Path:
        """Her modelin klasörü ayrı: ``mmproj-F16.gguf`` adı bütün modellerde aynı."""
        return models_dir() / self.id

    @property
    def size(self) -> int:
        return self.weights.size + self.mmproj.size

    @property
    def weights_path(self) -> Path:
        return self.folder / self.weights.name

    @property
    def mmproj_path(self) -> Path:
        return self.folder / self.mmproj.name


def _archive(name: str, size: int, sha256: str) -> RemoteFile:
    return RemoteFile(name, f"{_ENGINE_URL}/{name}", size, sha256)


def _gguf(repo: str, name: str, size: int, sha256: str) -> RemoteFile:
    # Sürüm sabit: yayıncı dosyayı yenilerse özet tutmaz ve kurulum bozulurdu.
    return RemoteFile(name, f"{_MODEL_URL}/{repo}/resolve/{_REVISIONS[repo]}/{name}", size, sha256)


ENGINE_BUILDS: dict[Backend, EngineBuild] = {
    Backend.CUDA: EngineBuild(
        Backend.CUDA,
        (
            _archive(
                f"llama-{ENGINE_VERSION}-bin-win-cuda-12.4-x64.zip",
                389_543_210,
                "3295675782a69300436556f588fc56c3bd09200c6c9a259aca1114c0bcd56654",
            ),
            _archive(
                "cudart-llama-bin-win-cuda-12.4-x64.zip",
                391_443_627,
                "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6",
            ),
        ),
        unpacked_size=1_442_369_309,
    ),
    Backend.VULKAN: EngineBuild(
        Backend.VULKAN,
        (
            _archive(
                f"llama-{ENGINE_VERSION}-bin-win-vulkan-x64.zip",
                30_696_248,
                "77549767d85ad0fa04d8c5823394baad7b24ee032e2f444b065c65d51e125a07",
            ),
        ),
        unpacked_size=79_745_821,
    ),
    Backend.CPU: EngineBuild(
        Backend.CPU,
        (
            _archive(
                f"llama-{ENGINE_VERSION}-bin-win-cpu-x64.zip",
                27_446_602,
                "6ddc1b22f4d41c191097cb1474e6ccc64d76f006c2b178cb04c61e64cddc103f",
            ),
        ),
        unpacked_size=71_961_885,
    ),
}

QWEN_9B = LocalModel(
    id="qwen3.5-9b",
    title="Qwen3.5 9B",
    about=later("Daha akıllı. Ekran kartında en az 8 GB bellek ister."),
    weights=_gguf(
        "Qwen3.5-9B-GGUF",
        "Qwen3.5-9B-Q4_K_M.gguf",
        5_680_522_464,
        "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8",
    ),
    mmproj=_gguf(
        "Qwen3.5-9B-GGUF",
        "mmproj-F16.gguf",
        918_166_080,
        "f70dc3509053962b0d0d3ee8a7eacebf5d60aa560cad78254ae8698516ae029f",
    ),
)

QWEN_4B = LocalModel(
    id="qwen3.5-4b",
    title="Qwen3.5 4B",
    about=later("Daha küçük. Ekran kartı zayıf olan bilgisayarlar için."),
    weights=_gguf(
        "Qwen3.5-4B-GGUF",
        "Qwen3.5-4B-Q4_K_M.gguf",
        2_740_937_888,
        "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4",
    ),
    mmproj=_gguf(
        "Qwen3.5-4B-GGUF",
        "mmproj-F16.gguf",
        672_423_616,
        "cd88edcf8d031894960bb0c9c5b9b7e1fea6ebee02b9f7ce925a00d12891f864",
    ),
)

LOCAL_MODELS: dict[str, LocalModel] = {model.id: model for model in (QWEN_9B, QWEN_4B)}


def find_model(model_id: str) -> LocalModel:
    try:
        return LOCAL_MODELS[model_id]
    except KeyError:
        known = ", ".join(LOCAL_MODELS)
        raise EngineError(
            t("'{model_id}' adında bir yerel model yok. Seçenekler: {known}", model_id=model_id, known=known)
        ) from None


def format_size(size: int) -> str:
    """Windows Gezgini gibi 1024 tabanlı boyut."""
    if size >= 1024**3:
        return f"{decimal(f'{size / 1024**3:.1f}')} GB"
    return f"{max(size, 0) / 1024**2:.0f} MB"
