"""Masaüstünde neye dokunulmaz, neye yazılmaz, hangi işlem her seferinde sorulur.

Bakılan adlar başka programların yazdığı metinlerdir; liste her durumu yakalayamaz. Asıl koruma izin
sorusudur, buradakiler kayıtlı iznin ve "İzinleri atla" modunun kapsamaması gerekenleri ayırır.
Karşılaştırma ``fold`` ile yapılır, desenler o yüzden küçük harfli ve Türkçe işaretsizdir.
"""

from __future__ import annotations

import re
from pathlib import Path

from neurox.core.paths import fold
from neurox.desktop.types import Element, Role, Window
from neurox.tools.base import ToolError

TYPABLE = (Role.EDIT, Role.DOCUMENT, Role.COMBO)

UNTOUCHABLE = {
    "consent.exe": "yönetici izni penceresi",
    "credentialuibroker.exe": "Windows parola penceresi",
    "lockapp.exe": "kilit ekranı",
    "logonui.exe": "oturum açma ekranı",
}
# Buraya yazılıp Enter'a basılınca program ya da komut çalışır.
LAUNCHERS = {"searchhost.exe", "searchapp.exe", "startmenuexperiencehost.exe"}
_SECURITY = {"sechealthui.exe": "Windows güvenlik ayarları", "regedit.exe": "Kayıt Defteri"}
_RUN_DIALOGS = ("calistir", "run", "yeni gorev olustur", "create new task")

_PASSWORD_FIELD = re.compile(r"\b(parola|sifre|password|passcode|passphrase|pin kodu)")
_PAYMENT_FIELD = re.compile(
    r"kart (numara|no)|kredi kart|banka kart|card ?number|\bcv[vc]2?\b|guvenlik kodu|security code"
    r"|son kullanma|expir|\biban\b|hesap (numara|no)\b"
)
# İçinde terminal olan programlar: yazının nereye gideceği bilinmiyorsa yazılmaz.
_EDITORS = re.compile(
    r"(code|code - insiders|cursor|windsurf|vscodium|devenv|rider|idea|pycharm|webstorm|clion|goland|studio)"
    r"(64)?\.exe"
)
_CARD_NUMBER = re.compile(r"(?<!\d)[3-6]\d{3}(?:[ -]?\d{4}){3}(?!\d)")
_COMMAND_FIELD = re.compile(r"\bterminal\b|\bkonsol|\bconsole\b|komut istemi|command (?:prompt|line)")
_PROGRAM_FILE = re.compile(
    r"\.(exe|bat|cmd|com|ps1|vbs|vbe|js|jse|wsf|hta|msi|msix|appx|scr|reg|lnk|url|jar|pyw?)$"
)
_SPENDS = re.compile(
    r"\bsatin al|\bode(?:me|yi|r|n)?\b|\bodeme|siparis\w* (?:ver|tamamla|onayla)|alisverisi tamamla"
    r"|\babone ol|\bpara (?:gonder|yatir|cek)|\bhavale|\bbagis yap"
    r"|\bbuy\b|\bpay\b|\bpurchase|\bcheckout|place order|\bsubscribe|\bdonate"
)
_LASTING = re.compile(
    r"\bsil(?:in|me)?\b|\bkaldir|\bgonder|\bsifirla|\bbicimlendir|\bpaylas|\byayinla|\bkaydetme\b|\bbosalt"
    r"|\bdelete|\bremove|\buninstall|\bsend\b|\breset|\bformat\b|\bshare\b|\bpublish|\bdiscard|don.t save"
    r"|\berase"
)
# İçeriğini başkalarının yazdığı pencereler: web sayfası, posta, sohbet
_WEB_PROGRAMS = re.compile(
    r"(chrome|msedge|firefox|opera|brave|vivaldi|browser|iexplore|outlook|olk|hxoutlook|thunderbird|discord"
    r"|telegram|whatsapp\w*|slack|teams|ms-teams|zoom|signal|skype)(\.root)?\.exe"
)


