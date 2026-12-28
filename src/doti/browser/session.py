"""Doti'nin kendi tarayıcısı: yüklü Edge, ayrı profil, numaralı öğeler.

Playwright kendi iş parçacığındaki döngüde çalışır. Araçların ``describe`` adımı eşzamanlıdır ve başka bir
iş parçacığından sorar (``ask``), ``run`` adımı bekler (``do``). Sayfaya ait her şeye yalnızca o döngüde
dokunulur.

Hata metinlerine Playwright'ın mesajı konmaz: içinde sayfanın yazdığı parçalar bulunur.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Coroutine, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from doti.browser import listing
from doti.browser.gate import Gate, connect_public
from doti.browser.rules import (
    Details,
    as_switch,
    asks_for_card,
    asks_for_human,
    choose,
    fit,
    is_human_check,
    is_secret,
    refuse_value,
    shown_address,
)
from doti.browser.types import Connector, Item, Line
from doti.core.config import home_dir
from doti.core.language import later, t
from doti.core.links import site_of
from doti.desktop.rules import is_card, without_cards
from doti.desktop.types import Role
from doti.tools._job import Job
from doti.tools.base import AskAgain, ToolError

if TYPE_CHECKING:
    from playwright.async_api import (
        BrowserContext,
        Dialog,
        Download,
        Frame,
        JSHandle,
        Locator,
        Page,
        Request,
    )

SECTION_CHARS = 6_000
CHANGE_CHARS = 2_500
MAX_FILE_BYTES = 4 * 1024**3
_SPARE_BYTES = 1024**3  # diskte bu kadar yer kalmalı
_OPEN_SECONDS = 30.0
_LOAD_SECONDS = 15.0
_CLOSING_SECONDS = (1.0, 2.0, 3.0, 4.0)  # kapanan tarayıcının profilini bırakması için, denemeler arasında
_TOUCH_SECONDS = 5.0
_READ_SECONDS = 10.0
_QUIET_SECONDS = 0.5  # sayfa bu kadar süre değişmezse işini bitirmiştir
_SETTLE_SECONDS = 6.0
_SEND_SECONDS = 15.0  # basınca gönderilen isteğin (sipariş, form) yanıtı bu kadar beklenir
_SILENT_SECONDS = 30.0  # bundan uzun yanıtsız kalan istek artık beklenmez
# Yeni haber bekleyen istek uzun açık kalır, yanıtlanınca hemen yinelenir. Yavaş bir sipariş yinelenmez.
_POLL_SECONDS = 5.0
_RENEW_SECONDS = 0.5
_SWITCH_SECONDS = 2.0  # işareti ancak site yanıt verince değişen kutu için
_FILE_SECONDS = 20.0  # düğmeye basınca hazırlanan dosyanın başlaması için
_STALL_SECONDS = 60.0  # inen dosya bu kadar süre hiç büyümezse site veri göndermiyordur
_ALIVE_SECONDS = 2.0  # sekme bu sürede yanıt vermezse çökmüş ya da kilitlenmiştir
_ASK_SECONDS = 60.0
_STYLES = {Role.CHECK, Role.RADIO}
_FIELDS = {Role.EDIT, Role.COMBO, *_STYLES}
_TYPED = {"", "text", "textarea", "search", "tel", "url", "email", "number"}
_FEW_PLACES = 40  # örten pencere ararken sayfanın başından ve iki katı kadar da sonundan bakılan öğe
_FEW_ROWS = 12
_NO_DETAILS = Details()

# Playwright'ın kapattığı ama bizim istediğimiz korumalar ile geliştiriciye özel seçenekler
_KEEP_SAFE = [
    "--disable-popup-blocking",
    "--disable-prompt-on-repost",
    "--unsafely-disable-devtools-self-xss-warnings",
]
_ARGS = [
    # WebRTC, vekilden geçmeyen UDP ile yerel ağa ulaşabilirdi. ("--force-" ile başlayanı Edge tanımıyor.)
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--window-size=1280,900",
]
# PDF görüntüleyicinin içi okunamıyor, dosya olarak iner. Edge bu ayara her bilgisayarda uymuyor.
_PREFERENCES = {"plugins": {"always_open_pdf_externally": True}}

_A_FILE = later(
    "Bu adres sayfa değil, dosya. Kaydetmek için tarayici_indir(adres=…), yalnızca okumak için sayfa_oku "
    "kullan."
)
_NOT_OPEN = later("Açık sayfa yok. Önce tarayici_git ile bir adres aç.")
_CLOSED = later("Tarayıcı penceresi kapanmış. Gerekiyorsa tarayici_git ile yeniden aç.")
_GONE = later("{no} numaralı öğe artık yok ya da değişmiş, işlem yapılmadı. tarayici_oku ile yeniden bak.")
_NO_NUMBER = later("{no} numaralı öğe yok. Numaralar sayfanın listesinde yazar; tarayici_oku ile bak.")
_DISABLED = later(
    "{no} numaralı öğe soluk, şu anda kullanılamıyor. Önce doldurulması gereken bir alan olabilir."
)
_COVERED = later(
    "Öğenin üstünü başka bir şey örtüyor, basılamadı. Açık bir çerez ya da duyuru penceresi varsa önce onu "
    "kapat."
)
_MOVED = later(
    "{no} numaralı öğenin yanındaki yazı değişmiş, başka bir satıra geçmiş olabilir; işlem yapılmadı. "
    "tarayici_oku ile yeniden bak."
)
_FROZEN = later(
    "Sayfa yanıt vermiyor. Biraz sonra tarayici_oku ile bak; düzelmezse tarayici_git ile yeniden aç."
)
_CRASHED = later("Sayfa çöktü. tarayici_git ile yeniden aç.")
_UNANSWERED = later(
    "Site, gönderilen isteğe henüz yanıt vermedi. İş yapılmış olabilir, yineleme; önce tarayici_oku ile "
    "sonuca bak."
)
_SAME = later("Sayfada görünen bir değişiklik olmadı.")
_WAITING = later(
    "Sayfada henüz görünen bir değişiklik yok ama yüklenmesi sürüyor; biraz sonra tarayici_oku ile bak."
)
_NO_SITE = later("{no} numaralı öğenin hangi siteye ait olduğu anlaşılamadı, dokunulmadı.")
_NOT_FILLED = later("Doldurulmayan alanlar, bunları ayrıca hallet:")
_LOST = {  # basınca gidilen adresi site seçti, metinde adı geçmez
    "kural": later("Gidilen sayfayı kullanıcının izin kuralları yasaklıyor, açılmadı."),
    "yerel": later("Gidilen sayfa bu bilgisayarda ya da yerel ağda, açılmadı."),
    "": later("Gidilen sayfa açılamadı."),
}
_HUMAN = later(
    "Sayfa insan doğrulaması istiyor. Doti bunu yapmaz: kullanıcıdan tarayıcı penceresinde kendisinin "
    "yapmasını iste."
)

_DOCUMENT = "() => [String(performance.timeOrigin), document.title, document.baseURI, document.contentType]"
_ACTS = r"\breturn\b(?!\s+true)|preventDefault|fetch|XMLHttp|submit"
_ACTING_MARKS = r"^data-(turbo-)?(method|remote|confirm)$|^(data-)?hx-(post|put|patch|delete)$"
_INSPECT = """el => {
  const link = el.closest('a[href]'), form = el.form || el.closest('form');
  const said = n => (n.innerText || n.value || n.getAttribute('aria-label') || '').trim().slice(0, 80);
  const labels = [...(el.labels || [])].map(said);
  const own = [el.name, el.id, el.placeholder, el.getAttribute('aria-label'), ...labels];
  // Düğme formun dışında durup ona form="…" ile bağlanabilir.
  const buttons = [...el.getRootNode().querySelectorAll('button, input')]
    .filter(e => form && e.form === form);
  const submits = buttons.filter(e => e.type === 'submit' || e.type === 'image');
  const sends = submits.length ? submits : buttons.filter(e => e.type === 'button');
  const sender = submits.includes(el) ? el : submits[0];
  const address = text => { try { return new URL(text, el.ownerDocument.baseURI).href } catch { return '' } };
  return {
    tag: el.tagName.toLowerCase(), type: String(el.type || '').toLowerCase(),
    autocomplete: el.getAttribute('autocomplete') || '',
    names: own.filter(n => typeof n === 'string' && n).map(n => n.slice(0, 120)),
    href: link ? String(link.href) : '', downloads: !!link && link.hasAttribute('download'),
    acts: !!link && (/ACTS/.test(link.getAttribute('onclick') || '')
      || [...link.attributes].some(a => /MARKS/.test(a.name))),
    editable: el.isContentEditable, readonly: !!el.readOnly,
    written: el.isContentEditable ? el.innerText.slice(0, 5000) : '',
    buttons: sends.slice(0, 20).map(said),
    sends_to: form ? address(sender?.getAttribute('formaction') || form.getAttribute('action') || '') : '',
  };
}""".replace("ACTS", _ACTS).replace("MARKS", _ACTING_MARKS)
# Öğenin üstünü örten kutu; içinde düğme bulunmayan karartma ise açık pencerenin kendisi.
_COVER = """el => {
  const dialogs = 'dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true]';
  const page = el.ownerDocument, box = el.getBoundingClientRect();
  const there = page.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
  if (!there) return null;
  let cover = there.closest(dialogs);
  for (let up = there; !cover && up && up !== page.body; up = up.parentElement)
    if (up.parentElement === page.body || getComputedStyle(up).position === 'fixed') cover = up;
  if (cover && !cover.querySelector('button, a, input, [role=button]')) cover = page.querySelector(dialogs);
  return cover && !cover.contains(el) ? cover : null;
}"""
_INSIDE = "(el, cover) => cover.contains(el)"
# Zengin metin kutusu türünü yazmamışsa listede düz yazı gibi görünür, numara almazdı.
_NAME_EDITORS = """() => {
  for (const el of document.querySelectorAll('[contenteditable]:not([role])'))
    if (el.isContentEditable && !el.parentElement?.isContentEditable) el.setAttribute('role', 'textbox');
}"""
_CHOICES = "el => [...el.options].map(o => o.label.trim())"
_CONTENT = "el => el.isContentEditable ? el.innerText : (el.value ?? '')"
# Tarayıcının kendi uyarı balonu ("bu alanı doldurun") sayfanın listesinde görünmez. Basarken dolu olup
# şimdi boş olan alan sayılmaz: onu, formu gönderen sayfanın kendisi boşaltmıştır.
_WATCH = """el => {
  const found = [], before = new Map();
  const filled = field => ['checkbox', 'radio'].includes(field.type) ? field.checked : !!field.value;
  for (const field of el.form?.elements || [])
    if (field.getClientRects().length) before.set(field, filled(field));
  el.form?.addEventListener('invalid', ({target}) => {
    if (before.has(target) && (filled(target) || !before.get(target))) found.push(target);
  }, true);
  return found;
}"""
_INVALID = "(el, found) => found.includes(el) && !el.validity.valid ? el.validationMessage : ''"


@dataclass(frozen=True, slots=True)
class View:
    """Sekmenin okunduğu andaki hâli."""

    tab: int
    document: str  # aynı adres yeniden yüklense de değişir
    address: str
    title: str
    lines: list[Line]
    rows: list[str]
    pays: bool = False  # sayfada, çerçeveleri dahil, kart bilgisi istenen bir alan var
    is_pdf: bool = False  # Edge'in görüntüleyicisinde açılan dosya; içi okunamaz

    @property
    def site(self) -> str:
        return site_of(self.address.removeprefix("blob:"))


@dataclass(frozen=True, slots=True)
class Shown:
    """Modele numarasıyla gösterilen öğe."""

    number: int
    tab: int
    document: str
    item: Item


@dataclass(frozen=True, slots=True)
class Target:
    """Dokunulacak öğenin şu anki hâli."""

    shown: Shown
    details: Details
    view: View
    beside: str = ""  # hangi satırın ya da kartın öğesi

    @property
    def item(self) -> Item:
        return self.shown.item

    @property
    def site(self) -> str:
        """Çerçevedeki öğe, sayfanın değil çerçevenin sitesine aittir."""
        return site_of(self.details.at)


@dataclass(frozen=True, slots=True)
class Plan:
    """Hangi alana gerçekten ne yazılacağı."""

    fields: list[tuple[Target, str]]
    refused: list[str]  # doldurulamayacak alanlar ve nedenleri


@dataclass(frozen=True, slots=True)
class Outcome:
    text: str
    view: View | None = None
    links: tuple[str, ...] = ()  # metinde numarası geçen bağlantılar
    failed: bool = False


@dataclass(frozen=True, slots=True)
class Received:
    """İnmiş ama kullanıcının klasörüne henüz konmamış dosya."""

    path: Path
    name: str


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """Aynı belgeden okunanlar."""

    document: str
    title: str
    address: str
    base: str  # bağlantıların tamamlandığı adres; sayfa <base> ile değiştirebilir
    tree: list[Any]
    is_pdf: bool


@dataclass(slots=True, eq=False)
class _Tab:
    number: int
    page: Page
    waiting: dict[Request, float] = field(default_factory=dict)  # yanıtı beklenen istek → başladığı an
    earlier: set[Request] = field(default_factory=set)  # bunlardan, işlem başlamadan önce de bekleyenler
    is_pressed: bool = False  # bu belgede bir düğmeye basıldı ya da form dolduruldu
    sent: set[Request] = field(default_factory=set)  # basınca gönderilenler (sipariş, form)
    polled: set[str] = field(default_factory=set)  # sayfanın yeni haber için açık tuttuğu istekler
    held: dict[str, float] = field(default_factory=dict)  # uzun açık kalmış istek → yanıtlandığı an
    is_opening: bool = False  # yeni belge istendi; yalnızca adresini değiştiren sayfa istek göndermez
    source: _Tab | None = None  # bu sekme açılırken kullanılan
    dialog: Dialog | None = None
    failed: str = ""  # açılamayan son sayfa; yönlendirildiyse istenen adresten başkadır
    crashed: bool = False
    patience: dict[str, float] = field(default_factory=dict)  # belge → ağacı için verilen süre
    is_partial: bool = False  # son okumada bir çerçeve yanıt vermedi
    told_partial: str = ""  # bunun söylendiği belge

    @property
    def awaited(self) -> list[Request]:
        """Bu işlemin beklemesi gerekenler; çoktandır yanıtsız olan (susan bir reklam) sayılmaz."""
        kinds, oldest = ("document", "xhr", "fetch", "script"), time.monotonic() - _SILENT_SECONDS
        return [
            request
            for request, start in self.waiting.items()
            if request.resource_type in kinds and start > oldest and request not in self.earlier
        ]

    @property
    def is_sending(self) -> bool:
        return any(request in self.sent for request in self.awaited)

    @property
    def is_leaving(self) -> bool:
        return any(map(self.is_own_document, self.awaited))

    def is_own_document(self, request: Request) -> bool:
        return request.is_navigation_request() and request.frame is self.page.main_frame

    def on_request(self, request: Request) -> None:
        now, name = time.monotonic(), _name_of(request)
        self.waiting[request] = now
        if now - self.held.get(name, -math.inf) < _RENEW_SECONDS:
            self.polled.add(name)
        self.is_opening |= self.is_own_document(request)
        if self.is_pressed and request.method != "GET" and name not in self.polled:
            self.sent.add(request)

    def on_answer(self, request: Request) -> None:
        now = time.monotonic()
        if now - self.waiting.pop(request, math.inf) > _POLL_SECONDS:
            self.held[_name_of(request)] = now
        self.sent.discard(request)

    def on_failure(self, request: Request) -> None:
        self.on_answer(request)
        if self.is_own_document(request):
            self.failed, self.is_opening = request.url, False

    def on_navigation(self, frame: Frame) -> None:
        if frame is self.page.main_frame and self.is_opening:
            self.waiting.clear()
            self.sent.clear()
            self.polled.clear()
            self.held.clear()
            self.is_opening = self.is_pressed = False


class _Loop(asyncio.ProactorEventLoop):
    """Playwright sürücüsünü bizim konsoldan ayırır; yoksa Ctrl+C onu da öldürürdü."""

    def __init__(self, job: Job) -> None:
        super().__init__()
        self._job = job
        self._drivers: list[asyncio.SubprocessTransport] = []

    async def subprocess_exec(self, factory, *command, **options):  # type: ignore[override]
        options["creationflags"] = options.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        transport, protocol = await super().subprocess_exec(factory, *command, **options)
        self._job.add(transport.get_pid())  # Doti çökse bile sürücü ve Edge açık kalmaz
        self._drivers.append(transport)
        return transport, protocol

    @property
    def is_driverless(self) -> bool:
        """Son başlatılan sürücü ölmüş mü?"""
        return bool(self._drivers) and self._drivers[-1].get_returncode() is not None

    def close(self) -> None:
        """Playwright borularını açık bırakıyor; Python bunu çıkışta ekrana hata olarak döküyordu."""
        if not self.is_closed():
            for driver in self._drivers:
                driver.close()
            for _ in range(3):  # kapanma bildirimleri sıradaki dönüşlerde gelir
                self.run_until_complete(asyncio.sleep(0))
        super().close()


class Browser:
    """``connect`` testlerde sahte sitelere bağlanır; asıl hâli yalnızca internetteki adreslere."""

    def __init__(
        self, connect: Connector = connect_public, *, headless: bool = False, profile: Path | None = None
    ) -> None:
        self._connect, self._headless, self._profile = connect, headless, profile
        # İzin kuralları bu siteyi (ad ve kapı) yasaklamıyor mu?
        self.allows: Callable[[str, int], bool] = lambda _host, _port: True
        self.may_visit: Callable[[str, str], bool] = lambda _url, _source: True
        self._starting = threading.Lock()
        self._loop: _Loop | None = None
        self._thread: threading.Thread | None = None
        self._job: Job | None = None
        self._turn = asyncio.Lock()
        self._forget_pages()
        self._last_number = self._last_tab = 0
        self._driver: Any = None
        self._context: BrowserContext | None = None
        self._gate: Gate | None = None

    def _forget_pages(self) -> None:
        self._tabs: list[_Tab] = []
        self._current: _Tab | None = None
        self._numbers: dict[tuple, int] = {}
        self._secret: set[tuple] = set()  # "parolayı göster" alanı yazı alanına çevirir; gizli kalmalı
        self._secret_values: set[str] = set()  # sonraki sayfa ya da adres bunları yineleyebilir
        self._shown: dict[int, Shown] = {}
        self._views: dict[int, View] = {}  # sekme → modele en son gösterilen hâli
        self._notes: list[str] = []
        self._opening: dict[Request, float] = {}  # sekmesi henüz görünmeyen istek → başladığı an
        self._acting = False
        self._accepts: list[str] = []  # bu tıklamada Tamam denecek sorular
        self._accepted: list[str] = []  # Tamam denenler
        self._declined: list[str] = []  # İptal denenler
        self._asked: dict[int, tuple[str, ...]] = {}  # numara → basılınca sayfanın sordukları
        self._sites: dict[int, str] = {}  # numara → izin sorusunda söylenen site
        self._catching: asyncio.Queue[Download] | None = None
        self._expects: Callable[[_Tab], bool] = lambda _tab: False  # beklenen indirme bu sekmeden mi

    # --- iş parçacığı -----------------------------------------------------------------------

    def ask[T](self, work: Coroutine[Any, Any, T]) -> T:
        """Başka bir iş parçacığından eşzamanlı sorar."""
        return self._wait_for(work, _ASK_SECONDS)

    def _wait_for[T](self, work: Coroutine[Any, Any, T], seconds: float) -> T:
        future = self._submit(work)
        try:
            return future.result(seconds)
        except TimeoutError:
            future.cancel()
            raise ToolError(t("Sayfa yanıt vermiyor. Biraz sonra yeniden dene.")) from None

    async def do[T](self, work: Coroutine[Any, Any, T]) -> T:
        """İptal edilirse tarayıcıdaki iş de iptal edilir."""
        return await asyncio.wrap_future(self._submit(work))

    def _submit[T](self, work: Coroutine[Any, Any, T]) -> Future[T]:
        with self._starting:
            if self._loop is None:
                self._job = Job()
                self._loop = _Loop(self._job)
                self._loop.set_exception_handler(_ignore_dropped)
                self._thread = threading.Thread(target=self._loop.run_forever, name="tarayici", daemon=True)
                self._thread.start()
            return asyncio.run_coroutine_threadsafe(self._guarded(work), self._loop)

    async def _guarded[T](self, work: Coroutine[Any, Any, T]) -> T:
        from playwright.async_api import Error

        async with self._turn:
            try:
                return await work
            except Error as error:
                if self._context is None or not self._pages():
                    raise ToolError(t(_CLOSED)) from None
                raise ToolError(_explain(error.message)) from None
            finally:
                self._acting, self._accepts = False, []
                self._catching = None

    def close(self) -> None:
        """Edge'i ve iş parçacığını kapatır. Yeniden kullanılırsa baştan açılır."""
        with self._starting:
            loop, thread, job = self._loop, self._thread, self._job
            self._loop = self._thread = self._job = None
        if loop is None or thread is None or job is None:
            return
        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(self._stop(), loop).result(8)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        job.kill()
        self._forget_pages()
        self._turn = asyncio.Lock()
        self._context = self._driver = self._gate = None
        if not thread.is_alive():
            loop.close()

    def forget(self) -> None:
        """Yeni sohbet: sayfalar kapanır, girişler profilde kalır."""
        if self._context is not None:
            with contextlib.suppress(ToolError):
                self._wait_for(self._close_pages(), 5)

    async def _close_pages(self) -> None:
        if self._context is None:
            return
        pages = [page for page in self._context.pages if not _is_own_page(page)]
        self._forget_pages()
        self._last_number = self._last_tab = (
            0  # yalnızca burada: sohbet sürerken eski numara başka öğe olmasın
        )
        self._add_tab(await self._context.new_page())  # son sekme kapanınca Edge de kapanırdı
        for page in pages:
            await page.close()

    # --- açma -------------------------------------------------------------------------------

    async def _start(self) -> BrowserContext:
        from playwright.async_api import async_playwright

        folder = self._profile or home_dir() / "tarayici"
        self._inbox = folder / "inen"
        if self._gate is None:
            self._gate = Gate(self._connect)
            self._gate.allows = lambda host, port: self.allows(host, port)
            self._proxy = await self._gate.start()
        if self._driver is None:
            self._driver = await async_playwright().start()
        context = await self._launch(folder)
        for seconds in _CLOSING_SECONDS:  # az önce kapanan tarayıcı profili hemen bırakmayabilir
            if context is None:
                await asyncio.sleep(seconds)
                context = await self._launch(folder)
        if context is None and not (folder / "profil" / "lockfile").exists():
            with contextlib.suppress(ToolError):  # profil boşta: açılmayan, Edge'in kendisidir
                context = await self._launch(folder, ("chrome",), "profil-chrome")
        if context is None:
            raise ToolError(
                t(
                    "Tarayıcı açılamadı. Başka bir Doti penceresi aynı tarayıcıyı kullanıyor ya da Edge "
                    "bozuk veya engelli olabilir; kullanıcıya ikisini de söyle."
                )
            )
        self._context = context  # hemen: bundan sonra durdurulursa Edge sahipsiz kalmasın
        context.set_default_timeout(_TOUCH_SECONDS * 1000)
        context.on("page", self._add_tab)
        context.on("request", self._on_tab_request)
        context.on("requestfailed", lambda request: self._opening.pop(request, None))
        context.on("close", lambda _: self._lost(context))
        for page in context.pages:
            self._add_tab(page)
        await asyncio.to_thread(_empty, self._inbox)
        return context

    async def _launch(
        self, folder: Path, channels: Sequence[str] = ("msedge", "chrome"), profile: str = "profil"
    ) -> BrowserContext | None:
        """Edge kuruluysa o, değilse Chrome. ``None``: açılmadı, profil büyük ihtimalle başkasında.

        Edge kurulu ama açılmıyorsa Chrome aynı profille denenmez: siteler oturumları unutabilir.
        """
        from playwright.async_api import Error

        await asyncio.to_thread(_prepare_profile, folder / profile)
        for channel in channels:
            try:
                return await self._driver.chromium.launch_persistent_context(
                    folder / profile,
                    channel=channel,
                    headless=self._headless,
                    chromium_sandbox=True,
                    no_viewport=True,
                    proxy={"server": self._proxy, "bypass": "<-loopback>"},  # 127.0.0.1 de vekilden geçsin
                    args=_ARGS,
                    ignore_default_args=_KEEP_SAFE,
                    downloads_path=self._inbox,
                )
            except Error as error:
                if "is not found" not in error.message:
                    return None
        raise ToolError(t("Edge ya da Chrome bulunamadı; tarayıcı araçları ikisinden birini ister."))

    async def _ready(self) -> BrowserContext:
        if self._is_driverless:
            self._context = self._driver = None
            self._forget_pages()
        return self._context or await self._start()

    @property
    def _is_driverless(self) -> bool:
        return self._loop is not None and self._loop.is_driverless

    def _lost(self, context: BrowserContext) -> None:
        if self._context is context:
            self._context = None
            self._forget_pages()

    async def _stop(self) -> None:
        if self._context:
            await self._context.close()
        if self._driver:
            await self._driver.stop()
        if self._gate:
            await self._gate.close()

    def _add_tab(self, page: Page) -> None:
        if any(tab.page is page for tab in self._tabs):
            return
        self._last_tab += 1
        tab = _Tab(self._last_tab, page, source=self._current)
        self._tabs.append(tab)
        page.on("dialog", lambda dialog: self._on_dialog(tab, dialog))
        page.on("download", lambda download: self._on_download(tab, download))
        page.on("crash", lambda _: setattr(tab, "crashed", True))
        page.on("request", tab.on_request)
        page.on("requestfinished", tab.on_answer)
        page.on("requestfailed", tab.on_failure)
        page.on("framenavigated", tab.on_navigation)

    def _on_tab_request(self, request: Request) -> None:
        """Yeni sekme, ancak sitesi yanıt verince görünür; o zamana dek yalnızca isteği bellidir."""
        if request.is_navigation_request() and _is_tabless(request):
            self._opening[request] = time.monotonic()

    def _pages(self) -> list[_Tab]:
        return [tab for tab in self._tabs if not tab.page.is_closed() and not _is_own_page(tab.page)]

    def _tab(self, number: int = 0) -> _Tab:
        """Verilen sekme; 0 ise en son kullanılan, o kapandıysa onu açan."""
        tabs = self._pages()
        if number:
            if found := next((tab for tab in tabs if tab.number == number), None):
                return found
            if number in self._shown:  # sayfanın kendi içindeki "Künye", "Yorumlar" sekmeleri
                raise ToolError(
                    t(
                        "{number} sayfadaki bir öğe, tarayıcı sekmesi değil: tarayici_tikla(no={number})",
                        number=number,
                    )
                )
            raise ToolError(t("{number} numaralı sekme yok. Açık sekmeler: tarayici_sekme()", number=number))
        if not tabs or self._context is None:
            raise ToolError(t(_NOT_OPEN))
        tab = self._current
        while tab and tab not in tabs:
            tab = tab.source
        return tab or tabs[-1]

    def _note(self, text: str) -> None:
        if text not in self._notes:
            self._notes.append(text)

    # --- sayfanın kendiliğinden yaptıkları --------------------------------------------------

    async def _on_dialog(self, tab: _Tab, dialog: Dialog) -> None:
        """İş sürerken çıkan soru yanıtlanır; öteki zamanlarda pencereyi kullanan kişiye bırakılır."""
        if not self._acting:
            tab.dialog = dialog
            return
        await self._answer(dialog)

    async def _answer(self, dialog: Dialog) -> None:
        from playwright.async_api import Error

        text, asked = self._masked(listing.harmless(dialog.message)), " ".join(dialog.message.split())
        with contextlib.suppress(Error):  # kullanıcı bizden önce yanıtlamış olabilir
            if dialog.type == "confirm" and asked in self._accepts:  # başka bir soru onaylanmış değildir
                self._accepts.remove(asked)
                self._accepted.append(asked)
                await dialog.accept()
                if self._catching is None:  # indirmede soruyu aracın kendi cevabı anlatır
                    self._note(t("Sayfa «{text}» diye sordu, Tamam denildi.", text=text))
            elif dialog.type in ("confirm", "prompt"):
                await dialog.dismiss()
                if dialog.type == "confirm":
                    self._declined.append(asked)
                if self._catching is None:
                    self._note(t("Sayfa «{text}» diye sordu, İptal denildi; o iş yapılmadı.", text=text))
            else:
                await dialog.accept()
                if dialog.type == "alert":
                    self._note(t("Sayfa uyarı gösterdi: «{text}»", text=text))

    async def _on_download(self, tab: _Tab, download: Download) -> None:
        if self._catching is not None and self._expects(tab):
            self._catching.put_nowait(download)
            return
        await download.cancel()
        self._note(t("Sayfa dosya indirmek istedi, kaydedilmedi. Dosya gerekiyorsa tarayici_indir kullan."))

    async def _begin(self, tab: _Tab) -> None:
        self._acting, self._current = True, tab
        self._accepted, self._declined = [], []
        tab.earlier = set(tab.waiting)
        self._opening.clear()
        if tab.dialog:
            dialog, tab.dialog = tab.dialog, None
            await self._answer(dialog)

    # --- okuma ------------------------------------------------------------------------------

    async def _read(self, tab: _Tab) -> View:
        from playwright.async_api import Error

        for tries in range(4):
            await self._name_editors(tab)
            seen = await self._snapshot(tab)
            lines = listing.read_tree(seen.tree, seen.base)
            fields = [item for item in listing.items_in(lines) if item.role in (Role.EDIT, Role.COMBO)]
            try:
                found = await asyncio.gather(*(self._inspect(self._locator(tab.page, f.ref)) for f in fields))
                break
            except Error:  # okurken başka sayfaya geçti ya da bir alan kayboldu
                if tab.page.is_closed() or tries == 3:
                    raise
        lines = listing.with_values(
            lines, {f.ref: d.written for f, d in zip(fields, found, strict=True) if d.written}
        )
        self._secret |= {
            _key(tab, seen.document, field)
            for field, details in zip(fields, found, strict=True)
            if is_secret(details, field.name) or is_card(field.value or details.written)
        }
        pays = any(asks_for_card(d, f.name) for f, d in zip(fields, found, strict=True))
        # Playwright'ın ağacında parolanın kendisi de yazar.
        secrets = {field.ref for field in fields if _key(tab, seen.document, field) in self._secret}
        self._secret_values |= listing.secret_values(lines, secrets)
        lines = listing.with_secrets(lines, secrets, self._secret_values)
        numbers = {}
        for item in listing.items_in(lines):
            key = _key(tab, seen.document, item)
            if key not in self._numbers:
                self._last_number += 1
                self._numbers[key] = self._last_number
            number = self._numbers[key]
            self._shown[number] = Shown(number, tab.number, seen.document, item)
            numbers[item.ref] = number
        rows = [listing.write(line, numbers) for line in lines]
        title = self._masked(listing.harmless(seen.title, 150))
        return View(tab.number, seen.document, seen.address, title, lines, rows, pays, seen.is_pdf)

    async def _name_editors(self, tab: _Tab) -> None:
        from playwright.async_api import Error

        async def name(frame: Frame) -> None:
            with contextlib.suppress(Error, TimeoutError):  # yanıt vermeyen reklam çerçevesi beklenmez
                await asyncio.wait_for(frame.evaluate(_NAME_EDITORS), 0.5)

        await asyncio.gather(*map(name, tab.page.frames))

    async def _snapshot(self, tab: _Tab) -> _Snapshot:
        from playwright.async_api import Error

        page = tab.page
        for tries in range(4):
            if tab.crashed:
                raise ToolError(t(_CRASHED))
            if self._is_driverless:
                raise ToolError(t(_CLOSED))
            address = page.url
            if address.startswith("chrome-error:"):
                why = t(_LOST[self._gate_refused(tab, address)[1]])
                raise ToolError(t('{why} Önceki sayfa: tarayici_git(adres="geri")', why=why))
            if address.partition(":")[0] not in ("http", "https", "about", "blob"):
                raise ToolError(t("Bu sekmede internet sayfası yok; Doti yalnızca web sayfalarını okur."))
            try:
                document, title, base, kind = await asyncio.wait_for(page.evaluate(_DOCUMENT), _READ_SECONDS)
                tree = await self._tree(tab, document)
                after, *_ = await asyncio.wait_for(page.evaluate(_DOCUMENT), _READ_SECONDS)
                if after == document and page.url == address:
                    return _Snapshot(document, title, address, base, tree, kind == "application/pdf")
            except TimeoutError:
                raise ToolError(t(_FROZEN)) from None
            except Error as error:
                if "Timeout" in error.message:
                    raise ToolError(t(_FROZEN)) from None
                if page.is_closed() or tries == 3:
                    raise
                await self._loaded(tab)
        raise ToolError(t("Sayfa sürekli değişiyor, okunamadı. Biraz sonra tarayici_oku ile bak."))

    @staticmethod
    async def _tree(tab: _Tab, document: str) -> list[Any]:
        """Erişilebilirlik ağacı.

        Yanıt vermeyen bir çerçeve varsa Playwright verilen sürenin tamamını bekleyip kalanını döndürür; o
        belgede sonraki okumalar kısa tutulur. Süre sayfanın kendisine yetmezse eksik ağaç değil hata gelir.
        """
        from playwright.async_api import Error

        limit = tab.patience.get(document, 2.0)
        while True:
            started = time.monotonic()
            try:
                tree = await tab.page.aria_snapshot_json(mode="ai", timeout=limit * 1000)
            except Error as error:
                if "Timeout" not in error.message or limit >= _READ_SECONDS:
                    raise
                limit = 2.0 if limit < 2 else _READ_SECONDS
                tab.patience = {document: limit}
                continue
            tab.is_partial = time.monotonic() - started >= limit
            if tab.is_partial and document not in tab.patience:
                tab.patience = {document: 0.5}
            return tree

    @staticmethod
    def _locator(page: Page, ref: str) -> Locator:
        return page.locator(f"aria-ref={ref}")

    @staticmethod
    async def _inspect(locator: Locator) -> Details:
        """Betik sayfanın kendi ortamında çalışır; sayfa dönen değerlerin türünü bile değiştirebilir."""
        found = await locator.evaluate(_INSPECT, timeout=2000)
        values = {}
        for name, value in found.items() if isinstance(found, dict) else ():
            kind = type(getattr(_NO_DETAILS, name, None))
            if kind is tuple:
                values[name] = tuple(map(str, value)) if isinstance(value, list) else ()
            elif kind in (str, bool):
                values[name] = kind(value)
        return Details(**values)

    @staticmethod
    async def _place_of(locator: Locator) -> str:
        """Öğenin bulunduğu belgenin adresi. Sayfaya sorulmaz: başka bir site olduğunu söyleyebilirdi.

        Kendi adresi olmayan çerçeve (srcdoc, about:blank) onu açan belgeye aittir.
        """
        element = await locator.element_handle(timeout=2000)
        frame = await element.owner_frame()
        while frame and not frame.url.removeprefix("blob:").startswith("http"):
            frame = frame.parent_frame
        return frame.url.removeprefix("blob:") if frame else ""

    async def _loaded(self, tab: _Tab) -> None:
        """Belge okunabilecek kadar yüklenene dek bekler.

        Playwright'ın kendi beklemesi olmaz: açılırken dosya indiren sayfada hiç bitmiyor.
        """
        from playwright.async_api import Error

        end = time.monotonic() + _LOAD_SECONDS
        while time.monotonic() < end and not (tab.page.is_closed() or tab.crashed or self._is_driverless):
            with contextlib.suppress(Error, TimeoutError):
                if await asyncio.wait_for(tab.page.evaluate("document.readyState"), 2) != "loading":
                    return
            await asyncio.sleep(0.1)

    async def _settled(self, tab: _Tab) -> View:
        """İşlemin sonucu görünene kadar bekler: sayfa yüklenmiş, istekler bitmiş, içerik durmuş."""
        started = time.monotonic()
        await asyncio.sleep(0.1)
        await self._loaded(tab)
        last, since = await self._snapshot(tab), time.monotonic()
        while time.monotonic() - started < (
            _SEND_SECONDS if tab.is_sending or tab.is_leaving else _SETTLE_SECONDS
        ):
            if not tab.awaited and time.monotonic() - since >= _QUIET_SECONDS:
                break
            await asyncio.sleep(0.15)
            now = await self._snapshot(tab)
            if now != last:
                last, since = now, time.monotonic()
        if tab.is_sending:
            self._note(t(_UNANSWERED))
        elif tab.is_leaving:
            self._note(t("Yeni sayfa henüz gelmedi. Yeniden basma; biraz sonra tarayici_oku ile bak."))
        view = await self._read(tab)
        if tab.is_partial and tab.told_partial != view.document:
            tab.told_partial = view.document
            self._note(
                t(
                    "Sayfanın içindeki bir bölüm henüz yüklenmedi. Aradığın aşağıda yoksa biraz "
                    "sonra tarayici_oku ile yeniden bak."
                )
            )
        return view

    def _tell(self, view: View, done: str = "", find: str = "", section: int = 0) -> Outcome:
        """Modele giden metin. ``done`` doluysa ve sayfa aynıysa yalnızca değişenler yazılır."""
        notes, self._notes = self._notes, []
        if asks_for_human(view.rows):
            notes.append(t(_HUMAN))
        before, self._views[view.tab] = self._views.get(view.tab), view
        same = before and before.document == view.document and before.address == view.address
        if done and before and same:
            changes = listing.changes(before.rows, view.rows, CHANGE_CHARS)
            if changes == "" and not notes:
                return Outcome(f"{done} {t(_WAITING) if self._is_waiting(view) else t(_SAME)}", view)
            if changes is not None:
                body = t("Değişenler:\n{changes}", changes=changes) if changes else t("Sayfanın kalanı aynı.")
                return self._outcome("\n".join([done, *notes, body]), view)
        head = [done] if done else []
        head += [
            t("Sayfa: «{title}»", title=view.title or t("başlıksız")),
            t("Adres: {address}", address=self.shown(view.address)),
            *notes,
            "",
        ]
        parts = listing.sections(view.rows, SECTION_CHARS)
        if done and before and same and len(parts) > 1:
            section = listing.busiest_section(before.rows, view.rows, SECTION_CHARS)
            head.insert(1, t("Sayfa çok değişti, değişenlerin çoğu şu bölümde: {section}", section=section))
        if view.is_pdf:
            body = self._about_pdf(view)
        elif find:
            body = listing.find(view.rows, find, SECTION_CHARS)
            if not body:
                missing = t("«{find}» bu sayfada geçmiyor. Sayfanın başı:", find=find)
                body = "\n".join([missing, *parts[:1]])
        elif not parts:
            body = t(
                "(Sayfada yazı ya da öğe görünmüyor; yükleniyor olabilir, tarayici_oku ile yeniden bak.)"
            )
        else:
            section = min(max(section, 1), len(parts))
            body = parts[section - 1]
        if not find and len(parts) > 1:
            more = t(" Devamı: tarayici_oku(bolum={next}).", next=section + 1) if section < len(parts) else ""
            body += t(
                '\n\n(Bölüm {section}/{count}.{more} Belirli bir şey için: tarayici_oku(ara="…"))',
                section=section,
                count=len(parts),
                more=more,
            )
        return self._outcome("\n".join(head) + body, view)

    def _is_waiting(self, view: View) -> bool:
        return any(tab.number == view.tab and tab.awaited for tab in self._tabs)

    def _outcome(self, text: str, view: View) -> Outcome:
        numbers = map(int, re.findall(r"\[(\d+): ", text))
        links = (self._shown[n].item.url for n in numbers if n in self._shown)
        return Outcome(text, view, tuple(dict.fromkeys(filter(None, links))))

    # --- dışarıya açık işler ----------------------------------------------------------------

    async def current(self) -> View:
        """Sekmenin adı ve adresi; içeriği okunmaz."""
        tab = self._tab()
        if (
            tab.page.url == "about:blank" and tab.number not in self._views
        ):  # pencereyi sayfa doldurmuş olabilir
            raise ToolError(t(_NOT_OPEN))
        return View(tab.number, "", tab.page.url, "", [], [])

    async def go(self, address: str, or_http: bool = False) -> Outcome:
        """``or_http``: adres ``https`` ile açılamazsa ``http`` denenir."""
        context = await self._ready()
        if not self._pages():
            self._add_tab(await context.new_page())
        tab = await self._living_tab(context)
        await self._begin(tab)
        try:
            status = await self._open(tab, address)
        except ToolError:
            if not or_http or self._gate_refused(tab, address)[1]:
                raise
            address = address.replace("https:", "http:", 1)
            status = await self._open(tab, address)
        view = await self._settled(tab)
        await self._check_place(tab, address)
        if view.is_pdf:
            raise ToolError(self._about_pdf(view))
        if status >= 400:
            self._note(t("Site hata sayfası gösterdi (HTTP {status}).", status=status))
        return self._tell(view)

    async def _living_tab(self, context: BrowserContext) -> _Tab:
        """Kullanılan sekme; çöktüyse ya da kilitlendiyse yenisi. Yoksa hiçbir adres açılmazdı."""
        from playwright.async_api import Error

        tab = self._tab()
        if tab.dialog:
            await self._begin(tab)
        with contextlib.suppress(Error, TimeoutError):
            if not tab.crashed:
                await asyncio.wait_for(tab.page.evaluate("1"), _ALIVE_SECONDS)
                return tab
        self._add_tab(await context.new_page())
        self._current = self._tabs[-1]
        with contextlib.suppress(Error, TimeoutError):
            await asyncio.wait_for(tab.page.close(), _ALIVE_SECONDS)
        self._tabs.remove(tab)
        self._note(t("Önceki sekme yanıt vermediği için kapatıldı."))
        return self._current

    async def back(self) -> Outcome:
        tab = self._tab()
        await self._begin(tab)
        before = tab.page.url
        await tab.page.go_back(wait_until="domcontentloaded", timeout=_OPEN_SECONDS * 1000)
        if tab.page.url in (before, "about:blank"):
            others = (
                t(" Önceki sayfa başka sekmede olabilir: tarayici_sekme()") if len(self._pages()) > 1 else ""
            )
            raise ToolError(t("Geri dönülecek sayfa yok.{others}", others=others))
        return self._tell(await self._settled(tab))

    async def _open(self, tab: _Tab, address: str, referer: str | None = None) -> int:
        """Sayfayı açar, HTTP durumunu döndürür. Yüklenmesinin bitmesi beklenmez."""
        from playwright.async_api import Error

        assert self._gate
        self._gate.refused.clear()
        tab.failed = ""
        limit = _OPEN_SECONDS * 1000
        for tries in range(3):
            try:
                response = await tab.page.goto(address, wait_until="commit", timeout=limit, referer=referer)
                return response.status if response else 0
            except Error as error:
                # Bir önceki açılamayan sayfanın hata ekranı ya da kendi yönlendirmesi araya girebiliyor.
                if "interrupted by another navigation" not in error.message or tries == 2:
                    raise ToolError(self._why_not(error.message, tab, address)) from None
            await asyncio.sleep(0.3)
        raise AssertionError

    def _gate_refused(self, tab: _Tab, address: str) -> tuple[str, str]:
        """(açılamayan sunucu, ağ geçidi reddettiyse nedeni)"""
        assert self._gate
        host = urlsplit(tab.failed or address).hostname or ""
        return host, self._gate.refused.get(host, "")

    def _about_pdf(self, view: View) -> str:
        """Edge'in görüntüleyicisinde açılan dosya. Adresi iş görmeyecekse (blob, gizli anahtar) önerilmez."""
        how = t("Kaydetmek için tarayici_indir(adres=…), yalnızca okumak için sayfa_oku kullan.")
        if not view.address.startswith("http") or self.shown(view.address) != view.address:
            how = t(
                "Bu adresle indirilemez. Önceki sayfadaki bir bağlantıysa numarasıyla indir: "
                "tarayici_indir(no=…); düğmeyse kullanıcı pencereden kaydedebilir."
            )
        back = t('Önceki sayfa: tarayici_git(adres="geri"), PDF yeni sekmedeyse tarayici_sekme()')
        return t("Bu bir PDF; sekmede açıldı ama içi okunamaz. {how} {back}", how=how, back=back)

    def _why_not(self, message: str, tab: _Tab, address: str) -> str:
        if "Download is starting" in message:
            return t(_A_FILE)
        host, why = self._gate_refused(tab, address)
        if host != (urlsplit(address).hostname or ""):  # gittiği yerin adını site yazdı
            host = t("{host} başka bir siteye yönlendirdi, orası", host=urlsplit(address).hostname)
        if why == "yerel":
            return t(
                "{host} bu bilgisayarda ya da yerel ağda; tarayıcı yalnızca internetteki sayfaları açar.",
                host=host,
            )
        if why == "kural":
            return t("{host}: kullanıcının izin kuralları bu siteyi yasaklıyor.", host=host)
        return f"{host}: {_explain(message)}"

    async def _check_place(self, tab: _Tab, source: str) -> None:
        """Yönlendirme ya da tıklama, izin kurallarının yasakladığı bir sayfaya götürmüş olabilir."""
        address = tab.page.url
        if address.startswith("http") and not self.may_visit(address, source):
            await tab.page.goto("about:blank")
            raise ToolError(
                t("Site, izin kurallarının yasakladığı bir sayfaya yönlendirdi; sayfa kapatıldı.")
            )

    async def look(self, find: str = "", section: int = 0) -> Outcome:
        tab = self._tab()
        await self._begin(tab)
        tab.earlier = set()  # önceki işlemin geciken sonucu da beklenir
        address = tab.page.url
        view = await self._settled(tab)
        await self._check_place(tab, address)
        if section > 1 and section >= len(listing.sections(view.rows, SECTION_CHARS)):
            # Aşağı indikçe yüklenen sayfada son bölümden sonrası da olabilir.
            await tab.page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            view = await self._settled(tab)
        return self._tell(view, find=find, section=section)

    async def target(self, number: int, views: dict[int, View] | None = None) -> Target:
        """Numaranın gösterdiği öğenin şu anki hâli; modele gösterilenden başka bir şeyse hata.

        ``views`` verilirse sekme bir kez okunur, sonraki numaralar aynı okumadan bakar.
        """
        views = {} if views is None else views
        shown = self._shown.get(number)
        if shown is None:
            raise ToolError(t(_NO_NUMBER, no=number))
        tab = next((tab for tab in self._pages() if tab.number == shown.tab), None)
        if tab is None:
            raise ToolError(
                t("{number} numaralı öğenin sekmesi kapanmış. tarayici_oku ile bak.", number=number)
            )
        if tab.dialog:
            await self._begin(tab)
        view = views.get(tab.number) or await self._read(tab)
        views[tab.number] = view
        there = {_key(tab, view.document, item) for item in listing.items_in(view.lines)}
        shown = self._shown[number]
        if _key(tab, shown.document, shown.item) not in there:
            raise ToolError(t(_GONE, no=number))
        near = listing.beside(view.lines, shown.item.ref)
        if self._has_moved(view, shown.item, near):
            raise ToolError(t(_MOVED, no=number))
        if not shown.item.enabled:
            raise ToolError(t(_DISABLED, no=number))
        locator = self._locator(tab.page, shown.item.ref)
        details, place = await asyncio.gather(self._inspect(locator), self._place_of(locator))
        if not site_of(place):
            raise ToolError(t(_NO_SITE, no=number))
        if self._sites.setdefault(number, site_of(place)) != site_of(place):
            del self._sites[number]  # çerçeve, izin sorusundan sonra başka bir siteye geçmiş
            raise ToolError(t(_GONE, no=number))
        details = replace(
            details,
            at=place,
            pays=view.pays,
            secret=_key(tab, view.document, shown.item) in self._secret,
        )
        if is_human_check(details, shown.item.name):
            raise ToolError(t(_HUMAN))
        return Target(shown, details, view, near)

    def _has_moved(self, view: View, item: Item, near: str) -> bool:
        """Kendiliğinden kayan listede satırın düğmesi yerinde kalıp yalnızca yazısı değişebilir.

        Sayfada tek olan düğme karışmaz; yanındaki dönen reklam yazısı yüzünden geri çevrilmez.
        """
        before = self._views.get(view.tab)
        if before is None or before.document != view.document:
            return False
        was = listing.beside(before.lines, item.ref)
        if was == near:
            return False
        # Tek satırlı listeye yeni satır gelince düğme ona geçer; ikizi ancak şimdiki listede görünür.
        others = [*_beside_twins(before.lines, item), *_beside_twins(view.lines, item)]
        if not others or _worded(was) != _worded(near):
            return bool(others)
        # Yalnızca rakam değişti: sayaç olabilir. Satırları ayıran da rakamsa (Sipariş 1002) başka satırdır.
        return any(_worded(text) == _worded(was) for text in others)

    def _masked(self, text: str) -> str:
        return without_cards(listing.without(self._secret_values, text))

    def shown(self, address: str) -> str:
        return shown_address(address, self._secret_values)

    def questions_of(self, number: int) -> tuple[str, ...]:
        """Bu öğeye en son basılınca sayfanın sorduğu "emin misin" soruları."""
        return self._asked.get(number, ())

    async def press(self, number: int, accept: bool = False) -> Outcome:
        target = await self.target(number)
        tab, newest = self._tab(target.shown.tab), self._last_tab
        await self._begin(tab)
        tab.is_pressed = True
        self._remember(target.view)
        self._accepts = list(self.questions_of(number)) if accept else []
        complaints = await self._watch_form(tab, target)
        try:
            await self._click(tab, target.item)
        except ToolError as error:
            if str(error) == t(_COVERED) and (rows := await self._cover_of(tab, target)):
                text = "\n".join([t(_COVERED), t("Örten pencerede:"), *rows])
                return replace(self._outcome(text, target.view), failed=True)
            raise
        view = await self._after(tab, newest, t("Basıldı: {number}", number=number))
        await self._note_invalid(tab, view, target, complaints)
        if self._declined:
            # İkinci bir soru çıktıysa sonraki denemede ikisi birden onaylanır.
            self._asked[number] = (*self._accepted, *self._declined)
            self._note(t("Kullanıcı bunu istiyorsa: tarayici_tikla(no={number}, onay=true)", number=number))
        else:
            self._asked.pop(number, None)
        await self._check_place(self._tab(view.tab), target.view.address)
        moved = ""
        if view.tab != tab.number:
            is_new = view.tab > newest
            moved = t(" Yeni sekme açıldı.") if is_new else t(" Pencere kapandı, önceki sekmeye dönüldü.")
        return self._tell(view, t("Basıldı: {number}.{moved}", number=number, moved=moved))

    async def _cover_of(self, tab: _Tab, target: Target) -> list[str]:
        """Öğeyi örten pencerenin satırları: uzun sayfada çerez penceresi en son bölümde kalabiliyor."""
        from playwright.async_api import Error

        view = target.view
        places = [(line, item) for line, row in enumerate(view.lines) for item in listing.items_in([row])]
        places = places[:_FEW_PLACES] + places[_FEW_PLACES:][-2 * _FEW_PLACES :]

        async def covers(item: Item) -> bool:
            with contextlib.suppress(Error):  # öğe başka çerçevede ya da artık yok
                return await self._locator(tab.page, item.ref).evaluate(_INSIDE, cover, timeout=500) is True
            return False

        with contextlib.suppress(Error):
            cover = await self._locator(tab.page, target.item.ref).evaluate_handle(_COVER, timeout=500)
            if cover.as_element() is None:
                return []
            inside = await asyncio.gather(*(covers(item) for _, item in places))
            lines = dict.fromkeys(line for (line, _), is_in in zip(places, inside, strict=True) if is_in)
            return [view.rows[line] for line in lines][:_FEW_ROWS]
        return []

    async def _watch_form(self, tab: _Tab, target: Target) -> JSHandle | None:
        """Tarayıcının bundan sonra geçersiz bulduğu alanlar bu listeye düşer."""
        from playwright.async_api import Error

        with contextlib.suppress(Error):
            return await self._locator(tab.page, target.item.ref).evaluate_handle(_WATCH, timeout=1000)
        return None

    async def _note_invalid(
        self, tab: _Tab, view: View, pressed: Target, complaints: JSHandle | None
    ) -> None:
        """Tarayıcı formu eksik alan yüzünden göndermediyse hangi alan olduğu yazılır."""
        from playwright.async_api import Error

        if complaints is None or view.tab != tab.number or view.document != pressed.view.document:
            return
        problems = []
        with contextlib.suppress(Error, TimeoutError):
            if not await asyncio.wait_for(complaints.evaluate("found => found.length"), 1):
                return
            for item in listing.items_in(view.lines):
                if item.role not in _FIELDS:
                    continue
                with contextlib.suppress(Error):  # başka çerçevedeki alan
                    field = self._locator(tab.page, item.ref)
                    problem = await field.evaluate(_INVALID, complaints, timeout=500)
                    number = self._numbers[_key(tab, view.document, item)]
                    if problem:
                        name = listing.harmless(item.name, 80)
                        problems.append(f"{number} «{name}»: {listing.harmless(str(problem), 150)}")
        if problems:
            self._note(t("Form gönderilmedi, düzeltilecek alanlar:\n") + "\n".join(problems[:10]))

    async def _after(self, tab: _Tab, newest: int, done: str) -> View:
        """İşlemin sonucu. Yeni sekme açıldıysa onunla, kendi sekmesi kapandıysa kalanla sürdürülür.

        Buradaki hata işin yapılmadığı anlamına gelmez; model öyle sanıp ikinci kez sipariş veriyordu.
        """
        from playwright.async_api import Error

        try:
            view = await self._settled_if_open(tab)
            await self._wait_for_tab()
            new = [t for t in self._pages() if t.number > newest]
            if new:
                self._current = new[-1]
                view = await self._settled_if_open(new[-1]) or view
            if view is None or self._current not in self._pages():
                self._current = self._tab()
                view = await self._settled(self._current)
            return view
        except (ToolError, Error) as error:
            why = _explain(error.message) if isinstance(error, Error) else error
            raise ToolError(t("{done}, yineleme; sonucu okunamadı. {why}", done=done, why=why)) from None

    async def _wait_for_tab(self) -> None:
        def is_coming(request: Request, started: float) -> bool:
            limit = _SETTLE_SECONDS if request.method == "GET" else _SEND_SECONDS
            return _is_tabless(request) and time.monotonic() - started < limit

        while self._opening:
            if not any(is_coming(*opening) for opening in self._opening.items()):
                break
            await asyncio.sleep(0.1)
        if any(map(_is_tabless, self._opening)):
            self._note(
                t(
                    "Yeni bir sekme açılıyor ama site henüz yanıt vermedi. Yeniden basma; biraz "
                    "sonra tarayici_sekme ile bak."
                )
            )

    async def _settled_if_open(self, tab: _Tab) -> View | None:
        from playwright.async_api import Error

        try:
            return None if tab.page.is_closed() else await self._settled(tab)
        except Error:
            if tab.page.is_closed():
                return None
            raise

    def _remember(self, view: View) -> None:
        """Değişenler, modelin gördüğü değil işlemin hemen öncesindeki hâlle karşılaştırılır."""
        self._views[view.tab] = view

    async def _click(self, tab: _Tab, item: Item) -> None:
        from playwright.async_api import Error

        locator = self._locator(tab.page, item.ref)
        try:
            await locator.click(timeout=_TOUCH_SECONDS * 1000)
        except Error as error:
            why = error.message
            if _was_done(why) or tab.page.is_closed():
                return  # basıldı; site geç yanıt veriyor
            if item.role in _STYLES and ("intercepts pointer" in why or "not visible" in why):
                await locator.evaluate("el => el.click()")  # asıl kutu, süslü etiketinin altında gizlenmiş
                return
            raise ToolError(_why_untouched(why)) from None

    # --- form -------------------------------------------------------------------------------

    async def plan(self, values: Sequence[tuple[int, str]]) -> Plan:
        """Hiçbir şeyi değiştirmez. Bir alan yüzünden ötekiler de boş kalmaz; model onları unutabiliyor."""
        planned = Plan([], [])
        views: dict[int, View] = {}
        for number, value in values:
            name = ""
            try:
                target = await self.target(number, views)
                name = f"{number}: "
                refuse_value(value, target.details, target.item.name)
                planned.fields.append((target, await self._fitting(target, value)))
            except ToolError as error:
                planned.refused.append(f"{name}{error}")
        if not planned.fields:
            raise ToolError("\n".join(planned.refused))
        return planned

    async def _fitting(self, target: Target, value: str) -> str:
        item, details = target.item, target.details
        if details.type == "file":
            raise ToolError(t("Bu alan dosya yükler. Doti siteye dosya yüklemez; kullanıcı kendisi seçmeli."))
        if details.tag == "select":
            tab = self._tab(target.shown.tab)
            options = await self._locator(tab.page, item.ref).evaluate(_CHOICES)
            try:
                return options[choose(options, value)]
            except ToolError as error:
                raise ToolError(
                    t("{error} Liste başka bir alana bağlıysa önce o alan doldurulmalı.", error=error)
                ) from None
        if item.role is Role.CHECK:
            return later("evet") if as_switch(value) else later("hayır")
        if item.role is Role.RADIO:
            if not as_switch(value) and value.strip() != item.name:
                raise ToolError(t("Seçenek düğmesi kaldırılmaz; istenen öteki seçeneğe evet yaz."))
            return "evet"
        if item.holds:
            raise ToolError(
                t(
                    "Bu alanın içinde ayrı öğeler var (onay kutusu, düğme); yazılsa hepsi "
                    "silinirdi. İçindeki öğeleri numaralarıyla kullan."
                )
            )
        if details.readonly:
            raise ToolError(
                t(
                    "Alan salt okunur, yazılamaz. Takvim ya da liste açıyorsa önce "
                    "tarayici_tikla(no={number}) ile bas.",
                    number=target.shown.number,
                )
            )
        if details.tag in ("input", "textarea") or details.editable:
            return fit(value, details.type)
        if item.role is Role.COMBO:
            raise ToolError(t("Bu liste tıklanarak açılır: önce tarayici_tikla ile aç, sonra seçeneğe bas."))
        raise ToolError(t("Bu öğe ({role}) doldurulmaz. Yazı alanının numarasını ver.", role=t(item.role)))

    async def fill(self, values: Sequence[tuple[int, str]], enter: bool = False) -> Outcome:
        planned = await self.plan(values)
        first, last = planned.fields[0][0], planned.fields[-1][0]
        refused = planned.refused
        tab, newest = self._tab(first.shown.tab), self._last_tab
        await self._begin(tab)
        tab.is_pressed = True
        self._remember(first.view)
        done: list[int] = []
        for target, value in planned.fields:
            try:
                await self._put(tab, target, value)
                done.append(target.shown.number)
            except ToolError as error:
                refused.append(f"{target.shown.number}: {error}")
        if not done:
            raise ToolError("\n".join(refused))
        enter = enter and not refused  # eksik form gönderilmesin
        complaints = await self._watch_form(tab, last) if enter else None
        numbers = ", ".join(map(str, done))
        if enter:
            await self._press_enter(tab, last.item)
        view = await self._after(tab, newest, t("Dolduruldu: {numbers}", numbers=numbers))
        await self._note_invalid(tab, view, last, complaints)
        await self._check_place(self._tab(view.tab), first.view.address)
        for target, value in planned.fields if not enter else ():
            mark = _mark_of(target.item, view.lines) if target.item.role in _STYLES else None
            if target.shown.number in done and mark is not None and mark != (value == "evet"):
                self._note(
                    t("{number} numaraya basıldı ama site işareti geri çevirdi.", number=target.shown.number)
                )
        if refused:
            self._note("\n".join([t(_NOT_FILLED), *refused]))
        if enter:
            return self._tell(view, t("Dolduruldu: {numbers}, Enter’a basıldı.", numbers=numbers))
        return self._tell(view, t("Dolduruldu: {numbers}.", numbers=numbers))

    async def _press_enter(self, tab: _Tab, item: Item) -> None:
        from playwright.async_api import Error

        try:
            await self._locator(tab.page, item.ref).press("Enter")
        except Error as error:
            if not (_was_done(error.message) or tab.page.is_closed()):
                raise ToolError(
                    t("Alanlar dolduruldu ama Enter’a basılamadı. tarayici_oku ile yeniden bak.")
                ) from None

    async def _is_checked(self, tab: _Tab, item: Item) -> bool:
        from playwright.async_api import Error

        try:
            return await self._locator(tab.page, item.ref).is_checked(timeout=1000)
        except Error:  # işaretini yalnızca liste biliyor (saydam kutu) ya da sayfa kutuyu yeniden çizdi
            is_checked = _mark_of(item, listing.read_tree((await self._snapshot(tab)).tree, ""))
            if is_checked is None:
                raise
            return is_checked

    async def _wait_for_mark(self, tab: _Tab, item: Item, wanted: bool) -> None:
        end = time.monotonic() + _SWITCH_SECONDS
        while await self._is_checked(tab, item) != wanted:
            if time.monotonic() > end:
                raise ToolError(
                    t(
                        "Basıldı ama işareti değişmedi. Yeniden basmadan önce tarayici_oku ile yeniden bak.",
                    )
                )
            await asyncio.sleep(0.1)

    async def _put(self, tab: _Tab, target: Target, value: str) -> None:
        from playwright.async_api import Error

        item, locator = target.item, self._locator(tab.page, target.item.ref)
        limit = _TOUCH_SECONDS * 1000
        try:
            if target.details.tag == "select":
                await locator.select_option(label=value, timeout=limit)
            elif item.role in _STYLES:
                if await self._is_checked(tab, item) != (value == "evet"):
                    await self._click(tab, item)
                    with contextlib.suppress(Error):  # kutu listeden kalktı (biten iş gibi); sonuçta görünür
                        await self._wait_for_mark(tab, item, value == "evet")
            else:
                await locator.fill(value, timeout=limit)
                if target.details.type in _TYPED:  # yalnızca tuşu dinleyen süzgeçler de çalışsın
                    with contextlib.suppress(Error):
                        await locator.press("Shift", timeout=1000)
                if value.strip() and not (await locator.evaluate(_CONTENT)).strip():
                    raise ToolError(t("Yazıldı ama alan boş kaldı; sayfa bu değeri kabul etmiyor."))
        except Error as error:
            raise ToolError(_why_untouched(error.message)) from None

    # --- sekmeler ---------------------------------------------------------------------------

    async def list_tabs(self) -> list[tuple[int, str, str, bool]]:
        """(numara, başlık, adres, kullanılan mı)"""
        from playwright.async_api import Error

        tabs, current = self._pages(), self._tab()
        found = []
        for tab in tabs:
            title = ""
            with contextlib.suppress(Error, TimeoutError):  # açık bir soru kutusu sayfayı durdurmuş olabilir
                title = await asyncio.wait_for(tab.page.title(), 2)
            title = self._masked(listing.harmless(title, 100))
            found.append((tab.number, title, tab.page.url, tab is current))
        return found

    async def address_of(self, number: int) -> str:
        return self._tab(number).page.url

    async def switch(self, number: int) -> Outcome:
        tab = self._tab(number)
        await self._begin(tab)
        await tab.page.bring_to_front()
        return self._tell(await self._settled(tab))

    # --- indirme ----------------------------------------------------------------------------

    async def fetch(self, address: str, referer: str | None = None) -> Received:
        """Adresteki dosyayı ayrı bir sekmede indirir; açık sayfa yerinde kalır."""
        from playwright.async_api import Error

        context = await self._ready()
        page = await context.new_page()
        self._add_tab(page)
        own = next(tab for tab in self._tabs if tab.page is page)
        # Açık kalmış başka bir sekmenin aynı anda başlattığı indirme, istenen dosya sanılmamalı.
        self._acting, self._catching, self._expects = True, asyncio.Queue(), lambda tab: tab is own
        try:
            await _never_show(context, page)
            opening = asyncio.ensure_future(
                page.goto(address, wait_until="commit", timeout=_OPEN_SECONDS * 1000, referer=referer)
            )
            download = await self._first(opening)
            if download is not None:
                return await self._receive(download)
            raise await self._no_file(opening, own, address)
        finally:
            if own in self._tabs:  # indirme sürerken Edge kapandıysa liste boşalmıştır
                self._tabs.remove(own)
            with contextlib.suppress(Error):
                await page.close()

    async def _first(self, opening: asyncio.Future) -> Download | None:
        """İndirme başladıysa o; sayfa açıldıysa ``None``."""
        assert self._catching is not None
        catching = asyncio.ensure_future(self._catching.get())
        await asyncio.wait({opening, catching}, return_when=asyncio.FIRST_COMPLETED)
        starts = opening.done() and opening.exception() and "Download is starting" in str(opening.exception())
        if starts:  # olay, hatadan sonra gelebiliyor
            await asyncio.wait({catching}, timeout=5)
        if catching.done():
            opening.exception() if opening.done() else opening.cancel()
            return catching.result()
        catching.cancel()
        return None

    async def _no_file(self, opening: asyncio.Future, tab: _Tab, address: str) -> ToolError:
        from playwright.async_api import Error

        try:
            response = await opening
        except Error as error:
            return ToolError(self._why_not(error.message, tab, address))
        if response and response.ok and "html" in response.headers.get("content-type", ""):
            return ToolError(
                t(
                    "Bu adres dosya değil, web sayfası. Sayfayı açıp içindeki indirme "
                    "bağlantısının numarasını ver."
                )
            )
        status = f" (HTTP {response.status})" if response else ""
        return ToolError(t("{host} dosyayı vermedi{status}.", host=urlsplit(address).hostname, status=status))

    async def fetch_by_press(self, number: int) -> Received:
        """Dosyayı düğmenin kendisi hazırlıyorsa: basılır, başlayan indirme yakalanır.

        Sayfanın daha önce sorduğu soru (``questions_of``) izin penceresinde gösterilmiştir, Tamam denir.
        """
        target = await self.target(number)
        tab = self._tab(target.shown.tab)
        await self._begin(tab)
        newest = self._last_tab
        self._catching = asyncio.Queue()
        self._expects = lambda from_tab: from_tab is tab or from_tab.number > newest
        self._accepts = list(self.questions_of(number))
        await self._click(tab, target.item)
        try:
            limit = _SETTLE_SECONDS if self._declined else _FILE_SECONDS
            download = await asyncio.wait_for(self._catching.get(), limit)
        except TimeoutError:
            if self._declined:
                self._asked[number] = (*self._accepted, *self._declined)
                raise AskAgain(
                    t(
                        "Sayfa indirmeden önce onay istedi, İptal denildi. Kullanıcı dosyayı "
                        "istiyorsa aynı çağrıyı yinele."
                    )
                ) from None
            raise ToolError(
                t("Basıldı ama indirme başlamadı. tarayici_oku ile sayfada ne değiştiğine bak.")
            ) from None
        return await self._receive(download)

    async def _receive(self, download: Download) -> Received:
        """İndirmenin bitmesini bekler; çok büyükse ya da iptal edilirse yarım dosya kalmaz."""
        ending = asyncio.ensure_future(download.path())
        last, since = -1, time.monotonic()
        try:
            while not ending.done():
                await asyncio.wait({ending}, timeout=0.5)
                size, total, free = await asyncio.to_thread(_inbox_state, self._inbox)
                if total != last:
                    last, since = total, time.monotonic()
                if time.monotonic() - since > _STALL_SECONDS:
                    raise ToolError(t("İndirme durdu, site veri göndermiyor. Biraz sonra bir kez daha dene."))
                if size > MAX_FILE_BYTES or free < _SPARE_BYTES:
                    raise ToolError(
                        t(
                            "İndirme durduruldu: dosya {size} GB'tan büyük ya da diskte yer kalmadı.",
                            size=MAX_FILE_BYTES // 1024**3,
                        )
                    )
            if ending.exception() or not ending.result():
                raise ToolError(t("İndirme yarıda kesildi. Bir kez daha dene."))
            return Received(Path(ending.result()), download.suggested_filename)
        except BaseException:
            ending.cancel()
            await asyncio.shield(_discard(download))
            raise


