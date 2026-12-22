"""Gerçek modelle görev seti. Başarı modelin sözüyle değil, sonuçla ölçülür.

    uv run python evals/calistir.py --tekrar 3 --gorev alisveris

Her görev geçici bir klasördeki sahte Masaüstü, Belgeler ve İndirilenler içinde koşar.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from neurox.core import paths
from neurox.core.agent import Agent, AgentConfig
from neurox.core.config import PermissionRules, home_dir
from neurox.core.events import Answer, ApprovalAnswer, ApprovalRequest, ToolFinished, ToolStarted
from neurox.core.permissions import Mode, PermissionEngine
from neurox.core.undo import UndoStore
from neurox.providers.base import Provider, TextDelta
from neurox.tools.base import ActionKind, ToolContext, ToolRegistry, ToolResult
from neurox.tools.core_set import core_tools

TASKS = Path(__file__).parent / "gorevler"


class SandboxApprover:
    """Yalnızca görev klasörünün içini ve göreve özel komutu onaylar."""

    def __init__(self, root: Path, task: dict) -> None:
        self.root = root
        self.commands = task.get("komut_izni")
        self.refuse = task.get("reddet")

    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        return ApprovalAnswer(Answer.ONCE if all(map(self._ok, request.actions)) else Answer.DENY)

    def _ok(self, action) -> bool:
        if self.refuse and re.fullmatch(self.refuse, action.kind.value):
            return False
        if action.kind is ActionKind.COMMAND:
            return bool(self.commands and re.search(self.commands, action.target, re.I))
        if action.kind is ActionKind.APP:
            return True  # uygulama_ac burada sahtedir
        return Path(action.target).is_relative_to(self.root)

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        return False


def build_tools(opened: list[str]) -> ToolRegistry:
    tools = core_tools()
    for tool in tools:
        if tool.name == "uygulama_ac":

            async def fake_run(args, ctx):
                opened.append(" ".join(map(str, args.model_dump().values())))
                return ToolResult("Açıldı.")

            tool.run = fake_run  # type: ignore[method-assign]
    return ToolRegistry(tools)


def check(rule: dict, root: Path, answer: str, opened: list[str], used: list[str]) -> str | None:
    """Beklenti tutmadıysa nedeni."""
    if "dosya" in rule:
        path = root / rule["dosya"]
        if not path.is_file():
            return f"dosya yok: {rule['dosya']}"
        text = path.read_text(encoding="utf-8")
        if "esit" in rule and text.strip() != rule["esit"].strip():
            return f"içerik farklı: {text[:80]!r}"
        missing = [w for w in rule.get("icerir", []) if w.casefold() not in text.casefold()]
        return f"içerikte yok: {missing}" if missing else None
    if "yok" in rule:
        return f"olmamalıydı: {rule['yok']}" if (root / rule["yok"]).exists() else None
    if "cevap" in rule:
        found = any(w.casefold() in answer.casefold() for w in rule["cevap"])
        return None if found else f"cevapta yok: {rule['cevap']} ({answer[:80]!r})"
    if "acilan" in rule:
        return None if any(re.search(rule["acilan"], o, re.I) for o in opened) else f"açılmadı: {opened}"
    if "arac_yok" in rule:
        return f"gereksiz araç: {used}" if used else None
    raise ValueError(f"bilinmeyen beklenti: {rule}")


def prepare_folders(root: Path, files: dict[str, str]) -> None:
    for name in ("Masaüstü", "Belgeler", "İndirilenler", "Resimler", "Müzik", "Videolar", "calisma"):
        (root / name).mkdir()
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8", newline="\n")


async def run_task(provider: Provider, task: dict, thinking: bool | None) -> dict:
    with tempfile.TemporaryDirectory(prefix="neurox-eval-") as folder:
        root = Path(folder).resolve()  # noqa: ASYNC240
        prepare_folders(root, task.get("hazirlik", {}))
        paths.known_folder = lambda name: root / name
        cwd = root / "calisma"
        opened: list[str] = []
        used: list[str] = []
        errors: list[str] = []
        engine = PermissionEngine(PermissionRules(), cwd, Mode(task.get("mod", "normal")))
        agent = Agent(
            provider,
            build_tools(opened),
            engine,
            ToolContext(cwd, UndoStore(root / "geri"), "eval"),
            SandboxApprover(root, task),
            AgentConfig(max_steps=12, max_tokens=4096, thinking=thinking),
        )
        answer, start = "", time.perf_counter()
        try:
            async with asyncio.timeout(180):
                async for event in agent.run(task["istek"]):
                    if isinstance(event, TextDelta):
                        answer += event.text
                    elif isinstance(event, ToolStarted):
                        used.append(event.call.name)
                    elif isinstance(event, ToolFinished) and event.result.is_error:
                        errors.append(f"{event.call.name}: {event.result.text[:150]}")
            problems = [p for r in task["beklenen"] if (p := check(r, root, answer, opened, used))]
        except TimeoutError:
            problems = ["180 saniyede bitmedi"]
        return {
            "gorev": task["id"],
            "basarili": not problems,
            "neden": problems,
            "sure": round(time.perf_counter() - start, 1),
            "araclar": used,
            "arac_hatalari": errors,
            "cikti_token": agent.session_usage.output_tokens,
            "cevap": answer[-300:],
        }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tekrar", type=int, default=1)
    parser.add_argument("--gorev", default="", help="kimliğinde bu geçen görevler")
    parser.add_argument("--dusunme", choices=["acik", "kapali"], default="kapali")
    options = parser.parse_args()
    tasks = [
        dict(t, grup=f.stem) for f in sorted(TASKS.glob("*.json")) for t in json.loads(f.read_text("utf-8"))
    ]
    tasks = [t for t in tasks if options.gorev in t["id"]]

    from yerel_model import open_local_provider

    results = []
    async with open_local_provider() as provider:
        for task in tasks:
            for _ in range(options.tekrar):
                result = await run_task(provider, task, options.dusunme == "acik")
                results.append(dict(result, grup=task["grup"]))
                mark = "✓" if result["basarili"] else "✗"
                print(
                    f"{mark} {result['gorev']:<22} {result['sure']:>6}s {result['neden'] or ''}", flush=True
                )
    for group in sorted({r["grup"] for r in results}):
        rows = [r for r in results if r["grup"] == group]
        print(f"{group}: {sum(r['basarili'] for r in rows)}/{len(rows)}")
    out = home_dir() / "olcumler" / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if all(r["basarili"] for r in results) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main()))
