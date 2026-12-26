"""Playwright'ın okunaklı ağaç yazısını, tarayıcının kullandığı JSON ağacına çevirir."""

from __future__ import annotations

import re
from textwrap import dedent
from typing import Any

_NODE = re.compile(r'([\w-]+)(?: "((?:[^"\\]|\\.)*)")?((?: \[[^\]]*\])*)(?:: (.*)|:?)', re.DOTALL)
_KEY = re.compile(r"'((?:[^']|'')*)'(.*)", re.DOTALL)
_MARK = re.compile(r"\[([\w-]+)(?:=([^\]]*))?\]")


def tree(text: str) -> list[dict[str, Any]]:
    root: dict[str, Any] = {}
    stack = [root]
    for line in dedent(text).strip("\n").split("\n"):
        body = line.lstrip(" ")
        if not body:
            continue
        del stack[(len(line) - len(body)) // 2 + 1 :]
        body = body.removeprefix("- ")
        if body.startswith("/"):
            name, _, value = body[1:].partition(": ")
            stack[-1][name] = _plain(value)
            continue
        node = _node(body)
        stack[-1].setdefault("children", []).append(node)
        stack.append(node)
    return root.get("children", [])


def _node(body: str) -> dict[str, Any]:
    if key := _KEY.fullmatch(body):
        body = key[1].replace("''", "'") + key[2]
    match = _NODE.fullmatch(body)
    assert match, body
    role, name, marks, value = match.groups()
    node: dict[str, Any] = {"role": role}
    if name:
        node["name"] = name
    if value:
        node["text"] = _plain(value)
    for mark, setting in _MARK.findall(marks or ""):
        node["ariaHidden" if mark == "aria-hidden" else mark] = setting or True
    return node


def _plain(value: str) -> str:
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else value
