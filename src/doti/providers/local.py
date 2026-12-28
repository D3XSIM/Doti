"""OpenAI uyumlu ``/v1/chat/completions`` istemcisi: gömülü motor ("yerel") ve özel adres ("uyumlu").

OpenAI SDK'sı bilerek kullanılmıyor: yerel sunucuların ek alanları (``reasoning_content``,
``timings``, ``chat_template_kwargs``) ve şemadan sapmaları burada doğrudan ele alınıyor.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import ipaddress
import json
import re
import time
import warnings
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx

from doti.core.language import later, t
from doti.core.messages import Image, Message, ProviderState, ToolCall, Usage, new_call_id
from doti.engine.catalog import EngineError
from doti.providers.base import (
    Completed,
    ErrorKind,
    GenOptions,
    ModelInfo,
    Provider,
    ProviderError,
    StopReason,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallStarted,
    ToolSpec,
)

_RETRY_STATUSES = frozenset({429, 502, 503, 504})
_MAX_ATTEMPTS = 3
_MAX_RETRY_WAIT = 20.0
_DETAIL_LIMIT = 300
_BAD_REPLY = later("Sunucudan anlaşılmayan bir yanıt geldi.")
_PREPARE_TIMEOUT = 10.0  # saniye; kullanıcı bu sırada cevabı bekliyor
_PREPARE_PAUSE = 60.0  # cevapsız kalan pencere sorusundan sonra
_STOP_REASONS: dict[str, StopReason] = {
    "stop": "end",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "length": "max_tokens",
    "content_filter": "refusal",
}


class EngineHandle(Protocol):
    """``LlamaServer``'ın sağlayıcıya gereken yüzü."""

    model_id: str

    @property
    def base_url(self) -> str: ...
    @property
    def api_key(self) -> str: ...
    @property
    def context_length(self) -> int: ...
    @property
    def vision(self) -> bool: ...
    @property
    def is_running(self) -> bool: ...
    async def ensure_running(self) -> None: ...
    async def enable_vision(self) -> bool: ...


