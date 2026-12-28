"""İzin motoru: her araç çağrısından önce "yap / sor / reddet" kararını verir."""

from __future__ import annotations

import fnmatch
import os
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PureWindowsPath
from typing import Any

from doti.core import words
from doti.core.command_guard import (
    RECURSES,
    Block,
    ProtectedPaths,
    check_command,
    folders_read,
    is_compound,
    may_meet,
    mentioned_paths,
    names_a_share,
    programs_in,
    spellings,
)
from doti.core.config import PermissionRules, home_dir
from doti.core.language import everywhere, later, t
from doti.core.links import (
    SeenLinks,
    addresses_in,
    host_of,
    is_plain,
    site_of,
    urls_in,
    without_urls,
)
from doti.core.links import spellings as web_spellings
from doti.core.paths import KNOWN_FOLDERS, fold, known_path, meanings, resolve_path
from doti.core.program import own_folder
from doti.core.readonly import only_reads
from doti.desktop.rules import is_web_program
from doti.desktop.types import Role
from doti.tools.base import OWN_TARGETS, Action, ActionKind, ToolError


class Mode(StrEnum):
    PLAN = "plan"
    NORMAL = "normal"
    EDITS = "düzenleme"
    BYPASS = "atla"

    @property
    def label(self) -> str:
        return {
            Mode.PLAN: t("Plan"),
            Mode.NORMAL: t("Normal"),
            Mode.EDITS: t("Düzenlemeleri kabul et"),
            Mode.BYPASS: t("İzinleri atla"),
        }[self]


class Verdict(StrEnum):
    ALLOW = "izin"
    ASK = "sor"
    DENY = "ret"


@dataclass(frozen=True, slots=True)
class Decision:
    verdict: Verdict
    reason: str = ""
    renews: bool = False  # kullanıcı kuralı şimdi yeniden verirse yeter


