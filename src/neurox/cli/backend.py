"""Seçili sağlayıcıyı açar: yerel motoru kurar ve başlatır ya da bulut istemcisini oluşturur."""

from __future__ import annotations

from urllib.parse import urlsplit

from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn

from neurox.cli.view import View
from neurox.core.config import Settings
from neurox.core.events import Notice
from neurox.engine import setup
from neurox.engine.catalog import LOCAL_MODELS, format_size
from neurox.engine.download import Progress as FileProgress
from neurox.engine.server import LlamaServer
from neurox.providers import keys
from neurox.providers.base import Provider
from neurox.providers.cloud import CLOUD_SERVICES, create_cloud_provider, default_model
from neurox.providers.local import ChatCompletionsProvider


def server_of(url: str) -> str:
    """Onay ve anahtar bu sunucuya aittir: ``https://openrouter.ai``."""
    parts = urlsplit(url if "://" in url else f"http://{url}")
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}".casefold()


class BackendError(Exception):
    """Kullanıcının düzeltebileceği bir açılış sorunu."""


class Backend:
    def __init__(self, settings: Settings, view: View) -> None:
        self.settings = settings
        self.view = view
        self._server: LlamaServer | None = None
        self._local_model = ""

    async def open(self, provider_id: str, model: str = "", *, interactive: bool = True) -> Provider:
        if provider_id == "yerel":
            return await self._open_local(model or self.settings.local_model, interactive)
        if provider_id == "uyumlu":
            return await self._open_compatible(model)
        return await self._open_cloud(provider_id, model, interactive)

    async def close(self) -> None:
        if self._server:
            await self._server.stop()
            self._server = None

    # --- yerel ------------------------------------------------------------------------------

    async def _open_local(self, model: str, interactive: bool) -> Provider:
        if model not in LOCAL_MODELS:
            raise BackendError(f"{model} adında yerel model yok. Olanlar: {', '.join(LOCAL_MODELS)}")
        if self._server is None or self._local_model != model:
            wanted = self.settings.model_copy(update={"local_model": model})
            server = await self._install(wanted, interactive)
            if self._server:
                await self._server.stop()  # ikisi birden ekran kartına sığmaz
            self.view.show(Notice("Model yükleniyor…"))
            try:
                await server.ensure_running()
            except BaseException:
                # Eski sunucu bizde kalır: sohbet onunla sürer, ilk istekte yeniden başlar.
                await server.stop()
                raise
            self._server, self._local_model, self.settings.local_model = server, model, model
        return ChatCompletionsProvider.for_engine(self._server)

    async def _install(self, settings: Settings, interactive: bool) -> LlamaServer:
        """Eksik dosyaları kullanıcıya sorup indirir. Çalışan sunucuya dokunmaz."""
        with self._progress() as (_, report):
            plan = await setup.prepare(settings, report)
        if plan.downloads:
            names = "\n".join(f"  {d.file.name}  {format_size(d.remaining)}" for d in plan.downloads)
            self.view.console.print(f"İndirilmesi gerekenler:\n{names}", markup=False, highlight=False)
            question = f"Toplam {format_size(plan.remaining_bytes)} indirilsin mi?"
            if not interactive or not await self.view.confirm(question):
                raise BackendError("Yerel model kurulu değil. Kurmak için `neurox kur` çalıştır.")
        if not plan.is_ready:
            with self._progress() as (_, report):
                await setup.install(plan, report)
        # Görüntü dosyası yaklaşık 1 GB bellek ister; ekran araçları gelene kadar yüklenmiyor.
        return setup.create_server(
            plan.installation,
            settings,
            vision=False,
            on_notice=lambda text: self.view.show(Notice(text)),
        )

    def _progress(self) -> _ProgressBars:
        return _ProgressBars(self.view)

    # --- bulut ------------------------------------------------------------------------------

    async def _open_cloud(self, provider_id: str, model: str, interactive: bool) -> Provider:
        service = CLOUD_SERVICES.get(provider_id)
        if service is None:
            raise BackendError(f"{provider_id} adında sağlayıcı yok.")
        key = keys.get_key(provider_id)
        if not key:
            raise BackendError(
                f"{service.name} için API anahtarı yok. `neurox anahtar ekle {provider_id}` ile ekle.\n"
                f"Anahtar buradan alınır: {service.key_url}"
            )
        await self._warn_once(provider_id, service.name, interactive)
        model = model or self.settings.models.get(provider_id, "")
        if not model:
            probe = create_cloud_provider(provider_id, "", key)
            try:
                model = default_model(await probe.list_models()) or ""
            finally:
                await probe.close()
            if not model:
                raise BackendError(f"{service.name} hesabında kullanılabilir sohbet modeli bulunamadı.")
        return create_cloud_provider(provider_id, model, key)

    async def _open_compatible(self, model: str) -> Provider:
        # Adres başka bir pencerede değişmiş olabilir; ortak depodaki yeni anahtar eski adrese gitmesin.
        saved = Settings.load()
        url = saved.compat_base_url
        model = model or saved.models.get("uyumlu", "")
        if not url or not model:
            raise BackendError("Önce adresi ve modeli ayarla: `neurox adres http://127.0.0.1:1234/v1 MODEL`")
        provider = ChatCompletionsProvider.for_url(url, model, keys.get_key("uyumlu") or "")
        if provider.is_cloud:
            await self._warn_once(f"uyumlu {server_of(url)}", server_of(url), True)
        return provider

    async def _warn_once(self, provider_id: str, name: str, interactive: bool) -> None:
        if provider_id in self.settings.cloud_accepted:
            return
        self.view.show(
            Notice(
                f"{name} bir bulut servisi. Yazdıkların, ajanın okuduğu dosyalar ve komut çıktıları bu "
                "servise gönderilir; kullanım API hesabından ücretlendirilir.",
                "uyarı",
            )
        )
        if not interactive or not await self.view.confirm("Bunu kabul ediyor musun?"):
            raise BackendError("Bulut kullanımı onaylanmadı.")
        self.settings.cloud_accepted.append(provider_id)
        self.settings.save()


class _ProgressBars:
    """Dosya başına bir ilerleme çubuğu."""

    def __init__(self, view: View) -> None:
        self._bars = Progress(
            TextColumn("{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            console=view.console,
        )
        self._tasks: dict[tuple[str, str], int] = {}

    def __enter__(self):
        self._bars.start()
        return self._bars, self._report

    def __exit__(self, *_) -> None:
        self._bars.stop()

    def _report(self, progress: FileProgress) -> None:
        key = (progress.name, str(progress.phase))
        if key not in self._tasks:
            label = f"{progress.phase} {progress.name}"
            self._tasks[key] = self._bars.add_task(label, total=progress.total or None)
        self._bars.update(self._tasks[key], completed=progress.done)
