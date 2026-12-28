"""Konuşmayı bu bilgisayarda yazıya çevirir: whisper.cpp ile Whisper large-v3-turbo.

Motor her kayıt için bir kez çalışır. Açık kapı bırakmaz, sesi borudan alır (diske yazılmaz) ve bitince
belleği geri verir. Modeli yüklemesi, kullanıcı daha konuşurken başlatılarak saklanır.

Kendi başına yalnızca işlemciyi kullanır ve yavaştır. Sohbet motoru kuruluysa onun kütüphaneleriyle çalışır:
ekran kartında birkaç saniyelik söz bir buçuk saniyede yazılır, işlemcide on saniyeden çok sürer.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import threading
from pathlib import Path

import psutil

from doti.core.config import downloads_dir, engine_dir, logs_dir, models_dir
from doti.core.language import Language, t
from doti.engine.catalog import ENGINE_BUILDS, ENGINE_VERSION, EngineError, RemoteFile
from doti.engine.download import (
    ProgressCallback,
    download,
    ensure_free_space,
    extract_zips,
    new_client,
    part_path,
)
from doti.engine.server import DLL_NOT_FOUND, SupervisedProcess

_BUILD = "b5907"
# Sohbet motorunun, kütüphaneleri bu motorla denenmiş sürümü. O yenilenince çift yeniden denenmeli.
_SHARES_WITH = "b13368"
_SHARED = ("whisper-cli.exe", "whisper.dll")
_UNPACKED = 40 * 1024**2
_ENGINE = RemoteFile(
    name="whisper-bin-x64.zip",
    url=f"https://github.com/ggml-org/whisper.cpp/releases/download/{_BUILD}/whisper-bin-x64.zip",
    size=9_168_428,
    sha256="ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b",
)
_MODEL = RemoteFile(
    name="ggml-large-v3-turbo-q8_0.bin",
    url="https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/"
    "ggml-large-v3-turbo-q8_0.bin",
    size=874_188_075,
    sha256="317eb69c11673c9de1e1f0d459b253999804ec71ac4c23c17ecf5fbe24e259a1",
)
# Konuşma olmayan yerleri atar; Whisper sessizlikte cümle uydurabiliyor.
_DETECTOR = RemoteFile(
    name="ggml-silero-v6.2.0.bin",
    url="https://huggingface.co/ggml-org/whisper-vad/resolve/9ffd54a1e1ee413ddf265af9913beaf518d1639b/"
    "ggml-silero-v6.2.0.bin",
    size=885_098,
    sha256="2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987",
)


# --- kurulum -------------------------------------------------------------------------------


def _engine_folder() -> Path:
    return engine_dir() / f"whisper-{_BUILD}"


def _executable() -> Path:
    return _engine_folder() / "Release" / _SHARED[0]


def _models_folder() -> Path:
    return models_dir() / "whisper"


def _target(file: RemoteFile) -> Path:
    return (downloads_dir() if file is _ENGINE else _models_folder()) / file.name


def _size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def missing() -> list[RemoteFile]:
    """Hedef ad ancak özet doğrulanınca oluşur; burada boyuta bakmak yeter."""
    models = [file for file in (_MODEL, _DETECTOR) if _size(_target(file)) != file.size]
    return models if _executable().exists() else [_ENGINE, *models]


def remaining(file: RemoteFile) -> int:
    return file.size - min(_size(part_path(_target(file))), file.size)


async def install(progress: ProgressCallback | None = None) -> None:
    """Eksikleri indirir. İptal edilirse sonraki çağrı kaldığı yerden sürer."""
    wanted = missing()
    folder = _models_folder()
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    ensure_free_space(folder, sum(remaining(file) for file in wanted) + _UNPACKED)
    async with new_client() as client:
        for file in wanted:
            await download(file, _target(file), client=client, progress=progress)
            if file is _ENGINE:  # hemen açılır; model inerken vazgeçilirse yeniden inmesin
                await _unpack(_target(file), progress)


async def _unpack(archive: Path, progress: ProgressCallback | None) -> None:
    await extract_zips([archive], _engine_folder(), progress)
    if not _executable().exists():
        raise EngineError(t("Motor arşivinde {server_exe} bulunamadı.", server_exe=_executable().name))
    await asyncio.to_thread(archive.unlink, missing_ok=True)


def _engines() -> list[Path]:
    """Denenecek motorlar, hızlısı önce. Windows kütüphaneyi programın yanında arar: kopyası oraya konur."""
    chat = next((build.folder for build in ENGINE_BUILDS.values() if build.executable.exists()), None)
    if chat is None or ENGINE_VERSION != _SHARES_WITH:
        return [_executable()]
    try:
        for name in _SHARED:
            own, copy = _executable().with_name(name), chat / name
            if _size(copy) != _size(own):
                part = part_path(copy)
                shutil.copyfile(own, part)
                part.replace(copy)
    except OSError:
        return [_executable()]
    return [chat / _SHARED[0], _executable()]


# --- yazıya çevirme ------------------------------------------------------------------------


def _command(engine: Path, language: Language) -> list[str]:
    return [
        str(engine),
        # Motor yolları Windows'un eski kod sayfasıyla okuyor; kullanıcı adında ş varsa bulamazdı.
        *("--model", _MODEL.name),
        *("--vad", "--vad-model", _DETECTOR.name),
        *("--language", language),
        *("--threads", str(psutil.cpu_count(logical=False) or 4)),
        "--suppress-nst",
        "--no-prints",
        # Ses borudan gelince metin ancak bununla yazılıyor. ``--no-timestamps`` eklenmez: konuşmayı
        # cümle sonlarından değil tam 30 saniyede bir bölerdi.
        "--output-txt",
        *("--file", "-"),
    ]


class Transcription:
    """Tek bir kaydın yazıya çevrilmesi. Hepsi bekletir; asyncio'dan ``to_thread`` ile çağrılır."""

    def __init__(self, language: Language) -> None:
        self._language = language
        self._lock = threading.Lock()
        self._waiting: list[Path] = []  # açık olan başaramazsa denenecek motorlar
        self._process: SupervisedProcess | None = None
        self._cancelled = False

    def start(self) -> None:
        """Modeli yüklemeye başlar. İptal önce geldiyse hiçbir şey yapmaz."""
        self._waiting = _engines()
        self._launch()

    def check(self) -> None:
        """Konuşma sürerken çağrılır: motor kapandıysa sıradakini başlatır, sıradaki yoksa nedenini söyler."""
        if self._process and self._process.exit_code is not None and not self._cancelled:
            self._replace(self._process)

    def finish(self, sound: bytes) -> str:
        """``sound`` WAV'dır. Konuşma duyulmadıysa boş metin döner."""
        while self._process and not self._cancelled:
            written = self._process.exchange(sound)
            if not self._process.exit_code:
                return " ".join(written.decode("utf-8", errors="replace").split())
            if not self._cancelled:
                self._replace(self._process)
        return ""

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            if self._process:
                self._process.kill()

    def _launch(self) -> None:
        logs_dir().mkdir(parents=True, exist_ok=True)
        with self._lock, (logs_dir() / "whisper.log").open("ab" if self._process else "wb") as log:
            while not self._cancelled:
                try:
                    self._process = SupervisedProcess(
                        _command(self._waiting.pop(0), self._language),
                        cwd=_models_folder(),
                        input=subprocess.PIPE,
                        output=subprocess.PIPE,
                        errors=log,
                    )
                    return
                except OSError as error:
                    if not self._waiting:
                        raise EngineError(
                            t("Konuşma motoru başlatılamadı: {reason}", reason=error.strerror or error)
                        ) from error

    def _replace(self, failed: SupervisedProcess) -> None:
        """Ekran kartında başaramayan motorun yerine işlemcide çalışanı koyar."""
        if self._waiting:
            failed.kill()
            return self._launch()
        code = (failed.exit_code or 0) & 0xFFFFFFFF
        if code == DLL_NOT_FOUND:
            raise EngineError(
                t("Gerekli bir DLL yok. Microsoft Visual C++ 2015-2022 (x64) paketini kurup yeniden dene.")
            )
        raise EngineError(t("Konuşma yazıya çevrilemedi (kod 0x{code:X}).", code=code))
