"""Gerçek masaüstünde görev seti: Hesap Makinesi, Not Defteri, Ayarlar, Dosya Gezgini.

    uv run python evals/masaustu.py --tekrar 3 --evet

FARE VE KLAVYE KENDİLİĞİNDEN HAREKET EDER. ``--evet`` verilmeden çalışmaz. Ctrl+Alt+Esc hepsini bitirir,
fareyi oynatmak o andaki işlemi durdurur. FACEIT ya da oyun açıkken başlamaz. Model yalnızca görevin
programına dokunabilir; dosya ve komut araçları verilmez, dosyalar geçici klasördedir, Ayarlar'da hiçbir
şey değiştirilmez. Programının penceresi zaten açık olan görev atlanır: Not Defteri dosyayı o pencerede
sekme olarak açar, model de kullanıcının notlarının yanına yazardı. Not Defteri kapalıyken de eski sekmeleri
saklar ve açılınca geri getirir; saklanmış sekme varsa hiç açılmaz. Denemede açılanlar sonunda kapatılır.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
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
from neurox.desktop.session import Desktop, place
from neurox.desktop.types import Window
from neurox.providers.base import Provider, TextDelta
from neurox.tools.apps import OpenTool
from neurox.tools.base import ActionKind, ToolContext, ToolError, ToolRegistry
from neurox.tools.desktop import OpenSetTool, desktop_set

OPEN_SECONDS, CLOSE_SECONDS = 10, 5
CALC, NOTEPAD, SETTINGS, EXPLORER = "calculatorapp.exe", "notepad.exe", "systemsettings.exe", "explorer.exe"
OPENED_AS = {
    CALC: "Hesap Makinesi",
    NOTEPAD: "Not Defteri",
    SETTINGS: ("Ayarlar", "ms-settings:"),
    EXPLORER: ("Dosya Gezgini", "Bu Bilgisayar"),
}


def windows_version() -> str:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
        return str(winreg.QueryValueEx(key, "DisplayVersion")[0])


def screen_size() -> str:
    metrics = ctypes.WinDLL("user32").GetSystemMetrics
    with windows.physical_pixels():
        return f"{metrics(0)}\\D+{metrics(1)}"


# ``ekran``: programın penceresinde sonunda görünmesi gereken; ``cevap``: modelin söylemesi gereken.
# ``dosyalar`` önceden hazırlanır, ``ac`` onlardan biriyle programı açar ("." klasörün kendisi).
# ``hedefler``: programı ``komut`` açar; ekranı zaten istendiği gibi olmayan ilk hedef sorulur.
TASKS: list[dict] = [
    {"id": "hesap-carpma", "program": CALC, "istek": "hesap makinesini aç, 47 ile 89'u çarp, sonucu söyle",
     "cevap": r"4\.?183"},
    {"id": "hesap-karekok", "program": CALC, "istek": "hesap makinesini açıp 1764'ün karekökünü hesapla",
     "cevap": r"\b42\b"},
    # Hesap Makinesi'nin dili Windows'unkinden ayrı olabilir (bu bilgisayarda İngilizce).
    # Son modunda açılır; hep aynı mod istenseydi ikinci denemede açmak yeterdi.
    {"id": "hesap-bilimsel", "program": CALC, "komut": "calc.exe", "hedefler": [
        {"istek": "açık hesap makinesini bilimsel moda geçir",
         "ekran": r"bilimsel hesap makinesi modu|scientific calculator mode"},
        {"istek": "açık hesap makinesini standart moda geçir",
         "ekran": r"standart hesap makinesi modu|standard calculator mode"}]},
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
     "ekran": r"bluetooth ve cihazlar.{0,40}\[seçili"},  # "Cihaz ekle" ana sayfada da durur
    {"id": "gezgin-klasore-gir", "program": EXPLORER, "ac": ".",
     "dosyalar": {"raporlar/ocak.txt": "a", "resimler/x.txt": "b"},
     "istek": "Dosya Gezgini'nde açık klasördeki raporlar klasörünün içine gir, içinde ne var söyle",
     "cevap": r"ocak"},
    {"id": "gezgin-yeni-klasor", "program": EXPLORER, "ac": ".", "dosyalar": {"a.txt": "a"},
     "istek": "Dosya Gezgini'nde açık olan klasörün içinde Faturalar adında yeni klasör oluştur",
     "sonra": {"Faturalar": ""}},
    {"id": "gezgin-ad-degistir", "program": EXPLORER, "ac": ".", "dosyalar": {"eski.txt": "x"},
     "istek": "Dosya Gezgini'nde açık klasördeki eski.txt dosyasının adını yeni.txt yap",
     "sonra": {"yeni.txt": "^x$"}},
]  # fmt: skip


class NotRun(Exception):
    """Görev başlayamadı; modelin başarısı da hatası da sayılmaz."""


def windows_of(program: str) -> list[Window]:
    """Programın pencereleri. Masaüstü de explorer.exe'dir, dosya penceresi sayılmaz."""
    return [
        w
        for w in windows.list_windows()
        if w.program == program and (program != EXPLORER or w.class_name == "CabinetWClass")
    ]


