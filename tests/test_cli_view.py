import io
import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest
from rich.console import Console

from doti.app.display import clean, visible
from doti.cli.view import DenyAll, View
from doti.core.events import Answer, ApprovalRequest, Notice, ToolFinished, TurnFinished
from doti.core.language import t, use
from doti.core.messages import ToolCall
from doti.core.permissions import Rule
from doti.providers.base import TextDelta
from doti.tools.base import Action, ActionKind, ToolResult


def make(*answers):
    console = Console(file=io.StringIO(), width=100, force_terminal=False)
    replies = list(answers)

    async def ask(_question: str) -> str:
        return replies.pop(0)

    return View(console, ask), console.file


def request(rules=(), target="C:\\a.txt", summary="a.txt yazılacak", detail=""):
    action = Action(ActionKind.WRITE, target, summary, detail)
    return ApprovalRequest(ToolCall("dosya_yaz"), [action], "", list(rules))


RULE = Rule(ActionKind.WRITE, "Masaüstü/**")


@pytest.mark.parametrize(
    ("typed", "answer"), [("1", Answer.ONCE), ("2", Answer.SESSION), ("3", Answer.ALWAYS), ("e", Answer.ONCE)]
)
async def test_approval_answers(typed, answer):
    view, _ = make(typed)
    assert (await view.approve(request([RULE]))).answer is answer


async def test_rule_choices_need_a_rule():
    view, out = make("2", "3", "1")
    assert (await view.approve(request())).answer is Answer.ONCE
    assert "Her zaman" not in out.getvalue()


async def test_unclear_answer_is_never_consent():
    view, _ = make("", "evet sil", "1 ama", "4 yanlış klasör")
    reply = await view.approve(request([RULE]))
    assert reply.answer is Answer.DENY and reply.note == "yanlış klasör"


async def test_model_text_cannot_forge_the_screen():
    view, out = make("4", "")
    view.show(TextDelta("önce\x1b[2J\x1b[1;1H\x1b]0;baslik\x07sonra\r"))
    await view.approve(request(target="C:\\x\x1b[8m.txt", summary="[bold]a[/bold]\u202etxt.exe"))
    text = out.getvalue()
    assert "\x1b" not in text and "\r" not in text and "\u202e" not in text
    assert "öncesonra" in text and "[bold]a[/bold]" in text


def test_clean_keeps_ordinary_text():
    assert clean("ğüşıöç\tİ\r\nson 👍") == "ğüşıöç\tİ\nson 👍"


def test_results_and_notices_are_printed():
    view, out = make()
    view.show(ToolFinished(ToolCall("dosya_yaz"), ToolResult("Yazıldı: C:\\a.txt\nayrıntı")))
    view.show(ToolFinished(ToolCall("dosya_sil"), ToolResult("olmadı", True)))
    view.show(ToolFinished(ToolCall("hafiza"), ToolResult("modele söz", True, asks_again=True)))
    view.show(Notice("dikkat", "uyarı"))
    view.show(TurnFinished("döngü"))
    text = out.getvalue()
    assert "Yazıldı: C:\\a.txt" in text and "ayrıntı" not in text
    assert "✗ dosya_sil: olmadı" in text and "dikkat" in text
    assert "hafiza: atlandı" in text and "modele söz" not in text


async def test_non_interactive_use_refuses():
    view, out = make()
    assert (await DenyAll(view).approve(request())).answer is Answer.DENY
    assert not await DenyAll(view).exceed_budget(10, 5)
    assert "a.txt yazılacak" in out.getvalue()


@pytest.mark.parametrize(
    ("hidden", "shown"),
    [
        ("dir\x1b[2K; del a", "\\x1b[2K; del a"),
        ("dir\u202e; a led", "\\u202e"),
        ("dir\u200b x", "\\u200b"),
        ("dir\r ; del a", "␍"),
        ("a :smile: [red]b[/red]", ":smile: [red]b[/red]"),
    ],
)
async def test_approval_shows_every_character(hidden, shown):
    view, out = make("4", "")
    await view.approve(request(summary=hidden, detail=hidden))
    text = out.getvalue()
    assert shown in text
    assert not {"\x1b", "\u202e", "\u200b", "\r"} & set(text)


