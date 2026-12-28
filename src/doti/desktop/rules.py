"""Masaüstünde neye dokunulmaz, neye yazılmaz, hangi işlem her seferinde sorulur.

Bakılan adlar başka programların yazdığı metinlerdir; liste her durumu yakalayamaz. Asıl koruma izin
sorusudur, buradakiler kayıtlı iznin ve "İzinleri atla" modunun kapsamaması gerekenleri ayırır.
Karşılaştırma ``fold`` ile yapılır, desenler o yüzden küçük harfli ve Türkçe işaretsizdir. Buradakiler Türkçe
ile İngilizcedir, öteki diller ``core/words.py`` içindedir.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from doti.core import words
from doti.core.language import later, t
from doti.core.paths import fold
from doti.desktop.types import Element, Role, Window
from doti.tools.base import ToolError

TYPABLE = (Role.EDIT, Role.DOCUMENT, Role.COMBO)
_LOCAL_PATH = re.compile(r"[A-Za-z]:[\\/]")
_NUMBER = re.compile(r"\s*%?\s*-?\d+(?:[.,]\d+)?\s*%?\s*")
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
# Kendiliğinden değişen parçalar: okunmamış sayısı, kaydedilmedi işareti, ilerleme yüzdesi
_RESTLESS = re.compile(r"\(\d+\+?\)|^\s*[*●•]|[*●•]\s*$|%\s?\d{1,3}\b|\b\d{1,3}\s?%")

UNTOUCHABLE = {
    "consent.exe": later("yönetici izni penceresi"),
    "credentialuibroker.exe": later("Windows parola penceresi"),
    "lockapp.exe": later("kilit ekranı"),
    "logonui.exe": later("oturum açma ekranı"),
}
# Buraya yazılıp Enter'a basılınca program ya da komut çalışır.
LAUNCHERS = {"searchhost.exe", "searchapp.exe", "startmenuexperiencehost.exe"}
# Söylenen ad -> pencerenin programı. Başlığı başka bir dilde olabilir: "Not Defteri" ile "Notepad".
PROGRAM_NAMES = {
    **dict.fromkeys(("hesap makinesi", "hesap makinasi", *words.CALCULATOR), "calculatorapp.exe"),
    **dict.fromkeys(("not defteri", *words.NOTEPAD), "notepad.exe"),
    **dict.fromkeys(("dosya gezgini", *words.EXPLORER), "explorer.exe"),
    **dict.fromkeys(("ayarlar", *words.SETTINGS), "systemsettings.exe"),
}
_SECURITY = {"sechealthui.exe": later("Windows güvenlik ayarları"), "regedit.exe": later("Kayıt Defteri")}
_RUN_DIALOGS = ("calistir", "run", "yeni gorev olustur", "create new task", *words.RUN_DIALOGS)

_PASSWORD_FIELD = re.compile(
    r"\b(parola|sifre|password|passcode|passphrase|passwd|pwd\b|pin kodu|pin(?:['’]\w+)?$|otp\b|2fa\b"
    r"|(dogrulama|onay|sms|giris|imza) kodu|tek kullanimlik kod|haneli kod|gelen (?:\S+ ){0,2}kod"
    r"|gonder(?:ilen|digimiz) kod|authenticator\b"
    r"|(verification|one.?time|log.?in|sign.?in|security|authentication|\d.?digit|sms) (code|pin|pass)\b"
    r"|pin code\b|(?:access|confirmation|backup|recovery|(?:two|multi).?factor|2.?step verification|mfa"
    r"|unlock"
    r"|text message) code\b|pass phrase|code (?:that )?(?:we |was )?(?:just )?(?:sent|texted|emailed)\b"
    r"|(?:recovery|seed) phrase|(?:recovery|secret|private|api|network security) key\b|access token\b"
    r"|security (?:answer|question))"
    r"|^(?:lutfen )?kodu? gir(?:in|iniz)?$"
    r"|^(?:please )?(?:enter|type) (?:the |your )?code(?: here| below)?$"  # indirim ya da posta kodu değil
    + words.PASSWORD
    + words.BARE_CODE
)
_PAYMENT_FIELD = re.compile(
    r"kart ?(numara|no\b)|kredi kart|banka kart|(card|\bcc) ?(number|num\b|no\b)|\bcv[vc]2?\b|guvenlik kodu"
    r"|security code|\bexp (month|year|date)"
    r"|son kullanma|\bexpir(?:y|ation)|\bexpires$|\bcard ?expir|\bexpire (?:month|year|date)|\bskt\b"
    r"|(?<!dd/)(?<!dd / )(?<!gg/)(?<!gg / )\b(aa|ay|mm) ?/ ?(yy|yil)"  # "GG/AA/YYYY" doğum günüdür
    r"|\b(?:credit|debit) card\b|\baccount number\b|\brouting number\b|\bsort code\b|\bname on card\b"
    r"|\bcard ?holder|\bvalid thru\b|\bexp\.? ?date\b|\bcsc\b|\bcard details\b"
    r"|\biban\b|hesap (numara|no)\b" + words.PAYMENT
)
# İçinde terminal olan programlar: yazının nereye gideceği bilinmiyorsa yazılmaz.
_EDITORS = re.compile(
    r"(code|code - insiders|cursor|windsurf|vscodium|devenv|rider|idea|pycharm|webstorm|clion|goland|studio)"
    r"(64)?\.exe"
)
_CARD_NUMBER = re.compile(  # Troy 9792 ile de başlar, Amex 15 hanedir
    r"(?<!\d)(?:(?:[3-6]\d{3}|9792)(?:[ .\t-]?\d{4}){3}|3[47]\d\d[ .\t-]?\d{6}[ .\t-]?\d{5})(?!\d)"
)
_COMMAND_FIELD = re.compile(
    r"\bterminal\b|\bkonsol|\bconsole\b|komut istemi|command (?:prompt|line)" + words.COMMAND_FIELD
)
_PROGRAM_FILE = re.compile(
    r"\.(exe|bat|cmd|com|ps1|vbs|vbe|js|jse|wsf|hta|msi|msix|appx|scr|reg|lnk|url|jar|pyw?)$"
)
# Sağ tık menüsünde seçili dosyayı çalıştıranlar
_RUNS = re.compile(
    r"\bcalistir|yonetici olarak|\brun\b|^yukle\b|\binstall|^birlestir\b|\bmerge\b|terminalde ac|in terminal"
    + words.RUNS
)
_DESTROYS = re.compile(
    r"\bbosalt|\bbicimlendir|\bformat\b|kalici olarak|\bempty\b|\bpermanently" + words.DESTROYS
)
_BIN = re.compile(r"geri donusum kutusu|recycle bin" + words.BIN)
_SPENDS = re.compile(
    # "öder" yok: Almancadaki "oder" (veya) ile aynı görünür
    r"\bsatin ?al|\b(?:hemen|simdi|bilet) al(?:in)?\b|\bode(?:me|yi|n)?\b(?! gecmis)"
    r"|\bodeme(?!\w*(?: gecmis|$))|\bbagis yap|\babone ol"
    r"|(?:siparis|rezervasyon)\w* (?:ver|tamamla|onayla|olustur)(?:in|yin|un)?\b|\bteklif ver"
    r"|alisverisi tamamla|\bsepeti onayla|\bonayla ve bitir|\bhavale"
    r"|\bpara (?:gonder|yatir|cek)|\btransferi? (?:et|yap|onayla)|\bbahis (?:yap|oyna)"
    r"|\b(?:eft|fast)\b.*\b(?:yap|gonder|onayla)"
    r"|(?<!how to )(?<!where to )(?<!best )\bbuy\b(?! box)"
    r"|(?<!equal )(?<!home )\bpay\b(?! (?:period|grade|rate|stub|scale))"
    r"|\bpurchase\b(?! (?:history|orders?\b|date|protection))|(?<!self-)\bcheckout\b(?! (?:date|time))"
    r"|\bcheck out\b(?! (?:our|the|this|these|my|how|what|all)\b)"
    r"|\b(?:complete|confirm) (?:your |my |the )?(?:purchase|booking|reservation|bid|bet|transfer)\b"
    r"|^(?:i.?ll )?reserve(?: now)?$"
    r"|\b(?:make|send|authorize|continue to) (?:a |your |the )?(?:payment|donation)\b"
    r"|\b(?:continue|check ?out) with paypal|\bgive now\b|^renew$"
    r"|\brenew (?:now|(?:my |your )?(?:subscription|membership|plan))\b"
    r"|\bupgrade (?:now|to (?:premium|pro|plus))\b|\b(?:get|go|join|try) (?:premium|prime|pro"
    r"|plus)\b(?! tips)"
    r"|\btry (?:it )?(?:for )?free\b|\b(?:start|activate) (?:my |your )?subscription\b|\bbecome a member\b"
    r"|\bplace (?:a |your |my )?bet\b|\bbet now\b|\badd (?:funds|money)\b|\bwire transfer\b|\bget tickets\b"
    r"|^(?:top.?up|deposit|withdraw|transfer|rent)(?: now)?$"
    r"|\b(?:place|complete|confirm|submit)(?: (?:your|my|the))? order\b"
    r"|\b(?:confirm|submit|complete|make a|proceed to) payment\b|\bplace (?:a |your )?bid\b|\bbid now\b"
    r"|\b(?:order|book) now\b|\bsend money|\btransfer (?:money|funds)|\bsubscribe\b(?! to calendar)"
    r"|\bdonate\b"
    r"|(?:uyeli|aboneli)\w* (?:baslat|yenile)|\bpremium\S*(?: uyelige)? gec|\bbiletin?i al(?:in)?\b"
    r"|\bstart (?:membership|(?:your |my )?(?:free )?trial)" + words.SPENDS
)
_SUBSCRIBES = re.compile(r"\babone ol\w*|\bsubscribe\b" + words.SUBSCRIBES)
# Onay kutusunun, "Evet"in geri dönüşü olmadığını söyleyen yazısı
_FOR_GOOD = re.compile(
    r"kalici olarak|\bpermanently|\bforever\b|\bfor good\b|\birreversibl|\bdata will be lost"
    r"|\b(?:cannot|can not|can.?t) (?:be undone|undo|be recovered)\b"
    r"|bicimlendir\w*.{0,200}\bsil|\bformatting\b.{0,200}\berase" + words.FOR_GOOD
)
_CANCELS = re.compile(rf"(?:hayir|iptal|vazgec|kapat|no|cancel|close(?! without){words.CANCELS})\b")
_ONLY_HELPS = re.compile(rf"(?:gozat|browse|yardim|help{words.ONLY_HELPS})\b")
_LASTING = re.compile(
    r"\bsil(?:in|me)?\b|\bkaldir|\bgonder|\bsifirla|\bbicimlendir|\bpaylas|\byayinla|\bkaydetme\b|\bbosalt"
    r"|\bdelete\b(?! key)|\bremove\b(?! filters?\b)|\buninstall|\bsend\b(?! (?:to back|backward|feedback))"
    r"|\breset\b(?! (?:zoom|view|filters?)\b)|^format\b(?! (?:painter|cells?|text|as|shape|picture))"
    r"|\bformat at|\bshare\b(?! price)|\bpublish\b|\bdiscard|don.t save|\bclose without saving\b"
    r"|\b(?:deactivate|unpublish|unsubscribe|overwrite|wipe)\b|^(?:post|tweet)(?: now| reply)?$"
    r"|\bclear (?:all|history|(?:all |browsing )?data)\b|\bempty (?:the )?(?:trash|recycle bin)\b"
    r"|\brestore (?:default|factory)|\bmove to (?:the )?(?:trash|recycle bin)\b|\brevoke access\b"
    r"|\bdisable (?:my |your )?account\b|\bleave group\b"
    r"|\bcancel (?:my |your |the )?(?:reservation|appointment|plan|trial|flight|registration)\b"
    r"|\berase\b|(?:hesab|uyeli|aboneli|randevu|rezervasyon|siparis)\w* (?:kapat|iptal)"
    r"|\bclose (?:my )?account"
    r"|\bcancel (?:my |your )?(?:account|order|membership|subscription|booking)" + words.LASTING
)
# İçeriğini başkalarının yazdığı pencereler: web sayfası, posta, sohbet
_WEB_PROGRAMS = re.compile(
    r"(chrome|msedge|firefox|opera|brave|vivaldi|browser|iexplore|outlook|olk|hxoutlook|thunderbird|discord"
    r"|telegram|whatsapp\w*|slack|teams|ms-teams|zoom|signal|skype|viber|wechat|line|steam|steamwebhelper"
    r"|phoneexperiencehost)(\.root)?\.exe"
)
_LEAVE_IT = later(
    "Doti bunu yazmaz, başka yoldan da deneme. Kullanıcıya bu alanı kendisinin doldurması gerektiğini söyle."
)
_WEB_CLASSES = ("Chrome_WidgetWin", "MozillaWindowClass")
_SEARCH_FIELD = re.compile(r"\bara\b|\bara(?:ma|t|y[ia]|dig)|\bsearch" + words.SEARCH_FIELD)
_FILE_NAME = re.compile(r"\bdosya ad|\bfile ?name" + words.FILE_NAME)
_FOLDER = re.compile(r"\bklasor\b|\bfolder\b" + words.FOLDER)
_PICKS_FOLDER = re.compile(r"klasor\w* sec|select folder" + words.PICKS_FOLDER)
_ADDRESS_BAR = re.compile(r"\badres cubugu|\baddress bar" + words.ADDRESS_BAR)
_ADDRESS = re.compile(r"\badres|\baddress" + words.ADDRESS)


def is_foreign(window: Window) -> bool:
    """Pencerede yazanlar başkasının sözü olabilir: web sayfası, posta, mesaj."""
    return is_web_program(window.program) or window.class_name.startswith(_WEB_CLASSES)


def is_window_of(window: Window, program: str) -> bool:
    """explorer.exe'nin kopyalama ve özellikler kutuları ile Denetim Masası klasör penceresi değildir."""
    is_panel = fold(window.title).startswith(("denetim masasi", *words.CONTROL_PANELS))
    is_folder = window.class_name == "CabinetWClass" and not is_panel
    return window.program == program and (is_folder or program != "explorer.exe")


