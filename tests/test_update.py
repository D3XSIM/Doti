"""Kendini güncelleme: sahte GitHub, gerçek indirme ve gerçek kurulum süreci."""

import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from doti.app import update
from doti.app.update import Release, Setup, SetupLostError, UpdateError, Updater, finish_previous
from doti.core import program
from doti.core.config import updates_dir
from doti.engine.catalog import RemoteFile

SETUP = b"kurulum" * 1000
PAGE = "https://github.com/D3XSIM/Doti/releases/tag/v3.2.0"


class GitHub:
    """``files``: sürüm -> kurulum dosyası. En son eklenen, yayındaki son sürümdür."""

    def __init__(self):
        self.files, self.asked, self.status = {"3.2.0": SETUP}, [], 200
        self.change = {}  # kurulum dosyasının bilgilerinde değişenler
        self.gate = asyncio.Event()  # açılana kadar dosya inmez
        self.gate.set()

    async def answer(self, request):
        self.asked.append(str(request.url))
        if request.url.host == "api.github.com":
            if isinstance(self.status, Exception):
                raise self.status
            return httpx.Response(self.status, json=self.latest())
        return httpx.Response(200, content=self.body(request.url.path.split("/")[-2].removeprefix("v")))

    async def body(self, version):
        await self.gate.wait()
        yield self.files[version]

    def latest(self):
        version, content = list(self.files.items())[-1]
        name = f"Doti-Kurulum-{version}.exe"
        url = f"https://github.com/D3XSIM/Doti/releases/download/v{version}/{name}"
        digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
        setup = {"name": name, "size": len(content), "digest": digest, "browser_download_url": url}
        other = setup | {"name": "Doti-tanitim.mp4", "digest": None}
        assets = [other, setup | self.change]
        page = PAGE.replace("3.2.0", version)
        return {"tag_name": f"v{version}", "html_url": page, "assets": assets, "draft": False}

    def downloads(self):
        return [url for url in self.asked if "/download/" in url]


@pytest.fixture
def github(monkeypatch):
    found = GitHub()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(update, "__version__", "3.1.0")
    client = httpx.AsyncClient
    monkeypatch.setattr(update, "new_client", lambda: client(transport=httpx.MockTransport(found.answer)))
    monkeypatch.setattr(update, "_in_the_way", lambda: "")
    return found


@pytest.fixture
def updater(github):
    """``stages``: geçilen durumlar, ardışık tekrarları atılmış."""

    def note():
        if not found.stages or found.stages[-1] != found.stage:
            found.stages.append(found.stage)

    found = Updater(note)
    found.stages = []
    return found


async def until(found):
    async with asyncio.timeout(5):
        while not found():  # noqa: ASYNC110
            await asyncio.sleep(0)


async def test_new_version_is_downloaded_and_verified(updater, github):
    await updater.check()
    assert updater.stages == ["checking", "downloading", "ready"]
    assert (updater.ready.version, updater.ready.notes, updater.percent) == ("3.2.0", PAGE, 100)
    assert updater.ready.setup.read_bytes() == SETUP
    again = Updater(lambda: None)  # Doti kapanıp açıldı, kurulmadı
    await again.check()
    assert again.ready == updater.ready and len(github.downloads()) == 1


@pytest.mark.parametrize("version", ["3.1.0", "3.0.9", "2.9.9", "3.2.0-deneme", "yeni"])
async def test_only_a_newer_version_is_taken(updater, github, version):
    github.files = {version: SETUP}
    await updater.check()
    assert updater.stages == ["checking", "current"] and github.downloads() == []


