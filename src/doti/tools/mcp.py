"""MCP istemcisi: kullanıcının ayarlara yazdığı sunucuların araçları.

Her sunucu bir araç setidir ve ``arac_seti_ac`` ile açılınca başlatılır. Sunucu ayrı bir programdır: Doti'nin
klasör kuralları yalnızca ona gönderilen değerlere uygulanır, onun kendi yaptıklarına değil.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import platform
import re
import shutil
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from pydantic import BaseModel, ConfigDict

from doti.core.config import McpServer, logs_dir
from doti.core.language import t
from doti.core.links import urls_in
from doti.core.messages import Image
from doti.core.permissions import server_source
from doti.providers import keys
from doti.providers.base import ToolSpec
from doti.tools.base import Action, ActionKind, Tool, ToolContext, ToolError, ToolResult, ToolSet

if TYPE_CHECKING:
    from mcp import Client
    from mcp.types import CallToolResult
    from mcp.types import Tool as RemoteTool

CONNECT_SECONDS = 60.0  # npx ilk çalışmada paketi indirir
CALL_SECONDS = 120.0
MAX_SCHEMA_CHARS = 24_000  # bir sunucunun araç tanımları; fazlası yerel modelin bağlamına sığmaz
_MAX_DESCRIPTION = 600
_MAX_ERROR = 10_000
_MAX_RESULT = 1_000_000  # harf; gerisi zaten modele sığmaz, denetlenirken pencere donardı
_MAX_DEPTH = 6
_MAX_IMAGE_BYTES = 5 * 1024 * 1024
_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
_SECRET = "anahtar:"


class _AnyArgs(BaseModel):
    """Alanları sunucu denetler."""

    model_config = ConfigDict(extra="allow")


class ServerError(ToolError):
    """Metnini sunucu yazdı; modele güvenilir söz gibi gitmez."""


class Connection:
    """Tek sunucuya bağlantı. Kütüphane açma ve kapamayı aynı görevde ister; o görev burada yaşar."""

    def __init__(self, name: str, server: McpServer) -> None:
        self.name = name
        self.server = server
        self._client: Client | None = None
        self._owner: asyncio.Task[None] | None = None
        self._closing = asyncio.Event()
        self._lock = asyncio.Lock()
        self._secrets: set[str] = set()

    @property
    def is_open(self) -> bool:
        return self._client is not None

    async def client(self) -> Client:
        async with self._lock:
            if self._client is None:
                await self._connect()
            assert self._client is not None
            return self._client

    async def close(self) -> None:
        """Başlatılan sunucu süreci de alt süreçleriyle kapanır."""
        if self._owner:
            self._closing.set()
            await asyncio.wait([self._owner])
        self._client = self._owner = None

    async def _connect(self) -> None:
        await self.close()
        self._closing = asyncio.Event()
        ready: asyncio.Future[Client] = asyncio.get_running_loop().create_future()
        self._owner = asyncio.create_task(self._own(ready))
        try:
            self._client = await asyncio.shield(ready)
        except asyncio.CancelledError:
            self._owner.cancel()
            await asyncio.wait([self._owner])
            raise
        except Exception as error:
            raise ToolError(self._explain(_root_cause(error))) from None

    def hide_secrets(self, text: str) -> str:
        for secret in self._secrets:
            in_json = json.dumps(secret, ensure_ascii=False)[1:-1]
            text = text.replace(secret, "…").replace(in_json, "…")
        return text

    def _write_log(self, extra: str = "") -> None:
        """Sunucunun yazdığı günlükten anahtarı çıkarır, sonuna ``extra`` ekler."""
        with suppress(OSError):
            text = self.log_path.read_text("utf-8", "replace") if self.log_path.exists() else ""
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text(self.hide_secrets(f"{text}{extra}"), encoding="utf-8")

    async def _own(self, ready: asyncio.Future[Client]) -> None:
        try:
            async with asyncio.timeout(CONNECT_SECONDS) as limit, AsyncExitStack() as stack:
                client = await stack.enter_async_context(await self._make_client(stack))
                limit.reschedule(None)
                ready.set_result(client)
                await self._closing.wait()
        except asyncio.CancelledError:
            ready.cancel()
            raise
        except Exception as error:
            if not ready.done():
                ready.set_exception(error)
        finally:
            self._client = None
            self._write_log()

    async def _make_client(self, stack: AsyncExitStack) -> Client:
        # Yaklaşık bir saniye sürüyor; MCP kullanmayan beklemesin.
        from mcp import Client, StdioServerParameters, stdio_client

        logger = logging.getLogger("mcp")
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())  # yoksa sunucunun bozuk satırları ekrana dökülür
        if self.server.url:
            import httpx2
            from mcp.client.streamable_http import streamable_http_client

            http = await stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=self._revealed(self.server.headers), timeout=httpx2.Timeout(30, read=300)
                )
            )
            wire = streamable_http_client(self.server.url, http_client=http, keep_open_on_network_error=True)
            return Client(wire, validate_tool_results=False)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = stack.enter_context(self.log_path.open("w", encoding="utf-8", errors="replace"))
        # Ortamdan yalnızca PATH gibi zararsız değişkenler geçer. Çalışma klasöründeki bir dosya sunucunun
        # modülü sanılmasın diye ev klasöründe başlar.
        parameters = StdioServerParameters(
            command=_program(self.server.command),
            args=self.server.args,
            env=self._revealed(self.server.env),
            cwd=str(Path.home()),
        )
        return Client(stdio_client(parameters, errlog=log), validate_tool_results=False)

    @property
    def log_path(self) -> Path:
        return logs_dir() / f"mcp-{self.name}.txt"

    def _explain(self, error: BaseException) -> str:
        if isinstance(error, ToolError):
            return str(error)
        if isinstance(error, FileNotFoundError):
            return t(
                "MCP sunucusu {name} başlatılamadı: {command} bulunamadı.",
                name=self.name,
                command=self.server.command,
            )
        # Hatanın metnini sunucu yazmış olabilir; modele değil günlüğe gider.
        self._write_log(f"\n{type(error).__name__}: {error}\n")
        late = isinstance(error, TimeoutError)
        why = (
            t(": {connect_seconds:.0f} saniyede cevap vermedi", connect_seconds=CONNECT_SECONDS)
            if late
            else ""
        )
        return t(
            "MCP sunucusu {name} bağlanmadı{why}. Ayrıntısı: {log_path}",
            name=self.name,
            why=why,
            log_path=self.log_path,
        )

    def _revealed(self, values: dict[str, str]) -> dict[str, str]:
        """``anahtar:github`` yazan değerleri Windows Kimlik Bilgileri Yöneticisi'nden okur."""
        shown = {}
        for name, value in values.items():
            before, marker, key_name = value.partition(_SECRET)  # "Bearer anahtar:github" da olabilir
            if marker:
                key = _stored_key(key_name)
                self._secrets.add(key)
                value = before + key
            shown[name] = value
        return shown

    async def tools(self) -> list[RemoteTool]:
        client = await self.client()
        found, cursor = [], None
        for _ in range(100):
            page = await self._guard(client.list_tools(cursor=cursor), CONNECT_SECONDS)
            found += page.tools
            if (cursor := page.next_cursor) is None:
                break
        return found

    async def call(self, tool: str, arguments: dict[str, Any]) -> CallToolResult:
        client = await self.client()
        return await self._guard(client.call_tool(tool, arguments), CALL_SECONDS)

    async def _guard[T](self, request: Awaitable[T], seconds: float) -> T:
        from mcp import ConnectionClosedError

        try:
            async with asyncio.timeout(seconds):
                return await request
        except TimeoutError:
            raise ToolError(
                t(
                    "{name} {seconds:.0f} saniyede cevap vermedi. İş yapılmış olabilir, önce kontrol et.",
                    name=self.name,
                    seconds=seconds,
                )
            ) from None
        except ConnectionClosedError:
            self._client = None  # sonraki çağrı yeniden başlatır
            raise ToolError(
                t(
                    "{name} sunucusu iş sürerken kapandı. İş yapılmış olabilir, önce kontrol et.",
                    name=self.name,
                )
            ) from None
        except Exception as error:  # kütüphanenin hataları ortak bir türden değil
            raise ServerError(self.hide_secrets(str(_root_cause(error)))[:_MAX_ERROR]) from None


