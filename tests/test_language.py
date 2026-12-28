"""Çeviriler eksiksiz ve kodla uyumlu mu?

Metin değişince ya da eklenince buradaki testler hangi dosyada neyin eksik olduğunu yazar. Yeni dil için:
``core/language.py`` içindeki ``LANGUAGES`` ile ``_WINDOWS`` ve ``_TAGS``, ``web/language.js`` içindeki
``TRANSLATED``, iki klasöre birer çeviri dosyası, ``core/words.py`` ve ``paket/kurulum.iss``.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

import pytest

import doti
from doti.cli import names
from doti.core import language
from doti.core.config import PermissionRules
from doti.core.language import LANGUAGES, Language, everywhere, t, texts, use
from doti.core.paths import KNOWN_FOLDERS, alias_folder, fold, known_folder, meanings, resolve_path
from doti.core.permissions import PermissionEngine, Rule, Verdict
from doti.desktop.types import Role
from doti.tools.base import OWN_TARGETS, Action, ActionKind

SOURCE = Path(doti.__file__).parent
WEB = SOURCE / "gui" / "web"
OTHERS = [name for name in LANGUAGES if name != "tr"]
_CALL = re.compile(r'\b(?:t|phrase)\(\s*("(?:[^"\\]|\\.)*")')


def python_calls() -> list[tuple[str, ast.Call, str]]:
    calls = []
    for path in SOURCE.rglob("*.py"):
        where = path.relative_to(SOURCE).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("t", "later")
            ):
                calls.append((f"{where}:{node.lineno}", node, node.func.id))
    return calls


class _Texts(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: set[str] = set()
        self._skipped = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._skipped += tag in ("title", "script", "style", "svg")
        shown = ("aria-label", "title", "placeholder", "data-empty")
        self.found |= {value for name, value in attrs if name in shown and value and "://" not in value}

    def handle_endtag(self, tag: str) -> None:
        self._skipped -= tag in ("title", "script", "style", "svg")

    def handle_data(self, data: str) -> None:
        if not self._skipped and data.strip():
            self.found.add(data.strip())


def python_texts() -> set[str]:
    firsts = [call.args[0] for _, call, _ in python_calls()]
    return {node.value for node in firsts if isinstance(node, ast.Constant)}


def page_texts() -> set[str]:
    page = _Texts()
    page.feed((WEB / "index.html").read_text(encoding="utf-8"))
    for path in WEB.glob("*.js"):
        lines = path.read_text(encoding="utf-8").splitlines()
        code = "\n".join(line for line in lines if not line.lstrip().startswith(("*", "/*", "//")))
        page.found |= {json.loads(match) for match in _CALL.findall(code)}
    return page.found


def page_catalog(name: str) -> dict[str, str]:
    source = (WEB / "languages" / f"{name}.js").read_text(encoding="utf-8")
    return json.loads(source.partition("export default ")[2].rstrip().removesuffix(";"))


PYTHON, PAGE = python_texts(), page_texts()
CATALOGS = {(name, "python"): texts(name) for name in OTHERS} | {
    (name, "sayfa"): page_catalog(name) for name in OTHERS
}
each_catalog = pytest.mark.parametrize(("name", "part"), CATALOGS)


def placeholders(text: str) -> list[str]:
    return sorted(re.findall(r"\{[^{}]*\}", text))


def edges(text: str) -> tuple[str, str]:
    return text[: len(text) - len(text.lstrip())], text[len(text.rstrip()) :]


@each_catalog
def test_every_text_is_translated(name: str, part: str) -> None:
    wanted, catalog = PYTHON if part == "python" else PAGE, CATALOGS[name, part]
    assert sorted(wanted - catalog.keys()) == [], "çevirisi yok"
    assert sorted(catalog.keys() - wanted) == [], "artık kullanılmıyor"
    assert [key for key, value in catalog.items() if not value.strip()] == []


@each_catalog
def test_translations_fit_the_code(name: str, part: str) -> None:
    for key, value in CATALOGS[name, part].items():
        assert placeholders(key) == placeholders(value), key
        assert edges(key) == edges(value), key
        assert key.endswith("…") == value.endswith("…"), key
        if ": " in key:  # özetler ilk ": " işaretinden bölünür
            assert re.search(r":\s", value), key
        assert key.count("«") == value.count("«"), key


@pytest.mark.parametrize("name", OTHERS)
def test_the_page_and_python_say_the_same(name: str) -> None:
    ours, page = CATALOGS[name, "python"], CATALOGS[name, "sayfa"]
    assert {key: ours[key] for key in PYTHON & PAGE} == {key: page[key] for key in PYTHON & PAGE}


@pytest.mark.parametrize("name", OTHERS)
def test_steps_of_the_page_match_the_summaries(name: str) -> None:
    """Sayfa "Dosyayı oku: a.txt" özetinin fiilini ``TOOLS`` tablosundaki dördüncü sözcükle tanır."""
    source = (WEB / "app.js").read_text(encoding="utf-8").partition("const TOOLS = {")[2].partition("\n};")[0]
    rows = [re.findall(r't\("([^"]*)"\)', row) for row in re.findall(r"\[(.*?)\]", source, re.DOTALL)]
    verbs = {row[3] for row in rows if len(row) == 4}
    assert len(verbs) > 10
    for key, value in texts(name).items():
        if (verb := key.partition(": ")[0]) in verbs and ": " in key:
            assert re.split(r"\s*:\s", value)[0] == page_catalog(name)[verb], key


def test_texts_are_written_where_the_tests_can_see_them() -> None:
    """``t(f"...")`` ve ``t("a" + b)`` hiçbir dosyada bulunamaz; ``t(SABİT)`` ``later`` ile yazılmıştır."""
    hidden = [
        where
        for where, call, name in python_calls()
        if isinstance(call.args[0], ast.JoinedStr | ast.BinOp)
        or (name == "later" and not isinstance(call.args[0], ast.Constant))
    ]
    assert hidden == []


def test_nothing_is_translated_while_loading() -> None:
    """Modül yüklenirken çevrilen metin, dil değişince eski dilde kalır."""

    def early(node: ast.AST) -> list[int]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            values = [*node.args.defaults, *filter(None, node.args.kw_defaults)]
            return [line for value in values for line in early(value)]
        found = isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "t"
        return ([node.lineno] if found else []) + [
            line for child in ast.iter_child_nodes(node) for line in early(child)
        ]

    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in SOURCE.rglob("*.py")}
    assert {str(path): lines for path, tree in trees.items() if (lines := early(tree))} == {}


def test_the_page_knows_every_language() -> None:
    source = (WEB / "language.js").read_text(encoding="utf-8")
    assert json.loads(re.search(r"TRANSLATED = (\[.*?\])", source)[1]) == OTHERS
    assert sorted(path.stem for path in (WEB / "languages").glob("*.js")) == sorted(OTHERS)
    assert sorted(path.stem for path in (SOURCE / "languages").glob("*.json")) == sorted(OTHERS)
    assert language._TAGS.keys() == LANGUAGES.keys() == set(language._WINDOWS.values())


# --- elle yazılan adlar: kurallar ve klasörler her dilde aynı şeyi anlatmalı -----------------------


@pytest.mark.parametrize("group", [list(ActionKind), list(Role), list(KNOWN_FOLDERS)])
def test_names_mean_one_thing_in_all_languages(group: list[str]) -> None:
    owners: dict[str, set[str]] = {}
    for name in group:
        for spelling in everywhere(str(name)):
            owners.setdefault(fold(spelling), set()).add(str(name))
    assert {spelling: names for spelling, names in owners.items() if len(names) > 1} == {}


def test_kinds_are_single_words() -> None:
    assert [name for kind in ActionKind for name in everywhere(kind) if not re.fullmatch(r"\w+", name)] == []


@pytest.mark.parametrize("name", LANGUAGES)
def test_a_rule_survives_a_change_of_language(name: Language) -> None:
    use(name)
    rule = Rule.parse("Yaz(Masaüstü/notlar/**)")
    shown = str(rule)
    for other in LANGUAGES:
        use(other)
        again = Rule.parse(shown)
        assert again.kind is ActionKind.WRITE
        places = [resolve_path(each, Path.cwd(), spoken=False) for each in meanings(again.pattern[:-3])]
        assert known_folder("Masaüstü") / "notlar" in places


@pytest.mark.parametrize("name", LANGUAGES)
def test_folders_have_their_own_names(name: Language) -> None:
    use(name)
    for folder in KNOWN_FOLDERS:
        assert alias_folder(t(folder)) == alias_folder(folder) is not None


def reads(path: Path, cwd: Path, *, cloud: bool = False, local: tuple[str, ...] = (), **rules) -> Verdict:
    engine = PermissionEngine(PermissionRules(**rules), cwd, local_only_dirs=local)
    return engine.decide([Action(ActionKind.READ, str(path), "")], cloud=cloud).verdict


@pytest.mark.parametrize("name", LANGUAGES)
@pytest.mark.parametrize(
    "folder",
    ["Dokumente/Gizli", "~/Dokumente/Gizli", "%USERPROFILE%/Dokumente/Gizli", "{home}/Dokumente/Gizli",
     "Документы/Gizli", "~/Документы/Gizli", "~/Belgeler/Gizli", "Documents/Gizli"],
)  # fmt: skip
def test_protected_folder_does_not_depend_on_the_language(tmp_path, name: Language, folder: str) -> None:
    """Almanca yazılmış yasak, Doti'nin dili değişince sessizce boşa düşmesin."""
    use(name)
    folder = folder.format(home=Path.home())
    secret = known_folder("Belgeler") / "Gizli" / "a.txt"
    assert reads(secret, tmp_path, deny=[f"Oku({folder}/**)"]) is Verdict.DENY
    assert reads(secret, tmp_path, deny=[f"Oku({folder})"]) is Verdict.DENY
    assert reads(secret, tmp_path, local=(folder,), cloud=True) is Verdict.DENY