class ChatCompletionsProvider(Provider):
    """Ya ``for_engine`` ya da ``for_url`` ile kurulur."""

    def __init__(
        self,
        *,
        provider_id: Literal["yerel", "uyumlu"],
        model: str,
        base_url: str = "",
        api_key: str = "",
        server: EngineHandle | None = None,
        context_length: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delay: float = 1.0,
    ) -> None:
        if (server is None) == (not base_url):
            raise ValueError("server ya da base_url: tam olarak biri verilmeli")
        self.id = provider_id
        self.model = model
        self._server = server
        self._base_url = normalize_base_url(base_url) if base_url else ""
        self.is_cloud = server is None and not is_private_url(self._base_url)
        self._api_key = api_key.strip()
        self._context_length = context_length
        self._looked_up = server is not None or context_length is not None
        self._ask_after = 0.0
        self._retry_delay = retry_delay
        self._tokens_per_second: float | None = None
        self._client = httpx.AsyncClient(
            transport=transport,
            # Uzun bağlamın işlenmesi dakikalar sürebilir; yerel süreç ölürse bağlantı zaten kopar.
            timeout=httpx.Timeout(60.0, connect=15.0, read=None if server else 600.0),
            # Sistemdeki vekil sunucu ayarı yerel istekleri bilgisayarın dışına taşımasın.
            trust_env=self.is_cloud,
        )

    @classmethod
    def for_engine(cls, server: EngineHandle) -> ChatCompletionsProvider:
        return cls(provider_id="yerel", model=server.model_id, server=server)

    @classmethod
    def for_url(
        cls, base_url: str, model: str, api_key: str = "", context_length: int | None = None
    ) -> ChatCompletionsProvider:
        return cls(
            provider_id="uyumlu",
            model=model,
            base_url=base_url,
            api_key=api_key,
            context_length=context_length,
        )

    async def prepare(self) -> None:
        """Pencere boyunu öğrenir. Ajan her adımda çağırır, bu yüzden cevapsız kalan soru ara verir."""
        if self._looked_up or time.monotonic() < self._ask_after:
            return
        try:
            async with asyncio.timeout(_PREPARE_TIMEOUT):
                models = await self.list_models()
        except TimeoutError:
            self._ask_after = time.monotonic() + _PREPARE_PAUSE
            raise ProviderError(ErrorKind.NETWORK, t("Sunucu model listesini zamanında vermedi.")) from None
        except ProviderError as error:
            if error.kind in (ErrorKind.SERVER, ErrorKind.RATE_LIMIT):
                self._ask_after = time.monotonic() + _PREPARE_PAUSE
            elif error.kind is not ErrorKind.NETWORK:  # bağlantı yoksa sunucu henüz açılmamıştır
                self._looked_up = True
            raise
        self._looked_up = True
        for info in models:
            if info.id == self.model:
                self._context_length = info.context_length

    async def enable_vision(self) -> bool:
        if self._server is None:
            return True
        try:
            return await self._server.enable_vision()
        except EngineError:
            return False  # motor hiç açılmıyorsa nedenini sıradaki istek söyler

    @property
    def context_length(self) -> int | None:
        return self._server.context_length if self._server else self._context_length

    @property
    def tokens_per_second(self) -> float | None:
        """Son yanıtın üretim hızı; sunucu ``timings`` göndermiyorsa ``None``."""
        return self._tokens_per_second

    async def close(self) -> None:
        """Yalnızca HTTP istemcisini kapatır; motoru sahibi (``LlamaServer.stop``) durdurur."""
        await self._client.aclose()

    # --- akış ---

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> AsyncIterator[StreamEvent]:
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            started = False
            try:
                # aclosing: tüketici akışı yarıda bırakırsa HTTP bağlantısı hemen kapanır.
                async with aclosing(self._stream_once(messages, tools, options)) as events:
                    async for event in events:
                        started = True
                        yield event
                return
            except _RetryableError as failure:
                if started or attempt == _MAX_ATTEMPTS:
                    raise failure.error from None
                delay = failure.retry_after or self._retry_delay * 2 ** (attempt - 1)
                await asyncio.sleep(min(delay, _MAX_RETRY_WAIT))

    async def _stream_once(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> AsyncGenerator[StreamEvent, None]:
        await self._ensure_engine()
        # Motor yeniden açılırken görüntü dosyasını bırakmış olabilir; istek ondan önce hazırlanmaz.
        payload = self._build_payload(messages, tools, options)
        # Araçlar kapalıyken de ayıklanır: ham <tool_call> metni kullanıcıya görünmesin.
        reply = _ReplyBuilder({tool.name: tool.parameters for tool in tools})
        try:
            async with self._client.stream(
                "POST", self._url("/chat/completions"), json=payload, headers=self._headers()
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise self._http_error(response)
                async for chunk in _sse_objects(response):
                    if chunk.get("error"):
                        raise self._error_from_body(response.status_code, chunk)
                    try:
                        events = list(reply.feed(chunk))
                    except (AttributeError, TypeError, ValueError):
                        raise ProviderError(ErrorKind.SERVER, t(_BAD_REPLY)) from None
                    for event in events:
                        yield event
        except httpx.HTTPError as error:
            raise _RetryableError(self._network_error(error)) from error
        if not reply.finished:
            raise ProviderError(ErrorKind.NETWORK, t("Yanıt yarıda kesildi: sunucu bağlantıyı kapattı."))
        for event in reply.flush():
            yield event
        self._tokens_per_second = reply.tokens_per_second
        yield reply.complete(self.id, self.model)

    def _build_payload(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], options: GenOptions
    ) -> dict[str, Any]:
        vision = self._server.vision if self._server else True
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _to_wire(messages, provider=self.id, model=self.model, vision=vision),
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": options.max_tokens,
        }
        if options.temperature is not None:
            payload["temperature"] = options.temperature
        if tools:
            payload["tools"] = [_tool_to_wire(tool) for tool in tools]
            if not options.allow_tools:
                payload["tool_choice"] = "none"
        if self.id == "yerel":
            # Varsayılan açık: görevlerde daha isabetli, bedeli birkaç saniye (docs/olcumler.md).
            payload["chat_template_kwargs"] = {"enable_thinking": options.thinking is not False}
        return payload

    # --- diğer uçlar ---

    async def list_models(self) -> list[ModelInfo]:
        if self._server and not self._server.is_running:
            # Yalnızca listelemek için gigabaytlarca modeli belleğe yüklemeye değmez.
            return [self._engine_model(self.model)]
        try:
            response = await self._client.get(self._url("/models"), headers=self._headers(), timeout=30.0)
        except httpx.HTTPError as error:
            raise self._network_error(error) from error
        if response.status_code != 200:
            raise _unwrap(self._http_error(response))
        try:
            entries = response.json()["data"]
            ids = [str(entry["id"]) for entry in entries]
        except (ValueError, KeyError, TypeError):
            raise ProviderError(
                ErrorKind.SERVER, t("Sunucunun model listesi okunamadı; adresin doğru olduğundan emin ol.")
            ) from None
        if self._server:
            return [self._engine_model(model_id) for model_id in ids]
        return [
            ModelInfo(id=model_id, context_length=_advertised_context(entry))
            for model_id, entry in zip(ids, entries, strict=True)
        ]

    def _engine_model(self, model_id: str) -> ModelInfo:
        assert self._server is not None
        return ModelInfo(
            id=model_id,
            context_length=self._server.context_length,
            vision=self._server.vision,
            tools=True,
        )

    async def count_tokens(self, text: str) -> int | None:
        if self._server is None or not self._server.is_running:
            return None
        url = self._server.base_url.removesuffix("/v1") + "/tokenize"
        try:
            response = await self._client.post(
                url, json={"content": text}, headers=self._headers(), timeout=30.0
            )
            response.raise_for_status()
            return len(response.json()["tokens"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None

    # --- bağlantı ve hatalar ---

    async def _ensure_engine(self) -> None:
        if self._server is None:
            return
        try:
            await self._server.ensure_running()
        except EngineError as error:
            raise ProviderError(ErrorKind.SERVER, error.message) from error

    def _url(self, path: str) -> str:
        return (self._server.base_url if self._server else self._base_url) + path

    def _headers(self) -> dict[str, str]:
        key = self._server.api_key if self._server else self._api_key
        if not key.isascii():
            raise ProviderError(ErrorKind.AUTH, t("API anahtarında geçersiz karakter var, yeniden yapıştır."))
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _network_error(self, error: httpx.HTTPError) -> ProviderError:
        if self._server:
            message = t("Yerel motorla bağlantı koptu; motor kapanmış olabilir.")
        elif isinstance(error, httpx.TimeoutException):
            message = t("{host} zamanında yanıt vermedi.", host=self._host())
        elif isinstance(error, httpx.ConnectError):
            message = t("{host} adresine bağlanılamadı. Sunucu açık mı, adres doğru mu?", host=self._host())
        else:
            message = t("{host} ile bağlantı koptu.", host=self._host())
        return ProviderError(ErrorKind.NETWORK, message)

    def _http_error(self, response: httpx.Response) -> ProviderError | _RetryableError:
        try:
            body = response.json()
        except ValueError:
            body = response.text
        error = self._error_from_body(response.status_code, body)
        if response.status_code in _RETRY_STATUSES and error.kind is not ErrorKind.QUOTA:
            return _RetryableError(error, _retry_after(response))
        return error

    def _error_from_body(self, status: int, body: Any) -> ProviderError:
        code, detail = _error_fields(body)
        if status == 200 and (match := re.search(r"\b[45]\d\d\b", code)):
            status = int(match[0])  # akış başladıktan sonraki hatanın gerçek kodu gövdededir
        kind, message = _classify(status, code, detail)
        if kind is ErrorKind.CONTEXT_OVERFLOW and self._server is None and self._context_length is None:
            named = _NAMED_WINDOW.search(detail)
            size = int(re.sub(r"\D", "", named[1])) if named else 0
            self._context_length = size if size >= 1024 else None
        shown = self._scrub(detail)
        return ProviderError(kind, f"{message} ({shown})" if shown else message)

    def _scrub(self, detail: str) -> str:
        for key in (self._api_key, self._server.api_key if self._server else ""):
            if key:
                detail = detail.replace(key, "***")
        # Bazı servisler reddettikleri anahtarı kısmen maskeleyip geri yazıyor.
        detail = re.sub(r"\b(?:sk|xai|gsk|key)-[\w*.-]{4,}", "***", detail)
        detail = " ".join(detail.split())
        return detail if len(detail) <= _DETAIL_LIMIT else detail[:_DETAIL_LIMIT] + "…"

    def _host(self) -> str:
        return urlsplit(self._base_url).netloc.rpartition("@")[2]


class _RetryableError(Exception):
    """Henüz hiçbir şey gelmediyse yeniden denenebilecek hata."""

    def __init__(self, error: ProviderError, retry_after: float | None = None) -> None:
        super().__init__(error.message)
        self.error = error
        self.retry_after = retry_after


def _unwrap(error: ProviderError | _RetryableError) -> ProviderError:
    return error.error if isinstance(error, _RetryableError) else error


# --- adres ---------------------------------------------------------------------------------

_LAN_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


_HOST = re.compile(r"(?!https?$)[^\s;,<>\"'\\]+")


def normalize_base_url(url: str) -> str:
    """Kullanıcının yazdığı adresi ``.../v1`` biçimine getirir."""
    url = url.strip()
    invalid = ProviderError(
        ErrorKind.BAD_REQUEST, t("Sunucu adresi geçersiz. Örnek: http://localhost:1234/v1")
    )
    try:
        if "://" not in url:
            scheme = "http" if is_private_url(f"http://{url}") else "https"
            url = f"{scheme}://{url}"
        parts = urlsplit(url)
        host = parts.hostname or ""
        misplaced = parts.netloc.endswith(":") or parts.port == 0  # "http:/localhost" gibi yanlış yazımlar
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise invalid from None
    if parts.scheme not in ("http", "https") or misplaced or not _HOST.fullmatch(host):
        raise invalid
    path = parts.path.rstrip("/").removesuffix("/chat/completions")
    return urlunsplit((parts.scheme, parts.netloc, path or "/v1", "", ""))


def is_private_url(url: str) -> bool:
    """Bu bilgisayar ya da yerel ağ mı? Emin olunamayan her ad bulut sayılır."""
    host = (urlsplit(url).hostname or "").rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return any(address in network for network in _LAN_NETWORKS)


# --- hata sınıflandırma --------------------------------------------------------------------

_OVERFLOW = re.compile(
    r"exceed_context_size|context_length_exceeded|context (?:length|size|window)|maximum context"
    r"|prompt is too long|too many (?:input )?tokens",
    re.IGNORECASE,
)
# "maximum context length is 4096 tokens", "available context size (4096 tokens)"
_NAMED_WINDOW = re.compile(
    r"(?:maximum context length is|context length of(?: only)?|context size \(?)\s*(\d[\d.,]*)", re.IGNORECASE
)
_QUOTA = re.compile(r"insufficient_quota|quota|billing|credit|balance", re.IGNORECASE)
_REFUSED = re.compile(
    r"content_filter|content_policy|requires moderation|was flagged|request blocked", re.IGNORECASE
)


def _error_fields(body: Any) -> tuple[str, str]:
    """Sunucudan sunucuya değişen hata gövdesinden (tür/kod, açıklama)."""
    error = body.get("error", body) if isinstance(body, dict) else body
    if not isinstance(error, dict):
        return "", str(error)
    code = " ".join(str(error[name]) for name in ("type", "code") if error.get(name))
    detail = error.get("message") or error.get("detail") or ""
    return code, detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)


def _classify(status: int, code: str, detail: str) -> tuple[ErrorKind, str]:
    text = f"{code} {detail}"
    if status == 429:
        if _QUOTA.search(text):
            return ErrorKind.QUOTA, t("Sunucudaki kullanım hakkın ya da bakiyen bitmiş.")
        return ErrorKind.RATE_LIMIT, t(
            "Sunucu çok fazla istek aldığını söylüyor, biraz bekleyip yeniden dene."
        )
    if status in (400, 403) and _REFUSED.search(text):
        return ErrorKind.REFUSAL, t("Sunucu bu isteği içeriği yüzünden geri çevirdi.")
    if status == 401:
        return ErrorKind.AUTH, t("Sunucu API anahtarını kabul etmedi.")
    if status == 403:
        return ErrorKind.AUTH, t("Sunucu bu isteğe izin vermedi; anahtarının yetkisi yetmiyor olabilir.")
    if status == 402:
        return ErrorKind.QUOTA, t("Sunucudaki bakiyen yetersiz.")
    if _OVERFLOW.search(text):
        return ErrorKind.CONTEXT_OVERFLOW, t("Konuşma modelin bağlamına sığmıyor.")
    if status == 404:
        return ErrorKind.BAD_REQUEST, t("Sunucuda bu adres ya da model yok.")
    if 300 <= status < 400:
        return ErrorKind.BAD_REQUEST, t("Sunucu başka bir adrese yönlendiriyor; doğru adresi yaz.")
    if 400 <= status < 500:
        return ErrorKind.BAD_REQUEST, t("Sunucu isteği reddetti.")
    return ErrorKind.SERVER, t("Sunucuda hata oluştu.")


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return max(float(response.headers["Retry-After"]), 0.0)
    except (KeyError, ValueError):
        return None


def _advertised_context(entry: dict[str, Any]) -> int | None:
    meta = entry.get("meta") or {}
    for value in (
        entry.get("context_length"),
        entry.get("max_model_len"),
        entry.get("context_window"),
        meta.get("n_ctx") if isinstance(meta, dict) else None,
    ):
        if isinstance(value, int) and value > 0:
            return value
    return None


# --- mesajları sunucu biçimine çevirme -----------------------------------------------------


def _tool_to_wire(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": tool.name, "description": tool.description, "parameters": tool.parameters},
    }


def _to_wire(messages: Sequence[Message], *, provider: str, model: str, vision: bool) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = []
    tool_images: list[tuple[str, Image]] = []
    last_user = max((i for i, message in enumerate(messages) if message.role == "user"), default=-1)

    for index, message in enumerate(messages):
        if message.role != "tool" and tool_images:
            wire.append(_tool_images_message(tool_images, vision))
            tool_images = []
        if message.role == "system":
            _append_system(wire, message.text)
        elif message.role == "user":
            wire.append({"role": "user", "content": _content(message.text, message.images, vision)})
        elif message.role == "assistant":
            state = message.provider_state
            # Düşünme yalnızca süren görevde geri verilir; şablonlar eskisini zaten atıyor.
            keep = index > last_user and state and (state.provider, state.model) == (provider, model)
            wire.append(_assistant_to_wire(message, state.payload if keep and state else None))
        else:
            wire.append(_tool_result_to_wire(message))
            tool_images += [(message.tool_name, image) for image in message.images]
    if tool_images:
        wire.append(_tool_images_message(tool_images, vision))
    return wire


def _append_system(wire: list[dict[str, Any]], text: str) -> None:
    """Qwen şablonu tek ve en başta sistem mesajı ister; araya girenler kullanıcı notuna döner."""
    if not wire:
        wire.append({"role": "system", "content": text})
    elif len(wire) == 1 and wire[0]["role"] == "system":
        wire[0]["content"] += f"\n\n{text}"
    else:
        wire.append({"role": "user", "content": f"[Sistem notu] {text}"})


def _assistant_to_wire(message: Message, state: dict[str, Any] | None) -> dict[str, Any]:
    wire: dict[str, Any] = {"role": "assistant", "content": message.text}
    if state:
        wire["reasoning_content"] = state["reasoning_content"]
    if message.tool_calls:
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                # Bozuk ham metin gönderilmez: llama.cpp şablonu onu ayrıştırmaya çalışıp hata verir.
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments, ensure_ascii=False),
                },
            }
            for call in message.tool_calls
        ]
    return wire


