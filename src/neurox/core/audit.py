"""Yapılan ve reddedilen işlemlerin yerel günlüğü."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime

from neurox.core.config import logs_dir
from neurox.tools.base import Action


def record(tool: str, actions: Sequence[Action], outcome: str) -> None:
    """Dosya içerikleri yazılmaz, yalnızca hedefler. Günlük yazılamazsa iş durmaz."""
    entry = {
        "zaman": datetime.now().astimezone().isoformat(timespec="seconds"),
        "araç": tool,
        "sonuç": outcome,
        "işlemler": [{"tür": a.kind.value, "hedef": a.target} for a in actions],
    }
    try:
        logs_dir().mkdir(parents=True, exist_ok=True)
        with (logs_dir() / "islemler.jsonl").open("a", encoding="utf-8", errors="backslashreplace") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass
