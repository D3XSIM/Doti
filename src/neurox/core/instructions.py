"""Çalışma klasöründeki ``NEUROX.md``: o projede hep geçerli talimatlar."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

FILE_NAME = "NEUROX.md"
MAX_CHARS = 8000
_MAX_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class Instructions:
    path: Path
    text: str
    cut: bool  # uzun olduğu için sonu alınmadı

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8", "surrogatepass")).hexdigest()


def read_instructions(folder: Path) -> Instructions | None:
    path = folder / FILE_NAME
    try:
        with path.open("rb") as file:
            data = file.read(_MAX_BYTES)
    except OSError:
        return None
    text = data.decode("utf-8-sig", "replace").replace("\r\n", "\n").strip()
    return Instructions(path, text[:MAX_CHARS], len(text) > MAX_CHARS) if text else None
