"""Gömülü ``llama-server.exe`` sürecinin sahibi: başlatır, sağlığını izler, Doti'yle birlikte öldürür."""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import secrets
import socket
import subprocess
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from ctypes import wintypes
from pathlib import Path
from typing import IO

import httpx
import psutil

from doti.core.config import logs_dir
from doti.core.language import t
from doti.engine.catalog import EngineError

MIN_CONTEXT = 8192
_THINKING_TOKENS = 2048
_THINKING_ENDS = "\nYeterince düşündüm, şimdi yapıyorum.\n"
_HOST = "127.0.0.1"
_LOG_NAME = "llama-server.log"
_LOG_TAIL_LINES = 12
_LOG_TAIL_BYTES = 64 * 1024
_MAX_CRASHES = 3
_CRASH_WINDOW = 600.0  # saniye
_VISION_PAUSE = 600.0  # yüklenemeyen görüntü dosyasını denemek sunucuyu iki kez yeniden başlatır
_PORT_ATTEMPTS = 3
DLL_NOT_FOUND = 0xC0000135

_OUT_OF_MEMORY = re.compile(
    r"out of (?:device |host )?memory|OutOf(?:Device|Host)Memory|bad_alloc|bad allocation"
    r"|(?:failed|unable) to allocate|(?:insufficient|not enough) memory|allocation .{0,40}failed",
    re.IGNORECASE,
)
_PORT_TAKEN = re.compile(r"couldn't bind|address already in use", re.IGNORECASE)


class _StartFailure(EngineError):
    def __init__(self, message: str, *, out_of_memory: bool = False, port_taken: bool = False) -> None:
        super().__init__(message)
        self.out_of_memory = out_of_memory
        self.port_taken = port_taken


# --- süreç ömrü: Windows Job Object --------------------------------------------------------

_JOB_EXTENDED_LIMIT_INFORMATION = 9
_KILL_ON_JOB_CLOSE = 0x2000
_CREATE_SUSPENDED = 0x4


class _BasicLimits(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    )


