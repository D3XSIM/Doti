"""API anahtarları Windows Kimlik Bilgileri Yöneticisi'nde durur; dosyaya ya da günlüğe yazılmaz."""

from __future__ import annotations

import os
import re

from doti.core.language import t

_SERVICE = "Doti"
_ENV_VARS = {
    "openai": "OPENAI_API_KEY",
    "grok": "XAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "tavily": "TAVILY_API_KEY",  # model değil, isteğe bağlı arama servisi
}
_KNOWN = (*_ENV_VARS, "uyumlu")
MCP_KEY = re.compile(r"mcp:[a-z0-9_-]{1,40}")  # MCP sunucusuna verilecek anahtar


class KeyStoreError(Exception):
    """Kullanıcıya gösterilebilir Türkçe mesaj taşır; asla anahtar içermez."""


def get_key(provider: str) -> str | None:
    """Kayıtlı anahtar; yoksa ortam değişkenindeki."""
    from_env = os.environ.get(_ENV_VARS.get(_check(provider), ""), "").strip() or None
    try:
        return _read(provider) or from_env
    except KeyStoreError:
        if from_env:
            return from_env
        raise


def set_key(provider: str, key: str) -> None:
    key = key.strip()
    if not key:
        raise KeyStoreError(t("Anahtar boş olamaz."))
    if not key.isascii() or not key.isprintable() or " " in key:
        raise KeyStoreError(t("Anahtarda geçersiz karakter var. Yalnızca anahtarı kopyalayıp yapıştır."))
    from keyring.errors import KeyringError

    try:
        _backend().set_password(_SERVICE, _check(provider), key)
    except (KeyringError, OSError):
        raise KeyStoreError(t("Anahtar Windows Kimlik Bilgileri Yöneticisi'ne kaydedilemedi.")) from None


def delete_key(provider: str) -> bool:
    """Kayıtlı anahtarı siler; kayıt yoksa ``False``. Ortam değişkenine dokunmaz."""
    from keyring.errors import KeyringError

    if _read(provider) is None:
        return False
    try:
        _backend().delete_password(_SERVICE, provider)
    except (KeyringError, OSError):
        raise KeyStoreError(t("Anahtar Windows Kimlik Bilgileri Yöneticisi'nden silinemedi.")) from None
    return True


def saved_names() -> list[str]:
    """Doti'nin bütün kayıtları, silinmiş bir MCP sunucusundan kalan anahtar da."""
    from win32ctypes.pywin32 import pywintypes, win32cred

    try:
        entries = win32cred.CredEnumerate(None, 0)
    except pywintypes.error:  # hiç kayıt yok
        return []
    # keyring ikinci ve sonraki kayıtları "ad@Doti" diye saklar.
    return sorted({e["UserName"] for e in entries if e["TargetName"].rpartition("@")[2] == _SERVICE})


def has_key(provider: str) -> bool:
    try:
        return get_key(provider) is not None
    except KeyStoreError:
        return False


def configured_providers() -> list[str]:
    return [provider for provider in _KNOWN if provider != "tavily" and has_key(provider)]


def mask(key: str) -> str:
    """Ekranda gösterilecek hali: ``sk-…wxyz``."""
    return f"{key[:3]}…{key[-4:]}" if len(key) >= 16 else "…"


def _check(provider: str) -> str:
    if provider not in _KNOWN and not MCP_KEY.fullmatch(provider):
        raise KeyStoreError(
            t(
                "Bilinmeyen sağlayıcı: {provider}. Seçenekler: {names}",
                provider=provider,
                names=", ".join(_KNOWN),
            )
        )
    return provider


def _read(provider: str) -> str | None:
    from keyring.errors import KeyringError

    try:
        return _backend().get_password(_SERVICE, _check(provider)) or None
    except (KeyringError, OSError):
        raise KeyStoreError(t("Windows Kimlik Bilgileri Yöneticisi okunamadı.")) from None


def _backend():
    import keyring

    backend = keyring.get_keyring()
    # Zincir arka ucu birkaç depoyu sırayla dener; biri bile güvensizse anahtar oraya düşebilir.
    for part in getattr(backend, "backends", None) or [backend]:
        # keyring güvenli depolara en az 1 öncelik verir; düz metin, boş ve bozuk olanlar altındadır.
        if type(part).__module__.startswith("keyrings.alt") or part.priority < 1:
            raise KeyStoreError(
                t(
                    "Güvenli anahtar deposu bulunamadı, anahtar düz metin olarak saklanmaz. "
                    "Windows Kimlik Bilgileri Yöneticisi'nin açık olduğunu denetle."
                )
            )
    return backend
