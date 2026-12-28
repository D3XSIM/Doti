"""Claude, Messages API ile.

Akış ham olaylarla okunur: SDK'nın hazır yardımcısı yarım kalmış araç argümanlarını hoşgörüyle
tamamlayıp eksik veriyi geçerliymiş gibi verebiliyor.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any

from doti.core.language import t
from doti.core.messages import Image, Message, ProviderState, ToolCall, Usage
from doti.providers.base import (
    Completed,
    GenOptions,
    ModelInfo,
    ProviderError,
    StopReason,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallStarted,
    ToolSpec,
)
from doti.providers.cloud import (
    CONNECTION,
    INFO_TIMEOUT,
    SDK_RETRIES,
    CloudProvider,
    Failure,
    image_base64,
    invalid_arguments,
    load_sdk,
    parse_arguments,
    sent_arguments,
    split_system,
    stream_timeout,
)

_MAX_PAUSES = 5
_BINDING_BETA = "thinking-binding-controls-2026-08-01"
_BINDING_ERROR = "The block is bound to a different conversation"

_STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end",
    "stop_sequence": "end",
    "tool_use": "tool_calls",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "refusal": "refusal",
}
_CUT_OFF = ("max_tokens", "model_context_window_exceeded")
# Bu cevapların araç çağrıları çalıştırılmamalı, geçmişe de girmemeli.
_DISCARD_CALLS = ("refusal", "schema_enforcement_failed")


@dataclass(frozen=True, slots=True)
class _Limits:
    max_output: int | None = None
    adaptive: bool = False
    low_effort: bool = False


@dataclass(slots=True)
class _Answer:
    blocks: list[dict[str, Any]] = field(default_factory=list)
    inputs: dict[int, str] = field(default_factory=dict)  # blok sırası -> ham JSON
    offset: int = 0  # duraklayıp süren cevapta yeni blokların başladığı yer
    stop: str = ""
    finished: bool = False
    current: Usage = field(default_factory=Usage)  # süren isteğin sayımı
    usage: Usage = field(default_factory=Usage)  # biten isteklerin toplamı


class ClaudeProvider(CloudProvider):
    # Yeni modelin okuyamadığı düşünme bloklarını API hatasız ve ücretsiz atar.
    # https://platform.claude.com/docs/en/build-with-claude/preserved-thinking#switch-models-and-back
    _shares_state = True

    def __init__(self, model: str, api_key: str, *, http_client: Any = None) -> None:
        super().__init__("claude", model, api_key, http_client)
        self._client: Any = None
        self._limits = _Limits()  # bilinmezken modele bağlı hiçbir alan gönderilmez
        self._drop_unbound = False

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> AsyncIterator[StreamEvent]:
        with suppress(ProviderError):  # gerçek bir sorun varsa asıl istek de aynı hatayı verir
            await self.prepare()
        body = self._body(messages, tools, options)
        answer = _Answer()
        with self._translated():
            request = body
            for _ in range(_MAX_PAUSES):
                response = await self._open(request)
                async with response:
                    async for event in response:
                        for out in _handle(event, answer):
                            yield out
                if not answer.finished:
                    raise self._network_error()
                if answer.stop != "pause_turn":
                    break
                paused = {"role": "assistant", "content": _finish_blocks(answer)}
                request = body | {"messages": [*body["messages"], paused]}
                answer.offset, answer.finished = len(answer.blocks), False
        yield self._complete(answer)

    async def list_models(self) -> list[ModelInfo]:
        client = await self._connect()
        with self._translated():
            return [_model_info(m) async for m in client.models.list(limit=100, timeout=INFO_TIMEOUT)]

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    # --- istek ------------------------------------------------------------------------------

    async def _connect(self) -> Any:
        if self._client is None:
            anthropic = await load_sdk("anthropic")
            self._client = anthropic.AsyncAnthropic(
                api_key=self._key,
                base_url="https://api.anthropic.com",  # ortam değişkeni anahtarı başka adrese yollatmasın
                max_retries=SDK_RETRIES,
                timeout=stream_timeout(),
                http_client=self._http_client,
            )
            # ANTHROPIC_CUSTOM_HEADERS içindeki bir Authorization kullanıcının anahtarını ezmesin.
            self._client._custom_headers = {}
        return self._client

    async def _load_info(self) -> None:
        """Hangi alanların gönderilebileceği modele bağlı; Models API ücretsiz söylüyor."""
        client = await self._connect()
        model = await client.models.retrieve(self.model, timeout=INFO_TIMEOUT)
        abilities = model.capabilities
        self._context_length = model.max_input_tokens or None
        self._limits = _Limits(
            model.max_tokens or None,
            bool(abilities and abilities.thinking.types.adaptive.supported),
            bool(abilities and abilities.effort.low.supported),
        )

    async def _open(self, body: dict[str, Any]) -> Any:
        import anthropic

        client = await self._connect()
        if self._drop_unbound:
            return await client.beta.messages.create(**_dropping_unbound(body), betas=[_BINDING_BETA])
        try:
            return await client.messages.create(**body)
        except anthropic.BadRequestError as error:
            # Düşünme blokları yalnızca değişmemiş geçmişte geçerlidir. Geçmiş, araçlar ya da sistem
            # metni değiştiyse sohbet kilitlenmesin: geçersiz bloklar bundan sonra sunucuda atılır.
            # https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/fix-bound-to-a-different-conversation
            if _BINDING_ERROR not in str(error.message):
                raise
            self._drop_unbound = True
            return await self._open(body)

    def _body(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> dict[str, Any]:
        limits = self._limits
        system, conversation = split_system(messages)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": min(options.max_tokens, limits.max_output or options.max_tokens),
            "messages": self._messages(conversation),
            "cache_control": {"type": "ephemeral"},
            "stream": True,
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.parameters,
                    "eager_input_streaming": True,
                }
                for t in tools
            ]
            body["tool_choice"] = {"type": "auto" if options.allow_tools else "none"}
        if options.thinking is False:
            # Yeni modellerde düşünme kapatılamıyor; en az düşünme düşük çabayla istenir.
            if limits.low_effort:
                body["output_config"] = {"effort": "low"}
        elif limits.adaptive:
            body["thinking"] = {"type": "adaptive", "display": "summarized"}
        return body

    def _messages(self, messages: Sequence[Message]) -> list[dict[str, Any]]:
        """Araç sonuçları ve ardından gelen kullanıcı sözü tek bir "user" mesajında toplanır."""
        turns: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "assistant":
                if content := self._state(message) or _assistant(message):
                    turns.append({"role": "assistant", "content": content})
                continue
            content = [_tool_result(message)] if message.role == "tool" else _content(message)
            if turns and turns[-1]["role"] == "user":
                turns[-1]["content"] += content
            elif content:
                turns.append({"role": "user", "content": content})
        return turns

    # --- cevap ------------------------------------------------------------------------------

    def _complete(self, answer: _Answer) -> Completed:
        discard = answer.stop in _DISCARD_CALLS
        calls = [] if discard else _read_calls(answer)
        blocks = _finish_blocks(answer)
        if discard:
            blocks = [b for b in blocks if b["type"] == "text"]
        text = "".join(b["text"] for b in blocks if b["type"] == "text")
        # Yalnızca düşünmeden oluşan bir cevap geri gönderilemez.
        usable = any(b["type"] in ("text", "tool_use") for b in blocks)
        state = ProviderState(self.id, self.model, blocks) if usable else None
        message = Message("assistant", text, tool_calls=calls, provider_state=state)
        return Completed(message, _STOP_REASONS.get(answer.stop, "other"), answer.usage)

    def _describe(self, error: Exception) -> Failure | None:
        import anthropic

        if isinstance(error, anthropic.APIConnectionError):
            return Failure(codes=(CONNECTION,))
        if isinstance(error, anthropic.APIStatusError):
            # Akış ortasındaki hatanın durum kodu 200'dür; türü asıl bilgiyi taşır.
            status = error.status_code if error.status_code >= 400 else None
            codes = tuple(c for c in (error.type, error.error_code) if c)
            return Failure(status, codes, error.api_message or error.message)
        if isinstance(error, anthropic.APIError):
            return Failure(message=error.message)
        return None


def _dropping_unbound(body: dict[str, Any]) -> dict[str, Any]:
    thinking = {"type": "adaptive", "display": "summarized"} | body.get("thinking", {})
    return body | {"thinking": thinking | {"block_binding": {"prefix_mismatch_behavior": "drop_block"}}}


def _content(message: Message) -> list[dict[str, Any]]:
    text = [{"type": "text", "text": message.text}] if message.text.strip() else []
    return [*text, *map(_image, message.images)]


def _image(image: Image) -> dict[str, Any]:
    source = {"type": "base64", "media_type": image.mime, "data": image_base64(image)}
    return {"type": "image", "source": source}


def _assistant(message: Message) -> list[dict[str, Any]]:
    content = _content(message)
    for call in message.tool_calls:
        content.append(
            {
                "type": "tool_use",
                "id": _safe_id(call.id),
                "name": call.name,
                "input": sent_arguments(call),
            }
        )
    return content


def _tool_result(message: Message) -> dict[str, Any]:
    return {
        "type": "tool_result",
        "tool_use_id": _safe_id(message.tool_call_id),
        "content": _content(message) or [{"type": "text", "text": "(çıktı yok)"}],
        "is_error": message.is_error,
    }


def _safe_id(call_id: str) -> str:
    """Başka sağlayıcının kimliğinde Claude'un kabul etmediği karakter olabilir."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", call_id)


