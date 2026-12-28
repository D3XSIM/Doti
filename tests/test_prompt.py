"""Modelin hangi dilde cevap vereceği."""

import pytest

from doti.app.display import spoken
from doti.core import context, prompt
from doti.core.language import LANGUAGES, use
from doti.core.messages import Message
from doti.tools.core_set import core_tools


def test_turkish_prompts_say_nothing_about_language(tmp_path) -> None:
    assert "Dil:" not in prompt.system_prompt(tmp_path)
    assert prompt.plan_note() == prompt.PLAN_NOTE
    assert prompt.side_prompt(tmp_path).endswith(f"Çalışma klasörü: {tmp_path}")


@pytest.mark.parametrize("language", [name for name in LANGUAGES if name != "tr"])
def test_other_languages_are_asked_for(tmp_path, language) -> None:
    use(language)
    name = LANGUAGES[language]
    text = prompt.system_prompt(tmp_path, "Hafıza notu")
    assert f"in {name}. Do not switch" in text and text.endswith("\n\nHafıza notu")
    assert f"in {name}, not in Turkish" in prompt.side_prompt(tmp_path)
    assert f"in {name}, not in Turkish.]" in prompt.plan_note()


def test_folders_are_named_in_the_users_language(tmp_path) -> None:
    tool = next(tool for tool in core_tools() if tool.name == "dosya_yaz")
    path = tool.spec().parameters["properties"]["yol"]
    assert "Masaüstü\\notlar.txt" in path["description"]
    use("ru")
    path = tool.spec().parameters["properties"]["yol"]
    assert "Рабочий стол\\notlar.txt" in path["description"]
    text = prompt.system_prompt(tmp_path)
    assert '"Рабочий стол/notlar.txt", "Документы/...", "Загрузки/..."' in text and "Masaüstü" not in text


def test_plan_notes_are_hidden_in_every_language() -> None:
    for language in LANGUAGES:
        use(language)
        noted = f"{prompt.plan_note()}\n\n[not] sil]\n\nbitti"
        use("tr")
        assert prompt.without_own_notes(noted) == "[not] sil]\n\nbitti"
    assert prompt.without_own_notes(f"{prompt.PLAN_OFF_NOTE}\n\nsil") == "sil"
    assert prompt.without_own_notes("Plan modu açık mı?") == "Plan modu açık mı?"


def test_job_note_is_neither_shown_nor_used_as_a_title(tmp_path) -> None:
    noted = f"{prompt.JOB_NOTE} Haberleri özetle"
    assert prompt.without_own_notes(noted) == "Haberleri özetle"
    assert spoken(Message("user", f"{prompt.PLAN_OFF_NOTE}\n\n{noted}")) == "Haberleri özetle"


def test_summary_is_asked_and_shown_in_the_language_of_the_user() -> None:
    talk = [Message("user", "Fasse das zusammen")]
    assert context.summary_prompt(talk, 9000).text.endswith("</konuşma>")
    use("de")
    assert context.summary_prompt(talk, 9000).text.endswith("Write your answer in Deutsch, not in Turkish.")
    fresh = [Message("tool", "içerik", tool_name="dosya_oku")]
    for outputs in ([], fresh):
        text = context.compacted("Das Ziel.\n\nZwei Dateien.", "Weiter\n\nbitte", outputs, 9000).text
        assert context.summary_in(text) == ("Das Ziel.\n\nZwei Dateien.", "Weiter\n\nbitte")
    assert context.summary_in("Önceki konuşmanın özeti ne?") is None
