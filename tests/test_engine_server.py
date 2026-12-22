from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil
import pytest

import neurox
from neurox.engine.catalog import EngineError
from neurox.engine.server import LlamaServer, SupervisedProcess

FAKE_SERVER = """
import os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

args = sys.argv[1:]
context = int(args[args.index("--ctx-size") + 1])
port = int(args[args.index("--port") + 1])
key = os.environ["LLAMA_API_KEY"]
mode = os.environ.get("FAKE_MODE", "")
assert key not in " ".join(args)
assert "LLAMA_ARG_CTX_SIZE" not in os.environ
print("anahtar:", key, flush=True)
if mode == "oom" or (mode == "oom-big" and context > 8192):
    print("ggml_backend_cuda_buffer_type_alloc_buffer: failed to allocate CUDA0 buffer", flush=True)
    sys.exit(1)
if mode == "crash":
    print("bilinmeyen model mimarisi", flush=True)
    sys.exit(3)
if mode == "hang":
    time.sleep(60)

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.path == "/health" or self.headers.get("Authorization") == f"Bearer {key}"
        self.send_response(200 if ok else 401)
        self.end_headers()
    def log_message(self, *args):
        pass

HTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""


class FakeLlamaServer(LlamaServer):
    script: Path

    def _build_command(self) -> list[str]:
        return [sys.executable, str(self.script), *super()._build_command()[1:]]


@pytest.fixture
def make_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("NEUROX_HOME", str(tmp_path / "ev"))
    monkeypatch.setenv("LLAMA_ARG_CTX_SIZE", "64")
    script = tmp_path / "fake.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    model = tmp_path / "model ş.gguf"
    model.write_bytes(b"")

    def make(mode: str = "", **options) -> FakeLlamaServer:
        monkeypatch.setenv("FAKE_MODE", mode)
        server = FakeLlamaServer(Path(sys.executable), model, model_id="sahte", **options)
        server.script = script
        return server

    return make


async def _status(server: LlamaServer, key: str) -> int:
    async with httpx.AsyncClient(trust_env=False) as client:
        response = await client.get(f"{server.base_url}/models", headers={"Authorization": f"Bearer {key}"})
        return response.status_code


async def test_start_serve_and_stop(make_server) -> None:
    server = make_server()
    assert not server.is_running
    await asyncio.gather(server.ensure_running(), server.ensure_running())
    process = server._process
    assert await _status(server, server.api_key) == 200
    assert await _status(server, "yanlis") == 401
    await server.ensure_running()
    assert server._process is process

    await server.stop()
    await server.stop()
    assert not server.is_running
    assert not psutil.pid_exists(process.pid)


async def test_restarts_after_crash_but_not_forever(make_server) -> None:
    server = make_server()
    for _ in range(3):
        await server.ensure_running()
        server._process._process.kill()
        server._process._process.wait()
    with pytest.raises(EngineError, match="3 kez çöktü"):
        await server.ensure_running()
    await server.ensure_running()
    assert server.is_running
    await server.stop()


async def test_memory_failure_halves_context_once(make_server) -> None:
    notices: list[str] = []
    server = make_server("oom-big", context_length=16384, on_notice=notices.append)
    await server.ensure_running()
    assert server.context_length == 8192
    assert len(notices) == 1 and "8192" in notices[0]
    await server.stop()


async def test_persistent_memory_failure_gives_hint_without_key(make_server) -> None:
    server = make_server("oom", context_length=8192)
    with pytest.raises(EngineError, match="Bellek yetmedi") as caught:
        await server.ensure_running()
    assert "failed to allocate" in caught.value.message
    assert "anahtar: ***" in caught.value.message
    assert server.api_key not in caught.value.message
    assert not server.is_running


async def test_early_exit_shows_log(make_server) -> None:
    server = make_server("crash")
    with pytest.raises(EngineError, match="bilinmeyen model mimarisi"):
        await server.ensure_running()
    assert server.log_path.exists()


async def test_start_timeout_kills_process(make_server) -> None:
    server = make_server("hang", start_timeout=0.5)
    with pytest.raises(EngineError, match="hazır olmadı"):
        await server.ensure_running()
    assert not server.is_running


async def test_stop_interrupts_start(make_server) -> None:
    server = make_server("hang")
    starting = asyncio.create_task(server.ensure_running())
    await asyncio.sleep(0.1)
    assert server.is_running
    await asyncio.wait_for(server.stop(), 5)
    with pytest.raises(EngineError, match="durduruldu"):
        await starting


async def test_missing_file_is_explained(make_server, tmp_path: Path) -> None:
    server = make_server(mmproj_path=tmp_path / "yok.gguf")
    with pytest.raises(EngineError, match=r"eksik.*yok\.gguf"):
        await server.ensure_running()


def test_real_command_has_expected_flags(tmp_path: Path) -> None:
    server = LlamaServer(tmp_path / "x.exe", tmp_path / "m", model_id="m", mmproj_path=tmp_path / "p")
    command = server._build_command()
    assert {"--jinja", "--no-webui", "--offline", "--mmproj"} <= set(command)
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert command[command.index("--parallel") + 1] == "1"
    assert int(command[command.index("--reasoning-budget") + 1]) > 0  # düşünme sınırsız olmasın
    assert server.api_key not in " ".join(command)


PARENT = """
import os, sys, time
from neurox.engine.server import SupervisedProcess
# Torun da aynı iş nesnesinde olmalı.
child = SupervisedProcess([sys.executable, "-c",
    "import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
    "print('torun', p.pid, flush=True); p.wait()"], output=sys.stdout.buffer)
print("ana", os.getpid(), flush=True)
print("cocuk", child.pid, flush=True)
time.sleep(60)
"""


def test_child_dies_when_parent_is_killed() -> None:
    parent = subprocess.Popen(
        [sys.executable, "-c", PARENT],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(neurox.__file__).parents[1])},
    )
    try:
        pids = dict(parent.stdout.readline().split() for _ in range(3))
        children = [psutil.Process(int(pids[name])) for name in ("cocuk", "torun")]
        # Venv'deki python.exe asıl yorumlayıcıyı ayrı süreçte açar; öldürülecek olan asıl süreçtir.
        psutil.Process(int(pids["ana"])).kill()
        _, alive = psutil.wait_procs(children, timeout=5)
        assert alive == []
    finally:
        parent.kill()
        parent.wait()
        parent.stdout.close()


def test_kill_is_immediate() -> None:
    child = SupervisedProcess([sys.executable, "-c", "import time; time.sleep(60)"])
    started = time.monotonic()
    child.kill()
    assert child.exit_code is not None
    assert time.monotonic() - started < 5


def test_missing_program_raises_oserror() -> None:
    with pytest.raises(OSError):
        SupervisedProcess(["Z:/olmayan/program.exe"])
