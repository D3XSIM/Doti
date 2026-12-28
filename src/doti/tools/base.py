"""Araç sözleşmesi.

Bir araç iki adımda çalışır: ``describe`` ne yapacağını *hiçbir şeyi değiştirmeden* anlatır,
izin motoru buna bakıp karar verir, ancak izin çıkarsa ``run`` çalışır.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel

from doti.core.language import later, t, with_folder_names
from doti.core.messages import Image
from doti.providers.base import ToolSpec

if TYPE_CHECKING:
    from doti.core.undo import UndoStore


class ActionKind(StrEnum):
    """Değerler aynı zamanda izin kuralı adlarıdır: ``Yaz(Masaüstü/**)``."""

    READ = later("Oku")
    SEARCH = later("Ara")  # internet araması / sayfa okuma
    WRITE = later("Yaz")
    DELETE = later("Sil")
    APP = later("Uygulama")
    COMMAND = later("Komut")
    INPUT = later("Kontrol")  # fare, klavye, form
    SCREEN = later("Ekran")  # pencere içeriğini ve ekran görüntüsünü okuma
    MCP = later("Mcp")  # kullanıcının bağladığı MCP sunucusundaki araç
    MEMORY = later("Hafıza")  # sonraki sohbetlerde de görülecek not
    TASK = later("Görev")  # Windows'un sonra kendiliğinden başlatacağı iş


# Doti'nin koyduğu hedef adları. Kurallar her dilde aynı kalsın diye hedefte Türkçe durur, ekranda çevrilir.
OWN_TARGETS = frozenset(
    (
        *(later("Hesap Makinesi"), later("Not Defteri"), later("Ayarlar"), later("Dosya Gezgini")),
        *(later("Bu Bilgisayar"), later("Görev Yöneticisi"), later("Denetim Masası")),
        *(later("Windows Hakkında"), later("Sistem Bilgisi"), later("Varsayılan tarayıcı")),
        *(later("önceki sayfa"), later("sekme listesi"), later("pencere listesi")),
    )
)


def own_name(target: str) -> str:
    """Hedefin ekranda görünen adı; başkasının koyduğu ad aynen kalır."""
    return t(target) if target in OWN_TARGETS else target


@dataclass(frozen=True, slots=True)
class Action:
    """İzin motorunun gördüğü tek bir etki.

    ``target``: dosyada mutlak ve çözülmüş yol, komutta komutun tamamı, uygulamada adı/yolu, ekran ve
    kontrolde ``program.exe: pencere ya da öğe``, web sayfasında ``site.com: başlık: öğe``, MCP aracında
    ``sunucu: araç alan=değer ...``.
    """

    kind: ActionKind
    target: str
    summary: str  # onay penceresinde tek satır
    detail: str = ""  # onay penceresinde gösterilecek içerik (fark, komut, metin)
    cwd: Path | None = None  # komutun çalışacağı klasör; göreli yollar buna göre denetlenir
    recursive: bool = False  # etki alt klasörleri de kapsıyor (arama, klasör taşıma/silme)
    filtered: bool = False  # araç alt öğeleri tek tek ``ToolContext.may_read`` ile kendisi eliyor
    offline: bool = False  # sayfa bellekte duruyor, internete çıkılmayacak
    risk: str = ""  # doluysa kayıtlı kural yetmez, bu nedenle yeniden sorulur
    grave: bool = False  # ``risk`` "İzinleri atla" modunda da sorulacak kadar ağır
    waiting: bool = (
        False  # hedefi model vermedi, kutuda hazır yazıyordu; adını kullanıcının vermesi beklenmez
    )
    beside: str = ""  # sayfada öğenin yanında yazan; geri sayım gibi kendiliğinden değişebilir
    page: str = ""  # öğenin bulunduğu sayfanın sitesi; çerçevede hedeftekinden başkadır
    opens: bool = False  # komut değil; açılınca çalışan bir dosya
    # MCP sunucusu bu aracın hiçbir şeyi değiştirmediğini söylüyor; hafızada ise eski sohbetlere bakılıyor
    only_reads: bool = False


@dataclass(slots=True)
class ToolContext:
    cwd: Path
    undo: UndoStore
    session_id: str = ""
    # Sorulmadan okunabilir mi? Ajan bunu izin motoruna bağlar.
    may_read: Callable[[Path], bool] = lambda _path: True
    # Reddetme kuralı bu yola yazmayı engellemiyor mu? İndirilen dosyanın adını site verir.
    may_write: Callable[[Path], bool] = lambda _path: True
    removed: set[Path] = field(default_factory=set)  # bu oturumda silinen ve taşınan öğelerin eski yolları
    found_by: dict[str, str] = field(default_factory=dict)  # aramada çıkan adres → aranan sözcükler
    # İstenen adres (ikinci) bu adrese (birinci) yönlendirebilir mi?
    may_visit: Callable[[str, str], bool] = lambda _url, _source: True
    spelled: Callable[[str], str] = lambda url: url  # bilinen sayfanın ilk görülen yazılışı
    failed: dict[str, str] = field(default_factory=dict)  # bu istekte açılamayan sayfa → hatası
    opened: dict[str, str] = field(default_factory=dict)  # bu istekte okunan sayfalar: istenen → varılan
    # Kaynak yazması bu istekte hatırlatılan dosya → o sırada okunmuş sayfa sayısı
    reminded: dict[Path, int] = field(default_factory=dict)
    # Araç setini açar; modele gidecek açıklamayı döndürür. Bilinmeyen sette ``ToolError``.
    open_set: Callable[[str], Awaitable[str]] | None = None
    # Görüntüde tarif edilen şeyin kutusu (0-1000 arası x1, y1, x2, y2); görünmüyorsa ``None``.
    locate: Callable[[Image, str], Awaitable[tuple[float, float, float, float] | None]] | None = None
    can_stop: bool = False  # Ctrl+Alt+Esc dinleniyor; dinlenmiyorsa fare ve klavye kullanılmaz
    enable_vision: Callable[[], Awaitable[bool]] | None = None  # model resim görebilir hâle getirilir
    # "program: başlık" sorulmadan okunabilir mi, başlığı söylenebilir mi; "program: başlık: öğe" yasak
    # değil mi? Ajan izne bağlar.
    may_see: Callable[[str], bool] = lambda _window: True
    may_name: Callable[[str], bool] = lambda _window: True
    may_press: Callable[[str], bool] = lambda _element: True
    only_reads: Callable[[], bool] = lambda: False  # plan modu
    holds_local_only: Callable[[], bool] = lambda: False  # sohbete "yalnızca yerel" içerik girmiş olabilir
    # Saklanan sohbet (izin durumu ve klasörü) bu modele gösterilebilir mi?
    may_recall: Callable[[dict[str, Any], Path], bool] = lambda _state, _folder: True
    # Ondan alınan yazı bu sohbete giriyor: oradaki kısıtlar da gelir.
    take_over: Callable[[dict[str, Any], Path, str], None] = lambda _state, _folder, _text: None
    this_chat: Callable[[], list[dict[str, Any]]] = list  # açık sohbette bu istekten önce konuşulanlar
    in_cloud: Callable[[], bool] = lambda: False  # açık model bir bulut modeli
    # İşi temiz bağlamda, yalnızca okuyan bir yardımcıya yaptırır; yardımcının son cevabını döndürür.
    delegate: Callable[[str], Awaitable[str]] | None = None
    # Kullanıcı çalışma klasörünü andı mı? Model onu sistem mesajında da görür.
    meant_here: Callable[[Path], bool] = lambda _cwd: True
    # uygulama_ac'ın açtığı, henüz kullanılmamış pencere; görülemediyse 0. Liste, çünkü bağlamın kopyaları da
    # görmeli.
    new_windows: list[int] = field(default_factory=list)
    step: tuple[int, int] = (0, 0)  # kaçıncı istek, modelin o istekteki kaçıncı mesajı
    # Kullanıcının bu istekte adını andığı, henüz açılmamış MCP sunucusu
    named_server: Callable[[], str] = lambda: ""
    # Kullanıcı bu istekte bir şeyin hatırlanmasını ya da unutulmasını istedi mi?
    wants_memory: Callable[[], bool] = lambda: True
    # Not silindi ya da (True) üstüne yazıldı: eski mesajlardan yeniden not edilmesin
    note_gone: Callable[[str, bool], None] = lambda _text, _replaced: None


@dataclass(slots=True)
class ToolResult:
    text: str  # modele dönen, doğrulanmış sonuç
    is_error: bool = False
    images: list[Image] = field(default_factory=list)
    untrusted: bool = False  # web gibi dış kaynaktan gelen içerik
    links: list[str] = field(default_factory=list)  # arama sonuçları
    shown_links: list[str] = field(default_factory=list)  # açılan sayfa ve web içeriğinde yazan adresler
    asks_again: bool = False  # hata değil, modelin yinelemesi beklenen ret
    # Tarayıcıda okunan sitenin adı. Orada oturum açık olabilir: sayfa, öteki sitelere karşı özeldir.
    site: str = ""
    quoted: bool = False  # metin, dosya ya da komut çıktısı gibi başkasının yazdığı içerik taşıyor


class ToolError(Exception):
    """Beklenen hata. Mesaj modele gider: neyin yanlış olduğunu ve ne yapacağını söylemeli."""


class AskAgain(ToolError):
    """Çağrı yanlış değil; model emin olsun diye bir kez geri çevrildi. Hatalı çağrı sayılmaz."""


class Tool[A: BaseModel](ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    args_model: type[A]
    # Aynı çağrı üst üste anlamlı olabilir (hesap makinesinde 5, 5, 5); sonucu değiştikçe döngü sayılmaz.
    repeatable: ClassVar[bool] = False

    @abstractmethod
    def describe(self, args: A, ctx: ToolContext) -> list[Action]:
        """Çağrının bütün etkileri. Yan etkisi yoktur; yol çözülemezse ``ToolError`` atar."""

    @abstractmethod
    async def run(self, args: A, ctx: ToolContext) -> ToolResult: ...

    def spec(self) -> ToolSpec:
        schema = self.args_model.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
            if "description" in prop:
                prop["description"] = with_folder_names(prop["description"])
        schema.setdefault("properties", {})
        return ToolSpec(self.name, self.description, schema)


@dataclass(frozen=True, slots=True)
class ToolSet:
    """Her istekte gönderilmeyen, ``arac_seti_ac`` ile açılan araçlar."""

    name: str
    guide: str | Callable[[], str]  # set açılınca modele giden kullanım bilgisi
    tools: Sequence[Tool]
    forget: Callable[[], None] = lambda: None  # yeni sohbette önceki sohbetten kalanı siler
    purpose: str = ""  # modelin seti seçerken gördüğü açıklama
    connect: Callable[[], Awaitable[None]] | None = None  # açılmadan önce ``tools`` listesini doldurur


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        self._sets: dict[str, ToolSet] = {}
        for tool in tools or []:
            self.add(tool)

    def add(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(t("araç adı iki kez kullanıldı: {name}", name=tool.name))
        self._tools[tool.name] = tool

    def add_set(self, tool_set: ToolSet) -> None:
        if tool_set.name in self._sets:
            raise ValueError(t("araç seti adı iki kez kullanıldı: {name}", name=tool_set.name))
        self._sets[tool_set.name] = tool_set

    def open_set(self, name: str) -> str:
        """Setin araçlarını modele açar ve nasıl kullanılacağını döndürür; açıksa yalnızca açıklar."""
        tool_set = self._find_set(name)
        for tool in tool_set.tools:
            self._tools.setdefault(tool.name, tool)
        return tool_set.guide if isinstance(tool_set.guide, str) else tool_set.guide()

    async def connect_set(self, name: str) -> bool:
        """Setin araçları başka bir programdan geliyorsa ona bağlanır ve ``True`` döndürür."""
        if connect := self._find_set(name).connect:
            await connect()
        return connect is not None

    def _find_set(self, name: str) -> ToolSet:
        if name not in self._sets:
            raise ToolError(
                t(
                    "{name!r} adında araç seti yok. Setler: {sets}",
                    name=name,
                    sets=", ".join(self._sets) or "-",
                )
            )
        return self._sets[name]

    def sets(self) -> list[ToolSet]:
        return list(self._sets.values())

    def waiting_servers(self) -> list[str]:
        """Bağlanmamış ya da bağlanıp açılmamış MCP sunucuları."""
        waiting = (s for s in self._sets.values() if not any(t.name in self._tools for t in s.tools))
        return [s.name for s in waiting if s.connect]

    def close_sets(self) -> None:
        for tool_set in self._sets.values():
            tool_set.forget()
            for tool in tool_set.tools:
                self._tools.pop(tool.name, None)

    def set_of(self, tool_name: str) -> str:
        """Bu araç henüz açılmamış bir setteyse setin adı, yoksa boş."""

        def has(s: ToolSet) -> bool:  # bağlanmamış sunucunun araçları henüz bilinmez
            unknown = s.connect and not s.tools and tool_name.startswith(f"mcp_{s.name}_")
            return bool(unknown) or any(t.name == tool_name for t in s.tools)

        sets = sorted(filter(has, self._sets.values()), key=lambda s: -len(s.name))
        return next((s.name for s in sets if tool_name not in self._tools), "")

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def specs(self) -> list[ToolSpec]:
        return [t.spec() for t in self._tools.values()]
