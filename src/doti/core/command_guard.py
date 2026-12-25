"""Hiçbir modda çalışmaması gereken komutları tanır.

Bu bir güvenlik duvarı değil, emniyet kemeridir: PowerShell'de aynı işi gizlemenin sonsuz yolu
var. Amaç, yanılan bir modelin diski ya da kullanıcı klasörünü silmesini önlemek. Asıl koruma
komutları kullanıcıya sormaktır.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path

from doti.core.program import CONSOLE, WINDOW, installed
from doti.core.readonly import only_reads

_ALWAYS_BLOCKED: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.IGNORECASE), why)
    for p, why in [
        (  # ruff format C:\proje bir klasördür; format D: ve format.com -ArgumentList "D: /Q" sürücü
            r"(?<![\w-])format(\.com)?([\s\"',]+(/[^\s\"',]+|-\w+))*[\s\"',]+[a-z]:(?!\\[^\s\"']|/\w\w|\w)",
            "disk biçimlendirme",
        ),
        (r"\b(Format-Volume|Clear-Disk|Initialize-Disk|Remove-Partition|Reset-PhysicalDisk)\b", "disk silme"),
        (r"(?<![\w-])diskpart\b", "disk bölümleme"),
        (r"(?<![\w-])(bcdedit|bootrec)\b", "önyükleme ayarını değiştirme"),
        (
            r"\b(vssadmin|wbadmin)(\.exe)?\s+delete\b|\bwmic(\.exe)?\s[^;|\n]*\bshadowcopy\b[^;|\n]*\bdelete\b",
            "yedekleri silme",
        ),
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
            r"\b(Stop-Process|spps|taskkill|uninstall|kill\s+[-(])[^;|&\n]*[\s\"']doti(-pencere)?(\.exe)?(?![\w-])",
            "Doti'yi kapatma ya da kaldırma",
        ),
    ]
]
_STATEMENT = re.compile(r"(?:[^;\n|]|\|(?:\s*\n)?)+")
_LISTS_PROCESSES = re.compile(r"(\bGet-Process|\bgps|(?<!\w )\bps)\b", re.IGNORECASE)
_DOTI = re.compile(r"\bdoti(-pencere)?(\.exe)?(?![\w-])", re.IGNORECASE)
_KILLS = re.compile(
    r"\b(Stop-Process|spps|taskkill|kill)(?![\w-])"
    r"(?!(\s+(-Force|/f))?\s+(-Name|-Id|/im|/pid)\s+[\"']?\w)",  # adı yazılı başka bir program
    re.IGNORECASE,
)

_DELETE_TOOLS = {"rimraf", "rimraf.cmd", "del-cli"}
_DELETE_VERBS = _DELETE_TOOLS | {
    "remove-item", "ri", "rm", "rmdir", "rd", "del", "erase", "clear-content", "clc",
}  # fmt: skip
_LIST_VERBS = {"get-childitem", "gci", "dir", "ls"}
_PUSH_VERBS = {"pushd", "push-location"}
_CD_VERBS = {"cd", "chdir", "sl", "set-location"} | _PUSH_VERBS
# Python ve Node'da silen işlevin çağrısı ya da başka bir işleve verilişi: map(os.remove, ...)
_CODE_DELETE = re.compile(
    r"(rmtree|\bos\.(remove|rmdir|removedirs)|(rm|rmdir|unlink)Sync|\b(fs|fsp|promises)\.(rm|rmdir|unlink)|\.unlink)"
    r"(?=\s*[(),])",
    re.IGNORECASE,
)
# PowerShell'de $f.Delete(), (gci).Delete(), [IO.File]::Delete($f), $fso.DeleteFolder($f)
_METHOD = re.compile(
    r"(?P<owner>\s*(?:\[[\w.]+\]|[$(]).*?)(?P<static>::|\.)Delete(?P<kind>File|Folder|Directory)?\([\s(]*"
    r"(?P<target>\"[^\"]*\"|'[^']*'|\$[\w:.]+(?:\[[^\]]*\][\w.]*)?(?=\s*[,)]))?",
    re.IGNORECASE | re.DOTALL,
)
# gci X | % Delete, gci X | ForEach-Object -MemberName Delete
_DELETE_EACH = re.compile(r"\s*(?:%|foreach-object|foreach)\s+(?:-\w+[\s:]+)?[\"']?Delete\b", re.IGNORECASE)
_DELETES = re.compile(
    rf"(?<![\w-])({'|'.join(sorted(map(re.escape, _DELETE_VERBS)))}|robocopy)(?![\w-])|{_DELETE_EACH.pattern}"
    rf"|[.:]Delete\w*\(|{_CODE_DELETE.pattern}",
    re.IGNORECASE,
)
_CALL_TARGET = re.compile(r"\s*\(\s*r?(\"[^\"]+\"|'[^']+')")  # os.remove('a.txt'
_LISTS_HERE = re.compile(r"\b(listdir|scandir|cwd|getcwd|Path)\(\s*\)")
# os.environ['HOME'] kodun kendisidir; $HOME ve %APPDATA% yanındaki başka bir komutun olabilir.
_FINDS_HOME = re.compile(r"\bhome\(\)|\bhomedir\(|(?<![$:%])\b(USERPROFILE|HOMEPATH|HOME|(LOCAL)?APPDATA)\b")
_READS_INPUT = re.compile(r"\b(argv|stdin|environ|getenv|process\.env|args)\b|\binput\(")
_PICKS = re.compile(r"\*\.?\w|\w\*[\"']|endswith|\bsuffix\b|\bextname\b")  # görünen eleme: glob('*.tmp')
_WHOLE_FOLDER = re.compile(r"[*./\\]*[*.][*./\\]*")  # '.', './*', '**/*'
_MIRROR = re.compile(r"\brobocopy\b.*[\s\"',]/(mir|purge)\b", re.IGNORECASE)
# Terminalde görünmeyen ya da satırı bölen karakterler: onay penceresi ile çalışan komut farklı olmasın.
_HIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]|\r(?!\n)")
_SPLAT = re.compile(r"@\w+$")
_PIPE_ITEM = re.compile(r"[\"']?\$(_|PSItem)\b", re.IGNORECASE)
_FILTERS = {"where-object", "where", "?", "if"}
_VALUE_SWITCH = re.compile(r"-(filter|include|exclude|erroraction|ea|stream|depth)$", re.IGNORECASE)
_USER_FOLDER = "kullanıcı klasörünü toplu silme"
_UNKNOWN = "hedefi belli olmayan silme"
_UNKNOWN_TARGET = f"{_UNKNOWN} (yolu değişken kullanmadan, açıkça yaz)"
_TOKEN = re.compile(r"\"(?:[^\"`]|`.)*\"|'(?:[^']|'')*'|(?:(?<!\S)[\d*])?>>?|[^\s\"',()>]+")
_REDIRECT = re.compile(r"[\d*]?>>?")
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
_DYNAMIC = re.compile(r"\$[\w{(?^$\\/]|^\$$|%\w+%|%%?~|%%?[a-zA-Z]\b|%[*\d](?![\w ])|`|::")
_QUOTED = re.compile(r"\"((?:[^\"`]|`.)*)\"|'((?:[^']|'')*)'")
_BARE_PATH = re.compile(r"(?:[a-zA-Z]:|~|\$\{?HOME\}?|\$\{?env:\w+\}?|%\w+%)[\\/][^\s\"',;)]*", re.IGNORECASE)
_WRAPPERS = {"cmd", "powershell", "pwsh", "start", "start-process", "saps", "sudo", "iex"}
_SHELLS = {"cmd", "powershell", "pwsh", "bash", "sh", "iex", "invoke-expression"}
_INTERPRETERS = {"python", "python3", "py", "node"}
_RUNS_TEXT = re.compile(
    rf"(?<![\w-])({'|'.join(sorted(_SHELLS | _INTERPRETERS))})(\.exe)?(?![\w-])|\.(ps1|bat|cmd)\b",
    re.IGNORECASE,
)
_SPEAKERS = {"git", "gh", "write-host"}  # tırnaklı metni çalıştırmaz, başka komuta da vermez
_LAUNCHERS = _WRAPPERS | _SHELLS | _INTERPRETERS | {"uv", "uvx", "tool", "run"}
# Ardından program değil, seçeneğin değeri gelir: uv run --python 3.12 doti
_VALUE_OPTION = re.compile(
    r"--(python|with|extra|group|package|directory|project|from|env-file|index-url)|-[pxw]|/d"
    r"|-(windowstyle|verb|workingdirectory|executionpolicy|ep)",
    re.IGNORECASE,
)
_OWN_RM = {"aws", "docker", "git", "npm", "pnpm", "podman", "yarn"}  # rm alt komutu dosya yolu istemeyebilir
_BODY = re.compile(r"^\s*(function|filter)\b|=\s*$", re.IGNORECASE)  # ardından gelen blok sonra çalışır
_STATEMENTS = {"if", "foreach", "for", "while", "do", "switch", "try"}
_WILDCARD_ALL = re.compile(r"(^|[\\/])(\*\*[\\/])*\?*\*[*?]*(\.\*)?$")
# \\.\C:\x, \\?\C:\x ve \\localhost\c$\x sürücünün başka yazılışlarıdır.
_DRIVE_ALIAS = re.compile(r"^\\\\(?:[.?]\\(?:UNC\\[^\\]+\\)?|[^\\]+\\)([a-z])[:$](?:\\|$)", re.IGNORECASE)
_MAX_DEPTH = 3  # tırnak içindeki tırnaklara bu kadar inilir
# Daha çok klasör ya da metin taşıyan komutu tek tek izlemek arayüzü bekletirdi; kullanıcıya sorulur.
_MAX_FOLDERS, _MAX_TEXTS = 20, 200
_WORKDIR = re.compile(r"\s-WorkingDirectory[\s:]+(\"[^\"]*\"|'[^']*'|\S+)", re.IGNORECASE)
_FORFILES_FOLDER = re.compile(r"\s/p\s+(\"[^\"]*\"|\S+)", re.IGNORECASE)
_FORFILES_FILTER = re.compile(r"\s/(d|m(?!\s+\"?\*(\.\*)?[\s\"]))\s", re.IGNORECASE)
_MAX_OPTIONS = 20  # bir programın adından sonra atlanan seçenek
_ENDS_WITH_ALL = re.compile(r"(^|[\\/\"'])\?*\*[*?]*(\.\*)?[\"']?$")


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


_TOO_MUCH = Block("tek tek izlenemeyecek kadar çok klasör ya da metin", hard=False)


def _worst(blocks: Iterable[Block]) -> Block | None:
    return max(blocks, key=lambda b: b.hard, default=None)


_MOVES = re.compile(r"(?<![\w-])(?:move-item|mi|move|mv|rename-item|rni|ren|rename)(?![\w-])", re.I)

_OWN_CODE = "Doti'nin kendi programını değiştirme"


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
                return "Doti'nin kendi dosyalarını silme"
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
            return "Doti'nin kendi ayarlarını değiştirme"
        if self.touches_own_code(p):
            return _OWN_CODE
        if _is_within(p, self.system[0]):
            return "Windows klasörünü değiştirme"
        return None

    def touches_own_data(self, path: Path | str) -> bool:
        return _is_within(_norm(path), self.own_data)

    def touches_own_code(self, path: Path | str) -> bool:
        return self.own_code is not None and _is_within(_norm(path), self.own_code)

    def holds_own_data(self, path: Path | str) -> bool:
        """``%LOCALAPPDATA%\\Doti``: taşınırsa ya da adı değişirse kayıtlı izin kuralları da gider."""
        parent = self.own_data.rpartition("\\")[0]
        return parent.endswith("\\doti") and _norm(path) == parent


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
    text = re.sub(r"^\$\{?PWD(\.Path)?\}?(?=$|[\\/])", ".", text, flags=re.I)
    text = re.sub(r"^(Microsoft\.PowerShell\.Core\\)?FileSystem::", "", text, flags=re.I)
    text = re.sub(r"^/(?:mnt/(?=[a-z](?:/|$))|(?=[a-z]/))([a-z])", r"\1:", text, flags=re.I)  # WSL, Git Bash
    return None if _DYNAMIC.search(text) else text


def _verb(token: str) -> str:
    name = token.strip("\"'&.").replace("/", "\\").rsplit("\\", 1)[-1].casefold()
    return re.sub(r"\.exe$|(?<=\w)@[\w.]+$", "", name)  # rimraf@5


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


_ARG = r"(\"[^\"$]*\"|'[^'$]*'|[^\s\"'$();|,]+)"
_JOIN_PATH = re.compile(
    rf"(\(\s*)?\bJoin-Path\s+(?:-Path\s+)?(\"[^\"]*\"|'[^']*'|[^\s\"'();|,]+)\s+(?:-ChildPath\s+)?{_ARG}(?(1)\s*\))",
    re.IGNORECASE,
)
_VALUE = re.compile(
    r"\$(\w+)\s*\+?=\s*(@\{[^{}]*\}|@?\([^()]*\)|(?:(?:\"[^\"]*\"|'[^']*')(?:\s*,\s*)?)+)", re.IGNORECASE
)
_USE = re.compile(r"(?<![\w@$\"'])([@$])(\w+)\b(?!\s*\+?=|[\w.:\[(\\/])")


def _open_shorthand(command: str) -> str:
    """Hedefi saklayan kısa yazılışları açar: ``rd/s/q``, ``Join-Path A B``, ``@secenekler``."""

    def join(match: re.Match[str]) -> str:
        quote = next((part[0] for part in match.group(2, 3) if part[0] in "\"'"), "")
        return quote + "\\".join(part.strip("\"'") for part in match.group(2, 3)) + quote

    def use(match: re.Match[str]) -> str:
        value = values.get(match[2].casefold(), "")
        if not value or (match[1] == "$" and not re.search(r"/(mir|purge)\b", value, re.I)):
            return match[0]
        if "@{" in value:  # @{ Path = "x"; Recurse = $true } → -Path:"x" -Recurse:$true
            return " ".join(f"-{k}:{v.strip()}" for k, v in re.findall(r"(\w+)\s*=\s*([^;\n}]+)", value))
        return re.sub(r"@?\(|\)", " ", value).replace("\n", ",")

    command = re.sub(r"(?<![\w-])(rd|rmdir|del|erase)(?=/[a-z]\b)", r"\1 ", command, flags=re.I)
    command = _JOIN_PATH.sub(join, command)
    values: dict[str, str] = {}
    for name, value in _VALUE.findall(command):
        values[name.casefold()] = f"{values.get(name.casefold(), '')} {value}"
    opened = _USE.sub(use, command) if values else command
    return opened if len(opened) < 100_000 else command


def _stages(command: str) -> list[tuple[str, str]]:
    """Komutu boru, satır ve blok sınırlarından böler. Her parçanın yanında önündeki ayraç durur."""
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    before, quote, opened, i = ";", "", 0, 0
    parens = [0]  # her blokta açık duran parantez sayısı
    while i < len(command):
        ch = command[i]
        if ch == "`" and quote != "'":  # "5`" disk": kaçışlı tırnak metni bitirmez
            buf.append(command[i : i + 2])
            i += 2
            continue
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
    if parens and _verb(text.lstrip("@( ").partition(" ")[0]) not in _CD_VERBS:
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
        elif not re.fullmatch(r"(/[a-z](:\S+)?)+", token, re.IGNORECASE):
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


class _Folders:
    """``cd``, ``D:``, ``pushd`` ve ``popd`` ile sırayla geçilen klasörler; önceden bilinemeyen ``None``."""

    def __init__(self, start: Path) -> None:
        self.visited: list[Path | None] = [start]
        self._pushed: list[Path | None] = []

    @property
    def here(self) -> Path | None:
        return self.visited[-1]

    def follow(self, text: str) -> bool:
        """Parça klasör değiştiriyorsa yeni klasöre geçer."""
        first = _TOKEN.search(text)
        verb = _verb(first[0]) if first else ""
        if verb in ("popd", "pop-location"):
            self.visited.append(self._pushed.pop() if self._pushed else self.here)
        elif verb in _CD_VERBS:
            self._pushed += [self.here] if verb in _PUSH_VERBS else []
            self.visited.append(_moved(text, self.here))
        elif re.fullmatch(r"\s*[a-zA-Z]:\s*", text):
            self.visited.append(_moved(f"cd {text}", self.here))
        else:
            return False
        return True


def _mirror_targets(text: str) -> list[str]:
    """robocopy /MIR'in sildiği yer hedef klasördür; kaynağı yalnızca /MOV ve /MOVE siler."""
    if not _MIRROR.search(text):
        return []
    tokens = _TOKEN.findall(text)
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


