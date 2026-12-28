"""Bulut sağlayıcılarının ortak yanı: adlar, hata çevirisi, model listesi, oluşturma."""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import re
import time
from abc import abstractmethod
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from doti.core.language import later, t
from doti.core.messages import Image, Message, ToolCall
from doti.providers.base import ErrorKind, ModelInfo, Provider, ProviderError

# Düşünen bulut modellerinde çıktı sınırı düşünmeyi de kapsar; yerel varsayılan (4096) kısa kalır.
CLOUD_MAX_TOKENS = 32_000
SDK_RETRIES = 2
INFO_TIMEOUT = 30.0  # saniye; model bilgisi ve listesi gibi kısa istekler
_PREPARE_TIMEOUT = 10.0  # saniye; kullanıcı bu sırada cevabı bekliyor
_PREPARE_PAUSE = 60.0  # başarısız denemeden sonra; ajan her adımda yeniden soruyor


@dataclass(frozen=True, slots=True)
class CloudService:
    id: str
    name: str
    key_url: str  # kullanıcının anahtar oluşturduğu sayfa
    billing_url: str


CLOUD_SERVICES = {
    service.id: service
    for service in (
        CloudService(
            "openai",
            "ChatGPT",
            "https://platform.openai.com/api-keys",
            "https://platform.openai.com/settings/organization/billing",
        ),
        CloudService("grok", "Grok", "https://console.x.ai/team/default/api-keys", "https://console.x.ai"),
        CloudService("gemini", "Gemini", "https://aistudio.google.com/apikey", "https://aistudio.google.com"),
        CloudService(
            "claude", "Claude", "https://platform.claude.com/keys/api-keys", "https://platform.claude.com"
        ),
    )
}
PROVIDER_NAMES = {
    "yerel": later("Yerel model"),
    "uyumlu": later("Uyumlu sunucu"),
    **{service.id: service.name for service in CLOUD_SERVICES.values()},
}


def create_cloud_provider(provider_id: str, model: str, api_key: str) -> Provider:
    """SDK'lar burada değil ilk istekte yüklenir; yerel modda açılış hızlı kalır."""
    if provider_id in ("openai", "grok"):
        from doti.providers.openai import ResponsesProvider

        return ResponsesProvider(provider_id, model, api_key)
    if provider_id == "gemini":
        from doti.providers.gemini import GeminiProvider

        return GeminiProvider(model, api_key)
    if provider_id == "claude":
        from doti.providers.claude import ClaudeProvider

        return ClaudeProvider(model, api_key)
    raise ProviderError(
        ErrorKind.BAD_REQUEST, t("Bilinmeyen bulut sağlayıcısı: {provider_id}", provider_id=provider_id)
    )


# --- ortak sağlayıcı davranışı -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Failure:
    """SDK hatasının sağlayıcıdan bağımsız özeti."""

    status: int | None = None
    codes: tuple[str, ...] = ()
    message: str = ""