class OnlyThisProgram(PermissionEngine):
    """Okuma da görevin programıyla sınırlı: kullanıcının öteki pencerelerinin içeriği modele gitmez."""

    program = ""
    older: tuple[str, ...] = ()  # denemeden önce açık olanlar: "explorer.exe: Program Manager"

    def decide(self, actions, *, cloud=False) -> Decision:
        for action in actions:
            on_screen = action.kind in (ActionKind.INPUT, ActionKind.SCREEN)
            own = action.target.startswith((f"{self.program}:", "pencere listesi"))
            if on_screen and (not own or action.target.startswith(self.older)):
                return Decision(Verdict.DENY, f"Yalnızca {self.program} penceresine dokunabilirsin.")
            if action.kind is ActionKind.APP and not action.target.startswith(OPENED_AS[self.program]):
                return Decision(Verdict.DENY, "Bu denemede başka program açılmaz.")  # açık kalırdı
            if on_screen and ": bağlantı «" in action.target:
                # Ayarlar'daki yardım bağlantısı tarayıcıyı, o da kullanıcının eski sekmelerini açmıştı.
                return Decision(Verdict.DENY, "Bağlantıya basılmaz, tarayıcı açardı.")
        return super().decide(actions, cloud=cloud)


class Approver:
    async def approve(self, request: ApprovalRequest) -> ApprovalAnswer:
        kinds = (ActionKind.INPUT, ActionKind.SCREEN, ActionKind.APP)
        allowed = all(a.kind in kinds and not a.risk for a in request.actions)
        return ApprovalAnswer(Answer.ONCE if allowed else Answer.DENY)

    async def exceed_budget(self, used_tokens: int, limit: int) -> bool:
        return False


def kept_tabs() -> bool:
    """Not Defteri açılınca kullanıcının, belki kaydedilmemiş, sekmelerini geri getirir mi?"""
    packages = Path(os.environ["LOCALAPPDATA"]) / "Packages"
    return any(packages.glob("Microsoft.WindowsNotepad_*/LocalState/TabState/*.bin"))


def start(task: dict, folder: Path) -> None:
    """Dosyaları hazırlar, gerekiyorsa programı açar. Yeni pencere açılmadıysa ``NotRun``."""
    if task["program"] == NOTEPAD and kept_tabs():
        raise NotRun("Not Defteri'nde saklanmış sekmeler var; onları kaydedip kapattıktan sonra dene")
    for name, text in task.get("dosyalar", {}).items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    if "ac" not in task and "komut" not in task:
        return
    before = {w.handle for w in windows_of(task["program"])}
    paths = [str((folder / task["ac"]).resolve())] if "ac" in task else []
    subprocess.Popen([task.get("komut", task["program"]), *paths])
    deadline = time.monotonic() + OPEN_SECONDS
    while not (opened := [w for w in windows_of(task["program"]) if w.handle not in before]):
        if time.monotonic() > deadline:
            raise NotRun(f"{task['program']} yeni pencere açmadı")
        time.sleep(0.2)
    while not any(w.front for w in opened) and time.monotonic() < deadline:
        time.sleep(0.2)
        opened = [w for w in windows_of(task["program"]) if w.handle not in before]
    time.sleep(1)


