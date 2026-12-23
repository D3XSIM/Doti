"""Her oturumda bulunan temel araçlar."""

from __future__ import annotations

from neurox.tools.apps import OpenTool
from neurox.tools.base import Tool, ToolRegistry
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
from neurox.tools.shell import CommandTool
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


def default_registry() -> ToolRegistry:
    """Temel araçlar ile istenince açılan setler."""
    registry = ToolRegistry([*core_tools(), OpenSetTool()])
    registry.add_set(desktop_set())
    return registry
