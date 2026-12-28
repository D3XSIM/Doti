"""Doti'nin penceresi. pywebview'i, WebView2'yi ve WinForms'u bilen tek yer.

Sayfa hem bilgisayardaki işleri onaylatır hem de modelin ve sitelerin yazdığı metinleri gösterir. Bu yüzden
pywebview'den yalnızca pencere ve ileti döngüsü alınır, sayfaya koyduğu Python'a ulaşan nesne kaldırılır.
Sayfayla Python arasındaki tek yol buradaki mesajlardır.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import logging
import os
import time
import winreg
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Any

from doti.app.errors import AppError
from doti.core.config import Theme
from doti.core.language import later, t
from doti.desktop.guard import EmergencyStop, Hotkey

_HOST = "doti.example"  # .example adları gerçek bir siteye verilmez
_ORIGIN = f"https://{_HOST}/"
_INDEX = f"{_ORIGIN}index.html"
_TITLE = "Doti"
_ICON = Path(__file__).with_name("doti.ico")
_SHOW_KEY = ord("N")
_SIZE, _MIN_SIZE = (1100, 760), (420, 480)
_DARK, _LIGHT = "#0a0a0a", "#e9eced"  # style.css'teki --ground ile aynı
_CAPTION_COLOR, _CAPTION_TEXT = 35, 36  # DWMWA_CAPTION_COLOR, DWMWA_TEXT_COLOR
_THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
_CRASH_SECONDS = 10.0  # bu kadar kısa arayla ikinci kez çöken sayfa yeniden açılmaz

_NO_WEBVIEW = later(
    "Pencere için Microsoft Edge WebView2 Runtime gerekiyor, bu bilgisayarda yok. "
    "https://developer.microsoft.com/microsoft-edge/webview2 adresinden kurup Doti'yi yeniden aç."
)

_SW_RESTORE, _GA_ROOTOWNER = 9, 3
_FLASHW_TRAY, _FLASHW_TIMERNOFG = 0x2, 0xC

_user32 = ctypes.WinDLL("user32")
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetAncestor.argtypes, _user32.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]

_dwmapi = ctypes.WinDLL("dwmapi")
_dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

_log = logging.getLogger("doti")


class ShellError(AppError):
    """Pencere açılamadı ya da açık kalamadı."""


class _FlashInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("hwnd", wintypes.HWND),
        ("dwFlags", wintypes.DWORD),
        ("uCount", wintypes.UINT),
        ("dwTimeout", wintypes.DWORD),
    ]


def _guarded(
    work: Callable[..., object], on_error: Callable[[Exception], None] | None = None
) -> Callable[..., None]:
    """.NET'in çağıracağı işlev. Hata oraya geçseydi WinForms kendi hata penceresini açardı."""

    @functools.wraps(work)
    def run(*args: Any) -> None:
        try:
            work(*args)
        except Exception as error:
            if on_error:
                on_error(error)
            # Hatanın metninde sayfadan gelen mesaj, onda da kullanıcının yazdığı bir anahtar olabilir.
            _log.error("Pencere: %s içinde %s", getattr(work, "__qualname__", work), type(error).__name__)

    return run