async def test_versions_are_compared_as_numbers(updater, github):
    github.files = {"3.10.0": SETUP}
    await updater.check()
    assert updater.ready.version == "3.10.0"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"digest": None}, "eksik ya da hatalı"),
        ({"digest": "md5:1"}, "eksik ya da hatalı"),
        ({"browser_download_url": "https://github.com.kotu.test/a.exe"}, "eksik ya da hatalı"),
        ({"browser_download_url": "http://github.com/a.exe"}, "eksik ya da hatalı"),
        ({"size": 2 * 1024**3}, "eksik ya da hatalı"),
        ({"name": "baska.exe"}, "henüz yok"),
        ({"size": "çok"}, "anlaşılmayan"),
        ({"digest": f"sha256:{'0' * 64}"}, "bozuk indi"),
    ],
)
async def test_suspicious_setup_is_never_ready(updater, github, change, reason):
    github.change = change
    await updater.check()
    assert updater.stage == "failed" and updater.ready is None and reason in updater.error
    assert not list(updates_dir().glob("*.exe"))


@pytest.mark.parametrize(
    ("status", "reason"), [(403, "HTTP 403"), (httpx.ConnectError("x"), "ulaşılamadı"), (500, "HTTP 500")]
)
async def test_failure_is_told_and_does_not_lose_the_ready_one(updater, github, status, reason):
    github.status = status
    await updater.check()
    assert updater.stage == "failed" and reason in updater.error
    github.status = 200
    await updater.check()
    github.status = status
    await updater.check()
    assert updater.ready.version == "3.2.0"


async def test_lost_setup_is_downloaded_again(updater, github):
    """Virüs programı karantinaya alabilir; "Güncelle" o zaman yeniden denetletir."""
    await updater.check()
    updater.ready.setup.unlink()
    with pytest.raises(SetupLostError):
        Setup(updater.ready, reopen=True).check()
    await updater.check()
    Setup(updater.ready, reopen=True).check()
    assert len(github.downloads()) == 2


@pytest.mark.parametrize(
    ("status", "reason"), [(403, "HTTP 403"), (httpx.ConnectError("x"), "ulaşılamadı"), (200, "bozuk")]
)
async def test_lost_setup_that_cannot_be_downloaded_again_is_told(updater, github, status, reason):
    """Dosyası olmayan sürüm "hazır" görünseydi düğme her basışta aynı şeyi söylerdi."""
    await updater.check()
    updater.ready.setup.unlink()
    github.status, github.change = status, {"digest": f"sha256:{'0' * 64}"}
    await updater.check()
    assert updater.stage == "failed" and not updater.ready and reason in updater.error


async def test_withdrawn_version_is_dropped_even_if_the_older_one_fails(updater, github):
    github.files = {"3.3.0": SETUP}
    await updater.check()
    github.files, github.change = {"3.2.0": SETUP}, {"digest": f"sha256:{'0' * 64}"}
    await updater.check()
    assert updater.stage == "failed" and not updater.ready


async def test_withdrawn_version_is_not_installed(updater, github):
    await updater.check()
    waiting = updater.ready
    github.files = {"3.1.0": SETUP}
    await updater.check()
    assert updater.stage == "current" and not updater.ready and not waiting.setup.exists()


async def test_newer_one_replaces_the_waiting_one(updater, github):
    await updater.check()
    old = updater.ready
    github.files["3.3.0"] = b"yeni" * 500
    github.change = {"digest": f"sha256:{'0' * 64}"}  # inen dosya bozuk
    await updater.check()
    assert updater.ready == old and old.setup.exists()
    github.change = {}
    await updater.check()
    assert updater.ready.version == "3.3.0" and not old.setup.exists()


async def test_cancelled_download_continues_later(updater, github):
    github.gate.clear()
    task = asyncio.create_task(updater.check())
    await until(lambda: updater.stage == "downloading")
    await updater.check()  # ikinci istek süren indirmeye karışmaz
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert updater.stage == "idle" and updater.release is None
    github.gate.set()
    await updater.check()
    assert updater.ready


async def test_watch_asks_nothing_when_it_is_off(updater, github, monkeypatch):
    monkeypatch.setattr(update, "_EVERY", 0)
    looked = 0

    def is_on():
        nonlocal looked
        looked += 1
        return looked > 3

    task = asyncio.create_task(updater.watch(is_on))
    await until(lambda: updater.ready)
    task.cancel()
    assert github.asked[0].startswith("https://api.github.com/") and looked > 3


