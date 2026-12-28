"""Alt görev: uzun bir okuma işini temiz bağlamda yapan, yalnızca okuyabilen yardımcı."""

from __future__ import annotations

from dataclasses import replace

from doti.core.agent import Agent
from doti.core.events import Notice, ToolFinished, ToolStarted, TurnFinished
from doti.core.language import t
from doti.core.prompt import side_prompt
from doti.tools.base import ToolError, ToolRegistry

_TOOLS = ("dosya_oku", "klasor_listele", "dosya_ara", "web_ara", "sayfa_oku")
_MAX_STEPS = 25


class _SideAgent(Agent):
    def _system_text(self) -> str:
        return side_prompt(self.context.cwd)

    def _hear(self, text: str) -> None:
        """İşi kullanıcı değil model yazdı: izin motoruna kullanıcı sözü diye gitmez."""
        self._provenance.hear(text)

    def _with_mode_note(self, text: str) -> str:
        return text  # plan modunda da okuyup sonucu yazar, plan yazmaz

    async def _false_claim(self, *_args: object) -> str:
        return ""  # hiçbir şeyi değiştiremediğini asıl ajan biliyor


async def run_side(parent: Agent, task: str) -> str:
    """Yardımcının son cevabı. İzinleri, okuduklarının izi ve bulut sınırı asıl ajanla ortaktır."""
    tools = [tool for name in _TOOLS if (tool := parent.tools.get(name))]
    side = _SideAgent(
        parent.provider,
        ToolRegistry(tools),
        parent.permissions,
        replace(parent.context),
        parent.approver,
        replace(parent.config, max_steps=min(_MAX_STEPS, parent.config.max_steps)),
    )
    side._cloud_tokens, side._cloud_limit = parent._cloud_tokens, parent._cloud_limit
    problem, reason = "", ""
    try:
        async for event in side.run(task):
            if isinstance(event, ToolStarted | ToolFinished | Notice):
                parent.on_side_event(event)
            if isinstance(event, Notice) and event.level == "hata":
                problem = event.text
            if isinstance(event, TurnFinished):
                reason = event.reason
    finally:
        parent._cloud_tokens, parent._cloud_limit = side._cloud_tokens, side._cloud_limit
        parent.session_usage += side.session_usage
    last = side.history[-1] if side.history else None
    answer = last.text.strip() if last and last.role == "assistant" else ""
    if reason in ("hata", "bütçe") or not answer:
        raise ToolError(
            t("Alt görev sonuç veremedi. {problem}", problem=problem).strip() + t(" İşi kendin yap.")
        )
    return answer