@pytest.mark.parametrize("name", LANGUAGES)
def test_project_folder_named_like_a_known_one(tmp_path, name: Language) -> None:
    """Projedeki "images" Fransızcada Resimler'in de adıdır."""
    use(name)
    (tmp_path / "images").mkdir()
    own, pictures = tmp_path / "images" / "a.png", known_folder("Resimler") / "a.png"
    for path in (own, pictures):
        assert reads(path, tmp_path, deny=["Oku(images/**)"]) is Verdict.DENY
        assert reads(path, tmp_path, local=("images",), cloud=True) is Verdict.DENY
    allows = PermissionEngine(PermissionRules(allow=["Yaz(images/**)"]), tmp_path)
    assert allows.decide([Action(ActionKind.WRITE, str(own), "")]).verdict is Verdict.ALLOW
    assert allows.decide([Action(ActionKind.WRITE, str(pictures), "")]).verdict is Verdict.ASK
    assert resolve_path("images/a.png", tmp_path) == own


def test_name_of_a_known_folder_reaches_it_when_the_project_has_none(tmp_path) -> None:
    use("fr")
    assert resolve_path("Images/a.png", tmp_path) == known_folder("Resimler") / "a.png"
    use("en")
    assert resolve_path("Images/a.png", tmp_path) == tmp_path / "Images" / "a.png"


