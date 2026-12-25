"""``alt_gorev``: uzun araştırmayı ayrı bir bağlama taşır; konuşmaya yalnızca sonucu girer."""

from __future__ import annotations

from pydantic import BaseModel, Field

from neurox.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult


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
        return [Action(ActionKind.SEARCH, args.istek, f"Alt görev: {args.istek[:120]}", offline=True)]

    async def run(self, args: SubtaskArgs, ctx: ToolContext) -> ToolResult:
        if ctx.delegate is None:
            raise ToolError("Burada alt görev açılamıyor. İşi kendin yap.")
        return ToolResult(f"Yardımcının sonucu:\n{await ctx.delegate(args.istek)}", quoted=True)