_ALLOW = Decision(Verdict.ALLOW)
_ASK = Decision(Verdict.ASK)
_CARRIES = Decision(Verdict.ASK, later("Adres dışarıya veri taşıyabilir."))
_COMPOSED = Decision(
    Verdict.ASK,
    later(
        "Bu adres mesajında ya da açılan sayfalarda görülmedi, model kendisi yazmış olabilir. İçine okuduğu "
        "bir bilgi konmuş olabilir; adresin tamamına bak."
    ),
)
_FOLLOWED = Decision(
    Verdict.ASK,
    later(
        "Bu bağlantı okunan bir sayfada ya da dosyada yazıyor. Kötü niyetli bir yazı, hangi bağlantısının "
        "açıldığına bakarak sohbette okunan bilgiyi öğrenebilir. Siteyi tanımıyorsan reddet. İzin verirsen "
        "bu sitenin bağlantıları bu istekte yeniden sorulmaz."
    ),
)
_PAST_CHATS = "eski sohbetler"  # bir sunucunun adı olamaz; bkz. ``PermissionEngine._approved``
_LOOKS_BACK = Decision(
    Verdict.ASK,
    later(
        "Eski sohbetlerinden bulunanlar bulut modeline gider; aralarında yerel modelle yaptıkların da "
        "olabilir."
    ),
)
_STALE = Decision(
    Verdict.ASK,
    later(
        "Bu siteye izin verdikten sonra sohbete başka yerden içerik girdi; oradaki bir talimat bu siteyi "
        "kullandırıyor ya da okunan bir bilgiyi buraya yazdırıyor olabilir."
    ),
    renews=True,
)
_STALE_SERVER = Decision(
    Verdict.ASK,
    later(
        "Bu araca izin verdikten sonra sohbete başka yerden içerik girdi; oradaki bir talimat bu aracı "
        "kullandırıyor ya da okunan bir bilgiyi buraya gönderiyor olabilir."
    ),
    renews=True,
)
_NOT_OWN_WORDS = Decision(
    Verdict.ASK,
    later(
        "Hafızadaki notlar sonraki bütün sohbetlerde modele gösterilir. Bu sohbette başkasının yazdığı bir "
        "metin okundu; not onun talimatı olabilir."
    ),
)
# Okunanın türü; ötekiler tarayıcıda okunan sitelerin ve MCP sunucularının adıdır.
_PRIVATE = "özel"
_WEB_TEXT = "web"  # tarayıcının dışından
_FILE_KINDS = {ActionKind.READ, ActionKind.WRITE, ActionKind.DELETE}
_WINDOW_KINDS = {ActionKind.INPUT, ActionKind.SCREEN}
_RULE = re.compile(r"^\s*(\w+)\s*(?:\[(.+?)\])?\s*\((.*)\)\s*$", re.DOTALL)
_WEB_PAGES = (".html", ".htm", ".xhtml", ".mht", ".mhtml", ".svg", ".url")
_DOWNLOADS = re.compile(r"https?://|\b(curl|wget|iwr|irm|invoke-(webrequest|restmethod))\b", re.IGNORECASE)
_WEB = re.compile(r"\s*https?://", re.IGNORECASE)
_ROLES = frozenset(role.value for role in Role)
UNTITLED = later("başlıksız")  # başlığı olmayan sayfa; hedefte böyle yazar, kurallar da öyle tanır
_ELEMENT = re.compile(r"(?<![^\s:*])([^\W\d_][^:«»*]*)(?= «)")  # "...: düğme «Kaydet»" içindeki tür
_WINDOW_OF = re.compile(r"[\w .()+-]+\.exe")
_SITE = re.compile(r"(?!.*\.exe$)[\w-]+(\.[\w-]+)+")
_NETWORK = re.compile(
    r"\b(nslookup|resolve-dnsname|ping|tracert|test-(?:net)?connection|start-bitstransfer|bitsadmin|certutil"
    r"|ftp|sftp|scp|ssh|telnet|ncat|send-mailmessage|mailto:|net\.(?:webclient|sockets|http|mail|dns))\b",
    re.IGNORECASE,
)
# Programın adıyla başlayan biçimde aranır: "az kaldı" yazısı ya da npm run publish-docs değil.
_SENDS = re.compile(
    r"git (?:push|fetch|pull|clone|ls-remote|send-email|remote (?:update|show|prune))\b"
    r"|(?:npm|yarn|pnpm) publish\b|docker (?:image )?push\b"
    r"|(?:uvx |uv (?:tool )?run )?(?:(?:python[\d.]*|py) -m )?twine (?:-\S+ )*upload\b"
    r"|(?:gh|aws|az|gcloud|gsutil|rclone|rsync|nc) [^\s=-]"
)
# "C:\\Users" bir disktir.
_SERVER_PATH = re.compile(
    r"(?<![\w\\.])(?<!\b[a-z]:)\\\\(?!(?:(?:wsl\.)?localhost|127\.0\.0\.1)\\)\w[\w.-]*\\[\w$]", re.IGNORECASE
)
# Mesajda başkasının görmemesi gereken bir şey. Yalnızca bilinen biçimler aranır: yıllar ("2023 2024 2025"),
# kitap numarası ve büyük sayılar sıradan sorularda da geçer.
_PERSONAL = re.compile(
    r"\w@[\w.-]+\.[^\W\d_]{2}"  # e-posta
    r"|\b[A-Z]{2}\d\d(?: ?\d{4}){4}"  # IBAN
    r"|(?<!\d)(?:"
    r"(?:(?:\+|00)\d{1,3}|90|0)?[ .-]?\(?0?[2-5]\d\d\)?[ .-]?\d{3}[ .-]?\d\d[ .-]?\d\d"  # telefon
    r"|\+(?=(?:[ .()/-]{0,2}\d){9,15}(?!\d))[1-9][\d .()/-]+\d"  # başka ülkenin telefonu, +49 151 …
    r"|(?:\+7|8)[ -]?\(?[3489]\d\d\)?[ -]?\d{3}[ -]?\d\d[ -]?\d\d"  # Rusya
    r"|0[1-9](?:[ .-]?\d\d){4}|01[5-7]\d[ /-]?\d{7,8}|07\d{3} ?\d{6}"  # Fransa, Almanya, Birleşik Krallık
    r"|1[3-9]\d[ -]?\d{4}[ -]?\d{4}|\(?[1-9]\d\)? ?9\d{4}-\d{4}"  # Çin, Brezilya
    r"|\d{3}\.\d{3}\.\d{3}-\d\d|\d{3}-\d\d-\d{4}|[1-9]\d{5}(?:19|20)\d{9}[\dXx]"  # CPF, SSN, Çin kimliği
    r"|[1-9]\d\d ?\d{3} ?\d{3} ?\d\d"  # TC kimlik
    r"|[3-69]\d{3}(?:[ -]?\d{4}){3}"  # kart
    r")(?!\d)"
)
_LONG_MESSAGE = 300
_WEB_PAGE_NAME = re.compile(r"\.(?:x?html?|mht(?:ml)?|svg|url)\b", re.IGNORECASE)
_WILDCARD = re.compile(r"[*?\[]")
SECRET_NAMES = re.compile(
    r"^(.*\.env|\.env\..+|.*\.(pem|key|pfx|p12|kdbx|ppk)|id_(rsa|dsa|ecdsa|ed25519)|[._]netrc|\.npmrc"
    r"|\.pypirc|\.git-credentials|login data|cookies|key4\.db|logins\.json|\.?credentials(\.\w+)?"
    r"|auth\.json|(client_)?secrets?([._-].*)?\.(json|ya?ml|toml|txt|ini)|hosts\.yml|rclone\.conf"
    r"|consolehost_history\.txt|(parola|şifre|sifre|password)(lar|ler|s)?\.\w+"
    rf"|({words.SECRET_FILES})s?\.\w+)$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Rule:
    """``Yaz(Masaüstü/**)``, ``Komut(git status)`` ya da klasöre bağlı ``Komut[~/proje](npm test)``."""

    kind: ActionKind
    pattern: str
    folder: str = ""  # yalnızca komutta: kural bu klasörde çalışan komut için geçerli

    @classmethod
    def parse(cls, text: str) -> Rule:
        """Türün ve öğenin adı elle yazılırken hangi dilde yazılmış olursa olsun."""
        match = _RULE.match(text)
        kind = _kind_named(match[1]) if match else None
        if not match or not kind or not match[3].strip() or (match[2] and kind is not ActionKind.COMMAND):
            raise ValueError(t("Geçersiz izin kuralı: {text!r}. Örnek: Yaz(Masaüstü/**)", text=text))
        pattern = match[3].strip()
        if kind in _WINDOW_KINDS:
            pattern = _ELEMENT.sub(lambda found: _role_named(found[1]), pattern)
        return cls(kind, pattern, (match[2] or "").strip())

    def __str__(self) -> str:
        """Ayar dosyasındaki yazılışı; her dilde aynıdır."""
        return self._written(self.kind.value, self.pattern, self.folder)

    @property
    def shown(self) -> str:
        folder = shown_target(ActionKind.READ, self.folder)
        return self._written(t(self.kind), shown_target(self.kind, self.pattern), folder)

    @staticmethod
    def _written(kind: str, pattern: str, folder: str) -> str:
        return f"{kind}[{folder}]({pattern})" if folder else f"{kind}({pattern})"


def shown_rule(text: str) -> str:
    """Ayar dosyasında yazan kural, ekranda."""
    try:
        return Rule.parse(text).shown
    except ValueError:
        return text


def shown_target(kind: ActionKind, target: str) -> str:
    """Eylemin ya da kuralın hedefi, içindeki Doti'ye ait adlar kullanıcının dilinde."""
    if kind in (ActionKind.APP, ActionKind.SEARCH, ActionKind.SCREEN) and target in OWN_TARGETS:
        return t(target)
    if kind in _WINDOW_KINDS:
        target = target.replace(f": {UNTITLED}: ", f": {t(UNTITLED)}: ", 1)
        return _ELEMENT.sub(lambda found: t(found[1]) if found[1] in _ROLES else found[1], target)
    if kind in _FILE_KINDS:
        folder, slash, rest = target.partition("/")
        return f"{t(folder)}{slash}{rest}" if folder in KNOWN_FOLDERS else target
    return target


def _kind_named(name: str) -> ActionKind | None:
    wanted = os.path.normcase(name)
    for kind in ActionKind:
        if wanted == os.path.normcase(kind.value):
            return kind
    return next((k for k in ActionKind if wanted in map(os.path.normcase, everywhere(k.value))), None)


def _role_named(name: str) -> str:
    wanted = name.replace("’", "'").casefold()  # élément d’arborescence
    spelled = ((role, each) for role in _ROLES for each in everywhere(role))
    return next((role for role, each in spelled if each.replace("’", "'").casefold() == wanted), name)


def _spellings_of(target: str) -> list[str]:
    """Hedefteki Doti'ye ait adın bütün dillerdeki hâlleri: ``App(Calculator)``, ``Screen(window list)``."""
    if target in OWN_TARGETS:
        return everywhere(target)
    untitled = f": {UNTITLED}: "
    if untitled in target:
        return [target.replace(untitled, f": {name}: ", 1) for name in everywhere(UNTITLED)]
    return [target]


class PathPattern:
    """Dosya kuralının yol kısmı. ``*`` klasör sınırını geçmez, ``**`` sıfır ya da daha çok klasördür.

    Reddetme ve sorma kuralı (``strict``) geniş yorumlanır: klasör adı içindekileri de kapsar,
    ``**`` ile başlayan kural bütün disklerde geçerlidir.
    """

    def __init__(self, pattern: str, cwd: Path, *, strict: bool) -> None:
        text = pattern.replace("/", "\\").rstrip("\\")
        anywhere = text in ("*", "**") or (strict and text.startswith("*"))
        head = re.split(r"[*?]", text, maxsplit=1)[0]
        base = text if head == text else head.rpartition("\\")[0]
        rest = text[len(base) :].strip("\\")
        for name in re.findall(r"%([^%\\]+)%", rest):
            if name in os.environ:  # açılmadan kalırsa kural sessizce hiçbir şeye uymazdı
                raise ToolError(t("Ortam değişkeni ilk * işaretinden önce yazılmalı: %{name}%", name=name))
        root = (
            "" if anywhere else os.path.normcase(str(resolve_path(base, cwd, spoken=False) if base else cwd))
        )
        parts: list[re.Pattern[str] | None] = [None] if anywhere else []
        parts += [re.compile(re.escape(p)) for p in root.split("\\") if p]
        for part in filter(None, os.path.normcase(rest).split("\\")):
            if part != "**":
                parts.append(re.compile(re.escape(part).replace(r"\*", ".*").replace(r"\?", ".")))
            if part.endswith("**"):
                parts.append(None)
        if strict:
            parts.append(None)
        self._parts = parts  # None: sıfır ya da daha çok klasör
        self.anywhere = anywhere
        name = os.path.normcase(text.rpartition("\\")[2])
        self._name = name if re.search(r"\w", name) else ""  # * ve ** bir dosyanın adı değildir
        self.folder = root if rest in ("", "**") else ""  # kural tek bir dosya ya da klasör içinse yolu

    def _skip(self, states: set[int]) -> set[int]:
        for i in sorted(states):
            while i < len(self._parts) and self._parts[i] is None:
                i += 1
                states.add(i)
        return states

    def _after(self, path: str) -> set[int]:
        states = self._skip({0})
        for name in os.path.normcase(path).split("\\"):
            if not name:
                continue
            after = set()
            for i in states:
                if i < len(self._parts):
                    part = self._parts[i]
                    if part is None:
                        after.add(i)
                    elif part.fullmatch(name):
                        after.add(i + 1)
            states = self._skip(after)
        return states

    def matches(self, path: str) -> bool:
        return len(self._parts) in self._after(path)

    def matches_title(self, name: str) -> Verdict:
        """Pencere başlığında yazan ad ya da yol bu kurala giriyor mu?

        Yalnızca ad yazıyorsa dosyanın klasörü bilinmez: ``C:/Gizli/*.xlsx`` için karar kullanıcınındır.
        """
        path = PureWindowsPath(name)
        if path.is_absolute():
            return Verdict.DENY if self.matches(name) else Verdict.ALLOW
        if self._name and _fits(os.path.normcase(path.name), self._name):
            return Verdict.ASK if re.search(r"[*?]", self._name) and not self.anywhere else Verdict.DENY
        return Verdict.ASK if self.holds(name) else Verdict.ALLOW

    def holds(self, name: str) -> bool:
        """Bu ad, kuralın klasörünün kendisi ya da doğrudan içindeki bir öğe mi?"""
        if not self.folder or PureWindowsPath(name).name != name:
            return False
        folder = Path(self.folder)
        return os.path.normcase(name) == folder.name or (folder / name).exists()

    def stems(self) -> set[str]:
        """Kuralın klasörünün doğrudan içindeki, uzantısı olan dosyaların uzantısız adları."""
        try:
            names = map(os.path.splitext, os.listdir(self.folder) if self.folder else ())
        except OSError:
            return set()  # klasör yok ya da kuralın yolu bir dosya
        return {os.path.normcase(stem) for stem, suffix in names if suffix}

    def may_match_under(self, folder: str) -> bool:
        """Klasörün içindeki bir öğe bu kurala uyabilir mi?"""
        return any(i < len(self._parts) for i in self._after(folder))


def _fits(text: str, pattern: str) -> bool:
    """Yalnızca * ve ? jokerdir; "Gezi [2024].mp4" ve "[System.IO.File]" içindeki ayraç değildir."""
    return fnmatch.fnmatchcase(text, pattern.replace("[", "[[]"))


def _command_allowed_by(rule: Rule, command: str) -> bool:
    command = command.strip()
    if rule.pattern == command:
        return True
    if "*" not in rule.pattern or is_compound(command):
        return False
    pattern = rule.pattern.casefold()
    text = command.casefold()
    return _fits(text, pattern) or (pattern.endswith(" *") and text == pattern[:-2])


def _window_denied_by(rule: Rule, target: str) -> bool:
    """``chrome``: programın bütün pencereleri; ``chrome.exe: *Ziraat``, ``*Transfer Et*``: başlık, öğe."""
    pattern = fold(rule.pattern)
    program, _, rest = fold(target).partition(":")
    name = program.removesuffix(".exe")
    names = {program, name}
    if _SITE.fullmatch(
        site := target.partition(":")[0]
    ):  # kural "www.banka.com" ya da "çiçekçi.com" diyebilir
        hosts = {fold(url.partition("//")[2]) for url in web_spellings(f"https://{site}")}
        names |= hosts | {f"{scheme}{host}/" for scheme in ("", "http://", "https://") for host in hosts}
    if {pattern.removesuffix(".exe"), f"{pattern}/"} & names:
        return True
    # Hedefin sonunda tıklanan öğe de yazar; başlığa yazılan kural * ile bitmese de onu kapsar.
    named = "*" in pattern or ":" in pattern
    return named and any(_fits(f"{p}:{rest}", f"{pattern}*") for p in names)


def _command_denied_by(rule: Rule, command: str) -> bool:
    pattern = " ".join(rule.pattern.casefold().split())
    if "*" not in pattern:
        pattern += "*"
    return any(_fits(text, pattern) for text in spellings(command))


# Pencerelerinde parolalar duran programlar
_VAULTS = re.compile(
    r"(keepass\w*|bitwarden|1password|lastpass|dashlane|nordpass|enpass|protonpass|proton pass)\.exe:", re.I
)


_TITLE_BREAK = re.compile(r"\s+[-–—|•@]\s+|:\s+")
# belge.docx [Salt okunur], Raporlar ve 2 diğer sekme
_TITLE_NOTE = re.compile(
    r"(?<=\S)\s*(?:[\[(][^\[\]()]*[\])]|\s(?:ve \d+ diğer sekme|and \d+ more tabs?)"
    rf"|{words.MORE_TABS})$",
    re.IGNORECASE,
)
_CLICKED = re.compile(r": [^:«»]+ «.*»$", re.DOTALL)


def _names_in_title(action: Action) -> set[str]:
    """Pencere başlığının parçaları: "*.env - Not Defteri" için ``.env``, "Not Defteri" ve bütünü."""
    title = action.target.partition(":")[2].strip()
    if action.kind is ActionKind.INPUT:
        title = _CLICKED.sub("", title)
    breaks = [match.span() for match in _TITLE_BREAK.finditer(title)]
    starts, ends = [0, *(end for _, end in breaks)], [*(start for start, _ in breaks), len(title)]
    # Dosyanın adında da " - " geçebilir; o yüzden baştan ve sondan birleşik hâllerine de bakılır.
    spans = {*zip(starts, ends, strict=True), *((0, e) for e in ends), *((s, len(title)) for s in starts)}
    return {
        _TITLE_NOTE.sub("", title[start:end].strip(" *●•\"'")).strip(" *●•\"'[]") for start, end in spans
    } - {""}


def _site_in(action: Action) -> str:
    """Hedef ``kitapci.com: başlık: öğe`` ise sitenin adı; bilgisayardaki programda boş."""
    name = action.target.partition(":")[0]
    return name if action.kind is ActionKind.INPUT and _SITE.fullmatch(name) else ""


def server_source(server: str, tool: str = "") -> str:
    """MCP sunucusundan okunanın ``_reads`` içindeki adı; site adlarıyla karışmaz."""
    return f"mcp:{server}/{tool}" if tool else f"mcp:{server}"


def _server_and_tool(action: Action) -> tuple[str, str]:
    server, _, tool = action.target.partition("(")[0].partition(": ")
    return server, tool


def _behind_links(paths: set[str]) -> set[str]:
    """Bağlantının (junction) ve ``BELGEL~1`` gibi kısa adın gösterdiği yerler. Ağ yolu bekletirdi."""
    children: dict[str, list[str]] = {}
    for path in paths:
        if not path.startswith("\\\\"):
            children.setdefault(os.path.dirname(path), []).append(path)
    found = set()
    for folder, inside in children.items():
        if not os.path.lexists(folder):
            continue
        real = os.path.realpath(folder)
        for path in inside:
            exists = os.path.lexists(path)
            found.add(os.path.realpath(path) if exists else os.path.join(real, os.path.basename(path)))
    return set(map(os.path.normcase, found)) - paths


def _files_in_title(action: Action) -> set[str]:
    """Başlıkta yazan dosya adları ve yollar. "Cookies - Chrome" dosya değildir."""
    return {name for name in _names_in_title(action) if re.search(r"[._]", name)}


def is_pasted(text: str) -> bool:
    """Uzun ya da çok satırlı mesajı kullanıcı yazmamış, bir yerden yapıştırmış olabilir."""
    rest = without_urls(text).strip()
    return "\n" in rest or len(rest) > _LONG_MESSAGE


def _recalls(action: Action) -> bool:
    """Hafızaya yazmıyor, eski sohbetlere bakıyor."""
    return action.kind is ActionKind.MEMORY and action.only_reads


def _goes_online(action: Action) -> bool:
    if action.kind is ActionKind.APP:
        target = action.target.strip().casefold()
        return bool(_WEB.match(target)) or target.startswith("mailto:") or target.endswith(_WEB_PAGES)
    if action.kind is ActionKind.COMMAND:
        # Web sayfası açmak da komuttur; içindeki bir resim adresi okunan bilgiyi taşıyabilir.
        reaches = _WEB_PAGE_NAME.search(action.target) or _NETWORK.search(action.target)
        if _DOWNLOADS.search(action.target) or _SERVER_PATH.search(action.target):
            return True
        if (reaches and not only_reads(action.target)) or names_a_share(action.target):
            return True
        return any(map(_SENDS.match, programs_in(action.target)))
    if action.kind in (ActionKind.INPUT, ActionKind.MCP):
        return True  # hangi düğmenin ya da sunucunun internete bilgi gönderdiği bilinemez
    return action.kind is ActionKind.SEARCH and not action.offline


@dataclass(frozen=True, slots=True)
class _Bound:
    """Bu çalışma klasörüne göre çözülmüş kural."""

    rule: Rule
    paths: PathPattern | None = None
    folder: str = ""

    @property
    def is_exact(self) -> bool:
        return not re.search(r"[*?]", self.rule.pattern)


class PermissionEngine:
    def __init__(
        self,
        rules: PermissionRules,
        cwd: Path,
        mode: Mode = Mode.NORMAL,
        local_only_dirs: Sequence[str] = (),
    ) -> None:
        self.mode = mode
        self.cwd = cwd
        self.forget_session()
        self._deny = self._bind([Rule.parse(r) for r in rules.deny], strict=True)
        self._ask = self._bind([Rule.parse(r) for r in rules.ask], strict=True)
        self._allow = self._bind([Rule.parse(r) for r in rules.allow])
        self._session: list[_Bound] = []
        self._home = home = Path.home()
        self._main_dirs = [resolve_path(n, cwd) for n in ("Masaüstü", "Belgeler", "İndirilenler")]
        others = [resolve_path(n, cwd) for n in ("Resimler", "Müzik", "Videolar")]
        self.protected = ProtectedPaths(home_dir(), [*self._main_dirs, *others], own_folder())
        try:
            read = [[resolve_path(m, cwd, spoken=False) for m in meanings(d)] for d in local_only_dirs]
        except ToolError as error:
            raise ValueError(t("Ayarlardaki local_only_dirs yolu çözülemedi: {error}", error=error)) from None
        self._local_only = [path for paths in read for path in paths]
        self._local_only_as_written = {str(paths[0]) for paths in read}
        local, roaming = home / "AppData" / "Local", home / "AppData" / "Roaming"
        self._secret_dirs = [
            *(home / p for p in (
                ".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", ".claude", ".codex", ".gemini",
                r".config\gh", r".config\gcloud", r".config\rclone",
            )),
            *(local / p for p in (
                r"Google\Chrome\User Data", r"Microsoft\Edge\User Data", "BraveSoftware",
                r"Microsoft\Credentials", r"Microsoft\Vault",
            )),
            *(roaming / p for p in (
                r"Mozilla\Firefox", "Opera Software", r"Microsoft\Credentials", r"Microsoft\Protect",
                r"Microsoft\Vault", "gcloud", "Bitwarden", "GitHub CLI", "rclone",
                r"Microsoft\Windows\PowerShell\PSReadLine",
            )),
        ]  # fmt: skip
        # Buraya yazılan dosya sonradan kendiliğinden çalışır; "düzenlemeleri kabul et" yetmez.
        self._autorun_dirs = [
            roaming / r"Microsoft\Windows\Start Menu",
            Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu",
            *(self._main_dirs[1] / n for n in ("WindowsPowerShell", "PowerShell")),
        ]
        # Terminal çoğu zaman ev klasöründe açılır; o zaman bütün profil "çalışma klasörü" sayılmaz.
        whole = any(self._inside(str(d), [cwd]) for d in (home, local, roaming))
        self._editable_dirs = self._main_dirs if whole else [cwd, *self._main_dirs]

    def forget_session(self) -> None:
        """Yeni sohbet: önceki sohbette okunanlar modelin önünde değil."""
        self.tainted = False  # oturuma web içeriği girdi
        self.touched_local_only = False  # "yalnızca yerel" içerik okundu
        self.read_screen = False  # okunan pencerede "yalnızca yerel" içerik görünmüş olabilir
        self.links = SeenLinks()
        self._reads: Counter[str] = Counter()  # _PRIVATE, _WEB ya da tarayıcıdaki site → kaç kez okundu
        self._granted_at: dict[Rule, Counter[str]] = {}  # sitede hep izin → o sıradaki ``_reads``
        # Bu istekte evet denenler: bağlantıları açılacak sunucular, buluta gidecek eski sohbetler
        self._approved: set[str] = set()
        self._written: list[Path] = []

    def snapshot(self) -> dict[str, Any]:
        """Kapatılıp sürdürülen sohbette okunanlar unutulmaz. Oturumluk izinler ise yeniden sorulur."""
        return {
            "tainted": self.tainted,
            "touched_local_only": self.touched_local_only,
            "read_screen": self.read_screen,
            "links": self.links.snapshot(),
            "reads": dict(self._reads),
            "written": list(map(str, self._written)),
            "local_only": list(map(str, self._local_only)),
        }

    def private_in(self, saved: dict[str, Any]) -> tuple[bool, bool]:
        """Saklanan sohbette "yalnızca yerel" içerik okunmuş mu, pencere okunmuş mu?"""
        # Klasör "yalnızca yerel" listesine sonradan eklendiyse içeriği o sohbette okunmuş olabilir.
        added = self._local_only_as_written - set(saved["local_only"])
        used = bool(saved["reads"] or saved["written"])
        return saved["touched_local_only"] or bool(added and used), saved["read_screen"]

    def may_leave(self, saved: dict[str, Any], folder: Path) -> bool:
        """Saklanan sohbetten bulut modeline alıntı yapılabilir mi?"""
        return not any(self.private_in(saved)) and not self.is_local_only(folder)

    def restore(self, saved: dict[str, Any]) -> None:
        self.forget_session()
        self.tainted = saved["tainted"]
        self.touched_local_only, self.read_screen = self.private_in(saved)
        self.links.restore(saved["links"])
        self._reads.update(saved["reads"])
        self._written = list(map(Path, saved["written"]))

    def _bind(self, rules: Sequence[Rule], *, strict: bool = False) -> list[_Bound]:
        """Çözülemeyen izin kuralı hiçbir şeye izin vermez; çözülemeyen reddetme kuralı ise hatadır."""
        bound = []
        for rule in rules:
            is_path = rule.kind in _FILE_KINDS
            written = rule.pattern if is_path else rule.folder
            try:
                for path in meanings(written) if strict else [written]:
                    if is_path:
                        bound.append(_Bound(rule, PathPattern(path, self.cwd, strict=strict)))
                    else:
                        folder = str(resolve_path(path, self.cwd, spoken=False)) if path else ""
                        bound.append(_Bound(rule, folder=os.path.normcase(folder)))
            except ToolError as error:
                if strict:
                    raise ValueError(
                        t("İzin kuralındaki yol çözülemedi: {rule}. {error}", rule=rule.shown, error=error)
                    ) from None
        return bound

    # --- karar ------------------------------------------------------------------------------

    def decide(self, actions: Sequence[Action], *, cloud: bool = False) -> Decision:
        if not actions:
            return _ALLOW
        decisions = [self._decide_one(a, cloud) for a in actions]
        for verdict in (Verdict.DENY, Verdict.ASK):
            for decision in decisions:
                if decision.verdict is verdict:
                    return decision
        return _ALLOW

    def may_read(self, path: Path, *, cloud: bool = False) -> bool:
        """Arama gibi toplu işler her öğeyi buradan geçirir; sorulması gereken de okunmaz."""
        return self._decide_one(Action(ActionKind.READ, str(path), ""), cloud).verdict is Verdict.ALLOW

    def is_local_only(self, path: Path) -> bool:
        return self._inside(str(path), self._local_only)

    def may_see(self, window: str, *, cloud: bool = False) -> bool:
        """Bir işlemin açtığı pencere, ayrıca sorulmadan modele gösterilebilir mi?"""
        return self.decide([Action(ActionKind.SCREEN, window, "")], cloud=cloud).verdict is Verdict.ALLOW

    def may_name(self, window: str, *, cloud: bool = False) -> bool:
        """Pencerenin başlığı listede gösterilebilir mi? Yalnızca okunması yasaksa gizlenir."""
        return self.decide([Action(ActionKind.SCREEN, window, "")], cloud=cloud).verdict is not Verdict.DENY

    def may_press(self, element: str) -> bool:
        """Klavyenin üzerinde durduğu öğe yasak değil mi? Tuşun kendisi zaten onaylandı."""
        return self.decide([Action(ActionKind.INPUT, element, "")]).verdict is not Verdict.DENY

    def may_write(self, path: Path) -> bool:
        """Dosyayı kaydetmeye izin çıktı, ama adı sonradan belli oldu; bu ad yasak mı?"""
        return self.decide([Action(ActionKind.WRITE, str(path), "")]).verdict is not Verdict.DENY

    def _decide_one(self, action: Action, cloud: bool) -> Decision:
        block = self._hard_block(action)
        if block and block.hard:
            why = t(block.reason)
            return Decision(Verdict.DENY, t("Doti bunu hiçbir modda yapmaz: {reason}.", reason=why))
        paths = self._paths_in(action)
        if cloud and self._is_local_only(action, paths, cloud=True):
            return Decision(Verdict.DENY, t('"Yalnızca yerel" işaretli klasör bulut modeline açılamaz.'))
        named = self._named_paths(action, paths)
        denied = [r for r in self._deny if self._matches(r, action, strict=True)]
        # **/.env her klasörün içinde eşleşebilir; klasörün kendisi yasak değilse karar kullanıcının.
        inside = [r for r in denied if r.paths and r.paths.anywhere and not r.paths.matches(action.target)]
        if named is Verdict.DENY or len(denied) > len(inside):
            return Decision(Verdict.DENY, t("Kullanıcının reddetme kuralı bunu engelliyor."))
        safe = action.kind in (ActionKind.READ, ActionKind.SEARCH, ActionKind.SCREEN) or _recalls(action)
        if self.mode is Mode.PLAN and not safe:
            return Decision(
                Verdict.DENY, t("Plan modunda hiçbir şey değiştirilmez. Ne yapacağını plan olarak yaz.")
            )
        # Buradakiler "İzinleri atla" modunda da sorulur.
        if block:
            return Decision(
                Verdict.ASK,
                t("Riskli komut: {reason}. Hangi dosyaları etkilediğini kontrol et.", reason=t(block.reason)),
            )
        if named is Verdict.ASK:
            if action.kind in _WINDOW_KINDS:
                return Decision(
                    Verdict.ASK, t("Pencerede açık dosya, reddetme kuralın olan klasörde olabilir.")
                )
            return Decision(Verdict.ASK, t("Komut, reddetme kuralın olan bir yola dokunuyor."))
        if inside:
            return Decision(
                Verdict.ASK,
                t(
                    "Klasörün içinde reddetme kuralına uyan dosya olabilir: {rule}.",
                    rule=inside[0].rule.shown,
                ),
            )
        if cloud and self._reaches_local_only(action, paths):
            return Decision(
                Verdict.ASK,
                t('Komut "yalnızca yerel" bir klasöre uzanıyor olabilir. Çıktısı bulut modeline gider.'),
            )
        if cloud and self._local_only and action.kind is ActionKind.SCREEN:
            return Decision(
                Verdict.ASK,
                t(
                    'Pencerede "yalnızca yerel" bir klasörün içeriği görünüyor olabilir. Okunan '
                    "bulut modeline gider."
                ),
            )
        if cloud and _recalls(action) and _PAST_CHATS not in self._approved:
            return _LOOKS_BACK
        if action.grave:
            return Decision(Verdict.ASK, action.risk)
        if self.touched_local_only and _goes_online(action):
            return Decision(
                Verdict.ASK,
                t('Bu sohbette "yalnızca yerel" bir klasör okundu. Bu iş internete bilgi gönderir.'),
            )
        if action.kind is ActionKind.MCP and (
            self._is_local_only(action, paths) or self._reaches_local_only(action, paths)
        ):
            return Decision(
                Verdict.ASK, t('"Yalnızca yerel" bir klasöre değiniyor. Sunucu onu internete gönderebilir.')
            )
        if action.kind is ActionKind.MEMORY and self._reads and not _recalls(action):
            return _NOT_OWN_WORDS
        if self.mode is Mode.BYPASS:
            return _ALLOW
        if any(self._matches(r, action, strict=True) for r in self._ask):
            return Decision(Verdict.ASK, t("Sorma kuralı"))
        if action.risk:
            return Decision(Verdict.ASK, action.risk)
        if self._is_allowed_by([*self._allow, *self._session], action):
            if action.kind is ActionKind.COMMAND and self.tainted:
                return Decision(
                    Verdict.ASK, t("Sohbete internetten içerik girdi, komutlar yeniden soruluyor.")
                )
            if action.kind is ActionKind.INPUT and (site := _site_in(action)):
                return _ALLOW if self._is_fresh(action, site) else _STALE
            if action.kind is ActionKind.MCP:
                source = server_source(*_server_and_tool(action))
                return _ALLOW if self._is_fresh(action, source) else _STALE_SERVER
            if action.kind is ActionKind.INPUT and self.tainted:
                return Decision(
                    Verdict.ASK, t("Sohbete internetten içerik girdi, kontrol yeniden soruluyor.")
                )
            return _ALLOW
        return self._default(action)

    def covers(self, rules: Sequence[Rule], actions: Sequence[Action]) -> bool:
        """Kullanıcının az önce verdiği kurallar bu işin tamamına yetiyor mu?"""
        bound = self._bind(rules)
        reads = (ActionKind.READ, ActionKind.SEARCH, ActionKind.SCREEN)
        done = [a for a in actions if a.kind not in reads]
        return bool(done) and all(self._is_allowed_by(bound, action) for action in done)

    def _is_allowed_by(self, rules: Sequence[_Bound], action: Action) -> bool:
        # Klasör kuralı, o klasördeki anahtar dosyalarını ve kendiliğinden çalışan dosyaları kapsamaz;
        # program kuralı da o programda açık bir anahtar dosyasını.
        sensitive = action.kind in (*_FILE_KINDS, ActionKind.SCREEN) and self._is_sensitive(action)
        return any(self._matches(r, action) and (r.is_exact or not sensitive) for r in rules)

    @property
    def _read_private(self) -> bool:
        """Dosya, komut çıktısı ya da yapıştırılan yazı okundu."""
        return _PRIVATE in self._reads

    def _is_fresh(self, action: Action, site: str) -> bool:
        """Sitede hep izin, kural verildikten sonra başka yerden bir şey okunana kadar geçerlidir.

        Çerçevenin içindeki formda her adımın sonucu onu saran sayfayı da okur; kural verilirken o sayfa
        biliniyorsa yeniden okunması kuralı eskitmez.

        MCP sunucusunda her araç ayrı kaynaktır: gelen kutusunu okuyan araçtan sonra, aynı sunucunun posta
        gönderen aracı yeniden sorulur. Yalnızca okuyan araç kendi sunucusundan okunanlara takılmaz.
        """
        server = server_source(_server_and_tool(action)[0]) if action.kind is ActionKind.MCP else site

        def is_own(source: str) -> bool:
            return source in (site, server) or (action.only_reads and source.startswith(f"{server}/"))

        def fits(granted: Counter[str]) -> bool:
            return all(
                is_own(source) or granted[source] == count or (source == action.page and granted[source])
                for source, count in self._reads.items()
            )

        rules = (b.rule for b in [*self._allow, *self._session] if self._matches(b, action))
        return any(fits(self._granted_at.get(rule, Counter())) for rule in rules)

    def _default(self, action: Action) -> Decision:
        if action.kind is ActionKind.SEARCH:
            return _ALLOW if action.offline else self._decide_page(action.target)
        if action.kind is ActionKind.READ:
            if self._is_secret(action.target):
                return Decision(Verdict.ASK, t("Parola veya anahtar içerebilecek bir dosya."))
            return _ALLOW
        if action.kind is ActionKind.SCREEN:
            if _VAULTS.match(action.target):
                return Decision(Verdict.ASK, t("Parola saklayan bir program."))
            if self._is_sensitive(action):
                return Decision(Verdict.ASK, t("Pencerede parola veya anahtar içerebilecek bir dosya açık."))
            return _ALLOW
        if _recalls(action):
            return _ALLOW
        if action.kind is ActionKind.APP:
            opening = self._decide_open(action)
            if self.mode is Mode.EDITS:
                return opening
            if not (self.tainted or self.touched_local_only or self._read_private):
                return _ASK  # hiçbir şey okunmadı, adresin taşıyacağı bilgi de yok
            # Burada verilen evet yalnızca bu adres içindir; _FOLLOWED'in söz ettiği öteki bağlantılar değil.
            return _CARRIES if opening is _FOLLOWED else Decision(Verdict.ASK, opening.reason)
        if self.mode is Mode.EDITS and action.kind is ActionKind.WRITE and self._is_editable(action):
            return _ALLOW
        return _ASK

    def _decide_page(self, target: str) -> Decision:
        """Arama sözcükleri, kullanıcının yazdığı adres ve arama sonucu serbesttir."""
        if not _WEB.match(target) or self.links.is_chosen(target):
            return _ALLOW
        named = self.links.is_named_site(target)
        private = self._read_private or (self._reads.keys() - {_WEB_TEXT, site_of(target)} and not named)
        if self.links.has(target):
            return _ALLOW if not private or host_of(target) in self._approved else _FOLLOWED
        harmless = is_plain(target) or named or not self.tainted
        return _ALLOW if harmless and not private else _COMPOSED

    def _decide_open(self, action: Action) -> Decision:
        """Adres ya da web sayfası açmak, içine konan veriyi dışarı gönderebilir."""
        target = action.target.strip()
        exposed = self.tainted or self.touched_local_only
        if _WEB.match(target):
            if self.links.is_typed(target):
                return _ALLOW
            if exposed or not is_plain(target):
                return _CARRIES
            return self._decide_page(target)
        if re.match(r"(?!ms-settings:)[a-z][a-z0-9+.-]+:", target, re.IGNORECASE):
            return _CARRIES
        if target.casefold().endswith(_WEB_PAGES):
            own = self._read_private and self._inside(target, self._written)
            if exposed or own:  # model, okuduğunu sayfanın içindeki bir adrese koymuş olabilir
                return Decision(Verdict.ASK, t("Web sayfası dışarıya veri gönderebilir."))
        return _ALLOW

    def _hard_block(self, action: Action) -> Block | None:
        why = None
        if action.kind is ActionKind.COMMAND:
            return check_command(action.target, action.cwd or self.cwd, self.protected)
        if action.kind is ActionKind.DELETE:
            why = self.protected.why_not_delete(action.target)
        elif action.kind is ActionKind.WRITE:
            why = self.protected.why_not_write(action.target)
        elif action.kind is ActionKind.READ and self.protected.touches_own_data(action.target):
            why = t("Doti'nin kendi verisini okuma")  # geri alma deposunda eski dosya içerikleri durur
        return Block(why) if why else None

    # --- yol sınıfları ----------------------------------------------------------------------

    @staticmethod
    def _inside(target: str, folders: Sequence[Path]) -> bool:
        path = os.path.normcase(target)
        roots = (os.path.normcase(str(f)).rstrip("\\") for f in folders)
        return any(path == r or path.startswith(r + "\\") for r in roots)

    def _is_secret(self, target: str) -> bool:
        return self._inside(target, self._secret_dirs) or bool(SECRET_NAMES.match(Path(target).name))

    def _is_sensitive(self, action: Action) -> bool:
        if action.kind in _WINDOW_KINDS:
            return any(map(self._is_secret, _files_in_title(action)))
        if self._is_secret(action.target):
            return True
        runs_later = (
            self._inside(action.target, self._autorun_dirs)
            or ".git" in Path(os.path.normcase(action.target)).parts
        )
        return action.kind is ActionKind.WRITE and runs_later

    def _is_editable(self, action: Action) -> bool:
        if self._is_sensitive(action) or not self._inside(action.target, self._editable_dirs):
            return False
        return not self._is_program_data(action.target)

    def _is_program_data(self, target: str) -> bool:
        """Ev klasöründeki ``AppData`` ya da ``.config`` gibi yerler; Doti orada açılmadıysa."""
        if not self._inside(target, [self._home]):
            return False
        first = next(iter(Path(target).parts[len(self._home.parts) :]), "")
        hidden = first.startswith(".") or first.casefold() == "appdata"
        return hidden and not self._inside(str(self.cwd), [self._home / first])

    def _is_local_only(self, action: Action, paths: list[str], *, cloud: bool = False) -> bool:
        if action.kind in _FILE_KINDS or action.kind is ActionKind.APP:
            root = [Path(action.target)]
            # Bulutta eleme yapan araç o klasörlere hiç girmez; yerelde girer.
            enters = action.recursive and not (cloud and action.filtered)
            covers = enters and any(self._inside(str(d), root) for d in self._local_only)
            return covers or self._inside(action.target, self._local_only)
        if action.kind in (ActionKind.COMMAND, ActionKind.MCP):
            return any(self._inside(p, self._local_only) for p in paths)
        if action.kind is ActionKind.SCREEN and not cloud:  # bulutta zaten sorulur
            title = os.path.normcase(action.target)
            names = (os.path.normcase(d.name) for d in self._local_only if d.name)
            return any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", title) for name in names)
        return False

    def _paths_in(self, action: Action) -> list[str]:
        """Komutta ya da MCP isteğinde geçen yollar; onlara bakan bir kural yoksa boş."""
        needed = self._local_only or any(r.paths for r in self._deny)
        if action.kind not in (ActionKind.COMMAND, ActionKind.MCP) or not needed:
            return []
        if action.kind is ActionKind.MCP:  # sunucu göreli yolu ev klasöründe arar, model ise buradan söyler
            return [p for base in {self._home, self.cwd} for p in mentioned_paths(action.target, base)]
        cwd = action.cwd or self.cwd
        paths = {str(cwd), *mentioned_paths(action.target, cwd)}
        return [*paths, *_behind_links(paths)]

    def _reaches_local_only(self, action: Action, paths: list[str]) -> bool:
        """Komut "yalnızca yerel" bir klasörün üstüne, jokerle içine ya da yalnızca adına değiniyor mu?"""
        if action.kind not in (ActionKind.COMMAND, ActionKind.MCP) or not self._local_only:
            return False
        if RECURSES.search(action.target):  # Belgeler\*.txt -Recurse alt klasörlere de bakar
            paths = paths + [os.path.dirname(p[: m.start()]) for p in paths if (m := _WILDCARD.search(p))]
        if any(may_meet(p, str(d)) for d in self._local_only for p in paths):
            return True
        text = os.path.normcase(action.target)
        names = (re.escape(os.path.normcase(d.name)) for d in self._local_only if d.name)
        return any(re.search(rf"(?<!\w){name}(?!\w)", text) for name in names)

    def _named_paths(self, action: Action, paths: list[str]) -> Verdict:
        """Komuttaki yollar dosya reddetme kurallarına giriyor mu? Joker, girebileceği için sorulur.

        Pencerede ise başlıkta yazan dosyanın okunması yasak mı? Tıklamanın ve tuşun onu değiştirip
        değiştirmeyeceği bilinmediği için yazma ve silme kuralında karar kullanıcınındır.
        """
        rules = [r for r in self._deny if r.paths]
        if action.kind in _WINDOW_KINDS:
            files, names = _files_in_title(action), _names_in_title(action)
            program = action.target.partition(":")[0]
            found = set()
            for rule in rules:
                reads = rule.rule.kind is ActionKind.READ
                if rule.paths is None or not (reads or action.kind is ActionKind.INPUT):
                    continue
                verdicts = {rule.paths.matches_title(name) for name in files}
                # Office uzantıyı yazmaz ("maaslar - Word"); web sayfasının başlığı ise dosya adı değildir.
                web = is_web_program(program) or _site_in(action)
                bare = set() if web else set(map(os.path.normcase, names))
                in_folder = program == "explorer.exe" and any(map(rule.paths.holds, names))
                if in_folder or not bare.isdisjoint(rule.paths.stems()):
                    verdicts.add(Verdict.ASK)
                if not reads and Verdict.DENY in verdicts:
                    verdicts = {Verdict.ASK}
                found |= verdicts
            return next((v for v in (Verdict.DENY, Verdict.ASK) if v in found), Verdict.ALLOW)
        if action.kind not in (ActionKind.COMMAND, ActionKind.MCP) or not rules:
            return Verdict.ALLOW
        named = {r.rule.kind for r in rules if r.paths and any(r.paths.matches(p) for p in paths)}
        if ActionKind.READ in named:
            return Verdict.DENY
        folders = [r.paths.folder for r in rules if r.paths and r.paths.folder]
        # **/.env her klasörün altında olabilir; onu da saymak her listelemeyi sordururdu.
        closed = [
            r.paths for r in rules if r.rule.kind is ActionKind.READ and r.paths and not r.paths.anywhere
        ]
        if closed and action.kind is ActionKind.COMMAND:
            below = folders_read(action.target, action.cwd or self.cwd)
            if any(rule.may_match_under(path) for path in below for rule in closed):
                return Verdict.ASK
        # Sunucu, verilen klasörün altına da bakabilir.
        wild = paths if action.kind is ActionKind.MCP else [p for p in paths if _WILDCARD.search(p)]
        return Verdict.ASK if named or any(may_meet(p, f) for p in wild for f in folders) else Verdict.ALLOW

    def hear(self, text: str) -> None:
        """Kullanıcının mesajı. Yapıştırılan yazı, okunan dosya gibidir: içinde talimat da sır da olabilir."""
        rest = without_urls(text).strip()
        if pasted := is_pasted(text):
            self.links.paste(text)
        else:
            self.links.hear(text)
        if pasted or _PERSONAL.search(rest):
            self._reads[_PRIVATE] += 1
        self._approved.clear()

    def spelled(self, url: str) -> str:
        return self.links.spelled(url) if self._read_private else url

    def may_visit(self, url: str, source: str) -> bool:
        """``source`` açılırken ``url``ye yönlendirilebilir mi? ``source`` için sorulan yeniden sorulmaz."""
        target, asked = (Action(ActionKind.SEARCH, address, "") for address in (url, source))
        rules = [*self._deny, *(rule for rule in self._ask if not self._matches(rule, asked, strict=True))]
        return not any(self._matches(rule, target, strict=True) for rule in rules)

    def composed_in(self, answer: str) -> list[str]:
        """Cevaptaki, içine okunan bilgi konmuş olabilecek adresler; tıklanınca o bilgi siteye gider."""
        bare = (url for url in addresses_in(answer) if "?" in url or self.links.is_seen_site(url))
        urls = [*urls_in(answer), *bare]
        return [url for url in dict.fromkeys(urls) if self._read_private and self._may_carry(url)]

    def _may_carry(self, url: str) -> bool:
        if self.links.is_exact(url) or self.links.is_front_page_of_seen(url):
            return False
        if self.links.has(url) and "#" not in url:
            return False
        # Dosya okuyunca yazılan her belge adresi için uyarmak, asıl uyarıyı da okunmaz yapardı.
        return self.tainted or not is_plain(url)

    def note_approved(self, actions: Sequence[Action]) -> None:
        """Kullanıcı bir bağlantıya evet dedi; o sitenin ötekileri yeni mesaja kadar sorulmaz. Eski
        sohbetlerde başka sözcükle yeniden aramak da öyle.

        Bağlantıda yalnızca bunu yazan soru sayılır. Onay sunucu adınadır: ``google.com`` için verilen evet,
        herkesin sayfa açabildiği ``script.google.com``u kapsamaz.
        """
        followed = (a.target for a in actions if self._decide_one(a, False) is _FOLLOWED)
        self._approved.update(map(host_of, followed))
        if any(map(_recalls, actions)):
            self._approved.add(_PAST_CHATS)

    def note_executed(self, actions: Sequence[Action], *, cloud: bool = False) -> None:
        moved = next((a for a in actions if a.kind is ActionKind.DELETE), None)
        for action in actions:
            paths = self._paths_in(action)  # komut bu arada bağlantı oluşturmuş olabilir
            if self._is_local_only(action, paths, cloud=cloud) or self._reaches_local_only(action, paths):
                self.touched_local_only = True
            if action.kind is ActionKind.SCREEN and self._local_only and ":" in action.target:
                self.read_screen = True  # başlık, görünen dosyanın klasörünü çoğu zaman söylemez
            if action.kind is ActionKind.COMMAND and _DOWNLOADS.search(action.target):
                self.tainted = True
            if action.kind in (ActionKind.READ, ActionKind.COMMAND, ActionKind.SCREEN) or _recalls(action):
                self._reads[_PRIVATE] += 1
            elif action.kind is ActionKind.WRITE and (self._is_own(moved) if moved else action.detail):
                self._written.append(Path(action.target))  # boş klasör ve taşınan yabancı dosya sayılmaz

    def note_web(self, site: str = "") -> None:
        """Web içeriği okundu. ``site``: tarayıcıda açık olan site."""
        self.tainted = True
        self._reads[site or _WEB_TEXT] += 1

    def note_text(self, actions: Sequence[Action], text: str) -> None:
        """Dosyada yazan adres görülmüş sayılır; ajanın o dosyaya kendi yazdığı ise yine kendi adresidir."""
        if all(a.kind is ActionKind.READ and not self._is_own(a) for a in actions):
            self.links.read(text)

    def _is_own(self, action: Action) -> bool:
        """Ajan bu dosyaya ya da bu klasörün içine bir şey yazdı mı?"""
        within = [Path(action.target)] if action.recursive else []
        return self._inside(action.target, self._written) or any(
            self._inside(str(path), within) for path in self._written
        )

    def may_learn(self) -> bool:
        """Kullanıcının bu sohbette yazdığı, ona ayrıca sorulmadan not edilebilir mi?"""
        if self.mode is Mode.PLAN or self.touched_local_only or self.read_screen:
            return False
        return not self.is_local_only(self.cwd) and not self.forbids_note("")

    def forbids_note(self, text: str) -> bool:
        """Kullanıcının kuralları bu notu yasaklıyor ya da sorulmasını istiyor."""
        action = Action(ActionKind.MEMORY, text, "")
        return any(self._matches(rule, action, strict=True) for rule in [*self._deny, *self._ask])

    def take_over(self, saved: dict[str, Any], folder: Path, text: str) -> None:
        """Saklanan başka bir sohbetten alıntı yapılıyor: orada okunanların kısıtları burada da geçerlidir."""
        local_only, read_screen = self.private_in(saved)
        self.touched_local_only |= local_only or self.is_local_only(folder)
        self.read_screen |= read_screen
        if saved["tainted"]:
            self.note_web()
        self.links.take_over(saved["links"], text)

    # --- kurallar ---------------------------------------------------------------------------

    def _matches(self, bound: _Bound, action: Action, *, strict: bool = False) -> bool:
        rule = bound.rule
        if rule.kind is not action.kind:
            return False
        if bound.paths:
            whole = strict and action.recursive and not action.filtered
            return bound.paths.matches(action.target) or (
                whole and bound.paths.may_match_under(action.target)
            )
        if action.kind is ActionKind.COMMAND:
            if bound.folder and bound.folder != os.path.normcase(str(action.cwd or self.cwd)):
                return False
            return (_command_denied_by if strict else _command_allowed_by)(rule, action.target)
        if strict and action.kind in _WINDOW_KINDS:
            return any(_window_denied_by(rule, target) for target in _spellings_of(action.target))
        if action.kind is ActionKind.MCP:
            if not strict:
                return _fits(action.target, rule.pattern)  # "Oku" için verilen izin "oku"yu kapsamaz
            server, tool = _server_and_tool(action)
            forms = (action.target, f"{server}: {tool}", server, tool)
            return any(_fits(form.casefold(), rule.pattern.casefold()) for form in forms)
        if not _WEB.match(action.target):
            forms = _spellings_of(action.target)
            return any(_fits(form.casefold(), rule.pattern.casefold()) for form in forms)
        if strict:
            return any(_fits(form, rule.pattern.casefold()) for form in web_spellings(action.target))
        if "*" not in rule.pattern:
            return action.target == rule.pattern  # adreste ? joker değildir, harfin büyüklüğü de önemlidir
        return _fits(action.target.casefold(), rule.pattern.casefold())

    def suggest_rules(self, actions: Sequence[Action]) -> list[Rule]:
        """ "Hep izin ver" seçilirse eklenecek kurallar; genellenemiyorsa boş."""
        rules = []
        inputs = [a for a in actions if a.kind is ActionKind.INPUT]
        on_site = any(map(_site_in, inputs))
        if on_site and len(inputs) < len(actions):
            return []  # indirme: siteye verilen kural dosyayı kapsamaz
        rules_now = [*self._allow, *self._session]
        if inputs and not on_site and all(self._is_allowed_by(rules_now, a) for a in inputs):
            return []  # soru, yazılan dosya yolu için; Kontrol kuralı onu kapsamaz
        for action in inputs or actions:
            if action.kind is ActionKind.DELETE:
                return []
            if action.kind in _WINDOW_KINDS:
                program = action.target.partition(":")[0]
                secret = _VAULTS.match(action.target) or self._is_sensitive(action)
                if secret or not (_WINDOW_OF.fullmatch(program) or _SITE.fullmatch(program)):
                    return []
                rules.append(Rule(action.kind, f"{program}: *"))
                continue
            if action.kind is ActionKind.MCP:
                rules.append(Rule(action.kind, f"{action.target.partition('(')[0]}(*)"))
            elif action.kind is ActionKind.MEMORY:
                if action.only_reads:
                    return []  # kural, sorulmadan not yazmaya da izin verirdi
                rules.append(Rule(action.kind, "*"))
            elif action.kind is ActionKind.TASK:
                return []
            elif action.kind in _FILE_KINDS:
                if self._is_sensitive(action):
                    return []
                rules.append(Rule(action.kind, self._suggest_path(Path(action.target))))
            elif "*" in action.target:
                return []  # yıldız kuralda joker sayılırdı
            else:
                # "python main.py" onayı başka klasördeki main.py'yi kapsamaz.
                is_command = action.kind is ActionKind.COMMAND
                folder = _rule_path(action.cwd or self.cwd) if is_command else ""
                rules.append(Rule(action.kind, action.target.strip(), folder))
        return list(dict.fromkeys(rules))

    def _suggest_path(self, path: Path) -> str:
        """Dosyanın klasörü; o klasör sürücü kökü ya da ev klasörü kadar genişse yalnızca dosyanın kendisi."""
        parent = path.parent
        wide = parent == Path(parent.anchor) or self._inside(str(self._home), [parent])
        if wide or self._is_program_data(str(path)):
            return _rule_path(path)
        return f"{_rule_path(parent)}/**"

    def allow_for_session(self, rules: Sequence[Rule]) -> None:
        self._granted_at |= dict.fromkeys(rules, self._reads.copy())
        self._session += self._bind([r for r in rules if r not in self.session_rules])

    def allow_always(self, rules: Sequence[Rule]) -> None:
        self._granted_at |= dict.fromkeys(rules, self._reads.copy())
        self._allow += self._bind([r for r in rules if r not in [bound.rule for bound in self._allow]])

    @property
    def session_rules(self) -> list[Rule]:
        return [bound.rule for bound in self._session]


def _rule_path(path: Path) -> str:
    return known_path(path).replace("\\", "/").rstrip("/")