class Shell:
    """``run`` dışındaki her şey her iş parçacığından çağrılabilir.

    ``on_message``, ``on_stop`` ve ``on_exit`` pencerenin ya da kısayolun iş parçacığından çağrılır; kısa
    sürmelidir. Pencerenin kapatma düğmesi yalnızca gizler. Tepsideki "Çık" yalnızca ``on_exit``i çağırır.
    """

    def __init__(
        self,
        page: Path,
        data: Path,
        on_message: Callable[[str], None],
        on_stop: Callable[[], None],
        on_exit: Callable[[], None],
        debug_port: int | None = None,
        theme: Theme = "sistem",
        on_hide: Callable[[], None] = lambda: None,
    ) -> None:
        self.stop_key = self.show_key = ""  # başka bir program aldıysa boş kalır
        self._page, self._data, self._debug_port, self._theme = page, data, debug_port, theme
        self._on_message, self._on_stop, self._on_exit = on_message, _guarded(on_stop), _guarded(on_exit)
        self._on_hide = on_hide
        self._window: Any = None  # pywebview'in penceresi
        self._form: Any = None
        self._core: Any = None
        self._tray: Any = None
        self._closing = self._told_hidden = False
        self._crashed_at = float("-inf")
        self._error = ""

    def run(self) -> None:
        """Ana iş parçacığında çağrılır, pencere gerçekten kapanınca döner. Açılamazsa ``ShellError`` atar."""
        _forget_overrides()
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(_TITLE))
        stop, show = EmergencyStop(), Hotkey(_SHOW_KEY, "doti-one-getirme")
        try:
            self.stop_key = "Ctrl+Alt+Esc" if stop.start(self._on_stop) else ""
            self.show_key = "Ctrl+Alt+N" if show.start(self.toggle) else ""
            self._open()
        finally:
            stop.close()
            show.close()
        if self._error:
            raise ShellError(self._error)

    def post(self, json_text: str) -> None:
        """Tek bir JSON değerini sayfaya yollar; pencere ya da sayfa yoksa bırakır."""
        self._on_gui(lambda: self._core and self._core.PostWebMessageAsJson(json_text))

    def show(self) -> None:
        self._on_gui(self._bring_to_front)

    def toggle(self) -> None:
        self._on_gui(lambda: self._hide() if self._is_front() else self._bring_to_front())

    def notify(self, title: str, text: str) -> None:
        """Pencere önde değilse tepsiden bildirir. Öne geçmez: yanlışlıkla basılan Enter izin vermesin."""

        def tell() -> None:
            if not self._is_front():
                self._flash()
                self._balloon(title, text)

        self._on_gui(tell)

    def pick_folder(self, start: Path) -> Path | None:
        """Seçilene ya da vazgeçilene kadar bekler; bu yüzden ``on_message`` içinden doğrudan çağrılmaz."""
        chosen: list[str] = []

        def ask() -> None:
            from webview.platforms.winforms import OpenFolderDialog

            chosen.extend(OpenFolderDialog.show(self._form, str(start), title=t("Klasör seç")) or ())

        self._on_gui(ask, wait=True)
        return Path(chosen[0]) if chosen else None

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        self._on_gui(self._apply_theme)

    def translate(self) -> None:
        """Dil değişti: tepsideki menü yeni dilde açılsın."""
        self._on_gui(self._fill_tray)

    def leave(self) -> None:
        """Tepsideki "Çık" ile aynı."""
        self._on_exit()

    def close(self) -> None:
        self._closing = True
        self._on_gui(self._end)

    # --- açılış: pencerenin iş parçacığında -------------------------------------------------

    def _open(self) -> None:
        logger = logging.getLogger("pywebview")
        logger.addHandler(logging.NullHandler())  # eklenmezse pywebview konsola yazan kendisininkini ekler
        logger.disabled = True
        import webview
        from webview.platforms import winforms

        if not winforms.is_chromium:  # pywebview o zaman sessizce eski Internet Explorer'a döner
            raise ShellError(t(_NO_WEBVIEW))
        webview.settings["ALLOW_FILE_URLS"] = False
        webview.settings["REMOTE_DEBUGGING_PORT"] = self._debug_port
        self._window = webview.create_window(
            _TITLE,
            width=_SIZE[0],
            height=_SIZE[1],
            min_size=_MIN_SIZE,
            background_color=_background(self._theme),
        )
        self._window.events.before_show += _guarded(self._prepare, self._fail)
        try:
            webview.start(
                gui="edgechromium", private_mode=False, storage_path=str(self._data), icon=str(_ICON)
            )
        except webview.WebViewException as error:
            raise ShellError(
                t("Pencere açılamadı, şu klasöre yazılamıyor: {data}", data=self._data)
            ) from error

    def _prepare(self) -> None:
        self._form = form = self._window.native
        self._take_over(form.browser)
        form.FormClosing += _guarded(self._on_closing)
        form.FormClosed += _guarded(self._remove_tray)
        self._add_tray()
        self._paint_title()

        from Microsoft.Win32 import SystemEvents
        from System.Drawing import Rectangle
        from System.Windows.Forms import Screen

        SystemEvents.UserPreferenceChanged += _guarded(self._paint_title)
        screen = Screen.FromControl(form).WorkingArea  # yüzde 150 ölçekli küçük ekrana sığmayabilir
        width, height = min(form.Width, screen.Width), min(form.Height, screen.Height)
        left, top = screen.X + (screen.Width - width) // 2, screen.Y + (screen.Height - height) // 2
        form.Bounds = Rectangle(left, top, width, height)
        if self._closing:
            self.close()

    def _take_over(self, browser: Any) -> None:
        """pywebview'in işleyicilerini çıkarır.

        Onlar sayfaya Python'u çağıran bir nesne koyar, sayfanın açmak istediği her adresi tarayıcıda açar.
        """
        view = browser.webview
        view.CoreWebView2InitializationCompleted -= browser.on_webview_ready
        view.WebMessageReceived -= browser.on_script_notify
        view.NavigationStarting -= browser.on_navigation_start
        view.NavigationCompleted -= browser.on_navigation_completed
        view.CoreWebView2InitializationCompleted += _guarded(self._on_ready, self._fail)
        view.AllowExternalDrop = False

    def _on_ready(self, view: Any, args: Any) -> None:
        from Microsoft.Web.WebView2.Core import CoreWebView2HostResourceAccessKind

        if self._closing:
            return
        if not args.IsSuccess:
            raise args.InitializationException
        core = view.CoreWebView2
        _lock_down(core)
        core.SetVirtualHostNameToFolderMapping(
            _HOST, str(self._page), CoreWebView2HostResourceAccessKind.DenyCors
        )
        core.WebMessageReceived += _guarded(self._on_page_message)
        core.ProcessFailed += _guarded(self._on_process_failed, self._fail)
        self._core = core
        self._apply_theme()
        core.Navigate(_INDEX)

    def _fail(self, error: Exception) -> None:
        reason = getattr(error, "Message", error)
        self._error = (
            str(error) if isinstance(error, ShellError) else t("Pencere açılamadı: {reason}", reason=reason)
        )
        self.close()

    # --- olaylar: pencerenin iş parçacığında ------------------------------------------------

    def _on_page_message(self, _core: Any, args: Any) -> None:
        if args.Source.startswith(_ORIGIN):
            self._on_message(args.WebMessageAsJson)

    def _on_process_failed(self, core: Any, args: Any) -> None:
        from Microsoft.Web.WebView2.Core import CoreWebView2ProcessFailedKind as Kind

        if args.ProcessFailedKind not in (Kind.RenderProcessExited, Kind.BrowserProcessExited):
            return  # öbür süreçleri WebView2 kendisi yeniden başlatır
        previous, self._crashed_at = self._crashed_at, time.monotonic()
        if self._crashed_at - previous < _CRASH_SECONDS:
            raise ShellError(t("Sayfayı gösteren WebView2 üst üste çöktü. Doti'yi yeniden aç."))
        if args.ProcessFailedKind == Kind.RenderProcessExited:
            core.Navigate(_INDEX)
        else:
            self._core = None
            self._on_gui(self._rebuild)

    def _rebuild(self) -> None:
        """Tarayıcı süreci ölen denetim bir daha kullanılamaz; yerine yenisi konur."""
        from webview.platforms.edgechromium import EdgeChrome

        form = self._form
        form.Controls.Remove(form.webview)
        form.webview.Dispose()
        form.browser = EdgeChrome(form, self._window, str(self._data))
        form.webview = form.browser.webview
        self._take_over(form.browser)

    def _on_closing(self, _form: Any, args: Any) -> None:
        from System.Windows.Forms import CloseReason

        if self._closing or args.CloseReason != CloseReason.UserClosing:
            return  # Windows kapanırken engellenmez
        args.Cancel = True
        self._hide()
        if not self._told_hidden:
            self._told_hidden = True
            self._balloon(
                t("Doti çalışmaya devam ediyor"),
                t("Saatin yanındaki simgesinden açabilirsin. Kapatmak için simgeye sağ tıklayıp Çık'ı seç."),
            )

    # --- pencere ve tepsi -------------------------------------------------------------------

    def _on_gui(self, work: Callable[[], object], wait: bool = False) -> None:
        """Pencere yoksa ``work`` çalışmaz."""
        form = self._form
        if form is None:
            return
        from System import Action, InvalidOperationException

        run = _guarded(work)
        with contextlib.suppress(InvalidOperationException):  # pencere kapandı
            (form.Invoke if wait else form.BeginInvoke)(Action(lambda: self._form is not None and run()))

    def _end(self) -> None:
        # Kapanış sürerken sıradaki işler de çalıştırılır; araya giren ikinci bir Close süreci kilitliyordu.
        form, self._form = self._form, None
        form.Close()

    def _is_front(self) -> bool:
        """Pencerenin kendi kutusu (klasör seçme) da sayılır."""
        front = _user32.GetAncestor(_user32.GetForegroundWindow(), _GA_ROOTOWNER)
        return front == self._form.Handle.ToInt64()

    def _hide(self) -> None:
        self._on_hide()
        self._form.webview.Hide()  # pencereden önce; yoksa sayfa tepsideyken de çizilmeyi sürdürür
        self._form.Hide()

    def _bring_to_front(self) -> None:
        form, handle = self._form, self._form.Handle.ToInt64()
        form.webview.Show()
        form.Show()
        if _user32.IsIconic(handle):
            _user32.ShowWindow(handle, _SW_RESTORE)  # WindowState, ekranı kaplayan pencereyi küçük açardı
        form.Activate()
        form.webview.Focus()

    def _apply_theme(self) -> None:
        """Sayfa seçimi, Windows'un temasını sorduğu yerden öğrenir."""
        from Microsoft.Web.WebView2.Core import CoreWebView2PreferredColorScheme as Scheme

        if self._core:
            schemes = {"sistem": Scheme.Auto, "açık": Scheme.Light, "koyu": Scheme.Dark}
            self._core.Profile.PreferredColorScheme = schemes[self._theme]
        self._paint_title()

    def _paint_title(self, *_: Any) -> None:
        """Başlık çubuğu sayfanın devamı gibi durur. Bu renkleri bilmeyen Windows 10 çağrıyı yok sayar."""
        if self._form is None:
            return
        page = _background(self._theme)
        for attribute, color in ((_CAPTION_COLOR, page), (_CAPTION_TEXT, _LIGHT if page == _DARK else _DARK)):
            value = wintypes.DWORD(int.from_bytes(bytes.fromhex(color[1:]), "little"))
            _dwmapi.DwmSetWindowAttribute(self._form.Handle.ToInt64(), attribute, ctypes.byref(value), 4)

    def _flash(self) -> None:
        info = _FlashInfo(hwnd=self._form.Handle.ToInt64(), dwFlags=_FLASHW_TRAY | _FLASHW_TIMERNOFG)
        info.cbSize = ctypes.sizeof(info)
        _user32.FlashWindowEx(ctypes.byref(info))

    def _balloon(self, title: str, text: str) -> None:
        self._tray.BalloonTipTitle, self._tray.BalloonTipText = title, text
        self._tray.ShowBalloonTip(10_000)

    def _add_tray(self) -> None:
        import System.Windows.Forms as WinForms
        from System.Drawing import Icon

        self._tray = tray = WinForms.NotifyIcon()
        tray.Icon = Icon(str(_ICON), WinForms.SystemInformation.SmallIconSize)
        tray.Text = _TITLE
        self._fill_tray()
        tray.MouseClick += _guarded(lambda _, args: args.Button == WinForms.MouseButtons.Left and self.show())
        tray.BalloonTipClicked += _guarded(lambda *_: self.show())
        tray.Visible = True

    def _fill_tray(self) -> None:
        import System.Windows.Forms as WinForms

        menu, old = WinForms.ContextMenuStrip(), self._tray.ContextMenuStrip
        for text, work in (
            (t("Doti'yi aç"), self.show),
            (t("Çalışan işi durdur"), self._on_stop),
            (t("Çık"), self._on_exit),
        ):
            menu.Items.Add(text).Click += _guarded(lambda *_, work=work: work())
        self._tray.ContextMenuStrip = menu
        if old:
            old.Dispose()

    def _remove_tray(self, *_: Any) -> None:
        self._tray.Visible = False  # yoksa simge, fare üstünden geçene kadar kalır
        self._tray.Dispose()


