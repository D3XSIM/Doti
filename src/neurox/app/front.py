"""Ajanın önündeki yüz: olayları gösterir, kullanıcıya sorar. Terminal de pencere de bunu uygular."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from typing import Protocol

from neurox.core.events import AgentEvent, Approver
from neurox.core.messages import Message
from neurox.engine.download import ProgressCallback
from neurox.engine.setup import SetupPlan


class Front(Approver, Protocol):
    def show(self, event: AgentEvent) -> None: ...

    def show_side(self, event: AgentEvent) -> None:
        """Yardımcının (``alt_gorev``) yaptıkları; cevabı yazılmaz, onu asıl ajan kullanır."""

    def show_history(self, title: str, history: Sequence[Message]) -> None:
        """Eski bir sohbet açıldı."""

    async def confirm(self, question: str, about: str = "") -> bool:
        """Evet denmedikçe ``False``. ``about``: karardan önce okunması gereken açıklama."""

    async def confirm_text(self, title: str, text: str, question: str, about: str = "") -> bool | None:
        """Bir metnin tamamını gösterip sorar. Cevap verilmediyse ``None``."""

    async def offer_download(self, plan: SetupPlan) -> bool: ...

    def progress(self) -> AbstractContextManager[ProgressCallback]: ...
