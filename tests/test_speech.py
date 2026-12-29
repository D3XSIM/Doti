"""Motorun ve indirmenin sahteleriyle: gerçek motor binlerce megabayt indirmeden çalışmaz."""

import asyncio
import hashlib
import sys
import threading
import time
import zipfile

import psutil
import pytest

from doti.core.config import downloads_dir, logs_dir
from doti.engine.catalog import ENGINE_BUILDS, ENGINE_VERSION, Backend, EngineError, RemoteFile
from doti.engine.download import Phase
from doti.voice import speech
from doti.voice.speech import Transcription

FAKE = """
import sys
sound = sys.stdin.buffer.read()
sys.stderr.buffer.write("günlüğe: yüklendi".encode() * 2000)  # borunun alacağından çok
sys.stdout.buffer.write(f" Işığı  aç,\\n {len(sound)} bayt.\\n".encode())
"""


@pytest.fixture
def engine(monkeypatch):
    """Whisper'ın yerine çalışacak Python kodu."""
    speech._models_folder().mkdir(parents=True)

    def use(*codes):
        """Birden çoksa sırayla denenirler."""
        monkeypatch.setattr(speech, "_engines", lambda: list(codes))
        monkeypatch.setattr(speech, "_command", lambda code, language: [sys.executable, "-c", code, language])

    use(FAKE)
    return use


def test_speech_becomes_text(engine):
    writing = Transcription("tr")
    writing.start()
    assert writing.finish(b"x" * 300_000) == "Işığı aç, 300000 bayt."
    assert "yüklendi" in (logs_dir() / "whisper.log").read_text("utf-8")
    writing.cancel()


@pytest.mark.parametrize(("code", "words"), [(3, "kod 0x3"), (0xC0000135, "Visual C\\+\\+")])
def test_a_failing_engine_is_explained(engine, code, words):
    engine(f"import ctypes; ctypes.windll.kernel32.ExitProcess({code})")
    writing = Transcription("tr")
    writing.start()
    with pytest.raises(EngineError, match=words):
        writing.finish(b"x" * 300_000)


def test_missing_engine_is_explained(engine, monkeypatch):
    monkeypatch.setattr(speech, "_command", lambda *_: ["Z:/yok/whisper-cli.exe"])
    with pytest.raises(EngineError, match="başlatılamadı"):
        Transcription("tr").start()


DEAD = "import ctypes; ctypes.windll.kernel32.ExitProcess(3)"


def test_engine_that_fails_is_replaced(engine):
    engine(f"import sys; sys.stdin.buffer.read(); {DEAD}", FAKE)  # sesi aldıktan sonra
    writing = Transcription("tr")
    writing.start()
    writing.check()  # yaşıyor
    assert writing.finish(b"x" * 300_000) == "Işığı aç, 300000 bayt."

    engine(DEAD, FAKE)  # modeli yüklerken
    writing = Transcription("tr")
    writing.start()
    first = writing._process
    while first.exit_code is None:
        time.sleep(0.01)
    writing.check()
    assert writing._process is not first  # kullanıcı daha konuşurken
    assert writing.finish(b"ses") == "Işığı aç, 3 bayt."

    engine(DEAD)
    writing = Transcription("tr")
    writing.start()
    with pytest.raises(EngineError, match="kod 0x3"):
        for _ in range(300):
            writing.check()
            time.sleep(0.01)


def test_chat_engine_lends_its_libraries(monkeypatch):
    own = speech._executable()
    own.parent.mkdir(parents=True)
    own.write_bytes(b"MZ yeni")
    own.with_name("whisper.dll").write_bytes(b"MZ kitap")
    assert speech._engines() == [own]

    chat = ENGINE_BUILDS[Backend.CUDA]
    chat.folder.mkdir(parents=True)
    chat.executable.write_bytes(b"MZ")
    (chat.folder / "whisper-cli.exe").write_bytes(b"yarim")
    assert speech._engines() == [chat.folder / "whisper-cli.exe", own]
    assert (chat.folder / "whisper-cli.exe").read_bytes() == b"MZ yeni"
    assert sorted(each.name for each in chat.folder.iterdir()) == [
        "llama-server.exe", "whisper-cli.exe", "whisper.dll",
    ]  # fmt: skip

    (chat.folder / "whisper.dll").unlink()
    monkeypatch.setattr(speech.shutil, "copyfile", lambda *_: (_ for _ in ()).throw(PermissionError()))
    assert speech._engines() == [own]
    monkeypatch.undo()