def _tool_result_to_wire(message: Message) -> dict[str, Any]:
    text = f"HATA: {message.text}" if message.is_error else message.text
    return {"role": "tool", "tool_call_id": message.tool_call_id, "content": text}


def _tool_images_message(images: Sequence[tuple[str, Image]], vision: bool) -> dict[str, Any]:
    names = ", ".join(dict.fromkeys(name for name, _ in images if name))
    text = f"[Araç çıktısındaki görüntü: {names}]" if names else "[Araç çıktısındaki görüntü]"
    return {"role": "user", "content": _content(text, [image for _, image in images], vision)}


def _content(text: str, images: Sequence[Image], vision: bool) -> str | list[dict[str, Any]]:
    if not images:
        return text
    if not vision:
        return f"{text}\n[{len(images)} görüntü gönderilmedi: bu model görüntü göremiyor]".strip()
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    return parts + [{"type": "image_url", "image_url": {"url": _data_url(image)}} for image in images]


def _data_url(image: Image) -> str:
    return f"data:{_true_mime(image)};base64,{base64.b64encode(image.data).decode('ascii')}"


def _true_mime(image: Image) -> str:
    """Dosya imzası etikete üstün gelir; yanlış türü bazı sunucular reddediyor."""
    data = image.data
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return image.mime


