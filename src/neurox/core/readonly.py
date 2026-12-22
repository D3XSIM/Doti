"""Komut yalnızca bilgi mi gösteriyor?

Böyle bir komut, okuma araçları gibi, bir şey değiştirmez: niyet sorusu gerekmez, "yaptım" sözünü de
doğrulamaz. Bu bir izin kararı değildir.

Tehlikeli yazılışlar aranmaz, çünkü PowerShell'de sonu gelmez. Dilin küçük ve bilinen bir parçası
okunur; içinde tanınmayan tek bir şey olan komut, değiştiren komut sayılır.
"""

from __future__ import annotations

import re
from collections.abc import Callable

_NOUNS = (
    "ChildItem|Content|Item|ItemProperty|ItemPropertyValue|Location|Process|Service|Date|Volume|PSDrive|Disk"
    "|PhysicalDisk|Partition|ComputerInfo|CimInstance|WmiObject|NetAdapter|NetIPAddress|NetIPConfiguration"
    "|NetTCPConnection|FileHash|Acl|Command|Member|Unique|Culture|TimeZone|HotFix|EventLog|WinEvent"
    "|AppxPackage|StartApps|Printer|ScheduledTask|LocalUser|Random|Module|Alias|Uptime"
)
_NATIVE = (
    r"(?:python|py|node|npm|git|java|dotnet|uv|pip)(?:\.exe)?[ \t]+(?:--version|-v)",
    r"git[ \t]+(?:status|log|branch|diff|remote)"
    r"(?:[ \t]+(?:-\d+|-[asv]|--(?:short|oneline|stat|all|graph)))*",
    r"ipconfig(?:\.exe)?(?:[ \t]+/all)?",
    r"whoami(?:\.exe)?(?:[ \t]+/\w+)*",
    r"(?:tasklist|systeminfo|driverquery)(?:\.exe)?"
    r"(?:[ \t]+/(?:v|svc|m|nh|si|fo[ \t]+\w+|fi[ \t]+\"[^\"$]*\"))*",
    r"wmic(?:\.exe)?[ \t]+\w+(?:[ \t]+where[ \t]+(?:\"[^\"$]*\"|'[^']*'|\w+='[^']*'))?"
    r"[ \t]+get[ \t]+\w+(?:[ \t]*,[ \t]*\w+)*(?:[ \t]+/value)?",
    r"fsutil(?:\.exe)?[ \t]+"
    r"(?:fsinfo[ \t]+drives|(?:volume[ \t]+diskfree|fsinfo[ \t]+volumeinfo)[ \t]+[a-z]:\\?)",
    r"hostname(?:\.exe)?|nvidia-smi(?:\.exe)?",
)


def _pattern(text: str) -> re.Pattern[str]:
    return re.compile(text, re.IGNORECASE)


# Gözden kaçabilen tırnaklar ve kaçış işareti. \\yol başka bir bilgisayara gider ve içinde veri taşıyabilir.
_REFUSED = _pattern(r"[`“”„‘’‚‛]|(?:(?<![\w:])|(?<=::)|\$[\w:]+)[\\/]{2}|(?<![\w:])[\\/]\$")
_END = _pattern(r"[ \t]*(?=[\r\n;|)}\]]|$)")
_SPACE = _pattern(r"[ \t]+")
_BREAKS = _pattern(r"[\s;]*")
_PIPE = _pattern(r"[ \t]*\|(?!\|)\s*")
_ASSIGN = _pattern(r"\$\w+[ \t]*=(?!=)\s*")
_KNOWN_PROGRAM = _pattern(f"(?:{'|'.join(_NATIVE)}){_END.pattern}")
_READER = _pattern(
    rf"(?:Get-(?:{_NOUNS})|(?:Select|Where|Sort|Measure|Group|Compare)-Object|Select-String|Test-Path"
    r"|Resolve-Path|Split-Path|Join-Path|Format-(?:Table|List|Wide)|Out-String|Write-(?:Output|Host)"
    r"|ConvertTo-(?:Json|Csv)|ConvertFrom-(?:Json|Csv)|Import-Csv"
    r"|gci|gc|gi|gp|gl|gm|gps|gsv|gcim|gwmi|dir|ls|cat|type|pwd|echo|select|sls|where|\?|measure|group|sort|ft|fl"
    r"|findstr|tree)(?=[\s;|)}\]]|$)"
)
_EACH = _pattern(r"(?:%|foreach-object|foreach)[ \t]*\{")
_IF = _pattern(r"if[ \t]*\(")
_ELSE_IF = _pattern(r"\s*elseif[ \t]*\(")
_ELSE = _pattern(r"\s*else\s*\{")
_OPEN_BLOCK = _pattern(r"\s*\{")
_QUIET = _pattern(r"(?:[2*]?>[ \t]*\$null|2>&1)(?=[\s;|)}\]]|$)")  # $null\a.txt ise bir dosyadır
# "-ComputerName" ve kısaltmaları başka bir bilgisayara bağlanır, "--%" sonrasını PowerShell okumaz.
_WORD = _pattern(
    r"(?!--%|-(?:c(?:o(?:m(?:p\w*)?)?|n|i(?:m\w*)?)?|s(?:e(?:s\w*)?)?)(?![\w-]))[\w.*?:\\/~+%^!,-]+"
)
_OPERATOR = _pattern(
    r"-(?:[ci]?(?:eq|ne|gt|ge|lt|le|(?:not)?(?:like|match|contains|in)|replace|split)|join|and|or|xor|not|f)"
    r"(?![\w-])|[*/%,!](?!=)|[-+](?![-+=])|\.\."
)
_LITERAL = _pattern(
    r"'[^']*'|\d+(?:\.\d+)?(?:[kmgtp]b)?(?!\w)"
    r"|\[(?:int|long|double|decimal|string|datetime|timespan|version|pscustomobject)\](?!::)"
)
_VARIABLE = _pattern(
    r"(?:\$(?:(?:env|global|script|local):)?\w+"
    r"|\[(?:datetime|environment)\]::(?:Now|Today|UtcNow|MachineName|UserName|OSVersion|ProcessorCount))"
    r"(?!\w|::|\s*\()"
)
_GROUP = _pattern(r"(?:[$@]|\[math\]::(?:Round|Floor|Ceiling|Truncate|Abs|Min|Max))?\(")
_TABLE = _pattern(r"@\{")
_FIELD = _pattern(r"\w+[ \t]*=\s*")
_PROPERTY = _pattern(r"\.\w+(?!\w|::|\s*\()")
_METHOD = _pattern(r"\.(?:ToString|Trim|Split|AddDays)\(")
_INDEX = _pattern(r"\[")
_QUOTE = _pattern(r'"')
_IN_QUOTES = _pattern(r'(?:[^"$]|""|\$(?:env:)?\w+|\$(?![\w({]))+')
_SUBEXPRESSION = _pattern(r"\$\(")
_MAX_DEPTH = 30


