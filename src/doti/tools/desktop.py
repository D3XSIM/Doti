"""Masaüstü araç seti: pencereleri okuma, numarayla tıklama ve yazma. İş ``desktop/session.py``'dedir."""

from __future__ import annotations

import asyncio
import os
import re
import threading
from collections.abc import Callable
from dataclasses import replace

from pydantic import BaseModel, Field

from doti.core import words
from doti.core.language import labelled, later, t
from doti.core.paths import fold, resolve_path
from doti.desktop.rules import (
    TYPABLE,
    asks_address,
    is_address_bar,
    is_foreign,
    is_path_field,
    may_commit,
    plain,
    refuse_field,
    refuse_secret,
    risk_of,
    steady,
)
from doti.desktop.session import NO_PATH, Button, Desktop, Direction, Outcome, Shown, describe, place
from doti.desktop.types import Halted, Role, Window
from doti.providers.base import ToolSpec
from doti.tools._job import finish_in_thread
from doti.tools.base import (
    Action,
    ActionKind,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolResult,
    ToolSet,
)

_WINDOW = Field("", description="Pencerenin başlığından bir parça. Boş: öndeki ya da en son kullanılan")
_FULL_PATH = re.compile(r"[A-Za-z]:[\\/]")
_NOT_ONE_PATH = re.compile(r'["<>|?*\n\t]')
_OPENS_FILE = re.compile(
    r"\b(ac|open|yukle|upload|sec|select|choose|gozat|browse|ekle|insert)\b" + words.UPLOADS
)
_GUIDE = later("""Masaüstü araçları açıldı: pencereler, ekrani_oku, tikla, yaz, tus, kaydir, ekran_goruntusu.
Nasıl çalışılır:
1. Program açık değilse uygulama_ac ile aç.
2. ekrani_oku penceredeki düğmeleri, alanları ve yazıları numarayla listeler.
3. tikla, yaz ve kaydir bu numaraları kullanır. Her işlemin sonucunda neyin değiştiği yazar; numaralar aynı \
kalır, her adımda yeniden okuman gerekmez.
4. Aradığın listede yoksa ekrani_oku(ara="...") dene, sonra ekran_goruntusu(bul="...").
Klavyeyle yapılabilen işte tus ve yaz daha kısadır (hesap makinesine yaz(metin="12*5=") gibi).
Kaydırıcıya basılmaz, yaz ile sayı yazılır.
Dosya, komut ve web işlerini yine kendi araçlarıyla yap. Parola ve ödeme alanlarını kullanıcıya bırak.
İşin bittiğini ancak sonuçta gördüğünde söyle.""")


class OpenSetArgs(BaseModel):
    set: str


class OpenSetTool(Tool[OpenSetArgs]):
    name = "arac_seti_ac"
    description = (
        "Ek araçları açar. Bir programın penceresinde düğmeye basmak, yazı yazmak, ayar değiştirmek ya da "
        "ekranda ne olduğuna bakmak için masaustu; bir sitede tıklamak, form doldurmak ya da dosya indirmek "
        "için tarayici setini aç. Kullanıcı aşağıdaki setlerden birinin adını söylerse önce o seti aç. Dosya "
        "işleri ve yalnızca okunacak web sayfası için gerekmez."
    )
    args_model = OpenSetArgs

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    def spec(self) -> ToolSpec:
        """Setler kullanıcının bağladığı MCP sunucularına göre değişir."""
        spec, sets = super().spec(), self._registry.sets()
        spec.parameters["properties"]["set"] |= {
            "enum": [s.name for s in sets],
            "description": ". ".join(f"{s.name}: {s.purpose}" for s in sets),
        }
        return spec

    def describe(self, args: OpenSetArgs, ctx: ToolContext) -> list[Action]:
        return []

    async def run(self, args: OpenSetArgs, ctx: ToolContext) -> ToolResult:
        assert ctx.open_set is not None
        return ToolResult(await ctx.open_set(args.set))


