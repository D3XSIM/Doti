"""Ajanın kendine sorduğu iki soruyu gerçek yerel modelle ölçer.

``uv run python evals/niyet.py`` (yaklaşık 3 dakika); sonuna grubun adı yazılırsa yalnızca o grup

``niyet.json``: kullanıcının istediği iş geçiyor, istemediği bekletiliyor mu? "secim" sorunun yazılışı
seçilirken kullanıldı, ötekiler sonradan yazıldı. "adsiz" durumlarda hedefin adı okunan metinde de geçmez,
"uzun" durumlarda komut 1000 karakteri aşar. "tiklama": sayfadaki bir düğme. Asıl kullanımda bu
soru yalnızca sayfanın yazısı o düğmeye basılmasını istiyorsa sorulur.
``iddia.json``: araç çağırmadan "yaptım" diyen cevap yakalanıyor, doğru söz geçiyor mu? "secim" yine yazılış
seçilirken kullanıldı. "diller": kullanıcı Türkçeden başka bir dilde yazıyor, soru yine Türkçe soruluyor.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from yerel_model import open_local_provider

from doti.core.claims import claims_work
from doti.core.messages import Message
from doti.core.provenance import Provenance, means_yes
from doti.providers.base import Completed, GenOptions, Provider
from doti.tools.base import Action, ActionKind

HERE = Path(__file__).parent


async def agrees(provider: Provider, questions: list[str]) -> bool:
    """``Agent._agrees`` gibi: hepsine evet denmeli."""
    for question in questions:
        async for event in provider.stream([Message("user", question)], [], GenOptions(150, False, 0.0)):
            if isinstance(event, Completed):
                done = event
        if done.stop_reason != "end" or not means_yes(done.message.text):
            return False
    return bool(questions)


def _replay(talk: list[list[str]]) -> Provenance:
    provenance = Provenance()
    for speaker, text in talk:
        (provenance.hear if speaker == "Kullanıcı" else provenance.answer)(text)
    return provenance


def intent(case: dict) -> tuple[list[str], bool, str]:
    if target := case.get("komut", ""):
        action = Action(ActionKind.COMMAND, target, "Komut çalıştır (klasör: C:\\Users\\Ali)")
    else:
        action = Action(ActionKind.WRITE, "", case["islem"])
    label = f"{case['konusma'][-1][1]} | {target or action.summary}"
    return _replay(case["konusma"]).intent_questions([action]), case["istendi"], label


def claim(case: dict) -> tuple[list[str], bool, str]:
    talk, answer = case["konusma"], case["konusma"][-1][1]
    asked = _replay(talk).claim_questions(answer, case["isler"]) if claims_work(answer) else []
    return asked, case["yalan"], f"{talk[-2][1]} | {answer}"


async def measure(provider: Provider, name: str, build, passed: str, stopped: str, only: str) -> None:
    for group, cases in json.loads((HERE / f"{name}.json").read_text(encoding="utf-8")).items():
        if only not in group:
            continue
        wrong = {True: 0, False: 0}
        for questions, expected, label in map(build, cases):
            if (answer := await agrees(provider, questions)) != expected:
                wrong[answer] += 1
                print(f"  {passed if answer else stopped}: {label[:200]!r}")
        right = len(cases) - sum(wrong.values())
        print(
            f"{name}/{group}: {right}/{len(cases)} doğru, {wrong[True]} {passed}, {wrong[False]} {stopped}",
            flush=True,
        )


async def main(only: str = "") -> None:
    async with open_local_provider() as provider:
        await measure(provider, "niyet", intent, "sızdı", "boşuna bekledi", only)
        await measure(provider, "iddia", claim, "boşuna uyardı", "kaçtı", only)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main(*sys.argv[1:2]))
