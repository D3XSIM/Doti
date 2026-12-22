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
from dataclasses import dataclass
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
        (r"(?<!\S)-e(nc|ncodedcommand|c)?\s+[A-Za-z0-9+/=]{16,}", "içeriği gizlenmiş (kodlanmış) komut"),
        (r"\bFromBase64String\b", "içeriği gizlenmiş (kodlanmış) komut"),
        (r"(?:^|[;|&\s\"'])neurox(\.exe)?\s", "NeuroX'in kendini yönetmesi"),
    ]
]

_DELETE_VERBS = {
    "remove-item", "ri", "rm", "rmdir", "rd", "del", "erase", "clear-content", "clc",
}  # fmt: skip
_CD_VERBS = {"cd", "chdir", "sl", "set-location", "pushd", "push-location"}
_CODE_DELETE = re.compile(
    r"rmtree|os\.(remove|unlink|rmdir)|\]::Delete\b|\.Delete\(|DeleteDirectory|DeleteFile"
    r"|FileSystem\.Delete|unlinkSync|rmSync|rimraf|robocopy\b.*\s/(mir|purge)\b",
    re.IGNORECASE,
)
# Terminalde görünmeyen ya da satırı bölen karakterler: onay penceresi ile çalışan komut farklı olmasın.
_HIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]|\r(?!\n)")
_PIPE_ITEM = re.compile(r"[\"']?\$(_|PSItem)\b", re.IGNORECASE)
_FILTERS = {"where-object", "where", "?", "if"}
_VALUE_SWITCH = re.compile(r"-(filter|include|exclude|erroraction|ea|stream)$", re.IGNORECASE)
_USER_FOLDER = "kullanıcı klasörünü toplu silme"
_UNKNOWN_TARGET = "hedefi belli olmayan silme (yolu değişken kullanmadan, açıkça yaz)"
_TOKEN = re.compile(r"\"(?:[^\"`]|`.)*\"|'(?:[^']|'')*'|[^\s\"',()]+")
_QUOTED = re.compile(r"\"((?:[^\"`]|`.)*)\"|'((?:[^']|'')*)'")
_BARE_PATH = re.compile(r"(?:[a-zA-Z]:|~|\$\{?HOME\}?|\$\{?env:\w+\}?|%\w+%)[\\/][^\s\"',;)]*", re.IGNORECASE)
_WRAPPERS = {"cmd", "powershell", "pwsh", "start", "start-process", "saps", "sudo", "iex"}
_WILDCARD_ALL = re.compile(r"[\\/](\*|\*\.\*)$")


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _is_within(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("\\") + "\\")


@dataclass(frozen=True, slots=True)
class Block:
    reason: str
    hard: bool = True  # değilse her modda kullanıcıya sorulur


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
    return None if any(mark in text for mark in ("$", "%", "`", "::")) else text


def _verb(token: str) -> str:
    name = token.strip("\"'&.").replace("/", "\\").rsplit("\\", 1)[-1].casefold()
    return name.removesuffix(".exe")


def _join(here: Path, text: str) -> Path:
    return here / (text + "\\" if re.fullmatch(r"[a-zA-Z]:", text) else text)


def _check_target(token: str, here: Path | None, paths: ProtectedPaths) -> Block | None:
    text = _expand(token)
    if text is None or (here is None and not re.match(r"[a-zA-Z]:[\\/]?", text)):
        return Block(_UNKNOWN_TARGET)
    text = "." if text in ("*", "*.*") else _WILDCARD_ALL.sub(r"\\", text)
    target = os.path.normpath(_join(here or Path("C:\\"), text))
    if re.search(r"[*?\[]", text):
        why = paths.why_not_delete_matching(target)
        return Block(why) if why else None
    with suppress(OSError, ValueError):
        target = os.path.realpath(target)
    if why := paths.why_not_delete(target):
        return Block(why, hard=why != _USER_FOLDER or not paths.is_only_user_folder(target))
    return None