@dataclass(frozen=True, slots=True)
class _Text:
    """Komuttaki tırnaklı metin ya da işlev gövdesi: nerede, ne zaman çalışabilir?"""

    text: str
    first: int  # çalışabileceği ilk klasörün sırası
    stays: bool = False  # yalnızca o klasörde çalışır: cmd /c "..."
    said: bool = False  # yalnızca yazılır: git commit -m "..."
    maybe: tuple[Path, ...] = ()  # cd başarısız olduysa bulunulan klasörler


class _DeleteCheck:
    """Komutu baştan sona izler: hangi klasördeyiz, boru hattına hangi yol girdi, silme neyi siliyor."""

    def __init__(self, here: Path, paths: ProtectedPaths, nested: bool = False) -> None:
        self.folders = _Folders(here)
        self.maybe: tuple[Path, ...] = ()  # cd edilen klasör yoksa hâlâ içinde olunan klasörler
        self.unnamed = False  # $x.Delete() var, $x bilinmiyor: komutta yazılı her yol olabilir
        self.past = ""  # komutun şimdiye kadar izlenen kısmı
        self.paths = paths
        self.nested = nested  # tırnak içindeki komut: tek tırnaktaki $x'i dış komut açmış olabilir
        self.flow = _Flow()
        self.lists: dict[str, _Flow] = {}  # değişkenlerdeki listeler
        self.texts: list[_Text] = []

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
                    self.texts.append(_Text("".join(parts[body:])[1:], len(self.folders.visited)))
            elif before == ";":
                self.flow = outer[-1][0].copy() if outer else _Flow()
            parts.append(before + text)
            previous = text if text.strip() else previous
            found = self._stage(text, starts=before != "|")
            self.past += text.casefold()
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
        body = text[assign.end() :] if assign else text
        method = _METHOD.match(body)
        named = method and (method["kind"] or method["static"] == "::")  # hedefi ayraç içinde yazılı
        tokens = _TOKEN.findall(method["owner"] if method and not named else body)
        if not tokens:
            return None
        if tokens[0] == "@" and len(tokens) > 1:  # @(gci)
            tokens = tokens[1:]
        verbs = [_verb(t) for t in tokens]
        self._keep_texts(text, verbs)
        verb = verbs[0]
        deletes = [i for i, v in enumerate(verbs) if v in _DELETE_VERBS]
        values, filtered = _arguments(tokens[(deletes[0] if deletes else 0) + 1 :])
        if starts and not any(map(_PIPE_ITEM.match, tokens)):  # dış blokta akan listeyle ilgisi yok
            lists_here = verb in _LIST_VERBS and not values
            if assign or lists_here or tokens[0][0] == "$":
                # Koşul altında tek tek eklenen (+=), seçilmiş demektir.
                kept = assign[3] if assign else lists_here
                self.flow = _Flow(["."] if lists_here else [], filtered=bool(kept) and self.flow.filtered)
        self.flow.filtered |= filtered or verb in _FILTERS
        found = None
        if self._follow(text):
            pass
        elif method and named:
            rest = [t for t in _TOKEN.findall(body[method.end() :]) if t[0] in "\"'"]
            found = self._judge(lambda: self._delete_by_name(method["target"], rest))
        elif _DELETE_EACH.match(text):
            found = self._judge(lambda: _worst(self._piped(self.flow)))
        elif "forfiles" in verbs and _DELETES.search(text):
            # /p klasöründeki her öğe için çalışır: gci X | % { del $_ }
            folder = _FORFILES_FOLDER.search(text)
            listed = _Flow([folder[1] if folder else "."], filtered=bool(_FORFILES_FILTER.search(text)))
            found = self._judge(lambda: _worst(self._piped(listed)))
        elif deletes:
            # rimraf $d: değer bilinmiyorsa içinde bulunulan klasör de olabilir
            unknown = _Flow(["."], unknown=True) if verbs[deletes[0]] in _DELETE_TOOLS else None
            direct, own_rm = deletes[0] == 0, verb in _OWN_RM
            found = self._judge(lambda: self._delete(values, filtered, direct, own_rm, unknown))
        elif targets := _mirror_targets(text):
            found = self._judge(lambda: self._mirror(targets))
        else:
            self._collect(tokens[0], values, assigned=assign is not None)
            if method:
                self.flow.unknown |= not self.flow.source
                found = self._judge(lambda: _worst(self._piped(self.flow)))
        self.unnamed |= bool(method and found and found.unknown)
        if assign:
            name = (assign[1] or assign[2]).casefold()
            if assign[3] and name in self.lists:
                self.flow.add(self.lists[name])
            self.lists[name] = self.flow  # boru hattı sürerse aynı liste güncellenir
        self.flow.piped = True
        return found

    def _keep_texts(self, text: str, verbs: list[str]) -> None:
        """Tırnaklı metinleri, çalışabilecekleri yerle birlikte ayırır."""
        literals = _literals(text)
        shell = not _SHELLS.isdisjoint(verbs)
        if shell and re.search(r"\s\"[^\s\"][^\"]*\s\"[^\s\"]", text):
            # cmd /c "rd /s /q "C:\x"": iç tırnak dışı kapatır, program ise hepsini tek metin olarak alır
            literals.append(text[text.index('"') :].replace('"', ""))
        # cmd /c "..." hemen çalışır; değişken ya da .bat sonra, başka bir klasörde de çalışabilir.
        stays = shell or not _INTERPRETERS.isdisjoint(verbs)
        here = self.folders.here
        if workdir := _WORKDIR.search(text):
            self.folders.visited.append(_moved(f"cd {workdir[1]}", here))
        first = len(self.folders.visited) - 1
        said = verbs[0] in _SPEAKERS
        self.texts += [_Text(literal, first, stays or said, said, self.maybe) for literal in literals]
        if workdir:
            self.folders.visited.append(here)

    def _follow(self, text: str) -> bool:
        before = self.folders.here
        known = {folder for folder in self.folders.visited if folder}
        if not self.folders.follow(text):
            return False
        here = self.folders.here
        # Adı daha önce geçen klasörü (mkdir x; cd x) komut kendisi oluşturmuştur. Ağ yolu bekletirdi.
        exists = here in known or not here or here.drive.startswith("\\") or os.path.isdir(here)
        created = here and here.name.casefold() in self.past
        if exists or created:
            self.maybe = ()
        elif before and before not in self.maybe and self.paths.why_not_delete(before):
            self.maybe += (before,)
        return True

    def _judge(self, check: Callable[[], Block | None]) -> Block | None:
        """``cd`` edilen klasör yoksa komut önceki klasörde sürer: silme orası için de sorulur."""
        found = check()
        for folder in () if found else self.maybe:
            self.folders.visited.append(folder)
            block = check()
            self.folders.visited.pop()
            found = found or (Block(block.reason, hard=False) if block else None)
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
        return _check_target(token, self.folders.here, self.paths, literal and not self.nested)

    def _delete(
        self,
        values: list[str],
        filtered: bool = False,
        implicit: bool = False,
        own_rm: bool = False,
        unknown: _Flow | None = None,
    ) -> Block | None:
        """``unknown`` verilmişse hedefteki değişkenin değeri aranır, bulunamazsa o liste sayılır."""
        own = [v for v in values if not _PIPE_ITEM.match(v) and not _SPLAT.match(v)]
        blocks: list[Block | None] = []
        for value in own:
            if unknown and value[0] == "$" and _expand(value) is None:
                known = self._known(value)
                blocks += self._piped(known if known and (known.source or known.unknown) else unknown)
                continue
            block = self._check(value, literal=implicit)
            # Klasör\\* -Include *.tmp: elenmiş liste gibi, kararı kullanıcı verir.
            chosen = filtered and _ENDS_WITH_ALL.search(value)
            keep = block is None or chosen or block.reason == _UNKNOWN
            blocks.append(block if keep else Block(block.reason))
        if any(map(_PIPE_ITEM.match, values)) or (not own and implicit):
            if self.flow.piped:
                blocks += self._piped(self.flow)
            else:
                blocks.append(Block(_UNKNOWN_TARGET) if values else self._check("."))
        return _worst(b for b in blocks if b and not (own_rm and b.unknown))

    def _delete_by_name(self, target: str | None, rest: list[str]) -> Block | None:
        """``[IO.File]::Delete(...)``: hedef bir ifadeyse içindeki yazılı yollara bakılır, gerisi sorulur."""
        if target:
            return self._delete([target], unknown=_Flow(unknown=True))
        return _worst(self._piped(_Flow(rest, unknown=True)))

    def _piped(self, flow: _Flow) -> list[Block]:
        source = [s for s in flow.source if not _PIPE_ITEM.match(s)]
        if flow.unknown:
            return [Block(_UNKNOWN, hard=False), *self._check_listed(source, flow.filtered)]
        # Elenmemiş bir liste klasörün tamamıdır; elenmişse kararı kullanıcı verir.
        return self._check_listed(source or ["."], flow.filtered)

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

    def check_code(self, code: str) -> Block | None:
        """Python ve Node: ``os.remove('a')`` adıyla, ``os.remove(f)`` koddaki yollarla denetlenir."""
        if not (self.nested or self.unnamed or _READS_INPUT.search(code)):
            # Yandaki komutun yolu kodu ilgilendirmez: dir C:\Windows; python -c "..."
            code = "\n".join(text for _, text in _stages(code) if _CODE_DELETE.search(text))
        calls = [_CALL_TARGET.match(code, call.end()) for call in _CODE_DELETE.finditer(code)]
        if not calls and not self.unnamed:
            return None
        named = [self._check(target) for target in {call[1] for call in calls if call}]
        blocks = [b if b.reason == _UNKNOWN else Block(b.reason) for b in named if b]
        if all(calls) and not self.unnamed:
            return _worst(blocks)
        if self.folders.here is None or _FINDS_HOME.search(code):  # Path.home() / 'Desktop'
            blocks.append(Block(_UNKNOWN, hard=False))
        words = [a or b for a, b in _QUOTED.findall(code)]
        if calls and (not words or _LISTS_HERE.search(code)):
            words.append(".")
        picks = not self.unnamed and _PICKS.search(code) is not None  # başka bir komutun elemesi sayılmaz
        for word in dict.fromkeys(words + _BARE_PATH.findall(code)):
            whole = _WHOLE_FOLDER.fullmatch(word) is not None
            if not word.strip("\\/") or (whole and picks) or not (block := self._check(word)):
                continue
            if whole or re.match(r"[a-zA-Z]:|[\\/~%$]", word):
                blocks.append(Block(block.reason, hard=block.hard or not picks))
            elif not block.unknown:
                blocks.append(Block(block.reason, hard=False))
        return _worst(blocks)


