"""Araç sözleşmesi.

Bir araç iki adımda çalışır: ``describe`` ne yapacağını *hiçbir şeyi değiştirmeden* anlatır,
izin motoru buna bakıp karar verir, ancak izin çıkarsa ``run`` çalışır.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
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


@dataclass(frozen=True, slots=True)
class Action:
    """İzin motorunun gördüğü tek bir etki.

    ``target``: dosyada mutlak ve çözülmüş yol, komutta komutun tamamı, uygulamada adı/yolu.
    """

    kind: ActionKind
    target: str
    summary: str  # onay penceresinde tek satır, Türkçe
    detail: str = ""  # onay penceresinde gösterilecek içerik (fark, komut, metin)
    cwd: Path | None = None  # komutun çalışacağı klasör; göreli yollar buna göre denetlenir
    recursive: bool = False  # etki alt klasörleri de kapsıyor (arama, klasör taşıma/silme)
    filtered: bool = False  # araç alt öğeleri tek tek ``ToolContext.may_read`` ile kendisi eliyor
    offline: bool = False  # sayfa bellekte duruyor, internete çıkılmayacak


@dataclass(slots=True)
class ToolContext:
    cwd: Path
    undo: UndoStore
    session_id: str = ""
    # Sorulmadan okunabilir mi? Ajan bunu izin motoruna bağlar.
    may_read: Callable[[Path], bool] = lambda _path: True
    removed: set[Path] = field(default_factory=set)  # bu oturumda silinen ve taşınan öğelerin eski yolları
    found_by: dict[str, str] = field(default_factory=dict)  # aramada çıkan adres → aranan sözcükler
    # İstenen adres (ikinci) bu adrese (birinci) yönlendirebilir mi?
    may_visit: Callable[[str, str], bool] = lambda _url, _source: True
    spelled: Callable[[str], str] = lambda url: url  # bilinen sayfanın ilk görülen yazılışı
    failed: dict[str, str] = field(default_factory=dict)  # bu istekte açılamayan sayfa → hatası
    opened: dict[str, str] = field(default_factory=dict)  # bu istekte okunan sayfalar: istenen → varılan
    # Kaynak yazması bu istekte hatırlatılan dosya → o sırada okunmuş sayfa sayısı
    reminded: dict[Path, int] = field(default_factory=dict)


@dataclass(slots=True)
class ToolResult:
    text: str  # modele dönen, doğrulanmış sonuç
    is_error: bool = False
    images: list[Image] = field(default_factory=list)
    untrusted: bool = False  # web gibi dış kaynaktan gelen içerik
    links: list[str] = field(default_factory=list)  # arama sonuçları
    shown_links: list[str] = field(default_factory=list)  # açılan sayfa ve web içeriğinde yazan adresler
    quoted: bool = False  # metin, dosya ya da komut çıktısı gibi başkasının yazdığı içerik taşıyor


class ToolError(Exception):
    """Beklenen hata. Mesaj modele gider: neyin yanlış olduğunu ve ne yapacağını söylemeli."""


class Tool[A: BaseModel](ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    args_model: type[A]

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


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools or []:
            self.add(tool)

    def add(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"araç adı iki kez kullanıldı: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def specs(self) -> list[ToolSpec]:
        return [t.spec() for t in self._tools.values()]
