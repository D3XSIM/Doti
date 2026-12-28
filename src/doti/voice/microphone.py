"""Mikrofondan 16 kHz, tek kanallı, 16 bit ses alır. Ses yalnızca bellekte durur."""

from __future__ import annotations

import ctypes
import io
import math
import threading
import time
import wave
from array import array
from collections.abc import Callable
from ctypes import wintypes

from doti.app.errors import AppError
from doti.core.language import later, t

RATE = 16_000
MAX_SECONDS = 300
_BLOCK = RATE // 10 * 2  # bayt; 100 ms, düzey göstergesi de bu aralıkla yenilenir
_BLOCKS = 8  # Python 0,8 saniye takılsa da ses kaybolmaz
_OPEN_SECONDS, _CLOSE_SECONDS, _DEAD_SECONDS = 10.0, 3.0, 2.0
_QUIETEST = 60.0  # dB; bunun altı göstergede sıfırdır

_WAVE_MAPPER = 0xFFFFFFFF  # Windows'ta seçili aygıt; 16 kHz'e çevirmeyi de Windows yapar
_CALLBACK_EVENT = 0x50000
_DONE = 0x1  # WHDR_DONE

_NOT_FOUND = later("Mikrofon bulunamadı. Takılı ve Windows'ta açık olduğuna bak.")
_BLOCKED = later("Mikrofon açılamadı. Windows'un gizlilik ayarlarında uygulamalara kapalı olabilir.")
_IN_USE = later("Mikrofonu başka bir program kullanıyor.")
_LOST = later("Mikrofondan ses gelmiyor. Bağlantısı kopmuş olabilir.")
_FAILED = later("Mikrofon açılamadı (kod {code}).")
_SILENT = later("Hiç ses duyulmadı. Mikrofon kapalı ya da Windows'un gizlilik ayarlarında engelli olabilir.")
_REASONS = {1: _BLOCKED, 2: _NOT_FOUND, 4: _IN_USE, 6: _NOT_FOUND}  # MMSYSERR_*

_winmm = ctypes.WinDLL("winmm")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _WaveFormat(ctypes.Structure):
    _pack_ = 1  # mmreg.h; paketsiz boyutu 20 olurdu
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WaveHeader(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),  # c_char_p olsaydı ctypes ilk sıfır baytta keserdi
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


_HEADER_SIZE = ctypes.sizeof(_WaveHeader)
_HeaderPointer = ctypes.POINTER(_WaveHeader)
_winmm.waveInGetNumDevs.argtypes, _winmm.waveInGetNumDevs.restype = [], wintypes.UINT
_winmm.waveInOpen.argtypes = [
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.UINT,
    ctypes.POINTER(_WaveFormat),
    ctypes.c_size_t,  # DWORD_PTR; c_int kalsaydı 64 bitlik tutamaç kesilebilirdi
    ctypes.c_size_t,
    wintypes.DWORD,
]
for _name in ("waveInPrepareHeader", "waveInAddBuffer", "waveInUnprepareHeader"):
    getattr(_winmm, _name).argtypes = [wintypes.HANDLE, _HeaderPointer, wintypes.UINT]
for _name in ("waveInStart", "waveInStop", "waveInReset", "waveInClose"):
    getattr(_winmm, _name).argtypes = [wintypes.HANDLE]
_kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

_kept: list[object] = []  # sürücünün geri vermediği bellek; bırakılsaydı sürücü boşalmış yere yazardı


class MicrophoneError(AppError):
    pass


def _check(code: int) -> None:
    if code:
        raise MicrophoneError(t(_REASONS[code]) if code in _REASONS else t(_FAILED, code=code))