def _forget_overrides() -> None:
    """Bunları kuran bir program pencereye hata ayıklama kapısı açabilir ya da başka tarayıcı koyabilirdi."""
    for name in [name for name in os.environ if name.startswith(("WEBVIEW2_", "PYTHONNET_", "PYWEBVIEW_"))]:
        del os.environ[name]


def _background(theme: Theme) -> str:
    """Sayfanın zemin rengi. Koyu temada, sayfa çizilene kadar beyaz bir pencere parlamasın."""
    if theme != "sistem":
        return _LIGHT if theme == "açık" else _DARK
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME_KEY) as key:
            is_light = winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
    except OSError:
        is_light = True
    return _LIGHT if is_light else _DARK


def _lock_down(core: Any) -> None:
    """Sayfa yalnızca kendi dosyalarını gösterir; dışarı çıkamaz, dosya indiremez, izin isteyemez."""
    from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState

    settings = core.Settings
    settings.AreDevToolsEnabled = False
    settings.AreDefaultContextMenusEnabled = False
    settings.AreBrowserAcceleratorKeysEnabled = False  # Ctrl+C ve öbür düzenleme tuşları çalışmaya devam eder
    settings.AreDefaultScriptDialogsEnabled = False
    settings.AreHostObjectsAllowed = False
    settings.IsBuiltInErrorPageEnabled = False
    settings.IsGeneralAutofillEnabled = False
    settings.IsPasswordAutosaveEnabled = False
    settings.IsStatusBarEnabled = False
    settings.IsSwipeNavigationEnabled = False

    def stay(_: Any, args: Any) -> None:
        args.Cancel = not args.Uri.startswith(_ORIGIN)

    def cancel(_: Any, args: Any) -> None:
        args.Cancel = True

    def open_nothing(_: Any, args: Any) -> None:
        args.Handled = True

    def deny(_: Any, args: Any) -> None:
        args.State = CoreWebView2PermissionState.Deny

    core.NavigationStarting += stay
    core.FrameNavigationStarting += stay
    core.NewWindowRequested += open_nothing
    core.LaunchingExternalUriScheme += cancel
    core.DownloadStarting += cancel
    core.PermissionRequested += deny
