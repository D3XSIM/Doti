"""Gemini, Interactions API ile.

Google yeni projeler için bunu öneriyor, generateContent artık "eski" sayılıyor. Düşünme imzaları
da burada ayrı ``thought`` adımlarında gelir; cevabın adımları olduğu gibi saklanıp geri verilir.
Konuşma sunucuda tutulmaz (``store: false``).
https://aistudio.google.com/docs/interactions-overview
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from doti.core.language import t
from doti.core.messages import Image, Message, ProviderState, ToolCall, Usage
from doti.providers.base import (
    Completed,
    ErrorKind,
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
    is_chat_model,
    load_sdk,
    parse_arguments,
    sent_arguments,
    split_system,
    stream_timeout,
)

# SDK istemcinin süre sınırını bu isteklerde yok sayar, ayrıca verilmesi gerekir (milisaniye).
_INFO_CONFIG = {"http_options": {"timeout": int(INFO_TIMEOUT * 1000)}}


@dataclass(slots=True)
class _Step:
    data: dict[str, Any]
    arguments: str = ""  # parça parça gelen JSON


@dataclass(slots=True)
class _Answer:
    steps: list[_Step] = field(default_factory=list)
    by_index: dict[int, _Step] = field(default_factory=dict)
    text: str = ""
    usage: Usage = field(default_factory=Usage)
    status: str = ""


class GeminiProvider(CloudProvider):
    # Model değişse de eski düşünme adımları gönderilmeli, uyumu sunucu sağlıyor.
    # https://aistudio.google.com/docs/thinking#stateless-mode
    _shares_state = True

    def __init__(self, model: str, api_key: str, *, http_client: Any = None) -> None:
        super().__init__("gemini", model, api_key, http_client)
        self._client: Any = None

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> AsyncIterator[StreamEvent]:
        client = await self._connect()
        answer = _Answer()
        with self._translated():
            response = await client.aio.interactions.create(**self._body(messages, tools, options))
            async with response:
                async for event in response:
                    if isinstance(event, str):  # SDK çözemediği satırı olduğu gibi veriyor
                        raise self._network_error()
                    for out in self._handle(event, answer):
                        yield out
        if not answer.status:
            raise self._network_error()
        yield self._complete(answer)

    async def list_models(self) -> list[ModelInfo]:
        client = await self._connect()
        with self._translated():
            found = [_model_info(m) async for m in await client.aio.models.list(config=_INFO_CONFIG)]
        return [m for m in found if is_chat_model(m.id)]

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aio.aclose()
            await self._http_client.aclose()  # dışarıdan verilen istemciyi SDK kapatmaz

    # --- istek ------------------------------------------------------------------------------

    async def _connect(self) -> Any:
        if self._client is None:
            genai = await load_sdk("google.genai")
            import httpx2
            from google.genai import types
            from google.genai.client import DebugConfig

            # SDK kendi istemcisine hiç süre sınırı koymuyor.
            self._http_client = self._http_client or httpx2.AsyncClient(timeout=stream_timeout())
            self._client = genai.Client(
                api_key=self._key,
                # Hepsi açıkça yazılır: GOOGLE_* ortam değişkenleri isteği başka bir adrese ya da sürüme
                # yöneltmesin, konuşmayı da SDK'nın kayıt kipiyle diske yazmasın.
                vertexai=False,
                debug_config=DebugConfig(client_mode=None),
                http_options=types.HttpOptions(
                    base_url="https://generativelanguage.googleapis.com",
                    api_version="v1",
                    httpx_async_client=self._http_client,
                    retry_options=types.HttpRetryOptions(attempts=SDK_RETRIES + 1),
                ),
            )
        return self._client

    async def _load_info(self) -> None:
        client = await self._connect()
        model = await client.aio.models.get(model=self.model, config=_INFO_CONFIG)
        self._context_length = _model_info(model).context_length

    def _body(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> dict[str, Any]:
        instructions, conversation = split_system(messages)
        config: dict[str, Any] = {
            "max_output_tokens": options.max_tokens,
            "thinking_summaries": "auto",
        }
        if options.thinking is False:
            config["thinking_level"] = "low"  # düşünme kapatılamıyor; "minimal" her modelde yok
        if tools:
            config["tool_choice"] = "auto" if options.allow_tools else "none"
        body: dict[str, Any] = {
            "model": self.model,
            "input": [step for message in conversation for step in self._steps(message)],
            "generation_config": config,
            "store": False,
            "stream": True,
        }
        if instructions:
            body["system_instruction"] = instructions
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                }
                for t in tools
            ]
        return body

    def _steps(self, message: Message) -> list[dict[str, Any]]:
        if message.role == "assistant":
            return self._state(message) or _assistant(message)
        if message.role == "tool":
            step = {
                "type": "function_result",
                "name": message.tool_name,
                "call_id": message.tool_call_id,
                "result": _content(message.text or "(çıktı yok)", message.images),
            }
            return [step | {"is_error": True} if message.is_error else step]
        return [{"type": "user_input", "content": _content(message.text, message.images)}]

    # --- cevap ------------------------------------------------------------------------------

    def _handle(self, event: Any, answer: _Answer) -> list[StreamEvent]:
        match event.event_type:
            case "interaction.created":
                answer.by_index.clear()  # SDK uzun cevabı birkaç istekte sürdürebilir, sıra baştan başlar
            case "step.start":
                step = _Step(event.step.model_dump(mode="json"))
                answer.steps.append(step)
                answer.by_index[event.index] = step
                return _opening(step.data, answer)
            case "step.delta":
                if step := answer.by_index.get(event.index):
                    return _extend(step, event.delta.model_dump(mode="json"), answer)
            case "interaction.completed":
                answer.status = event.interaction.status
                answer.usage += _usage(event.interaction.usage)
            case "error":
                code = str(getattr(event.error, "code", None) or "")
                message = getattr(event.error, "message", None) or ""
                raise self._failed(Failure(codes=(code,), message=message))
        return []

    def _complete(self, answer: _Answer) -> Completed:
        if answer.status in ("failed", "cancelled"):
            raise ProviderError(ErrorKind.SERVER, t("Gemini cevabı tamamlayamadı. Yeniden dene."))
        steps = answer.steps
        truncated = answer.status == "incomplete"
        calls = [
            _read_call(step, truncated and step is steps[-1])
            for step in steps
            if step.data["type"] == "function_call"
        ]
        state = ProviderState(self.id, self.model, [s.data for s in steps])
        message = Message("assistant", answer.text, tool_calls=calls, provider_state=state)
        return Completed(message, _stop_reason(answer, bool(calls)), answer.usage)

    def _describe(self, error: Exception) -> Failure | None:
        from google.genai import errors
        from google.genai._gaos.lib import compat_errors  # Interactions hatalarının açık bir adresi yok

        if isinstance(error, errors.ContinuationInterruptedError):
            cause = error.__cause__
            described = self._describe(cause) if isinstance(cause, Exception) else None
            return described or Failure(codes=(CONNECTION,))
        if isinstance(error, compat_errors.APIConnectionError):
            return Failure(codes=(CONNECTION,))
        if isinstance(error, errors.APIError):
            return Failure(error.code, (str(error.status),), error.message or "")
        if isinstance(error, compat_errors.APIError):
            body = error.body if isinstance(error.body, dict) else {}
            detail = body.get("error") if isinstance(body.get("error"), dict) else {}
            codes = tuple(str(detail[key]) for key in ("code", "status") if detail.get(key))
            return Failure(error.status_code, codes, str(detail.get("message") or error.message))
        return None


def _content(text: str, images: Sequence[Image]) -> list[dict[str, Any]]:
    parts = [{"type": "text", "text": text}] if text else []
    return parts + [{"type": "image", "mime_type": i.mime, "data": image_base64(i)} for i in images]


def _assistant(message: Message) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    if message.text:
        steps.append({"type": "model_output", "content": _content(message.text, [])})
    for call in message.tool_calls:
        steps.append(
            {"type": "function_call", "id": call.id, "name": call.name, "arguments": sent_arguments(call)}
        )
    return steps


def _opening(step: dict[str, Any], answer: _Answer) -> list[StreamEvent]:
    """Adım ilk parçasını başlangıç olayının içinde de getirebilir."""
    if step["type"] == "function_call":
        return [ToolCallStarted(step["name"])]
    if step["type"] == "thought":
        return [ThinkingDelta(part["text"]) for part in step.get("summary") or [] if part.get("text")]
    if step["type"] == "model_output":
        texts = [part["text"] for part in step.get("content") or [] if part.get("text")]
        answer.text += "".join(texts)
        return [TextDelta(text) for text in texts]
    return []


def _extend(step: _Step, delta: dict[str, Any], answer: _Answer) -> list[StreamEvent]:
    match delta["type"]:
        case "text":
            _append_text(step.data, "content", delta["text"])
            answer.text += delta["text"]
            return [TextDelta(delta["text"])]
        case "thought_summary":
            part = delta.get("content") or {}
            if part.get("type") == "text":
                _append_text(step.data, "summary", part["text"])
                return [ThinkingDelta(part["text"])]
        case "thought_signature":
            step.data["signature"] = delta["signature"]
        case "arguments_delta":
            step.arguments += delta.get("arguments") or ""
    return []


def _append_text(step: dict[str, Any], key: str, text: str) -> None:
    parts = step.get(key) or []
    if parts and parts[-1].get("type") == "text":
        parts[-1]["text"] += text
    else:
        parts.append({"type": "text", "text": text})
    step[key] = parts


def _read_call(step: _Step, truncated: bool) -> ToolCall:
    data = step.data
    arguments, error = parse_arguments(step.arguments)
    if truncated:
        arguments, error = {}, t("Cevap uzunluk sınırında kesildi, argümanlar eksik")
    elif not step.arguments:
        arguments = data.get("arguments") or {}  # parça gelmediyse başlangıçtaki değer tamdır
    data["arguments"] = invalid_arguments(step.arguments) if error else arguments
    return ToolCall(data["name"], arguments, data["id"], step.arguments, error)


def _stop_reason(answer: _Answer, has_calls: bool) -> StopReason:
    if answer.status == "incomplete":
        return "max_tokens"
    if has_calls:
        return "tool_calls"
    return "end" if answer.status == "completed" else "other"


def _usage(usage: Any) -> Usage:
    if usage is None:
        return Usage()
    output = (usage.total_output_tokens or 0) + (usage.total_thought_tokens or 0)
    return Usage(usage.total_input_tokens or 0, output, usage.total_cached_tokens or 0)


def _model_info(model: Any) -> ModelInfo:
    model_id = (model.name or "").removeprefix("models/")
    return ModelInfo(model_id, model.display_name or model_id, model.input_token_limit)
