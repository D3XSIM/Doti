"""Her oturumda bulunan temel araçlar."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from doti.browser.session import Browser
from doti.core.store import Store
from doti.tools.apps import OpenTool
from doti.tools.base import Tool, ToolRegistry, ToolSet
from doti.tools.browser import browser_set
from doti.tools.desktop import OpenSetTool, desktop_set
from doti.tools.files import (
    DeleteTool,
    EditTool,
    ListTool,
    MakeFolderTool,
    MoveTool,
    ReadTool,
    SearchTool,
    WriteTool,
)
from doti.tools.memory import MemoryTool, RecallTool
from doti.tools.schedule import schedule_set
from doti.tools.shell import CommandTool
from doti.tools.subtask import SubtaskTool
from doti.tools.web import ReadPageTool, WebSearchTool


def core_tools() -> list[Tool]:
    return [
        ReadTool(),
        WriteTool(),
        EditTool(),
        ListTool(),
        SearchTool(),
        MoveTool(),
        MakeFolderTool(),
        DeleteTool(),
        CommandTool(),
        OpenTool(),
        WebSearchTool(),
        ReadPageTool(),
    ]


def default_registry(
    browser: Browser | None = None,
    store: Store | None = None,
    model: Callable[[], tuple[str, str]] = lambda: ("yerel", ""),
    extra_sets: Sequence[ToolSet] = (),
    may_recall: Callable[[], bool] = lambda: True,
) -> ToolRegistry:
    """Temel araçlar ile istenince açılan setler. Verilen tarayıcıyı kapatmak çağıranın işidir.

    ``model``: zamanlanan görevin kullanacağı sağlayıcı ve model. ``extra_sets``: MCP sunucuları.
    ``may_recall``: kullanıcı eski sohbetlere bakılmasını kapatmadı mı?
    """
    registry = ToolRegistry([*core_tools(), SubtaskTool()])
    registry.add(OpenSetTool(registry))
    registry.add_set(desktop_set())
    registry.add_set(browser_set(browser or Browser()))
    if store:
        registry.add(MemoryTool(store))
        registry.add(RecallTool(store, may_recall))
        registry.add_set(schedule_set(store, model))
    for tool_set in extra_sets:
        registry.add_set(tool_set)
    return registry
