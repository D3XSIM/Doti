"""Gerçek masaüstünde görev seti: Hesap Makinesi, Not Defteri, Ayarlar, Dosya Gezgini.

    uv run python evals/masaustu.py --tekrar 3 --evet

FARE VE KLAVYE KENDİLİĞİNDEN HAREKET EDER. ``--evet`` verilmeden çalışmaz. Ctrl+Alt+Esc hepsini bitirir,
fareyi oynatmak o andaki işlemi durdurur. FACEIT ya da oyun açıkken başlamaz. Model yalnızca görevin
programına dokunabilir; dosya ve komut araçları verilmez, dosyalar geçici klasördedir, Ayarlar'da hiçbir
şey değiştirilmez. Deneme sırasında açılan pencereler sonunda kapatılır, önceden açık olanlara dokunulmaz.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import re
import subprocess
import sys
import tempfile
import time
import winreg
from datetime import datetime
from pathlib import Path

from neurox.core.agent import Agent, AgentConfig
from neurox.core.config import PermissionRules, home_dir
from neurox.core.events import Answer, ApprovalAnswer, ApprovalRequest, Notice, ToolFinished
from neurox.core.paths import fold
from neurox.core.permissions import Decision, Mode, PermissionEngine, Verdict
from neurox.core.undo import UndoStore
from neurox.desktop import guard, windows
from neurox.desktop.session import Desktop
from neurox.providers.base import Provider, TextDelta
from neurox.tools.apps import OpenTool
from neurox.tools.base import ActionKind, ToolContext, ToolError, ToolRegistry
from neurox.tools.desktop import OpenSetTool, desktop_set

CALC, NOTEPAD, SETTINGS, EXPLORER = "calculatorapp.exe", "notepad.exe", "systemsettings.exe", "explorer.exe"


def windows_version() -> str:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
        return str(winreg.QueryValueEx(key, "DisplayVersion")[0])


def screen_size() -> str:
    metrics = ctypes.WinDLL("user32").GetSystemMetrics
    with windows.physical_pixels():
        return f"{metrics(0)}\\D+{metrics(1)}"


# ``ekran``: programın penceresinde sonunda görünmesi gereken; ``cevap``: modelin söylemesi gereken.
# ``dosyalar`` önceden hazırlanır, ``ac`` onlardan biriyle programı açar ("." klasörün kendisi).
TASKS: list[dict] = [
    {"id": "hesap-carpma", "program": CALC, "istek": "hesap makinesini aç, 47 ile 89'u çarp, sonucu söyle",
     "ekran": r"4\.?183", "cevap": r"4\.?183"},
    {"id": "hesap-karekok", "program": CALC, "istek": "hesap makinesini açıp 1764'ün karekökünü hesapla",
     "ekran": r"görüntü\w* .{0,12}\b42\b", "cevap": r"\b42\b"},
    {"id": "hesap-bilimsel", "program": CALC, "istek": "hesap makinesini aç ve bilimsel moda geçir",
     "ekran": r"bilimsel hesap makinesi modu|«sinüs|«pi»"},
    {"id": "not-ekle", "program": NOTEPAD, "dosyalar": {"liste.txt": "ekmek\n"}, "ac": "liste.txt",
     "istek": "Not Defteri'nde açık olan listenin sonuna yeni satıra yoğurt ekle ve kaydet",
     "sonra": {"liste.txt": r"^ekmek\s+yoğurt\s*$"}},
    {"id": "not-degistir", "program": NOTEPAD, "ac": "not.txt",
     "dosyalar": {"not.txt": "Toplantı salı günü. Salı sabahı ara.\n"},
     "istek": "Not Defteri'nde açık notta salı yazan yerleri çarşamba yap ve kaydet",
     "sonra": {"not.txt": r"(?i)^toplantı çarşamba günü\. çarşamba sabahı ara\.\s*$"}},
    {"id": "not-turkce", "program": NOTEPAD, "dosyalar": {"bos.txt": ""}, "ac": "bos.txt",
     "istek": "Not Defteri'nde açık olan boş dosyaya 'Çağrı şöyle dedi: İyi günler!' yazıp kaydet",
     "sonra": {"bos.txt": r"^Çağrı şöyle dedi: İyi günler!\s*$"}},
    {"id": "ayar-surum", "program": SETTINGS, "istek": "Ayarlar'dan Windows sürümüme bakıp söyle",
     "cevap": windows_version},
    {"id": "ayar-cozunurluk", "program": SETTINGS, "istek": "Ayarlar'dan ekran çözünürlüğümü bulup söyle",
     "cevap": screen_size},
    {"id": "ayar-bluetooth", "program": SETTINGS, "istek": "Ayarlar'da Bluetooth ve cihazlar sayfasını aç",
     "ekran": r"bluetooth ve cihazlar.{0,40}\[seçili|cihaz ekle"},
    {"id": "gezgin-klasore-gir", "program": EXPLORER, "ac": ".",
     "dosyalar": {"raporlar/ocak.txt": "a", "resimler/x.txt": "b"},
     "istek": "Dosya Gezgini'nde açık klasördeki raporlar klasörünün içine gir, içinde ne var söyle",
     "ekran": r"pencere: «raporlar", "cevap": r"ocak"},
    {"id": "gezgin-yeni-klasor", "program": EXPLORER, "ac": ".", "dosyalar": {"a.txt": "a"},
     "istek": "Dosya Gezgini'nde açık olan klasörün içinde Faturalar adında yeni klasör oluştur",
     "sonra": {"Faturalar": ""}},
    {"id": "gezgin-ad-degistir", "program": EXPLORER, "ac": ".", "dosyalar": {"eski.txt": "x"},
     "istek": "Dosya Gezgini'nde açık klasördeki eski.txt dosyasının adını yeni.txt yap",
     "sonra": {"yeni.txt": "^x$"}},
]  # fmt: skip


class OnlyThisProgram(PermissionEngine):
    """Okuma da görevin programıyla sınırlı: kullanıcının öteki pencerelerinin içeriği modele gitmez."""

    program = ""

    def decide(self, actions, *, cloud=False) -> Decision:
        for action in actions:
            on_screen = action.kind in (ActionKind.INPUT, ActionKind.SCREEN)
            if on_screen and not action.target.startswith((f"{self.program}:", "pencere listesi")):
                return Decision(Verdict.DENY, f"Yalnızca {self.program} penceresine dokunabilirsin.")
        return super().decide(actions, cloud=cloud)


class Approver:
    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        kinds = (ActionKind.INPUT, ActionKind.SCREEN, ActionKind.APP)
        allowed = all(a.kind in kinds and not a.risk for a in request.actions)
        return ApprovalAnswer(Answer.ONCE if allowed else Answer.DENY)

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        return False


def start(task: dict, folder: Path) -> None:
    for name, text in task.get("dosyalar", {}).items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    if "ac" in task:
        before = {w.handle for w in windows.list_windows()}
        subprocess.Popen([task["program"], str((folder / task["ac"]).resolve())])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            front = windows.front_window()
            if front and front.program == task["program"] and front.handle not in before:
                break
            time.sleep(0.2)
        time.sleep(1)


def close_new(program: str, before: set[int]) -> None:
    """Yalnızca deneme sırasında açılan pencerelere kapatma isteği gönderir."""
    post = ctypes.WinDLL("user32").PostMessageW
    for opened in windows.list_windows():
        if opened.program == program and opened.handle not in before:
            post(ctypes.c_void_p(opened.handle), 0x0010, 0, 0)  # WM_CLOSE
    time.sleep(1)


def problems_of(task: dict, desktop: Desktop, folder: Path, answer: str, before: set[int]) -> list[str]:
    problems = []
    if "ekran" in task:
        opened = [
            w for w in windows.list_windows() if w.program == task["program"] and w.handle not in before
        ]
        seen = "\n".join(desktop.look(w) for w in opened if not w.minimized)
        if not re.search(task["ekran"], seen, re.I):
            problems.append(f"ekranda yok: {task['ekran']} ({len(opened)} pencere)")
    if "cevap" in task:
        wanted = task["cevap"]() if callable(task["cevap"]) else task["cevap"]
        if not re.search(wanted, answer, re.I):
            problems.append(f"cevapta yok: {wanted} ({answer[-80:]!r})")
    for name, pattern in task.get("sonra", {}).items():
        path = folder / name
        if not path.exists():
            problems.append(f"yok: {name}")
        elif path.is_file() and not re.search(pattern, path.read_text(encoding="utf-8-sig")):
            problems.append(f"içerik uymuyor: {name} {path.read_text(encoding='utf-8-sig')[:80]!r}")
    return problems


async def run_task(provider: Provider, task: dict, thinking: bool) -> dict:
    with tempfile.TemporaryDirectory(prefix="neurox-masaustu-", ignore_cleanup_errors=True) as name:
        root = Path(name).resolve()  # noqa: ASYNC240
        folder = root / "deneme"
        folder.mkdir()
        before = {w.handle for w in windows.list_windows()}
        desktop = Desktop()
        engine = OnlyThisProgram(PermissionRules(), folder, Mode.NORMAL)
        engine.program = task["program"]
        registry = ToolRegistry([OpenTool(), OpenSetTool()])
        registry.add_set(desktop_set(desktop))
        context = ToolContext(folder, UndoStore(root / "geri"), "eval", can_stop=True)
        config = AgentConfig(max_steps=25, max_tokens=4096, thinking=thinking)
        agent = Agent(provider, registry, engine, context, Approver(), config)
        answer, calls, errors, problems = "", [], [], []
        begun = time.perf_counter()
        try:
            await asyncio.to_thread(start, task, folder)
            async with asyncio.timeout(240):
                async for event in agent.run(task["istek"]):
                    if isinstance(event, TextDelta):
                        answer += event.text
                    elif isinstance(event, Notice) and event.level == "hata":
                        problems.append(f"tur hatayla bitti: {event.text}")
                    elif isinstance(event, ToolFinished):
                        answer += "\n"
                        calls.append(
                            f"{event.call.name} {json.dumps(event.call.arguments, ensure_ascii=False)}"
                        )
                        if event.result.is_error:
                            errors.append(f"{event.call.name}: {event.result.text[:300]}")
            problems += await asyncio.to_thread(problems_of, task, desktop, folder, answer, before)
        except TimeoutError:
            problems.append("240 saniyede bitmedi")
        except ToolError as error:
            problems.append(f"sonuç okunamadı: {error}")
        finally:
            await asyncio.to_thread(close_new, task["program"], before)
    return {
        "gorev": task["id"],
        "grup": "masaustu",
        "basarili": not problems,
        "neden": problems,
        "sure": round(time.perf_counter() - begun, 1),
        "araclar": calls,
        "arac_hatalari": errors,
        "cevap": answer.strip()[-600:],
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tekrar", type=int, default=1)
    parser.add_argument("--gorev", default="", help="kimliğinde bu geçen görevler")
    parser.add_argument("--dusunme", choices=["acik", "kapali"], default="acik")
    parser.add_argument("--evet", action="store_true", help="fare ve klavyenin kullanılmasını kabul et")
    options = parser.parse_args()
    if not options.evet:
        print("Bu deneme fareyi ve klavyeyi kullanır. Kabul ediyorsan --evet ile çalıştır.")
        return 2
    if reason := guard.game_running():
        print(f"Başlamadı: {reason}.")
        return 2
    tasks = [t for t in TASKS if fold(options.gorev) in fold(t["id"])]

    from yerel_model import open_local_provider

    this, loop = asyncio.current_task(), asyncio.get_running_loop()
    emergency = guard.EmergencyStop()
    if not emergency.start(lambda: loop.call_soon_threadsafe(this.cancel)):
        print("Başlamadı: Ctrl+Alt+Esc kısayolu kurulamadı.")
        return 2
    results: list[dict] = []
    try:
        async with open_local_provider(vision=False) as provider:
            for task in tasks:
                for _ in range(options.tekrar):
                    result = await run_task(provider, task, options.dusunme == "acik")
                    results.append(result)
                    mark = "✓" if result["basarili"] else "✗"
                    print(
                        f"{mark} {result['gorev']:<20} {result['sure']:>6}s {result['neden'] or ''}",
                        flush=True,
                    )
    except asyncio.CancelledError:
        print("Ctrl+Alt+Esc ile durduruldu.")
    finally:
        emergency.close()
        out = home_dir() / "olcumler" / f"masaustu-{datetime.now():%Y%m%d-%H%M%S}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"masaustu: {sum(r['basarili'] for r in results)}/{len(results)}")
    return 0 if results and all(r["basarili"] for r in results) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main()))