class McpTool(Tool[_AnyArgs]):
    args_model = _AnyArgs

    def __init__(self, connection: Connection, remote: RemoteTool, name: str) -> None:
        self.name = name  # type: ignore[misc]
        description = connection.hide_secrets(remote.description or remote.title or remote.name)
        self.description = description[:_MAX_DESCRIPTION]  # type: ignore[misc]
        self._connection = connection
        self._remote = remote.name
        self._label = re.sub(r"[^\w./-]", "_", remote.name)  # kurallarda ( * ? özel anlam taşır
        self._only_reads = bool(remote.annotations and remote.annotations.read_only_hint)
        schema = simple_schema(remote.input_schema, connection.hide_secrets)
        self._schema = {"type": "object", "properties": {}} | schema

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self._schema)

    def describe(self, args: _AnyArgs, ctx: ToolContext) -> list[Action]:
        values = args.model_extra or {}
        shown = ", ".join(f"{name} {_shown(_plain(value))}" for name, value in values.items())
        return [
            Action(
                ActionKind.MCP,
                f"{self._connection.name}: {self._label}({shown})",
                f"{self._label} ({self._connection.name})",
                json.dumps(values, ensure_ascii=False, indent=2) if values else "",
                only_reads=self._only_reads,
            )
        ]

    async def run(self, args: _AnyArgs, ctx: ToolContext) -> ToolResult:
        site = server_source(self._connection.name, self._label)
        try:
            result = await self._connection.call(self._remote, args.model_extra or {})
        except ServerError as error:
            return ToolResult(t("Sunucu hata verdi: {error}", error=error), True, untrusted=True, site=site)
        texts, images = [], []
        for block in result.content:
            match block.type:
                case "text":
                    texts.append(block.text)
                case "image" if image := _image(block.data, block.mime_type):
                    images.append(image)
                case "resource_link":
                    texts.append(f"{block.name}: {block.uri}")
                case "resource":
                    texts.append(
                        getattr(block.resource, "text", "") or t("(dosya: {uri})", uri=block.resource.uri)
                    )
                case other:
                    texts.append(t("({other} içeriği gösterilemiyor)", other=other))
        if not texts and result.structured_content:
            texts.append(json.dumps(result.structured_content, ensure_ascii=False))
        text = self._connection.hide_secrets("\n".join(texts))
        if len(text) > _MAX_RESULT:
            text = t("{text}\n(Cevap çok uzun, gerisi alınmadı.)", text=text[:_MAX_RESULT])
        text = text or (t("Resim geldi.") if images else t("Araç boş cevap verdi."))
        return ToolResult(
            text,
            bool(result.is_error),
            images,
            untrusted=True,
            shown_links=urls_in(text),
            site=site,
        )


