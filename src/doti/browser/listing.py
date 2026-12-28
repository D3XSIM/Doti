"""Sayfanın erişilebilirlik ağacını modelin okuyacağı kısa, numaralı satırlara çevirir.

Girdi, Playwright'ın ``aria_snapshot_json(mode="ai")`` ağacıdır. Aynı ağacın yazı hâli olmaz: 900
karakterden uzun hücre ve bağlantı yazılarını sessizce atıyor. Sayfanın yazısı numaralı öğe gibi görünemez:
«» işaretlerini yalnızca bu dosya koyar.
"""

from __future__ import annotations

import functools
import math
import re
from bisect import bisect_left
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from doti.browser.types import Item, Line
from doti.core.language import t
from doti.desktop.types import Role
from doti.tools._extract import mentions, search_terms

_LONG_NAME = 120
_LONG_VALUE = 160
_LONG_TARGET = 40  # adres parçasından türetilen ad, seçenek adı
_FEW_OPTIONS = 8
_BESIDE = 80
_NEARBY = 8  # öğenin neye ait olduğu en çok bu kadar satır yukarıda aranır
_LINKS_IN_LINE = 10
_ONE_LINE = 400  # bundan uzun madde ya da tablo satırı bölünerek yazılır
_BIG_TARGET = 600  # yazısı bundan uzun olan tıklanabilir bölüm sayfanın kendisidir, düğme değil
_DEEPEST = 100  # özyineleme sınırına takılmasın
_PIECE = 700  # aramada uzun satırın bölündüğü boy
_GAP = 5  # satırın önüne gelebilecek "[…]" ve satır sonları
_FEW_LOST = 8
_TELLTALE = 6  # bundan kısa bir gizli değer sayfada rastlantıyla da geçer

_ROLES = {
    "link": Role.LINK,
    "button": Role.BUTTON,
    "textbox": Role.EDIT,
    "searchbox": Role.EDIT,
    "spinbutton": Role.EDIT,
    "combobox": Role.COMBO,
    "option": Role.ITEM,
    "checkbox": Role.CHECK,
    "switch": Role.CHECK,
    "radio": Role.RADIO,
    "tab": Role.TAB,
    "menuitem": Role.MENU,
    "menuitemcheckbox": Role.MENU,
    "menuitemradio": Role.MENU,
    "slider": Role.SLIDER,
    "treeitem": Role.TREE,
}
_TOGGLES = frozenset(("checkbox", "switch", "radio", "menuitemcheckbox", "menuitemradio"))
_FILLED = frozenset((Role.EDIT, Role.COMBO, Role.SLIDER))
_LABELLED = _FILLED | {Role.CHECK, Role.RADIO}
_TELLING = frozenset((Role.LINK, Role.ITEM, Role.TREE, Role.OTHER))  # adı bir şeyin adı olanlar
_INLINE = frozenset(
    ("strong", "emphasis", "code", "mark", "insertion", "time", "math", "subscript", "superscript")
)
_LISTS = frozenset(("list", "table", "grid", "rowgroup"))
_CELLS = frozenset(("cell", "gridcell", "columnheader", "rowheader"))
_RICH = frozenset(("heading", "table", "grid", "treegrid", "tree", "iframe", "dialog"))  # tek satıra sığmaz
_QUIET = frozenset(  # adı modele bir şey anlatmayan bölümler
    ("tabpanel", "tablist", "toolbar", "menubar", "menu", "banner", "contentinfo", "main", "document")
)

_MARKS = ("checked", "disabled", "expanded", "invalid", "pressed", "required", "selected", "level", "cursor")
_MARKS += ("ref", "ariaHidden")
_PROPS = ("url", "baseURI", "placeholder")
_HIDDEN = re.compile(  # denetim ve yön karakterleri, görünmeyen boşluklar, simge yazı tiplerinin harfleri
    "[\0-\x08\x0e-\x1b\x7f-\x84\x86-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180e\u200b-\u200f"
    "\u202a-\u202e\u2060-\u206f\u3164\ud800-\udfff\ue000-\uf8ff\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb"
    "\U000e0000-\U000e0fff\U000f0000-\U0010ffff]"
)
_SPACING = re.compile(r"[\s.\-]*")
_WORD = re.compile(r"\w")
_WORDS = re.compile(r"\w+")
_SEPARATOR = re.compile(r"[\s|·•‹›«»\[\]]+")
_CLOSES = re.compile(r"[,.;:!?)\]}”…]+(?:\s|$)|['’]\w{1,6}\b(?!['’])")  # sözcüğe bitişik yazılanlar
_OPENS = ("(", "[", "{", "“")
_FAKE_LINK = re.compile(r"\[(\s*\d+\s*:[^\[\]]*)\]?")
_CITATION = re.compile(r"\[[^\]]{1,15}\]|[#¶§^↑↩*†‡]+")
_RAISED_CITATION = re.compile(r"\w{1,3}")
_ICON = re.compile(r"[a-z]+(?:_[a-z0-9]+)+")  # Material simgesinin adı: shopping_cart
_NUMBERED = re.compile(r"\[(\d+): |(?<!\S)(\d+) [^\W\d_]+(?: [^\W\d_]+)? «")


