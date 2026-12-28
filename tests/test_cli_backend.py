import io
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from rich.console import Console

from doti.app import backend as backend_module
from doti.app.backend import Backend, BackendError
from doti.cli.view import View
from doti.core.config import Settings
from doti.engine.catalog import LOCAL_MODELS, EngineError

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
        model = settings.local_model or SECOND  # seçilmemişse bilgisayara uygun olan
        log.append(f"kur {model}")
        if "kurulum" in broken:
            raise EngineError("ağ yok")
        return FakeServer(log, model, model in broken)

    monkeypatch.setattr(backend_module.Backend, "_install", install)
    result = Backend(Settings(local_model=FIRST), View(Console(file=io.StringIO()), None))
    result.log, result.broken = log, broken
    return result


async def test_new_model_is_installed_before_the_old_one_stops(backend):
    await backend.open("yerel")
    await backend.open("yerel", SECOND)
    assert backend.log[2:] == [f"kur {SECOND}", f"durdur {FIRST}", f"başlat {SECOND}"]
    assert backend._local_model == SECOND
    backend.settings.thinking = False
    backend.settings.save()
    assert backend.settings.local_model == FIRST  # tek seferlik istek başka bir ayarla birlikte kaydedilmez


async def test_model_picked_for_the_computer_is_remembered(backend):
    backend.settings = Settings()
    backend.broken.add("kurulum")
    with pytest.raises(EngineError):
        await backend.open("yerel")
    assert Settings.load().local_model == ""  # kurulmadı, sonraki açılışta yeniden bakılır
    backend.broken.clear()
    await backend.open("yerel")
    assert backend.settings.local_model == Settings.load().local_model == SECOND
    await backend.open("yerel")
    assert backend.log.count(f"kur {SECOND}") == 2  # çalışan model yeniden kurulmaz


async def test_first_model_is_remembered_even_if_given_on_the_command_line(backend):
    backend.settings = Settings()
    await backend.open("yerel", FIRST)
    assert Settings.load().local_model == FIRST  # yoksa sonraki açılış öteki modeli indirmek isterdi
    await backend.open("yerel", SECOND)
    assert Settings.load().local_model == FIRST  # tek seferlik istek seçimi değiştirmez


async def test_downloaded_model_is_remembered_even_if_it_does_not_start(backend):
    backend.settings = Settings()
    backend.broken.add(SECOND)
    with pytest.raises(EngineError):
        await backend.open("yerel")
    assert Settings.load().local_model == SECOND  # yoksa sonraki açılış başkasını indirmeyi önerebilirdi


async def test_reason_is_told_only_with_a_download(monkeypatch):
    shown = []
    front = SimpleNamespace(
        progress=nullcontext, show=shown.append, offer_download=AsyncMock(return_value=False)
    )
    plan = SimpleNamespace(downloads=[1], reason="Kart yok, küçük model uygun.")
    monkeypatch.setattr(backend_module.setup, "prepare", AsyncMock(return_value=plan))
    with pytest.raises(BackendError):
        await Backend(Settings(), front).open("yerel")
    assert [each.text for each in shown] == ["Kart yok, küçük model uygun."]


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
