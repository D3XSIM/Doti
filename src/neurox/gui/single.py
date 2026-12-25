"""Bir veri klasörünü tek NeuroX penceresi kullanır: ikinci kez açılınca açık olan öne gelir."""

from __future__ import annotations

import ctypes
import hashlib
import os
import threading
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

_ERROR_ALREADY_EXISTS = 183
_INFINITE = 0xFFFFFFFF
_ANY_PROCESS = 0xFFFFFFFF
_CLOSE_SECONDS = 2.0

_user32 = ctypes.WinDLL("user32")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
_kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.SetEvent.argtypes = [wintypes.HANDLE]
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


class SingleInstance:
    """``first`` değilse açık bir pencere vardır: ``wake`` çağrılıp çıkılır."""

    def __init__(self, data: Path) -> None:
        folder = os.path.normcase(data.resolve())
        name = rf"Local\NeuroX-{hashlib.sha256(folder.encode()).hexdigest()[:32]}"
        self._event = _kernel32.CreateEventW(None, False, False, f"{name}-ac")
        self._mutex = _kernel32.CreateMutexW(None, False, name)
        # Yönetici olarak açılmış NeuroX'in kilidi açılamaz, tutamaç boş gelir; o da vardır.
        self.first = bool(self._mutex) and ctypes.get_last_error() != _ERROR_ALREADY_EXISTS
        self._thread: threading.Thread | None = None
        self._closed = False
        if not self.first:
            self._release_mutex()  # ilki kapandıktan sonra bizim yüzümüzden var görünmesin

    def listen(self, on_wake: Callable[[], None]) -> None:
        """NeuroX yeniden açılmak istendikçe ``on_wake`` ayrı bir iş parçacığından çağrılır; hata atmamalıdır.

        Bundan önce gelen istek de kaybolmaz.
        """
        self._thread = threading.Thread(
            target=self._wait, args=(on_wake,), name="neurox-tek-pencere", daemon=True
        )
        self._thread.start()

    def wake(self) -> bool:
        """Açık pencereyi öne getirtir. Ona ulaşılamıyorsa (yönetici olarak açılmış) ``False``."""
        # Son girdiyi bu süreç aldı; izin vermezse Windows öbürünü öne geçirmez.
        _user32.AllowSetForegroundWindow(_ANY_PROCESS)
        return bool(self._event and _kernel32.SetEvent(self._event))

    def close(self) -> None:
        self._closed = True
        if self._thread:
            _kernel32.SetEvent(self._event)
            self._thread.join(_CLOSE_SECONDS)
        self._release_mutex()
        if self._event:
            _kernel32.CloseHandle(self._event)
            self._event = None

    def _wait(self, on_wake: Callable[[], None]) -> None:
        while not _kernel32.WaitForSingleObject(self._event, _INFINITE) and not self._closed:
            on_wake()

    def _release_mutex(self) -> None:
        if self._mutex:
            _kernel32.CloseHandle(self._mutex)
            self._mutex = None