# --- SSE -----------------------------------------------------------------------------------


async def _sse_objects(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """``data:`` satırlarındaki JSON nesneleri; ``[DONE]`` ``{"done": True}`` olarak gelir."""
    async for line in _lines(response):
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            yield {"done": True}
            return
        try:
            chunk = json.loads(data)
        except (ValueError, RecursionError):
            raise ProviderError(ErrorKind.SERVER, t(_BAD_REPLY)) from None
        if isinstance(chunk, dict):
            yield chunk


async def _lines(response: httpx.Response) -> AsyncIterator[str]:
    # httpx'in aiter_lines'ı U+2028 gibi karakterlerde de böler; JSON içinde kaçışsız gelebiliyorlar.
    buffer = bytearray()
    async for data in response.aiter_bytes():
        buffer += data
        *complete, rest = buffer.split(b"\n")
        for line in complete:
            yield line.rstrip(b"\r").decode("utf-8", errors="replace")
        buffer = rest
    if buffer:
        yield buffer.decode("utf-8", errors="replace")


# --- yanıtı biriktirme ---------------------------------------------------------------------


def _count(value: Any) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        return 0


@dataclass(slots=True)
class _PartialCall:
    id: str
    name: str = ""
    arguments: str = ""


@dataclass(slots=True)
class _ReplyBuilder:
    """Akış parçalarını olaylara ve sonunda tek bir ``Message``'a çevirir."""

    tools: Mapping[str, dict[str, Any]]
    text: list[str] = field(default_factory=list)
    thinking: list[str] = field(default_factory=list)
    calls: list[_PartialCall] = field(default_factory=list)
    recovered: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    finished: bool = False
    usage: Usage = field(default_factory=Usage)
    tokens_per_second: float | None = None
    _open_calls: dict[int, _PartialCall] = field(default_factory=dict)
    _leaks: _LeakFilter = field(init=False)
    _stray: _StrayThinkEnd = field(default_factory=lambda: _StrayThinkEnd())
    _answer_start: int = 0  # cevap ``text``in bu parçasından başlar

    def __post_init__(self) -> None:
        self._leaks = _LeakFilter(self.tools)

    def feed(self, chunk: dict[str, Any]) -> Iterator[StreamEvent]:
        if chunk.get("done"):
            self.finished = True
            return
        self._read_usage(chunk)
        for choice in chunk.get("choices") or ():
            delta = choice.get("delta") or {}
            thinking = delta.get("reasoning_content") or delta.get("reasoning")
            if thinking and isinstance(thinking, str):
                yield self._think(thinking)
            content = delta.get("content")
            if isinstance(content, list):
                yield from self._feed_parts(content)
            elif content and isinstance(content, str):
                yield from self._emit(self._leaks.feed(content))
            for fragment in delta.get("tool_calls") or ():
                yield from self._feed_call(fragment)
            if reason := choice.get("finish_reason"):
                self.finish_reason = str(reason)
                self.finished = True

    def _think(self, text: str) -> ThinkingDelta:
        self.thinking.append(text)
        return ThinkingDelta(text)

    def _feed_parts(self, parts: Sequence[Any]) -> Iterator[StreamEvent]:
        """Mistral'in düşünen modelleri metin yerine ``text`` ve ``thinking`` parçaları yolluyor."""
        for part in parts:
            if not isinstance(part, dict):
                continue
            if thinking := part.get("thinking"):
                inner = thinking if isinstance(thinking, list) else [{"text": thinking}]
                if text := "".join(str(p.get("text") or "") for p in inner if isinstance(p, dict)):
                    yield self._think(text)
            elif isinstance(text := part.get("text"), str) and text:
                yield from self._emit(self._leaks.feed(text))

    def flush(self) -> Iterator[StreamEvent]:
        yield from self._emit(self._leaks.flush())
        yield from self._show(self._stray.feed("", last=True))

    def complete(self, provider: str, model: str) -> Completed:
        calls = [self._finish_call(call) for call in self.calls]
        known = [(call.name, call.arguments) for call in calls]
        calls += [call for call in self.recovered if (call.name, call.arguments) not in known]
        for number, call in enumerate(calls):  # bazı sunucular her çağrıya aynı kimliği veriyor
            if any(call.id == other.id for other in calls[:number]):
                call.id = new_call_id()
        state = None
        if self.thinking:
            state = ProviderState(provider, model, {"reasoning_content": "".join(self.thinking)})
        answer = "".join(self.text[self._answer_start :]).strip() if self._answer_start else ""
        message = Message("assistant", answer or "".join(self.text), tool_calls=calls, provider_state=state)
        return Completed(message, self._stop_reason(calls), self.usage)

    def _stop_reason(self, calls: Sequence[ToolCall]) -> StopReason:
        reason = _STOP_REASONS.get(self.finish_reason, "other" if self.finish_reason else "end")
        if reason == "end" and calls:
            return "tool_calls"
        return "end" if reason == "tool_calls" and not calls else reason

    def _emit(self, pieces: Sequence[str | ToolCall]) -> Iterator[StreamEvent]:
        for piece in pieces:
            if isinstance(piece, ToolCall):
                self.recovered.append(piece)
                yield ToolCallStarted(piece.name)
            else:
                yield from self._show(self._stray.feed(piece))

    def _show(self, pieces: Sequence[str | None]) -> Iterator[StreamEvent]:
        for piece in pieces:
            if piece is None:
                self._answer_start = len(self.text)
            else:
                self.text.append(piece)
                yield TextDelta(piece)

    def _feed_call(self, fragment: dict[str, Any]) -> Iterator[StreamEvent]:
        index = fragment.get("index") or 0
        call = self._open_calls.get(index)
        function = fragment.get("function") or {}
        call_id = str(fragment.get("id") or "")
        if not isinstance(function.get("name") or "", str):
            raise TypeError("araç adı metin değil")
        # Bazı sunucular her çağrıya index 0 veriyor; yeni kimlikle gelen ad yeni çağrıdır.
        if call is None or (call_id and call.id != call_id and call.name and function.get("name")):
            call = _PartialCall(call_id or new_call_id())
            self._open_calls[index] = call
            self.calls.append(call)
        if (name := function.get("name")) and not call.name:
            call.name = name
            yield ToolCallStarted(name)
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            call.arguments += arguments
        elif arguments is not None:
            call.arguments = json.dumps(arguments, ensure_ascii=False)

    def _finish_call(self, call: _PartialCall) -> ToolCall:
        truncated = self.finish_reason == "length" and call is self.calls[-1]
        arguments, error = parse_arguments(call.arguments, repair=not truncated)
        if error and truncated:
            error = t(
                "Yanıt uzunluk sınırında kesildi, argümanlar yarım kaldı. Daha kısa parçalar hâlinde dene."
            )
        return ToolCall(call.name, arguments, call.id, call.arguments, error)

    def _read_usage(self, chunk: dict[str, Any]) -> None:
        if timings := chunk.get("timings"):
            self.tokens_per_second = timings.get("predicted_per_second")
            cached = _count(timings.get("cache_n"))
            prompt = _count(timings.get("prompt_n"))
            self.usage = Usage(cached + prompt, _count(timings.get("predicted_n")), cached)
        if usage := chunk.get("usage"):
            details = usage.get("prompt_tokens_details") or {}
            self.usage = Usage(
                _count(usage.get("prompt_tokens")),
                _count(usage.get("completion_tokens")),
                _count(details.get("cached_tokens")),
            )


# --- metne sızan etiketler ve araç çağrıları -----------------------------------------------

_THINK_END = "</think>"


class _StrayThinkEnd:
    """Model cevaba başladıktan sonra tek başına ``</think>`` yazıp cevabı yineleyebiliyor.

    Kendi satırında duran etiket gösterilmez, yerine ``None`` verilir: asıl cevap ondan sonrasıdır. Cümle
    ya da kod örneği içinde geçene ve düşünmeyi metne yazan sunucunun ``<think>`` çiftine dokunulmaz.
    """

    def __init__(self) -> None:
        self._held = ""
        self._seen = ""

    def feed(self, text: str, last: bool = False) -> list[str | None]:
        self._held += text
        pieces: list[str | None] = []
        while (start := self._held.find(_THINK_END)) >= 0:
            pieces.append(self._take(start))
            rest_of_line, newline, _ = self._held[len(_THINK_END) :].partition("\n")
            if not rest_of_line.strip() and not newline and not last:
                return [p for p in pieces if p != ""]  # satırın devamı henüz gelmedi
            alone = not rest_of_line.strip() and self._seen.endswith("\n")
            if alone and self._seen.count("```") % 2 == 0 and "<think>" not in self._seen:
                self._held = self._held[len(_THINK_END) :]
                pieces.append(None)
            else:
                pieces.append(self._take(len(_THINK_END)))
        pieces.append(
            self._take(len(self._held) - (0 if last else _partial_tag_length(self._held, _THINK_END)))
        )
        return [p for p in pieces if p != ""]

    def _take(self, length: int) -> str:
        taken, self._held = self._held[:length], self._held[length:]
        self._seen += taken
        return taken


_OPEN_TAG = "<tool_call>"
_CLOSE_TAG = "</tool_call>"
_FUNCTION = re.compile(r"<function=([^>\s]+)\s*>(.*?)(</function>)?\Z", re.DOTALL)
# Değerin içinde "</parameter>" geçebilir; gerçek kapanışın ardından yeni etiket ya da son gelir.
_PARAMETER = re.compile(
    r"<parameter=([^>\s]+)\s*>(.*?)</parameter>(?=\s*(?:<parameter=|\Z))",
    re.DOTALL,
)


class _LeakFilter:
    """Sunucunun ayrıştıramayıp metin olarak bıraktığı ``<tool_call>`` bloklarını yakalar.

    Blok geçerli ve tanınan bir çağrı değilse olduğu gibi metne geri döner.
    """

    def __init__(self, tools: Mapping[str, dict[str, Any]]) -> None:
        self._tools = tools
        self._held = ""
        self._capturing = False
        self._visible: list[str] = []

    def feed(self, text: str) -> list[str | ToolCall]:
        if not self._tools:
            return [text]
        self._held += text
        pieces: list[str | ToolCall] = []
        while (piece := self._next_piece()) is not None:
            if piece:
                pieces.append(piece)
        return pieces

    def flush(self) -> list[str | ToolCall]:
        held, self._held = self._held, ""
        if not held:
            return []
        if self._capturing and (call := self._parse(held.removeprefix(_OPEN_TAG), closed=False)):
            return [call]
        return [held]

    def _next_piece(self) -> str | ToolCall | None:
        """Kesinleşen sıradaki parça; daha fazla metin gerekiyorsa ``None``."""
        if self._capturing:
            end = self._held.find(_CLOSE_TAG)
            if end < 0:
                return None
            block, self._held = self._split(end + len(_CLOSE_TAG))
            self._capturing = False
            body = block.removeprefix(_OPEN_TAG).removesuffix(_CLOSE_TAG)
            return self._parse(body, closed=True) or block

        start = self._held.find(_OPEN_TAG)
        if start < 0:
            visible, self._held = self._split(len(self._held) - _partial_tag_length(self._held, _OPEN_TAG))
            self._visible.append(visible)
            return visible or None
        visible, self._held = self._split(start)
        self._visible.append(visible)
        if "".join(self._visible).count("```") % 2:
            # Model biçimi örnek olarak anlatıyor; örnek çalıştırılmaz.
            _, self._held = self._split(len(_OPEN_TAG))
            return visible + _OPEN_TAG
        self._capturing = True
        return visible

    def _split(self, position: int) -> tuple[str, str]:
        return self._held[:position], self._held[position:]

    def _parse(self, body: str, *, closed: bool) -> ToolCall | None:
        body = body.strip()
        call = (
            self._parse_xml(body, closed) if body.startswith("<function=") else self._parse_json(body, closed)
        )
        return call if call and call.name in self._tools else None

    def _parse_xml(self, body: str, closed: bool) -> ToolCall | None:
        match = _FUNCTION.match(body)
        if match is None or not (closed or match[3]):
            return None
        if _PARAMETER.sub("", match[2]).strip():
            return None  # biçim beklenenden farklı; eksik argümanla çağırmaktansa hiç çağırma
        name = match[1]
        properties = self._tools.get(name, {}).get("properties") or {}
        arguments = {
            key: _coerce(_trim_newlines(value), properties.get(key) or {})
            for key, value in _PARAMETER.findall(match[2])
        }
        return ToolCall(name, arguments, raw_arguments=body)

    def _parse_json(self, body: str, closed: bool) -> ToolCall | None:
        data, error = parse_arguments(body, repair=closed)
        if error or not isinstance(name := data.get("name"), str):
            return None
        raw = data.get("arguments", data.get("parameters", {}))
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        arguments, error = parse_arguments(text)
        return ToolCall(name, arguments, raw_arguments=text, parse_error=error)


def _partial_tag_length(text: str, tag: str) -> int:
    """Metnin sonunda etiketin başı olabilecek kaç karakter var?"""
    for length in range(min(len(tag) - 1, len(text)), 0, -1):
        if text.endswith(tag[:length]):
            return length
    return 0


def _trim_newlines(value: str) -> str:
    # Şablon değeri kendi satırına koyuyor; yalnızca o iki satır sonu biçime ait.
    return value.removeprefix("\n").removesuffix("\n")


def _coerce(value: str, schema: dict[str, Any]) -> Any:
    """XML'de her değer metindir; türü aracın şemasından anlaşılır."""
    types = _schema_types(schema)
    literal = value.strip()
    if "null" in types and literal in ("null", "None"):
        return None
    if "string" in types or (not types and not literal.startswith(("{", "["))):
        return value
    if literal in ("True", "False"):
        return literal == "True"
    try:
        return json.loads(literal)
    except ValueError:
        return value


def _schema_types(schema: dict[str, Any]) -> set[str]:
    declared = schema.get("type")
    types = {declared} if isinstance(declared, str) else set(declared or ())
    for option in schema.get("anyOf") or schema.get("oneOf") or ():
        types |= _schema_types(option)
    return types


# --- argüman JSON'u ------------------------------------------------------------------------

_CODE_FENCE = re.compile(r"\A```\w*\s*(.*?)\s*```\Z", re.DOTALL)


def parse_arguments(raw: str, *, repair: bool = True) -> tuple[dict[str, Any], str | None]:
    """Ham metinden (argümanlar, hata). Yalnızca anlamı değiştirmeyen onarımlar denenir."""
    text = raw.strip()
    if not text:
        return {}, None
    value, error = _load_object(text)
    if value is None and repair:
        text = fenced[1] if (fenced := _CODE_FENCE.match(text)) else text
        for candidate in (text, _close_and_clean(text)):
            value = _load_object(candidate)[0]
            if value is None:
                value = _load_python_dict(candidate)
            if value is not None:
                break
    if value is not None:
        return value, None
    return {}, error


def _load_object(text: str) -> tuple[dict[str, Any] | None, str]:
    value: Any = text
    try:
        # İkinci tur, bir kez daha metne sarılmış JSON içindir.
        for _ in range(2):
            value = json.loads(value, strict=False)
            if not isinstance(value, str):
                break
    except json.JSONDecodeError as error:
        hint = t(" Ters bölü çizgisini \\\\ olarak yaz.") if "escape" in error.msg else ""
        return None, t(
            "Argümanlar geçerli JSON değil: {msg} (karakter {pos}).{hint}",
            msg=error.msg,
            pos=error.pos,
            hint=hint,
        )
    except ValueError:  # Python 4300 haneden uzun sayıyı çevirmiyor
        return None, t("Argümanlarda okunamayacak kadar uzun bir sayı var.")
    except RecursionError:
        return None, t("Argümanlar çok derin iç içe.")
    if not isinstance(value, dict):
        return None, t("Argümanlar bir JSON nesnesi ({...}) olmalı.")
    return value, ""


def _load_python_dict(text: str) -> dict[str, Any] | None:
    if not text.startswith("{"):
        return None
    try:
        with warnings.catch_warnings():
            # Tanınmayan kaçış (ör. 'C:\Dosya') tahmin edilmez, hata sayılır.
            warnings.simplefilter("error")
            value = ast.literal_eval(text)
        # JSON'a çevrilemeyen (küme, bayt) ya da metin olmayan anahtarlı değerler elenir.
        json.dumps(value)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return value
    return None


def _close_and_clean(text: str) -> str:
    """Fazla virgülleri atar, açık kalan tırnak ve parantezleri kapatır; metinlerin içine dokunmaz."""
    output: list[str] = []
    closers: list[str] = []
    quote = ""
    escaped = False
    for char in text:
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char in "{[":
            closers.append("}" if char == "{" else "]")
        elif char in "}]":
            _drop_trailing_comma(output)
            if closers:
                closers.pop()
        output.append(char)
    if quote:
        output.append(quote)
    _drop_trailing_comma(output)
    return "".join(output) + "".join(reversed(closers))


def _drop_trailing_comma(output: list[str]) -> None:
    index = len(output) - 1
    while index >= 0 and output[index].isspace():
        index -= 1
    if index >= 0 and output[index] == ",":
        del output[index:]
