"""Ayar işleri: API anahtarları, uyumlu sunucunun adresi, MCP sunucuları."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from pydantic import ValidationError

from doti.app.backend import server_of
from doti.app.errors import AppError
from doti.core import schedule
from doti.core.config import McpServer, Settings
from doti.core.language import t
from doti.core.store import Store, store_path
from doti.providers import keys
from doti.providers.base import ProviderError
from doti.providers.cloud import CLOUD_SERVICES
from doti.providers.local import normalize_base_url

KEY_NAMES = [*CLOUD_SERVICES, "uyumlu", "tavily"]  # tavily: isteğe bağlı arama servisi
_TOOL_SETS = ("masaustu", "tarayici", "zamanli")


def is_key_name(name: str) -> bool:
    return name in KEY_NAMES or bool(keys.MCP_KEY.fullmatch(name))


def set_address(settings: Settings, url: str, model: str) -> bool:
    """Uyumlu sunucuyu değiştirir. Eskisinin anahtarı silindiyse ``True``."""
    try:
        normalize_base_url(url)
    except ProviderError as error:
        raise AppError(error.message) from None
    saved = Settings.load()  # pencere açıkken adres terminalden değiştirilmiş olabilir
    old = saved.compat_base_url or settings.compat_base_url
    # Eski sunucunun anahtarı yeni sunucuya gönderilmesin; silinemezse adres de değişmez.
    forgot = bool(old) and not _same_server(old, url) and keys.delete_key("uyumlu")
    for each in (saved, settings):
        each.compat_base_url = url
        each.models["uyumlu"] = model
        each.save()
    return forgot


def _same_server(old: str, new: str) -> bool:
    try:
        return server_of(old) == server_of(new)
    except ValueError:  # önceki sürümler bozuk adresi de kaydediyordu
        return False


def add_server(settings: Settings, name: str, target: str, args: Sequence[str] = ()) -> None:
    is_url = "://" in target
    if is_url and args:
        raise AppError(t("Adresten sonra bir şey yazılmaz. Başlık gerekiyorsa ayarlar.json: headers"))
    if name in _TOOL_SETS:
        raise AppError(t("{name} Doti'nin kendi araç setinin adı. Başka ad seç.", name=name))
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
        why = t("Ad küçük İngiliz harfi, rakam, - ve _ içerebilir.") if wrong_name else first["msg"]
        raise AppError(t("Eklenmedi: {why}", why=why)) from None
    settings.save()


def forget_windows_records(*, with_keys: bool) -> None:
    """Doti kaldırılırken: veri klasörünün dışında, Windows'ta kalan kayıtları siler.

    Silinemeyen bir kayıt ötekileri durdurmaz; sonda bildirilir.
    """
    failed: list[Exception] = []

    def attempt(work: Callable[..., None], *args: str) -> None:
        try:
            work(*args)
        except Exception as error:
            failed.append(error)

    def forget_keys() -> None:
        for name in keys.saved_names():
            attempt(keys.delete_key, name)

    def forget_jobs() -> None:
        store = Store()
        for job in store.jobs():
            store.delete_job(job.number)

    attempt(schedule.unregister_all)
    if with_keys:
        attempt(forget_keys)
    elif store_path().exists():
        attempt(forget_jobs)  # veriler kalıyor: yeniden kurulunca çalışmayan görev görünmesin
    if failed:
        raise ExceptionGroup(t("Bazı kayıtlar silinemedi."), failed)


def remove_server(settings: Settings, name: str) -> None:
    if settings.mcp_servers.pop(name, None) is None:
        raise AppError(t("{name} adında MCP sunucusu yok.", name=name))
    settings.save()