def is_web_program(program: str) -> bool:
    return bool(_WEB_PROGRAMS.fullmatch(program))


def is_file_view(window: Window) -> bool:
    """Dosya Gezgini ya da bir programın aç/kaydet kutusu: ikisinde de dosya silinir, program çalışır."""
    return window.program == "explorer.exe" or window.class_name == "#32770"


def steady(title: str) -> str:
    """Soru açıkken kendiliğinden değişmeyen başlık; yoksa her yeni mesaj onayı geçersiz kılardı."""
    title = _INVISIBLE.sub("", title)
    return " ".join(_RESTLESS.sub("", title).split()) or title


def plain(name: str) -> str:
    """Desenlerin baktığı ad. Klasik düğmeler kısayol harfini & ile gösterir: ``S&atın al``."""
    return fold(name.replace("&", ""))


def secret_name(field: str) -> str:
    """Alanın adı parola ya da ödeme bilgisi istiyorsa türü, yoksa boş."""
    name = fold(field)
    if _PASSWORD_FIELD.search(name):
        return t("parola alanı")
    return t("ödeme bilgisi") if _PAYMENT_FIELD.search(name) else ""


def refuse_typed(text: str, field: str, *, strange: bool) -> None:
    """``strange``: yazıyı başkası da görebilir (web sayfası); alanın adına bakmadan kart numarası aranır."""
    if kind := secret_name(field) or (t("ödeme bilgisi") if strange and is_card(text) else ""):
        raise ToolError(t("Bu bir {kind}. {leave_it}", kind=kind, leave_it=t(_LEAVE_IT)))