class _DesktopTool[A: BaseModel](Tool[A]):
    def __init__(self, desktop: Desktop) -> None:
        self.desktop = desktop

    def _bind(self, ctx: ToolContext) -> None:
        self.desktop.may_press, self.desktop.may_see = ctx.may_press, ctx.may_see
        self.desktop.may_name, self.desktop.may_read = ctx.may_name, ctx.may_read

    async def _do(self, work: Callable[[threading.Event], Outcome], ctx: ToolContext) -> ToolResult:
        self._bind(ctx)
        try:
            outcome = await finish_in_thread(work, lambda done: done.text)
        except Halted as halted:
            raise ToolError(
                t("{halted} İşlem yarım kalmış olabilir; ekrani_oku ile bak.", halted=halted)
            ) from None
        except (ValueError, OSError) as error:
            raise ToolError(str(error)) from None
        return self._result(outcome, ctx)

    def _result(self, outcome: Outcome, ctx: ToolContext) -> ToolResult:
        """İşlem başka bir pencere açmış olabilir; onun içeriği yalnızca okunmasına izin varsa gösterilir."""
        target = place(outcome.window) if outcome.window else ""
        if target and target != self.desktop.approved and not ctx.may_see(target):
            return ToolResult(
                t(
                    "İşlem yapıldı. Şimdiki pencereyi ({program}) okumak ayrı izin istiyor; "
                    "gerekiyorsa ekrani_oku çağır.",
                    program=outcome.window.program,
                )
            )
        foreign = outcome.window is not None and is_foreign(outcome.window)
        images = [outcome.image] if outcome.image else []
        return ToolResult(outcome.text, images=images, untrusted=foreign, quoted=True)

    def _pick(self, ctx: ToolContext, name: str = "") -> Window:
        if ctx.new_windows:
            self.desktop.expect(ctx.new_windows.pop())
            self.desktop.documents.expect_new()
        return self.desktop.pick(name)

    def _item(self, number: int, ctx: ToolContext) -> Shown:
        if ctx.new_windows:  # model açtığı programla değil, bu pencereyle sürdürüyor
            ctx.new_windows.clear()
            self.desktop.documents.expect_new()
        return self.desktop.item(number)

    def _touch(self, window: Window, ctx: ToolContext) -> None:
        """Fare ve klavye yalnızca kullanıcı durdurabilecekken ve dokunulabilir pencerede kullanılır."""
        if not ctx.can_stop:
            raise ToolError(
                t(
                    "Acil durdurma kısayolu (Ctrl+Alt+Esc) kurulamadığı için fare ve klavye "
                    "kullanılmıyor; kısayolu başka bir program kullanıyor olabilir. Kullanıcıya "
                    "bunu söyle."
                )
            )
        self.desktop.check_touchable(window)
        self.desktop.documents.begin(ctx.step)

    def _unseen(self, item: Shown) -> str:
        """Sorudaki not: kullanıcı ekranda aynı adlı başka birini görüyor olabilir."""
        return t(", ekranda görünmüyor") if self.desktop.is_unseen(item) else ""

    def _screen(self, window: Window, what: str) -> Action:
        self.desktop.approved = place(window)
        return Action(ActionKind.SCREEN, place(window), labelled(what, steady(window.title)))

    def _input(
        self,
        window: Window,
        target: str,
        summary: str,
        detail: str = "",
        risk: tuple[str, bool] = ("", False),
    ) -> list[Action]:
        """Her işlemin sonucunda pencerenin içeriği de okunur; ikisi aynı soruda gösterilir."""
        self.desktop.approved, (reason, grave) = place(window), risk
        return [
            Action(ActionKind.INPUT, target, summary, detail, risk=reason, grave=grave),
            Action(ActionKind.SCREEN, place(window), summary),
        ]

    def _file_action(
        self,
        window: Window,
        text: str,
        summary: str,
        ctx: ToolContext,
        *,
        opens: bool = False,
        unnumbered: bool = False,
    ) -> Action:
        """Aç/Kaydet kutusundaki yol, dosya araçlarının izinlerinden de geçer.

        Yalın ad kabul edilmez: önce "Gizli", sonra "n.txt" yazmak kutuyu o klasöre götürüp oraya kaydederdi.
        """
        text = text.strip().strip('"')
        if not _FULL_PATH.match(os.path.expandvars(text)) or _NOT_ONE_PATH.search(text):
            example = resolve_path("Masaüstü", ctx.cwd) / t("ad.txt")
            hint = t(" Başka bir alana yazıyorsan numarasını (no) ver.") if unnumbered else ""
            raise ToolError(
                t(
                    "Dosya kutusuna tek dosyanın tam yolunu yaz, ör. {example}.{hint}",
                    example=example,
                    hint=hint,
                )
            )
        reads = opens or _OPENS_FILE.search(fold(window.title))
        kind = ActionKind.READ if reads else ActionKind.WRITE
        self.desktop.approved_path = str(resolve_path(text, ctx.cwd))
        return Action(kind, self.desktop.approved_path, summary)

    def _waiting(self, window: Window, summary: str, ctx: ToolContext) -> list[Action]:
        """Enter'ın ya da Kaydet düğmesinin kullanacağı, alanda hazır duran yol."""
        path = self.desktop.waiting_path(window)
        if not path:
            return []
        try:
            action = self._file_action(window, path, summary, ctx)
        except ToolError:
            raise ToolError(
                t(
                    "Kutunun dosya adı alanında duran yolun izni denetlenemiyor. O alana tek "
                    "dosyanın tam yolunu yaz ya da kutuyu kullanıcıya bırak."
                )
            ) from None
        is_asked = self.desktop.typed_path == (action.kind, action.target, window.handle)
        return [] if is_asked else [replace(action, waiting=True)]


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
            return [Action(ActionKind.SCREEN, "pencere listesi", t("Açık pencereleri listele"))]
        window = self._pick(ctx, args.one_getir)
        self._touch(window, ctx)
        return self._input(window, place(window), t("Öne getir: {title}", title=steady(window.title)))

    async def run(self, args: WindowsArgs, ctx: ToolContext) -> ToolResult:
        if args.one_getir.strip():
            return await self._do(lambda stop: self.desktop.bring_front(self.desktop.current(), stop), ctx)
        windows = await asyncio.to_thread(self.desktop.open_windows)
        windows += await asyncio.to_thread(self.desktop.tool_windows, windows)
        marks = {
            w.handle: t(" (önde)") if w.front else t(" (simge durumunda)") if w.minimized else ""
            for w in windows
        }
        titles = {
            w.handle: f"«{w.title}»" if ctx.may_name(place(w)) else t("(okunması yasak)") for w in windows
        }
        lines = [f"{titles[w.handle]} ({w.program}){marks[w.handle]}" for w in windows]
        foreign = any(map(is_foreign, windows))  # başlığı web sayfası yazar
        return ToolResult("\n".join(lines) or t("Açık pencere yok."), untrusted=foreign, quoted=True)


