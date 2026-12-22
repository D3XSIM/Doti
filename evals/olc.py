"""Yerel modelin temel ölçümü: yükleme süresi, hız, bellek ve sunucu davranışı.

uv run python evals/olc.py [--goruntu]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import struct
import subprocess
import sys
import time
import zlib

from yerel_model import open_local_provider

from neurox.core.messages import Image, Message, ToolCall
from neurox.providers.base import Completed, GenOptions, TextDelta, ThinkingDelta, ToolSpec

WRITE = ToolSpec(
    "dosya_yaz",
    "Dosya oluşturur",
    {
        "type": "object",
        "properties": {"yol": {"type": "string"}, "icerik": {"type": "string"}},
        "required": ["yol", "icerik"],
    },
)


def gpu_memory() -> str:
    query = ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader"]
    return subprocess.run(query, capture_output=True, text=True, check=False).stdout.strip()


def red_square() -> Image:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    size = 128
    rows = (b"\0" + b"\xff\0\0" * size) * size
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    body = chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return Image(b"\x89PNG\r\n\x1a\n" + body)


async def ask(provider, title: str, messages: list[Message], tools=(), **options) -> Completed:
    start, first, thinking, done = time.perf_counter(), None, 0, None
    async for event in provider.stream(messages, list(tools), GenOptions(max_tokens=600, **options)):
        first = first or time.perf_counter() - start
        if isinstance(event, ThinkingDelta):
            thinking += len(event.text)
        elif isinstance(event, Completed):
            done = event
        elif isinstance(event, TextDelta):
            pass
    assert done is not None
    calls = [(c.name, c.arguments, c.parse_error) for c in done.message.tool_calls]
    print(f"\n## {title}")
    print(f"ilk parça {first:.2f}s, toplam {time.perf_counter() - start:.2f}s, düşünme {thinking} karakter")
    print(f"kullanım {done.usage}, üretim hızı {provider.tokens_per_second}, bitiş {done.stop_reason}")
    print(f"metin: {done.message.text[:200]!r}")
    if calls:
        print(f"araçlar: {json.dumps(calls, ensure_ascii=False)}")
    return done


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--goruntu", action="store_true")
    options = parser.parse_args()
    print("GPU belleği önce:", gpu_memory())
    start = time.perf_counter()
    async with open_local_provider(vision=options.goruntu) as provider:
        print(f"yükleme {time.perf_counter() - start:.1f}s, bağlam {provider.context_length}")
        print("GPU belleği sonra:", gpu_memory())
        hello = [Message("user", "Merhaba! Ankara hakkında üç cümle yaz.")]
        await ask(provider, "Düşünme kapalı", hello, thinking=False)
        await ask(provider, "Düşünme açık", hello, thinking=True)
        request = Message("user", "Masaüstü/notlar.txt dosyasına süt ve ekmek yaz.")
        first = await ask(provider, "Araç çağrısı", [request], [WRITE], thinking=False)
        await ask(provider, "Araç yasak", [request], [WRITE], thinking=False, allow_tools=False)
        call = next(iter(first.message.tool_calls), ToolCall("dosya_yaz", {"yol": "a", "icerik": "b"}))
        reply = Message("tool", "Yazıldı.", tool_call_id=call.id, tool_name=call.name)
        history = [request, Message("assistant", tool_calls=[call]), reply]
        await ask(provider, "Araç sonucundan sonra", history, [WRITE], thinking=False)
        long_text = "Bu satır uzun bağlam denemesi için yazıldı. " * 1200
        await ask(
            provider,
            "Uzun istek",
            [Message("user", long_text + "\nTek kelimeyle: hazır mısın?")],
            thinking=False,
        )
        if options.goruntu:
            seen = [Message("user", "Bu resim hangi renk? Tek kelime.", images=[red_square()])]
            await ask(provider, "Resim", seen, thinking=False)
            reply.text, reply.images = "Ekran görüntüsü ektedir.", [red_square()]
            question = [*history, Message("user", "Araçtan gelen resim hangi renk? Tek kelime.")]
            await ask(provider, "Araç sonucunda resim", question, [WRITE], thinking=False)
        print("\nGPU belleği sonda:", gpu_memory())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