def test_old_chat_is_not_private_because_the_language_changed(tmp_path) -> None:
    def engine(*local: str) -> PermissionEngine:
        return PermissionEngine(PermissionRules(), tmp_path, local_only_dirs=local)

    use("fr")
    before = engine("images", "~/Bilder")
    before.note_web("a.com")
    saved = before.snapshot()
    use("en")
    assert engine("images", "~/Bilder").private_in(saved) == (False, False)
    assert engine("images", "Gizli").private_in(saved)[0]
    # 3.1.0 yalnızca yazıldığı gibi olanını saklıyordu
    old = saved | {"local_only": [str(tmp_path / "images")]}
    assert engine("images").private_in(old) == (False, False)


@pytest.mark.parametrize("name", LANGUAGES)
def test_rule_written_with_the_names_on_the_screen(tmp_path, name: Language) -> None:
    use(name)
    cases = [
        (ActionKind.SCREEN, "Screen(window list)", "pencere listesi"),
        (ActionKind.SCREEN, "Screen(tab list)", "sekme listesi"),
        (ActionKind.SEARCH, "Search(previous page)", "önceki sayfa"),
        (ActionKind.APP, "App(Calculator)", "Hesap Makinesi"),
        (ActionKind.INPUT, "Control(site.com: untitled: *)", "site.com: başlıksız: düğme «Sil»"),
        (ActionKind.INPUT, "Contrôle(*élément d'arborescence «Sil»)", "a.exe: b: ağaç öğesi «Sil»"),
    ]
    for kind, rule, target in cases:
        engine = PermissionEngine(PermissionRules(deny=[rule]), tmp_path)
        assert engine.decide([Action(kind, target, "")]).verdict is Verdict.DENY, rule