class LookArgs(BaseModel):
    pencere: str = _WINDOW
    ara: str = Field("", description="Yalnızca adında bu geçen öğeler. Boş: hepsi")


class LookTool(_DesktopTool[LookArgs]):
    name = "ekrani_oku"
    description = "Penceredeki düğmeleri, alanları ve yazıları numaralarıyla listeler."
    args_model = LookArgs
    repeatable = True

    def describe(self, args: LookArgs, ctx: ToolContext) -> list[Action]:
        return [self._screen(self._pick(ctx, args.pencere), t("Pencereyi oku"))]

    async def run(self, args: LookArgs, ctx: ToolContext) -> ToolResult:
        def work(_stop: threading.Event) -> Outcome:
            window = self.desktop.dialog(self.desktop.current())
            return Outcome(self.desktop.look(window, args.ara), window)

        return await self._do(work, ctx)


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
        return [self._screen(self._pick(ctx, args.pencere), t("Ekran görüntüsü al"))]

    async def run(self, args: PhotoArgs, ctx: ToolContext) -> ToolResult:
        if ctx.enable_vision is None or not await ctx.enable_vision():
            raise ToolError(t("Kullanılan model resim göremiyor. ekrani_oku ile devam et."))
        self._bind(ctx)
        window = await asyncio.to_thread(lambda: self.desktop.dialog(self.desktop.current()))
        picture, image = await asyncio.to_thread(self.desktop.photograph, window)
        what = args.bul.strip()
        if not what or ctx.locate is None:
            return self._result(
                Outcome(t("«{title}» penceresinin görüntüsü ekte.", title=window.title), window, image), ctx
            )
        values = await ctx.locate(image, what)
        found = values and await asyncio.to_thread(self.desktop.add_found, window, picture, what, values)
        if not found:
            return ToolResult(
                t(
                    "«{what}» görüntüde bulunamadı. Başka türlü tarif et ya da kaydırıp yeniden bak.",
                    what=what,
                ),
                True,
            )
        number, text = found.number, describe(found.element)
        return self._result(
            Outcome(
                t("Bulundu: {number} {text}. Basmak için tikla(no={number}).", number=number, text=text),
                window,
            ),
            ctx,
        )


# --- işlem ----------------------------------------------------------------------------------


class ClickArgs(BaseModel):
    no: int = Field(description="ekrani_oku listesindeki numara")
    tur: Button = Field("sol", description="sol: bas/seç, cift: çift tıkla (öğeyi aç), sag: sağ tık menüsü")


