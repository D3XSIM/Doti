from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from pydantic import BaseModel

from neurox.core.undo import UndoError, UndoStore
from neurox.tools import files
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


def test_failed_copy_between_drives_leaves_source(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch) -> None:
    source, target = ctx.cwd / "a", ctx.cwd / "b"
    source.write_text("x")

    def broken_copy(_: Path, to: Path) -> None:
        to.write_text("yarım", encoding="utf-8")
        raise OSError("disk dolu")

    monkeypatch.setattr(files, "_same_drive", lambda *_: False)
    monkeypatch.setattr(files.shutil, "copy2", broken_copy)
    with pytest.raises(OSError, match="disk dolu"):
        files._move_item(source, target)
    assert source.read_text() == "x"
    assert not target.exists()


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
