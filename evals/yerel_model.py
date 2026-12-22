"""Ölçüm betikleri için kurulu yerel modeli açar; hiçbir şey indirmez."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from neurox.core.config import Settings
from neurox.engine import setup
from neurox.providers.local import ChatCompletionsProvider


@asynccontextmanager
async def open_local_provider(vision: bool = False) -> AsyncIterator[ChatCompletionsProvider]:
    settings = Settings.load()
    plan = await setup.prepare(settings)
    if plan.downloads:
        sys.exit("Yerel model kurulu değil. Önce: uv run neurox kur")
    installation = await setup.install(plan)
    server = setup.create_server(installation, settings, vision=vision, on_notice=print)
    try:
        await server.ensure_running()
        provider = ChatCompletionsProvider.for_engine(server)
        yield provider
        await provider.close()
    finally:
        await server.stop()