def is_foreign(window: Window) -> bool:
    """Pencerede yazanlar başkasının sözü olabilir: web sayfası, posta, mesaj."""
    return bool(_WEB_PROGRAMS.fullmatch(window.program)) or window.class_name.startswith("Chrome_WidgetWin")


def refuse_secret(text: str, field: str, window: Window, *, known: bool = True) -> None:
    """Parola, ödeme bilgisi ve komut yazılmaz. ``known``: yazının gideceği alanın adı biliniyor."""
    name = fold(field)
    if _PASSWORD_FIELD.search(name):
        raise ToolError("Bu bir parola alanı. NeuroX parola yazmaz; kullanıcıdan kendisinin yazmasını iste.")
    if _PAYMENT_FIELD.search(name) or (not known and _is_card(text)):
        raise ToolError("Bu bir ödeme bilgisi. NeuroX bunu yazmaz; kullanıcıdan kendisinin yazmasını iste.")
    hidden_terminal = not known and _EDITORS.fullmatch(window.program)
    if _COMMAND_FIELD.search(name) or is_run_dialog(window) or hidden_terminal:
        raise ToolError("Buraya yazılan şey komut olarak çalışır. Komut için komut_calistir aracını kullan.")
    in_address_bar = window.program == "explorer.exe" and re.search(r"\baddress|\badres", name)
    if in_address_bar and not Path(text.strip()).is_dir():  # oraya yazılan komut çalıştırılır
        raise ToolError("Adres çubuğuna yalnızca var olan bir klasörün tam yolu yazılır.")


def refuse_field(text: str, element: Element, window: Window, *, seen: bool) -> None:
    """``seen``: öğe yalnızca görüntüde bulundu; türü ve gerçek adı bilinmiyor."""
    refuse_secret(text, "parola" if element.password else element.name, window, known=not seen)
    if element.role not in TYPABLE and not seen:
        raise ToolError(f"{element.role} «{element.name}» yazı alanı değil. Yazı alanının numarasını ver.")


def is_run_dialog(window: Window) -> bool:
    return window.class_name == "#32770" and fold(window.title) in _RUN_DIALOGS


def _is_card(text: str) -> bool:
    def valid(digits: str) -> bool:
        doubled = (int(d) * (2 if i % 2 else 1) for i, d in enumerate(reversed(digits)))
        return sum(n - 9 if n > 9 else n for n in doubled) % 10 == 0

    return any(valid(re.sub(r"\D", "", match[0])) for match in _CARD_NUMBER.finditer(text))


def risk_of(window: Window, name: str = "", keys: str = "", *, opens: bool = False) -> tuple[str, bool]:
    """(neden, ağır mı): kayıtlı izin olsa da sorulacak işlemler. Ağır olan her modda sorulur.

    ``keys``: ``parse_keys``in adlarıyla, ``shift+delete`` gibi.
    """
    name = fold(name)
    explorer = window.program == "explorer.exe"
    deletes = explorer and re.search(r"\bdelete\b|^ctrl\+d$", keys)
    if _SPENDS.search(name):
        return "Bu düğme para harcayabilir ya da ödeme başlatabilir.", True
    if what := _SECURITY.get(window.program):
        return f"Bu pencere {what}; değişiklik bilgisayarın güvenliğini etkileyebilir.", True
    if deletes and "shift" in keys:
        return "Shift+Delete seçili dosyaları geri dönüşümsüz siler.", True
    if deletes:
        return "Bu tuş, Dosya Gezgini'nde seçili dosyaları siler.", False
    if opens and _PROGRAM_FILE.search(name):
        return "Çift tıklanan dosya bir program ya da betik; açılınca çalışır.", False
    if _LASTING.search(name):
        return "Bu düğme geri alınamayan bir iş yapabilir.", False
    return "", False
