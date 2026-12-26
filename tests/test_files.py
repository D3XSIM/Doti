from __future__ import annotations

import _winapi
import asyncio
import itertools
import msvcrt
import os
import shutil
import subprocess
import tempfile
import threading
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import make_pdf
from pydantic import BaseModel

from doti.core import undo
from doti.core.paths import existing_name, is_link
from doti.core.undo import UndoError, UndoStore
from doti.tools import _extract, files
from doti.tools._job import finish_in_thread
from doti.tools.base import ActionKind, Tool, ToolContext, ToolError
from doti.tools.core_set import core_tools

TOOLS = {tool.name: tool for tool in core_tools()}


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    work = Path(os.path.realpath(tmp_path)) / "iş"
    work.mkdir()
    return ToolContext(work, UndoStore(tmp_path / "geri-al"), "oturum")


@pytest.fixture
def trash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Gerçek Geri Dönüşüm Kutusu'nun yerine bir klasör."""
    bin_folder = tmp_path / "kutu"
    bin_folder.mkdir()
    # os.rename: shutil.move bağlantıların içini de kopyalardı.
    monkeypatch.setattr(files, "send2trash", lambda path: os.rename(path, bin_folder / Path(path).name))
    monkeypatch.setattr(files, "_recycle_bin_count", lambda _: len(list(bin_folder.iterdir())))
    monkeypatch.setattr(files, "recycle_bin_problem", lambda *_: "")
    return bin_folder


def parse(name: str, arguments: dict[str, object]) -> tuple[Tool[BaseModel], BaseModel]:
    tool = TOOLS[name]
    return tool, tool.args_model(**arguments)


async def run(ctx: ToolContext, name: str, **arguments: object) -> str:
    tool, args = parse(name, arguments)
    tool.describe(args, ctx)
    return (await tool.run(args, ctx)).text


# --- izin kararından önce bilgi sızmaması ---

_GUARDED = [
    ("dosya_oku", {"yol": "gizli.txt"}),
    ("dosya_yaz", {"yol": "gizli.txt", "icerik": "yeni"}),
    ("dosya_yaz", {"yol": "gizli.txt", "icerik": "yeni", "uzerine_yaz": True}),
    ("dosya_duzenle", {"yol": "gizli.txt", "eski": "parola", "yeni": "x"}),
    ("dosya_duzenle", {"yol": "gizli.txt", "eski": "olmayan metin", "yeni": "x"}),
    ("dosya_tasi", {"kaynak": "gizli.txt", "hedef": "b.txt"}),
    ("dosya_tasi", {"kaynak": "gizli.txt", "hedef": "dolu.txt"}),
    ("dosya_sil", {"yol": "gizli.txt"}),
    ("klasor_olustur", {"yol": "gizli.txt"}),
    ("klasor_listele", {"yol": "gizli.txt"}),
    ("dosya_ara", {"klasor": "gizli.txt", "icerik": "parola"}),
    ("uygulama_ac", {"hedef": r".\gizli.txt"}),
]


@pytest.mark.parametrize(("name", "arguments"), _GUARDED)
def test_describe_is_the_same_whatever_is_on_disk(
    ctx: ToolContext, name: str, arguments: dict[str, object]
) -> None:
    ctx.may_read = lambda _: False
    tool, args = parse(name, arguments)
    empty = tool.describe(args, ctx)
    for file in ("gizli.txt", "gizli1.txt", "dolu.txt"):
        (ctx.cwd / file).write_text("parola=1234\nparola=5678")
    assert tool.describe(args, ctx) == empty


async def test_move_does_not_reveal_an_unreadable_target(ctx: ToolContext) -> None:
    (ctx.cwd / "a.txt").touch()
    ctx.may_read = lambda path: path.name != "gizli.txt"
    tool, args = parse("dosya_tasi", {"kaynak": "a.txt", "hedef": "gizli.txt"})
    empty = tool.describe(args, ctx)
    (ctx.cwd / "gizli.txt").touch()
    assert tool.describe(args, ctx) == empty
    with pytest.raises(ToolError, match="zaten var"):
        await tool.run(args, ctx)


@pytest.mark.parametrize("hidden", ["gizli.txt", "iş"])  # dosyanın kendisi ya da klasörü okunamıyor
async def test_similar_names_are_only_readable_ones(ctx: ToolContext, hidden: str) -> None:
    (ctx.cwd / "gizli.txt").touch()
    with pytest.raises(ToolError, match=r"Benzer adlar: gizli\.txt"):
        await run(ctx, "dosya_oku", yol="gizli1.txt")
    ctx.may_read = lambda path: path.name != hidden
    with pytest.raises(ToolError, match="Bulunamadı") as missing:
        await run(ctx, "dosya_oku", yol="gizli1.txt")
    assert "Benzer" not in str(missing.value)


async def test_details_come_after_the_decision(ctx: ToolContext) -> None:
    (ctx.cwd / "gizli.txt").write_text("parola=1234")
    ctx.may_read = lambda _: False
    with pytest.raises(ToolError, match=r"En yakın satır.*parola=1234"):
        await run(ctx, "dosya_duzenle", yol="gizli.txt", eski="parola = 1234", yeni="x")
    with pytest.raises(ToolError, match="zaten var"):
        await run(ctx, "dosya_yaz", yol="gizli.txt", icerik="x")


def test_edit_also_asks_to_read(ctx: ToolContext) -> None:
    (ctx.cwd / "a.txt").write_text("x")
    tool, args = parse("dosya_duzenle", {"yol": "a.txt", "eski": "x", "yeni": "y"})
    read, write = tool.describe(args, ctx)
    assert (read.kind, write.kind) == (ActionKind.READ, ActionKind.WRITE)
    assert "+y" in write.detail and not read.detail  # onay kutusu her ayrıntıyı ayrı basar


@pytest.mark.parametrize("folder", ["maas2024", r"MAAS2024\alt"])
def test_moving_into_itself_does_not_reveal_subfolders(ctx: ToolContext, folder: str) -> None:
    ctx.may_read = lambda _: False
    source = ctx.cwd / "Özel"
    source.mkdir()
    tool, args = parse("dosya_tasi", {"kaynak": "Özel", "hedef": f"Özel\\{folder}"})
    errors = []
    for _ in range(2):
        with pytest.raises(ToolError, match="kendi içine") as error:
            tool.describe(args, ctx)
        errors.append(str(error.value))
        (source / "maas2024").mkdir(exist_ok=True)
    assert errors[0] == errors[1]


