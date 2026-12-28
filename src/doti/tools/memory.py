"""``hafiza``: sonraki sohbetlerde de hatırlanacak notlar. ``gecmis_ara``: eski sohbetler."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from itertools import islice
from typing import Literal

from pydantic import BaseModel, Field

from doti.core.language import t
from doti.core.memory import alike, holds_secret
from doti.core.paths import fold
from doti.core.recall import Found, find_chats, said_here
from doti.core.store import MAX_NOTE_CHARS, Note, Store, StoreError
from doti.tools.base import Action, ActionKind, AskAgain, Tool, ToolContext, ToolError, ToolResult

_MAX_CHATS = 5  # bir aramada gösterilen
_MAX_ALIKE = 5  # yeni bilgi bunlardan birini eskitmiş olabilir


class MemoryArgs(BaseModel):
    eylem: Literal["kaydet", "sil"] = Field(
        description="Bilgi değiştiyse sil değil, no ile birlikte kaydet: eski notun yerine yazılır"
    )
    metin: str = Field(
        "",
        max_length=MAX_NOTE_CHARS,
        description="kaydet için: tek bilgi, tam cümle. Örnek: Kullanıcının kedisinin adı Pamuk.",
    )
    no: int = Field(
        0,
        description="sistem talimatında yazan not numarası. sil için: silinecek not. kaydet için: yalnızca "
        "bilgi değiştiyse, yerine yazılacak eski not; yeni bilgide boş",
    )


class MemoryTool(Tool[MemoryArgs]):
    name = "hafiza"
    description = (
        "Kullanıcının hatırlanmasını istediği bilgiyi sonraki sohbetler için saklar ya da siler. "
        "Yalnızca kullanıcı isterse kullan. Saatli hatırlatma kurmaz, başka bir programa ya da sunucuya not "
        "yazmaz. Bu işte dosya oluşturma. Parola ve kart bilgisi saklanmaz."
    )
    args_model = MemoryArgs

    def __init__(self, store: Store) -> None:
        self._store = store
        self._reminded: dict[tuple[int, str], int] = {}  # (istek, neden): modelin kaçıncı mesajında
        self._written: set[tuple[int, int]] = set()  # (istek, not): ikinci bilgi bunun üstüne yazılmaz

    def describe(self, args: MemoryArgs, ctx: ToolContext) -> list[Action]:
        if args.eylem == "sil":
            # "Ne demiştim?" sorusunda ve bilgi değişince de deneniyor. Eskiyen notu silmesi gerekmez: yenisi
            # kaydedilemeyince bilgi büsbütün giderdi. Doti onu cevaptan sonra kendisi düzeltir.
            self._remind(args.eylem, ctx)
            return [Action(ActionKind.MEMORY, self._note(args.no), t("Hafızadan sil"))]
        text = args.metin.strip()
        if not text:
            raise ToolError(t("metin boş. Hatırlanacak bilgiyi tam cümle olarak yaz."))
        if holds_secret(text):
            raise ToolError(
                t("Parola, anahtar ve kart bilgisi hafızaya kaydedilmez. Bunu kullanıcıya söyle.")
            )
        if ctx.holds_local_only():
            raise ToolError(
                t(
                    'Bu sohbette "yalnızca yerel" bir klasörün içeriği var; başka sohbetlere '
                    "taşınmasın diye hafızaya kaydedilmez. Kullanıcı isterse kendisi `/hafıza "
                    "ekle ...` yazar."
                )
            )
        self._remind(args.eylem, ctx)
        old = self._replaced(args, ctx)
        if not old or not alike(text, [old]):
            self._offer_alike(text, ctx, old)
        if old:  # eskisinin gitmesi ayrı bir etkidir, onu koruyan kural da uygulanır
            now, change = t("Şimdiki not: {text}", text=old.text), t("Hafızadaki notu değiştir")
            return [Action(ActionKind.MEMORY, text, change, now), Action(ActionKind.MEMORY, old.text, change)]
        return [Action(ActionKind.MEMORY, text, t("Hafızaya kaydet"))]

    def _replaced(self, args: MemoryArgs, ctx: ToolContext) -> Note | None:
        """Yerine yazılacak not. Bu istekte yazılan ancak genişletilir: model iki ayrı bilgiye aynı numarayı
        verebiliyor, ikincisi birincisini silerdi.
        """
        old = next((note for note in self._notes() if note.number == args.no), None)
        if old and (ctx.step[0], args.no) in self._written:
            kept, new = (set(re.findall(r"\w+", fold(text))) for text in (old.text, args.metin))
            return old if kept <= new else None
        return old

    def _offer_alike(self, text: str, ctx: ToolContext, old: Note | None = None) -> None:
        """Model eskiyen notu çoğu zaman yerinde bırakıyor, hafızada çelişen iki bilgi kalıyordu."""
        request, step = ctx.step
        notes = self._notes()
        if self._reminded.get((request, "benzer"), step) < step or any(note.text == text for note in notes):
            return
        if near := [*alike(text, notes)[:_MAX_ALIKE], *([old] if old else [])]:
            self._reminded[request, "benzer"] = step
            raise AskAgain(
                t(
                    "Henüz kaydedilmedi. Benzer notlar var:\n{known}\nBu bilgi onlardan birinin yeni hâliyse "
                    "aynı çağrıyı no alanına o notun numarasını yazarak yap. Ayrı bir bilgiyse aynı çağrıyı "
                    "no olmadan yinele.",
                    known=_numbered(near),
                )
            )

    def _remind(self, wanted: str, ctx: ToolContext) -> None:
        """Model bu istekte hafızaya yanlışlıkla dokunuyor gibiyse her eylemi bir kez geri çevirir."""
        request, step = ctx.step
        if self._reminded.setdefault((request, wanted), step) < step:
            return  # aynı mesajdaki ikinci çağrı ısrar sayılmaz, model geri çevrildiğini henüz görmedi
        if wanted == "kaydet" and (server := ctx.named_server()):
            raise AskAgain(
                t(
                    "Kaydedilmedi. Kullanıcı {server} dedi; o bağlı bir sunucu, hafıza oraya "
                    "yazmaz. arac_seti_ac ile {server} setini aç. Kullanıcı gerçekten hafızayı "
                    "istiyorsa aynı çağrıyı yinele.",
                    server=server,
                )
            )
        if not ctx.wants_memory():
            raise AskAgain(
                t(
                    "Silinmedi. Kullanıcı hafızadan bir şey silmeni istemedi. Söyledikleri bu sohbette "
                    "duruyor, araçsız kullanabilirsin. Şimdi hafızadan söz etmeden mesajına cevap ver."
                )
                if wanted == "sil"
                else t(
                    "Bunu biliyorsun: kullanıcının söyledikleri bu sohbette duruyor, araçsız "
                    "kullanabilirsin. Kaydedilmesini istemedi. Şimdi hafızadan söz etmeden mesajına "
                    "cevap ver."
                )
            )

    async def run(self, args: MemoryArgs, ctx: ToolContext) -> ToolResult:
        try:
            if args.eylem == "kaydet":
                old = self._replaced(args, ctx)
                if old and self._store.change_note(old.number, args.metin):
                    self._written.add((ctx.step[0], old.number))
                    ctx.note_gone(old.text, True)
                    return ToolResult(
                        t("Hafızadaki not değişti: #{number} {text}", number=args.no, text=args.metin.strip())
                    )
                note = self._store.add_note(args.metin)
                self._written.add((ctx.step[0], note.number))
                return ToolResult(
                    t("Hafızaya kaydedildi: #{number} {text}", number=note.number, text=note.text)
                )
            text = self._note(args.no)
            self._store.delete_note(args.no)
            ctx.note_gone(text, False)
            for reason in ("kaydet", "benzer"):  # eskisi silindi, yenisi geri çevrilirse bilgi kaybolur
                self._reminded[ctx.step[0], reason] = -1
        except StoreError as error:
            raise ToolError(str(error)) from None
        # Model bazen yalnızca eskisini silip bırakıyor: "İzmir'e taşındım, hafızanda düzelt".
        return ToolResult(
            t("Hafızadan silindi: {text}", text=text)
            + "\n"
            + t("Kullanıcı bunun yerine yeni bir bilgi söylediyse onu da kaydet.")
        )

    def _notes(self) -> list[Note]:
        try:
            return self._store.notes()
        except StoreError as error:
            raise ToolError(str(error)) from None

    def _note(self, number: int) -> str:
        notes = self._notes()
        for note in notes:
            if note.number == number:
                return note.text
        known = _numbered(notes) or t("Hafıza boş.")
        raise ToolError(t("{number} numaralı not yok. Notlar:\n{known}", number=number, known=known))


def _numbered(notes: list[Note]) -> str:
    return "\n".join(f"#{note.number} {note.text}" for note in notes)


class RecallArgs(BaseModel):
    sozcukler: str = Field(
        "",
        max_length=200,
        description="Aranacak 1-4 sözcük, eksiz. Örnek: bütçe tablo. Boşsa son sohbetler listelenir.",
    )


class RecallTool(Tool[RecallArgs]):
    name = "gecmis_ara"
    description = (
        "Kullanıcıyla daha önce yapılan sohbetlerde arar; ne konuşulduğunu ve ne yapıldığını gösterir. "
        'Kullanıcı eski bir konuşmayı ya da işi sorarsa kullan: "geçen sefer", "dün ne yapmıştık", '
        '"daha önce konuştuğumuz". Bu sohbette yazan şey için gerekmez. Hiçbir şeyi değiştirmez.'
    )
    args_model = RecallArgs

    def __init__(self, store: Store, is_allowed: Callable[[], bool] = lambda: True) -> None:
        self._store = store
        self._is_allowed = is_allowed

    def describe(self, args: RecallArgs, ctx: ToolContext) -> list[Action]:
        if not self._is_allowed():
            raise ToolError(
                t("Kullanıcı eski sohbetlere bakmayı kapattı. İsterse Ayarlar > Hafıza bölümünden açar.")
            )
        words = " ".join(args.sozcukler.split())
        summary = t("Eski sohbetlerde ara: {words}", words=words) if words else t("Son sohbetlere bak")
        return [Action(ActionKind.MEMORY, words or t("son sohbetler"), summary, only_reads=True)]

    async def run(self, args: RecallArgs, ctx: ToolContext) -> ToolResult:
        def search() -> list[Found]:
            chats = find_chats(self._store, args.sozcukler, ctx.session_id)
            shown = (each for each in chats if ctx.may_recall(each.permissions, each.chat.folder))
            return list(islice(shown, _MAX_CHATS))

        try:
            found = await asyncio.to_thread(search)
        except StoreError as error:
            raise ToolError(str(error)) from None
        here = [_quoted(quote) for quote in said_here(ctx.this_chat(), args.sozcukler)]
        if here:
            here = ["\n".join([t("Bu sohbette (en yenisi bu, önce buna bak):"), *here])]
        if not found:
            hidden = ""
            if ctx.in_cloud():  # yalnızca gizli sohbette eşleşince yazılsaydı içinde ne geçtiğini söylerdi
                hidden = t(" Yerel kalması gereken sohbetler bulut modelindeyken aranmaz.")
            nothing = t("Kayıtlı eski sohbet yok.")
            if args.sozcukler.strip():
                nothing = t("Eski sohbetlerde bulunamadı. Başka sözcükle dene.")
            return ToolResult("\n\n".join([*here, nothing + hidden]))
        shown = [_shown(each) for each in found]
        for each, text in zip(found, shown, strict=True):
            ctx.take_over(each.permissions, each.chat.folder, text)
        from_web = any(each.permissions["tainted"] for each in found)
        text = "\n\n".join([*here, t("Eski sohbetler:"), *shown])
        return ToolResult(text, untrusted=from_web, quoted=True)


def _quoted(quote: tuple[str, str]) -> str:
    who, said = quote
    return f"{t('Kullanıcı') if who == 'user' else 'Doti'}: {said}"


def _shown(found: Found) -> str:
    chat = found.chat
    when = f"{chat.when:%Y-%m-%d %H:%M}"
    lines = [t("[{when}, {folder} klasöründe] {title}", when=when, folder=chat.folder.name, title=chat.title)]
    lines += map(_quoted, found.quotes)
    if found.did:
        lines.append(t("Yapılanlar: {works}", works="; ".join(found.did)))
    return "\n".join(lines)
