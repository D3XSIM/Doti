"""ChatGPT ve Grok: ikisi de OpenAI'nin Responses API biçimini konuşur.

Konuşma sunucuda saklanmaz (``store: false``). Modelin döndürdüğü öğeler, şifreli düşünme
dahil, ``ProviderState`` içinde tutulup değiştirilmeden geri verilir.
"""

from __future__ import annotations

import json
import re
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
    classify,
    image_base64,
    invalid_arguments,
    is_chat_model,
    load_sdk,
    parse_arguments,
    sent_arguments,
    split_system,
    stream_timeout,
)

# Açıkça yazılır: OPENAI_BASE_URL gibi bir ortam değişkeni anahtarı başka adrese yollatmasın.
_BASE_URLS = {"openai": "https://api.openai.com/v1", "grok": "https://api.grok.com/v1"}
_REASONING_REJECTED = re.compile(r"reasoning[._ ]?(effort|summar)", re.I)


@dataclass(slots=True)
class _Answer:
    """Akış boyunca biriken cevap."""

    items: list[dict[str, Any]] = field(default_factory=list)
    text: str = ""
    refused: bool = False
    started: set[int] = field(default_factory=set)  # haber verilen araç çağrıları


class ResponsesProvider(CloudProvider):
    def __init__(self, provider_id: str, model: str, api_key: str, *, http_client: Any = None) -> None:
        super().__init__(provider_id, model, api_key, http_client)
        self._client: Any = None
        self._send_reasoning = True
        # OpenAI uymayan düşünme öğelerini kendisi ayıklıyor; Grok'un belgesi model değişimini anlatmıyor.
        # https://developers.openai.com/api/docs/guides/reasoning#reasoning-item-removal-across-requests
        self._shares_state = provider_id == "openai"

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> AsyncIterator[StreamEvent]:
        with self._translated():
            response = await self._open(messages, tools, options)
            answer = _Answer()
            async with response:
                async for event in response:
                    if event.type in ("response.completed", "response.incomplete"):
                        yield self._complete(event.response, answer)
                        return
                    for out in self._handle(event, answer):
                        yield out
            raise self._network_error()

    async def list_models(self) -> list[ModelInfo]:
        client = await self._connect()
        with self._translated():
            models = client.models.list(timeout=INFO_TIMEOUT)
            return [_model_info(m) async for m in models if is_chat_model(m.id)]

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    # --- istek ------------------------------------------------------------------------------

    async def _connect(self) -> Any:
        if self._client is None:
            openai = await load_sdk("openai")
            self._client = openai.AsyncOpenAI(
                api_key=self._key,
                base_url=_BASE_URLS[self.id],
                max_retries=SDK_RETRIES,
                timeout=stream_timeout(),
                http_client=self._http_client,
            )
            # SDK, OPENAI_ORG_ID, OPENAI_PROJECT_ID ve OPENAI_CUSTOM_HEADERS değişkenlerini kendiliğinden
            # ekler: hesap bilgisi Grok'a gider, Authorization başlığı kullanıcının anahtarını ezer.
            self._client.organization = self._client.project = None
            self._client._custom_headers = {}
        return self._client

    async def _load_info(self) -> None:
        if self.id != "grok":
            return
        client = await self._connect()
        model = await client.models.retrieve(self.model, timeout=INFO_TIMEOUT)
        self._context_length = _model_info(model).context_length

    async def _open(self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions) -> Any:
        import openai

        client = await self._connect()
        while True:
            try:
                return await client.responses.create(**self._body(messages, tools, options))
            except openai.BadRequestError as error:
                if not self._relax(messages, options, error):
                    raise

    def _relax(self, messages: Sequence[Message], options: GenOptions, error: Any) -> bool:
        """Modelin neyi kabul ettiği listeden anlaşılmıyor; reddedilen parça bir daha yollanmaz."""
        failure = self._describe(error)
        if failure is None or classify(failure) is not ErrorKind.BAD_REQUEST:
            return False
        if self._reasoning(options) and _REASONING_REJECTED.search(f"{error.param} {failure.message}"):
            self._send_reasoning = False
            return True
        states = [m.provider_state for m in messages if self._state(m)]
        if any(state and state.model != self.model for state in states):
            self._shares_state = False
            return True
        return False

    def _body(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> dict[str, Any]:
        instructions, conversation = split_system(messages)
        body: dict[str, Any] = {
            "model": self.model,
            "input": self._input(conversation),
            "max_output_tokens": options.max_tokens,
            "store": False,
            "stream": True,
        }
        if instructions:
            body["instructions"] = instructions
        if tools:
            body["tools"] = [self._tool(t) for t in tools]
            body["tool_choice"] = "auto" if options.allow_tools else "none"
        if reasoning := self._reasoning(options):
            body["reasoning"] = reasoning
        if self.id == "grok":
            # OpenAI bunu store=false iken kendiliğinden ekler, düşünmeyen modellerinde ise reddeder.
            body["include"] = ["reasoning.encrypted_content"]
            # OpenAI'nin düşünen modelleri temperature alanını reddeder.
            if options.temperature is not None:
                body["temperature"] = options.temperature
        return body

    def _reasoning(self, options: GenOptions) -> dict[str, Any]:
        if not self._send_reasoning:
            return {}
        # Düşünmeyi tümden kapatan değeri çoğu model reddeder; "low" her yerde geçerli en düşük düzey.
        reasoning = {"effort": "low"} if options.thinking is False else {}
        if self.id == "openai":
            reasoning["summary"] = "auto"  # istenmezse düşünme özeti hiç gelmez
        return reasoning

    def _tool(self, tool: ToolSpec) -> dict[str, Any]:
        spec: dict[str, Any] = {
            "type": "function",
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        }
        if self.id == "openai":
            spec["strict"] = False  # yazılmazsa şema katı kipe çevrilir, isteğe bağlı alanlar zorunlu olur
        return spec

    def _input(self, messages: Sequence[Message]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        images: list[Image] = []  # Grok araç sonucunda görüntü almaz, ardından ayrı gönderilir
        for message in messages:
            if images and message.role != "tool":
                items.append(_user("Araç çıktısındaki görüntüler:", images))
                images = []
            if message.role == "assistant":
                items += self._state(message) or _assistant(message)
            elif message.role == "tool":
                inline = self.id == "openai"
                items.append(_tool_output(message, message.images if inline else []))
                images += [] if inline else message.images
            elif message.role == "system":
                items.append({"role": "system", "content": message.text})
            else:
                items.append(_user(message.text, message.images))
        if images:
            items.append(_user("Araç çıktısındaki görüntüler:", images))
        return items

    # --- cevap ------------------------------------------------------------------------------

    def _handle(self, event: Any, answer: _Answer) -> list[StreamEvent]:
        match event.type:
            case "response.output_text.delta" | "response.refusal.delta":
                answer.text += event.delta
                answer.refused |= event.type == "response.refusal.delta"
                return [TextDelta(event.delta)]
            case "response.reasoning_summary_text.delta" | "response.reasoning_text.delta":
                return [ThinkingDelta(event.delta)]
            case "response.reasoning_summary_part.added" if event.summary_index > 0:
                return [ThinkingDelta("\n\n")]
            case "response.output_item.added":
                return _announce(event, answer)
            case "response.output_item.done":
                answer.items.append(event.item.to_dict())
                return _announce(event, answer)
            case "response.failed":
                error = event.response.error
                raise self._failed(_failure(error.code, error.message) if error else Failure(500))
            case "error":
                raise self._failed(_failure(event.code, event.message))
        return []

    def _complete(self, response: Any, answer: _Answer) -> Completed:
        items = answer.items or [item.to_dict() for item in response.output]
        calls = [_read_call(item) for item in items if item["type"] == "function_call"]
        details = getattr(response, "incomplete_details", None)
        reason = _stop_reason(response.status, getattr(details, "reason", None), answer.refused, bool(calls))
        if reason == "refusal":
            calls, items = [], [item for item in items if item["type"] != "function_call"]
        state = ProviderState(self.id, self.model, items)
        message = Message("assistant", answer.text, tool_calls=calls, provider_state=state)
        return Completed(message, reason, _usage(response.usage))

    def _describe(self, error: Exception) -> Failure | None:
        import openai

        if isinstance(error, openai.APIConnectionError):
            return Failure(codes=(CONNECTION,))
        if isinstance(error, openai.APIError):
            codes = tuple(str(c) for c in (error.code, error.type) if c)
            # Grok'un {"code": ..., "error": "metin"} biçimini SDK tanımıyor; metin yalnızca body'de kalıyor.
            body = error.body if isinstance(error.body, str) else ""
            message = error.message if not body or body.lstrip().startswith("<") else body
            return Failure(getattr(error, "status_code", None), codes, message)
        return None


def _user(text: str, images: Sequence[Image]) -> dict[str, Any]:
    if not images:
        return {"role": "user", "content": text}
    content = [{"type": "input_text", "text": text}] if text else []
    return {"role": "user", "content": [*content, *map(_image, images)]}


def _image(image: Image) -> dict[str, Any]:
    url = f"data:{image.mime};base64,{image_base64(image)}"
    return {"type": "input_image", "image_url": url, "detail": "auto"}


def _assistant(message: Message) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if message.text:
        items.append({"role": "assistant", "content": message.text})
    for call in message.tool_calls:
        arguments = json.dumps(sent_arguments(call), ensure_ascii=False)
        items.append({"type": "function_call", "call_id": call.id, "name": call.name, "arguments": arguments})
    return items


def _tool_output(message: Message, images: Sequence[Image]) -> dict[str, Any]:
    output: Any = message.text
    if images:
        text = [{"type": "input_text", "text": message.text}] if message.text else []
        output = [*text, *map(_image, images)]
    return {"type": "function_call_output", "call_id": message.tool_call_id, "output": output}


def _announce(event: Any, answer: _Answer) -> list[StreamEvent]:
    """Grok çağrıyı tek parçada yollar; "added" gelmediyse "done" anında haber verilir."""
    if event.item.type != "function_call" or event.output_index in answer.started:
        return []
    answer.started.add(event.output_index)
    return [ToolCallStarted(event.item.name)]


def _read_call(item: dict[str, Any]) -> ToolCall:
    raw = item.get("arguments") or ""
    arguments, error = parse_arguments(raw)
    if item.get("status") == "incomplete":
        arguments, error = {}, t("Cevap uzunluk sınırında kesildi, argümanlar eksik")
    if error:
        item["arguments"] = json.dumps(invalid_arguments(raw), ensure_ascii=False)
    return ToolCall(item["name"], arguments, item["call_id"], raw, error)


def _stop_reason(status: str, incomplete: str | None, refused: bool, has_calls: bool) -> StopReason:
    if refused or incomplete == "content_filter":
        return "refusal"
    if status == "incomplete":
        return "max_tokens" if incomplete == "max_output_tokens" else "other"
    return "tool_calls" if has_calls else "end"


def _usage(usage: Any) -> Usage:
    if usage is None:
        return Usage()
    details = usage.input_tokens_details
    return Usage(usage.input_tokens, usage.output_tokens, (details and details.cached_tokens) or 0)


def _failure(code: str | None, message: str | None) -> Failure:
    return Failure(codes=(code,) if code else (), message=message or "")


def _model_info(model: Any) -> ModelInfo:
    # Aşağıdakiler yalnızca Grok'un cevabında var; OpenAI listesi kimlikten başka bilgi vermez.
    extra = model.model_extra or {}
    price = extra.get("prompt_image_token_price")
    return ModelInfo(
        model.id, model.id, extra.get("context_length"), vision=None if price is None else price > 0
    )
