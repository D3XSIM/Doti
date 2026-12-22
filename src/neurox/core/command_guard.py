"""Hiçbir modda çalışmaması gereken komutları tanır.

Bu bir güvenlik duvarı değil, emniyet kemeridir: PowerShell'de aynı işi gizlemenin sonsuz yolu
var. Amaç, yanılan bir modelin diski ya da kullanıcı klasörünü silmesini önlemek. Asıl koruma
komutları kullanıcıya sormaktır.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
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
_TOKEN = re.compile(r"\"(?:[^\"`]|`.)*\"|'(?:[^']|'')*'|[^\s\"',()]+")
_QUOTED = re.compile(r"\"((?:[^\"`]|`.)*)\"|'((?:[^']|'')*)'")
_WILDCARD_ALL = re.compile(r"[\\/](\*|\*\.\*)$")


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _is_within(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("\\") + "\\")


class ProtectedPaths:
    """Toplu silinemeyecek klasörler: sürücü kökü, Windows, kullanıcı klasörü ve ana klasörleri."""

    def __init__(self, own_data: Path, extra: Iterable[Path] = ()) -> None:
        env = os.environ
        self.system = [
            _norm(p) for p in (env.get("SystemRoot", r"C:\Windows"), env.get("ProgramData")) if p
        ] + [_norm(p) for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432") if (p := env.get(k))]
        home = Path.home()
        self.whole = [_norm(p) for p in (home, home / "AppData", *extra)]
        self.whole += [_norm(p) for k in ("APPDATA", "LOCALAPPDATA", "OneDrive") if (p := env.get(k))]
        self.own_data = _norm(own_data)

    def why_not_delete(self, path: Path | str) -> str | None:
        p = _norm(path)
        if len(os.path.splitdrive(p)[1].strip("\\")) == 0:
            return "sürücünün tamamını silme"
        for root in self.system:
            if _is_within(p, root) or _is_within(root, p):
                return "Windows veya program dosyalarını silme"
        for root in self.whole:
            if _is_within(root, p):
                return "kullanıcı klasörünü toplu silme"
        if _is_within(p, self.own_data) or _is_within(self.own_data, p):
            return "NeuroX'in kendi verisini silme"
        return None

    def why_not_write(self, path: Path | str) -> str | None:
        p = _norm(path)
        if _is_within(p, self.own_data):
            return "NeuroX'in kendi ayarlarını değiştirme"
        if _is_within(p, self.system[0]):
            return "Windows klasörünü değiştirme"
        return None


def _expand(token: str) -> str | None:
    """Ortam değişkenlerini açar; bilinmeyen bir değişken kalırsa ``None``."""
    text = token.strip()
    if text[:1] in "\"'" and text[-1:] == text[:1]:
        text = text[1:-1]
    text = re.sub(r"\$\{?env:(\w+(?:\(x86\))?)\}?", lambda m: os.environ.get(m[1], m[0]), text, flags=re.I)
    text = re.sub(r"%(\w+(?:\(x86\))?)%", lambda m: os.environ.get(m[1], m[0]), text)
    text = re.sub(r"\$\{?HOME\}?(?=$|[\\/])", lambda _: str(Path.home()), text, flags=re.I)
    if text == "~" or text.startswith(("~\\", "~/")):
        text = str(Path.home()) + text[1:]
    text = re.sub(r"^(Microsoft\.PowerShell\.Core\\)?FileSystem::", "", text, flags=re.I)
    return None if "$" in text or "%" in text or "`" in text else text


def _verb(token: str) -> str:
    name = token.strip("\"'&.").replace("/", "\\").rsplit("\\", 1)[-1].casefold()
    return name.removesuffix(".exe")


def _check_target(token: str, cwd: Path, paths: ProtectedPaths) -> str | None:
    text = _expand(token)
    if text is None:
        return "hedefi belli olmayan silme (yolu değişken kullanmadan, açıkça yaz)"
    wildcard = text in ("*", "*.*") or bool(_WILDCARD_ALL.search(text))
    text = "." if text in ("*", "*.*") else _WILDCARD_ALL.sub(r"\\", text)
    if re.fullmatch(r"[a-zA-Z]:", text):
        text += "\\"
    if "*" in text or "?" in text:
        # C:\Us*rs gibi: joker karakterden önceki klasöre bak.
        head = re.split(r"[*?\[]", text, maxsplit=1)[0]
        parent = head.rsplit("\\", 1)[0] if "\\" in head else "."
        full = Path(os.path.normpath(cwd / (parent + "\\")))
        why = paths.why_not_delete(full)
        return why if why and why != "kullanıcı klasörünü toplu silme" else None
    try:
        full = Path(os.path.realpath(cwd / text))
    except (OSError, ValueError):
        full = cwd / text
    why = paths.why_not_delete(full)
    if why and wildcard:
        return why
    return why


def _statements(command: str) -> list[str]:
    """``;``, ``&&``, ``||`` ve satır sonundan böler; boru hattı tek parça kalır."""
    out, buf, quote, i = [], [], "", 0
    while i < len(command):
        ch = command[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch in ";\n{}" or (ch in "&|" and command[i : i + 2] == ch * 2):
            out.append("".join(buf))
            buf = []
            i += 2 if ch in "&|" else 1
            continue
        buf.append(ch)
        i += 1
    out.append("".join(buf))
    return [s.strip() for s in out if s.strip()]


def _check_statement(statement: str, cwd: Path, paths: ProtectedPaths) -> str | None:
    tokens = _TOKEN.findall(statement.replace("|", " | "))
    verbs = {i for i, t in enumerate(tokens) if _verb(t) in _DELETE_VERBS}
    if not verbs:
        return None
    targets: list[str] = []
    skip_next = False
    for i, token in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue
        if re.fullmatch(r"-(filter|include|exclude|erroraction|ea|stream)", token, re.I):
            skip_next = True
            continue
        is_command = i == 0 or tokens[i - 1] in ("|", "&") or i in verbs
        is_switch = token.startswith("-") or re.fullmatch(r"/[a-z](:\S+)?", token, re.I)
        if is_command or is_switch or token in ("|", "&", "$_", "$_.FullName", "$PSItem"):
            continue
        targets.append(token)
    for target in targets or ["."]:
        if why := _check_target(target, cwd, paths):
            return why
    return None


def _change_dir(statement: str, cwd: Path) -> Path:
    tokens = [t for t in _TOKEN.findall(statement) if not re.match(r"-|/d$", t, re.I)]
    if len(tokens) >= 2 and _verb(tokens[0]) in _CD_VERBS and (target := _expand(tokens[1])):
        return Path(os.path.normpath(cwd / (target + "\\" if re.fullmatch(r"[a-zA-Z]:", target) else target)))
    return cwd


def why_blocked(command: str, cwd: Path, paths: ProtectedPaths, _depth: int = 0) -> str | None:
    """Komut her modda yasaksa Türkçe nedeni, değilse ``None``."""
    plain = command.replace("`\n", " ").replace("^", "") if _depth == 0 else command
    unescaped = re.sub(r"`(?=[a-zA-Z])", "", plain)
    for pattern, why in _ALWAYS_BLOCKED:
        if pattern.search(unescaped):
            return why
    if paths.own_data in _norm_text(unescaped) or re.search(r"neurox[\\/]+v3", unescaped, re.I):
        return "NeuroX'in kendi verisine dokunma"
    here = cwd
    for statement in _statements(unescaped):
        if why := _check_statement(statement, here, paths):
            return why
        here = _change_dir(statement, here)
    literals = [a or b for a, b in _QUOTED.findall(unescaped)]
    if _CODE_DELETE.search(unescaped):
        words = literals + re.findall(r"[a-zA-Z]:[\\/][^\s\"',;)]*", unescaped)
        for literal in words:
            if re.match(r"([a-zA-Z]:|[\\/~%$])", literal) and (why := _check_target(literal, here, paths)):
                return why
    if _depth < 3:
        for literal in literals:
            if " " in literal and (why := why_blocked(literal, here, paths, _depth + 1)):
                return why
    return None


def _norm_text(text: str) -> str:
    return os.path.normcase(re.sub(r"[\\/]+", r"\\", text))


def is_compound(command: str) -> bool:
    """Birden çok iş yapan ya da değeri çalışırken belli olan komut; joker kuralla izin verilmez."""
    return bool(re.search(r"[;|&<>\n\r`$(){}]", command))


def segments(command: str) -> list[str]:
    """Reddetme kuralının her parçaya ayrı uygulanması için komutun parçaları."""
    return [p.strip() for p in re.split(r"[;|&\n\r{}()]+", command) if p.strip()]