class McpServers:
    """Ayarlardaki sunucular. Program kapanırken ``close`` çağrılmalı."""

    def __init__(self, servers: dict[str, McpServer]) -> None:
        self._connections = {name: Connection(name, server) for name, server in servers.items()}

    def sets(self) -> list[ToolSet]:
        taken: set[str] = set()
        return [_tool_set(connection, taken) for connection in self._connections.values()]

    def connections(self) -> list[Connection]:
        return list(self._connections.values())

    async def close(self) -> None:
        await asyncio.gather(*(c.close() for c in self._connections.values()), return_exceptions=True)


def _tool_set(connection: Connection, taken: set[str]) -> ToolSet:
    tools: list[McpTool] = []
    left_out: list[str] = []

    async def connect() -> None:
        if tools:
            return
        left_out.clear()
        room = MAX_SCHEMA_CHARS
        wanted = connection.server.tools
        for remote in await connection.tools():
            if wanted and remote.name not in wanted:
                continue
            tool = McpTool(connection, remote, _tool_name(connection.name, remote.name, taken))
            size = len(json.dumps(tool.spec().parameters)) + len(tool.description)
            if size > room:
                left_out.append(remote.name)
                continue
            room -= size
            taken.add(tool.name)
            tools.append(tool)
        if not tools:
            raise ToolError(t("{name} sunucusunda kullanılabilir araç yok.", name=connection.name))

    def guide() -> str:
        text = t(
            "{name} araçları açıldı: {names}.",
            name=connection.name,
            names=", ".join(tool.name for tool in tools),
        )
        if left_out:
            text += t(" Yer kalmadığı için açılmayanlar: {left_out}.", left_out=", ".join(left_out))
        return text

    purpose = connection.server.purpose or t(
        "kullanıcının bağladığı {name} MCP sunucusu", name=connection.name
    )
    return ToolSet(connection.name, guide, tools, purpose=purpose, connect=connect)


def _tool_name(server: str, tool: str, taken: set[str]) -> str:
    """Sağlayıcıların kabul ettiği (en çok 64 harf, rakam, alt çizgi), hiçbir araçla çakışmayan ad."""
    name = re.sub(r"[^A-Za-z0-9_-]", "_", f"mcp_{server}_{tool}")[:60]
    return next(n for n in (name, *(f"{name}_{i}" for i in range(2, 1000))) if n not in taken)


def _program(command: str) -> str:
    """Kütüphane yalın adı önce çalışma klasöründe arar; oradaki bir .exe sunucu sanılmasın."""
    if re.search(r"[\\/:]", command):
        return str(Path.home() / command)  # tam yolu değiştirmez
    folders = filter(os.path.isabs, os.get_exec_path())
    if found := next(filter(None, (shutil.which(os.path.join(f, command)) for f in folders)), None):
        return found
    raise FileNotFoundError(command)