class CloudProvider(Provider):
    is_cloud = True
    # Servis, kendi başka bir modelinin ham parçalarını kabul ediyorsa True.
    _shares_state = False

    def __init__(self, provider_id: str, model: str, api_key: str, http_client: Any = None) -> None:
        self.id = provider_id
        self.model = model
        self._key = api_key
        self._http_client = http_client  # testler sahte taşıma katmanı verir
        self._context_length: int | None = None
        self._prepared = False
        self._prepare_after = 0.0

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.id!r}, {self.model!r})"

    @property
    def context_length(self) -> int | None:
        """``prepare`` bitene kadar ``None``; OpenAI bu bilgiyi hiç vermiyor."""
        return self._context_length

    async def prepare(self) -> None:
        """Başarısız olursa ``ProviderError`` atar; sohbet bu bilgi olmadan da sürer.

        Hemen ardından gelen çağrılar servise yeniden sormadan döner.
        """
        if self._prepared or time.monotonic() < self._prepare_after:
            return
        try:
            with self._translated():
                await self._connect()  # SDK'nın yüklenmesi süreye katılmaz
                async with asyncio.timeout(_PREPARE_TIMEOUT):
                    await self._load_info()
        except (ProviderError, TimeoutError) as error:
            self._prepare_after = time.monotonic() + _PREPARE_PAUSE
            if isinstance(error, ProviderError):
                raise
            raise self._network_error() from None
        self._prepared = True

    @abstractmethod
    async def _connect(self) -> Any:
        """SDK istemcisi; ilk çağrıda oluşturulur."""

    async def _load_info(self) -> None:
        """Modelin sınırlarını servisten okur; bildirmeyen servis bunu boş bırakır."""
        return None

    @abstractmethod
    def _describe(self, error: Exception) -> Failure | None:
        """SDK'nın kendi hatasıysa özeti, değilse ``None``."""

    @contextmanager
    def _translated(self) -> Iterator[None]:
        """SDK ve bağlantı hatalarını ``ProviderError``'a çevirir; program hatalarına dokunmaz."""
        import httpx2

        try:
            yield
        except httpx2.HTTPError:
            raise self._network_error() from None
        except (json.JSONDecodeError, UnicodeDecodeError):  # akış bozuk geldi
            raise self._network_error() from None
        except Exception as error:
            failure = self._describe(error)
            if failure is None:
                raise
            raise self._failed(failure) from None

    def _network_error(self) -> ProviderError:
        name = CLOUD_SERVICES[self.id].name
        return ProviderError(
            ErrorKind.NETWORK,
            t(
                "{name} bağlantısı kurulamadı ya da yarıda kesildi. İnternet bağlantını "
                "denetleyip yeniden dene.",
                name=name,
            ),
        )

    def _failed(self, failure: Failure) -> ProviderError:
        kind = classify(failure)
        if kind is ErrorKind.NETWORK:
            return self._network_error()
        return ProviderError(kind, _explain(CLOUD_SERVICES[self.id], kind, failure, self._key))

    def _state(self, message: Message) -> Any | None:
        """Geri gönderilebilecek ham parçalar; başka servisinkiler yok sayılır."""
        state = message.provider_state
        if state and state.provider == self.id and (self._shares_state or state.model == self.model):
            return state.payload
        return None


def stream_timeout() -> Any:
    """Okuma süresi iki akış parçası arasındadır: uzun düşünmeye yeter, ölü bağlantıyı sonunda bırakır."""
    import httpx2

    return httpx2.Timeout(600, connect=10)


async def load_sdk(name: str) -> Any:
    """SDK'ların yüklenmesi saniyeler sürebilir; arayüz donmasın diye ayrı iş parçacığında yapılır."""
    return await asyncio.to_thread(importlib.import_module, name)


# --- hatalar -------------------------------------------------------------------------------

CONNECTION = "connection"

_QUOTA_CODES = {
    "insufficient_quota",
    "credit_balance_exhausted",
    "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded",
    "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
    "enforced_spend_limit_reached",
    "billing_error",
    "payment_required",
    "quota_exceeded",
}
# Servis girdiyi içeriği yüzünden geri çevirdi. Aynı istek yeniden gönderilmemeli.
_REFUSAL_CODES = {
    # OpenAI
    "misalignment_policy_violation",
    "cyber_policy",
    "bio_policy",
    "image_content_policy_violation",
    # Gemini: https://aistudio.google.com/docs/api-errors#generation-blocked-codes
    "safety",
    "jailbreak",
    "recitation",
    "prohibited_content",
    "spii",
    "blocklist",
    "language",
    "content_blocked",
}
_AUTH_CODES = {"authentication_error", "authentication", "invalid_api_key", "unauthenticated"}
_PERMISSION_CODES = {"permission_error", "permission_denied"}
_RATE_CODES = {
    "rate_limit_error",
    "rate_limit_exceeded",
    "too_many_requests",
    "slow_down",
    "resource_exhausted",
}
_SERVER_CODES = {
    "server_error",
    "api_error",
    "timeout_error",
    "overloaded_error",
    "server_is_overloaded",
    "internal",
    "internal_error",
    "internal_server_error",
    "bad_gateway",
    "unavailable",
    "service_unavailable",
    "gateway_timeout",
    "deadline_exceeded",
    # Gemini'nin bozuk model çıktısı kodları: istek doğrudur, yeniden denemek yeter.
    "malformed_function_call",
    "malformed_tool_call",
    "unexpected_tool_call",
    "too_many_tool_calls",
    "missing_thought_signature",
}
_QUOTA_TEXT = re.compile(
    r"credit balance|spend(ing)? (limit|cap)|used all available credits|api usage limits", re.I
)
_REFUSAL_TEXT = re.compile(r"violat\w+ (our )?usage (guideline|polic)|content filtering policy", re.I)
_KEY_TEXT = re.compile(
    r"(incorrect|invalid) api[ _]key|api[ _]key.{0,20}(not valid|invalid|incorrect|expired)", re.I
)
_OVERFLOW_TEXT = re.compile(
    r"context[ _](length|window|limit)|prompt is too long|maximum prompt length|token count.*exceeds", re.I
)


