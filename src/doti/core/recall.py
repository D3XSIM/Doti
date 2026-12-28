"""Eski sohbetlerde arama. Araçların çıktısına değil, yalnızca konuşulana ve yapılan işlere bakılır."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from doti.core.context import summary_in
from doti.core.paths import fold
from doti.core.prompt import without_own_notes
from doti.core.store import SavedChat, Store, StoreError

_MAX_SEARCHED = 300  # sohbet
_MAX_QUOTES = 4  # sohbet başına
_QUOTE_CHARS = 280
_STEM = 5  # "bütçemizi" yazan "bütçe"yi de bulsun


@dataclass(frozen=True, slots=True)
class Found:
    chat: SavedChat
    permissions: dict[str, Any]  # sohbetin kısıtları; bkz. ``PermissionEngine.take_over``
    quotes: list[tuple[str, str]]  # konuşan ("user" ya da "assistant") ve sözü
    did: list[str]  # araçlarla yapılan işler


def find_chats(store: Store, words: str, open_chat: str) -> Iterator[Found]:
    """En uygundan başlayarak. Sözcük verilmezse en yeniden eskiye.

    ``open_chat``: açık olan sohbetin geri alma kimliği; kendisi aranmaz.
    """
    patterns = _patterns(words)
    if not patterns:
        yield from (_found(chat, state, _opening(state)) for chat, state in _states(store, open_chat))
        return
    ranked = []
    for age, (chat, state) in enumerate(_states(store, open_chat)):
        lines = [(speaker, text, _matches(patterns, text)) for speaker, text in _spoken(state)]
        everywhere = _matches(patterns, "\n".join([chat.title, *state["did"]])).union(*(m for *_, m in lines))
        if len(everywhere) * 2 < len(patterns):
            continue
        best = sorted(
            (index for index, (*_, m) in enumerate(lines) if m), key=lambda index: -len(lines[index][2])
        )
        chosen: set[int] = set()
        for index in best:
            if len(chosen) < _MAX_QUOTES:
                chosen |= {index, _answer_to(lines, index)}
        quotes = [(lines[index][0], _around(patterns, lines[index][1])) for index in sorted(chosen)]
        ranked.append((-len(everywhere), age, _found(chat, state, quotes or _opening(state))))
    yield from (found for *_, found in sorted(ranked, key=lambda item: item[:2]))


def said_here(history: list[dict[str, Any]], words: str) -> list[tuple[str, str]]:
    """Aranan, açık sohbette de geçiyorsa son iki yeri: model onu eski sohbettekiyle karıştırabiliyor."""
    if not (patterns := _patterns(words)):
        return []
    lines = _spoken({"history": history})
    found = [line for line in lines if len(_matches(patterns, line[1])) * 2 >= len(patterns)]
    return [(speaker, _around(patterns, text)) for speaker, text in found[-2:]]


def _patterns(words: str) -> list[re.Pattern[str]]:
    # Çincede sözcükler bitişik yazılır, başı aranmaz.
    return [
        re.compile(re.escape(stem) if stem > "\u3040" else rf"(?<!\w){re.escape(stem)}")
        for stem in {word[:_STEM] for word in re.findall(r"\w+", fold(words))}
    ]


def _found(chat: SavedChat, state: dict[str, Any], quotes: list[tuple[str, str]]) -> Found:
    return Found(chat, state["permissions"], quotes, state["did"][-5:])


def _states(store: Store, open_chat: str) -> Iterator[tuple[SavedChat, dict[str, Any]]]:
    for chat in store.chats(limit=_MAX_SEARCHED):
        try:
            state = store.load_chat(chat.id)
        except (StoreError, ValueError):
            continue  # bu arada silindi ya da bozuk
        if state["undo"] != open_chat:
            yield chat, state


def _spoken(state: dict[str, Any]) -> Iterator[tuple[str, str]]:
    for message in state["history"]:
        speaker, text = message["role"], message["text"]
        if speaker not in ("user", "assistant") or message["is_note"]:
            continue
        if speaker == "user":
            text = without_own_notes(text)
            if parts := summary_in(text):
                yield "assistant", parts[0]  # özetlenen konuşma artık yalnızca burada
                text = parts[1]
        if text := " ".join(text.split()):
            yield speaker, text


def _answer_to(lines: list[tuple[str, str, set[int]]], index: int) -> int:
    """Soruda geçen sözcük cevapta geçmeyebilir; aranan ise çoğu zaman cevaptır."""
    if lines[index][0] == "user":
        while index + 1 < len(lines) and lines[index + 1][0] == "assistant":
            index += 1
    return index


def _opening(state: dict[str, Any]) -> list[tuple[str, str]]:
    """İlk istek ile son cevap: sohbetin ne hakkında olduğu ve nasıl bittiği."""
    lines = list(_spoken(state))
    asked = next((line for line in lines if line[0] == "user"), None)
    answered = next((line for line in reversed(lines) if line[0] == "assistant"), None)
    return [(speaker, _cut(text, 0)) for speaker, text in filter(None, (asked, answered))]


def _matches(patterns: list[re.Pattern[str]], text: str) -> set[int]:
    folded = fold(text)
    return {index for index, pattern in enumerate(patterns) if pattern.search(folded)}


def _around(patterns: list[re.Pattern[str]], text: str) -> str:
    """Aranan sözcüğün çevresi, geçmiyorsa başı. ``fold`` uzunluğu değiştirebilir; yaklaşık yeri yeter."""
    folded = fold(text)
    first = min((match.start() for pattern in patterns if (match := pattern.search(folded))), default=0)
    return _cut(text, max(0, int(first * len(text) / max(len(folded), 1)) - _QUOTE_CHARS // 3))


def _cut(text: str, start: int) -> str:
    if len(text) <= _QUOTE_CHARS:
        return text
    start = min(start, len(text) - _QUOTE_CHARS)
    end = start + _QUOTE_CHARS
    return f"{'… ' if start else ''}{text[start:end].strip()}{' …' if end < len(text) else ''}"
