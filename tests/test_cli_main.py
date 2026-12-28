import subprocess
import sys
import threading
from datetime import datetime

import pytest
from fakes import FakeProvider, FakeTool, calls, says

from doti.app.backend import Backend, server_of
from doti.cli import main as cli
from doti.core import language, schedule
from doti.core.config import Settings, home_dir, logs_dir
from doti.core.instructions import read_instructions
from doti.core.messages import ToolCall
from doti.core.store import Job, Store
from doti.desktop import guard
from doti.providers import keys
from doti.tools import core_set
from doti.tools.base import ActionKind, ToolRegistry, ToolResult


@pytest.fixture
def store(monkeypatch):
    saved = {"uyumlu": "anahtar"}
    monkeypatch.setattr(keys, "delete_key", lambda name: saved.pop(name, None) is not None)
    return saved


def run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["doti", *argv])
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


def test_broken_address_is_refused(monkeypatch, store, capsys):
    assert run(monkeypatch, "adres", "http://[SUNUCU-IP]:1234/v1", "m") == 1
    assert "geçersiz" in capsys.readouterr().out and not Settings.load().compat_base_url


def test_address_is_kept_when_the_old_key_cannot_be_removed(monkeypatch, store):
    run(monkeypatch, "adres", "https://a.example/v1", "m")

    def fail(_name):
        raise keys.KeyStoreError("okunamadı")

    monkeypatch.setattr(keys, "delete_key", fail)
    assert run(monkeypatch, "adres", "https://b.example/v1", "m") == 1
    assert Settings.load().compat_base_url == "https://a.example/v1"


def test_model_can_be_installed_without_the_chat_file(monkeypatch, capsys):
    async def install(self, provider_id, model="", *, interactive=True):
        assert provider_id == "yerel" and interactive

    monkeypatch.setattr(Backend, "open", install)
    home_dir().mkdir(exist_ok=True)
    (home_dir() / "doti.db").mkdir()  # açılamaz
    assert run(monkeypatch, "kur") == 0
    assert "hazır" in capsys.readouterr().out


def test_search_key_is_managed_like_the_others(monkeypatch, store, capsys):
    monkeypatch.setattr(keys, "set_key", store.__setitem__)
    monkeypatch.setattr(cli, "_has_keyboard", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda *_: "tvly-gizli")
    assert run(monkeypatch, "anahtar", "ekle", "tavily") == 0
    assert store["tavily"] == "tvly-gizli"
    assert run(monkeypatch, "anahtar", "sil", "tavily") == 0
    assert "tavily" not in store and "tvly-gizli" not in capsys.readouterr().out


def test_key_is_not_waited_for_when_nobody_can_type_it():
    """``doti anahtar ekle openai < NUL``"""
    command = [sys.executable, "-m", "doti.cli.main", "anahtar", "ekle", "openai"]
    done = subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=60, check=False
    )
    assert done.returncode == 2 and "yalnızca klavyeden" in done.stdout


def test_server_of_ignores_path_and_login():
    assert server_of("https://kim:parola@A.example:8443/v1") == "https://a.example:8443"
    assert server_of("127.0.0.1:1234/v1") == "http://127.0.0.1:1234"