def classify(failure: Failure) -> ErrorKind:
    status, codes, text = failure.status, {c.lower() for c in failure.codes}, failure.message
    if CONNECTION in codes:
        return ErrorKind.NETWORK
    # Kodu olanlar 403 ile gelebiliyor; anahtar sorunu sanılmasın diye önce bakılır.
    if codes & _REFUSAL_CODES or _REFUSAL_TEXT.search(text):
        return ErrorKind.REFUSAL
    if status == 402 or codes & _QUOTA_CODES or _QUOTA_TEXT.search(text):
        return ErrorKind.QUOTA
    if status in (401, 403) or codes & (_AUTH_CODES | _PERMISSION_CODES) or _KEY_TEXT.search(text):
        return ErrorKind.AUTH
    if status == 429 or codes & _RATE_CODES:
        return ErrorKind.RATE_LIMIT
    if status == 413 or "context_length_exceeded" in codes or _OVERFLOW_TEXT.search(text):
        return ErrorKind.CONTEXT_OVERFLOW
    if status == 408 or (status or 0) >= 500 or codes & _SERVER_CODES:
        return ErrorKind.SERVER
    return ErrorKind.BAD_REQUEST


def _explain(service: CloudService, kind: ErrorKind, failure: Failure, api_key: str) -> str:
    name = service.name
    if kind is ErrorKind.AUTH:
        if failure.status == 403 or _PERMISSION_CODES & {c.lower() for c in failure.codes}:
            return t(
                "{name} anahtarının bu modele ya da işleme izni yok. Başka model seç veya "
                "anahtarın yetkilerini denetle: {key_url}",
                name=name,
                key_url=service.key_url,
            )
        return t(
            "{name} API anahtarı geçersiz. Yenisini Ayarlar'dan ya da `doti anahtar ekle {id}` ile kaydet.",
            name=name,
            id=service.id,
        )
    if kind is ErrorKind.QUOTA:
        return t(
            "{name} hesabının kredisi bitti ya da harcama sınırı doldu. Bakiyeni denetle: {billing_url}",
            name=name,
            billing_url=service.billing_url,
        )
    if kind is ErrorKind.RATE_LIMIT:
        return t("{name} hız sınırına takıldı. Biraz bekleyip yeniden dene.", name=name)
    if kind is ErrorKind.CONTEXT_OVERFLOW:
        return t(
            "Konuşma bu {name} modeline sığmıyor. Yeni sohbet aç ya da daha uzun bağlamlı bir model seç.",
            name=name,
        )
    if kind is ErrorKind.SERVER:
        return t("{name} şu anda yanıt veremiyor. Birazdan yeniden dene.", name=name)
    detail = _safe_detail(failure.message, api_key)
    if kind is ErrorKind.REFUSAL:
        return t(
            "{name} bu isteği içeriği yüzünden geri çevirdi. {detail}", name=name, detail=detail
        ).rstrip()
    if failure.status == 404:
        return t(
            "{name} bu modeli bulamadı. Model listesinden başka bir model seç. {detail}",
            name=name,
            detail=detail,
        ).rstrip()
    return t("{name} isteği kabul etmedi. {detail}", name=name, detail=detail).rstrip()