def only_reads(command: str) -> bool:
    return bool(command.strip()) and not _REFUSED.search(command) and _Reader(command).statements("")


class _Reader:
    """Soldan sağa okur; her yöntem tanıdığı parçanın sonuna ilerler, tanımazsa ``False`` döner."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._at = 0
        self._depth = 0

    def _eat(self, pattern: re.Pattern[str]) -> bool:
        match = pattern.match(self._text, self._at)
        if match:
            self._at = match.end()
        return bool(match)

    def _until(self, closing: str, entry: Callable[[], bool]) -> bool:
        self._depth += 1
        while self._depth <= _MAX_DEPTH:
            self._eat(_BREAKS)
            if self._text[self._at : self._at + 1] == closing:  # metnin sonunda ikisi de boş
                self._at += 1
                self._depth -= 1
                return True
            if not entry():
                break
        return False

    def statements(self, closing: str) -> bool:
        return self._until(closing, self._pipeline)

    def _pipeline(self) -> bool:
        if self._eat(_IF):
            return self._condition()
        while self._eat(_ASSIGN):
            pass
        while self._stage():
            if not self._eat(_PIPE):
                return True
        return False

    def _condition(self) -> bool:
        while self.statements(")") and self._eat(_OPEN_BLOCK) and self.statements("}"):
            if not self._eat(_ELSE_IF):
                return not self._eat(_ELSE) or self.statements("}")
        return False

    def _stage(self) -> bool:
        if self._eat(_KNOWN_PROGRAM):
            return True
        if self._eat(_EACH):
            return self.statements("}") and self._eat(_END)
        if self._text.startswith("%", self._at):  # "% Delete" nesnenin metodunu çağırır
            return False
        return self._items(_WORD) if self._eat(_READER) else self._items(_OPERATOR)

    def _items(self, others: re.Pattern[str]) -> bool:
        """Komutun değerleri (``others`` düz sözcükler) ya da bir ifade (``others`` işleçler)."""
        start = self._at
        while not self._eat(_END):
            if self._eat(_SPACE) or self._eat(_QUIET):
                continue
            before = self._at
            # Yarısı tanınan değerin kalanı sözcük diye okunmaz: "$f.Delete()" içindeki ".Delete" gibi.
            if not self._value() and (self._at > before or not self._eat(others)):
                return False
        return others is _WORD or self._at > start

    def _value(self) -> bool:
        if self._eat(_LITERAL):
            return True
        if self._eat(_VARIABLE):
            return self._members()
        if self._eat(_GROUP):
            return self.statements(")") and self._members()
        if self._eat(_QUOTE):
            return self._string()
        if self._eat(_TABLE):
            return self._until("}", lambda: self._eat(_FIELD) and self._items(_OPERATOR))
        return self._eat(_OPEN_BLOCK) and self.statements("}")

    def _members(self) -> bool:
        while self._text[self._at : self._at + 1] in (".", "["):
            if self._eat(_PROPERTY):
                continue
            closing = ")" if self._eat(_METHOD) else "]" if self._eat(_INDEX) else ""
            if not closing or not self.statements(closing):
                return False
        return not self._text.startswith("::", self._at)

    def _string(self) -> bool:
        self._eat(_IN_QUOTES)
        while self._eat(_SUBEXPRESSION):
            if not self.statements(")"):
                return False
            self._eat(_IN_QUOTES)
        return self._eat(_QUOTE)
