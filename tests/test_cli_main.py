import sys
import threading

import pytest
from fakes import FakeProvider, FakeTool, calls, says

from neurox.cli import main as cli
from neurox.cli.backend import Backend, server_of
from neurox.core.config import Settings
from neurox.core.messages import ToolCall
from neurox.desktop import guard
from neurox.providers import keys
from neurox.tools import core_set
from neurox.tools.base import ActionKind, ToolRegistry, ToolResult


@pytest.fixture
def store(monkeypatch):
    saved = {"uyumlu": "anahtar"}
    monkeypatch.setattr(keys, "delete_key", lambda name: saved.pop(name, None) is not None)
    return saved


def run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["neurox", *argv])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    return stop.value.code


def test_key_does_not_follow_to_another_server(monkeypatch, store):
    assert run(monkeypatch, "adres", "https://a.example/v1", "m") == 0
    assert store  # ilk adres: silinecek eski anahtar yok
    assert run(monkeypatch, "adres", "https://A.example/v2", "m2") == 0
    assert store  # aynı sunucu
    assert run(monkeypatch, "adres", "https://b.example/v1", "m") == 0
    assert not store
    assert Settings.load().compat_base_url == "https://b.example/v1"


def test_address_is_kept_when_the_old_key_cannot_be_removed(monkeypatch, store):
    run(monkeypatch, "adres", "https://a.example/v1", "m")

    def fail(_name):
        raise keys.KeyStoreError("okunamadı")

    monkeypatch.setattr(keys, "delete_key", fail)
    assert run(monkeypatch, "adres", "https://b.example/v1", "m") == 1
    assert Settings.load().compat_base_url == "https://a.example/v1"


def test_search_key_is_managed_like_the_others(monkeypatch, store, capsys):
    monkeypatch.setattr(keys, "set_key", store.__setitem__)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("getpass.getpass", lambda *_: "tvly-gizli")
    assert run(monkeypatch, "anahtar", "ekle", "tavily") == 0
    assert store["tavily"] == "tvly-gizli"
    assert run(monkeypatch, "anahtar", "sil", "tavily") == 0
    assert "tavily" not in store and "tvly-gizli" not in capsys.readouterr().out


def test_server_of_ignores_path_and_login():
    assert server_of("https://kim:parola@A.example:8443/v1") == "https://a.example:8443"
    assert server_of("127.0.0.1:1234/v1") == "http://127.0.0.1:1234"


def test_chat_without_a_console_explains_itself(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    assert run(monkeypatch) == 1
    assert "PowerShell" in capsys.readouterr().out


@pytest.fixture
def one_shot(monkeypatch, tmp_path):
    """``neurox -p``: sahte model, sahte araç ve gerçek kısayolu kurmayan acil durdurma."""
    tool = FakeTool(ActionKind.READ)
    provider = FakeProvider([calls(ToolCall("sahte_arac", {"yol": "a"})), says("bitti")])

    class FakeStop:
        free, made = True, []

        def start(self, on_stop):
            self.on_stop, self.closed = on_stop, False
            self.made.append(self)
            return self.free

        def close(self):
            self.closed = True

    async def open_fake(*_args, **_kw):
        return provider

    monkeypatch.setattr(Backend, "open", open_fake)
    monkeypatch.setattr(guard, "EmergencyStop", FakeStop)
    monkeypatch.setattr(core_set, "default_registry", lambda _browser: ToolRegistry([tool]))
    monkeypatch.chdir(tmp_path)
    return tool, FakeStop


@pytest.mark.parametrize("free", [True, False])
def test_single_request_listens_for_the_emergency_stop(monkeypatch, one_shot, free):
    tool, stop = one_shot
    stop.free, seen = free, []

    async def look(_args, ctx):
        seen.append(ctx.can_stop)
        return ToolResult("oldu")

    tool.run = look
    assert run(monkeypatch, "-p", "bak") == 0
    assert seen == [free] and [s.closed for s in stop.made] == [True]


def test_emergency_stop_ends_a_single_request(monkeypatch, one_shot, capsys):
    tool, stop = one_shot
    tool.behaviour["hang"] = True
    original = tool.run

    async def stopped(args, ctx):
        threading.Thread(target=stop.made[0].on_stop).start()
        return await original(args, ctx)

    tool.run = stopped
    assert run(monkeypatch, "-p", "bak") == 1
    assert stop.made[0].closed and "Durduruldu" in capsys.readouterr().out