def _kills_doti(command: str) -> bool:
    """``Get-Process doti | Stop-Process`` ya da ``$p = Get-Process doti``, sonra ``$p.Kill()``."""
    for statement in _STATEMENT.finditer(command):
        listed = _LISTS_PROCESSES.search(command, *statement.span())
        if listed and (name := _DOTI.search(command, listed.end(), statement.end())):
            return _KILLS.search(command, name.end()) is not None
    return False


def _runs_doti(command: str) -> bool:
    """doti program olarak mı çalışıyor? Klasör adı ya da metin olarak geçmesi serbesttir."""
    for _, text in _stages(command):
        words = [re.sub(r"[\"']|^[$@]?\(+", "", w) for w in _WORD.findall(_ASSIGN.sub("", text))]
        if not _SHELLS.isdisjoint(map(_verb, words)) and any(
            _runs_doti(a or b) for a, b in _QUOTED.findall(text)
        ):
            return True
        while words and (words[0][:1] in ("", "-", "/") or _verb(words[0]) in _LAUNCHERS):
            words = words[2 if _VALUE_OPTION.fullmatch(words[0]) else 1 :]
        if len(words) > 1 and _verb(words[0]).partition(".")[0] in (CONSOLE, WINDOW):
            return True
    return False


def check_command(command: str, cwd: Path, paths: ProtectedPaths, _depth: int = 0) -> Block | None:
    """Komut her modda yasaksa ya da her modda sorulması gerekiyorsa nedeni."""
    if _depth == 0 and _HIDDEN.search(command):
        return Block("görünmeyen denetim karakteri taşıyan komut")
    plain = _plain(command).replace("^", "") if _depth == 0 else _straight(command)
    unescaped = _open_shorthand(re.sub(r"`(?=[a-zA-Z])", "", plain))
    for pattern, why in _ALWAYS_BLOCKED:
        if pattern.search(unescaped):
            return Block(why)
    if _kills_doti(unescaped):
        return Block("Doti'yi kapatma ya da kaldırma")
    if _depth == 0 and _runs_doti(unescaped):
        return Block("Doti'nin kendini yönetmesi")
    if (
        paths.own_data in _norm_text(unescaped)
        or re.search(r"doti[\\/]+v3", unescaped, re.I)
        or paths.touches_own_data(cwd)
    ):
        return Block("Doti'nin kendi verisine dokunma")
    check = _DeleteCheck(cwd, paths, nested=_depth > 0)
    found = check.run(unescaped)
    if found and found.hard:
        return found
    mentioned = mentioned_paths(unescaped, cwd)
    if any(map(paths.touches_own_data, mentioned)) or (
        _MOVES.search(unescaped) and any(map(paths.holds_own_data, mentioned))
    ):
        return Block("Doti'nin kendi verisine dokunma")
    # Kaynaktan çalışırken değil: Doti'yi geliştiren, kendi deposunda komut çalıştırabilsin.
    if installed() and any(map(paths.touches_own_code, (cwd, *mentioned))) and not only_reads(command):
        return Block(_OWN_CODE)
    if (block := check.check_code(unescaped)) and block.hard:
        return block
    found = found or block
    if _depth == 0 and len(set(_visited(unescaped, cwd))) > _MAX_FOLDERS:
        found = found or _TOO_MUCH
    return _check_texts(check, unescaped, cwd, paths, _depth, found)


