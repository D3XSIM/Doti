"""Bütün model sağlayıcılarının ortak kullandığı mesaj tipleri."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


def scrub(value: Any) -> Any:
    """Eşi olmayan vekil karakterleri (``\\ud800``) atar; UTF-8'e çevrilemedikleri için isteği düşürürler."""
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, dict):
        return {scrub(k): scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def new_call_id() -> str:
    return f"call_{uuid.uuid4().hex[:16]}"


@dataclass(slots=True)
class Image:
    data: bytes
    mime: str = "image/png"


@dataclass(slots=True)
class ToolCall:
    """Modelin istediği araç çağrısı.

    ``parse_error`` doluysa ``raw_arguments`` geçerli bir JSON nesnesi değildir; araç
    çalıştırılmaz, hata modele geri bildirilir.
    """

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=new_call_id)
    raw_arguments: str = ""
    parse_error: str | None = None


@dataclass(slots=True)
class ProviderState:
    """Sağlayıcının aynen geri istediği parçalar (düşünme imzası, reasoning öğesi...).

    Yalnızca aynı ``provider``'a geri gönderilir. Model değişince ne olacağına sağlayıcı karar verir.
    """

    provider: str
    model: str
    payload: Any


@dataclass(slots=True)
class Message:
    role: Role
    text: str = ""
    images: list[Image] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)  # yalnızca assistant
    tool_call_id: str = ""  # yalnızca tool
    tool_name: str = ""  # yalnızca tool
    is_error: bool = False  # yalnızca tool
    asks_again: bool = False  # yalnızca tool: hata değil, modele geri çevrildi (``ToolResult.asks_again``)
    is_note: bool = False  # yalnızca user: Doti'nin modele notu, kullanıcıya gösterilmez
    provider_state: ProviderState | None = None  # yalnızca assistant


@dataclass(slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0  # input_tokens içinde sayılan, önbellekten gelen kısım

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cached_tokens + other.cached_tokens,
        )
