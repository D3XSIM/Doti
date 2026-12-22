"""Hiçbir modda çalışmaması gereken komutları tanır.

Bu bir güvenlik duvarı değil, emniyet kemeridir: PowerShell'de aynı işi gizlemenin sonsuz yolu
var. Amaç, yanılan bir modelin diski ya da kullanıcı klasörünü silmesini önlemek. Asıl koruma
komutları kullanıcıya sormaktır.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path

_ALWAYS_BLOCKED: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.IGNORECASE), why)
    for p, why in [
        (r"(?<![\w-])format(\.com)?\s+(/\S+\s+)*[a-z]:", "disk biçimlendirme"),
        (r"\b(Format-Volume|Clear-Disk|Initialize-Disk|Remove-Partition|Reset-PhysicalDisk)\b", "disk silme"),
        (r"(?<![\w-])diskpart\b", "disk bölümleme"),
        (r"(?<![\w-])(bcdedit|bootrec)\b", "önyükleme ayarını değiştirme"),
        (r"\bvssadmin(\.exe)?\s+delete\b|\bwbadmin(\.exe)?\s+delete\b", "yedekleri silme"),
        (r"(?<![\w-])cipher(\.exe)?\s+/w", "silinen verinin üzerine yazma"),
        (r"\\\\[.?]\\PhysicalDrive", "diske doğrudan erişim"),
        (r"(?<![\w-])cmdkey\b|\bCredRead|\bCredEnumerate|\bkeyring\s+get\b", "kayıtlı parolaları okuma"),
        (
            # Kısa biçimi yalnızca PowerShell'de: docker, pip ve winget'in de -e seçeneği var.
            r"(\b(powershell|pwsh)\b[^;|\n]*?[\s\"']-e(c|n(c\w*)?)?|-EncodedCommand)[\s\"':,]+[A-Za-z0-9+/]{16}",
            "içeriği gizlenmiş (kodlanmış) komut",
        ),
        (r"\bFromBase64String\b", "içeriği gizlenmiş (kodlanmış) komut"),
        (
            r"\b(Stop-Process|spps|taskkill|uninstall|kill\s+[-(])[^;|&\n]*[\s\"']neurox(\.exe)?(?![\w-])"
            # Get-Process neurox ... | Stop-Process; $p = Get-Process neurox, sonra $p.Kill()
            r"|(\bGet-Process|\bgps|(?<!\w )\bps)\b([^;\n]|\|\s*\n)*\bneurox(\.exe)?(?![\w-])"
            r"[\s\S]*\b(Stop-Process|spps|taskkill|kill)(?![\w-])"
            r"(?!(\s+(-Force|/f))?\s+(-Name|-Id|/im|/pid)\s+[\"']?\w)",  # adı yazılı başka bir program
            "NeuroX'i kapatma ya da kaldırma",
        ),
    ]
]

_DELETE_VERBS = {
    "remove-item", "ri", "rm", "rmdir", "rd", "del", "erase", "clear-content", "clc",
}  # fmt: skip
_LIST_VERBS = {"get-childitem", "gci", "dir", "ls"}
_CD_VERBS = {"cd", "chdir", "sl", "set-location", "pushd", "push-location"}
_CODE_DELETE = re.compile(
    r"rmtree|os\.(remove|unlink|rmdir)|\]::Delete\b|\.Delete\(|DeleteDirectory|DeleteFile"
    r"|FileSystem\.Delete|unlinkSync|rmSync|rimraf",
    re.IGNORECASE,
)
_DELETES = re.compile(
    rf"(?<![\w-])({'|'.join(sorted(_DELETE_VERBS))}|robocopy)(?![\w-])|{_CODE_DELETE.pattern}", re.IGNORECASE
)
_CALL_TARGET = re.compile(r"\(\s*r?(\"[^\"]*\"|'[^']*')")  # os.remove('a.txt'
_WORDS_AFTER = re.compile(r"\s(?:\"[^\"]*\"|'[^']*'|[^\"';|&\n])*")  # rimraf dist "eski site"
_CD = re.compile(
    rf"(?<![\w.-])(?:{'|'.join(sorted(_CD_VERBS))})(?:\s+(?:/d|-\w+))*\s+(\"[^\"]*\"|'[^']*'|[^\s\"';|&]+)",
    re.IGNORECASE,
)
_MIRROR = re.compile(r"\brobocopy\b.*[\s\"',]/(mir|purge)\b", re.IGNORECASE)
# Terminalde görünmeyen ya da satırı bölen karakterler: onay penceresi ile çalışan komut farklı olmasın.
_HIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]|\r(?!\n)")
_PIPE_ITEM = re.compile(r"[\"']?\$(_|PSItem)\b", re.IGNORECASE)
_FILTERS = {"where-object", "where", "?", "if"}
_VALUE_SWITCH = re.compile(r"-(filter|include|exclude|erroraction|ea|stream|depth)$", re.IGNORECASE)
_USER_FOLDER = "kullanıcı klasörünü toplu silme"
_UNKNOWN = "hedefi belli olmayan silme"
_UNKNOWN_TARGET = f"{_UNKNOWN} (yolu değişken kullanmadan, açıkça yaz)"
_TOKEN = re.compile(r"\"(?:[^\"`]|`.)*\"|'(?:[^']|'')*'|(?:(?<!\S)[\d*])?>>?|[^\s\"',()>]+")
_REDIRECT = re.compile(r"[\d*]?>>?")
_REDIRECTED = re.compile(r"(?<!\S)[\d*]?>>?\s*[^\s\"']*")
_WORD = re.compile(r"(?:\"[^\"]*\"|'[^']*'|[^\s\"'])+")
_DOUBLE, _SINGLE = '"“”„', "'‘’‚‛"  # PowerShell kıvrık olanları da tırnak sayar
# here-string | tırnaklı metin | açıklama; metnin içindeki # açıklama değildir.
_TEXT_OR_COMMENT = re.compile(
    r"@([\"'])[ \t]*\n(?P<here>.*?)\n\1@"
    rf"|(?P<text>[{_DOUBLE}](?:[^{_DOUBLE}`]|`.)*[{_DOUBLE}]"
    rf"|[{_SINGLE}](?:[^{_SINGLE}]|[{_SINGLE}]{{2}})*[{_SINGLE}])"
    r"|<#.*?#>|(?<![^\s;|&(){}])#[^\n]*",
    re.DOTALL,
)
# "$x = ...", "$x += ..." ve "foreach ($x in ...)": değişkene giren liste
_ASSIGN = re.compile(
    r"^\s*(?:foreach\s*\(\s*\$(\w+)\s+in\b|(?:\[[^\]]*\]+\s*)?\$\{?(?:\w+:)?(\w+)\}?\s*(\+?)=(?!=))",
    re.IGNORECASE,
)
# "$l.Add(...)" ile "$l += ..." aynı işi yapar.
_ADD = re.compile(
    r"^\s*(?:\[void\]\s*|\$null\s*=\s*)?\$(?:\w+:)?(\w+)\.(?:Add|AddRange|Enqueue|Push)\s*(?=\()",
    re.IGNORECASE,
)
_VARIABLE = re.compile(r"\$\{?(?:\w+:)?(\w+)\b\}?(?![\\/])(\[|\.where\b)?", re.IGNORECASE)
# Değeri çalışırken belli olan metin; "100$ liste" ve "%50 indirim" böyle değildir.
_DYNAMIC = re.compile(r"\$[\w{(?^$\\/]|^\$$|%\w+%|%%?~|%%?[a-zA-Z]\b|`|::")
_QUOTED = re.compile(r"\"((?:[^\"`]|`.)*)\"|'((?:[^']|'')*)'")
_BARE_PATH = re.compile(r"(?:[a-zA-Z]:|~|\$\{?HOME\}?|\$\{?env:\w+\}?|%\w+%)[\\/][^\s\"',;)]*", re.IGNORECASE)
_WRAPPERS = {"cmd", "powershell", "pwsh", "start", "start-process", "saps", "sudo", "iex"}
_SHELLS = {"cmd", "powershell", "pwsh", "bash", "sh", "iex", "invoke-expression"}
_INTERPRETERS = {"python", "python3", "py", "node"}
_LAUNCHERS = _WRAPPERS | _SHELLS | _INTERPRETERS | {"uv", "uvx", "tool", "run"}
# Ardından program değil, seçeneğin değeri gelir: uv run --python 3.12 neurox
_VALUE_OPTION = re.compile(
    r"--(python|with|extra|group|package|directory|project|from|env-file|index-url)|-[pxw]|/d"
    r"|-(windowstyle|verb|workingdirectory|executionpolicy|ep)",
    re.IGNORECASE,
)
_OWN_RM = {"aws", "docker", "git", "npm", "pnpm", "podman", "yarn"}  # rm alt komutu dosya yolu istemeyebilir
_BODY = re.compile(r"^\s*(function|filter)\b|=\s*$", re.IGNORECASE)  # ardından gelen blok sonra çalışır
_STATEMENTS = {"if", "foreach", "for", "while", "do", "switch", "try"}
_WILDCARD_ALL = re.compile(r"(^|[\\/])(\*\*[\\/])*\*\*?(\.\*)?$")
# \\.\C:\x, \\?\C:\x ve \\localhost\c$\x sürücünün başka yazılışlarıdır.
_DRIVE_ALIAS = re.compile(r"^\\\\(?:[.?]\\(?:UNC\\[^\\]+\\)?|[^\\]+\\)([a-z])[:$](?:\\|$)", re.IGNORECASE)
_MAX_DEPTH = 3  # tırnak içindeki tırnaklara bu kadar inilir
_MAX_FOLDERS = 20  # daha çok klasör gezen komutu tek tek izlemek arayüzü bekletirdi; kullanıcıya sorulur
_ENDS_WITH_ALL = re.compile(r"(^|[\\/\"'])\*(\.\*)?[\"']?$")


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _is_within(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("\\") + "\\")


@dataclass(frozen=True, slots=True)
class Block:
    reason: str
    hard: bool = True  # değilse her modda kullanıcıya sorulur

    @property
    def unknown(self) -> bool:
        return self.reason.startswith(_UNKNOWN)


_MANY_FOLDERS = Block("çok sayıda klasörde iş yapma", hard=False)


def _worst(blocks: Iterable[Block]) -> Block | None:
    return max(blocks, key=lambda b: b.hard, default=None)


class ProtectedPaths:
    """Toplu silinemeyecek klasörler: sürücü kökü, Windows, kullanıcı klasörü ve ana klasörleri."""

    def __init__(
        self, own_data: Path, user_folders: Iterable[Path] = (), own_code: Path | None = None
    ) -> None:
        env = os.environ
        self.system = [
            _norm(p) for p in (env.get("SystemRoot", r"C:\Windows"), env.get("ProgramData")) if p
        ] + [_norm(p) for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432") if (p := env.get(k))]
        home = Path.home()
        self.home = [_norm(p) for p in (home, home / "AppData")]
        self.home += [_norm(p) for k in ("APPDATA", "LOCALAPPDATA") if (p := env.get(k))]
        self.user_folders = [_norm(p) for p in (*user_folders, env.get("OneDrive")) if p]
        self.own_data = _norm(own_data)
        self.own_code = _norm(own_code) if own_code else None

    def why_not_delete(self, path: Path | str) -> str | None:
        p = _norm(path)
        if len(os.path.splitdrive(p)[1].strip("\\")) == 0:
            return "sürücünün tamamını silme"
        for root in self.system:
            if _is_within(p, root) or _is_within(root, p):
                return "Windows veya program dosyalarını silme"
        if any(_is_within(root, p) for root in (*self.home, *self.user_folders)):
            return _USER_FOLDER
        for own in filter(None, (self.own_data, self.own_code)):
            if _is_within(p, own) or _is_within(own, p):
                return "NeuroX'in kendi dosyalarını silme"
        return None

    def why_not_delete_matching(self, pattern: str) -> str | None:
        """``C:\\Users\\*\\Desktop`` gibi jokerli bir hedef korunan bir klasöre denk geliyor mu?"""
        parts = _norm(pattern).split("\\")
        for root in (*self.system, *self.home, *self.user_folders, self.own_data):
            names = root.split("\\")
            if all(fnmatch.fnmatchcase(name, part) for part, name in zip(parts, names, strict=False)) and (
                len(parts) <= len(names) or root in self.system or root == self.own_data
            ):
                return self.why_not_delete(root) or _USER_FOLDER
        # C:\*.sys gibi: doğrudan sürücü kökünden ya da sistem klasöründen joker ile silme.
        parent = re.split(r"[*?\[]", _norm(pattern), maxsplit=1)[0].rpartition("\\")[0] + "\\"
        why = self.why_not_delete(parent)
        return None if why == _USER_FOLDER else why

    def is_only_user_folder(self, path: Path | str) -> bool:
        """Masaüstü gibi tek bir klasör; ev klasörünün tamamı değil."""
        return not any(_is_within(root, _norm(path)) for root in self.home)

    def why_not_write(self, path: Path | str) -> str | None:
        p = _norm(path)
        if self.touches_own_data(p):
            return "NeuroX'in kendi ayarlarını değiştirme"
        if self.own_code and _is_within(p, self.own_code):
            return "NeuroX'in kendi programını değiştirme"
        if _is_within(p, self.system[0]):
            return "Windows klasörünü değiştirme"
        return None

    def touches_own_data(self, path: Path | str) -> bool:
        return _is_within(_norm(path), self.own_data)


def _expand(token: str) -> str | None:
    """Ortam değişkenlerini açar; değeri ancak çalışırken belli olacaksa ``None``."""
    text = token.strip()
    if text[:1] in "\"'" and text[-1:] == text[:1]:
        text = text[1:-1]
    text = re.sub(r"\$\{?env:(\w+(?:\(x86\))?)\}?", lambda m: os.environ.get(m[1], m[0]), text, flags=re.I)
    text = re.sub(r"%(\w+(?:\(x86\))?)%", lambda m: os.environ.get(m[1], m[0]), text)
    text = re.sub(r"\$\{?HOME\}?(?=$|[\\/])", lambda _: str(Path.home()), text, flags=re.I)
    if text == "~" or text.startswith(("~\\", "~/")):
        text = str(Path.home()) + text[1:]
    text = re.sub(r"^(Microsoft\.PowerShell\.Core\\)?FileSystem::", "", text, flags=re.I)
    return None if _DYNAMIC.search(text) else text


def _verb(token: str) -> str:
    name = token.strip("\"'&.").replace("/", "\\").rsplit("\\", 1)[-1].casefold()
    return name.removesuffix(".exe")


def _join(here: Path, text: str) -> str:
    return os.path.join(here, text + "\\" if re.fullmatch(r"[a-zA-Z]:", text) else text)


def _check_target(
    token: str, here: Path | None, paths: ProtectedPaths, literal: bool = False
) -> Block | None:
    text = _expand(token)
    if text is None and literal and token[0] == "'":
        text = token[1:-1].replace("''", "'")
    if text is None:
        return Block(_UNKNOWN_TARGET)
    text = _WILDCARD_ALL.sub(r"\1", text) or "."
    if here is None and not re.match(r"[a-zA-Z]:|\\\\", text):
        # Bilinmeyen bir klasörün tamamı yasak; içindeki adı yazılmış bir şeyi kullanıcı onaylayabilir.
        whole = re.match(r"\\|\.\.?(\\|$)", os.path.normpath(text))
        return Block(_UNKNOWN_TARGET) if whole else Block(_UNKNOWN, hard=False)
    target = os.path.normpath(_join(here or Path("C:\\"), text))
    target = _DRIVE_ALIAS.sub(r"\1:\\", target)
    if re.search(r"[*?\[]", target):
        why = paths.why_not_delete_matching(target)
        return Block(why) if why else None
    if not target.startswith("\\\\"):  # ağ yolunu çözmek, sunucu yanıt verene kadar beklerdi
        with suppress(OSError, ValueError):
            target = os.path.realpath(target)
    if why := paths.why_not_delete(target):
        return Block(why, hard=why != _USER_FOLDER or not paths.is_only_user_folder(target))
    return None


def _straight(command: str) -> str:
    """Tırnak yerine geçen kıvrık tırnakları düzeltir; adın içindekine (Ali’nin) dokunmaz."""

    def keep(match: re.Match[str]) -> str:
        if not (text := match["text"]):
            return match[0]
        quote = '"' if text[0] in _DOUBLE else "'"
        return quote + text[1:-1] + quote

    return _TEXT_OR_COMMENT.sub(keep, command.replace("\r\n", "\n"))


def _plain(command: str) -> str:
    """Açıklamaları ve satır devamlarını atar, here-string'i tırnaklı metne çevirir.

    Yoksa içlerindeki bir kesme işareti (Ali'nin) tırnak sayılır ve sonraki satırları saklar.
    """

    def keep(match: re.Match[str]) -> str:
        if match["here"] is not None:
            return "'" + match["here"].replace("'", "''") + "'"
        return match["text"] or " "

    return _TEXT_OR_COMMENT.sub(keep, _straight(command)).replace("`\n", " ")


def _stages(command: str) -> list[tuple[str, str]]:
    """Komutu boru, satır ve blok sınırlarından böler. Her parçanın yanında önündeki ayraç durur."""
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    before, quote, opened, i = ";", "", 0, 0
    parens = [0]  # her blokta açık duran parantez sayısı
    while i < len(command):
        ch = command[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote, opened = ch, i
        elif ch == "\n" and _continues(before, buf, parens[-1]):
            ch = " "
        elif ch in "|;\n{}&":
            out.append((before, "".join(buf)))
            buf = []
            double = ch in "&|" and command[i : i + 2] == ch * 2
            before = ";" if double or ch == "\n" else ch
            i += 2 if double else 1
            if ch == "{":
                parens.append(0)
            elif ch == "}" and len(parens) > 1:
                parens.pop()
            continue
        elif ch == "(" and command[i - 1 : i] != "$":
            parens[-1] += 1
        elif ch == ")" and parens[-1]:
            parens[-1] -= 1
        buf.append(ch)
        i += 1
    if quote:  # kapanmamış tırnak (Ali'nin) komutun geri kalanını saklamasın
        return _stages(command[:opened] + " " + command[opened + 1 :])
    out.append((before, "".join(buf)))
    return out


def _continues(before: str, buf: list[str], parens: int) -> bool:
    """PowerShell'de ``|`` ve ``,`` sonrasında ya da açık parantez içinde satır sonu komutu bitirmez."""
    text = "".join(buf).strip()
    if parens and not _CD.match(text.lstrip("@( ")):
        return True
    return text.endswith(",") or (not text and before == "|")


def _arguments(tokens: list[str]) -> tuple[list[str], bool]:
    """Bir parçadaki konumlu değerler ve ``-Filter *.tmp`` gibi bir eleme olup olmadığı."""
    values: list[str] = []
    filtered = skip = False
    for i, token in enumerate(tokens):
        if skip:
            skip = False
            filtered = filtered or token.strip("\"'") not in ("*", "*.*")
            continue
        name, colon, value = token.partition(":")
        if _REDIRECT.fullmatch(token):
            tokens[i + 1 : i + 2] = ["-"]  # 2>$null: yönlendirilen yer hedef değildir
        elif token.startswith("-"):
            if _VALUE_SWITCH.match(name):
                narrows = name.casefold() in ("-filter", "-include", "-exclude")
                skip = narrows and not value
                if not narrows and not value and i + 1 < len(tokens):
                    tokens[i + 1] = "-"  # -ErrorAction SilentlyContinue: değer hedef değildir
                filtered = filtered or bool(narrows and value and value not in ("*", "*.*"))
            elif colon and value and value.casefold() not in ("$true", "$false"):
                values.append(value)
        elif not re.fullmatch(r"/[a-z](:\S+)?", token, re.IGNORECASE):
            values.append(token)
    return values, filtered


def _moved(text: str, here: Path | None) -> Path | None:
    """``cd`` benzeri bir parçadan sonraki klasör; önceden bilinemiyorsa ``None``."""
    if "(" in _QUOTED.sub("", text).lstrip(" (@$"):
        return None  # cd (Join-Path $HOME Desktop)
    values, _ = _arguments(_TOKEN.findall(text)[1:])
    target = _expand(values[0]) if values else str(Path.home())
    if not target or not (here or re.match(r"[a-zA-Z]:", target)):
        return None
    return Path(os.path.normpath(_join(here or Path("C:\\"), target)))


def _mirror_targets(text: str) -> list[str]:
    """robocopy /MIR'in sildiği yer hedef klasördür; kaynağı yalnızca /MOV ve /MOVE siler."""
    if not _MIRROR.search(text):
        return []
    tokens = _TOKEN.findall(text)
    if not any(_verb(t) == "robocopy" for t in tokens):  # cmd /c "robocopy C:\\a "D:\\b" /MIR"
        tokens = _TOKEN.findall(re.sub(r"[\"']", " ", text))
    verbs = [_verb(t) for t in tokens]
    tokens = tokens[verbs.index("robocopy") + 1 :] if "robocopy" in verbs else []
    # Start-Process -ArgumentList "C:\\a D:\\b /MIR": bütün seçenekler tek tırnağın içinde
    words = [w for t in tokens for w in (_TOKEN.findall(t[1:-1]) if " /" in t else [t])]
    folders: list[str] = []
    option = ""
    options = set()
    for word in words:
        if word.strip("\"'")[:1] in ("/", "-"):
            option = word.strip("\"'").casefold()
            options.add(option)
        elif option not in ("/xd", "/xf"):  # bunların ardından dışarıda bırakılan adlar gelir
            folders.append(word)
    first = 0 if options & {"/mov", "/move"} else 1
    if "(" in _QUOTED.sub("", text).casefold().rpartition("robocopy")[2]:
        return [*folders[first:], "$"]  # hedefi bir ifade veriyor: değeri belli değil
    return folders[first:2]


@dataclass(slots=True)
class _Flow:
    """Boru hattında akan liste: hangi yollardan geldi, içinden seçme yapıldı mı."""

    source: list[str] = field(default_factory=list)
    piped: bool = False
    filtered: bool = False
    unknown: bool = False  # içinde değeri bilinmeyen bir değişken var

    def copy(self) -> _Flow:
        return replace(self, source=list(self.source))

    def add(self, other: _Flow) -> None:
        self.source += [s for s in other.source if s not in self.source]
        self.filtered |= other.filtered
        self.unknown |= other.unknown


class _DeleteCheck:
    """Komutu baştan sona izler: hangi klasördeyiz, boru hattına hangi yol girdi, silme neyi siliyor."""

    def __init__(self, here: Path, paths: ProtectedPaths, nested: bool = False) -> None:
        self.folders: list[Path | None] = [here]  # sırayla geçilen klasörler
        self.paths = paths
        self.nested = nested  # tırnak içindeki komut: tek tırnaktaki $x'i dış komut açmış olabilir
        self.flow = _Flow()
        self.lists: dict[str, _Flow] = {}  # değişkenlerdeki listeler
        # Tırnaklı metinler ve işlev gövdeleri; çalışabilecekleri ilk klasörün sırası, yalnızca orada mı
        self.texts: list[tuple[str, int, bool]] = []

    @property
    def here(self) -> Path | None:
        return self.folders[-1]

    def run(self, command: str) -> Block | None:
        soft: Block | None = None
        outer: list[tuple[_Flow, dict[str, _Flow], int]] = []
        parts: list[str] = []
        previous = ""
        for before, text in _stages(command):
            if before == "{":
                outer.append((self.flow, dict(self.lists), len(parts) if _BODY.search(previous) else 0))
                self.flow = self.flow.copy()
            elif before == "}" and outer:
                self.flow, lists, body = outer.pop()
                self._keep_old(lists)
                if body:
                    self.texts.append(("".join(parts[body:])[1:], len(self.folders), False))
            elif before == ";":
                self.flow = outer[-1][0].copy() if outer else _Flow()
            parts.append(before + text)
            previous = text if text.strip() else previous
            found = self._stage(text, starts=before != "|")
            if found and found.hard:
                return found
            soft = soft or found
        return soft

    def _keep_old(self, lists: dict[str, _Flow]) -> None:
        """Blok çalışmamış olabilir: içinde değişen değişkenin eski değeri de geçerlidir."""
        for name, old in lists.items():
            if self.lists[name] is not old:
                self.lists[name] = self.lists[name].copy()
                self.lists[name].add(old)

    def _stage(self, text: str, starts: bool) -> Block | None:
        text = _ADD.sub(r"$\1 += ", text)
        assign = _ASSIGN.match(text) if starts else None
        tokens = _TOKEN.findall(text[assign.end() :] if assign else text)
        if not tokens:
            return None
        if tokens[0] == "@" and len(tokens) > 1:  # @(gci)
            tokens = tokens[1:]
        verbs = [_verb(t) for t in tokens]
        # cmd /c "..." hemen çalışır; başka bir metin (değişken, .bat) sonra, başka bir klasörde çalışabilir.
        runs_now = not (_SHELLS | _INTERPRETERS).isdisjoint(verbs)
        self.texts += [(literal, len(self.folders) - 1, runs_now) for literal in _literals(text)]
        verb = verbs[0]
        deletes = [i for i, v in enumerate(verbs) if v in _DELETE_VERBS]
        values, filtered = _arguments(tokens[(deletes[0] if deletes else 0) + 1 :])
        if starts and not any(map(_PIPE_ITEM.match, tokens)):  # dış blokta akan listeyle ilgisi yok
            if assign or tokens[0][0] == "$":
                # Koşul altında tek tek eklenen (+=), seçilmiş demektir.
                self.flow = _Flow(filtered=bool(assign and assign[3]) and self.flow.filtered)
            elif verb in _LIST_VERBS and not values:
                self.flow = _Flow(["."], filtered=self.flow.filtered)
        self.flow.filtered |= filtered or verb in _FILTERS
        found = None
        if verb in _CD_VERBS:
            self.folders.append(_moved(text, self.here))
        elif deletes:
            found = self._delete(values, filtered, implicit=deletes[0] == 0, own_rm=verb in _OWN_RM)
        elif targets := _mirror_targets(text):
            found = self._mirror(targets)
        else:
            self._collect(tokens[0], values, assigned=assign is not None)
        if assign:
            name = (assign[1] or assign[2]).casefold()
            if assign[3] and name in self.lists:
                self.flow.add(self.lists[name])
            self.lists[name] = self.flow  # boru hattı sürerse aynı liste güncellenir
        self.flow.piped = True
        return found

    def _collect(self, first: str, values: list[str], assigned: bool) -> None:
        """Boru hattına ya da değişkene giren yolları toplar; değişkenin içindekini de sayar."""
        if assigned and _verb(first) in _STATEMENTS:
            self.flow.unknown = True  # $x = if (...) {...}: değer blokların içinde oluşuyor
            return
        starts_list = first[0] in "\"'$[" and not first.endswith(("++", "--"))
        for word in ([first] if starts_list else []) + values:
            looked_up = assigned or (word is first and first[0] in "$[")
            if _PIPE_ITEM.match(word) or not looked_up or _expand(word) is not None:
                self.flow.source.append(word)
            elif known := self._known(word):
                self.flow.add(known)
            else:
                self.flow.unknown = True

    def _known(self, word: str) -> _Flow | None:
        """``$d``, ``$d.FullName`` ya da ``$d[0]`` için değişkendeki liste."""
        variable = _VARIABLE.match(word)
        known = self.lists.get(variable[1].casefold()) if variable else None
        if known and variable and variable[2]:  # $d[0] ve $d.Where(...) içinden seçer
            return replace(known, filtered=True)
        return known

    def _check(self, token: str, literal: bool = False) -> Block | None:
        return _check_target(token, self.here, self.paths, literal and not self.nested)

    def _delete(self, values: list[str], filtered: bool, implicit: bool, own_rm: bool) -> Block | None:
        own = [v for v in values if not _PIPE_ITEM.match(v) and _verb(v) not in _DELETE_VERBS]
        blocks: list[Block | None] = []
        for value in own:
            block = self._check(value, literal=implicit)
            # Klasör\\* -Include *.tmp: elenmiş liste gibi, kararı kullanıcı verir.
            chosen = filtered and _ENDS_WITH_ALL.search(value)
            keep = block is None or chosen or block.reason == _UNKNOWN
            blocks.append(block if keep else Block(block.reason))
        if len(own) < len(values) or (not own and implicit):
            if self.flow.piped:
                blocks += self._piped()
            else:
                blocks.append(Block(_UNKNOWN_TARGET) if values else self._check("."))
        return _worst(b for b in blocks if b and not (own_rm and b.unknown))

    def _piped(self) -> list[Block]:
        source = [s for s in self.flow.source if not _PIPE_ITEM.match(s)]
        if self.flow.unknown:
            return [Block(_UNKNOWN, hard=False), *self._check_listed(source, self.flow.filtered)]
        # Elenmemiş bir liste klasörün tamamıdır; elenmişse kararı kullanıcı verir.
        return self._check_listed(source or ["."], self.flow.filtered)

    def _check_listed(self, words: list[str], filtered: bool = False) -> list[Block]:
        """Değişkenin içindeki yollara da bakar; değeri bilinmeyeni kullanıcı görüp onaylayabilir."""
        blocks = []
        for word in words:
            known = self._known(word)
            for path in [*(known.source if known else []), word]:
                if block := self._check(path):
                    if block.unknown:
                        blocks.append(Block(_UNKNOWN, hard=False))
                    else:
                        blocks.append(block if filtered else Block(block.reason))
        return blocks

    def _mirror(self, targets: list[str]) -> Block | None:
        blocks = []
        for target in targets:
            found = self._check_listed([target])
            # Ağ paylaşımının köküne yedek almak olağandır; sürücü kökü gibi yasak değil, sorulur.
            share = target.strip("\"'").startswith("\\\\")
            blocks += [Block(b.reason, hard=False) for b in found] if share else found
        return _worst(blocks)


def _named_targets(command: str, end: int) -> list[str]:
    """Kodla silmenin ardından açıkça yazılmış hedefler (rimraf dist build); biri bile belirsizse boş."""
    if call := _CALL_TARGET.match(command, end):
        return [call[1]]
    after = _WORDS_AFTER.match(command, end)
    words = _TOKEN.findall(_REDIRECTED.sub(" ", after[0])) if after and "(" not in after[0] else []
    return [] if any(word[0] == "$" for word in words) else [word for word in words if word[0] != "-"]


def _check_code_delete(command: str, cwd: Path, here: Path | None, paths: ProtectedPaths) -> Block | None:
    """``os.remove`` gibi kodla silmeler: komutta açıkça yazılı her yol hedef sayılır.

    Silinecek şeyin adı yazılmışsa ``cd`` ile geçilen klasör hedef değil, adın bulunduğu yerdir.
    """
    calls = [_named_targets(command, call.end()) for call in _CODE_DELETE.finditer(command)]
    if not calls:
        return None
    names = dict.fromkeys(name for call in calls for name in call)
    visited = _visited(command, cwd)[1:]
    last = visited[-1] if visited else here
    folders = set(visited or [here])  # cmd /c "cd X && rimraf ." içindeki cd de sayılır
    many = len(folders) > _MAX_FOLDERS
    folders = {last} if many else folders
    hits = [(folder, b) for folder in folders for n in names if (b := _check_target(n, folder, paths))]
    if all(calls) and not hits:
        known = {_norm(f) for f in visited}
        command = _CD.sub(lambda m: " " if _norm(_expand(m[1]) or "") in known else m[0], command)
    written = [a or b for a, b in _QUOTED.findall(command)] + _BARE_PATH.findall(command)
    written = [w for w in written if re.match(r"([a-zA-Z]:|[\\/~%$])", w)]
    blocks = [Block(b.reason) for w in written if (b := _check_target(w, here or cwd, paths))]
    blocks += [Block(b.reason, hard=folder == last and not b.unknown) for folder, b in hits]
    if here is None:
        blocks.append(Block(_UNKNOWN, hard=False))
    if many:
        blocks.append(_MANY_FOLDERS)
    return _worst(blocks)


def _runs_neurox(command: str) -> bool:
    """neurox program olarak mı çalışıyor? Klasör adı ya da metin olarak geçmesi serbesttir."""
    for _, text in _stages(command):
        words = [re.sub(r"[\"']|^[$@]?\(+", "", w) for w in _WORD.findall(_ASSIGN.sub("", text))]
        if not _SHELLS.isdisjoint(map(_verb, words)) and any(
            _runs_neurox(a or b) for a, b in _QUOTED.findall(text)
        ):
            return True
        while words and (words[0][:1] in ("", "-", "/") or _verb(words[0]) in _LAUNCHERS):
            words = words[2 if _VALUE_OPTION.fullmatch(words[0]) else 1 :]
        if len(words) > 1 and _verb(words[0]) == "neurox":
            return True
    return False


def check_command(command: str, cwd: Path, paths: ProtectedPaths, _depth: int = 0) -> Block | None:
    """Komut her modda yasaksa ya da her modda sorulması gerekiyorsa nedeni."""
    if _depth == 0 and _HIDDEN.search(command):
        return Block("görünmeyen denetim karakteri taşıyan komut")
    plain = _plain(command).replace("^", "") if _depth == 0 else _straight(command)
    unescaped = re.sub(r"`(?=[a-zA-Z])", "", plain)
    for pattern, why in _ALWAYS_BLOCKED:
        if pattern.search(unescaped):
            return Block(why)
    if _depth == 0 and _runs_neurox(unescaped):
        return Block("NeuroX'in kendini yönetmesi")
    if (
        paths.own_data in _norm_text(unescaped)
        or re.search(r"neurox[\\/]+v3", unescaped, re.I)
        or paths.touches_own_data(cwd)
    ):
        return Block("NeuroX'in kendi verisine dokunma")
    check = _DeleteCheck(cwd, paths, nested=_depth > 0)
    found = check.run(unescaped)
    if found and found.hard:
        return found
    if any(map(paths.touches_own_data, mentioned_paths(unescaped, cwd))):
        return Block("NeuroX'in kendi verisine dokunma")
    if (block := _check_code_delete(unescaped, cwd, check.here, paths)) and block.hard:
        return block
    found = found or block
    if _depth == 0 and len(set(_visited(unescaped, cwd))) > _MAX_FOLDERS:
        found = found or _MANY_FOLDERS
    if _depth < _MAX_DEPTH:
        seen = {text for text, _, _ in check.texts}
        rest = [(text, len(check.folders) - 1, True) for text in _literals(unescaped) if text not in seen]
        for text, first, runs_now in dict.fromkeys(check.texts + rest):
            if " " not in text:
                continue
            stays = runs_now or not _DELETES.search(text)
            folders = check.folders[first : first + 1 if stays else None]
            if len(set(folders)) > _MAX_FOLDERS:
                folders, found = [folders[0], folders[-1]], found or _MANY_FOLDERS
            for folder in dict.fromkeys(folders):
                block = check_command(text, folder or cwd, paths, _depth + 1)
                if block and block.hard and folder in (folders[0], folders[-1]):
                    return block
                found = found or (Block(block.reason, hard=False) if block else None)
    return found


def _literals(text: str) -> list[str]:
    return [a or b.replace("''", "'") for a, b in _QUOTED.findall(text)]


def _norm_text(text: str) -> str:
    return os.path.normcase(re.sub(r"[\\/]+", r"\\", text))


def _visited(command: str, cwd: Path, depth: int = 0) -> list[Path]:
    """Başlangıç klasörü ve komutun, tırnak içindekiyle birlikte, ``cd`` ile geçtiği klasörler."""
    folders: list[Path] = [cwd]
    here: Path | None = cwd
    for _, text in _stages(_plain(command)):
        tokens = _TOKEN.findall(text)
        if tokens and _verb(tokens[0]) in _CD_VERBS:
            here = _moved(text, here)
            folders += [here] if here else []
        quoted = [t[1:-1] for t in tokens if t[0] in "\"'" and " " in t]
        for inner in quoted if depth < _MAX_DEPTH else []:
            folders += _visited(inner, here or cwd, depth + 1)[1:]
    return folders


def _words_in(command: str, depth: int = 0) -> set[str]:
    command = _straight(command)
    words = set(_TOKEN.findall(command)) | set(_TOKEN.findall(re.sub(r"[;|&{}<>=]", " ", command)))
    for word in list(words) if depth < _MAX_DEPTH else []:
        if word[0] in "\"'" and re.search(r"[\s\"']", word[1:-1]):
            words |= _words_in(word[1:-1], depth + 1)
    return words


def mentioned_paths(command: str, cwd: Path) -> set[str]:
    """Komutta adı geçen, çözülebilen her şeyin mutlak yolu; göreli yollar geçilen her klasöre göre.

    Yol olmayan sözcükler de çıkar; zararsızdır.
    """
    texts = [_expand(re.sub(r"^-\w+:", "", word)) for word in _words_in(command)]
    texts = [text for text in texts if text and not text.startswith("-")]
    folders = list(dict.fromkeys(_visited(command, cwd)))[-_MAX_FOLDERS:]
    return {_norm(_join(folder, text)) for folder in folders for text in texts}


def may_meet(pattern: str, folder: str) -> bool:
    """Jokerli olabilen yol, klasörün üstüne, kendisine ya da içine denk gelebilir mi?"""
    parts, names = (_norm(p).rstrip("\\").split("\\") for p in (pattern, folder))
    return all(n == p or fnmatch.fnmatchcase(n, p) for p, n in zip(parts, names, strict=False))


def is_compound(command: str) -> bool:
    """Birden çok iş yapan ya da değeri çalışırken belli olan komut; joker kuralla izin verilmez."""
    return bool(re.search(r"[;|&<>\n\r`$(){}]", command))


def spellings(command: str) -> set[str]:
    """Reddetme kuralının deneneceği biçimler: ``cmd /c git.exe -C x push`` içinde ``git push`` da var."""
    command = _plain(command)
    pieces = [command, *re.split(r"[;|&\n\r{}()]+", command), *(text for _, text in _stages(command))]
    pieces += [a or b for a, b in _QUOTED.findall(command)]
    out: set[str] = set()
    for piece in pieces:
        words = [re.sub(r"[\"']", "", w) for w in _WORD.findall(_ASSIGN.sub("", piece))]
        out.add(" ".join(piece.split()).casefold())
        while words:
            verb = _verb(re.sub(r"\.(cmd|bat|com|ps1)$", "", words[0], flags=re.I))
            rest = [w.casefold() for w in words[1:]]
            for i in range(len(rest) + 1):
                # Baştaki seçenekler ve onların değeri olabilecek sözcükler atlanır.
                out.add(" ".join([verb, *rest[i:]]))
                if i < len(rest) and not rest[i].startswith("-") and not rest[max(i - 1, 0)].startswith("-"):
                    break
            words = words[1:] if verb in _WRAPPERS else []
            while words and words[0].startswith(("-", "/")):
                words = words[1:]
    return out