def _handle(event: Any, answer: _Answer) -> list[StreamEvent]:
    match event.type:
        case "message_start":
            answer.current = _input_usage(event.message.usage)
        case "content_block_start":
            answer.blocks.append(event.content_block.to_dict())
            if event.content_block.type == "tool_use":
                answer.inputs[answer.offset + event.index] = ""
                return [ToolCallStarted(event.content_block.name)]
        case "content_block_delta":
            return _extend(event.delta, answer.offset + event.index, answer)
        case "message_delta":
            # Birden çok gelebilir; sayım o ana kadarki toplamdır, üstüne yazılır.
            answer.stop = event.delta.stop_reason or answer.stop
            answer.current = replace(answer.current, output_tokens=event.usage.output_tokens)
        case "message_stop":
            answer.usage += answer.current
            answer.finished = True
    return []


def _extend(delta: Any, index: int, answer: _Answer) -> list[StreamEvent]:
    block = answer.blocks[index]
    match delta.type:
        case "text_delta":
            block["text"] += delta.text
            return [TextDelta(delta.text)]
        case "thinking_delta":
            block["thinking"] += delta.thinking
            return [ThinkingDelta(delta.thinking)] if delta.thinking else []
        case "signature_delta":
            block["signature"] = delta.signature
        case "input_json_delta":
            answer.inputs[index] += delta.partial_json
    return []


