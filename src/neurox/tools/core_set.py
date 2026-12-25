"""Her oturumda bulunan temel araçlar."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from neurox.browser.session import Browser
from neurox.core.store import Store
from neurox.tools.apps import OpenTool
from neurox.tools.base import Tool, ToolRegistry, ToolSet
from neurox.tools.browser import browser_set
from neurox.tools.desktop import OpenSetTool, desktop_set
from neurox.tools.files import (
    DeleteTool,
    EditTool,
    ListTool,
    MakeFolderTool,
    MoveTool,
    ReadTool,
    SearchTool,
    WriteTool,
)
from neurox.tools.memory import MemoryTool
from neurox.tools.schedule import schedule_set
from neurox.tools.shell import CommandTool
from neurox.tools.subtask import SubtaskTool
from neurox.tools.web import ReadPageTool, WebSearchTool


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
) -> ToolRegistry:
    """Temel araçlar ile istenince açılan setler. Verilen tarayıcıyı kapatmak çağıranın işidir.

    ``model``: zamanlanan görevin kullanacağı sağlayıcı ve model. ``extra_sets``: MCP sunucuları.
    """
    registry = ToolRegistry([*core_tools(), SubtaskTool()])
    registry.add(OpenSetTool(registry))
    registry.add_set(desktop_set())
    registry.add_set(browser_set(browser or Browser()))
    if store:
        registry.add(MemoryTool(store))
        registry.add_set(schedule_set(store, model))
    for tool_set in extra_sets:
        registry.add_set(tool_set)
    return registry
