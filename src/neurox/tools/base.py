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
from typing import TYPE_CHECKING, ClassVar

from pydantic import BaseModel

from neurox.core.messages import Image
from neurox.providers.base import ToolSpec

if TYPE_CHECKING:
    from neurox.core.undo import UndoStore


class ActionKind(StrEnum):
    """Değerler aynı zamanda izin kuralı adlarıdır: ``Yaz(Masaüstü/**)``."""

    READ = "Oku"
    SEARCH = "Ara"  # internet araması / sayfa okuma
    WRITE = "Yaz"
    DELETE = "Sil"
    APP = "Uygulama"
    COMMAND = "Komut"
    INPUT = "Kontrol"  # fare, klavye, form
    SCREEN = "Ekran"  # pencere içeriğini ve ekran görüntüsünü okuma


@dataclass(frozen=True, slots=True)
class Action:
    """İzin motorunun gördüğü tek bir etki.

    ``target``: dosyada mutlak ve çözülmüş yol, komutta komutun tamamı, uygulamada adı/yolu, ekran ve
    kontrolde ``program.exe: pencere ya da öğe``, web sayfasında ``site.com: başlık: öğe``.
    """

    kind: ActionKind
    target: str
    summary: str  # onay penceresinde tek satır, Türkçe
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
    open_set: Callable[[str], str] = lambda _name: ""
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
    # Kullanıcı çalışma klasörünü andı mı? Model onu sistem mesajında da görür.
    meant_here: Callable[[Path], bool] = lambda _cwd: True
    # uygulama_ac'ın açtığı, henüz kullanılmamış pencere; görülemediyse 0. Liste, çünkü bağlamın kopyaları da
    # görmeli.
    new_windows: list[int] = field(default_factory=list)
    step: tuple[int, int] = (0, 0)  # kaçıncı istek, modelin o istekteki kaçıncı mesajı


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
        schema.setdefault("properties", {})
        return ToolSpec(self.name, self.description, schema)


@dataclass(frozen=True, slots=True)
class ToolSet:
    """Her istekte gönderilmeyen, ``arac_seti_ac`` ile açılan araçlar."""

    name: str
    guide: str  # set açılınca modele giden kullanım bilgisi
    tools: Sequence[Tool]
    forget: Callable[[], None] = lambda: None  # yeni sohbette önceki sohbetten kalanı siler


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        self._sets: dict[str, ToolSet] = {}
        for tool in tools or []:
            self.add(tool)

    def add(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"araç adı iki kez kullanıldı: {tool.name}")
        self._tools[tool.name] = tool

    def add_set(self, tool_set: ToolSet) -> None:
        self._sets[tool_set.name] = tool_set

    def open_set(self, name: str) -> str:
        """Setin araçlarını modele açar ve nasıl kullanılacağını döndürür; açıksa yalnızca açıklar."""
        if name not in self._sets:
            raise ToolError(f"{name!r} adında araç seti yok. Setler: {', '.join(self._sets) or 'yok'}")
        for tool in self._sets[name].tools:
            self._tools.setdefault(tool.name, tool)
        return self._sets[name].guide

    def close_sets(self) -> None:
        for tool_set in self._sets.values():
            tool_set.forget()
            for tool in tool_set.tools:
                self._tools.pop(tool.name, None)

    def set_of(self, tool_name: str) -> str:
        """Bu araç henüz açılmamış bir setteyse setin adı, yoksa boş."""
        sets = (s for s in self._sets.values() if any(t.name == tool_name for t in s.tools))
        return next((s.name for s in sets if tool_name not in self._tools), "")

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def specs(self) -> list[ToolSpec]:
        return [t.spec() for t in self._tools.values()]
