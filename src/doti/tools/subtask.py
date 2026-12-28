"""``alt_gorev``: uzun araştırmayı ayrı bir bağlama taşır; konuşmaya yalnızca sonucu girer."""

from __future__ import annotations

from pydantic import BaseModel, Field

from doti.core.language import t
from doti.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult


class SubtaskArgs(BaseModel):
    istek: str = Field(
        min_length=10,
        max_length=2000,
        description="Yapılacak iş, bütün ayrıntısıyla: ne aranacak, ne yazılacak",
    )


class SubtaskTool(Tool[SubtaskArgs]):
    name = "alt_gorev"
    description = (
        "Çok sayfa ya da çok dosya okunacak uzun bir araştırmayı bir yardımcıya yaptırır, yalnızca sonucunu "
        "getirir. Yardımcı bu konuşmayı görmez ve hiçbir şeyi değiştiremez; dosyaya yazmak gibi işleri sonuç "
        "gelince kendin yaparsın. Birkaç sayfalık aramada kullanma."
    )
    args_model = SubtaskArgs

    def describe(self, args: SubtaskArgs, ctx: ToolContext) -> list[Action]:
        # Yardımcının açacağı her sayfa ve dosya ayrıca izinden geçer.
        return [
            Action(
                ActionKind.SEARCH, args.istek, t("Alt görev: {istek}", istek=args.istek[:120]), offline=True
            )
        ]

    async def run(self, args: SubtaskArgs, ctx: ToolContext) -> ToolResult:
        if ctx.delegate is None:
            raise ToolError(t("Burada alt görev açılamıyor. İşi kendin yap."))
        return ToolResult(
            t("Yardımcının sonucu:\n{istek}", istek=await ctx.delegate(args.istek)), quoted=True
        )
