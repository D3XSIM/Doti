"""Gerçek mikrofona dokunulmaz: winmm'in yerine sesi kendisi üreten bir sürücü konur."""

import ctypes
import io
import math
import threading
import time
import wave
from array import array
from ctypes import wintypes

import pytest

from doti.voice import microphone
from doti.voice.microphone import RATE, MicrophoneError, Recording

DONE, PREPARED, QUEUED = 0x1, 0x2, 0x10
STILL_PLAYING = 33


def tone(first: int, count: int) -> array:
    return array("h", (int(8000 * math.sin(2 * math.pi * 440 * (first + i) / RATE)) for i in range(count)))


class Driver:
    """``dies_after``: bu kadar parçadan sonra ses gelmez olur."""

    def __init__(self, *, devices=1, code=0, silent=False, dies_after=None, stuck=False, delay=0.0):
        self.devices, self.code, self.silent, self.dies_after = devices, code, silent, dies_after
        self.stuck, self.delay = stuck, delay
        self.queue, self.lock, self.on = [], threading.Lock(), False
        self.samples = self.filled = self.prepared = 0
        self.closed, self.threads = False, set()

    def waveInGetNumDevs(self):
        return self.devices

    def waveInOpen(self, device, number, layout, event, _instance, _flags):
        time.sleep(self.delay)
        self.threads.add(threading.current_thread().name)
        found = layout._obj
        assert (found.nSamplesPerSec, found.nChannels, found.wBitsPerSample) == (RATE, 1, 16)
        assert number == 0xFFFFFFFF
        if not self.code:
            device._obj.value, self.event = 77, event
        return self.code

    def waveInPrepareHeader(self, _device, header, _size):
        header.dwFlags |= PREPARED
        self.prepared += 1
        return 0

    def waveInAddBuffer(self, _device, header, _size):
        assert header.dwFlags == PREPARED
        with self.lock:
            header.dwFlags |= QUEUED
            self.queue.append(header)
        return 0

    def waveInStart(self, _device):
        self.on = True
        threading.Thread(target=self._play, daemon=True).start()
        return 0

    def _play(self):
        while self.on:
            time.sleep(0.005)
            with self.lock:
                if self.on and self.queue and (self.dies_after is None or self.filled < self.dies_after):
                    self._fill(self.queue[0].dwBufferLength)
                    self.filled += 1

    def _fill(self, size):
        header = self.queue.pop(0)
        sound = array("h", bytes(size)) if self.silent else tone(self.samples, size // 2)
        self.samples += len(sound)
        ctypes.memmove(header.lpData, sound.tobytes(), size)
        header.dwBytesRecorded = size
        header.dwFlags = (header.dwFlags & ~QUEUED) | DONE
        ctypes.WinDLL("kernel32").SetEvent(wintypes.HANDLE(self.event))

    def waveInStop(self, _device):
        with self.lock:
            self.on = False
            if self.queue:
                self._fill(1000)  # yarım kalan parça
        return 0

    def waveInReset(self, _device):
        self.on = False
        with self.lock:
            while self.queue and not self.stuck:
                header = self.queue.pop(0)
                header.dwFlags = (header.dwFlags & ~QUEUED) | DONE
        return 0

    def waveInUnprepareHeader(self, _device, header, _size):
        if header.dwFlags & QUEUED:
            return STILL_PLAYING
        self.prepared -= 1
        return 0

    def waveInClose(self, _device):
        self.threads.add(threading.current_thread().name)
        self.closed = True
        return STILL_PLAYING if self.stuck else 0


@pytest.fixture
def driver(monkeypatch):
    def install(**options):
        found = Driver(**options)
        monkeypatch.setattr(microphone, "_winmm", found)
        return found

    return install


def record(seconds=0.05):
    levels, ended = [], threading.Event()
    recording = Recording(levels.append, ended.set)
    recording.start()
    time.sleep(seconds)
    return recording, levels, ended


def test_nothing_of_the_sound_is_lost(driver):
    fake = driver()
    recording, levels, ended = record(0.2)
    with wave.open(io.BytesIO(recording.stop())) as sound:
        assert (sound.getframerate(), sound.getnchannels(), sound.getsampwidth()) == (RATE, 1, 2)
        heard = array("h", sound.readframes(sound.getnframes()))
    assert len(heard) == fake.samples and heard == tone(0, len(heard))
    assert len(heard) % (RATE // 10) == 500  # son parça yarım
    assert all(0.7 < level < 1 for level in levels[:-1])
    assert fake.closed and fake.prepared == 0 and fake.threads == {"doti-mikrofon"}
    assert not ended.is_set()  # kendiliğinden bitmedi


@pytest.mark.parametrize(
    ("options", "words"),
    [
        ({"devices": 0}, "Mikrofon bulunamadı"),
        ({"code": 2}, "Mikrofon bulunamadı"),
        ({"code": 1}, "gizlilik ayarlarında"),
        ({"code": 4}, "başka bir program"),
        ({"code": 32}, "kod 32"),
    ],
)
def test_microphone_that_does_not_open_is_explained(driver, options, words):
    driver(**options)
    with pytest.raises(MicrophoneError, match=words):
        record()


def test_a_muted_microphone_is_not_taken_as_silence(driver):
    fake = driver(silent=True)
    recording, levels, _ = record()
    with pytest.raises(MicrophoneError, match="Hiç ses duyulmadı"):
        recording.stop()
    assert set(levels) == {0.0} and fake.closed


def test_unplugged_microphone_keeps_what_was_said(driver, monkeypatch):
    monkeypatch.setattr(microphone, "_DEAD_SECONDS", 0.1)
    driver(dies_after=3)
    recording, _, ended = record()
    assert ended.wait(3)
    assert len(recording.stop()) == 44 + 3 * RATE // 10 * 2


def test_recording_ends_by_itself(driver, monkeypatch):
    monkeypatch.setattr(microphone, "MAX_SECONDS", 1)
    fake = driver()
    recording, _, ended = record()
    assert ended.wait(3) and fake.closed
    assert len(recording.stop()) >= 44 + RATE * 2


def test_giving_up_does_not_wait_but_closes_the_device(driver):
    fake = driver()
    recording, _, ended = record()
    recording.cancel()
    recording._thread.join(3)
    assert fake.closed and not ended.is_set()


def test_giving_up_ends_the_wait_for_the_device(driver):
    fake = driver(delay=0.5)
    recording, ended = Recording(lambda _level: None, lambda: None), threading.Event()
    threading.Thread(target=lambda: (recording.start(), ended.set()), daemon=True).start()
    time.sleep(0.05)
    recording.cancel()
    assert ended.wait(0.2) and not fake.closed
    recording._thread.join(3)
    assert fake.closed


def test_a_device_that_opens_too_late_is_closed_again(driver, monkeypatch):
    monkeypatch.setattr(microphone, "_OPEN_SECONDS", 0.05)
    fake = driver(delay=0.2)
    recording = Recording(lambda _level: None, lambda: None)
    with pytest.raises(MicrophoneError):
        recording.start()
    recording._thread.join(3)
    assert fake.closed


def test_memory_the_driver_keeps_is_not_freed(driver, monkeypatch):
    kept = []
    monkeypatch.setattr(microphone, "_kept", kept)
    driver(stuck=True)
    recording, _, _ = record()
    recording.stop()
    assert len(kept) == 1