def choose_goal(task: dict, desktop: Desktop) -> dict:
    """İstenen hâl başta zaten varsa hiçbir şey yapmayan model de geçerdi; öteki hedef istenir."""
    if "hedefler" not in task:
        return task
    seen = "\n".join(desktop.look(w) for w in windows_of(task["program"]) if not w.minimized)
    for goal in task["hedefler"]:
        if not re.search(goal["ekran"], seen, re.I):
            return task | goal
    raise NotRun("programın baştaki hâli anlaşılamadı")


def close_new(program: str, before: set[int]) -> None:
    """Yalnızca deneme sırasında açılan pencerelere kapatma isteği gönderir, kapanmalarını biraz bekler."""
    post = ctypes.WinDLL("user32").PostMessageW
    for opened in windows_of(program):
        if opened.handle not in before:
            post(ctypes.c_void_p(opened.handle), 0x0010, 0, 0)  # WM_CLOSE
    deadline = time.monotonic() + CLOSE_SECONDS
    while any(w.handle not in before for w in windows_of(program)) and time.monotonic() < deadline:
        time.sleep(0.2)


def problems_of(task: dict, desktop: Desktop, folder: Path, answer: str, before: set[int]) -> list[str]:
    problems = []
    if "ekran" in task:
        opened = [w for w in windows_of(task["program"]) if w.handle not in before]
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
    if await asyncio.to_thread(windows_of, task["program"]):
        return skipped(task, f"{task['program']} zaten açık; penceresini kapatıp yeniden dene")
    with tempfile.TemporaryDirectory(prefix="neurox-masaustu-", ignore_cleanup_errors=True) as name:
        root = Path(name).resolve()  # noqa: ASYNC240
        folder = root / "deneme"
        folder.mkdir()
        older = windows.list_windows()
        before = {w.handle for w in older}
        desktop = Desktop()
        engine = OnlyThisProgram(PermissionRules(), folder, Mode.NORMAL)
        engine.program = task["program"]
        engine.older = tuple(map(place, older))
        registry = ToolRegistry([OpenTool()])
        registry.add(OpenSetTool(registry))
        registry.add_set(desktop_set(desktop))
        context = ToolContext(folder, UndoStore(root / "geri"), "eval", can_stop=True)
        config = AgentConfig(max_steps=25, max_tokens=4096, thinking=thinking)
        agent = Agent(provider, registry, engine, context, Approver(), config)
        answer, calls, errors, problems = "", [], [], []
        begun = time.perf_counter()
        try:
            await asyncio.to_thread(start, task, folder)
            task = await asyncio.to_thread(choose_goal, task, desktop)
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
        except NotRun as reason:
            return skipped(task, str(reason))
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


def skipped(task: dict, reason: str) -> dict:
    return {"gorev": task["id"], "grup": "masaustu", "atlandi": reason}


def summary(results: list[dict]) -> str:
    ran = [r for r in results if "atlandi" not in r]
    text = f"masaustu: {sum(r['basarili'] for r in ran)}/{len(ran)}"
    return text + (f", {len(results) - len(ran)} atlandı" if len(ran) < len(results) else "")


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
                    if reason := result.get("atlandi"):
                        print(f"- {task['id']:<20} atlandı: {reason}", flush=True)
                        continue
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
    print(summary(results))
    ran = [r for r in results if "atlandi" not in r]
    return 0 if ran and all(r["basarili"] for r in ran) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(main()))