def refuse_secret(text: str, field: str, window: Window, *, known: bool = True) -> None:
    """Parola, ödeme bilgisi ve komut yazılmaz. ``known``: yazının gideceği alanın adı biliniyor."""
    refuse_typed(text, field, strange=not known or is_foreign(window))
    name = fold(field)
    hidden_terminal = not known and _EDITORS.fullmatch(window.program)
    if _COMMAND_FIELD.search(name) or is_run_dialog(window) or hidden_terminal:
        raise ToolError(
            t("Buraya yazılan şey komut olarak çalışır. Komut için komut_calistir aracını kullan.")
        )
    # Oraya yazılan komut çalıştırılır. Ağ yoluna bakmak bile o sunucuya bağlanmak olurdu.
    folder = text.strip()
    if folder and is_address_bar(field, window) and not (_LOCAL_PATH.match(folder) and Path(folder).is_dir()):
        raise ToolError(t("Adres çubuğuna yalnızca var olan bir klasörün tam yolu yazılır."))


def refuse_field(text: str, element: Element, window: Window, *, seen: bool) -> None:
    """``seen``: öğe yalnızca görüntüde bulundu; türü ve gerçek adı bilinmiyor."""
    refuse_secret(text, "parola" if element.password else element.name, window, known=not seen)
    if element.role is Role.SLIDER:
        if not _NUMBER.fullmatch(text):
            raise ToolError(t("Kaydırıcıya yalnızca sayı yazılır, ör. 30."))
    elif element.role not in TYPABLE and not seen:
        raise ToolError(
            t("Bu öğe ({role}) yazı alanı değil. Yazı alanının numarasını ver.", role=t(element.role))
        )


