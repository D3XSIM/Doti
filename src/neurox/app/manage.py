"""Ayar işleri: API anahtarları, uyumlu sunucunun adresi, MCP sunucuları."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import ValidationError

from neurox.app.backend import server_of
from neurox.app.errors import AppError
from neurox.core.config import McpServer, Settings
from neurox.providers import keys
from neurox.providers.cloud import CLOUD_SERVICES

KEY_NAMES = [*CLOUD_SERVICES, "uyumlu", "tavily"]  # tavily: isteğe bağlı arama servisi
_TOOL_SETS = ("masaustu", "tarayici", "zamanli")


def is_key_name(name: str) -> bool:
    return name in KEY_NAMES or bool(keys.MCP_KEY.fullmatch(name))


def set_address(settings: Settings, url: str, model: str) -> bool:
    """Uyumlu sunucuyu değiştirir. Eskisinin anahtarı silindiyse ``True``."""
    saved = Settings.load()  # pencere açıkken adres terminalden değiştirilmiş olabilir
    old = saved.compat_base_url or settings.compat_base_url
    # Eski sunucunun anahtarı yeni sunucuya gönderilmesin; silinemezse adres de değişmez.
    forgot = bool(old) and server_of(old) != server_of(url) and keys.delete_key("uyumlu")
    for each in (saved, settings):
        each.compat_base_url = url
        each.models["uyumlu"] = model
        each.save()
    return forgot


def add_server(settings: Settings, name: str, target: str, args: Sequence[str] = ()) -> None:
    is_url = "://" in target
    if is_url and args:
        raise AppError("Adresten sonra bir şey yazılmaz. Başlık gerekiyorsa ayarlar.json: headers")
    if name in _TOOL_SETS:
        raise AppError(f"{name} NeuroX'in kendi araç setinin adı. Başka ad seç.")
    before = settings.mcp_servers.get(name)
    try:
        settings.mcp_servers[name] = (
            McpServer(url=target) if is_url else McpServer(command=target, args=list(args))
        )
        Settings.model_validate(settings.model_dump())
    except ValidationError as error:
        # Pencere açık kalır: geçersiz kayıt sonraki kaydetmeleri de bozmasın.
        settings.mcp_servers.pop(name, None)
        if before:
            settings.mcp_servers[name] = before
        first = error.errors()[0]
        wrong_name = "[key]" in first["loc"]
        why = "Ad küçük İngiliz harfi, rakam, - ve _ içerebilir." if wrong_name else first["msg"]
        raise AppError(f"Eklenmedi: {why}") from None
    settings.save()


def remove_server(settings: Settings, name: str) -> None:
    if settings.mcp_servers.pop(name, None) is None:
        raise AppError(f"{name} adında MCP sunucusu yok.")
    settings.save()
