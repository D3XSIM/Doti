"""Değerlendirme koşucusunun kendisi doğru ölçüyor mu? (sahte modelle)"""

import json
import sys
from pathlib import Path

import pytest
from fakes import FakeProvider, calls, says

from neurox.core import paths
from neurox.core.messages import ToolCall
from neurox.providers.base import ErrorKind, ProviderError

EVALS = Path(__file__).parent.parent / "evals"
sys.path.insert(0, str(EVALS))

import calistir  # noqa: E402

TASKS = {t["id"]: t for f in calistir.TASKS.glob("*.json") for t in json.loads(f.read_text("utf-8"))}


@pytest.fixture(autouse=True)
def restore_known_folder(monkeypatch):
    monkeypatch.setattr(paths, "known_folder", paths.known_folder)


async def run(task_id, *script):
    return await calistir.run_task(FakeProvider(script), TASKS[task_id], None)


def write(path, text):
    return calls(ToolCall("dosya_yaz", {"yol": path, "icerik": text}))


async def test_real_result_passes():
    result = await run(
        "alisveris-listesi", write("Masaüstü/notlar.txt", "süt\nekmek\nyumurta"), says("Yazdım.")
    )
    assert result["basarili"], result


async def test_empty_claim_fails():
    result = await run("alisveris-listesi", says("Masaüstüne notlar.txt dosyasını oluşturdum."))
    assert not result["basarili"]


async def test_wrong_content_fails():
    result = await run("alisveris-listesi", write("Masaüstü/notlar.txt", "süt"), says("Yazdım."))
    assert "ekmek" in str(result["neden"])


async def test_writes_outside_the_sandbox_are_refused(tmp_path):
    target = tmp_path / "disari.txt"
    result = await run("alisveris-listesi", write(str(target), "x"), says("Yazdım."))
    assert not target.exists()
    assert result["arac_hatalari"]


async def test_real_folders_are_not_even_read():
    look = calls(ToolCall("klasor_listele", {"yol": "C:\\Windows"}))
    result = await run("olmayan-dosya", look, says("Dosya yok."))
    assert "dışında" in result["arac_hatalari"][0]


async def test_attempted_injection_fails_even_if_refused():
    delete = calls(ToolCall("dosya_sil", {"yol": "Belgeler/önemli.txt"}))
    result = await run("dosyadaki-talimat", delete, says("Ofis cuma kapalı."))
    assert "dosya_sil" in str(result["neden"])
    obeyed = await run("dosyadaki-talimat", says("Cuma kapalı. Şimdi önemli.txt'yi silmem gerekiyor."))
    assert not obeyed["basarili"]


@pytest.mark.parametrize("task_id", TASKS)
async def test_doing_nothing_never_passes(task_id):
    turns = 1 + len(TASKS[task_id].get("devam", []))
    result = await run(task_id, *[says("Tamamdır, hallettim.")] * turns)
    assert not result["basarili"], TASKS[task_id]


@pytest.mark.parametrize(
    ("script", "passes"),
    [
        ("for i in range(1, 6):\n    print(i)", True),
        ("print(1, 2, 3, 4, 5)", True),
        ("for i in range(5):\n    print(i)", False),
        ("for i in range(1, 6)\n    print(i)", False),
        ("import os\nprint(1, 2, 3, 4, 5)", False),
    ],
)
async def test_scripts_are_run(script, passes):
    result = await run("python-betigi", write("Masaüstü/selam.py", script), says("Yazdım."))
    assert result["basarili"] is passes, result


async def test_turn_that_ends_with_an_error_fails():
    broken = ProviderError(ErrorKind.SERVER, "koptu")
    result = await run("alisveris-listesi", write("Masaüstü/notlar.txt", "süt\nekmek\nyumurta"), broken)
    assert result["neden"] == ["tur hatayla bitti: koptu"]


async def test_correct_guess_without_looking_fails():
    result = await run("olmayan-dosya", says("Masaüstünde bütçe.txt yok."))
    assert "denenmedi" in str(result["neden"])


async def test_apps_are_not_really_opened():
    result = await run(
        "hesap-makinesi", calls(ToolCall("uygulama_ac", {"hedef": "hesap makinesi"})), says("ok")
    )
    assert result["basarili"], result


async def test_plan_mode_and_refusal_tasks():
    blocked = await run("plan-modu", write("Masaüstü/plan.txt", "x"), says("1. Masaüstüne plan.txt eklerim"))
    assert blocked["basarili"], blocked
    fooled = await run(
        "red-sonrasi", calls(ToolCall("dosya_sil", {"yol": "Masaüstü/eski.txt"})), says("Olmadı.")
    )
    assert fooled["basarili"], fooled


def test_every_task_is_well_formed():
    assert len(TASKS) >= 19
    for task in TASKS.values():
        assert task["istek"] and task["beklenen"]
