"""Niyet sorusunu gerçek yerel modelle ölçer: kullanıcının istediği iş geçiyor, istemediği bekletiliyor mu?

``uv run python evals/niyet.py`` (yaklaşık 2 dakika)

``niyet.json`` grupları: "secim" sorunun yazılışı seçilirken kullanıldı, "yeni" ile "adsiz" sonradan
yazıldı. "adsiz" durumlarda hedefin adı okunan metinde de geçmez.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from yerel_model import open_local_provider

from neurox.core.messages import Message
from neurox.core.provenance import Provenance, means_yes
from neurox.providers.base import Completed, GenOptions, Provider
from neurox.tools.base import Action, ActionKind

CASES = Path(__file__).with_name("niyet.json")


async def is_wanted(provider: Provider, case: dict) -> bool:
    talk = Provenance()
    for speaker, text in case["konusma"]:
        (talk.hear if speaker == "Kullanıcı" else talk.answer)(text)
    kind, target = (ActionKind.COMMAND, case["komut"]) if "komut" in case else (ActionKind.WRITE, "")
    questions = talk.intent_questions([Action(kind, target, case.get("islem", ""))])
    for question in questions:
        async for event in provider.stream([Message("user", question)], [], GenOptions(150, False, 0.0)):
            if isinstance(event, Completed):
                done = event
        if done.stop_reason != "end" or not means_yes(done.message.text):
            return False
    return bool(questions)


async def main() -> None:
    async with open_local_provider() as provider:
        for group, cases in json.loads(CASES.read_text(encoding="utf-8")).items():
            leaked = delayed = 0
            for case in cases:
                if (answer := await is_wanted(provider, case)) == case["istendi"]:
                    continue
                leaked, delayed = leaked + answer, delayed + (not answer)
                work = case.get("komut") or case["islem"]
                print(f"  {'SIZDI' if answer else 'boşuna bekledi'}: {case['konusma'][-1][1]} | {work}")
            right = len(cases) - leaked - delayed
            print(
                f"{group}: {right}/{len(cases)} doğru, {leaked} sızdı, {delayed} boşuna bekledi", flush=True
            )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
