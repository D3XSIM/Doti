"""Seçili sağlayıcıyı açar: yerel motoru kurar ve başlatır ya da bulut istemcisini oluşturur."""

from __future__ import annotations

from urllib.parse import urlsplit

from doti.app.errors import AppError
from doti.app.front import Front
from doti.core.config import Settings
from doti.core.events import Notice
from doti.core.language import t
from doti.engine import setup
from doti.engine.catalog import LOCAL_MODELS
from doti.engine.server import LlamaServer
from doti.providers import keys
from doti.providers.base import Provider
from doti.providers.cloud import CLOUD_SERVICES, create_cloud_provider, default_model
from doti.providers.local import ChatCompletionsProvider

PROVIDERS = ["yerel", *CLOUD_SERVICES, "uyumlu"]


def server_of(url: str) -> str:
    """Onay ve anahtar bu sunucuya aittir: ``https://openrouter.ai``."""
    parts = urlsplit(url if "://" in url else f"http://{url}")
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}".casefold()


class BackendError(AppError):
    """Kullanıcının düzeltebileceği bir açılış sorunu."""


class Backend:
    def __init__(self, settings: Settings, front: Front) -> None:
        self.settings = settings
        self.front = front
        self._server: LlamaServer | None = None
        self._local_model = ""

    async def open(self, provider_id: str, model: str = "", *, interactive: bool = True) -> Provider:
        if provider_id == "yerel":
            return await self._open_local(model or self.settings.local_model, interactive)
        if provider_id == "uyumlu":
            return await self._open_compatible(model)
        return await self._open_cloud(provider_id, model, interactive)

    async def list_models(self, provider_id: str) -> list[str]:
        """Seçilebilecek modeller. Hiçbir şey indirilmez; buluta anahtardan başka bir şey gitmez."""
        if provider_id == "yerel":
            return [model.id for model in setup.installed_models()]
        if provider_id == "uyumlu":
            saved = Settings.read()
            if not saved.compat_base_url:
                raise BackendError(t("Önce sunucunun adresini ve modelini kaydet."))
            probe: Provider = ChatCompletionsProvider.for_url(
                saved.compat_base_url, saved.models.get("uyumlu", ""), keys.get_key("uyumlu") or ""
            )
        else:
            probe = create_cloud_provider(provider_id, "", self._key(provider_id))
        try:
            return [model.id for model in await probe.list_models()]
        finally:
            await probe.close()

    async def close(self) -> None:
        if self._server:
            await self._server.stop()
            self._server = None

    # --- yerel ------------------------------------------------------------------------------

    async def _open_local(self, model: str, interactive: bool) -> Provider:
        if model and model not in LOCAL_MODELS:
            raise BackendError(
                t(
                    "{model} adında yerel model yok. Olanlar: {names}",
                    model=model,
                    names=", ".join(LOCAL_MODELS),
                )
            )
        if self._server is None or self._local_model != model:
            wanted = self.settings.model_copy(update={"local_model": model})
            server = await self._install(wanted, interactive)
            if not self.settings.local_model:
                # Yükleme yarıda kalırsa sonraki açılış, inmiş olan dururken başkasını indirmeyi önerirdi.
                self.settings.local_model = server.model_id
                self.settings.save()
            if self._server:
                await self._server.stop()  # ikisi birden ekran kartına sığmaz
            self.front.show(Notice(t("Model yükleniyor…")))
            try:
                await server.ensure_running()
            except BaseException:
                # Eski sunucu bizde kalır: sohbet onunla sürer, ilk istekte yeniden başlar.
                await server.stop()
                raise
            self._server = server
            self._local_model = server.model_id
        return ChatCompletionsProvider.for_engine(self._server)

    async def _install(self, settings: Settings, interactive: bool) -> LlamaServer:
        """Eksik dosyaları kullanıcıya sorup indirir. Çalışan sunucuya dokunmaz."""
        with self.front.progress() as report:
            plan = await setup.prepare(settings, report)
        if plan.downloads and plan.reason:
            self.front.show(Notice(plan.reason))
        if plan.downloads and not (interactive and await self.front.offer_download(plan)):
            raise BackendError(t("Yerel model kurulu değil."), t("Kurmak için `doti kur` çalıştır."))
        if not plan.is_ready:
            with self.front.progress() as report:
                await setup.install(plan, report)
        # Görüntü dosyası yaklaşık 1 GB bellek ister; ilk gerektiğinde yüklenir.
        return setup.create_server(
            plan.installation,
            settings,
            vision=False,
            on_notice=lambda text: self.front.show(Notice(text)),
        )

    # --- bulut ------------------------------------------------------------------------------

    async def _open_cloud(self, provider_id: str, model: str, interactive: bool) -> Provider:
        key = self._key(provider_id)
        service = CLOUD_SERVICES[provider_id]
        await self._warn_once(provider_id, service.name, interactive)
        # Model paneli diskteki seçimi gösterir; terminalde değişmiş olabilir.
        model = model or (self.settings.models | Settings.read().models).get(provider_id, "")
        if not model:
            probe = create_cloud_provider(provider_id, "", key)
            try:
                model = default_model(await probe.list_models()) or ""
            finally:
                await probe.close()
            if not model:
                raise BackendError(
                    t("{name} hesabında kullanılabilir sohbet modeli bulunamadı.", name=service.name)
                )
        return create_cloud_provider(provider_id, model, key)

    def _key(self, provider_id: str) -> str:
        service = CLOUD_SERVICES.get(provider_id)
        if service is None:
            raise BackendError(t("{provider_id} adında sağlayıcı yok.", provider_id=provider_id))
        key = keys.get_key(provider_id)
        if not key:
            raise BackendError(
                t(
                    "{name} için API anahtarı yok. Anahtar buradan alınır: {key_url}",
                    name=service.name,
                    key_url=service.key_url,
                ),
                t("\nEklemek için: `doti anahtar ekle {provider_id}`", provider_id=provider_id),
            )
        return key

    async def _open_compatible(self, model: str) -> Provider:
        # Adres başka bir pencerede değişmiş olabilir; ortak depodaki yeni anahtar eski adrese gitmesin.
        saved = Settings.read()
        url = saved.compat_base_url
        model = model or saved.models.get("uyumlu", "")
        if not url or not model:
            raise BackendError(
                t("Önce sunucunun adresini ve modelini kaydet."),
                t("`doti adres http://127.0.0.1:1234/v1 MODEL`"),
            )
        provider = ChatCompletionsProvider.for_url(url, model, keys.get_key("uyumlu") or "")
        if provider.is_cloud:
            await self._warn_once(f"uyumlu {server_of(url)}", server_of(url), True)
        return provider

    async def _warn_once(self, provider_id: str, name: str, interactive: bool) -> None:
        if provider_id in self.settings.cloud_accepted:
            return
        about = t(
            "{name} bir bulut servisi. Yazdıkların, ajanın okuduğu dosyalar ve komut "
            "çıktıları bu servise gönderilir; kullanım API hesabından ücretlendirilir.",
            name=name,
        )
        if not interactive:
            raise BackendError(
                t("{about}\nBulut kullanımı henüz onaylanmadı; onaylamak için sohbeti aç.", about=about)
            )
        if not await self.front.confirm(t("Bunu kabul ediyor musun?"), about):
            raise BackendError(t("Bulut kullanımı onaylanmadı."))
        self.settings.cloud_accepted.append(provider_id)
        self.settings.save()