def is_address_bar(field: str, window: Window) -> bool:
    if window.class_name == "#32770":  # sıradan kutularda "E-posta adresi" gibi alanlar olur
        return bool(_ADDRESS_BAR.search(fold(field)))
    return window.program == "explorer.exe" and asks_address(field)


def asks_address(field: str) -> bool:
    return bool(_ADDRESS.search(fold(field)))


def is_path_field(name: str) -> bool:
    """Aç/Kaydet kutusunda dosyanın ya da klasörün yazıldığı alan."""
    return bool(_FILE_NAME.search(fold(name)) or _FOLDER.search(fold(name)))


def path_fields(elements: Iterable[Element]) -> list[Element]:
    """Kutunun düğmesine basınca kullanılacak yolun durduğu alanlar.

    Klasör alanı yalnızca klasör seçme kutusunda sayılır; ayar kutularında "Geçici klasör" gibi alanlar olur.
    """
    elements = list(elements)
    picks = any(e.role is Role.BUTTON and _PICKS_FOLDER.match(plain(e.name)) for e in elements)
    is_wanted = is_path_field if picks else lambda name: bool(_FILE_NAME.search(fold(name)))
    return [e for e in elements if e.role in TYPABLE and is_wanted(e.name)]


def may_commit(button: str) -> bool:
    """Dosya kutusunun bu düğmesi yazılı yolu kullanabilir mi? Programlar düğmeye kendi adını verebilir."""
    return not (_CANCELS.match(plain(button)) or _ONLY_HELPS.match(plain(button)))


