from __future__ import annotations

import _winapi
import asyncio
import itertools
import os
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from neurox.core import undo
from neurox.core.paths import existing_name, is_link
from neurox.core.undo import UndoError, UndoStore
from neurox.tools import files
from neurox.tools._job import finish_in_thread
from neurox.tools.base import ActionKind, Tool, ToolContext, ToolError
from neurox.tools.core_set import core_tools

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
    monkeypatch.setattr(files, "send2trash", lambda path: shutil.move(path, bin_folder))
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
    assert [a.kind for a in tool.describe(args, ctx)] == [ActionKind.READ, ActionKind.WRITE]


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


async def test_write_reports_locked_file(ctx: ToolContext) -> None:
    path = ctx.cwd / "a.txt"
    path.write_text("eski")
    path.chmod(0o444)
    with pytest.raises(ToolError, match="Erişim engellendi"):
        await run(ctx, "dosya_yaz", yol="a.txt", icerik="x", uzerine_yaz=True)
    path.chmod(0o666)
    with pytest.raises(UndoError):
        ctx.undo.undo_last("oturum")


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
    assert path.read_text() == "a=\\1\nb=\\1\n"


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
        raise OSError(28, "disk dolu")

    monkeypatch.setattr(undo, "_same_drive", lambda *_: False)
    monkeypatch.setattr(undo, "_copy_file", broken_copy)
    with pytest.raises(ToolError, match=r"kaynak yerinde duruyor.*disk dolu"):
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
    monkeypatch.setattr(files, "recycle_bin_problem", lambda _, size: checked.append(size) or "Çok büyük.")
    monkeypatch.setattr(files, "time", SimpleNamespace(monotonic=itertools.count(step=10).__next__))
    tool, args = parse("dosya_sil", {"yol": "k"})
    assert "en az" in tool.describe(args, ctx)[0].detail
    with pytest.raises(ToolError, match="Çok büyük"):
        await tool.run(args, ctx)
    assert checked == [400]
    assert (ctx.cwd / "k").exists()


async def test_folder_that_cannot_be_measured_is_not_deleted(
    ctx: ToolContext, trash: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert files._measure(ctx.cwd / "yok") == (0, 0, False)
    (ctx.cwd / "k").mkdir()
    monkeypatch.setattr(files, "_measure", lambda *_, **__: (0, 0, False))
    with pytest.raises(ToolError, match="Silinmedi: klasörün tamamı okunamadı"):
        await run(ctx, "dosya_sil", yol="k")
    assert (ctx.cwd / "k").exists()


def test_unset_bin_capacity_is_assumed_small(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if files.recycle_bin_problem(tmp_path, 1):
        pytest.skip("bu makinede Geri Dönüşüm Kutusu yok")
    monkeypatch.setattr(files, "_registry_int", lambda *_: 0)
    monkeypatch.setattr(files.shutil, "disk_usage", lambda _: SimpleNamespace(total=1000))
    assert files.recycle_bin_problem(tmp_path, 50) == ""
    assert files.recycle_bin_problem(tmp_path, 51)


def test_recycle_bin_is_missing_on_unknown_drive() -> None:
    unused = next(d for d in "QWXYZUVT" if not Path(f"{d}:\\").exists())
    assert "yok" in files.recycle_bin_problem(Path(f"{unused}:\\a.txt"), 1)


async def test_real_recycle_bin(ctx: ToolContext) -> None:
    """Kutuya giden tek gerçek dosya: bir baytlık."""
    path = ctx.cwd / "neurox-test-ğ.txt"
    path.write_text("x")
    if files.recycle_bin_problem(path, 1):
        pytest.skip("bu makinede Geri Dönüşüm Kutusu yok")
    text = await run(ctx, "dosya_sil", yol=str(path))
    assert not path.exists()
    assert "gönderildi" in text


def test_core_set_schemas_are_flat() -> None:
    assert len(TOOLS) == 10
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