# --- yardımcılar ----------------------------------------------------------------------------


async def _discard(download: Download) -> None:
    from playwright.async_api import Error

    with contextlib.suppress(Error):
        await download.cancel()
        await download.delete()


async def _never_show(context: BrowserContext, page: Page) -> None:
    """Edge'in göstereceği dosya da (yazı, resim) insin; gösterseydi bütününü belleğe alırdı."""
    from playwright.async_api import Error

    channel = await context.new_cdp_session(page)

    async def answer(event: dict[str, Any]) -> None:
        headers = event.get("responseHeaders", [])
        said = {header["name"].lower(): header["value"] for header in headers}
        kind, mark, name = said.get("content-disposition", "").partition(";")
        is_shown = "html" not in said.get("content-type", "") and kind.strip().lower() != "attachment"
        request: dict[str, Any] = {"requestId": event["requestId"]}
        method = "Fetch.continueRequest"
        if is_shown and 200 <= event.get("responseStatusCode", 0) < 300:
            method = "Fetch.continueResponse"
            request["responseCode"] = event["responseStatusCode"]
            request["responseHeaders"] = [
                *(header for header in headers if header["name"].lower() != "content-disposition"),
                {"name": "Content-Disposition", "value": f"attachment{mark}{name}"},
            ]
        with contextlib.suppress(Error):  # sayfa kapanmış
            await channel.send(method, request)

    channel.on("Fetch.requestPaused", answer)
    kinds = [{"requestStage": "Response", "resourceType": "Document"}]
    await channel.send("Fetch.enable", {"patterns": kinds})


