"""Model sağlayıcı sözleşmesi. Yerel motor da bulut servisleri de bunu uygular."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from neurox.core.messages import Message, Usage


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema (type: object)


@dataclass(frozen=True, slots=True)
class GenOptions:
    max_tokens: int = 4096
    thinking: bool | None = None  # None: modelin varsayılanı
    temperature: float | None = None  # desteklemeyen sağlayıcı yok sayar
    allow_tools: bool = True  # False: araçlar tanımlı kalır ama model çağıramaz


@dataclass(frozen=True, slots=True)
class ModelInfo:
    id: str
    name: str = ""
    context_length: int | None = None
    vision: bool | None = None
    tools: bool | None = None


# --- akış olayları -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ThinkingDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ToolCallStarted:
    """Model bir araç çağrısı yazmaya başladı (argümanlar henüz tamamlanmadı)."""

    name: str


StopReason = Literal["end", "tool_calls", "max_tokens", "refusal", "other"]


@dataclass(frozen=True, slots=True)
class Completed:
    """Her başarılı akışın tam olarak bir kez ve en son verdiği olay."""

    message: Message
    stop_reason: StopReason
    usage: Usage = field(default_factory=Usage)


StreamEvent = TextDelta | ThinkingDelta | ToolCallStarted | Completed


# --- hatalar -------------------------------------------------------------------------------


class ErrorKind(StrEnum):
    AUTH = "auth"
    RATE_LIMIT = "rate_limit"
    QUOTA = "quota"
    NETWORK = "network"
    CONTEXT_OVERFLOW = "context_overflow"
    BAD_REQUEST = "bad_request"
    REFUSAL = "refusal"  # servis girdiyi içeriği yüzünden geri çevirdi
    SERVER = "server"


class ProviderError(Exception):
    """Kullanıcıya gösterilebilir Türkçe mesaj taşır; asla API anahtarı içermez."""

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


# --- sözleşme ------------------------------------------------------------------------------


class Provider(ABC):
    """Tek bir modele bağlı istemci.

    Uygulama kuralları:
    - ``stream`` iptal edilince (``asyncio.CancelledError``) HTTP bağlantısını kapatır.
    - SDK hataları ``ProviderError``'a çevrilir. Metin gelmeye başladıktan sonra yeniden denenmez.
    - Araç argümanı bozuksa istisna atılmaz, ``ToolCall.parse_error`` doldurulur.
    - Tek düze ``Message`` listesi alınır; sağlayıcıya özgü biçim dışarı sızmaz.
    """

    id: str  # "yerel" | "openai" | "grok" | "gemini" | "claude" | "uyumlu"
    model: str
    is_cloud: bool

    @abstractmethod
    def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> AsyncIterator[StreamEvent]: ...

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]: ...

    async def count_tokens(self, text: str) -> int | None:
        """Metnin token sayısı; sağlayıcı ucuzca söyleyemiyorsa ``None``."""
        return None

    async def prepare(self) -> None:
        """Bağlam boyu gibi ilk istekten önce bilinmesi gerekenleri yükler; tekrar çağrılabilir."""
        return None

    async def enable_vision(self) -> bool:
        """Modelin resim görebilmesini sağlar; göremiyorsa ``False``. Bulut modelleri zaten görür."""
        return True

    @property
    def context_length(self) -> int | None:
        return None

    async def close(self) -> None:
        return None