def _check_texts(
    check: _DeleteCheck, command: str, cwd: Path, paths: ProtectedPaths, depth: int, found: Block | None
) -> Block | None:
    """Tırnaklı metinleri, çalışabilecekleri klasörlerde ayrı birer komut gibi denetler."""
    visited = check.folders.visited
    seen = {item.text for item in check.texts}
    rest = [_Text(text, len(visited) - 1, stays=True) for text in _literals(command) if text not in seen]
    texts = [t for t in check.texts + rest if re.search(r"[\s(]", t.text) and _DELETES.search(t.text)]
    # PowerShell'e giden metinde # açıklamadır, cmd'ye gidende değildir: iki hali de denetlenir.
    texts = list(dict.fromkeys(form for t in texts for form in (t, replace(t, text=_plain(t.text)))))
    if depth == _MAX_DEPTH or not texts:
        return found
    if len(texts) > _MAX_TEXTS:
        texts, found = texts[:_MAX_TEXTS], found or _TOO_MUCH
    many = sum(1 if t.stays else len(visited) - t.first for t in texts) > _MAX_TEXTS
    for item in texts:
        folders = visited[item.first : item.first + 1 if item.stays else None]
        if len(set(folders)) > _MAX_FOLDERS or (many and len(set(folders)) > 2):
            folders, found = [folders[0], folders[-1]], found or _TOO_MUCH
        for folder in dict.fromkeys([*folders, *(item.maybe if folders else ())]):
            block = check_command(item.text, folder or cwd, paths, depth + 1)
            if block and block.hard and not item.said and folder in (folders[0], folders[-1]):
                return block
            found = found or (Block(block.reason, hard=False) if block else None)
    return found


