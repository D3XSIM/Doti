"""Kullanıcının mesajından doğru şey mi not ediliyor? Gerçek yerel modelle ölçer.

``uv run python evals/hafiza.py`` ; sonuna grubun adı yazılırsa yalnızca o grup

``hafiza.json``: "bekle" boşsa hiçbir şey not edilmemeli; doluysa her desen bir notta geçmeli, fazladan not da
olmamalı. "duzelt": yeni not eklenmemeli, bu numaralı not değişmeli. "secim" sorunun yazılışı seçilirken
kullanıldı, ötekiler sonradan yazıldı.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

from yerel_model import open_local_provider

from doti.core import memory
from doti.core.language import use
from doti.core.messages import Message
from doti.core.store import Note
from doti.providers.base import Completed, GenOptions, Provider

CASES = Path(__file__).with_suffix(".json")


async def learn(provider: Provider, case: dict) -> tuple[list[memory.Finding], str]:
    """``Agent.learn`` gibi."""
    said = [text for text in case["mesaj"] if not memory.holds_secret(text)]
    if not said:
        return [], "(sorulmadı: gizli)"
    notes = [Note(number, text) for number, text in enumerate(case.get("notlar", []), 1)]
    if not memory.may_tell_something(said, case.get("once", [])):
        return [], "(sorulmadı)"
    asked = memory.question(said, case.get("once", []), notes)
    answer = await ask(provider, asked, 300)
    kept = []
    for finding in memory.findings(answer, [*case.get("once", []), *said], notes):
        if memory.is_private(topic := await ask(provider, memory.topic_question(finding), 10)):
            answer += f"\n(özel: {finding.text} → {topic})"
        else:
            kept.append(finding)
    return kept, answer


async def ask(provider: Provider, question: str, limit: int) -> str:
    async for event in provider.stream([Message("user", question)], [], GenOptions(limit, False, 0.0)):
        if isinstance(event, Completed):
            return event.message.text
    return ""


def problem(case: dict, found: list[memory.Finding]) -> str:
    texts = [finding.text for finding in found]
    if missing := [p for p in case["bekle"] if not any(re.search(p, text) for text in texts)]:
        return f"not edilmedi: {missing}"
    if extra := [text for text in texts if not any(re.search(p, text) for p in case["bekle"])]:
        return f"gereksiz not: {extra}"
    if "duzelt" in case and [finding.number for finding in found] != [case["duzelt"]]:
        return "eski not düzeltilmedi"
    return ""


async def main(only: str = "") -> None:
    async with open_local_provider() as provider:
        for group, cases in json.loads(CASES.read_text(encoding="utf-8")).items():
            if only not in group:
                continue
            missed = extra = 0
            start = time.perf_counter()
            for case in cases:
                use(case.get("dil", "tr"))
                found, answer = await learn(provider, case)
                if wrong := problem(case, found):
                    is_extra = wrong.startswith("gereksiz")
                    missed, extra = missed + (not is_extra), extra + is_extra
                    print(f"  ✗ {case['mesaj'][-1][:90]!r}: {wrong}\n      {answer!r}")
                elif "-v" in sys.argv:
                    print(f"  ✓ {case['mesaj'][-1][:70]!r}: {[(f.number, f.text) for f in found]}")
            print(
                f"{group}: {len(cases) - missed - extra}/{len(cases)} doğru, {missed} kaçtı, "
                f"{extra} gereksiz, soru başına {(time.perf_counter() - start) / len(cases):.1f} sn",
                flush=True,
            )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main(*[word for word in sys.argv[1:] if word != "-v"][:1]))