def _safe_detail(text: str, api_key: str) -> str:
    if api_key:
        text = text.replace(api_key, "***")
    # Sunucular hatalı anahtarı bazen kısaltarak geri yazar.
    text = re.sub(r"\b(sk|xai|AIza|AQ)[-_.\w*]{8,}", "***", text)
    text = " ".join(text.split())
    return t("Ayrıntı: {text}", text=text[:300]) if text else ""


# --- mesaj dönüştürme ----------------------------------------------------------------------


def split_system(messages: Sequence[Message]) -> tuple[str, Sequence[Message]]:
    """Baştaki sistem mesajları ayrı bir alanda gider; geri kalan konuşmadır."""
    count = 0
    while count < len(messages) and messages[count].role == "system":
        count += 1
    return "\n\n".join(m.text for m in messages[:count]), messages[count:]


def image_base64(image: Image) -> str:
    return base64.b64encode(image.data).decode("ascii")


def parse_arguments(raw: str) -> tuple[dict[str, Any], str | None]:
    """Argümanlar ve varsa hata. Boş metin, argümansız çağrı demektir."""
    if not raw.strip():
        return {}, None
    try:
        value = json.loads(raw)
    except ValueError as error:
        return {}, t("JSON çözülemedi ({error})", error=error)
    if not isinstance(value, dict):
        return {}, t("JSON nesnesi bekleniyordu")
    return value, None


def sent_arguments(call: ToolCall) -> dict[str, Any]:
    """Geçmişteki çağrının argümanları. Bozuk olanlar da geçerli bir nesne içinde gösterilir."""
    return invalid_arguments(call.raw_arguments) if call.parse_error else call.arguments


def invalid_arguments(raw: str) -> dict[str, Any]:
    return {"INVALID_JSON": raw}


# --- model listesi -------------------------------------------------------------------------

_NOT_CHAT = re.compile(
    r"(^|[-_/.])(embed|tts|whisper|transcri|moderation|imag|dall-e|sora|veo|video|audio|speech|voice|"
    r"realtime|live|lyria|robotics|nano-banana|computer-use|deep-research|search|aqa|babbage|davinci|"
    r"instruct|stt|translate|rerank|antigravity)",
    re.I,
)
_LESSER = re.compile(
    r"-(preview|exp|experimental|beta|mini|nano|lite|luna|haiku|pro|cyber|codex|code|fast|latest|multi-agent|"
    r"non-reasoning|chat|oss)\b|-\d{4}-\d{2}-\d{2}$|-\d{8}$|-\d{4}$",
    re.I,
)
# Her servisin gündelik ajan işi için önerdiği aile. Yalnızca sıralamayı etkiler:
# hiçbiri listede yoksa en yeni sürüm seçilir.
_FAMILIES = ("opus", "sonnet", "sol", "helium", "flash")


def is_chat_model(model_id: str) -> bool:
    return not _NOT_CHAT.search(model_id)


def default_model(models: list[ModelInfo]) -> str | None:
    """Hesabın gerçekten gördüğü listeden makul bir başlangıç modeli."""
    candidates = [m.id for m in models if is_chat_model(m.id)]
    return max(candidates, key=_preference, default=None)


def _preference(model_id: str) -> tuple[bool, int, tuple[int, ...], int]:
    words = re.split(r"[-_/.]", model_id.lower())
    family = next((len(_FAMILIES) - i for i, name in enumerate(_FAMILIES) if name in words), 0)
    # Dört ve daha çok haneli sayılar sürüm değil tarihtir.
    version = tuple(int(n) for n in re.findall(r"(?<!\d)\d{1,2}(?!\d)", model_id))
    return not _LESSER.search(model_id), family, version, -len(model_id)