def test_own_targets_are_translated_only_on_screen() -> None:
    for target in OWN_TARGETS:
        assert len(everywhere(target)) > 1


# --- seçim -------------------------------------------------------------------------------------------


def test_an_unknown_windows_language_speaks_english(monkeypatch) -> None:
    monkeypatch.delenv("DOTI_DIL", raising=False)
    kernel = language.ctypes.windll.kernel32
    for code, want in ((0x041F, "tr"), (0x0C07, "de"), (0x0816, "pt"), (0x0411, "en"), (0x0804, "zh")):
        monkeypatch.setattr(kernel, "GetUserDefaultUILanguage", lambda code=code: code)
        language.of_windows.cache_clear()
        assert language.current() == want
    language.of_windows.cache_clear()


def test_old_files_are_in_the_language_of_windows(monkeypatch) -> None:
    """Doti'yi İngilizce kullanan Türk'ün eski dosyaları Türkçedir, okuduğu eski sayfalar İngilizce."""
    use("ru")
    assert (language.old_encoding(), language.old_file_encoding()) == ("cp1251", "cp1254")
    monkeypatch.setattr(language, "of_windows", lambda: "en")
    for page, want in ((1250, "cp1250"), (932, "cp932"), (1252, "cp1252"), (65001, "cp1252"), (4, "cp1252")):
        monkeypatch.setattr(language.ctypes.windll.kernel32, "GetACP", lambda page=page: page)
        assert language.old_file_encoding() == want


def test_values_go_into_the_translation() -> None:
    use("en")
    assert t("Klasör: {folder}", folder="a{b}") != "Klasör: {folder}"
    assert "a{b}" in t("Klasör: {folder}", folder="a{b}")
    use("tr")
    assert t("Klasör: {folder}", folder="a{b}") == "Klasör: a{b}"
    assert t("{süslü}") == "{süslü}"


def test_dates_and_numbers() -> None:
    moment = datetime(2026, 12, 31)
    shown = {}
    for name in LANGUAGES:
        use(name)
        shown[name] = (language.date_text(moment), language.decimal("1,250.5"))
    assert shown["tr"] == ("31.12.2026", "1.250,5") and shown["en"] == ("2026-12-31", "1,250.5")
    assert shown["fr"] == ("31/12/2026", "1\u202f250,5") and shown["ru"] == ("31.12.2026", "1\xa0250,5")


# --- terminal ------------------------------------------------------------------------------------------


def test_commands_work_in_both_languages() -> None:
    assert {names.canonical(word) for word in ("Help", "yardım", "YARDIM", "yardim")} == {"yardim"}
    assert names.canonical("model") == "model"
    assert all(names.canonical(english) == name for name, english in names._ENGLISH.items())
    assert len(names._TURKISH) == len(names._ENGLISH)


def test_commands_are_shown_in_the_language_of_the_user() -> None:
    assert names.shown("geri-al") == "geri-al"
    use("de")
    assert (names.shown("geri-al"), names.shown("model")) == ("undo", "model")
