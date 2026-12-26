from __future__ import annotations

import asyncio
import hashlib
import threading
import zipfile
from collections import namedtuple
from pathlib import Path

import httpx
import pytest

from doti.engine import download as dl
from doti.engine.catalog import RemoteFile
from doti.engine.download import DownloadError, Phase, Progress, download, extract_zips, part_path

DATA = bytes(range(256)) * 20_000  # 5 MB
FILE = RemoteFile("model.bin", "https://ornek.test/model.bin", len(DATA), hashlib.sha256(DATA).hexdigest())


class FakeHost:
    """Range destekleyen (ya da bilerek yanlış davranan) dosya sunucusu."""

    def __init__(self, data: bytes = DATA, *, ranges: bool = True, cut_first: int = 0) -> None:
        self.data = data
        self.ranges = ranges
        self.cut_first = cut_first
        self.requests: list[str | None] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        wanted = request.headers.get("Range")
        self.requests.append(wanted)
        total = len(self.data)
        if not wanted or not self.ranges:
            body = self.data[: self.cut_first] if self.cut_first and len(self.requests) == 1 else self.data
            return httpx.Response(200, headers={"Content-Length": str(total)}, content=_stream(body))
        start = int(wanted.removeprefix("bytes=").removesuffix("-"))
        headers = {"Content-Range": f"bytes {start}-{total - 1}/{total}"}
        return httpx.Response(206, headers=headers, content=_stream(self.data[start:]))


async def _stream(body: bytes):
    for start in range(0, len(body), 700_000):
        yield body[start : start + 700_000]


async def run(host, target: Path, file: RemoteFile = FILE, progress=None) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(host)) as client:
        await download(file, target, client=client, progress=progress, backoff=0)


async def test_downloads_verifies_and_reports_progress(tmp_path: Path) -> None:
    seen: list[Progress] = []
    target = tmp_path / "alt" / "model.bin"
    await run(FakeHost(), target, progress=seen.append)
    assert target.read_bytes() == DATA
    assert not part_path(target).exists()
    assert {item.phase for item in seen} == {Phase.DOWNLOADING, Phase.VERIFYING}
    assert seen[-1].done == seen[-1].total == len(DATA)


async def test_small_pieces_are_written_together(tmp_path: Path) -> None:
    async def body():
        for start in range(0, len(DATA), 16_384):  # şifreli bağlantıda böyle gelir
            yield DATA[start : start + 16_384]

    seen: list[Progress] = []
    target = tmp_path / "model.bin"
    await run(lambda _: httpx.Response(200, content=body()), target, progress=seen.append)
    steps = [item.done for item in seen if item.phase is Phase.DOWNLOADING]
    assert steps[-1] == len(DATA) and len(steps) <= len(DATA) // dl._CHUNK + 1


async def test_resumes_from_part_file(tmp_path: Path) -> None:
    host = FakeHost()
    target = tmp_path / "model.bin"
    part_path(target).write_bytes(DATA[:1_000_000])
    await run(host, target)
    assert host.requests == ["bytes=1000000-"]
    assert target.read_bytes() == DATA


async def test_server_ignoring_range_restarts_from_zero(tmp_path: Path) -> None:
    target = tmp_path / "model.bin"
    part_path(target).write_bytes(b"x" * 1_000_000)
    await run(FakeHost(ranges=False), target)
    assert target.read_bytes() == DATA


async def test_cut_connection_is_resumed(tmp_path: Path) -> None:
    host = FakeHost(cut_first=2_000_000)
    target = tmp_path / "model.bin"
    await run(host, target)
    assert host.requests == [None, "bytes=2000000-"]
    assert target.read_bytes() == DATA


async def test_connection_that_always_drops_early_still_makes_progress(tmp_path: Path) -> None:
    asked = []

    def flaky(request: httpx.Request) -> httpx.Response:
        start = int(request.headers.get("Range", "bytes=0-").removeprefix("bytes=").removesuffix("-"))
        asked.append(start)

        async def body():
            yield DATA[start : start + 900_000]
            raise httpx.ReadError("koptu", request=request)

        headers = {"Content-Range": f"bytes {start}-{len(DATA) - 1}/{len(DATA)}"}
        return httpx.Response(206 if start else 200, headers=headers, content=body())

    target = tmp_path / "model.bin"
    await run(flaky, target)
    assert asked == [0, 900_000, 1_800_000, 2_700_000, 3_600_000, 4_500_000]
    assert target.read_bytes() == DATA


async def test_complete_part_needs_no_request(tmp_path: Path) -> None:
    host = FakeHost()
    target = tmp_path / "model.bin"
    part_path(target).write_bytes(DATA)
    await run(host, target)
    assert host.requests == []
    assert target.exists()


