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

import doti
from doti.engine.catalog import EngineError
from doti.engine.server import LlamaServer, SupervisedProcess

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
vision = "--mmproj" in args
if mode == "oom" or (mode == "oom-big" and context > 8192) or (mode == "oom-vision" and vision):
    print("ggml_backend_cuda_buffer_type_alloc_buffer: failed to allocate CUDA0 buffer", flush=True)
    sys.exit(1)
if mode == "crash":
    print("bilinmeyen model mimarisi", flush=True)
    sys.exit(3)
if mode == "hang" or (mode == "hang-vision" and vision):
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
    monkeypatch.setenv("DOTI_HOME", str(tmp_path / "ev"))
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


@pytest.mark.parametrize(("wanted", "tries"), [(16384, 1), (32768, 2)])
async def test_memory_failure_halves_context_until_it_fits(make_server, wanted, tries) -> None:
    notices: list[str] = []
    server = make_server("oom-big", context_length=wanted, on_notice=notices.append)
    await server.ensure_running()
    assert server.context_length == 8192
    assert len(notices) == tries and "8192" in notices[-1]
    await server.stop()


@pytest.mark.parametrize("wanted", [8192, 32768])
async def test_persistent_memory_failure_gives_hint_without_key(make_server, wanted) -> None:
    server = make_server("oom", context_length=wanted)
    with pytest.raises(EngineError, match="Bellek yetmedi") as caught:
        await server.ensure_running()
    assert server.context_length == wanted  # bellek boşalınca küçük kalmasın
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


@pytest.fixture
def make_blind(make_server, tmp_path: Path):
    """Görüntü dosyası diskte olan ama yüklenmeden başlayan sunucu."""
    mmproj = tmp_path / "mmproj.gguf"
    mmproj.write_bytes(b"")
    return lambda mode="", **options: make_server(mode, mmproj_path=mmproj, vision=False, **options)


async def test_vision_is_loaded_when_needed(make_blind) -> None:
    notices: list[str] = []
    server = make_blind(on_notice=notices.append)
    await server.ensure_running()
    blind = server._process
    assert not server.vision and notices == []

    assert await server.enable_vision()
    seeing = server._process
    assert server.vision and server.is_running and not psutil.pid_exists(blind.pid)
    assert await _status(server, server.api_key) == 200
    assert notices == ["Görüntü dosyası yükleniyor…"]

    assert await server.enable_vision()
    await server.ensure_running()
    assert server._process is seeing and len(notices) == 1
    assert not server._crashes
    await server.stop()


async def test_missing_vision_file_leaves_server_alone(make_server, tmp_path: Path) -> None:
    for options in ({}, {"mmproj_path": tmp_path / "yok.gguf", "vision": False}):
        server = make_server(**options)
        await server.ensure_running()
        process = server._process
        assert not await server.enable_vision()
        assert server._process is process and server.is_running and not server.vision
        await server.stop()


async def test_vision_that_does_not_fit_is_dropped_and_context_kept(make_blind) -> None:
    notices: list[str] = []
    server = make_blind("oom-vision", context_length=16384, on_notice=notices.append)
    await server.ensure_running()
    assert not await server.enable_vision()
    process = server._process
    assert server.is_running and not server.vision and server.context_length == 16384
    assert len(notices) == 2 and "yüklenemedi" in notices[1]
    # Hemen yeniden istenirse sunucu boşuna iki kez daha açılıp kapanmaz.
    assert not await server.enable_vision()
    assert server._process is process and not server._crashes
    await server.stop()


async def test_cancelled_vision_load_leaves_a_usable_server(make_blind) -> None:
    server = make_blind("hang-vision")
    for delay in (0, 0.01, 0.3, 0.3):  # eski süreç ölürken ve yenisi açılırken
        await server.ensure_running()
        blind = server._process
        loading = asyncio.create_task(server.enable_vision())
        await asyncio.sleep(delay)
        loading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loading
        assert not server.vision
        assert server.is_running == (server._process is blind)
    await server.ensure_running()  # yarıda kesilenler çökme sayılmadı
    assert await _status(server, server.api_key) == 200
    assert not server._crashes
    await server.stop()


async def test_request_during_vision_load_waits_for_it(make_blind) -> None:
    server = make_blind()
    await server.ensure_running()
    loading = asyncio.create_task(server.enable_vision())
    await asyncio.sleep(0)
    await server.ensure_running()
    assert server.vision and await _status(server, server.api_key) == 200
    assert await loading
    await server.stop()


async def test_stop_interrupts_vision_load(make_blind) -> None:
    server = make_blind("hang-vision")
    await server.ensure_running()
    loading = asyncio.create_task(server.enable_vision())
    await asyncio.sleep(0.3)
    await asyncio.wait_for(server.stop(), 5)
    with pytest.raises(EngineError, match="durduruldu"):
        await loading
    assert not server.is_running and not server.vision


async def test_crash_before_vision_load_still_counts(make_blind) -> None:
    server = make_blind()
    await server.ensure_running()
    server._process._process.kill()
    server._process._process.wait()
    assert await server.enable_vision()
    assert len(server._crashes) == 1
    await server.stop()


async def crash(server: LlamaServer) -> None:
    await server.ensure_running()
    server._process._process.kill()
    server._process._process.wait()


async def test_repeated_crash_with_vision_drops_it(make_blind) -> None:
    notices: list[str] = []
    server = make_blind(on_notice=notices.append)
    await server.ensure_running()
    assert await server.enable_vision()
    await crash(server)
    await server.ensure_running()  # tek çökme görüntüden sayılmaz
    assert server.vision and len(notices) == 1

    await crash(server)
    await server.ensure_running()
    process = server._process
    assert server.is_running and not server.vision
    assert len(notices) == 2 and "yine çöktü, görüntüsüz" in notices[1]
    assert not await server.enable_vision()
    assert server._process is process and len(notices) == 2
    server._vision_retry_at = 0.0  # ara dolunca yeniden denenir
    assert await server.enable_vision()
    await server.stop()


async def test_old_crash_does_not_drop_vision(make_blind) -> None:
    server = make_blind()
    await server.ensure_running()
    assert await server.enable_vision()
    await crash(server)
    await server.ensure_running()
    server._crashes[0] -= 601
    await crash(server)
    await server.ensure_running()
    assert server.vision
    await server.stop()


async def test_vision_request_after_repeated_crash_does_not_load_it_again(make_blind) -> None:
    server = make_blind()
    await server.ensure_running()
    assert await server.enable_vision()
    await crash(server)
    await crash(server)
    assert not await server.enable_vision()
    assert not server.vision
    await server.ensure_running()
    assert server.is_running and not server.vision
    await server.stop()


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
from doti.engine.server import SupervisedProcess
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
        env={**os.environ, "PYTHONPATH": str(Path(doti.__file__).parents[1])},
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