def may_send_form(field: str, buttons: Iterable[str]) -> bool:
    """Alandaki Enter, web formunun ya da kutunun para harcatan düğmesine basmış olur mu?

    Arama kutusu ve adres çubuğu kendi işini yapar. "Abone ol" bir formun düğmesi değildir.
    """
    names = (_SUBSCRIBES.sub("", plain(button)) for button in buttons)
    return not _SEARCH_FIELD.search(fold(field)) and any(map(_SPENDS.search, names))


def confirms_loss(button: str, texts: Iterable[str]) -> bool:
    """Kutunun yazısı geri dönüşü olmayan bir işi anlatıyorsa, vazgeçmeyen her düğme onu onaylar."""
    return not _CANCELS.match(plain(button)) and any(_FOR_GOOD.search(fold(text)) for text in texts)


def is_run_dialog(window: Window) -> bool:
    return window.class_name == "#32770" and fold(window.title) in _RUN_DIALOGS


def is_card(text: str) -> bool:
    return without_cards(text) != text


def without_cards(text: str) -> str:
    def hide(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match[0])
        doubled = (int(d) * (2 if i % 2 else 1) for i, d in enumerate(reversed(digits)))
        is_valid = sum(n - 9 if n > 9 else n for n in doubled) % 10 == 0
        return "•••" if is_valid else match[0]

    return _CARD_NUMBER.sub(hide, text)


def button_risk(name: str) -> tuple[str, bool]:
    """Düğmenin yalnızca adına bakar; bkz. ``risk_of``."""
    name = plain(name)
    if _SPENDS.search(name):
        return t("Bu düğme para harcayabilir ya da ödeme başlatabilir."), True
    return (t("Bu düğme geri alınamayan bir iş yapabilir."), False) if _LASTING.search(name) else ("", False)


def risk_of(
    window: Window, name: str = "", keys: str = "", *, role: Role = Role.BUTTON, opens: bool = False
) -> tuple[str, bool]:
    """(neden, ağır mı): kayıtlı izin olsa da sorulacak işlemler. Ağır olan her modda sorulur.

    ``keys``: ``parse_keys``in adlarıyla, ``shift+delete`` gibi.
    """
    name, files = plain(name), is_file_view(window)
    is_file = files and role in (Role.ITEM, Role.TREE)  # adı bir iş değil, dosyanın adıdır
    deletes = files and re.search(r"\bdelete\b|^ctrl\+d$", keys)
    reason, grave = ("", False) if is_file else button_risk(name)
    lasting = bool(reason) and not grave
    if grave:
        return reason, True
    if what := _SECURITY.get(window.program):
        return t("Bu pencere {what}; değişiklik bilgisayarın güvenliğini etkileyebilir.", what=t(what)), True
    if deletes and "shift" in keys:
        return t("Shift+Delete seçili dosyaları geri dönüşümsüz siler."), True
    in_bin = files and _BIN.search(fold(window.title)) and (deletes or lasting)
    if in_bin or (files and not is_file and _DESTROYS.search(name)):
        return t("Bu iş dosyaları geri dönüşümsüz siler."), True
    if deletes:
        return t("Bu tuş seçili dosyaları siler."), False
    if opens and _PROGRAM_FILE.search(name):
        return t("Açılacak dosya bir program ya da betik; açılınca çalışır."), False
    # Kutunun Aç düğmesi dosyayı programa verir, menüsündeki Aç ise çalıştırır.
    launches = name in {"ac", "open", *words.OPENS} and (window.class_name != "#32770" or role is Role.MENU)
    if files and not is_file and (_RUNS.search(name) or launches):
        return t("Bu, seçili dosyayı açar; dosya bir programsa çalışır."), False
    return reason, False
