"""Başlatılan işin sonunu görmek için: iş parçacığını bekleme ve süreç ağacını öldürme."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import subprocess
import threading
from collections.abc import Callable
from ctypes import wintypes
from types import TracebackType
from typing import Self

import psutil

from doti.core.language import t

_CREATE_SUSPENDED = 0x4
_KILL_ON_JOB_CLOSE = 0x2000
_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_TERMINATE, _PROCESS_SET_QUOTA = 0x1, 0x100


async def finish_in_thread[T](work: Callable[[threading.Event], T], note: Callable[[T], str]) -> T:
    """``work``ü iş parçacığında çalıştırır; iptal edilirse gerçekten bitmesini bekleyip iptali iletir.

    İş parçacığı dışarıdan durdurulamaz. Beklenmeseydi kullanıcıya "durduruldu" denildikten sonra
    dosyalar değişebilirdi. ``work``, verilen olay kurulunca güvenli bir yerdeyse kendisi durur.
    İptal geldiğinde ne olduğu ``CancelledError`` üzerindeki notta (``__notes__``) yazar.
    """
    stop = threading.Event()
    # asyncio.to_thread bir görev isterdi; döngü kapanırken o da iptal edilir, iş izlenemez olurdu.
    worker = asyncio.get_running_loop().run_in_executor(None, work, stop)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError as cancelled:
        stop.set()
        while not worker.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait([worker])
        error = worker.exception()
        cancelled.add_note(t("İşlem tamamlanmadı: {error}", error=error) if error else note(worker.result()))
        raise


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
_kernel32.CreateJobObjectW.restype = wintypes.HANDLE
_kernel32.SetInformationJobObject.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
]
_kernel32.SetInformationJobObject.restype = wintypes.BOOL
_kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.TerminateJobObject.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


class Job:
    """``release`` çağrılmadan kapanırsa (program çökse bile) içindeki bütün süreçler ölür."""

    def __init__(self) -> None:
        self._handle = _kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self._set_limits(_KILL_ON_JOB_CLOSE)

    def start(self, command: list[str], **options: object) -> subprocess.Popen[bytes]:
        """Süreci askıda başlatır; böylece işe eklenmeden alt süreç açamaz."""
        flags = subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED
        process = subprocess.Popen(command, creationflags=flags, **options)  # type: ignore[call-overload]
        try:
            if not _kernel32.AssignProcessToJobObject(self._handle, int(process._handle)):
                raise ctypes.WinError(ctypes.get_last_error())
            psutil.Process(process.pid).resume()
        except BaseException:
            process.kill()
            raise
        return process

    def add(self, pid: int) -> None:
        """Başka bir kütüphanenin başlattığı süreci ve bundan sonra açacağı alt süreçleri işe katar."""
        process = _kernel32.OpenProcess(_PROCESS_TERMINATE | _PROCESS_SET_QUOTA, False, pid)
        try:
            if not process or not _kernel32.AssignProcessToJobObject(self._handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if process:
                _kernel32.CloseHandle(process)

    def kill(self) -> None:
        _kernel32.TerminateJobObject(self._handle, 1)

    def release(self) -> None:
        """Komut normal bittiyse açtığı programlar (ör. Not Defteri) yaşamaya devam etsin."""
        self._set_limits(0)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        _kernel32.CloseHandle(self._handle)

    def _set_limits(self, flags: int) -> None:
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = flags
        done = _kernel32.SetInformationJobObject(
            self._handle, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        if not done:
            raise ctypes.WinError(ctypes.get_last_error())