def test_pair_of_engines_was_tried_together():
    """Tutmuyorsa: yeni sohbet motoruyla konuşma denenir, sonra ``_SHARES_WITH`` değişir."""
    assert speech._SHARES_WITH == ENGINE_VERSION


def test_giving_up_ends_the_engine(engine):
    engine("import time; time.sleep(60)")
    writing = Transcription("tr")
    writing.start()
    engine_id, texts = writing._process.pid, []
    waiting = threading.Thread(target=lambda: texts.append(writing.finish(b"ses")))
    waiting.start()
    time.sleep(0.1)
    writing.cancel()
    waiting.join(5)
    assert texts == [""] and not psutil.pid_exists(engine_id)

    late = Transcription("tr")
    late.cancel()
    late.start()
    assert late._process is None and late.finish(b"ses") == ""


def test_command_keeps_the_sound_and_the_paths_out():
    command = speech._command(speech._executable(), "de")
    assert command[command.index("--language") + 1] == "de"
    assert command[command.index("--model") + 1] == "ggml-large-v3-turbo-q8_0.bin"  # klasörsüz
    assert command[-2:] == ["--file", "-"]
    assert "--output-txt" in command and "--no-timestamps" not in command


# --- kurulum -------------------------------------------------------------------------------


@pytest.fixture
def files(monkeypatch, tmp_path):
    """İnecek dosyaların küçük sahteleri; inenlerin adları."""
    archive = tmp_path / "motor.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("Release/whisper-cli.exe", b"MZ")
    contents, fetched = {}, []
    for name, data in (("_ENGINE", archive.read_bytes()), ("_MODEL", b"model"), ("_DETECTOR", b"vad")):
        old = getattr(speech, name)
        file = RemoteFile(old.name, old.url, len(data), hashlib.sha256(data).hexdigest())
        monkeypatch.setattr(speech, name, file)
        contents[file.name] = data

    async def fetch(file, target, *, client, progress):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents[file.name])
        fetched.append(file.name)

    monkeypatch.setattr(speech, "download", fetch)
    return fetched


def test_only_what_is_missing_is_downloaded(files):
    names = ["whisper-bin-x64.zip", "ggml-large-v3-turbo-q8_0.bin", "ggml-silero-v6.2.0.bin"]
    assert [file.name for file in speech.missing()] == names
    seen = []
    asyncio.run(speech.install(seen.append))
    assert files == names and speech.missing() == []
    assert seen[-1].phase is Phase.EXTRACTING
    assert not (downloads_dir() / names[0]).exists()

    (speech._models_folder() / names[2]).write_bytes(b"yarim")
    asyncio.run(speech.install())
    assert files[3:] == names[2:]


def test_engine_is_not_downloaded_again_after_giving_up(files, monkeypatch):
    fetch = speech.download

    async def interrupted(file, *args, **options):
        if file is speech._MODEL:
            raise asyncio.CancelledError
        await fetch(file, *args, **options)

    monkeypatch.setattr(speech, "download", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(speech.install())
    assert files == [speech._ENGINE.name] and speech.missing() == [speech._MODEL, speech._DETECTOR]


def test_half_downloaded_files_continue(files):
    model = speech.missing()[1]
    speech._models_folder().mkdir(parents=True)
    (speech._models_folder() / f"{model.name}.part").write_bytes(b"mo")
    assert speech.remaining(model) == 3


def test_downloads_are_pinned():
    for file in (speech._ENGINE, speech._MODEL, speech._DETECTOR):
        assert file.url.startswith(("https://github.com/ggml-org/", "https://huggingface.co/gg"))
        assert len(file.sha256) == 64 and "/main/" not in file.url