class Recording:
    """Tek bir kayıt. ``start`` ve ``stop`` bekletir; asyncio'dan ``to_thread`` ile çağrılır.

    Aygıtla yalnızca kaydın kendi iş parçacığı konuşur. ``on_level`` (0-1) ile ``on_end`` oradan çağrılır,
    kısa sürmeli ve hata atmamalıdır. ``on_end`` kayıt kendiliğinden bitince (süre doldu, aygıt koptu)
    gelir; ses yine ``stop`` ile alınır.
    """

    def __init__(self, on_level: Callable[[float], None], on_end: Callable[[], None]) -> None:
        self._on_level, self._on_end = on_level, on_end
        self._sound = bytearray()
        self._peak = 0
        self._error: MicrophoneError | None = None
        self._opened, self._asked = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, name="doti-mikrofon", daemon=True)

    def start(self) -> None:
        """Mikrofon açılınca döner. Açılamazsa ``MicrophoneError`` atar."""
        if not _winmm.waveInGetNumDevs():
            raise MicrophoneError(t(_NOT_FOUND))
        self._thread.start()
        if not self._opened.wait(_OPEN_SECONDS):
            self._asked.set()  # sonradan açılırsa hemen kapansın
            raise MicrophoneError(t(_BLOCKED))
        if self._asked.is_set():
            return  # vazgeçildi; aygıtı kaydın kendi iş parçacığı kapatır
        if self._error:
            self._thread.join()
            raise self._error

    def stop(self) -> bytes:
        """Kaydı bitirir, sesi WAV olarak verir. Kopan aygıtın o ana kadarki sesi de döner."""
        self.cancel()
        self._thread.join(_CLOSE_SECONDS)
        if not self._peak:
            raise self._error or MicrophoneError(t(_SILENT))
        file = io.BytesIO()
        with wave.open(file, "wb") as sound:
            sound.setnchannels(1)
            sound.setsampwidth(2)
            sound.setframerate(RATE)
            sound.writeframes(bytes(self._sound))
        return file.getvalue()

    def cancel(self) -> None:
        """Beklemez: aygıtı kaydın kendi iş parçacığı kapatır."""
        self._asked.set()
        self._opened.set()  # açılmayı bekleyen ``start`` da dönsün

    # --- kaydın iş parçacığı ----------------------------------------------------------------

    def _run(self) -> None:
        try:
            self._record()
        except MicrophoneError as error:
            self._error = error
        except Exception as error:  # yakalanmasaydı ``start`` süresi dolana kadar beklerdi
            self._error = MicrophoneError(t(_FAILED, code=type(error).__name__))
        early = self._opened.is_set() and not self._asked.is_set()
        self._opened.set()
        if early:
            self._on_end()

    def _record(self) -> None:
        event = _kernel32.CreateEventW(None, False, False, None)
        if not event:
            raise ctypes.WinError(ctypes.get_last_error())
        device = wintypes.HANDLE()
        memory = (ctypes.c_char * (_BLOCK * _BLOCKS))()
        headers = (_WaveHeader * _BLOCKS)()
        layout = _WaveFormat(1, 1, RATE, RATE * 2, 2, 16, 0)
        try:
            _check(
                _winmm.waveInOpen(
                    ctypes.byref(device), _WAVE_MAPPER, ctypes.byref(layout), event, 0, _CALLBACK_EVENT
                )
            )
            try:
                self._fill(device, event, headers, ctypes.addressof(memory))
            finally:
                _winmm.waveInReset(device)  # bekleyen parçaları geri verir; yoksa kapatma başarısız olur
                for header in headers:
                    _winmm.waveInUnprepareHeader(device, header, _HEADER_SIZE)
                if _winmm.waveInClose(device):
                    _kept.append((memory, headers))
        finally:
            _kernel32.CloseHandle(event)

    def _fill(self, device: wintypes.HANDLE, event: int, headers: ctypes.Array, start: int) -> None:
        for number, header in enumerate(headers):
            header.lpData, header.dwBufferLength = start + number * _BLOCK, _BLOCK
            _check(_winmm.waveInPrepareHeader(device, header, _HEADER_SIZE))
            _check(_winmm.waveInAddBuffer(device, header, _HEADER_SIZE))
        _check(_winmm.waveInStart(device))
        self._opened.set()
        turn, heard_at = 0, time.monotonic()
        while not self._asked.is_set() and len(self._sound) < MAX_SECONDS * RATE * 2:
            _kernel32.WaitForSingleObject(event, 50)
            while headers[turn].dwFlags & _DONE:  # parçalar verildikleri sırayla dolar
                self._hear(headers[turn])
                headers[turn].dwFlags &= ~_DONE
                headers[turn].dwBytesRecorded = 0  # boş dönen parça eski sesi yeniden vermesin
                _check(_winmm.waveInAddBuffer(device, headers[turn], _HEADER_SIZE))
                turn, heard_at = (turn + 1) % _BLOCKS, time.monotonic()
            if time.monotonic() - heard_at > _DEAD_SECONDS:
                raise MicrophoneError(t(_LOST))
        _winmm.waveInStop(device)  # yarım kalan parçayı verir
        _winmm.waveInReset(device)  # kalanları boş olarak geri verir
        for step in range(_BLOCKS):
            if not (header := headers[(turn + step) % _BLOCKS]).dwFlags & _DONE:
                break
            self._hear(header)

    def _hear(self, header: _WaveHeader) -> None:
        if not (sound := ctypes.string_at(header.lpData, header.dwBytesRecorded)):
            return
        self._sound += sound
        samples = array("h", sound)
        self._peak = max(self._peak, max(samples), -min(samples))
        loudness = math.sqrt(sum(each * each for each in samples) / len(samples)) / 32768
        self._on_level(max(0.0, 1 + 20 * math.log10(loudness) / _QUIETEST) if loudness else 0.0)