def read_tree(tree: Iterable[Any], address: str) -> list[Line]:
    """``address`` bağlantıların tamamlandığı adrestir; çerçevede kendi adresi kullanılır."""
    reader = _Reader(address)
    reader.read(_nodes(tree))
    reader.finish()
    return reader.lines


def items_in(lines: Iterable[Line]) -> Iterator[Item]:
    return (part for line in lines for part in line.parts if isinstance(part, Item))


def with_secrets(lines: list[Line], refs: Collection[str], known: Collection[str] = ()) -> list[Line]:
    """Parola ve ödeme alanlarının değeri burada silinir; ağaçta açık yazıyla durur.

    Kart numarasını yazıldıkça kart resminin üstünde de gösteren sayfalar var; oradan da silinir.
    ``known``: önceki sayfalarda görülen değerler; özet sayfası bunları alan olmadan yazar.
    """
    values = secret_values(lines, refs).union(known)
    masked = functools.partial(without, values)

    def hide(part: str | Item) -> str | Item:
        if isinstance(part, str):
            return masked(part)
        if part.ref in refs:
            return replace(part, name=masked(part.name), value="•" if part.value else "", secret=True)
        return replace(part, name=masked(part.name), value=masked(part.value)) if values else part

    return [replace(line, parts=tuple(map(hide, line.parts))) for line in lines if line.inside not in refs]


def secret_values(lines: list[Line], refs: Collection[str]) -> set[str]:
    return {item.value for item in items_in(lines) if item.ref in refs and len(item.value) >= _TELLTALE}


def without(values: Iterable[str], text: str) -> str:
    for value in values:
        text = _repeated(value).sub("•••", text)
    return text


def _repeated(value: str) -> re.Pattern[str]:
    """Kart numarası sayfada başka aralıklarla da yazılabilir: ``4111 1111…`` ile ``41111111…``."""
    digits = _SPACING.sub("", value)
    if not digits.isdecimal():
        return re.compile(re.escape(value))
    return re.compile(rf"(?<!\d){_SPACING.pattern.join(digits)}(?!\d)")


def with_values(lines: list[Line], values: Mapping[str, str]) -> list[Line]:
    """Ağaçta içeriği bulunmayan alanların değeri; yazısı doğrudan içinde duran zengin metin kutusu gibi."""

    def fill(part: str | Item) -> str | Item:
        is_empty = isinstance(part, Item) and not part.value and part.ref in values
        return replace(part, value=_clean(values[part.ref])) if is_empty else part

    return [replace(line, parts=tuple(map(fill, line.parts))) for line in lines]


# --- modele giden yazı ------------------------------------------------------------------------


def write(line: Line, numbers: Mapping[str, int]) -> str:
    return line.prefix + _joined(line.parts, line.joint, lambda item: _numbered(item, numbers[item.ref]))


def _joined(parts: Sequence[str | Item], joint: str, shown: Callable[[Item], str]) -> str:
    text = ""
    for index, part in enumerate(parts):
        if index and not _is_glued(parts[index - 1], part):
            text += joint
        text += part if isinstance(part, str) else shown(part)
    return text.strip()


def _numbered(item: Item, number: int) -> str:
    return f"[{number}: {_defused(item.name)}]" if item.role is Role.LINK else f"{number} {describe(item)}"


def describe(item: Item) -> str:
    """``onay kutusu «Kabul ediyorum» [kapalı]``"""
    text = f"{t(item.role)} «{_defused(_cut(item.name, _LONG_NAME))}»"
    if item.secret:
        text += t(" (parola ya da ödeme bilgisi; kullanıcı doldurur)")
    else:
        if item.value:
            text += f" = «{_defused(_middle_cut(item.value))}»"
        if item.options:
            text += t(" (seçenekler: {options})", options=_defused(_listed(item.options)))
    is_radio = item.role is Role.RADIO
    marks = [
        (t("dolu") if item.value else t("boş")) if item.secret else "",
        {True: t("açık"), False: t("kapalı"), None: ""}[None if is_radio else item.checked],
        t("seçili") if item.selected or (is_radio and item.checked) else "",
        {True: t("genişletilmiş"), False: t("daraltılmış"), None: ""}[item.expanded],
        t("zorunlu") if item.required else "",
        t("hatalı") if item.invalid else "",
        "" if item.enabled else t("soluk, basılamaz"),
    ]
    marks = [mark for mark in marks if mark]
    return f"{text} [{', '.join(marks)}]" if marks else text


def _listed(options: Sequence[str]) -> str:
    shown = options if len(options) <= _FEW_OPTIONS + 2 else options[:_FEW_OPTIONS]
    rest = len(options) - len(shown)
    text = ", ".join(_cut(option, _LONG_TARGET) for option in shown)
    return t("{text} ve {rest} seçenek daha", text=text, rest=rest) if rest else text