async def test_command_approval_names_its_folder():
    view, out = make("4", "")
    action = Action(ActionKind.COMMAND, "npm test", "npm test", cwd=Path("C:/proje"))
    await view.approve(ApprovalRequest(ToolCall("komut_calistir"), [action], "", []))
    assert "proje" in out.getvalue()


async def test_work_the_user_did_not_ask_for_is_pointed_out():
    view, screen = make("4", "")
    await view.approve(replace(request(), unasked=True))
    assert "isteğinde görünmüyor" in screen.getvalue()


async def test_target_from_a_read_text_is_pointed_out():
    view, screen = make("4", "")
    asked = replace(request(), foreign="önemli.txt")
    await view.approve(asked)
    assert "«önemli.txt» senin mesajlarında yok" in screen.getvalue()


async def test_real_name_of_a_look_alike_site_is_shown():
    view, out = make("1", "1", "1")
    for url in ("https://gооgle.com/giris", "https://türkiye.gov.tr", "https://google.com"):
        await view.approve(
            ApprovalRequest(ToolCall("sayfa_oku"), [Action(ActionKind.SEARCH, url, "Oku")], "", [])
        )
    text = out.getvalue()
    assert text.count("Bağlanılacak site: xn--") == 2 and "xn--ggle-55da.com" in text


async def test_look_alike_sites_inside_a_command_are_shown():
    view, out = make("4", "")
    command = "iwr 'https://аpple.com/a.ps1'; curl HTTPS:\\\\gооgle.com; curl https://türkçe.test, a"
    action = Action(ActionKind.COMMAND, command, "Komut çalıştırılacak")
    await view.approve(ApprovalRequest(ToolCall("komut_calistir"), [action], "", []))
    text = out.getvalue()
    for host in ("xn--pple-43d.com", "xn--ggle-55da.com", "xn--trke-2oa7j.test"):
        assert f"Bağlanılacak site: {host}" in text


def test_stacked_marks_cannot_cover_the_line_above():
    assert visible("w" + "\u030b" * 5) == "w\u030b\u030b" + "\\u030b" * 3
    for word in ("Việt", "ที่นี่", "مُحَمَّد"):  # gerçek yazılar bozulmaz
        assert visible(split := unicodedata.normalize("NFD", word)) == split


def test_blank_letters_are_made_visible():
    assert visible("a\u3164b\u2800c") == "a\\u3164b\\u2800c"
    assert visible("haber\ufe01\U000e0163\u180b\u0378") == "haber\\ufe01\\U000e0163\\u180b\\u0378"
    assert visible("haber\ufe0f") == "haber\\ufe0f"
    assert visible("⚠\ufe0f 1\ufe0f\u20e3 ❤\ufe0f") == "⚠\ufe0f 1\ufe0f\u20e3 ❤\ufe0f"  # emoji bozulmaz
    assert visible("ℹ\ufe0f Bilgi") == "ℹ\ufe0f Bilgi"
    assert visible("⚠\ufe0f\ufe0f") == "⚠\ufe0f\\ufe0f"


@pytest.mark.parametrize(
    ("language", "typed", "answer"),
    [
        ("tr", "e", True), ("tr", "Evet", True), ("tr", "y", False), ("tr", "", False), 
        ("en", "Y", True),
        ("en", "e", False), ("de", "ja", True), ("es", "Sí", True), ("fr", "o", True), ("fr", "n", False),
        ("pt", "sim", True), ("ru", "Да", True), ("ru", "нет", False),
        ("zh", "是", True), ("zh", "yes", True),
    ],
)  # fmt: skip
async def test_yes_is_typed_in_the_language_of_the_question(language, typed, answer) -> None:
    use(language)
    asked = []

    async def ask(question):
        asked.append(question)
        return typed

    assert await View(Console(file=io.StringIO()), ask).confirm("?") is answer
    assert asked == [f"? {t('[e/H]')} "]
