"""``hafiza``: sonraki sohbetlerde de hatırlanacak notlar."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from neurox.core.paths import fold
from neurox.core.store import MAX_NOTE_CHARS, Store, StoreError
from neurox.tools.base import Action, ActionKind, AskAgain, Tool, ToolContext, ToolError, ToolResult

# Dosya şifresizdir ve notlar her sohbette modele gider.
_SECRET = re.compile(
    r"\b(?:parola|sifre|password|pin\b|cvv|kart numara|iban|api key|api anahtar|token)"
    r"|\b(?:gh[posu]_|github_pat_|sk-|xox[abp]-|akia|aiza|eyj)[\w-]{12}"
    r"|(?<!\d)\d(?:[ -]?\d){12}"  # kart, IBAN
)


class MemoryArgs(BaseModel):
    eylem: Literal["kaydet", "sil"]
    metin: str = Field(
        "",
        max_length=MAX_NOTE_CHARS,
        description="kaydet için: tek bilgi, tam cümle. Örnek: Kullanıcının kedisinin adı Pamuk.",
    )
    no: int = Field(0, description="sil için: sistem talimatında yazan not numarası")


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
        self._reminded = 0  # sunucuyu hatırlattığımız istek

    def describe(self, args: MemoryArgs, ctx: ToolContext) -> list[Action]:
        if args.eylem == "sil":
            return [Action(ActionKind.MEMORY, self._note(args.no), "Hafızadan sil")]
        text = args.metin.strip()
        if not text:
            raise ToolError("metin boş. Hatırlanacak bilgiyi tam cümle olarak yaz.")
        if _SECRET.search(fold(text)):
            raise ToolError("Parola, anahtar ve kart bilgisi hafızaya kaydedilmez. Bunu kullanıcıya söyle.")
        if ctx.holds_local_only():
            raise ToolError(
                'Bu sohbette "yalnızca yerel" bir klasörün içeriği var; başka sohbetlere taşınmasın diye '
                "hafızaya kaydedilmez. Kullanıcı isterse kendisi `/hafıza ekle ...` yazar."
            )
        if (server := ctx.named_server()) and self._reminded != ctx.step[0]:
            self._reminded = ctx.step[0]
            raise AskAgain(
                f"Kaydedilmedi. Kullanıcı {server} dedi; o bağlı bir sunucu, hafıza oraya yazmaz. "
                f"arac_seti_ac ile {server} setini aç. Kullanıcı gerçekten hafızayı istiyorsa aynı çağrıyı "
                "yinele."
            )
        return [Action(ActionKind.MEMORY, text, "Hafızaya kaydet")]

    async def run(self, args: MemoryArgs, ctx: ToolContext) -> ToolResult:
        try:
            if args.eylem == "kaydet":
                note = self._store.add_note(args.metin)
                return ToolResult(f"Hafızaya kaydedildi: #{note.number} {note.text}")
            text = self._note(args.no)
            self._store.delete_note(args.no)
        except StoreError as error:
            raise ToolError(str(error)) from None
        return ToolResult(f"Hafızadan silindi: {text}")

    def _note(self, number: int) -> str:
        try:
            notes = self._store.notes()
        except StoreError as error:
            raise ToolError(str(error)) from None
        for note in notes:
            if note.number == number:
                return note.text
        known = "\n".join(f"#{n.number} {n.text}" for n in notes) or "Hafıza boş."
        raise ToolError(f"{number} numaralı not yok. Notlar:\n{known}")
