"""Masaüstü araç seti: pencereleri okuma, numarayla tıklama ve yazma. İş ``desktop/session.py``'dedir."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

from neurox.desktop.rules import is_foreign, refuse_field, refuse_secret, risk_of
from neurox.desktop.session import Button, Desktop, Direction, Outcome
from neurox.desktop.types import Halted, Window
from neurox.tools._job import finish_in_thread
from neurox.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult, ToolSet

_WINDOW = Field("", description="Pencerenin başlığından bir parça. Boş: öndeki ya da en son kullanılan")
_GUIDE = """Masaüstü araçları açıldı: pencereler, ekrani_oku, tikla, yaz, tus, kaydir, ekran_goruntusu.
Nasıl çalışılır:
1. Program açık değilse uygulama_ac ile aç.
2. ekrani_oku penceredeki düğmeleri, alanları ve yazıları numarayla listeler.
3. tikla, yaz ve kaydir bu numaraları kullanır. Her işlemin sonucunda neyin değiştiği yazar; numaralar aynı \
kalır, her adımda yeniden okuman gerekmez.
4. Aradığın listede yoksa ekrani_oku(ara="...") dene, sonra ekran_goruntusu(bul="...").
Klavyeyle yapılabilen işte tus ve yaz daha kısadır (hesap makinesine yaz(metin="12*5=") gibi).
Dosya, komut ve web işlerini yine kendi araçlarıyla yap. Parola ve ödeme alanlarını kullanıcıya bırak.
İşin bittiğini ancak sonuçta gördüğünde söyle."""


class OpenSetArgs(BaseModel):
    set: Literal["masaustu"] = Field(description="masaustu: açık programlarda tıklama, yazma, ekranı okuma")


class OpenSetTool(Tool[OpenSetArgs]):
    name = "arac_seti_ac"
    description = (
        "Ek araçları açar. Bir programın penceresinde düğmeye basmak, yazı yazmak, ayar değiştirmek ya da "
        "ekranda ne olduğuna bakmak gerekiyorsa önce bunu çağır. Dosya ve web işleri için gerekmez."
    )
    args_model = OpenSetArgs

    def describe(self, args: OpenSetArgs, ctx: ToolContext) -> list[Action]:
        return []

    async def run(self, args: OpenSetArgs, ctx: ToolContext) -> ToolResult:
        return ToolResult(ctx.open_set(args.set))


class _DesktopTool[A: BaseModel](Tool[A]):
    def __init__(self, desktop: Desktop) -> None:
        self.desktop = desktop

    async def _do(self, work: Callable[[threading.Event], Outcome]) -> ToolResult:
        try:
            outcome = await finish_in_thread(work, lambda done: done.text)
        except Halted as halted:
            raise ToolError(f"{halted} İşlem yarım kalmış olabilir; ekrani_oku ile bak.") from None
        except (ValueError, OSError) as error:
            raise ToolError(str(error)) from None
        return self._result(outcome)

    def _result(self, outcome: Outcome) -> ToolResult:
        foreign = outcome.window is not None and is_foreign(outcome.window)
        images = [outcome.image] if outcome.image else []
        return ToolResult(outcome.text, images=images, untrusted=foreign, quoted=True)

    def _touch(self, window: Window, ctx: ToolContext) -> None:
        """Fare ve klavye yalnızca kullanıcı durdurabilecekken ve dokunulabilir pencerede kullanılır."""
        if not ctx.can_stop:
            raise ToolError(
                "Acil durdurma kısayolu (Ctrl+Alt+Esc) kurulamadığı için fare ve klavye kullanılmıyor; "
                "kısayolu başka bir program kullanıyor olabilir. Kullanıcıya bunu söyle."
            )
        self.desktop.check_touchable(window)


def _screen(window: Window, what: str) -> Action:
    return Action(ActionKind.SCREEN, f"{window.program}: {window.title}", f"{what}: {window.title}")


# --- okuma ----------------------------------------------------------------------------------


class WindowsArgs(BaseModel):
    one_getir: str = Field(
        "", description="Öne getirilecek pencerenin başlığından bir parça. Boş: yalnızca listele"
    )


class WindowsTool(_DesktopTool[WindowsArgs]):
    name = "pencereler"
    description = "Açık pencereleri listeler; istenirse birini öne getirir."
    args_model = WindowsArgs

    def describe(self, args: WindowsArgs, ctx: ToolContext) -> list[Action]:
        if not args.one_getir.strip():
            self.desktop.check_allowed()
            return [Action(ActionKind.SCREEN, "pencere listesi", "Açık pencereleri listele")]
        window = self.desktop.pick(args.one_getir)
        self._touch(window, ctx)
        target = f"{window.program}: {window.title}"
        return [Action(ActionKind.INPUT, target, f"Öne getir: {window.title}")]

    async def run(self, args: WindowsArgs, ctx: ToolContext) -> ToolResult:
        if args.one_getir.strip():
            return await self._do(lambda stop: self.desktop.bring_front(self.desktop.current(), stop))
        windows = await asyncio.to_thread(self.desktop.open_windows)
        marks = {
            w.handle: " (önde)" if w.front else " (simge durumunda)" if w.minimized else "" for w in windows
        }
        lines = [f"«{w.title}» ({w.program}){marks[w.handle]}" for w in windows]
        return ToolResult("\n".join(lines) or "Açık pencere yok.", quoted=True)


class LookArgs(BaseModel):
    pencere: str = _WINDOW
    ara: str = Field("", description="Yalnızca adında bu geçen öğeler. Boş: hepsi")


class LookTool(_DesktopTool[LookArgs]):
    name = "ekrani_oku"
    description = "Penceredeki düğmeleri, alanları ve yazıları numaralarıyla listeler."
    args_model = LookArgs
    repeatable = True

    def describe(self, args: LookArgs, ctx: ToolContext) -> list[Action]:
        return [_screen(self.desktop.pick(args.pencere), "Pencereyi oku")]

    async def run(self, args: LookArgs, ctx: ToolContext) -> ToolResult:
        def work(_stop: threading.Event) -> Outcome:
            window = self.desktop.current()
            return Outcome(self.desktop.look(window, args.ara), window)

        return await self._do(work)


class PhotoArgs(BaseModel):
    pencere: str = _WINDOW
    bul: str = Field(
        "",
        description="Görüntüde aranacak şey, ör. mavi Kaydet düğmesi. Numarası döner, tikla ile basılır",
    )


class PhotoTool(_DesktopTool[PhotoArgs]):
    name = "ekran_goruntusu"
    description = (
        "Pencerenin resmini gösterir ya da resimde bir şeyin yerini bulur. Yavaştır; ekrani_oku yetmezse "
        "kullan."
    )
    args_model = PhotoArgs
    repeatable = True

    def describe(self, args: PhotoArgs, ctx: ToolContext) -> list[Action]:
        return [_screen(self.desktop.pick(args.pencere), "Ekran görüntüsü al")]

    async def run(self, args: PhotoArgs, ctx: ToolContext) -> ToolResult:
        if ctx.enable_vision is None or not await ctx.enable_vision():
            raise ToolError("Kullanılan model resim göremiyor. ekrani_oku ile devam et.")
        window = await asyncio.to_thread(self.desktop.current)
        picture, image = await asyncio.to_thread(self.desktop.photograph, window)
        what = args.bul.strip()
        if not what or ctx.locate is None:
            return self._result(Outcome(f"«{window.title}» penceresinin görüntüsü ekte.", window, image))
        values = await ctx.locate(image, what)
        found = self.desktop.add_found(window, picture, what, values) if values else None
        if found is None:
            return ToolResult(
                f"«{what}» görüntüde bulunamadı. Başka türlü tarif et ya da kaydırıp yeniden bak.", True
            )
        return ToolResult(f"Bulundu: {found} «{what}». Basmak için tikla(no={found}).")


# --- işlem ----------------------------------------------------------------------------------


class ClickArgs(BaseModel):
    no: int = Field(description="ekrani_oku listesindeki numara")
    tur: Button = Field("sol", description="sol: bas/seç, cift: çift tıkla (öğeyi aç), sag: sağ tık menüsü")


class ClickTool(_DesktopTool[ClickArgs]):
    name = "tikla"
    description = "Numarası verilen öğeye basar. Ne değiştiğini döndürür."
    args_model = ClickArgs
    repeatable = True

    def describe(self, args: ClickArgs, ctx: ToolContext) -> list[Action]:
        item = self.desktop.item(args.no)
        self._touch(item.window, ctx)
        verb = {"sol": "Tıkla", "cift": "Çift tıkla", "sag": "Sağ tıkla"}[args.tur]
        risk, grave = risk_of(item.window, item.element.name, opens=args.tur == "cift")
        summary = f"{verb}: «{item.element.name}» ({item.element.role}, {item.window.title})"
        return [Action(ActionKind.INPUT, item.target, summary, risk=risk, grave=grave)]

    async def run(self, args: ClickArgs, ctx: ToolContext) -> ToolResult:
        return await self._do(lambda stop: self.desktop.press(args.no, args.tur, stop))


class TypeArgs(BaseModel):
    metin: str = Field(description="Yazılacak metin")
    no: int | None = Field(None, description="Yazı alanının numarası. Boş: klavye neredeyse oraya")
    temizle: bool = Field(False, description="Alandaki eski yazıyı sil. Yoksa sonuna eklenir")
    enter: bool = Field(False, description="Yazdıktan sonra Enter'a bas")


class TypeTool(_DesktopTool[TypeArgs]):
    name = "yaz"
    description = "Açık penceredeki alana yazı yazar. Dosya oluşturmak için değil, onun için dosya_yaz var."
    args_model = TypeArgs
    repeatable = True

    def describe(self, args: TypeArgs, ctx: ToolContext) -> list[Action]:
        if not args.metin:
            raise ToolError(
                "metin boş olamaz. Alanı boşaltmak için: tus(tuslar='ctrl+a'), sonra tus(tuslar='delete')."
            )
        item = self.desktop.item(args.no) if args.no is not None else None
        window = item.window if item else self.desktop.pick()
        self._touch(window, ctx)
        if item:
            refuse_field(args.metin, item.element, window, seen=item.picture is not None)
        else:
            refuse_secret(args.metin, "", window, known=False)
        where = f"«{item.element.name}» alanı, {window.title}" if item else window.title
        target = item.target if item else f"{window.program}: {window.title}"
        extra = (" (eskisi silinir)" if args.temizle else "") + (" ve Enter'a bas" if args.enter else "")
        risk, grave = risk_of(window)
        return [Action(ActionKind.INPUT, target, f"Yaz{extra}: {where}", args.metin, risk=risk, grave=grave)]

    async def run(self, args: TypeArgs, ctx: ToolContext) -> ToolResult:
        item = self.desktop.item(args.no) if args.no is not None else None

        def work(stop: threading.Event) -> Outcome:
            window = item.window if item else self.desktop.current()
            return self.desktop.write(args.metin, window, item, args.temizle, args.enter, stop)

        return await self._do(work)


class KeysArgs(BaseModel):
    tuslar: str = Field(description="Ör. enter, ctrl+s, alt+f4, aşağı")


class KeysTool(_DesktopTool[KeysArgs]):
    name = "tus"
    description = "Kullanılan pencerede bir tuşa ya da kısayola basar."
    args_model = KeysArgs
    repeatable = True

    def describe(self, args: KeysArgs, ctx: ToolContext) -> list[Action]:
        from neurox.desktop.input import parse_keys

        try:
            names = "+".join(key.name for key in parse_keys(args.tuslar))
        except ValueError as error:
            raise ToolError(str(error)) from None
        window = self.desktop.pick()
        self._touch(window, ctx)
        keys = " ".join(args.tuslar.lower().split())
        risk, grave = risk_of(window, keys=names)
        target = f"{window.program}: {window.title}"
        return [
            Action(ActionKind.INPUT, target, f"Tuşa bas: {keys} ({window.title})", risk=risk, grave=grave)
        ]

    async def run(self, args: KeysArgs, ctx: ToolContext) -> ToolResult:
        return await self._do(lambda stop: self.desktop.keys(args.tuslar, self.desktop.current(), stop))


class ScrollArgs(BaseModel):
    yon: Direction = Field("asagi", description="asagi ya da yukari")
    sayfa: int = Field(1, ge=1, le=10, description="Kaç sayfa")
    no: int | None = Field(None, description="Kaydırılacak listenin ya da içindeki bir öğenin numarası")


class ScrollTool(_DesktopTool[ScrollArgs]):
    name = "kaydir"
    description = "Pencereyi ya da içindeki bir listeyi kaydırır, yeni görünen öğeleri listeler."
    args_model = ScrollArgs
    repeatable = True

    def describe(self, args: ScrollArgs, ctx: ToolContext) -> list[Action]:
        item = self.desktop.item(args.no) if args.no is not None else None
        window = item.window if item else self.desktop.pick()
        self._touch(window, ctx)
        way = "aşağı" if args.yon == "asagi" else "yukarı"
        target = f"{window.program}: {window.title}"
        return [Action(ActionKind.INPUT, target, f"Kaydır ({way}): {window.title}")]

    async def run(self, args: ScrollArgs, ctx: ToolContext) -> ToolResult:
        item = self.desktop.item(args.no) if args.no is not None else None

        def work(stop: threading.Event) -> Outcome:
            window = item.window if item else self.desktop.current()
            return self.desktop.scroll(args.yon, args.sayfa, window, item, stop)

        return await self._do(work)


def desktop_set(desktop: Desktop | None = None) -> ToolSet:
    desktop = desktop or Desktop()
    tools = (WindowsTool, LookTool, ClickTool, TypeTool, KeysTool, ScrollTool, PhotoTool)
    return ToolSet("masaustu", _GUIDE, [tool(desktop) for tool in tools])
