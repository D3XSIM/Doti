"""Mikrofon düğmesi: kaydeder, yazıya çevirtir, sonucu sayfaya yollar."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable

from doti.app.errors import AppError
from doti.core import language
from doti.core.config import Settings
from doti.core.language import t
from doti.gui import protocol as page
from doti.gui.front import WindowFront
from doti.voice import speech
from doti.voice.microphone import Recording

_CHECK_SECONDS = 0.25  # konuşma sürerken motorun yaşadığına bu aralıkla bakılır


class VoiceInput:
    """Aynı anda tek konuşma. ``listen`` görev olarak çalışır; vazgeçmek onu iptal etmektir.

    ``chat`` açık sohbetin kimliğini verir: söylenen, başka bir sohbete kendiliğinden gitmemeli.
    """

    def __init__(self, front: WindowFront, settings: Settings, chat: Callable[[], str]) -> None:
        self.stage = page.Voice("off")
        self.outlives_window = False  # pencere gizlenince de sürer: indirme ve yazıya çevirme
        self._front, self._settings, self._chat = front, settings, chat
        self._ended = asyncio.Event()
        self._is_cut = False
        self._said_in = ""  # konuşma bittiği an açık olan sohbet

    def finish(self) -> None:
        self._end(False)

    def _end(self, is_cut: bool) -> None:
        """``is_cut``: kayıt kendiliğinden bitti, süre doldu ya da mikrofon koptu."""
        if self.stage.stage != "off" and not self._ended.is_set():
            self._said_in, self._is_cut = self._chat(), is_cut
            self.outlives_window = True
            self._ended.set()

    async def listen(self) -> None:
        self._ended.clear()
        self._show(page.Voice("preparing"))
        try:
            if speech.missing():
                self.outlives_window = True
                await self._install()  # dakikalar sürer; bitince mikrofon habersiz açılmaz
            else:
                with contextlib.suppress(asyncio.CancelledError):  # vazgeçen kullanıcıdır, ayrıca söylenmez
                    await self._hear()
        finally:
            self.outlives_window = False
            self._show(page.Voice("off"))

    async def _install(self) -> None:
        if not await self._front.offer_speech(speech.missing()):
            return
        with self._front.progress() as report:
            await speech.install(report)
        self._front.say(t("Mikrofon hazır. Konuşmak için düğmesine yeniden bas."))

    async def _hear(self) -> None:
        call = asyncio.get_running_loop().call_soon_threadsafe
        recording = Recording(lambda level: call(self._level, level), lambda: call(self._end, True))
        writing = speech.Transcription(language.current())
        try:
            await asyncio.to_thread(recording.start)
            self._show(page.Voice("listening"))
            await asyncio.to_thread(writing.start)
            while not self._ended.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._ended.wait(), _CHECK_SECONDS)
                await asyncio.to_thread(writing.check)
            self._show(page.Voice("writing"))
            text = await asyncio.to_thread(writing.finish, await asyncio.to_thread(recording.stop))
        finally:
            recording.cancel()
            # İkinci bir iptal bunu kesmesin: motor, yüklü modelle bellekte kalırdı.
            await asyncio.shield(asyncio.to_thread(writing.cancel))
        if not text:
            raise AppError(t("Söylediğin anlaşılamadı. Mikrofona biraz daha yakın konuşup yeniden dene."))
        if self._is_cut:
            self._front.say(t("Kayıt kendiliğinden bitti. Metin kutuda; göndermeden önce bak."), "uyarı")
        sends = self._settings.voice_sends and not self._is_cut and self._chat() == self._said_in
        self._front.send(page.Heard(text, sends))

    def _level(self, level: float) -> None:
        if self.stage.stage == "listening":
            self._show(page.Voice("listening", round(level, 2)))

    def _show(self, stage: page.Voice) -> None:
        self.stage = stage
        self._front.send(stage)