def test_chat_without_a_console_explains_itself(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_has_keyboard", lambda: False)
    assert run(monkeypatch) == 1
    assert "PowerShell" in capsys.readouterr().out


def test_nobody_is_asked_when_the_input_is_nul(monkeypatch):
    """``doti < NUL`` konsoldan açılınca ilk soruda sonsuza dek beklerdi."""
    monkeypatch.setattr("prompt_toolkit.PromptSession", object)
    with open("NUL") as nul:
        monkeypatch.setattr(sys, "stdin", nul)
        assert nul.isatty() and cli._open_prompt() is None


@pytest.fixture
def one_shot(monkeypatch, tmp_path):
    """``doti -p``: sahte model, sahte araç ve gerçek kısayolu kurmayan acil durdurma."""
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
    monkeypatch.setattr(core_set, "default_registry", lambda *_: ToolRegistry([tool]))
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


# --- sohbeti sürdürme, DOTI.md, MCP, görevler


@pytest.fixture
def model(monkeypatch, tmp_path):
    """Sırayla verilen cevapları söyleyen sahte model; istekleri ``requests`` içinde kalır."""
    provider = FakeProvider([])

    async def open_fake(*_args, **_kw):
        return provider

    monkeypatch.setattr(Backend, "open", open_fake)
    monkeypatch.chdir(tmp_path)
    return provider


def test_single_request_can_go_on_with_the_last_chat(monkeypatch, model, capsys):
    model.script = [says("kedi"), says("kedi demiştim")]
    assert run(monkeypatch, "--devam", "-p", "bir hayvan söyle") == 0
    assert "sürdürülecek sohbet yok" in capsys.readouterr().out
    assert run(monkeypatch, "--devam", "-p", "ne demiştin?") == 0
    assert [m.text for m in model.requests[1][1:]] == ["bir hayvan söyle", "kedi", "ne demiştin?"]
    [chat] = Store().chats()
    assert chat.title == "bir hayvan söyle"


def test_memory_reaches_the_model(monkeypatch, model):
    Store().add_note("Kedisinin adı Pamuk.")
    model.script = [says("Pamuk")]
    run(monkeypatch, "-p", "kedimin adı ne?")
    assert "#1 Kedisinin adı Pamuk." in model.requests[0][0].text


def test_project_instructions_need_an_approval(monkeypatch, model, tmp_path, capsys):
    path = tmp_path / "DOTI.md"
    path.write_text("Hep kısa yaz.\u202e", encoding="utf-8")
    model.script = [says("a"), says("b"), says("c")]
    run(monkeypatch, "-p", "selam")
    out = capsys.readouterr().out
    assert "Hep kısa yaz." in out and "\u202e" not in out and "kullanılmıyor" in out
    assert "Hep kısa yaz." not in model.requests[0][0].text
    Store().accept_instructions(path, read_instructions(tmp_path).digest, True)
    run(monkeypatch, "-p", "selam")
    assert "Hep kısa yaz." in model.requests[1][0].text
    path.write_text("Hep uzun yaz.", encoding="utf-8")  # değişen dosya yeniden sorulur
    run(monkeypatch, "-p", "selam")
    assert "Hep uzun yaz." not in model.requests[2][0].text


def test_closing_the_input_means_no(monkeypatch, model, tmp_path):
    (tmp_path / "DOTI.md").write_text("Hep kısa yaz.", encoding="utf-8")

    class Closed:
        async def prompt_async(self, *_args, **_kw):
            raise EOFError

    monkeypatch.setattr(cli, "_open_prompt", Closed)
    model.script = [says("a")]
    assert run(monkeypatch, "-p", "selam") == 0
    assert "Hep kısa yaz." not in model.requests[0][0].text


def test_instructions_in_a_local_only_folder_stay_here(monkeypatch, model, tmp_path):
    path = tmp_path / "DOTI.md"
    path.write_text("Müşteri: Ayşe", encoding="utf-8")
    Store().accept_instructions(path, read_instructions(tmp_path).digest, True)
    settings = Settings.load()
    settings.local_only_dirs = [str(tmp_path)]
    settings.save()
    model.script = [says("a"), says("b")]
    run(monkeypatch, "-p", "selam")
    assert "Ayşe" in model.requests[0][0].text
    model.is_cloud = True
    run(monkeypatch, "-p", "selam")
    assert "Ayşe" not in str(model.requests[1])


def test_servers_are_managed(monkeypatch, capsys):
    add = ("mcp", "ekle", "github", "npx", "-y", "@ornek/github", "--salt-okunur")
    assert run(monkeypatch, *add) == 0
    assert run(monkeypatch, "mcp", "ekle", "uzak", "https://mcp.example/mcp") == 0
    servers = Settings.load().mcp_servers
    assert servers["github"].args == ["-y", "@ornek/github", "--salt-okunur"]
    assert servers["uzak"].url == "https://mcp.example/mcp"
    capsys.readouterr()
    assert run(monkeypatch, "mcp", "liste") == 0
    assert "github: npx -y @ornek/github --salt-okunur" in capsys.readouterr().out
    assert run(monkeypatch, "mcp", "sil", "github") == 0 and run(monkeypatch, "mcp", "sil", "github") == 1
    assert list(Settings.load().mcp_servers) == ["uzak"]


@pytest.mark.parametrize(
    "bad",
    [
        ("Büyük Ad", "x"),
        ("tarayici", "x"),
        ("a", "http://uzak.example/mcp"),
        ("a", "https://uzak.example/mcp", "--header", "x"),
    ],
)
def test_wrong_servers_are_not_saved(monkeypatch, bad):
    assert run(monkeypatch, "mcp", "ekle", *bad) == 1
    assert not Settings.load().mcp_servers


@pytest.fixture
def job(monkeypatch, model, tmp_path):
    shown = []
    monkeypatch.setattr(schedule, "show_message", lambda *texts: shown.append(texts))
    monkeypatch.setattr(guard, "game_running", lambda: "")
    when = datetime(2027, 1, 4, 9)
    number = Store().add_job(Job("çöpü hatırlat", tmp_path, "normal", "yerel", "m", when, "her gün"))
    return str(number), shown


def test_job_runs_without_a_console(monkeypatch, model, job):
    number, shown = job
    for name in ("stdin", "stdout", "stderr"):
        monkeypatch.setattr(sys, name, None)
    model.script = [says("Çöpü çıkarma zamanı!")]
    assert run(monkeypatch, "gorev", "calistir", number) == 0
    assert shown == [("Doti: çöpü hatırlat", "Çöpü çıkarma zamanı!")]
    [done] = Store().unseen_jobs()
    assert done.outcome == "Çöpü çıkarma zamanı!"
    assert "Çöpü çıkarma" in (logs_dir() / f"gorev-{number}.txt").read_text(encoding="utf-8")
    assert Store().chats()[0].title == "Görev: çöpü hatırlat"


def test_job_cannot_do_what_needs_a_question(monkeypatch, model, job, tmp_path):
    write = ToolCall("dosya_yaz", {"yol": "a.txt", "icerik": "x"})
    model.script = [calls(write), says("izin yok")]
    run(monkeypatch, "gorev", "calistir", job[0])
    assert not (tmp_path / "a.txt").exists()


def test_job_does_not_use_saved_permissions(monkeypatch, model, job, tmp_path):
    settings = Settings.load()
    settings.permissions.allow = [f"Yaz({tmp_path}/**)", "Uygulama(*)"]
    settings.save()
    write, start = (
        ToolCall("dosya_yaz", {"yol": "a.txt", "icerik": "x"}),
        ToolCall("uygulama_ac", {"ad": "calc"}),
    )
    model.script = [calls(write), calls(start), says("izin yok")]
    run(monkeypatch, "gorev", "calistir", job[0])
    answers = [m for m in model.requests[-1] if m.role == "tool"]
    assert len(answers) == 2 and all(m.is_error for m in answers) and not (tmp_path / "a.txt").exists()


def test_job_that_cannot_start_is_announced(monkeypatch, job):
    Settings.path().write_text("{bozuk", encoding="utf-8")
    assert run(monkeypatch, "gorev", "calistir", job[0]) == 1
    [(title, text)] = job[1]
    assert "çalışmadı" in title and "Ayar dosyası" in text


def test_job_waits_while_a_game_is_open(monkeypatch, model, job):
    monkeypatch.setattr(guard, "game_running", lambda: "oyun açık (cs2.exe)")
    assert run(monkeypatch, "gorev", "calistir", job[0]) == 0
    assert not model.requests and not job[1]
    assert "oyun açık" in Store().unseen_jobs()[0].outcome


def test_failed_job_is_announced(monkeypatch, model, job):
    model.script = [RuntimeError("beklenmedik")]
    assert run(monkeypatch, "gorev", "calistir", job[0]) == 1
    assert "beklenmedik" in job[1][0][1]


def test_wrong_word_is_answered_with_the_words_of_the_language(monkeypatch, capsys):
    assert run(monkeypatch, "anahtar", "foo") == 2
    assert "ekle, sil, liste" in capsys.readouterr().err
    monkeypatch.setattr(language, "of_windows", lambda: "en")
    assert run(monkeypatch, "key", "foo") == 2
    assert "must be one of: add, delete, list" in capsys.readouterr().err
    assert run(monkeypatch, "--provider", "foo", "-p", "x") == 2
    assert "local, openai" in capsys.readouterr().err