# --- onay beklerken değişen disk: ajan describe'ı ikinci kez çağırıp özetleri karşılaştırır ---


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("dosya_sil", {"yol": "a"}),
        ("dosya_tasi", {"kaynak": "a", "hedef": "b"}),
        ("dosya_yaz", {"yol": "a", "icerik": "x", "uzerine_yaz": True}),
        ("dosya_duzenle", {"yol": "a", "eski": "x", "yeni": "y", "hepsi": True}),
    ],
)
def test_summary_changes_with_the_effect(ctx: ToolContext, name: str, arguments: dict[str, object]) -> None:
    path = ctx.cwd / "a"

    def folder() -> None:
        path.unlink()
        path.mkdir()

    def link() -> None:
        path.rmdir()
        _winapi.CreateJunction(str(ctx.cwd.parent), str(path))

    states = {
        "dosya_yaz": [lambda: None, path.touch],
        "dosya_duzenle": [lambda: path.write_text("x"), lambda: path.write_text("x x")],
    }.get(name, [path.touch, folder, link])
    tool, args = parse(name, arguments)
    seen = []
    for change in states:
        change()
        first, second = ([a.summary for a in tool.describe(args, ctx)] for _ in range(2))
        assert first == second
        seen.append(first[0])
    assert len(set(seen)) == len(states)


# --- durdurma ---