def harmless(text: str, limit: int = 300) -> str:
    """Listenin dışında modele giden sayfa yazısı: başlık, uyarı, tarayıcının form uyarısı."""
    return _defused(_cut(_clean(text), limit))


def _defused(text: str) -> str:
    """Sayfa "12 düğme «Öde»" ya da "[4: Ana sayfa]" yazarak numaralı öğe taklidi yapamasın."""
    text = text.replace("«", '"').replace("»", '"')
    return _FAKE_LINK.sub(r"(\1)", text)


def _is_glued(before: str | Item, after: str | Item) -> bool:
    """Tablo hücresinin içindeki parçaların arası ``_spaced`` ile zaten açılmıştır."""
    if isinstance(before, str) and isinstance(after, str):
        return False
    if isinstance(after, str) and (after[:1].isspace() or _CLOSES.match(after)):
        return True
    return isinstance(before, str) and (before[-1:].isspace() or before.endswith(_OPENS))


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    end = text.rfind(" ", limit // 2, limit)
    return text[: end if end > 0 else limit - 1] + "…"


def _middle_cut(text: str) -> str:
    if len(text) <= _LONG_VALUE:
        return text
    half = _LONG_VALUE // 2
    return t(
        "{start} … ({count} karakter daha) … {end}",
        start=text[:half],
        count=len(text) - 2 * half,
        end=text[-half:],
    )


# --- öğenin neye ait olduğu -------------------------------------------------------------------


def beside(lines: list[Line], ref: str) -> str:
    """Aynı addaki on "Sepete ekle" düğmesini izin sorusunda ayırt ettiren yakın yazı.

    Tablo satırında öteki hücreler; kartta son başlıktan düğmeye kadar olan yazı.
    """
    places = ((i, item) for i, line in enumerate(lines) for item in items_in([line]) if item.ref == ref)
    index, item = next(places, (-1, None))
    if item is None:
        return ""
    if around := _said(lines[index], item):
        return _cut(around, _BESIDE)
    near: list[Line] = []
    for line in reversed(lines[max(0, index - _NEARBY) : index]):
        if any((other.role, other.name) == (item.role, item.name) for other in items_in([line])):
            break  # önceki kartın düğmesi
        near.append(line)
        if line.prefix.startswith("#"):
            return _cut(" ".join(filter(None, map(_said, reversed(near)))), _BESIDE)
    text = ""
    for said in filter(None, map(_said, near)):
        if text and len(said) + len(text) >= _BESIDE:
            break
        text = f"{said} {text}".strip()
    return _cut(text, _BESIDE)


def _said(line: Line, item: Item | None = None) -> str:
    """Satırın anlattığı şey; ``item`` verilirse onun dışındakiler."""
    telling = _TELLING if item is None else _TELLING | {Role.CHECK, Role.RADIO}
    if item and item.role is Role.LINK:
        telling = frozenset()  # menüdeki öteki bağlantılar
    parts = [
        part
        for part in line.parts
        if (_WORD.search(part) if isinstance(part, str) else part is not item and part.role in telling)
    ]
    return _joined(parts, line.joint, lambda other: _defused(other.name))


# --- uzun sayfa -------------------------------------------------------------------------------


def sections(rows: list[str], limit: int) -> list[str]:
    return _packed(rows, limit)[0]


def _packed(rows: list[str], limit: int) -> tuple[list[str], list[int]]:
    """Bölümler ve her satırın bittiği bölümün numarası."""
    found: list[str] = []
    places = []
    for row in rows:
        for piece in _pieces(row, limit):
            if found and len(found[-1]) + len(piece) < limit:
                found[-1] += "\n" + piece
            else:
                found.append(piece)
        places.append(len(found))
    return found, places


def _pieces(row: str, limit: int) -> Iterator[str]:
    while len(row) > limit:
        end = row.rfind(" ", limit // 2, limit) + 1 or limit
        yield row[:end].rstrip()
        row = row[end:]
    yield row


def find(rows: list[str], wanted: str, limit: int) -> str:
    """Aranan sözcüklerin geçtiği satırlar ile çevresi, sayfadaki sırasıyla. Hiç geçmiyorsa boş."""
    terms = search_terms(wanted)
    pieces = [piece for row in rows for piece in _pieces(row, min(limit - _GAP, _PIECE))]
    found = [mentions(piece, terms) for piece in pieces]
    spread = Counter(term for terms_here in found for term in terms_here)
    worth = {term: math.log(1 + len(pieces) / count) for term, count in spread.items()}  # seyrek olan değerli
    best = [index for index, terms_here in enumerate(found) if terms_here]
    best.sort(key=lambda index: -sum(worth[term] for term in found[index]))
    chosen: set[int] = set()
    # Kartta düğme, adın iki satır altında olabiliyor.
    around = [place + step for place in best for step in (1, 2, -1) if 0 <= place + step < len(pieces)]
    for index in [*best, *around]:
        cost = len(pieces[index]) + _GAP
        if index not in chosen and cost <= limit:
            chosen.add(index)
            limit -= cost
    lines = []
    for before, index in pairwise([-1, *sorted(chosen)]):
        lines += (["[…]"] if index != before + 1 else []) + [pieces[index]]
    if chosen and max(chosen) < len(pieces) - 1:
        lines.append("[…]")
    return "\n".join(lines)


def changes(before: list[str], after: list[str], limit: int) -> str | None:
    """Yeni ve değişen satırlar, sonra kaybolanlar; fark anlatmaya değmeyecek kadar çoksa ``None``."""
    old, now, _ = _middle(before, after)
    kept_old, kept_now = _unmoved(old, now)
    new = [row for index, row in enumerate(now) if index not in kept_now]
    numbers = {number for row in new for number in _numbers_in(row)}
    lost = [
        row
        for index, row in enumerate(old)
        # Satırındaki öğe duruyorsa yalnızca hâli değişmiştir; yeni satırı zaten yazılıyor.
        if index not in kept_old and row not in new and numbers.isdisjoint(_numbers_in(row)[:1])
    ]
    if 2 * (len(new) + len(lost)) > max(len(before), len(after)):
        return None
    lines = list(dict.fromkeys(new))
    if lost:
        shown = "; ".join(_cut(row, _BESIDE) for row in lost[:_FEW_LOST])
        rest = len(lost) - _FEW_LOST
        lines.append(
            t("Kaybolanlar: {shown}", shown=shown)
            + (t(" ve {rest} satır daha", rest=rest) if rest > 0 else "")
        )
    text = "\n".join(lines)
    return text if len(text) <= limit else None


def busiest_section(before: list[str], after: list[str], limit: int) -> int:
    """``sections``taki hangi bölümde en çok yeni satır var? Sayfanın çoğu yeniyse ilk bölüm.

    "Daha fazla göster" yenileri sona ekler; hep ilk bölüm gösterilseydi hiçbir şey olmamış sanılırdı.
    """
    old, now, start = _middle(before, after)
    _, kept = _unmoved(old, now)
    new = [start + index for index in range(len(now)) if index not in kept]
    if not new or 2 * len(new) > len(after):
        return 1
    places = _packed(after, limit)[1]
    return Counter(places[index] for index in new).most_common(1)[0][0]


def _middle(before: list[str], after: list[str]) -> tuple[list[str], list[str], int]:
    """Baştaki ve sondaki aynı satırlar atılınca kalanlar ve kalanın başladığı yer."""
    start = next((i for i, (was, now) in enumerate(zip(before, after, strict=False)) if was != now), None)
    if start is None:
        start = min(len(before), len(after))
    most = min(len(before), len(after)) - start
    same_end = next((i for i in range(most) if before[-1 - i] != after[-1 - i]), most)
    return before[start : len(before) - same_end], after[start : len(after) - same_end], start


def _numbers_in(row: str) -> list[str]:
    return [link or other for link, other in _NUMBERED.findall(row)]


def _unmoved(old: list[str], now: list[str]) -> tuple[set[int], set[int]]:
    """İki listede de aynı sırada duran satırların yerleri: en uzun artan altdizi.

    Yalnızca hangi satırların bulunduğuna bakılsaydı fiyata göre sıralanan liste "değişmedi" görünürdü.
    """
    places: defaultdict[str, deque[int]] = defaultdict(deque)
    for index, row in enumerate(old):
        places[row].append(index)
    pairs = [(places[row].popleft(), index) for index, row in enumerate(now) if places.get(row)]
    ends: list[int] = []  # her uzunluktaki en iyi altdizinin son yeri
    chain: list[int] = []  # ve o sonun ``pairs`` içindeki sırası
    previous: list[int] = []
    for index, (place, _) in enumerate(pairs):
        spot = bisect_left(ends, place)
        previous.append(chain[spot - 1] if spot else -1)
        ends[spot : spot + 1] = [place]
        chain[spot : spot + 1] = [index]
    kept = []
    at = chain[-1] if chain else -1
    while at >= 0:
        kept.append(pairs[at])
        at = previous[at]
    return {place for place, _ in kept}, {index for _, index in kept}


# --- ağacı okuma ------------------------------------------------------------------------------


@dataclass(slots=True)
class _Node:
    role: str
    name: str = ""  # "text" düğümünde yazının kendisi
    marks: dict[str, str] = field(default_factory=dict)
    props: dict[str, str] = field(default_factory=dict)  # url, baseURI, placeholder
    children: list[_Node] = field(default_factory=list)
    # Kendisi ve altındakiler için toplamlar:
    size: int = 0  # yazının uzunluğu
    loose: int = 0  # bağlantıların dışında kalan yazının uzunluğu
    links: int = 0
    controls: int = 0  # bağlantı olmayan numaralı öğeler
    is_rich: bool = False
    has_list: bool = False

    @property
    def ref(self) -> str:
        return self.marks.get("ref", "")

    @property
    def is_item(self) -> bool:
        """Numarası olmayana basılamaz: ekranda yer kaplamıyor ya da fareyi almıyor."""
        return self.role in _ROLES and "ref" in self.marks


def _nodes(tree: Iterable[Any]) -> _Node:
    root = _Node("root")
    waiting = [(item, root, 0) for item in tree][::-1]
    pairs: list[tuple[_Node, _Node]] = []
    while waiting:
        item, parent, depth = waiting.pop()
        item = {"role": "text", "text": item} if isinstance(item, str) else item
        marks = {name: str(item[name]) for name in _MARKS if item.get(name)}
        props = {name: str(item[name]) for name in _PROPS if name in item}
        is_text = item["role"] == "text"
        node = _Node(item["role"], item.get("text" if is_text else "name", ""), marks, props)
        parent.children.append(node)
        pairs.append((node, parent))
        inner = [] if is_text else item.get("children") or ([item["text"]] if item.get("text") else [])
        within = node if depth < _DEEPEST else parent
        waiting += [(child, within, depth + 1) for child in reversed(inner)]
    for node, parent in reversed(pairs):
        _measure(node, parent)
    return root


def _measure(node: _Node, parent: _Node) -> None:
    """Altındakilerin toplamı bitmiş düğümü üstündekine ekler."""
    own = len(node.name) if _WORD.search(node.name) else 0
    node.size = max(node.size, own)
    if node.role == "link":
        node.loose = 0
    elif not node.children:
        node.loose = own
    if node.is_item:
        node.links += node.role == "link"
        node.controls += node.role != "link"
    node.is_rich |= node.role in _RICH
    node.has_list |= node.role == "list"
    parent.size += node.size
    parent.loose += node.loose
    parent.links += node.links
    parent.controls += node.controls
    parent.is_rich |= node.is_rich
    parent.has_list |= node.has_list


# --- satırlara çevirme ------------------------------------------------------------------------


@dataclass(slots=True)
class _Content:
    """Bir öğenin içindekiler."""

    texts: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    options: list[_Node] = field(default_factory=list)
    toggles: list[_Node] = field(default_factory=list)  # çizimi başka öğeyle yapılmış gizli onay kutusu
    items: list[_Node] = field(default_factory=list)

    def add(self, node: _Node) -> None:
        for child in node.children:
            if child.role == "option":
                self.options.append(child)
            if child.is_item:
                self.items.append(child)
            elif child.role == "img":
                self.images.append(_clean(child.name))
            elif child.role in _TOGGLES:
                self.toggles.append(child)
            elif child.role != "option" and _ROLES.get(child.role) not in _FILLED:
                if child.name and not (child.children and _covers(_plain(child), child.name)):
                    self.texts.append(_clean(child.name))
                self.add(child)


class _Reader:
    def __init__(self, address: str) -> None:
        self.lines: list[Line] = []
        self._base = address
        self._parts: list[str | Item] = []  # yazılmakta olan satır
        self._prefix = ""  # maddenin ilk satırına konacak işaret
        self._is_flat = False  # her şey aynı satıra: paragraf, tablo hücresi, kısa madde
        self._is_raised = False
        self._labels: list[tuple[str, str]] = []  # bölüm adı ya da resim: karşılaştırılan ve yazılan
        self._inside = ""  # içi yazılmakta olan yazı alanı
        self._nameless: set[str] = set()  # adı resminden ya da adresinden türetilen bağlantılar

    def finish(self) -> None:
        self._break()
        self._write_labels()

    def read(self, node: _Node) -> None:
        role = node.role
        is_short_hidden = "ariaHidden" in node.marks and node.size <= _LONG_TARGET
        if role == "text":
            self._say(node.name)
        elif role in _ROLES:
            if node.ref:
                self._item(node, _ROLES[role])
            else:
                self._unusable(node)
        elif is_short_hidden and not (node.links or node.controls or "cursor" in node.marks):
            return  # süs; anlamı varsa ekran okuyucu için ayrıca yazılmıştır
        elif role == "iframe":
            outer, self._base = self._base, node.props.get("baseURI") or self._base
            self._section(node)
            self._base = outer
        elif "cursor" in node.marks and role in _LISTS:  # el işareti maddelere de geçer ama onlarda yazmaz
            del node.marks["cursor"]
            for child in node.children:
                child.marks["cursor"] = "pointer"
            self.read(node)
        elif "cursor" in node.marks and not (node.links or node.controls) and node.size <= _BIG_TARGET:
            self._item(node, Role.OTHER)
        elif role == "img":
            self._image(_cut(_clean(node.name), _LONG_NAME))
        elif role == "deletion" and not (node.links or node.controls):
            if text := _clean(_plain(node) or node.name):
                self._say(f"~~{text}~~")  # indirimli üründe eski fiyat
        elif role in _INLINE:
            self._read_inline(node)
        elif role == "heading":
            self._break()
            self._read_flat(node)
            self._break(_heading_prefix(node))
        elif role == "term":
            self._break()
            self._read_flat(node)
            if self._parts and not _line_text(self._parts).endswith(":"):
                self._say(":")
        elif role == "listitem":
            self._list_item(node)
        elif role == "row":
            self._row(node)
        elif role in ("paragraph", "caption"):
            self._break()
            self._read_flat(node)
            self._break()
        elif role == "definition" and _fits_line(node):  # teriminin satırında sürer
            self._read_flat(node)
            self._break()
        elif role == "list" and _is_menu(node):
            self._section(node, is_flat=True)
        elif role == "group" and (summary := _summary_of(node)):
            self._item(summary, Role.BUTTON, expanded=len(node.children) > 1)
            for child in node.children[1:]:
                self.read(child)
            self._break()
        else:
            self._section(node)

    # --- satır ----------------------------------------------------------------------------------

    def _say(self, text: str) -> None:
        text = _clean(text)
        if not text or _SEPARATOR.fullmatch(text):
            return
        if self._parts and isinstance(last := self._parts[-1], str):
            is_close = _CLOSES.match(text) or last.endswith(_OPENS)
            self._parts[-1] = last + ("" if is_close else " ") + text
        else:
            self._parts.append(text)

    def _break(self, prefix: str = "") -> None:
        if self._is_flat:
            return
        parts, self._parts = self._parts, []
        if parts and all(isinstance(part, Item) for part in parts):
            for start in range(0, len(parts), _LINKS_IN_LINE):  # uzun menü
                self._write(parts[start : start + _LINKS_IN_LINE], prefix)
        elif parts:
            self._write(parts, prefix)

    def _write(self, parts: list[str | Item], prefix: str = "", joint: str = " ") -> None:
        parts = [_defused(part) if isinstance(part, str) else part for part in parts]
        parts = _without_labels(parts)
        if self.lines and not prefix.startswith("#"):
            parts = self._without_repeats(parts, self.lines[-1])
        said = _line_text(parts)
        if not any(isinstance(part, Item) for part in parts) and not _WORD.search(said):
            return
        self._write_labels(said)
        self.lines.append(Line(tuple(parts), prefix or self._prefix, joint, self._inside))
        self._prefix = ""

    def _without_repeats(self, parts: list[str | Item], last: Line) -> list[str | Item]:
        """Alanın etiketi kendi satırında, alanın üstünde ya da altında duruyor olabilir."""
        if not parts or last.prefix.startswith("#"):
            return parts
        if len(last.parts) == 1 and _is_label(last.parts[0], parts[0]):
            self.lines.pop()
            self._prefix = self._prefix or last.prefix
        elif _is_label(parts[0], last.parts[-1]):
            return parts[1:]
        return parts

    def _write_labels(self, said: str = "") -> None:
        """Bekleyen bölüm adları ve resimler; yanındaki satır aynı şeyi söylüyorsa yazılmaz."""
        labels, self._labels = self._labels, []
        for name, shown in labels:
            last = _line_text(self.lines[-1].parts) if self.lines else ""
            if not _covers(said, name) and _words(last) != _words(name):
                self.lines.append(Line((_defused(shown),), inside=self._inside))

    # --- bölümler -------------------------------------------------------------------------------

    def _children(self, node: _Node) -> None:
        flows = any(child.role == "text" for child in node.children)
        for child in node.children:
            # Cümlenin ortasındaki <span> da ayrı düğüm olarak gelir.
            if _is_plain(child) and (flows or not child.size) and child.size <= _BESIDE:
                self._children(child)
            else:
                self.read(child)

    def _read_inline(self, node: _Node) -> None:
        text = _clean(node.name or _plain(node))
        last = self._parts[-1] if self._parts else None
        if node.role in ("superscript", "subscript") and not node.links and isinstance(last, str):
            is_power = node.role == "superscript" and text.isdigit() and last[-1].isalnum()
            self._parts[-1] = f"{last}{'^' if is_power else ''}{text}"  # 10^5; "105" değil
            return
        was_raised, self._is_raised = self._is_raised, node.role == "superscript"
        self._read_flat(node)
        self._is_raised = was_raised

    def _name_and_children(self, node: _Node) -> None:
        if node.name and not (node.children and _covers(_plain(node), node.name)):
            self._say(node.name)
        self._children(node)

    def _read_flat(self, node: _Node) -> None:
        was_flat, self._is_flat = self._is_flat, True
        self._name_and_children(node)
        self._is_flat = was_flat

    def _section(self, node: _Node, is_flat: bool = False) -> None:
        self._break()
        if self._is_flat or not node.children or node.role in _CELLS:
            self._name_and_children(node)
            self._break()
            return
        name = "" if node.role in _QUIET else _clean(node.name)
        if name:
            self._labels.append((name, name))
        was_flat, self._is_flat = self._is_flat, is_flat
        self._children(node)
        self._is_flat = was_flat
        self._break()
        if name:
            self._write_labels()

    def _list_item(self, node: _Node) -> None:
        self._break()
        if self._is_flat:
            if self._parts and isinstance(last := self._parts[-1], str) and last[-1].isalnum():
                self._say(";")
            self._children(node)
            return
        self._prefix = "- "
        if _fits_line(node):
            self._read_flat(node)
        else:
            self._children(node)
        self._break()
        self._prefix = ""

    def _row(self, node: _Node) -> None:
        self._break()
        filled = sum(1 for cell in node.children if cell.size or cell.links or cell.controls)
        # Eski sitelerde bütün sayfa tek bir tablonun içindedir.
        is_layout = filled < 2 or node.is_rich or node.size > 2 * _ONE_LINE or node.controls > 40
        if is_layout or self._is_flat:
            self._name_and_children(node)
            self._break()
            return
        parts: list[str | Item] = []
        self._is_flat = True
        for cell in node.children:
            self.read(cell)
            parts += _spaced(self._parts) or [""]
            self._parts = []
        self._is_flat = False
        while parts and parts[-1] == "":
            parts.pop()
        self._write(parts, joint=" | ")

    def _image(self, name: str) -> None:
        if self._is_flat or self._parts:
            self._say(name)
        elif name:
            self._labels.append((name, t("(resim: {name})", name=name)))

    # --- öğeler ---------------------------------------------------------------------------------

    def _item(self, node: _Node, role: Role, expanded: bool | None = None) -> None:
        content = _Content()
        content.add(node)
        name = _clean(node.name)
        inner = content.items if role is not Role.EDIT else []
        if role is Role.LINK:
            if inner and not (name or content.texts):
                name = _clean(inner[0].name)
            inner = [item for item in inner if _clean(item.name) != name]
        elif any(not name or _clean(item.name) == name for item in inner):
            self._children(node)  # basılacak olan içindeki
            return
        url = _absolute(self._base, node.props["url"]) if "url" in node.props else ""
        if role is Role.LINK and self._is_citation(name or " ".join(content.texts), url):
            return
        state = node
        if role is Role.OTHER and content.toggles:
            state = content.toggles[0]
            role, name = _ROLES[state.role], name or _clean(state.name)
        value, rest = "", ""
        if role in _FILLED:
            value = _value(node, content, role)
            if (hint := _clean(node.props.get("placeholder", ""))) and not value:
                rest = t("(örnek: {hint})", hint=_cut(hint, _LONG_TARGET))
        elif role not in _LABELLED or len(name) <= _LONG_NAME:  # uzun onay yazısının tamamı etiketinde durur
            name, rest = _naming(name, content.texts)
        is_nameless = not name
        name = name or " ".join(filter(None, content.images))
        if role is Role.LINK:
            name = name or _name_of_address(url)
        elif role is Role.OTHER and not name:
            return  # adsız simge ya da kaplama
        item = Item(
            ref=node.ref,
            role=role,
            name=_cut(name, _LONG_NAME),
            rest=rest,
            value=value,
            url=url,
            options=tuple(_clean(option.name) for option in content.options if not option.ref),
            enabled="disabled" not in state.marks,
            checked=_checked(state),
            selected="selected" in state.marks,
            required="required" in state.marks,
            invalid="invalid" in state.marks,
            expanded=True if "expanded" in state.marks else expanded,
            holds=role is Role.EDIT and any(inside.role != "link" for inside in content.items),
        )
        # Kart gibi içinde bölümleri olan bağlantı menüdeki bağlantıların yanına yazılmaz.
        is_card = any(child.role in ("heading", "paragraph", "generic") for child in node.children)
        stands_alone = role is not Role.LINK or is_card
        if stands_alone:
            self._break()
        self._place(item, is_nameless)
        self._say(rest)
        if stands_alone:
            heading = next((n for n in (node, *node.children) if n.role == "heading"), None)
            self._break(_heading_prefix(heading) if heading else "- " if node.role == "listitem" else "")
        for nested in inner:
            self.read(nested)
        # Kısaltılan uzun yazı ve içindeki onay kutuları, düğmeler (yapılacaklar listesi) ayrıca yazılır.
        if role is Role.EDIT and (len(value) > _LONG_VALUE or item.holds):
            outer, self._inside = self._inside, node.ref
            self._children(node)
            self._break()
            self._inside = outer

    def _place(self, item: Item, is_nameless: bool) -> None:
        """Ürünün resmi ile adı çoğu sitede aynı yere giden iki ayrı bağlantıdır; adı olan kalır."""
        last = self._parts[-1] if self._parts else None
        if item.url and isinstance(last, Item) and last.url == item.url:
            if is_nameless or last.name == item.name:
                return
            if last.ref in self._nameless:
                self._parts.pop()
        if is_nameless:
            self._nameless.add(item.ref)
        self._parts.append(item)

    def _is_citation(self, name: str, url: str) -> bool:
        """Kaynakça numarası ve başlığın yanındaki "#": sayfanın içine gider, okuyana bir şey katmaz."""
        page, _, place = url.partition("#")
        if not place or page != self._base.partition("#")[0]:
            return False
        return bool(_CITATION.fullmatch(name) or (self._is_raised and _RAISED_CITATION.fullmatch(name)))

    def _unusable(self, node: _Node) -> None:
        if node.role == "link":
            self._name_and_children(node)
        elif node.role == "button" and (name := _clean(node.name)):
            self._break()
            self._say(t('{BUTTON} "{name}" (şu anda basılamaz)', BUTTON=t(Role.BUTTON), name=name))
            self._break()


def _is_plain(node: _Node) -> bool:
    is_generic = (
        node.role == "generic" and not node.name and not {"cursor", "aria-hidden"} & node.marks.keys()
    )
    return is_generic and all(child.role == "text" for child in node.children)


def _fits_line(node: _Node) -> bool:
    return node.size <= _ONE_LINE and node.controls <= 4 and not (node.is_rich or node.has_list)


def _is_menu(node: _Node) -> bool:
    """Kısa bağlantılardan oluşan liste: menü, sayfa numaraları, sayfa yolu."""
    if node.links < 2 or node.controls or node.is_rich:
        return False
    return node.loose <= _LONG_TARGET and node.size <= 30 * node.links


def _summary_of(node: _Node) -> _Node | None:
    """``<details>`` ağaçta adsız bir gruptur, başlığı ilk çocuğudur; tıklanabildiği yazmaz."""
    first = node.children[0] if node.children and not node.name else None
    if first is None or not first.ref or first.links or first.controls:
        return None
    is_closed_heading = first.role == "heading" and len(node.children) == 1
    return first if (first.role == "generic" and first.name) or is_closed_heading else None


def _checked(node: _Node) -> bool | None:
    state = node.marks.get("checked", node.marks.get("pressed"))
    if state is None:
        return False if node.role in _TOGGLES else None
    return None if state == "mixed" else True


def _heading_prefix(node: _Node) -> str:
    return {"1": "# ", "2": "## "}.get(node.marks.get("level", ""), "### ")


def _value(node: _Node, content: _Content, role: Role) -> str:
    if role is Role.EDIT:
        return _clean(_plain(node))
    chosen = [_clean(option.name) for option in content.options if "selected" in option.marks]
    return ", ".join(chosen) if content.options else " ".join(content.texts)


def _naming(name: str, texts: list[str]) -> tuple[str, str]:
    """Öğenin adı ve adında geçmeyen alt yazıları. Uzun ad kısaltılırken kalanı kaybolmaz."""
    if name and len(name) <= _LONG_NAME:
        if _squeezed(name) == _squeezed("".join(texts)):
            return name, ""
        return name, " ".join(text for text in texts if not _covers(name, text) and not _ICON.fullmatch(text))
    if len(name) > 2 * sum(map(len, texts)):
        texts = [name]
    short = ""
    for index, text in enumerate(texts):
        if len(short) + len(text) >= _LONG_NAME:
            rest = " ".join(texts[index:])
            if short:
                return short, rest
            short = _cut(rest, _LONG_NAME)
            return short, rest[len(short) - 1 :].strip()
        short = f"{short} {text}".strip()
    return short, ""


def _name_of_address(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme == "javascript":
        return ""
    place = parts.path.rstrip("/").rpartition("/")[2]
    return _cut(_clean(unquote(parts.fragment or place or parts.netloc)), _LONG_TARGET)


def _absolute(base: str, url: str) -> str:
    try:
        return urljoin(base, url)
    except ValueError:
        return url


def _plain(node: _Node) -> str:
    """Altındaki bütün yazı; alanların değeri değil, içlerinde parola olabilir."""
    texts = []
    for child in node.children:
        if _ROLES.get(child.role) in _FILLED:
            continue
        inner = _plain(child) if child.children else ""
        texts.append(inner or child.name)
    return " ".join(texts)


def _spaced(parts: list[str | Item]) -> list[str | Item]:
    """Hücrenin içindeki parçalar arasına, ``write`` " | " koymasın diye boşluk yazar."""
    spaced = parts[:1]
    for before, part in pairwise(parts):
        if isinstance(part, str):
            spaced.append(part if _CLOSES.match(part) else f" {part}")
        elif isinstance(before, str):
            spaced[-1] = f"{spaced[-1]} " if not before.endswith(_OPENS) else before
            spaced.append(part)
        else:
            spaced += [" ", part]
    return spaced


def _without_labels(parts: list[str | Item]) -> list[str | Item]:
    kept = []
    for index, part in enumerate(parts):
        near = parts[max(0, index - 1) : index] + parts[index + 1 : index + 2]
        if not any(_is_label(part, other) for other in near):
            kept.append(part)
    return kept


def _is_label(part: str | Item, field_item: str | Item) -> bool:
    """Alanın adını yineleyen yazı; tıklanabilir etiket de olabilir."""
    if not isinstance(field_item, Item) or field_item.role not in _LABELLED:
        return False
    if isinstance(part, Item) and part.role is not Role.OTHER:
        return False
    name = _words(part if isinstance(part, str) else part.name)
    return bool(name) and name == _words(field_item.name)


def _line_text(parts: Iterable[str | Item]) -> str:
    return " ".join(part if isinstance(part, str) else part.name for part in parts)


def _clean(text: str) -> str:
    return " ".join(_HIDDEN.sub("", text).split())


def _squeezed(text: str) -> str:
    return "".join(text.split())


def _words(text: str) -> str:
    return " ".join(_WORDS.findall(text.casefold()))


def _covers(whole: str, part: str) -> bool:
    return f" {_words(part)} " in f" {_words(whole)} "