def _key(tab: _Tab, document: str, item: Item) -> tuple:
    """Öğenin kimliği. Çerçeve başka sayfaya geçince ``ref`` yeniden kullanılır; ad ve tür ayırır."""
    return tab.number, document, item.ref, item.role, item.name


def _ignore_dropped(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """Karşı tarafın kopardığı bağlantı ve kapanan sayfanın yarım işi kullanıcının ekranına yazılmaz."""


def _is_own_page(page: Page) -> bool:
    """Edge'in kendi sayfası; indirme başlayınca ``edge://downloads-hub`` da sekme gibi görünür."""
    return page.url.startswith(("edge:", "chrome:", "devtools:", "chrome-extension:"))


def _prepare_profile(profile: Path) -> None:
    preferences = profile / "Default" / "Preferences"
    if not preferences.exists():
        preferences.parent.mkdir(parents=True, exist_ok=True)
        preferences.write_text(json.dumps(_PREFERENCES), encoding="utf-8")


def _empty(inbox: Path) -> None:
    """Önceki çalışmadan kalan yarım dosyalar. Profil açıldıysa klasörü başka Doti kullanmıyordur."""
    shutil.rmtree(inbox, ignore_errors=True)
    inbox.mkdir(parents=True, exist_ok=True)


def _inbox_state(inbox: Path) -> tuple[int, int, int]:
    """(en büyük dosya, hepsinin toplamı, diskte kalan yer)"""
    sizes = [0]
    for path in inbox.iterdir():
        with contextlib.suppress(OSError):
            sizes.append(path.stat().st_size)
    return max(sizes), sum(sizes), shutil.disk_usage(inbox).free


def _mark_of(item: Item, lines: list[Line]) -> bool | None:
    """Kutunun listedeki işareti; sayfa onu yeniden çizdiyse aynı adlı tek kutununki."""
    items = list(listing.items_in(lines))
    same = [other for other in items if other.ref == item.ref]
    same = same or [other for other in items if (other.role, other.name) == (item.role, item.name)]
    return same[0].checked if len(same) == 1 else None


def _name_of(request: Request) -> str:
    return f"{request.method} {request.url.partition('?')[0]}"


def _is_tabless(request: Request) -> bool:
    from playwright.async_api import Error

    try:
        return request.frame is None
    except Error:
        return True


def _beside_twins(lines: list[Line], item: Item) -> list[str]:
    """Aynı adlı öğelerin yakındakilerinin yanında yazanlar."""
    twins = [i for i in listing.items_in(lines) if (i.role, i.name) == (item.role, item.name)]
    place = next((at for at, twin in enumerate(twins) if twin.ref == item.ref), None)
    if place is None:
        return []
    near = [*twins[max(0, place - _FEW_ROWS) : place], *twins[place + 1 :][:_FEW_ROWS]]
    return [listing.beside(lines, twin.ref) for twin in near]


def _worded(text: str) -> str:
    """Sayaç ve saat gibi kendiliğinden değişen rakamlar atılmış hâli."""
    return " ".join(re.sub(r"\d+", " ", text).split())


def _was_done(message: str) -> bool:
    """Playwright basmış da sitenin yanıtını mı bekliyormuş? Hatanın son satırı kaldığı adımı söyler."""
    last = message.rstrip().rpartition("\n")[2]
    return last.strip(" -").startswith(
        ("performing click", "click action done", "waiting for scheduled", "elementHandle.press")
    )


def _why_untouched(message: str) -> str:
    """Playwright'ın dokunamama nedeni; mesajın kendisi sayfanın kodundan parçalar taşır."""
    if "intercepts pointer" in message:
        return t(_COVERED)
    if "not enabled" in message:
        return t("Öğe soluk, şu anda kullanılamıyor. Önce doldurulması gereken bir alan olabilir.")
    if "not editable" in message:
        return t("Alan salt okunur.")
    if "not visible" in message or "outside of the viewport" in message:
        return t("Öğe sayfada görünmüyor. Onu açan menü ya da sekmeye önce sen bas.")
    return t("Öğeye dokunulamadı. tarayici_oku ile yeniden bak.")


def _explain(message: str) -> str:
    code = next(iter(re.findall(r"net::(ERR_\w+)", message)), "")
    if "CERT" in code or "SSL" in code:
        return t("güvenlik sertifikası doğrulanamadı, sayfa açılmadı.")
    if "Timeout" in message or "TIMED_OUT" in code:
        return t("zamanında yanıt vermedi. Biraz sonra yeniden dene ya da başka bir kaynak bul.")
    if code == "ERR_HTTP_RESPONSE_CODE_FAILURE":
        return t(
            "site boş bir hata sayfası verdi; otomatik tarayıcıyı geri çeviriyor olabilir. Başka site dene."
        )
    if code:
        return t(
            "siteye ulaşılamadı ({code}). Adresi denetle; adresi bilmiyorsan web_ara ile bul.", code=code
        )
    return t("Tarayıcı bu işlemi yapamadı. tarayici_oku ile sayfaya yeniden bak.")