def _stages(command: str) -> list[tuple[str, str]]:
    """Komutu boru, satır ve blok sınırlarından böler. Her parçanın yanında önündeki ayraç durur."""
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    before, quote, opened, i = ";", "", 0, 0
    while i < len(command):
        ch = command[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote, opened = ch, i
        elif ch in "|;\n{}&":
            out.append((before, "".join(buf)))
            buf = []
            double = ch in "&|" and command[i : i + 2] == ch * 2
            before = ";" if double or ch == "\n" else ch
            i += 2 if double else 1
            continue
        buf.append(ch)
        i += 1
    if quote:  # kapanmamış tırnak (Ali'nin) komutun geri kalanını saklamasın
        return _stages(command[:opened] + " " + command[opened + 1 :])
    out.append((before, "".join(buf)))
    return out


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
        if token.startswith("-"):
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


class _DeleteCheck:
    """Komutu baştan sona izler: hangi klasördeyiz, boru hattına hangi yol girdi, silme neyi siliyor."""

    def __init__(self, here: Path, paths: ProtectedPaths) -> None:
        self.here: Path | None = here
        self.paths = paths
        self.source: list[str] = []
        self.piped = self.filtered = False

    def run(self, command: str) -> Block | None:
        soft: Block | None = None
        outer: list[tuple[list[str], bool, bool]] = []
        for before, text in _stages(command):
            if before == "{":
                outer.append((list(self.source), self.piped, self.filtered))
            elif before == "}" and outer:
                self.source, self.piped, self.filtered = outer.pop()
            elif before == ";":
                source, self.piped, self.filtered = outer[-1] if outer else ([], False, False)
                self.source = list(source)
            if tokens := _TOKEN.findall(text):
                found = self._stage(tokens)
                if found and found.hard:
                    return found
                soft = soft or found
        return soft

    def _stage(self, tokens: list[str]) -> Block | None:
        verb = _verb(tokens[0])
        deletes = [i for i, t in enumerate(tokens) if _verb(t) in _DELETE_VERBS]
        values, filtered = _arguments(tokens[(deletes[0] if deletes else 0) + 1 :])
        self.filtered = self.filtered or filtered or verb in _FILTERS
        found = None
        if verb in _CD_VERBS:
            target = _expand(values[0]) if values else str(Path.home())
            absolute = target and re.match(r"[a-zA-Z]:", target)
            known = target if absolute or self.here else None
            self.here = Path(os.path.normpath(_join(self.here or Path("C:\\"), known))) if known else None
        elif deletes:
            found = self._delete(values, implicit=deletes[0] == 0)
        else:
            self.source += [t for t in tokens[:1] if t[0] in "\"'"] + values
        self.piped = True
        return found

    def _delete(self, values: list[str], implicit: bool) -> Block | None:
        own = [v for v in values if not _PIPE_ITEM.match(v) and _verb(v) not in _DELETE_VERBS]
        blocks = [_check_target(v, self.here, self.paths) for v in own]
        if len(own) < len(values) or (not own and implicit):
            if self.piped:
                source = [s for s in self.source if not _PIPE_ITEM.match(s)] or ["."]
                piped = [_check_target(s, self.here, self.paths) for s in source]
                # Elenmemiş bir liste klasörün tamamıdır; elenmişse kararı kullanıcı verir.
                blocks += [b if b is None or self.filtered else Block(b.reason) for b in piped]
            else:
                blocks.append(Block(_UNKNOWN_TARGET) if values else _check_target(".", self.here, self.paths))
        blocks[: len(own)] = [b and Block(b.reason) for b in blocks[: len(own)]]
        found = [b for b in blocks if b]
        return next((b for b in found if b.hard), found[0] if found else None)


def check_command(command: str, cwd: Path, paths: ProtectedPaths, _depth: int = 0) -> Block | None:
    """Komut her modda yasaksa ya da her modda sorulması gerekiyorsa nedeni."""
    if _depth == 0 and _HIDDEN.search(command):
        return Block("görünmeyen denetim karakteri taşıyan komut")
    plain = command.replace("\r\n", "\n")
    if _depth == 0:
        plain = plain.replace("`\n", " ").replace("^", "")
    unescaped = re.sub(r"`(?=[a-zA-Z])", "", plain)
    for pattern, why in _ALWAYS_BLOCKED:
        if pattern.search(unescaped):
            return Block(why)
    if (
        paths.own_data in _norm_text(unescaped)
        or re.search(r"neurox[\\/]+v3", unescaped, re.I)
        or paths.touches_own_data(cwd)
    ):
        return Block("NeuroX'in kendi verisine dokunma")
    check = _DeleteCheck(cwd, paths)
    found = check.run(unescaped)
    if found and found.hard:
        return found
    here = check.here or cwd
    if any(paths.touches_own_data(p) for base in {cwd, here} for p in mentioned_paths(unescaped, base)):
        return Block("NeuroX'in kendi verisine dokunma")
    literals = [a or b for a, b in _QUOTED.findall(unescaped)]
    if _CODE_DELETE.search(unescaped):
        for word in literals + _BARE_PATH.findall(unescaped):
            if re.match(r"([a-zA-Z]:|[\\/~%$])", word) and (block := _check_target(word, here, paths)):
                return Block(block.reason)
    if _depth < 3:
        for literal in literals:
            if " " in literal and (block := check_command(literal, here, paths, _depth + 1)):
                if block.hard:
                    return block
                found = found or block
    return found


def _norm_text(text: str) -> str:
    return os.path.normcase(re.sub(r"[\\/]+", r"\\", text))


def mentioned_paths(command: str, cwd: Path) -> list[str]:
    """Komutta adı geçen, çözülebilen her şeyin mutlak yolu. Yol olmayan sözcükler de çıkar; zararsızdır."""
    words = set(_TOKEN.findall(command)) | set(_TOKEN.findall(re.sub(r"[;|&{}<>=]", " ", command)))
    found = []
    for word in words:
        if word[0] in "\"'" and " " in word:
            found += mentioned_paths(word[1:-1], cwd)
        text = _expand(re.sub(r"^-\w+:", "", word))
        if text and not text.startswith("-"):
            found.append(_norm(_join(cwd, text)))
    return found


def is_compound(command: str) -> bool:
    """Birden çok iş yapan ya da değeri çalışırken belli olan komut; joker kuralla izin verilmez."""
    return bool(re.search(r"[;|&<>\n\r`$(){}]", command))


def spellings(command: str) -> set[str]:
    """Reddetme kuralının deneneceği biçimler: ``cmd /c git.exe -C x push`` içinde ``git push`` da var."""
    pieces = [command, *re.split(r"[;|&\n\r{}()]+", command)]
    pieces += [a or b for a, b in _QUOTED.findall(command)]
    out: set[str] = set()
    for piece in pieces:
        words = [w.strip("\"'") for w in piece.split()]
        out.add(" ".join(piece.split()).casefold())
        while words:
            verb, rest = _verb(words[0]), [w.casefold() for w in words[1:]]
            for i in range(len(rest) + 1):
                # Baştaki seçenekler ve onların değeri olabilecek sözcükler atlanır.
                out.add(" ".join([verb, *rest[i:]]))
                if i < len(rest) and not rest[i].startswith("-") and not rest[max(i - 1, 0)].startswith("-"):
                    break
            words = words[1:] if verb in _WRAPPERS else []
            while words and words[0].startswith(("-", "/")):
                words = words[1:]
    return out