async def test_hash_mismatch_deletes_part(tmp_path: Path) -> None:
    target = tmp_path / "model.bin"
    with pytest.raises(DownloadError, match="bozuk indi"):
        await run(FakeHost(b"y" * len(DATA)), target)
    assert not target.exists()
    assert not part_path(target).exists()


async def test_changed_remote_size_fails_before_downloading(tmp_path: Path) -> None:
    target = tmp_path / "model.bin"
    with pytest.raises(DownloadError, match="sunucuda değişmiş"):
        await run(FakeHost(DATA + b"!"), target)
    assert not part_path(target).exists()


async def test_temporary_errors_are_retried_then_reported(tmp_path: Path) -> None:
    calls = 0

    def broken(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls % 2:
            return httpx.Response(503)
        raise httpx.ConnectError("yok", request=request)

    target = tmp_path / "model.bin"
    with pytest.raises(DownloadError, match="indirilemedi") as error:
        await run(broken, target)
    assert calls == 6
    assert "duruyor" not in str(error.value)  # henüz hiçbir şey inmedi
    part_path(target).write_bytes(DATA[:10])
    with pytest.raises(DownloadError, match="inen kısım duruyor"):
        await run(broken, target)


async def test_missing_file_is_not_retried(tmp_path: Path) -> None:
    calls = 0

    def missing(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404)

    with pytest.raises(DownloadError, match="404"):
        await run(missing, tmp_path / "model.bin")
    assert calls == 1


async def test_full_disk_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(dl.shutil, "disk_usage", lambda _: usage(10, 10, 0))
    with pytest.raises(DownloadError, match="Diskte yer yetmiyor"):
        await run(FakeHost(), tmp_path / "model.bin")


async def test_cancel_keeps_part_for_next_time(tmp_path: Path) -> None:
    async def endless():
        yield DATA[: dl._CHUNK]
        await asyncio.sleep(60)

    def slow(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=endless())

    target = tmp_path / "model.bin"
    first_chunk = asyncio.Event()
    task = asyncio.create_task(run(slow, target, progress=lambda _: first_chunk.set()))
    await asyncio.wait_for(first_chunk.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert part_path(target).stat().st_size == dl._CHUNK
    host = FakeHost()
    await run(host, target)
    assert host.requests == [f"bytes={dl._CHUNK}-"]


def _zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(zipfile.ZipInfo(name), data)
    return path


async def test_archives_are_merged_and_replace_old_folder(tmp_path: Path) -> None:
    first = _zip(tmp_path / "a.zip", {"llama-server.exe": b"exe", "alt/x.dll": b"x"})
    second = _zip(tmp_path / "b.zip", {"cudart.dll": b"dll"})
    target = tmp_path / "motor" / "cuda"
    target.mkdir(parents=True)
    (target / "yarim.txt").write_text("eski")
    (target.with_name(".cuda-x1y2") / "alt").mkdir(parents=True)  # açarken öldürülen kurulumdan kalan
    await extract_zips([first, second], target)
    names = {path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file()}
    assert names == {"llama-server.exe", "alt/x.dll", "cudart.dll"}
    assert [path.name for path in target.parent.iterdir()] == ["cuda"]


async def test_second_install_leaves_the_running_one_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pencere ve terminal motoru birlikte kurarsa ikisi de eksik klasör bırakmamalı."""
    archives = [_zip(tmp_path / f"{name}.zip", {f"{name}.dll": b"x"}) for name in ("motor", "cuda")]
    target, calls = tmp_path / "motor" / "cuda", []

    def second_starts_between_the_archives(folder: Path, size: int) -> None:
        calls.append(folder)
        if len(calls) == 2:
            dl._extract_all(archives, target, lambda *_: None, threading.Event())

    monkeypatch.setattr(dl, "ensure_free_space", second_starts_between_the_archives)
    await extract_zips(archives, target)
    assert sorted(p.name for p in target.iterdir()) == ["cuda.dll", "motor.dll"]
    assert [p.name for p in target.parent.iterdir()] == ["cuda"]


@pytest.mark.parametrize(
    "name", ["../kotu.txt", "a/../../kotu.txt", "/kotu.txt", "C:/kotu.txt", "a.txt:gizli"]
)
async def test_unsafe_archive_paths_are_rejected(tmp_path: Path, name: str) -> None:
    archive = _zip(tmp_path / "a.zip", {"iyi.txt": b"1", name: b"2"})
    target = tmp_path / "ic" / "hedef"
    with pytest.raises(DownloadError, match="güvenli değil"):
        await extract_zips([archive], target)
    assert not target.exists()
    assert list(target.parent.iterdir()) == []
    assert not (tmp_path / "kotu.txt").exists()


async def test_broken_archive_is_reported(tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(b"zip degil")
    with pytest.raises(DownloadError, match="Arşiv açılamadı"):
        await extract_zips([archive], tmp_path / "hedef")