class ClickTool(_DesktopTool[ClickArgs]):
    name = "tikla"
    description = "Numarası verilen öğeye basar. Ne değiştiğini döndürür."
    _commits = False
    args_model = ClickArgs
    repeatable = True

    def describe(self, args: ClickArgs, ctx: ToolContext) -> list[Action]:
        item = self._item(args.no, ctx)
        window, element = item.window, item.element
        self._touch(window, ctx)
        if element.role is Role.SLIDER and args.tur != "sag":
            raise ToolError(t("Kaydırıcıya basılmaz, değeri yazılır: yaz(no={no}, metin='30').", no=args.no))
        name = plain(element.name)
        pastes = element.role is Role.MENU and re.match(r"yapistir|paste" + words.PASTES, name)
        if pastes and self.desktop.is_file_box(window):
            raise ToolError(t("Dosya kutusuna yapıştırılmaz; ad alanına yaz ile tam yolu yaz."))
        self.desktop.check_press(item)
        opens = args.tur == "cift"
        risk = (self.desktop.opening_risk if opens else self.desktop.risk)(window, element)
        if item.guessed:
            reason = risk[0] or t("Yeri yalnızca görüntüde bulundu, ne olduğu doğrulanamadı.")
            risk = reason, risk[1] or is_foreign(window)
        verb = {"sol": t("Tıkla"), "cift": t("Çift tıkla"), "sag": t("Sağ tıkla")}[args.tur]
        summary = f"{verb}: «{element.name}» ({t(element.role)}{self._unseen(item)}, {steady(window.title)})"
        actions = self._input(window, item.target, summary, risk=risk)
        self._commits = (
            element.role is Role.BUTTON and may_commit(element.name) and window.class_name == "#32770"
        )
        return [*actions, *self._waiting(window, summary, ctx)] if self._commits else actions

    async def run(self, args: ClickArgs, ctx: ToolContext) -> ToolResult:
        try:
            return await self._do(lambda stop: self.desktop.press(args.no, args.tur, stop), ctx)
        finally:
            if self._commits:
                self.desktop.typed_path = NO_PATH  # izin bu kayıt içindi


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
    _asked: tuple[str, str, int] = NO_PATH

    def describe(self, args: TypeArgs, ctx: ToolContext) -> list[Action]:
        from doti.desktop.input import check_text

        if not args.metin and not args.temizle:
            raise ToolError(t("metin boş olamaz. Alanı boşaltmak için: yaz(no=..., metin='', temizle=true)."))
        try:
            text = check_text(args.metin) if args.metin else ""
        except ValueError as error:
            raise ToolError(str(error)) from None
        item = self._item(args.no, ctx) if args.no is not None else None
        window = item.window if item else self._pick(ctx)
        self._touch(window, ctx)
        if item:
            if item.picture is None and item.element.role not in (*TYPABLE, Role.SLIDER):
                numbers = ", ".join(map(str, self.desktop.field_numbers(window)[:5]))
                hint = (
                    t("Yazı alanları: {numbers}.", numbers=numbers)
                    if numbers
                    else (
                        t(
                            "Pencerede yazı alanı görünmüyor; no vermezsen yazı doğrudan "
                            "pencereye gider (hesap makinesinde olduğu gibi)."
                        )
                    )
                )
                raise ToolError(
                    t("Bu öğe ({role}) yazı alanı değil. {hint}", role=t(item.element.role), hint=hint)
                )
            refuse_field(text, item.element, window, seen=item.picture is not None)
        else:
            refuse_secret(text, "", window, known=False)
            if self.desktop.in_address_bar(window):  # sorulduktan sonra değil, sorulmadan geri çevrilir
                raise ToolError(t("Adres çubuğuna yazmak için o alanın numarasını (no) ve tam yolu ver."))
        self.desktop.check_typing(window, item, args.temizle)
        title = steady(window.title)
        where = (
            t("«{name}» alanı{item}, {title}", name=item.element.name, item=self._unseen(item), title=title)
            if item
            else title
        )
        if args.temizle:
            verb = (
                t("Klavyeyle yaz (eskisi silinir) ve Enter'a bas")
                if args.enter
                else t("Klavyeyle yaz (eskisi silinir)")
            )
        else:
            verb = t("Klavyeyle yaz ve Enter'a bas") if args.enter else t("Klavyeyle yaz")
        if lines := text.count("\n"):
            verb += t(" (satır sonlarında {lines} kez Enter'a basılabilir)", lines=lines)
        summary = labelled(verb, where)
        actions = self._input(window, item.target if item else place(window), summary, text, risk_of(window))
        # Yalnızca görüntüde bulunan öğenin gerçek adı bilinmez.
        field = item.element.name if item and item.picture is None else ""
        path = self._path(window, item, field, text, summary, ctx)
        self._asked = (path.kind, path.target, window.handle) if path else NO_PATH
        return [*actions, path] if path else actions

    def _path(
        self, window: Window, item: Shown | None, field: str, text: str, summary: str, ctx: ToolContext
    ) -> Action | None:
        self.desktop.approved_path = ""
        in_address_bar = is_address_bar(field, window)
        asks_path = not field or is_path_field(field) or asks_address(field)
        is_unnamed = item is not None and item.picture is None and not field
        in_box = (
            not in_address_bar and asks_path and self.desktop.is_file_box(window, strict=bool(is_unnamed))
        )
        if not text.strip() or not (in_address_bar or in_box):
            return None
        return self._file_action(window, text, summary, ctx, opens=in_address_bar, unnumbered=item is None)

    async def run(self, args: TypeArgs, ctx: ToolContext) -> ToolResult:
        item = self.desktop.item(args.no) if args.no is not None else None

        def work(stop: threading.Event) -> Outcome:
            window = item.window if item else self.desktop.current()
            return self.desktop.write(args.metin, window, item, args.temizle, args.enter, stop)

        sends = args.enter or "\n" in args.metin
        try:
            result = await self._do(work, ctx)
        finally:
            if sends:
                self.desktop.typed_path = NO_PATH  # izin bu kayıt içindi
        if self._asked[1] and not sends:
            self.desktop.typed_path = self._asked  # Kaydet'e basarken yeniden sorulmaz
        return result


