"""MCP testlerinin sahte sunucusu: ``python mcp_sunucu.py`` ya da ``python mcp_sunucu.py http PORT``."""

import asyncio
import base64
import os
import subprocess
import sys

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
server = MCPServer("sahte", log_level="WARNING")


@server.tool(description="Yazıyı geri verir", annotations=ToolAnnotations(read_only_hint=True))
def yanki(metin: str) -> str:
    return f"yankı: {metin}"


@server.tool()
def not_ekle(baslik: str, etiketler: list[str] | None = None) -> str:
    return f"eklendi: {baslik} {etiketler}"


@server.tool()
def ortam(ad: str) -> str:
    return os.environ.get(ad, "(yok)")


@server.tool()
def resim() -> Image:
    return Image(data=PNG, format="png")


@server.tool()
def hata() -> str:
    raise ToolError("olmadı")


@server.tool()
def ol() -> str:
    os._exit(3)


@server.tool()
def cocuk() -> str:
    """Sunucunun başlattığı süreç; bağlantı kapanınca o da kapanmalı."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL)
    return str(child.pid)


@server.tool()
async def bekle(saniye: float) -> str:
    await asyncio.sleep(saniye)
    return "uyandı"


if __name__ == "__main__":
    if sys.argv[1:2] == ["http"]:
        server.run("streamable-http", host="127.0.0.1", port=int(sys.argv[2]))
    else:
        server.run()
