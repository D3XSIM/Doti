import io

import pytest
from rich.console import Console

from neurox.app import backend as backend_module
from neurox.app.backend import Backend
from neurox.cli.view import View
from neurox.core.config import Settings
from neurox.engine.catalog import LOCAL_MODELS, EngineError

FIRST, SECOND = list(LOCAL_MODELS)[:2]


class FakeServer:
    context_length = 1000
    vision = False
    base_url = "http://127.0.0.1:1/v1"
    api_key = "k"

    def __init__(self, log, model, broken):
        self.log, self.model, self.broken = log, model, broken
        self.model_id = model
        self.is_running = False

    async def ensure_running(self):
        self.log.append(f"başlat {self.model}")
        if self.broken:
            raise EngineError("bellek yetmedi")
        self.is_running = True

    async def stop(self):
        self.log.append(f"durdur {self.model}")
        self.is_running = False


@pytest.fixture
def backend(monkeypatch):
    log = []
    broken = set()

    async def install(self, settings, interactive):
        log.append(f"kur {settings.local_model}")
        if "kurulum" in broken:
            raise EngineError("ağ yok")
        return FakeServer(log, settings.local_model, settings.local_model in broken)

    monkeypatch.setattr(backend_module.Backend, "_install", install)
    result = Backend(Settings(local_model=FIRST), View(Console(file=io.StringIO()), None))
    result.log, result.broken = log, broken
    return result


async def test_new_model_is_installed_before_the_old_one_stops(backend):
    await backend.open("yerel")
    await backend.open("yerel", SECOND)
    assert backend.log[2:] == [f"kur {SECOND}", f"durdur {FIRST}", f"başlat {SECOND}"]
    assert backend.settings.local_model == SECOND


async def test_failed_install_leaves_the_old_model_running(backend):
    await backend.open("yerel")
    old = backend._server
    backend.broken.add("kurulum")
    with pytest.raises(EngineError):
        await backend.open("yerel", SECOND)
    assert backend._server is old and old.is_running
    assert backend.settings.local_model == FIRST


async def test_model_that_does_not_start_is_stopped_and_not_selected(backend):
    await backend.open("yerel")
    old = backend._server
    backend.broken.add(SECOND)
    with pytest.raises(EngineError):
        await backend.open("yerel", SECOND)
    assert backend.log[-1] == f"durdur {SECOND}"
    assert backend._server is old and backend.settings.local_model == FIRST
    await backend.close()
    assert backend.log[-1] == f"durdur {FIRST}"


async def test_same_model_is_not_restarted(backend):
    await backend.open("yerel")
    await backend.open("yerel")
    assert backend.log.count(f"başlat {FIRST}") == 1


async def test_new_key_never_goes_to_the_address_of_an_older_window(backend, monkeypatch):
    backend.settings.compat_base_url = "http://192.168.1.50:1234/v1"
    backend.settings.models["uyumlu"] = "eski"
    other_window = Settings.load()
    other_window.compat_base_url = "http://127.0.0.1:9999/v1"
    other_window.models["uyumlu"] = "yeni"
    other_window.save()
    monkeypatch.setattr(backend_module.keys, "get_key", lambda _name: "yeni-anahtar")
    provider = await backend.open("uyumlu")
    assert (provider._url("/x"), provider.model) == ("http://127.0.0.1:9999/v1/x", "yeni")