def _literals(text: str) -> list[str]:
    """Tırnaklı metinlerin içi; çift tırnakta ``$ ile `" kaçışı çözülür."""
    return [re.sub(r"`(.)", r"\1", a, flags=re.S) or b.replace("''", "'") for a, b in _QUOTED.findall(text)]


def _norm_text(text: str) -> str:
    return os.path.normcase(re.sub(r"[\\/]+", r"\\", text))


def _visited(command: str, cwd: Path, depth: int = 0) -> list[Path]:
    """Başlangıç klasörü ve komutun, tırnak içindekiyle birlikte, ``cd`` ile geçtiği klasörler."""
    walk = _Folders(cwd)
    folders: list[Path] = [cwd]
    for _, text in _stages(_plain(command)):
        if walk.follow(text):
            folders += [walk.here] if walk.here else []
        quoted = [t[1:-1] for t in _TOKEN.findall(text) if t[0] in "\"'" and " " in t]
        for inner in quoted if depth < _MAX_DEPTH else []:
            folders += _visited(inner, walk.here or cwd, depth + 1)[1:]
    return folders


def _words_in(command: str, depth: int = 0, runs: bool = True) -> set[str]:
    """``runs`` değilse metin bir programa gitmiyordur: ``/* CSS */`` içindeki ``/*`` joker sayılmaz."""
    command = _straight(command)
    words = set(_TOKEN.findall(command)) | set(_TOKEN.findall(re.sub(r"[;|&{}<>=]", " ", command)))
    runs = runs and (depth > 0 or _RUNS_TEXT.search(command) is not None)
    for word in list(words) if depth < _MAX_DEPTH else []:
        if word[0] in "\"'" and re.search(r"[\s\"']", word[1:-1]):
            words |= _words_in(word[1:-1], depth + 1, runs)
    return words if runs or depth == 0 else {word for word in words if word.strip("/\\*\"'")}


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
        words = [re.sub(r"[\"']", "", w).casefold() for w in _WORD.findall(_ASSIGN.sub("", piece))]
        out.add(" ".join(piece.split()).casefold())
        starts = [0] if words else []  # programın adı olabilecek sözcükler
        for start in starts:
            name = words[start].strip("&.").replace("/", "\\").rpartition("\\")[2]
            short = re.sub(r"\.(exe|cmd|bat|com|ps1)$", "", name)
            options = ("", "-", "/") if short in _WRAPPERS else ("-",)
            # Baştaki seçenekler ve onların değeri olabilecek sözcükler atlanır.
            for i in range(start + 1, min(len(words), start + _MAX_OPTIONS) + 1):
                out |= {" ".join([form, *words[i:]]) for form in (name, short)}
                if i == len(words):
                    break
                if short in _WRAPPERS and i not in starts and len(starts) < _MAX_OPTIONS:
                    starts.append(i)
                if words[i][:1] not in options and words[max(i - 1, start + 1)][:1] not in options:
                    break
    return out