class _ExtendedLimits(ctypes.Structure):
    _fields_ = (
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_ulonglong * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
_kernel32.CreateJobObjectW.restype = wintypes.HANDLE
_kernel32.SetInformationJobObject.argtypes = (
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
)
_kernel32.SetInformationJobObject.restype = wintypes.BOOL
_kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
_kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.restype = wintypes.BOOL


class KillOnCloseJob:
    """Tutamağı kapanınca içindeki süreçleri öldüren iş nesnesi.

    Doti çökse de görev yöneticisinden öldürülse de tutamağı Windows kapatır. Tutamak miras
    bırakılmaz; bırakılsaydı çocuk kendi iş nesnesini açık tutar ve hiç ölmezdi.
    """

    def __init__(self) -> None:
        self._handle: int | None = _kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
        if not _kernel32.SetInformationJobObject(
            self._handle, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self, process_handle: int) -> None:
        if not _kernel32.AssignProcessToJobObject(self._handle, process_handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        if self._handle:
            _kernel32.CloseHandle(self._handle)
            self._handle = None


class SupervisedProcess:
    """Bizimle birlikte ölen, penceresiz çocuk süreç."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        input: int = subprocess.DEVNULL,
        output: IO[bytes] | int = subprocess.DEVNULL,
        errors: IO[bytes] | int = subprocess.STDOUT,
    ) -> None:
        self._job = KillOnCloseJob()
        try:
            # Askıda başlatılır ki iş nesnesine girmeden tek komut bile çalıştırmasın. Geriye kalan
            # tek boşluk, tam bu iki satır arasında öldürülmemiz: askıda, belleksiz bir süreç kalır.
            self._process = subprocess.Popen(
                command,
                env=env,
                cwd=cwd,
                stdin=input,
                stdout=output,
                stderr=errors,
                creationflags=subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED,
            )
        except BaseException:
            self._job.close()
            raise
        try:
            self._job.assign(int(self._process._handle))  # type: ignore[attr-defined]
            psutil.Process(self._process.pid).resume()
        except BaseException:
            self._process.kill()
            self._job.close()
            raise

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def exit_code(self) -> int | None:
        return self._process.poll()

    def exchange(self, data: bytes) -> bytes:
        """Girdiyi verir, süreç bitince çıktısını döndürür. ``input`` ve ``output`` ``PIPE`` olmalıdır."""
        return self._process.communicate(data)[0]

    def kill(self) -> None:
        self._job.close()  # çocuğun açtığı süreçler de ölür
        # Ekran kartı sürücüsü kapanışı geciktirebilir; ölüm kesin, beklemek yalnızca nezaket.
        with suppress(subprocess.TimeoutExpired):
            self._process.wait(timeout=15)


# --- sunucu --------------------------------------------------------------------------------


class LlamaServer:
    """Tek modellik yerel çıkarım sunucusu. İlk istekte ``ensure_running`` ile açılır."""

    def __init__(
        self,
        executable: Path,
        model_path: Path,
        *,
        model_id: str,
        mmproj_path: Path | None = None,
        vision: bool = True,
        context_length: int = 32768,
        on_notice: Callable[[str], None] | None = None,
        start_timeout: float = 300.0,
    ) -> None:
        self.model_id = model_id
        self._executable = executable
        self._model_path = model_path
        self._mmproj_path = mmproj_path
        self._vision = vision and mmproj_path is not None
        self._vision_retry_at = 0.0
        self._context_length = context_length
        self._on_notice = on_notice
        self._start_timeout = start_timeout
        self._api_key = secrets.token_urlsafe(32)
        self._port = 0
        self._process: SupervisedProcess | None = None
        self._log_path = logs_dir() / _LOG_NAME
        self._crashes: deque[float] = deque(maxlen=_MAX_CRASHES)
        self._lock = asyncio.Lock()
        self._stopping = False

    @property
    def base_url(self) -> str:
        """Her başlatmada port değişebilir; saklanmamalı, istek başına okunmalı."""
        return f"http://{_HOST}:{self._port}/v1"

    @property
    def api_key(self) -> str:
        return self._api_key

    @property
    def context_length(self) -> int:
        """Gerçekte kullanılan bağlam; bellek yetmediyse istenenden küçüktür."""
        return self._context_length

    @property
    def vision(self) -> bool:
        """Görüntü dosyası yüklü mü; sunucu kapalıysa bir sonraki açılışta yüklenecek mi."""
        return self._vision

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.exit_code is None

    @property
    def log_path(self) -> Path:
        return self._log_path

    async def ensure_running(self) -> None:
        """Çalışıyorsa hemen döner; kapalıysa ya da çöktüyse başlatıp hazır olmasını bekler."""
        async with self._lock:
            if self.is_running:
                return
            self._register_crash()
            await self._start_with_fallback()

    async def enable_vision(self) -> bool:
        """Görüntü dosyasını yükler; bunun için sunucu yeniden başlar. Yüklenemiyorsa ``False``.

        Yüklenemezse ya da iptal edilirse sunucu görüntüsüz hâline döner; iptalden sonra ilk istekte açılır.
        """
        async with self._lock:
            if self._vision and self.is_running:
                return True
            if self._mmproj_path is None or not self._mmproj_path.exists():
                return False
            if time.monotonic() >= self._vision_retry_at:
                self._register_crash()  # görüntüyü bırakıp yeni denemeyi erteleyebilir
            if time.monotonic() < self._vision_retry_at:
                return False
            self._notify(t("Görüntü dosyası yükleniyor…"))
            await self._kill_in_thread()
            self._vision = True
            try:
                await self._start_with_fallback()
            except BaseException:
                self._vision = False
                raise
            return self._vision

    async def stop(self) -> None:
        """Süreci durdurur; kapalıyken çağırmak zararsızdır. Süren bir başlatmayı da keser."""
        self._stopping = True
        try:
            await asyncio.to_thread(self._kill)
            async with self._lock:
                await asyncio.to_thread(self._kill)
                self._crashes.clear()
        finally:
            self._stopping = False

    def _register_crash(self) -> None:
        if self._process is None or self.is_running:
            return
        self._process = None
        now = time.monotonic()
        self._crashes.append(now)
        if self._vision and len(self._crashes) > 1 and now - self._crashes[-2] < _CRASH_WINDOW:
            # Çökerten bir görüntüyse, konuşmada durdukça motoru her açılışta yeniden çökertir.
            self._vision = False
            self._vision_retry_at = now + _VISION_PAUSE
            self._notify(t("Yerel motor yine çöktü, görüntüsüz açılıyor; model şimdilik görüntü göremiyor."))
        if len(self._crashes) == _MAX_CRASHES and now - self._crashes[0] < _CRASH_WINDOW:
            self._crashes.clear()  # kullanıcı yeniden denerse baştan şansı olsun
            raise EngineError(
                t(
                    "Yerel motor kısa sürede {max_crashes} kez çöktü, yeniden başlatılmadı. "
                    "Günlük: {path}\n"
                    "{log}",
                    max_crashes=_MAX_CRASHES,
                    path=self._log_path,
                    log=self._log_tail(),
                )
            )

    async def _start_with_fallback(self) -> None:
        try:
            await self._start()
        except _StartFailure as failure:
            if self._vision:  # bağlamı küçültmektense görüntüsüz kalmak yeğdir
                self._vision = False
                self._vision_retry_at = time.monotonic() + _VISION_PAUSE
                self._notify(t("Görüntü dosyası yüklenemedi; model şimdilik görüntü göremiyor."))
                await self._start_with_fallback()
                return
            smaller = max(self._context_length // 2, MIN_CONTEXT)
            if not failure.out_of_memory or smaller >= self._context_length:
                raise
            self._notify(
                t(
                    "Bellek yetmedi; bağlam {context_length} yerine {smaller} token ile yeniden deneniyor.",
                    context_length=self._context_length,
                    smaller=smaller,
                )
            )
            wanted, self._context_length = self._context_length, smaller
            try:
                await self._start_with_fallback()
            except BaseException:
                self._context_length = wanted  # bellek boşalınca küçük kalmasın
                raise

    async def _start(self) -> None:
        for path in (self._executable, self._model_path, self._mmproj_path if self._vision else None):
            if path is not None and not path.exists():
                raise EngineError(
                    t("Yerel motorun dosyası eksik: {path}. Kurulumu yeniden çalıştır.", path=path)
                )
        for attempt in range(1, _PORT_ATTEMPTS + 1):
            try:
                self._spawn()
                await self._wait_until_healthy()
                return
            except _StartFailure as failure:
                self._kill()
                if not failure.port_taken or attempt == _PORT_ATTEMPTS:
                    raise
            except BaseException:
                self._kill()
                raise

    def _spawn(self) -> None:
        if self._stopping:
            raise EngineError(t("Yerel motor durduruldu."))
        self._port = _free_port()
        log = self._open_log()
        with log:
            try:
                self._process = SupervisedProcess(
                    self._build_command(), env=self._build_env(), cwd=self._executable.parent, output=log
                )
            except OSError as error:
                raise EngineError(
                    t("Yerel motor başlatılamadı: {reason}", reason=error.strerror or error)
                ) from error

    def _build_command(self) -> list[str]:
        command = [
            str(self._executable),
            *("--model", str(self._model_path)),
            *("--alias", self.model_id),
            *("--host", _HOST),
            *("--port", str(self._port)),
            *("--ctx-size", str(self._context_length)),
            *("--parallel", "1"),
            *("--gpu-layers", "auto"),
            *("--fit", "on"),
            *("--cache-ram", str(_prompt_cache_mib())),
            # Sınır olmazsa düşünme bazen cevap hakkının tamamını harcıyor.
            *("--reasoning-budget", str(_THINKING_TOKENS)),
            *("--reasoning-budget-message", _THINKING_ENDS),
            "--jinja",
            "--no-webui",
            "--offline",
        ]
        if self._vision:
            command += ["--mmproj", str(self._mmproj_path)]
        return command

    def _build_env(self) -> dict[str, str]:
        # Kullanıcının başka bir llama.cpp kurulumu için koyduğu LLAMA_ARG_* bizim ayarları bozmasın.
        env = {name: value for name, value in os.environ.items() if not name.upper().startswith("LLAMA_")}
        env["LLAMA_API_KEY"] = self._api_key  # komut satırını bilgisayardaki her program görebilir
        return env

    async def _wait_until_healthy(self) -> None:
        deadline = time.monotonic() + self._start_timeout
        url = f"http://{_HOST}:{self._port}/health"
        # trust_env kapalı: sistemdeki vekil sunucu ayarı yerel isteği dışarı yollamasın.
        # Windows kapalı yerel porta bağlanmayı 2 saniye dener; kısa sınır çökmeyi hemen fark ettirir.
        timeout = httpx.Timeout(5.0, connect=0.3)
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            while time.monotonic() < deadline:
                healthy = await _is_healthy(client, url)
                if not self.is_running:
                    raise self._early_exit()
                if healthy:
                    return
                await asyncio.sleep(0.2)
        raise _StartFailure(
            t(
                "Yerel motor {start_timeout:.0f} saniyede hazır olmadı. Günlük: {path}\n{log}",
                start_timeout=self._start_timeout,
                path=self._log_path,
                log=self._log_tail(),
            )
        )

    def _early_exit(self) -> EngineError:
        if self._stopping or self._process is None:
            return EngineError(t("Yerel motor durduruldu."))
        code = (self._process.exit_code or 0) & 0xFFFFFFFF
        log = self._read_log()
        out_of_memory = _OUT_OF_MEMORY.search(log) is not None
        if out_of_memory:
            hint = t(
                "Bellek yetmedi. Ekran kartını kullanan programları (oyun, tarayıcı) kapat, "
                "bağlam boyutunu küçült ya da daha küçük bir model seç."
            )
        elif code == DLL_NOT_FOUND:
            hint = t("Gerekli bir DLL yok. Microsoft Visual C++ 2015-2022 (x64) paketini kurup yeniden dene.")
        else:
            hint = t("Yerel motor açılırken kapandı (kod 0x{code:X}).", code=code)
        return _StartFailure(
            t("{hint}\nGünlük: {path}\n{log}", hint=hint, path=self._log_path, log=self._log_tail()),
            out_of_memory=out_of_memory,
            port_taken=_PORT_TAKEN.search(log) is not None,
        )

    def _open_log(self) -> IO[bytes]:
        folder = logs_dir()
        folder.mkdir(parents=True, exist_ok=True)
        self._log_path = folder / _LOG_NAME
        try:
            # Çökmenin izi, hemen ardından gelen yeniden başlatmada silinmesin.
            if self._log_path.exists():
                self._log_path.replace(folder / "llama-server.onceki.log")
        except OSError:
            # Açık ikinci bir Doti günlüğü tutuyor; onunkine karışma.
            self._log_path = folder / f"llama-server.{os.getpid()}.log"
        return self._log_path.open("wb")

    def _read_log(self) -> str:
        try:
            with self._log_path.open("rb") as log:
                log.seek(0, os.SEEK_END)
                log.seek(max(log.tell() - _LOG_TAIL_BYTES, 0))
                return log.read().decode("utf-8", errors="replace").replace(self._api_key, "***")
        except OSError:
            return ""

    def _log_tail(self) -> str:
        lines = [line.rstrip() for line in self._read_log().splitlines() if line.strip()]
        return "\n".join(lines[-_LOG_TAIL_LINES:])

    def _kill(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            process.kill()

    async def _kill_in_thread(self) -> None:
        """İptal gelse de sürecin ölmesi beklenir: belleği boşalmadan yenisi açılırsa sığmaz."""
        killing = asyncio.ensure_future(asyncio.to_thread(self._kill))
        try:
            await asyncio.shield(killing)
        finally:
            await asyncio.wait([killing])

    def _notify(self, message: str) -> None:
        if self._on_notice:
            self._on_notice(message)


async def _is_healthy(client: httpx.AsyncClient, url: str) -> bool:
    try:
        return (await client.get(url)).status_code == 200
    except httpx.HTTPError:
        return False


def _prompt_cache_mib() -> int:
    """llama.cpp'nin 8 GB'lık varsayılanı 16 GB'lık bilgisayarda belleğin yarısını yiyebiliyor."""
    return min(max(psutil.virtual_memory().total // 8 // 1024**2, 512), 8192)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((_HOST, 0))
        return probe.getsockname()[1]