def _read_calls(answer: _Answer) -> list[ToolCall]:
    calls = []
    for index, raw in answer.inputs.items():
        block = answer.blocks[index]
        arguments, error = parse_arguments(raw)
        if answer.stop in _CUT_OFF and index == len(answer.blocks) - 1:
            arguments, error = {}, t("Cevap uzunluk sınırında kesildi, argümanlar eksik")
        block["input"] = invalid_arguments(raw) if error else arguments
        calls.append(ToolCall(block["name"], arguments, block["id"], raw, error))
    return calls


def _finish_blocks(answer: _Answer) -> list[dict[str, Any]]:
    """API boş metin bloğunu ve imzası gelmemiş (yarım) düşünme bloğunu geri kabul etmez."""
    return [
        block
        for block in answer.blocks
        if not (block["type"] == "text" and not block["text"].strip())
        and not (block["type"] == "thinking" and not block.get("signature"))
    ]


def _input_usage(usage: Any) -> Usage:
    cached = usage.cache_read_input_tokens or 0
    return Usage(usage.input_tokens + (usage.cache_creation_input_tokens or 0) + cached, 0, cached)


def _model_info(model: Any) -> ModelInfo:
    abilities = model.capabilities
    vision = abilities.image_input.supported if abilities else None
    return ModelInfo(model.id, model.display_name, model.max_input_tokens, vision, tools=True)