async def test_source_never_updates_itself(github, monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    updater = Updater(lambda: None)
    await updater.check()
    await updater.watch(lambda: True)
    assert updater.stage == "source" and github.asked == []


async def test_installed_versions_leave_no_files(github):
    updates_dir().mkdir(parents=True)
    for version in ("3.0.0", "3.1.0", "3.2.0"):
        (updates_dir() / f"Doti-Kurulum-{version}.exe").write_bytes(b"x")
    assert await finish_previous()
    assert [file.name for file in updates_dir().iterdir()] == ["Doti-Kurulum-3.2.0.exe"]
    assert not await finish_previous()


async def test_setup_that_is_still_closing_is_waited_for(github):
    updates_dir().mkdir(parents=True)
    file = updates_dir() / "Doti-Kurulum-3.1.0.exe"
    file.write_bytes(b"x")
    with file.open("rb"):  # çalışan program gibi silinemez
        task = asyncio.create_task(finish_previous())
        await asyncio.sleep(0.05)
        assert not task.done()
    assert await task and not file.exists()


# --- kurulum


@pytest.fixture
def release(github):
    updates_dir().mkdir(parents=True)
    name = "Doti-Kurulum-3.2.0.exe"
    (updates_dir() / name).write_bytes(SETUP)
    file = RemoteFile(name, "https://github.com/x", len(SETUP), hashlib.sha256(SETUP).hexdigest())
    return Release("3.2.0", PAGE, file)


@pytest.mark.parametrize("reopen", [True, False])
def test_setup_starts_quietly(release, monkeypatch, reopen):
    started, order = [], []
    monkeypatch.setattr(program, "let_setup_in", lambda: order.append("kilit"))
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **options: started.append((args[0], options)))
    Setup(release, reopen).start()
    [(command, options)] = started
    assert command == [str(release.setup), "/SILENT", "/NORESTART", f"/YENIDENAC={int(reopen)}"]
    # Çalışma klasörü kurulum klasörü olsaydı kurulum onu silemezdi.
    assert options["cwd"] == updates_dir() and order == ["kilit"]


@pytest.mark.parametrize("problem", ["değişti", "silindi", "başkası açık", "çalışmıyor"])
def test_setup_that_cannot_start_is_told(release, monkeypatch, problem):
    if problem == "değişti":
        release.setup.write_bytes(SETUP[:-1] + b"!")
    elif problem == "silindi":
        release.setup.unlink()
    elif problem == "başkası açık":
        monkeypatch.setattr(update, "_in_the_way", lambda: "Açık.")
    with pytest.raises(UpdateError):  # sonuncusu: içeriği doğru ama program değil
        Setup(release, reopen=True).start()


def test_other_running_dotis_are_seen(monkeypatch):
    monkeypatch.setattr(program, "INSTALLING", "doti-deneme-yok")
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        import psutil

        programs = [child.pid, *(each.pid for each in psutil.Process(child.pid).children())]
        folder = Path(psutil.Process(programs[-1]).exe()).parent
        monkeypatch.setattr(program, "own_folder", lambda: folder)
        assert update._in_the_way() == update._DOTI_OPEN
        monkeypatch.setattr(program, "own_folder", lambda: folder / "yok")
        assert not update._in_the_way()
        monkeypatch.setattr(update, "_SETUP_NAME", "python{}.exe")  # elle açılmış bir kurulum da çakışırdı
        assert update._in_the_way() == update._SETUP_OPEN
    finally:
        child.communicate()


def test_released_setup_has_the_expected_name():
    recipe = (Path(__file__).parent.parent / "paket" / "kurulum.iss").read_text("utf-8-sig")
    assert "OutputBaseFilename=Doti-Kurulum-{#Surum}\n" in recipe
    assert update._SETUP_NAME == "Doti-Kurulum-{}.exe"
    assert json.dumps(update._LATEST).startswith('"https://api.github.com/repos/')