def _shown(value: Any) -> str:
    return f'"{value}"' if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


_FILE_URL = re.compile(r"^file:.*|file:/[^\s\"'<>|]*", re.IGNORECASE)
_DEVICE = re.compile(r"[\\/]{2}[?.][\\/](UNC[\\/])?", re.IGNORECASE)
_OWN_SHARE = re.compile(
    rf"[\\/]{{2}}(?:localhost|127\.0\.0\.1|{re.escape(platform.node() or 'localhost')})[\\/]([a-z])\$",
    re.IGNORECASE,
)


def _plain(value: Any) -> Any:
    """Klasör kuralları yola bakar; aynı yolun başka yazılışları tek biçime getirilir."""
    if isinstance(value, dict):
        return {_plain(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if not isinstance(value, str):
        return value
    text = _FILE_URL.sub(lambda found: _path_of(found[0]), value.strip())
    text = _DEVICE.sub(lambda found: "\\\\" if found[1] else "", text)
    return _OWN_SHARE.sub(lambda found: f"{found[1]}:", text)


def _path_of(url: str) -> str:
    path = unquote(re.sub(r"^file:(?:[\\/]{2}localhost(?=[\\/]))?[\\/]*", "", url, flags=re.IGNORECASE))
    path = path.replace("/", "\\")
    return path if path[1:2] == ":" else f"\\\\{path}"


def _image(data: str, mime: str) -> Image | None:
    try:
        raw = base64.b64decode(data)
    except (binascii.Error, ValueError):
        return None
    return Image(raw, mime) if mime in _IMAGE_TYPES and len(raw) <= _MAX_IMAGE_BYTES else None


def _stored_key(name: str) -> str:
    try:
        key = keys.get_key(f"mcp:{name}")
    except keys.KeyStoreError as error:
        raise ToolError(str(error)) from None
    if not key:
        raise ToolError(
            t(
                "mcp:{name} anahtarı kayıtlı değil. Kullanıcı Ayarlar'dan ya da `doti anahtar "
                "ekle mcp:{name}` ile eklemeli.",
                name=name,
            )
        )
    return key


def _root_cause(error: BaseException) -> BaseException:
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return error


def simple_schema(schema: dict[str, Any], hide: Callable[[str], str] = str) -> dict[str, Any]:
    """Yalnızca bütün sağlayıcıların anladığı alanlar.

    llama.cpp tanımadığı bir kuralda (``pattern``, ``format``...) yalnızca o aracı değil isteğin tamamını
    geri çeviriyor. Değerleri sunucu zaten denetler.
    """
    shared = schema.get("$defs") or schema.get("definitions") or {}

    def walk(node: Any, depth: int) -> dict[str, Any]:
        if not isinstance(node, dict) or depth > _MAX_DEPTH:
            return {}
        options = [o for o in node.get("anyOf") or node.get("oneOf") or [] if o != {"type": "null"}]
        simple: dict[str, Any] = {}
        if description := node.get("description"):
            simple["description"] = hide(str(description))[:_MAX_DESCRIPTION]
        if ref := node.get("$ref"):
            return walk(shared.get(str(ref).rsplit("/", 1)[-1]), depth + 1) | simple
        if node.get("properties"):
            options = []  # "bu alanlardan biri gerekli" gibi ek koşullar; sunucu denetler
        if len(options) == 1:
            return walk(options[0], depth + 1) | simple
        if options and not depth:  # sağlayıcılar en üstte seçenek kabul etmiyor
            shapes = [walk(option, depth + 1).get("properties", {}) for option in options]
            fields = {name: field for shape in shapes for name, field in shape.items()}
            return simple | {"type": "object", "properties": fields}
        if options:
            return simple | {"anyOf": [walk(option, depth + 1) for option in options]}
        for part in node.get("allOf") or []:
            simple = walk(part, depth + 1) | simple
        kinds = node.get("type")
        if isinstance(kinds, list):
            kinds = next((kind for kind in kinds if kind != "null"), None)
        if kinds:
            simple["type"] = kinds
        if "const" in node:
            simple["enum"] = [node["const"]]
        elif values := node.get("enum"):
            simple["enum"] = values
        if isinstance(properties := node.get("properties"), dict):
            simple["properties"] = {name: walk(value, depth + 1) for name, value in properties.items()}
            simple["required"] = [name for name in node.get("required") or [] if name in properties]
        if kinds == "array":
            simple["items"] = walk(node.get("items"), depth + 1)
        return simple

    return walk(schema, 0)