async def test_cancelled_write_finishes_first_and_says_so(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = threading.Event(), threading.Event()
    write = files._write_verified

    def slow_write(*args: object) -> None:
        started.set()
        release.wait(5)
        write(*args)

    monkeypatch.setattr(files, "_write_verified", slow_write)
    task = asyncio.create_task(run(ctx, "dosya_yaz", yol="a.txt", icerik="x"))
    await asyncio.to_thread(started.wait, 5)
    for _ in range(2):  # kullanıcı durdurmaya iki kez basabilir
        task.cancel()
        await asyncio.sleep(0.02)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await task
    assert (ctx.cwd / "a.txt").read_text() == "x"
    (note,) = cancelled.value.__notes__
    assert "iş bitmişti" in note and str(ctx.cwd / "a.txt") in note


async def test_cancelled_work_that_fails_is_reported() -> None:
    started = threading.Event()

    def work(stop: threading.Event) -> None:
        started.set()
        stop.wait(5)
        raise ToolError("durduruldu")

    task = asyncio.create_task(finish_in_thread(work, lambda _: "bitti"))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await task
    assert cancelled.value.__notes__ == ["İşlem tamamlanmadı: durduruldu"]


# --- okuma ---


@pytest.mark.parametrize("codec", ["utf-8", "utf-8-sig", "utf-16", "cp1254"])
async def test_read_detects_encoding(ctx: ToolContext, codec: str) -> None:
    (ctx.cwd / "a.txt").write_bytes("Şu İğne ılık\r\nson".encode(codec))
    text = await run(ctx, "dosya_oku", yol="a.txt")
    assert "Şu İğne ılık\nson" in text


async def test_read_range_tells_how_to_continue(ctx: ToolContext) -> None:
    (ctx.cwd / "a.txt").write_text("\n".join(f"s{i}" for i in range(1, 11)))
    text = await run(ctx, "dosya_oku", yol="a.txt", baslangic=3, satir=2)
    assert "satır 3-4 / 10" in text
    assert "s3\ns4\n" in text
    assert "baslangic=5" in text
    assert "s5" not in text
    with pytest.raises(ToolError, match="10 satır"):
        await run(ctx, "dosya_oku", yol="a.txt", baslangic=11)


async def test_read_caps_size(ctx: ToolContext) -> None:
    (ctx.cwd / "a.txt").write_text(("x" * 99 + "\n") * 1000)
    text = await run(ctx, "dosya_oku", yol="a.txt", satir=1000)
    assert len(text) < files.MAX_READ_CHARS + 500
    assert "baslangic=161" in text
    (ctx.cwd / "b.txt").write_text("y" * 50_000)
    assert "çok uzun" in await run(ctx, "dosya_oku", yol="b.txt")


async def test_read_rejects_binary_folder_and_missing(ctx: ToolContext) -> None:
    (ctx.cwd / "a.png").write_bytes(b"\x89PNG\0\0")
    with pytest.raises(ToolError, match="metin dosyası değil"):
        await run(ctx, "dosya_oku", yol="a.png")
    with pytest.raises(ToolError, match="klasor_listele"):
        await run(ctx, "dosya_oku", yol=".")
    (ctx.cwd / "Alışveriş.txt").touch()
    with pytest.raises(ToolError, match=r"Alışveriş\.txt"):
        await run(ctx, "dosya_oku", yol="alisveris")


# --- yazma ---


async def test_write_creates_utf8_without_bom(ctx: ToolContext) -> None:
    tool, args = parse("dosya_yaz", {"yol": "yeni/a.txt", "icerik": "ışık\n"})
    (action,) = tool.describe(args, ctx)
    path = ctx.cwd / "yeni" / "a.txt"
    assert (action.kind, action.target, action.detail) == (ActionKind.WRITE, str(path), "ışık\n")
    assert not path.parent.exists()
    result = await tool.run(args, ctx)
    assert path.read_bytes() == "ışık\n".encode()
    assert str(path) in result.text
    assert "8 bayt, 1 satır" in result.text
    ctx.undo.undo_last("oturum")
    assert not path.parent.exists()


async def test_write_needs_flag_to_overwrite(ctx: ToolContext) -> None:
    path = ctx.cwd / "a.txt"
    path.write_text("eski")
    with pytest.raises(ToolError, match="uzerine_yaz=true"):
        await run(ctx, "dosya_yaz", yol="a.txt", icerik="")
    tool, args = parse("dosya_yaz", {"yol": "a.txt", "icerik": "", "uzerine_yaz": True})
    assert "-eski" in tool.describe(args, ctx)[0].detail
    await tool.run(args, ctx)
    assert path.read_bytes() == b""
    ctx.undo.undo_last("oturum")
    assert path.read_text() == "eski"


@pytest.mark.parametrize("codec", ["utf-8", "utf-8-sig", "utf-16", "cp1254"])
async def test_overwrite_keeps_encoding_and_newlines(ctx: ToolContext, codec: str) -> None:
    path = ctx.cwd / "a.csv"
    path.write_bytes("ad;şehir\r\nAli;Muğla\r\n".encode(codec))
    text = await run(ctx, "dosya_yaz", yol="a.csv", icerik="ad;şehir\nAyşe;Iğdır\n", uzerine_yaz=True)
    assert path.read_bytes() == "ad;şehir\r\nAyşe;Iğdır\r\n".encode(codec)
    assert "Kodlama" not in text


async def test_overwrite_says_when_encoding_must_change(ctx: ToolContext) -> None:
    path = ctx.cwd / "a.txt"
    path.write_bytes("şeker".encode("cp1254"))
    tool, args = parse("dosya_yaz", {"yol": "a.txt", "icerik": "şeker 😀", "uzerine_yaz": True})
    assert "Kodlama" in tool.describe(args, ctx)[0].detail
    assert "Kodlama" in (await tool.run(args, ctx)).text
    assert path.read_bytes() == "şeker 😀".encode("utf-8-sig")


async def test_write_refuses_formats_it_would_corrupt(ctx: ToolContext) -> None:
    with pytest.raises(ToolError, match="düz metin"):
        await run(ctx, "dosya_yaz", yol="rapor.docx", icerik="x")


@pytest.mark.parametrize("name", ["a.ps1", "a.PSM1", "a.bat"])
async def test_scripts_with_turkish_letters_get_a_bom(ctx: ToolContext, name: str) -> None:
    """Windows PowerShell 5.1 BOM'suz betiği cp1254 sanır; cmd ise BOM'lu .bat dosyasını çalıştıramaz."""
    path = ctx.cwd / name
    expected = "'şeker'".encode("utf-8" if name == "a.bat" else "utf-8-sig")
    await run(ctx, "dosya_yaz", yol=name, icerik="'şeker'")
    assert path.read_bytes() == expected
    path.write_bytes(b"'cay'")
    await run(ctx, "dosya_duzenle", yol=name, eski="cay", yeni="şeker")
    assert path.read_bytes() == expected
    path.write_bytes(b"'cay'")
    await run(ctx, "dosya_yaz", yol=name, icerik="'şeker'", uzerine_yaz=True)
    assert path.read_bytes() == expected
    path.unlink()
    await run(ctx, "dosya_yaz", yol=name, icerik="'cay'")
    assert path.read_bytes() == b"'cay'"


async def test_write_reports_locked_file(ctx: ToolContext) -> None:
    path = ctx.cwd / "a.txt"
    path.write_text("eski")
    path.chmod(0o444)
    with pytest.raises(ToolError, match="Erişim engellendi"):
        await run(ctx, "dosya_yaz", yol="a.txt", icerik="x", uzerine_yaz=True)
    path.chmod(0o666)
    with pytest.raises(UndoError):
        ctx.undo.undo_last("oturum")


async def test_reading_an_open_file_does_not_blame_write_rights(ctx: ToolContext) -> None:
    path = ctx.cwd / "a.txt"
    path.write_text("eski")
    with path.open("rb") as other:
        msvcrt.locking(other.fileno(), msvcrt.LK_NBLCK, 100)
        with pytest.raises(ToolError, match="başka bir programda açık") as error:
            await run(ctx, "dosya_oku", yol="a.txt")
    assert "yazma" not in str(error.value)


async def test_folder_closed_to_new_files_is_reported_at_once(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``C:\\`` kökü de böyledir: içindekiler okunur, yeni dosya oluşturulamaz."""
    monkeypatch.setattr(tempfile, "TMP_MAX", 100)  # yoksa mkstemp izin hatasında günlerce dener
    path = ctx.cwd / "var.txt"
    path.write_text("eski")
    await run(ctx, "dosya_duzenle", yol="var.txt", eski="eski", yeni="ajan")
    icacls = partial(subprocess.run, check=True, capture_output=True)
    icacls(["icacls", str(ctx.cwd), "/deny", "*S-1-1-0:(WD)"])
    try:
        with pytest.raises(ToolError, match=r"Erişim engellendi.*klasörde iznin de olmayabilir"):
            await run(ctx, "dosya_yaz", yol="yeni.txt", icerik="x")
        with pytest.raises(ToolError, match="Erişim engellendi"):
            await run(ctx, "dosya_duzenle", yol="var.txt", eski="ajan", yeni="x")
        with pytest.raises(UndoError, match=r"Geri alınamadı.*erişim izni yok"):
            ctx.undo.undo_last("oturum")
    finally:
        icacls(["icacls", str(ctx.cwd), "/remove:d", "*S-1-1-0"])
    assert os.listdir(ctx.cwd) == ["var.txt"]
    assert path.read_text() == "ajan"


@pytest.mark.parametrize("existed", [True, False])
async def test_file_saved_while_we_write_is_not_overwritten(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch, existed: bool
) -> None:
    path = ctx.cwd / "a.txt"
    if existed:
        path.write_text("eski")
    write = files.atomic_write

    def user_saves_first(*args: object) -> None:
        path.write_text("kullanici")
        write(*args)

    monkeypatch.setattr(files, "atomic_write", user_saves_first)
    with pytest.raises(ToolError, match="bu arada değişti"):
        await run(ctx, "dosya_yaz", yol="a.txt", icerik="x", uzerine_yaz=True)
    assert path.read_text() == "kullanici"
    assert not ctx.undo.has_changes("oturum")


# --- düzenleme ---


@pytest.mark.parametrize("codec", ["utf-8", "utf-8-sig", "utf-16", "cp1254"])
async def test_edit_preserves_encoding_and_newlines(ctx: ToolContext, codec: str) -> None:
    path = ctx.cwd / "a.txt"
    path.write_bytes("bir\r\nşeker\r\nüç\nson".encode(codec))
    await run(ctx, "dosya_duzenle", yol="a.txt", eski="bir\nşeker", yeni="bir\nçay\nşeker")
    assert path.read_bytes() == "bir\r\nçay\r\nşeker\r\nüç\nson".encode(codec)


async def test_edit_requires_unique_match(ctx: ToolContext) -> None:
    path = ctx.cwd / "a.txt"
    path.write_text("a=1\nb=1\n")
    with pytest.raises(ToolError, match="satır 1, 2"):
        await run(ctx, "dosya_duzenle", yol="a.txt", eski="1", yeni="2")
    assert "2 yerde" in await run(ctx, "dosya_duzenle", yol="a.txt", eski="1", yeni=r"\1", hepsi=True)
    with pytest.raises(ToolError, match="boş olamaz"):
        await run(ctx, "dosya_duzenle", yol="a.txt", eski="", yeni="x")
    assert path.read_text() == "a=\\1\nb=\\1\n"


async def test_editing_an_empty_file_fills_it(ctx):
    (ctx.cwd / "a.txt").write_bytes(b"")
    await run(ctx, "dosya_duzenle", yol="a.txt", eski="", yeni="bugün yağmur yağdı")
    assert (ctx.cwd / "a.txt").read_text(encoding="utf-8") == "bugün yağmur yağdı"


def test_edit_of_a_long_file_shows_the_change(ctx: ToolContext) -> None:
    lines = [f"deger_{i} = {i}" for i in range(1, 6001)]
    (ctx.cwd / "a.py").write_text("\n".join(lines))
    tool, args = parse("dosya_duzenle", {"yol": "a.py", "eski": "deger_4000 =", "yeni": "yeni_ad ="})
    detail = tool.describe(args, ctx)[-1].detail
    assert "@@ -3997,7 +3997,7 @@\n deger_3997 = 3997" in detail
    assert "-deger_4000 = 4000\n+yeni_ad = 4000\n" in detail
    # Değişen yerler birbirinden uzaksa fark yerine değişecek metnin kendisi gösterilir.
    tool, args = parse("dosya_duzenle", {"yol": "a.py", "eski": "deger_", "yeni": "yeni_", "hepsi": True})
    action = tool.describe(args, ctx)[-1]
    assert action.detail == "Değişecek metin:\ndeger_\n\nYeni metin:\nyeni_"
    assert "6000 yerde" in action.summary


def test_overwriting_a_long_file_shows_the_change(ctx: ToolContext) -> None:
    lines = [f"satır {i}" for i in range(6000)]
    (ctx.cwd / "a.txt").write_text("\n".join(lines), encoding="utf-8")
    for changed, shown in [
        ([*lines[:5000], "yeni", *lines[5000:]], "@@ -4998,6 +4998,7 @@"),
        (lines, "(satırlarda fark yok)"),
        ([line + "!" for line in lines], "çok uzun. Yeni içerik:)\nsatır 0!"),
    ]:
        text = "\n".join(changed)
        tool, args = parse("dosya_yaz", {"yol": "a.txt", "icerik": text, "uzerine_yaz": True})
        assert shown in tool.describe(args, ctx)[0].detail


def test_new_text_is_shown_even_if_the_diff_is_too_long(ctx: ToolContext) -> None:
    def detail(name: str, **arguments: object) -> str:
        tool, args = parse(name, {"yol": "a.py", **arguments})
        return tool.describe(args, ctx)[-1].detail

    lines = [f"print('satır {i}, eski sürümün metni')" for i in range(600)]
    (ctx.cwd / "a.py").write_text("\n".join(lines), encoding="utf-8")
    # Baştan yazma, uzun dosyanın sonundaki büyük değişiklik, her yere dağılmış değişiklikler.
    scattered = [f"y({i})" if i % 4 == 0 else line for i, line in enumerate(lines[:-1])]
    for changed, removed in [
        (["yeni()"], 600),
        ([*lines[:300], "yeni()", *lines[590:]], 290),
        ([*scattered, "yeni()"], 151),
    ]:
        shown = detail("dosya_yaz", icerik="\n".join(changed), uzerine_yaz=True)
        assert shown.startswith("--- eski/a.py")
        assert shown.endswith("\n+yeni()")
        assert f"Silinen: {removed} satır" in shown
    block = "\n".join(lines[:300])
    assert detail("dosya_duzenle", eski=block, yeni="yeni()").endswith("\n\nYeni metin:\nyeni()")
    added = "x = 1\n" * 1300
    assert detail("dosya_duzenle", eski=lines[5], yeni=added).endswith(added)
    # Tek uzun satır: sıkıştırılmış JSON gibi.
    (ctx.cwd / "a.py").write_text(", ".join(f"k{i}={i}" for i in range(3000)))
    shown = detail("dosya_duzenle", eski="k2500=2500", yeni="k2500=0")
    assert shown == "Değişecek metin:\nk2500=2500\n\nYeni metin:\nk2500=0"


async def test_edit_errors_help(ctx: ToolContext) -> None:
    (ctx.cwd / "a.txt").write_text("ilk\n    toplam = fiyat * adet\n")
    with pytest.raises(ToolError, match=r"En yakın satır \(2\.\):     toplam = fiyat \* adet"):
        await run(ctx, "dosya_duzenle", yol="a.txt", eski="toplam = fiyat*adet", yeni="x")
    with pytest.raises(ToolError, match="boş olamaz"):
        await run(ctx, "dosya_duzenle", yol="a.txt", eski="", yeni="x")
    (ctx.cwd / "b.txt").write_bytes("ş".encode("cp1254"))
    with pytest.raises(ToolError, match="cp1254"):
        await run(ctx, "dosya_duzenle", yol="b.txt", eski="ş", yeni="😀")


# --- listeleme ve arama ---


async def test_list(ctx: ToolContext) -> None:
    (ctx.cwd / "b.txt").write_text("x" * 2048)
    (ctx.cwd / "Klasör").mkdir()
    lines = (await run(ctx, "klasor_listele")).splitlines()
    assert lines[0] == f"{ctx.cwd}: 1 klasör, 1 dosya"
    assert lines[1] == "[klasör] Klasör"
    assert lines[2].startswith("b.txt (2,0 KB, ")


@pytest.mark.parametrize("modified", [-1, -460_000_000, 300_000_000_000])
async def test_list_survives_odd_dates(ctx: ToolContext, modified: int) -> None:
    for name in ("dede.jpg", "notlar.txt"):
        (ctx.cwd / name).touch()
    os.utime(ctx.cwd / "dede.jpg", (modified, modified))
    lines = (await run(ctx, "klasor_listele")).splitlines()
    assert lines[1].startswith("dede.jpg (0 bayt, ")
    assert lines[2].startswith("notlar.txt (0 bayt, ")


async def test_folder_named_like_an_alias_shows_its_full_path(ctx: ToolContext) -> None:
    folder = ctx.cwd / "documents"
    folder.mkdir()
    (folder / "a.txt").touch()
    text = await run(ctx, "klasor_listele")
    assert f"[klasör] documents (yolunu tam yaz: {folder})" in text
    assert "a.txt" in await run(ctx, "klasor_listele", yol=str(folder))


async def test_search_takes_brackets_literally(ctx: ToolContext) -> None:
    for name in ("Fatura [2024].pdf", "Fatura 2.pdf"):
        (ctx.cwd / name).touch()
    for pattern in ("Fatura [2024].pdf", "[2024]", "*[2024]*.pdf"):
        text = await run(ctx, "dosya_ara", ad=pattern)
        assert "Fatura [2024].pdf" in text and "Fatura 2.pdf" not in text


async def test_search_by_name_and_content(ctx: ToolContext) -> None:
    for name, text in [("İş/Fatura-1.TXT", "x\nToplam IŞIK"), ("node_modules/fatura.txt", ""), ("c.md", "")]:
        (ctx.cwd / name).parent.mkdir(exist_ok=True)
        (ctx.cwd / name).write_text(text, encoding="utf-8")
    found = await run(ctx, "dosya_ara", ad="fatura")
    assert "Fatura-1.TXT" in found
    assert "1 sonuç" in found
    assert "Bakılmayan klasörler: node_modules" in found
    assert "Fatura-1.TXT, satır 2: Toplam IŞIK" in await run(ctx, "dosya_ara", ad="**/*.txt", icerik="ışık")
    assert "Fatura-1.TXT" in await run(ctx, "dosya_ara", icerik="fatura-1")  # adında geçen de bulunur
    assert "bulunamadı" in await run(ctx, "dosya_ara", ad="*.pdf")
    with pytest.raises(ToolError, match="klasor alanına"):
        await run(ctx, "dosya_ara", ad="Belgeler/*.pdf")


async def test_search_skips_what_may_not_be_read(ctx: ToolContext) -> None:
    for name in ("açık/a.txt", "kapalı/b.txt", ".env"):
        (ctx.cwd / name).parent.mkdir(exist_ok=True)
        (ctx.cwd / name).write_text("parola=1234", encoding="utf-8")
    asked = []

    def may_read(path):
        asked.append(path.name)
        return path.name not in ("kapalı", ".env")

    ctx.may_read = may_read
    text = await run(ctx, "dosya_ara", icerik="parola")
    assert "a.txt, satır 1" in text
    assert "b.txt" not in text and ".env" not in text
    assert "2 öğe izin gerektirdiği için aranmadı" in text
    assert "b.txt" not in asked  # kapalı klasöre hiç girilmedi


async def test_search_is_bounded(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(5):
        (ctx.cwd / f"{i}.txt").touch()
    monkeypatch.setattr(files, "MAX_SEARCH_RESULTS", 3)
    text = await run(ctx, "dosya_ara", ad="*.txt")
    assert "3 sonuç" in text
    assert "başka sonuç olabilir" in text
    monkeypatch.setattr(files, "MAX_SEARCH_SECONDS", -1.0)
    assert "Süre doldu" in await run(ctx, "dosya_ara", ad="*.txt")


# --- taşıma, klasör, silme ---


async def test_move_and_undo(ctx: ToolContext) -> None:
    source = ctx.cwd / "a.txt"
    source.write_text("x")
    (ctx.cwd / "k").mkdir()
    tool, args = parse("dosya_tasi", {"kaynak": "a.txt", "hedef": "k"})
    target = ctx.cwd / "k" / "a.txt"
    actions = tool.describe(args, ctx)
    assert [(a.kind, a.target) for a in actions] == [
        (ActionKind.READ, str(source)),
        (ActionKind.DELETE, str(source)),
        (ActionKind.WRITE, str(target)),
    ]
    assert str(target) in (await tool.run(args, ctx)).text
    assert target.read_text() == "x"
    assert not source.exists()
    ctx.undo.undo_last("oturum")
    assert source.read_text() == "x"


def test_folder_wide_effects_are_marked_recursive(ctx: ToolContext) -> None:
    (ctx.cwd / "k").mkdir()
    (ctx.cwd / "a.txt").touch()
    for name, arguments, expected in [
        ("dosya_ara", {"klasor": "k"}, True),
        ("dosya_sil", {"yol": "k"}, True),
        ("dosya_sil", {"yol": "a.txt"}, False),
        ("dosya_tasi", {"kaynak": "k", "hedef": "m"}, True),
        ("dosya_tasi", {"kaynak": "a.txt", "hedef": "k"}, False),
    ]:
        tool, args = parse(name, arguments)
        assert {action.recursive for action in tool.describe(args, ctx)} == {expected}


async def test_move_refusals(ctx: ToolContext) -> None:
    for name in ("a.txt", "b.txt"):
        (ctx.cwd / name).write_text(name)
    (ctx.cwd / "k").mkdir()
    for source, target, message in [
        ("a.txt", "b.txt", "zaten var"),
        ("a.txt", "Arşiv", "Hedef klasör yok"),
        ("a.txt", "a.txt", "aynı"),
        ("k", "k/alt", "kendi içine"),
        ("~", "x", "taşınamaz"),
        ("yok.txt", "x.txt", "Bulunamadı"),
    ]:
        with pytest.raises(ToolError, match=message):
            await run(ctx, "dosya_tasi", kaynak=source, hedef=target)
    assert (ctx.cwd / "b.txt").read_text() == "b.txt"


async def test_rename_case_only(ctx: ToolContext) -> None:
    (ctx.cwd / "rapor.txt").touch()
    await run(ctx, "dosya_tasi", kaynak="rapor.txt", hedef="Rapor.txt")
    assert os.listdir(ctx.cwd) == ["Rapor.txt"]
    ctx.undo.undo_last("oturum")
    assert os.listdir(ctx.cwd) == ["rapor.txt"]


async def test_failed_copy_between_drives_leaves_source(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = ctx.cwd / "a.txt"
    source.write_text("x")

    def broken_copy(_: Path, to: Path, stop: threading.Event) -> None:
        to.write_text("yarım", encoding="utf-8")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(undo, "_same_drive", lambda *_: False)
    monkeypatch.setattr(undo, "_copy_file", broken_copy)
    with pytest.raises(ToolError, match=r"kaynak yerinde duruyor.*diskte yer yok"):
        await run(ctx, "dosya_tasi", kaynak="a.txt", hedef="yeni/b.txt")
    assert source.read_text() == "x"
    assert os.listdir(ctx.cwd) == ["a.txt"]
    with pytest.raises(UndoError, match="geri alınacak"):
        ctx.undo.undo_last("oturum")


# --- bağlantılar ---


def present(path: Path) -> bool:
    return os.path.lexists(path)  # hedefi silinmiş bağlantı da sayılır


@pytest.fixture
def link(ctx: ToolContext) -> Path:
    """Çalışma klasöründe, dışarıdaki dolu bir klasörü gösteren bağlantı."""
    outside = ctx.cwd.parent / "disari"
    outside.mkdir()
    (outside / "a.txt").write_text("x")
    _winapi.CreateJunction(str(outside), str(ctx.cwd / "link"))
    return ctx.cwd / "link"


async def test_deleting_a_link_leaves_its_target(ctx: ToolContext, trash: Path, link: Path) -> None:
    tool, args = parse("dosya_sil", {"yol": "link"})
    (action,) = tool.describe(args, ctx)
    assert (action.target, action.recursive) == (str(link), False)
    assert "yalnızca kendisi silinir" in action.detail
    assert "bağlantı" in (await tool.run(args, ctx)).text
    assert not present(link)
    assert (ctx.cwd.parent / "disari" / "a.txt").read_text() == "x"


async def test_broken_link_can_be_deleted(ctx: ToolContext, trash: Path, link: Path) -> None:
    shutil.rmtree(ctx.cwd.parent / "disari")
    await run(ctx, "dosya_sil", yol="link")
    assert not present(link)


async def test_folder_with_links_can_be_deleted(ctx: ToolContext, trash: Path, link: Path) -> None:
    outside = ctx.cwd.parent / "disari"
    (outside / "a.txt").write_bytes(b"x" * 1000)
    folder = ctx.cwd / "k"
    (folder / "node_modules").mkdir(parents=True)
    (folder / "b.txt").write_text("x")
    (ctx.cwd / "yok").mkdir()
    for target, name in [(outside, "dis"), (folder, "dongu"), (ctx.cwd / "yok", "kopuk")]:
        _winapi.CreateJunction(str(target), str(folder / "node_modules" / name))
    (ctx.cwd / "yok").rmdir()
    tool, args = parse("dosya_sil", {"yol": "k"})
    assert "\n1 dosya, 1 bayt" in tool.describe(args, ctx)[0].detail
    assert "gönderildi" in (await tool.run(args, ctx)).text
    assert not folder.exists()
    assert (outside / "a.txt").exists()


async def test_moving_a_link_moves_only_the_link(ctx: ToolContext, link: Path) -> None:
    outside = ctx.cwd.parent / "disari"
    await run(ctx, "dosya_tasi", kaynak="link", hedef="yeni")
    assert not present(link)
    assert is_link(ctx.cwd / "yeni")
    assert (outside / "a.txt").exists()
    ctx.undo.undo_last("oturum")
    assert is_link(link)
    assert not present(ctx.cwd / "yeni")


async def test_links_do_not_cross_drives(
    ctx: ToolContext, link: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(undo, "_same_drive", lambda *_: False)
    with pytest.raises(ToolError, match="bağlantı"):
        await run(ctx, "dosya_tasi", kaynak="link", hedef="yeni")
    (ctx.cwd / "k").mkdir()
    shutil.move(link, ctx.cwd / "k")
    with pytest.raises(ToolError, match="başka yeri gösteren"):
        await run(ctx, "dosya_tasi", kaynak="k", hedef="m")
    assert sorted(os.listdir(ctx.cwd)) == ["k"]
    assert (ctx.cwd.parent / "disari" / "a.txt").exists()


def test_reading_and_writing_through_a_link_show_the_target(ctx: ToolContext, link: Path) -> None:
    for name, extra in [("dosya_oku", {}), ("dosya_yaz", {"icerik": "y", "uzerine_yaz": True})]:
        tool, args = parse(name, {"yol": "link/a.txt", **extra})
        assert tool.describe(args, ctx)[0].target == str(ctx.cwd.parent / "disari" / "a.txt")


async def test_make_folder(ctx: ToolContext) -> None:
    assert str(ctx.cwd / "x" / "y") in await run(ctx, "klasor_olustur", yol="x/y")
    assert "zaten vardı" in await run(ctx, "klasor_olustur", yol="x/y")
    ctx.undo.undo_last("oturum")
    assert not (ctx.cwd / "x").exists()


async def test_delete_goes_to_bin_and_can_be_undone(ctx: ToolContext, trash: Path) -> None:
    path = ctx.cwd / "a.txt"
    path.write_text("x")
    tool, args = parse("dosya_sil", {"yol": "a.txt"})
    (action,) = tool.describe(args, ctx)
    assert (action.kind, action.target) == (ActionKind.DELETE, str(path))
    text = (await tool.run(args, ctx)).text
    assert "Geri Dönüşüm Kutusu'na gönderildi" in text
    assert (trash / "a.txt").exists()
    ctx.undo.undo_last("oturum")
    assert path.read_text() == "x"


async def test_delete_folder_says_undo_is_manual(ctx: ToolContext, trash: Path) -> None:
    (ctx.cwd / "k").mkdir()
    assert "Geri yükle" in await run(ctx, "dosya_sil", yol="k")
    assert (trash / "k").exists()


async def test_delete_does_not_promise_what_is_not_in_the_bin(
    ctx: ToolContext, trash: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (ctx.cwd / "k").mkdir()
    monkeypatch.setattr(files, "_recycle_bin_count", lambda _: 0)
    text = await run(ctx, "dosya_sil", yol="k")
    assert "Kalıcı silinmiş olabilir" in text and "Geri yükle" not in text


def file_with_path_length(folder: Path, length: int, start: str = "") -> Path:
    """Windows'un saydığı birimle (emoji iki birimdir) yolu ``length`` uzunluğunda bir dosya."""
    room = length - len(f"{folder}\\{start}".encode("utf-16-le")) // 2
    path = folder / (start + "a" * room)
    path.write_text("x")
    return path


@pytest.mark.parametrize("start", ["", "😀"])
@pytest.mark.parametrize("whole_folder", [True, False])
async def test_path_too_long_for_the_bin_is_not_deleted(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch, start: str, whole_folder: bool
) -> None:
    """Windows böyle bir öğeyi kutuya koymuyor, klasörün tamamını sormadan kalıcı siliyor."""
    deleted: list[str] = []
    monkeypatch.setattr(files, "send2trash", lambda path: deleted.append(path) or shutil.rmtree(path))
    folder = ctx.cwd / "k" / "alt"
    folder.mkdir(parents=True)
    path = file_with_path_length(folder, 260, start)
    with pytest.raises(ToolError, match=r"Silinmedi: En uzun yol 260 karakter"):
        await run(ctx, "dosya_sil", yol="k" if whole_folder else str(path))
    assert path.exists() and not deleted


def test_longest_path_that_fits_the_bin(ctx: ToolContext) -> None:
    if files.recycle_bin_problem(ctx.cwd, 1, 1):
        pytest.skip("bu makinede Geri Dönüşüm Kutusu yok")
    file_with_path_length(ctx.cwd, 259)
    assert files.recycle_bin_problem(ctx.cwd, 1, files._measure(ctx.cwd).longest) == ""
    (ctx.cwd / "k").mkdir()
    file_with_path_length(ctx.cwd / "k", 260)
    assert files.recycle_bin_problem(ctx.cwd, 1, files._measure(ctx.cwd).longest)


async def test_repeated_delete_does_not_take_a_similar_file(ctx: ToolContext, trash: Path) -> None:
    for name in ("fatura_subat.txt", "fatura_şubat.txt"):
        (ctx.cwd / name).write_text(name, encoding="utf-8")
    await run(ctx, "dosya_sil", yol="fatura_subat.txt")
    for name, arguments in [
        ("dosya_sil", {"yol": "fatura_subat.txt"}),
        ("dosya_sil", {"yol": "FATURA_SUBAT.txt"}),
        ("dosya_tasi", {"kaynak": "fatura_subat.txt", "hedef": "b.txt"}),
        ("dosya_oku", {"yol": "fatura_subat.txt"}),
    ]:
        with pytest.raises(ToolError, match="zaten silindi ya da taşındı") as error:
            await run(ctx, name, **arguments)
        assert "şubat" not in str(error.value)
    tool, args = parse("uygulama_ac", {"hedef": r".\fatura_subat.txt"})
    with pytest.raises(ToolError, match="Bulunamadı"):
        tool.describe(args, ctx)
    assert (ctx.cwd / "fatura_şubat.txt").exists()
    ctx.undo.undo_last("oturum")
    assert "fatura_subat" in await run(ctx, "dosya_oku", yol="fatura_subat.txt")


async def test_repeated_move_does_not_take_a_similar_file(ctx: ToolContext) -> None:
    for name in ("on.txt", "ön.txt"):
        (ctx.cwd / name).write_text(name, encoding="utf-8")
    await run(ctx, "dosya_tasi", kaynak="on.txt", hedef="arşiv/")
    with pytest.raises(ToolError, match="zaten silindi ya da taşındı"):
        await run(ctx, "dosya_tasi", kaynak="on.txt", hedef="arşiv/eski.txt")
    assert (ctx.cwd / "ön.txt").exists()


async def test_fixing_the_letters_of_a_name_keeps_the_spelling_help(ctx: ToolContext) -> None:
    (ctx.cwd / "satis.csv").write_text("x")
    await run(ctx, "dosya_tasi", kaynak="satis.csv", hedef="satış.csv")
    assert "satış.csv" in await run(ctx, "dosya_oku", yol="satis.csv")


async def test_returned_items_are_found_again(ctx: ToolContext, trash: Path) -> None:
    (ctx.cwd / "satış.csv").write_text("a;b")
    await run(ctx, "dosya_sil", yol="satis.csv")
    ctx.undo.undo_last("oturum")
    assert "a;b" in await run(ctx, "dosya_oku", yol="satis.csv")

    (ctx.cwd / "Müşteriler").mkdir()
    await run(ctx, "dosya_tasi", kaynak="Musteriler", hedef="Arşiv/")
    ctx.undo.undo_last("oturum")
    assert "Müşteriler" in await run(ctx, "klasor_listele", yol="Musteriler")

    (ctx.cwd / "özet.txt").write_text("eski")
    await run(ctx, "dosya_sil", yol="özet.txt")
    await run(ctx, "dosya_yaz", yol="özet.txt", icerik="yeni")
    assert "yeni" in await run(ctx, "dosya_oku", yol="ozet.txt")


async def test_returned_twin_is_not_taken_for_the_deleted_one(ctx: ToolContext, trash: Path) -> None:
    for name in ("on.txt", "ön.txt"):
        (ctx.cwd / name).write_text(name, encoding="utf-8")
        await run(ctx, "dosya_sil", yol=name)
    ctx.undo.undo_last("oturum")
    with pytest.raises(ToolError, match="zaten silindi ya da taşındı"):
        await run(ctx, "dosya_sil", yol="on.txt")
    assert (ctx.cwd / "ön.txt").exists()


async def test_delete_refuses_without_recycle_bin(
    ctx: ToolContext, trash: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = ctx.cwd / "a.txt"
    path.touch()
    monkeypatch.setattr(files, "recycle_bin_problem", lambda *_: "Kutu yok.")
    with pytest.raises(ToolError, match=r"Silinmedi: Kutu yok\."):
        await run(ctx, "dosya_sil", yol="a.txt")
    assert path.exists()
    with pytest.raises(ToolError, match="silinemez"):
        await run(ctx, "dosya_sil", yol="~")


async def test_whole_folder_is_measured_before_deleting(
    ctx: ToolContext, trash: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(4):
        (ctx.cwd / "k" / str(i)).mkdir(parents=True)
        (ctx.cwd / "k" / str(i) / "a").write_bytes(b"x" * 100)
    checked: list[int] = []
    monkeypatch.setattr(files, "recycle_bin_problem", lambda _, size, __: checked.append(size) or "Büyük.")
    monkeypatch.setattr(files, "time", SimpleNamespace(monotonic=itertools.count(step=10).__next__))
    tool, args = parse("dosya_sil", {"yol": "k"})
    assert "en az" in tool.describe(args, ctx)[0].detail
    with pytest.raises(ToolError, match=r"Büyük\."):
        await tool.run(args, ctx)
    assert checked == [400]
    assert (ctx.cwd / "k").exists()


async def test_folder_that_cannot_be_measured_is_not_deleted(
    ctx: ToolContext, trash: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not files._measure(ctx.cwd / "yok").complete
    (ctx.cwd / "k").mkdir()
    monkeypatch.setattr(files, "_measure", lambda *_, **__: files._Contents(complete=False))
    with pytest.raises(ToolError, match="Silinmedi: klasörün tamamı okunamadı"):
        await run(ctx, "dosya_sil", yol="k")
    assert (ctx.cwd / "k").exists()


def test_unset_bin_capacity_is_assumed_small(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if files.recycle_bin_problem(tmp_path, 1, 1):
        pytest.skip("bu makinede Geri Dönüşüm Kutusu yok")
    monkeypatch.setattr(files, "_registry_int", lambda *_: 0)
    monkeypatch.setattr(files.shutil, "disk_usage", lambda _: SimpleNamespace(total=1000))
    assert files.recycle_bin_problem(tmp_path, 50, 1) == ""
    assert files.recycle_bin_problem(tmp_path, 51, 1)


def test_recycle_bin_is_missing_on_unknown_drive() -> None:
    unused = next(d for d in "QWXYZUVT" if not Path(f"{d}:\\").exists())
    assert "yok" in files.recycle_bin_problem(Path(f"{unused}:\\a.txt"), 1, 1)


def forget_bin_entry(path: Path) -> None:
    """Denemenin tek kaydını kutudan alır; yoksa kullanıcının kutusu her koşuda biraz daha dolar."""
    records = Path(f"{path.drive}\\$Recycle.Bin").glob("*/$I*.txt")
    (record,) = [r for r in records if str(path).encode("utf-16-le") in r.read_bytes()]
    record.with_name(f"$R{record.name[2:]}").unlink()
    record.unlink()


async def test_real_recycle_bin(ctx: ToolContext) -> None:
    """Kutuya giden tek gerçek dosya: bir baytlık."""
    path = ctx.cwd / "doti-test-ğ.txt"
    path.write_text("x")
    if files.recycle_bin_problem(path, 1, 1):
        pytest.skip("bu makinede Geri Dönüşüm Kutusu yok")
    text = await run(ctx, "dosya_sil", yol=str(path))
    assert not path.exists()
    assert "gönderildi" in text
    forget_bin_entry(path)


async def test_pdf_is_read_as_text(ctx: ToolContext) -> None:
    path = ctx.cwd / "fatura.pdf"
    path.write_bytes(make_pdf("Toplam 1250 TL", "Son odeme 5 Ocak"))
    text = await run(ctx, "dosya_oku", yol="fatura.pdf")
    assert "Toplam 1250 TL" in text and "[Sayfa 2]" in text and ", PDF)" in text
    with pytest.raises(ToolError, match="metin dosyası değil"):
        await run(ctx, "dosya_duzenle", yol="fatura.pdf", eski="1250", yeni="1")


async def test_partly_read_pdf_says_so(ctx: ToolContext, monkeypatch) -> None:
    monkeypatch.setattr(_extract, "MAX_PDF_PAGES", 1)
    (ctx.cwd / "uzun.pdf").write_bytes(make_pdf("Bir", "Iki"))
    assert "PDF 2 sayfa, yalnızca ilk 1 sayfası okundu" in await run(ctx, "dosya_oku", yol="uzun.pdf")


async def test_broken_and_scanned_pdf(ctx: ToolContext) -> None:
    (ctx.cwd / "bozuk.pdf").write_bytes(b"%PDF-1.7\nyarim kalmis indirme")
    (ctx.cwd / "tarama.pdf").write_bytes(make_pdf(""))
    with pytest.raises(ToolError, match="bozuk"):
        await run(ctx, "dosya_oku", yol="bozuk.pdf")
    with pytest.raises(ToolError, match="taranmış"):
        await run(ctx, "dosya_oku", yol="tarama.pdf")


def test_core_set_schemas_are_flat() -> None:
    assert len(TOOLS) == 12
    for tool in TOOLS.values():
        schema = tool.spec().parameters
        assert "$defs" not in schema
        for prop in schema["properties"].values():
            assert prop["type"] in {"string", "integer", "boolean"}
            assert prop["description"]


@pytest.mark.parametrize("typed", ["satis.csv", "SATIŞ.CSV", "Satis.csv"])
async def test_turkish_letters_may_be_left_out(ctx: ToolContext, trash: Path, typed: str) -> None:
    file = ctx.cwd / "satış.csv"
    file.write_text("kalem,120\n", encoding="utf-8")
    for name, arguments in [
        ("dosya_oku", {"yol": typed}),
        ("dosya_duzenle", {"yol": typed, "eski": "120", "yeni": "130"}),
        ("dosya_tasi", {"kaynak": typed, "hedef": "yeni.csv"}),
        ("dosya_sil", {"yol": typed}),
    ]:
        tool, args = parse(name, arguments)
        # İzin, yazılan ada değil gerçekten dokunulacak dosyaya sorulur.
        assert Path(tool.describe(args, ctx)[0].target) == file
    assert "kalem,120" in await run(ctx, "dosya_oku", yol=typed)


async def test_new_file_keeps_the_typed_name(ctx: ToolContext) -> None:
    (ctx.cwd / "satış.csv").write_text("eski", encoding="utf-8")
    await run(ctx, "dosya_yaz", yol="satis.csv", icerik="yeni")
    assert (ctx.cwd / "satış.csv").read_text(encoding="utf-8") == "eski"
    assert (ctx.cwd / "satis.csv").read_text(encoding="utf-8") == "yeni"


def test_ambiguous_or_unreadable_names_are_not_guessed(ctx: ToolContext) -> None:
    for name in ("ışık.txt", "işik.txt", "gizli ş.txt"):
        (ctx.cwd / name).write_text("x", encoding="utf-8")
    ctx.may_read = lambda path: "ş.txt" not in path.name
    for typed in ("isik.txt", "gizli s.txt"):
        assert existing_name(ctx.cwd / typed, ctx.may_read) == ctx.cwd / typed


def test_guessed_name_is_still_followed_to_its_real_place(ctx: ToolContext, tmp_path: Path) -> None:
    private = tmp_path / "ozel"
    private.mkdir(exist_ok=True)
    _winapi.CreateJunction(str(private), str(ctx.cwd / "şirket"))
    for name, field in (("klasor_listele", "yol"), ("dosya_ara", "klasor")):
        tool, args = parse(name, {field: "sirket"} | ({"ad": "*"} if name == "dosya_ara" else {}))
        assert Path(tool.describe(args, ctx)[0].target) == private.resolve()


@pytest.mark.parametrize(
    ("name", "is_site"),
    [("havam.com", True), ("e-devlet.gov.tr", True), ("a.txt", False), ("maas.xls", False), ("a.py", False)],
)
async def test_site_name_searched_as_a_file_is_explained(ctx: ToolContext, name: str, is_site: bool) -> None:
    with pytest.raises(ToolError) as error:
        await run(ctx, "dosya_oku", yol=name)
    found = await run(ctx, "dosya_ara", ad=name)
    assert ("sayfa_oku ile aç" in str(error.value), "sayfa_oku ile aç" in found) == (is_site, is_site)