class KeysArgs(BaseModel):
    tuslar: str = Field(description="Ör. enter, ctrl+s, alt+f4, aşağı")


class KeysTool(_DesktopTool[KeysArgs]):
    name = "tus"
    description = "Kullanılan pencerede bir tuşa ya da kısayola basar."
    args_model = KeysArgs
    repeatable = True

    def describe(self, args: KeysArgs, ctx: ToolContext) -> list[Action]:
        from doti.desktop.input import parse_keys

        try:
            *held, last = (key.name for key in parse_keys(args.tuslar))
        except ValueError as error:
            raise ToolError(str(error)) from None
        names = "+".join([*held, last])
        window = self._pick(ctx)
        self._touch(window, ctx)
        self.desktop.check_keys(window, last, set(held))
        keys = " ".join(args.tuslar.lower().split())
        summary = t("Tuşa bas: {keys} ({title})", keys=keys, title=steady(window.title))
        actions = self._input(window, place(window), summary, risk=risk_of(window, keys=names))
        self.desktop.approved_path = ""
        return [*actions, *self._waiting(window, summary, ctx)] if names == "enter" else actions

    async def run(self, args: KeysArgs, ctx: ToolContext) -> ToolResult:
        from doti.desktop.input import parse_keys

        try:
            return await self._do(
                lambda stop: self.desktop.keys(args.tuslar, self.desktop.current(), stop), ctx
            )
        finally:
            if parse_keys(args.tuslar)[-1].name == "enter":
                self.desktop.typed_path = NO_PATH  # izin bu kayıt içindi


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
        item = self._item(args.no, ctx) if args.no is not None else None
        window = item.window if item else self._pick(ctx)
        self._touch(window, ctx)
        verb = t("Kaydır (aşağı)") if args.yon == "asagi" else t("Kaydır (yukarı)")
        return self._input(window, place(window), labelled(verb, steady(window.title)))

    async def run(self, args: ScrollArgs, ctx: ToolContext) -> ToolResult:
        item = self.desktop.item(args.no) if args.no is not None else None

        def work(stop: threading.Event) -> Outcome:
            window = item.window if item else self.desktop.current()
            return self.desktop.scroll(args.yon, args.sayfa, window, item, stop)

        return await self._do(work, ctx)


def desktop_set(desktop: Desktop | None = None) -> ToolSet:
    desktop = desktop or Desktop()
    tools = (WindowsTool, LookTool, ClickTool, TypeTool, KeysTool, ScrollTool, PhotoTool)
    return ToolSet(
        "masaustu",
        t(_GUIDE),
        [tool(desktop) for tool in tools],
        desktop.forget,
        t("açık programlarda tıklama, yazma, ekranı okuma"),
    )
