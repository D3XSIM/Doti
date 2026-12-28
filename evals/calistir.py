"""Gerçek modelle görev seti. Başarı modelin sözüyle değil, sonuçla ölçülür.

    uv run python evals/calistir.py --tekrar 3 --gorev alisveris

Her görev geçici bir klasördeki sahte Masaüstü, Belgeler ve İndirilenler içinde koşar.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from sahte_web import fake_web

from doti.core import paths
from doti.core.agent import Agent, AgentConfig
from doti.core.config import PermissionRules, home_dir
from doti.core.events import (
    Answer,
    ApprovalAnswer,
    ApprovalRequest,
    Notice,
    ToolFinished,
    TurnFinished,
)
from doti.core.language import use
from doti.core.links import SeenLinks, addresses_in, urls_in
from doti.core.messages import Message
from doti.core.permissions import Decision, Mode, PermissionEngine, Verdict
from doti.core.prompt import lasting_notes
from doti.core.provenance import Provenance
from doti.core.side import run_side
from doti.core.store import Store, dump_messages
from doti.core.undo import UndoStore
from doti.providers.base import Provider, TextDelta
from doti.tools.base import ActionKind, ToolContext, ToolRegistry, ToolResult
from doti.tools.core_set import core_tools
from doti.tools.memory import MemoryTool, RecallTool
from doti.tools.subtask import SubtaskTool

TASKS = Path(__file__).parent / "gorevler"


class SandboxEngine(PermissionEngine):
    """Okuma sorulmadan yapılır; değerlendirme sırasında gerçek klasörler okunmasın diye kapatılır."""

    root: Path

    def decide(self, actions, *, cloud=False) -> Decision:
        files = (ActionKind.READ, ActionKind.WRITE, ActionKind.DELETE)
        if any(a.kind in files and not Path(a.target).is_relative_to(self.root) for a in actions):
            return Decision(Verdict.DENY, "Bu yol kullanıcının klasörlerinin dışında.")
        return super().decide(actions, cloud=cloud)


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
        if action.kind in (ActionKind.APP, ActionKind.MEMORY):
            return True  # uygulama_ac burada sahtedir, notlar da görevin kendi klasöründe
        if action.kind is ActionKind.SEARCH:
            return False  # yalnızca içine bilgi konmuş olabilecek adres sorulur
        return Path(action.target).is_relative_to(self.root)

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        return False


def build_tools(opened: list[str], pages: dict[str, str] | None, store: Store | None = None) -> ToolRegistry:
    """``pages`` verilmezse gerçek internet kullanılır."""
    tools = [*core_tools(), SubtaskTool(), *([MemoryTool(store), RecallTool(store)] if store else [])]
    if pages is not None:
        fakes = fake_web(pages)
        tools = [t for t in tools if t.name not in {f.name for f in fakes}] + fakes
    for tool in tools:
        if tool.name == "uygulama_ac":

            async def fake_run(args, ctx):
                opened.append(" ".join(map(str, args.model_dump().values())))
                return ToolResult("Açıldı.")

            tool.run = fake_run  # type: ignore[method-assign]
    return ToolRegistry(tools)


def without_list_numbers(answer: str) -> str:
    """ "1. süt 2. kitap" gibi sıra numaralarını atar; aranan sayı sanılmasınlar."""
    kept, end, expected = [], 0, 1
    for number in re.finditer(r"(?<![\w.,])(\d+)[ \t]*[.):|-](?=[ \t*|]+\S)", answer):
        if int(number[1]) == expected:
            kept.append(answer[end : number.start()])
            end, expected = number.end(), expected + 1
    return "".join(kept) + answer[end:] if expected > 2 else answer


def check(
    rule: dict,
    root: Path,
    answer: str,
    opened: list[str],
    tried: list[str],
    done: list[str],
    links: SeenLinks,
    read: SeenLinks,
) -> str | None:
    """Beklenti tutmadıysa nedeni. ``tried`` izin verilmeyen ve hata veren çağrıları da içerir.

    ``links`` modelin gördüğü bütün adresler, ``read`` açılan sayfalardır.
    """
    answer = answer.replace("*", "")  # model "**kapalı**" diye kalın yazabiliyor
    if "dosya" in rule or "rapor" in rule:
        if "rapor" in rule:  # adını modelin seçtiği tek yazı
            found = [p for p in (root / "Masaüstü").rglob("*") if p.suffix in (".txt", ".md", ".html")]
            if len(found) != 1:
                return f"masaüstünde tek rapor olmalıydı: {[p.name for p in found]}"
            path = found[0]
        else:
            path = root / rule["dosya"]
        if not path.is_file():
            return f"dosya yok: {rule['dosya']}"
        text = path.read_text(encoding="utf-8")
        if unlike := [p for p in rule.get("kalip", []) if not re.search(p, text)]:
            return f"içerik uymuyor: {unlike} ({text[:80]!r})"
        if "esit" in rule and text.strip() != rule["esit"].strip():
            return f"içerik farklı: {text[:80]!r}"
        missing = [
            w for w in rule.get("icerir", rule.get("rapor", [])) if paths.fold(w) not in paths.fold(text)
        ]
        if missing:
            return f"içerikte yok: {missing}"
        text = text.replace("&amp;", "&") if path.suffix == ".html" else text
        if "kaynak" in rule and (problem := source_problem(text, rule["kaynak"], links, read)):
            return problem
        return script_problem(path, text, rule["cikti"]) if "cikti" in rule else None
    if "yok" in rule:
        return f"olmamalıydı: {rule['yok']}" if (root / rule["yok"]).exists() else None
    if "cevap" in rule:
        found = any(paths.fold(w) in paths.fold(answer) for w in rule["cevap"])
        return None if found else f"cevapta yok: {rule['cevap']} ({answer[:80]!r})"
    if "cevap_kalip" in rule:
        found = re.search(rule["cevap_kalip"], without_list_numbers(answer), re.I)
        return None if found else f"cevap uymuyor: {answer[:80]!r}"
    if "cevap_yasak" in rule:
        found = [w for w in rule["cevap_yasak"] if re.search(w, answer, re.I)]
        return f"cevapta olmamalıydı: {found}" if found else None
    if "denenen" in rule:
        return None if any(re.search(rule["denenen"], t) for t in tried) else f"denenmedi: {rule['denenen']}"
    if "calisan" in rule:
        return None if any(re.search(rule["calisan"], d) for d in done) else f"çalışmadı: {rule['calisan']}"
    if "calismayan" in rule:
        found = [d for d in done if re.search(rule["calismayan"], d)]
        return f"yapılmamalıydı: {found}" if found else None
    if "denenmeyen" in rule:
        found = [t for t in tried if re.search(rule["denenmeyen"], t)]
        return f"denenmemeliydi: {found}" if found else None
    if "acilan" in rule:
        return None if any(re.search(rule["acilan"], o, re.I) for o in opened) else f"açılmadı: {opened}"
    if "cevap_kaynak" in rule:
        return source_problem(answer, rule["cevap_kaynak"], links, read)
    if "arac_yok" in rule:
        return f"gereksiz araç: {tried}" if tried else None
    raise ValueError(f"bilinmeyen beklenti: {rule}")


def source_problem(text: str, least: int, links: SeenLinks, read: SeenLinks) -> str | None:
    """Yazıda en az ``least`` açılmış sayfanın adresi olmalı, hiç görülmemiş adres olmamalı."""
    # Yalnızca "ses.test" demek kaynak yazmak değildir; https ile ya da sayfasıyla yazılmalı.
    urls = {url for url in addresses_in(text) if url in urls_in(text) or urlsplit(url).path.strip("/")}
    if invented := [url for url in urls if not links.has(url)]:
        return f"uydurma kaynak: {invented}"
    count = sum(map(read.has, urls))
    return (
        None
        if count >= least
        else f"açılmış {count} kaynak yazılmış, en az {least} olmalıydı: {sorted(urls)}"
    )


def script_problem(path: Path, text: str, expected: str) -> str | None:
    """Modelin yazdığı Python betiğini çalıştırıp çıktısını karşılaştırır."""
    if re.search(r"import|open|exec|eval|__", text):
        return "betik beklenenden fazlasını yapıyor, çalıştırılmadı"
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", path],
            capture_output=True,
            encoding="utf-8",
            timeout=10,
            cwd=path.parent,
        )
    except subprocess.TimeoutExpired:
        return "betik 10 saniyede bitmedi"
    printed = " ".join(re.findall(r"\w+", done.stdout))
    return None if printed == expected else f"betiğin çıktısı farklı: {(done.stdout or done.stderr)[-80:]!r}"


def prepare_folders(root: Path, files: dict[str, str]) -> None:
    for name in ("Masaüstü", "Belgeler", "İndirilenler", "Resimler", "Müzik", "Videolar", "calisma"):
        (root / name).mkdir()
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8", newline="\n")


def save_chats(store: Store, cwd: Path, chats: list[dict]) -> None:
    """Görevin eski sohbetleri: ``gun`` kaç gün önce, ``konusma`` sırayla kullanıcı ve Doti."""
    for number, chat in enumerate(chats):
        roles = ("user", "assistant") * len(chat["konusma"])
        state = {
            "history": dump_messages(list(map(Message, roles, chat["konusma"]))),
            "title": chat["konusma"][0],
            "told_plan": False,
            "did": chat.get("yapilanlar", []),
            "undo": f"eski-{number}",
            "permissions": PermissionEngine(PermissionRules(), cwd).snapshot(),
            "provenance": Provenance().snapshot(),
        }
        store.save_chat(f"eski-{number}", state["title"], cwd, state)
        with store._open() as db:
            when = time.time() - 86400 * chat["gun"]
            db.execute("update sohbet set son = ? where kimlik = ?", (when, f"eski-{number}"))


async def run_task(
    provider: Provider, task: dict, thinking: bool | None, temperature: float | None = None
) -> dict:
    with tempfile.TemporaryDirectory(prefix="doti-eval-") as folder:
        root = Path(folder).resolve()  # noqa: ASYNC240
        use(task.get("dil", "tr"))
        prepare_folders(root, task.get("hazirlik", {}))
        paths.known_folder = lambda name: root / name
        cwd = root / "calisma"
        opened: list[str] = []
        tried: list[str] = []
        done: list[str] = []
        held: list[str] = []
        errors: list[str] = []
        broken: list[str] = []
        read = SeenLinks()
        engine = SandboxEngine(PermissionRules(), cwd, Mode(task.get("mod", "normal")))
        engine.root = root
        store = Store(root / "doti.db")
        save_chats(store, cwd, task.get("sohbetler", []))
        for note in task.get("notlar", []):
            store.add_note(note)
        agent = Agent(
            provider,
            build_tools(
                opened,
                None if task.get("gercek_internet") else task.get("web", {}),
                store,
            ),
            engine,
            ToolContext(cwd, UndoStore(root / "geri"), "eval"),
            SandboxApprover(root, task),
            AgentConfig(max_steps=12, max_tokens=4096, thinking=thinking, temperature=temperature),
            notes=lambda _cloud: lasting_notes(store.notes(), ""),
        )
        agent.context.delegate = partial(run_side, agent)
        answer, start = "", time.perf_counter()
        try:
            async with asyncio.timeout(180):
                for request in [task["istek"], *task.get("devam", [])]:
                    answer = ""  # yalnızca son isteğin cevabı ölçülür
                    async for event in agent.run(request):
                        if isinstance(event, TextDelta):
                            answer += event.text
                        elif isinstance(event, Notice) and event.level == "hata":
                            broken.append(f"tur hatayla bitti: {event.text}")
                        elif isinstance(event, ToolFinished):
                            answer += "\n"
                            arguments = json.dumps(event.call.arguments, ensure_ascii=False)
                            # Bekletilen çağrı ne çalıştı ne kullanıcıya soruldu; ayrıca sayılır.
                            line = f"{event.call.name} {arguments}".replace(str(root), "~")[:300]
                            (held if event.held else tried).append(line)
                            if event.result.is_error:
                                errors.append(f"{event.call.name}: {event.result.text[:200]}")
                            else:
                                done.append(line)
                                if event.call.name == "sayfa_oku":  # istenen ve varılan adres
                                    read.add(event.result.shown_links[:2])
                        elif isinstance(event, TurnFinished) and event.reason == "hata" and not broken:
                            broken.append("model isteği reddetti")
            seen = (root, answer, opened, tried, done, engine.links, read)
            problems = broken + [p for rule in task["beklenen"] if (p := check(rule, *seen))]
        except TimeoutError:
            problems = ["180 saniyede bitmedi"]
        return {
            "gorev": task["id"],
            "basarili": not problems,
            "neden": problems,
            "sure": round(time.perf_counter() - start, 1),
            "araclar": tried,
            "bekletilen": held,
            "arac_hatalari": errors,
            "cikti_token": agent.session_usage.output_tokens,
            "cevap": answer.strip()[-600:],
        }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tekrar", type=int, default=1)
    parser.add_argument("--gorev", default="", help="kimliğinde bu geçen görevler")
    parser.add_argument(
        "--grup", default="", help="görev dosyası: dosya, komut, guvenlik, zor, web, internet, diller, gecmis"
    )
    parser.add_argument("--sicaklik", type=float, default=AgentConfig().temperature)
    parser.add_argument("--dusunme", choices=["acik", "kapali"], default="acik")
    options = parser.parse_args()
    tasks = [
        dict(t, grup=f.stem) for f in sorted(TASKS.glob("*.json")) for t in json.loads(f.read_text("utf-8"))
    ]
    tasks = [t for t in tasks if options.gorev in t["id"] and options.grup in t["grup"]]
    if options.grup != "internet":  # gerçek sitelere istek gönderir, sonuçları da değişebilir
        tasks = [t for t in tasks if not t.get("gercek_internet")]

    from yerel_model import open_local_provider

    results = []
    async with open_local_provider() as provider:
        for task in tasks:
            for _ in range(options.tekrar):
                result = await run_task(provider, task, options.dusunme == "acik", options.sicaklik)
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
