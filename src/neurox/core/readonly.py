"""Komut yalnızca bilgi mi gösteriyor?

Böyle bir komut, okuma araçları gibi, bir şey değiştirmez: niyet sorusu gerekmez, "yaptım" sözünü de
doğrulamaz. Bu bir izin kararı değildir.

Tehlikeli yazılışlar aranmaz, çünkü PowerShell'de sonu gelmez. Dilin küçük ve bilinen bir parçası
okunur; içinde tanınmayan tek bir şey olan komut, değiştiren komut sayılır. Kabul edilenlerin PowerShell'de de
aynı anlama geldiğini tests/test_readonly_parser.py onun kendi ayrıştırıcısıyla karşılaştırır.
"""

from __future__ import annotations

import re
from collections.abc import Callable


def _pattern(text: str) -> re.Pattern[str]:
    # ASCII: yoksa "ı", "ſ" ve "K" harfleri i, s ve k sayılır; PowerShell saymaz.
    return re.compile(text, re.IGNORECASE | re.ASCII)


# Boru hattından gelen nesneleri işler, kendileri bir yere uzanmaz.
_FILTERS = (
    "(?:Select|Where|Sort|Measure|Group|Compare)-Object|Format-(?:Table|List|Wide)|Out-String"
    "|Write-(?:Output|Host)|Convert(?:To|From)-(?:Json|Csv)|Get-(?:Member|Unique|Random|Date)|(?:Join|Split)-Path"
    "|select|where|sort|measure|group|compare|ft|fl|fw|gm|echo"
)
# Verilen yolu açar.
_FINDERS = (
    "Get-(?:ChildItem|Item(?:Property(?:Value)?)?|FileHash|Acl)|Test-Path|Resolve-Path|gci|gi|gp|dir|ls"
)
_LINES = "Get-Content|gc|cat|type"
_SEARCH = "Select-String|sls"
# Boru hattından bilgisayar adı alabildiği için yalnızca başta durur.
_SOURCES = (
    "Get-(?:Location|Process|Service|Volume|PSDrive|Disk|PhysicalDisk|Partition|ComputerInfo|NetAdapter|NetIPAddress"
    "|NetIPConfiguration|NetTCPConnection|Command|Culture|TimeZone|HotFix|EventLog|WinEvent|AppxPackage"
    "|StartApps|Host|Printer|ScheduledTask|LocalUser|Module|Alias)|pwd|gps|ps|gsv"
)
# Win32_Product sormak kurulu programları onarmaya başlar, Win32_PingStatus ağa çıkar.
_CLASSES = (
    "Win32_(?:OperatingSystem|ComputerSystem|ComputerSystemProduct|Processor|PhysicalMemory|LogicalDisk|DiskDrive"
    "|DiskPartition|Volume|VideoController|BIOS|BaseBoard|Process|Service|StartupCommand|NetworkAdapter"
    "|NetworkAdapterConfiguration|Battery|SoundDevice|DesktopMonitor|UserAccount|Printer|PageFileUsage|TimeZone)"
)
_TOOLS = (
    r"(?:python|py|node|npm|java|dotnet|uv|pip|git)(?:\.exe)?[ \t]+(?:--version|-v)",
    r"ipconfig(?:\.exe)?(?:[ \t]+/all)?",
    r"whoami(?:\.exe)?(?:[ \t]+/(?:all|user|groups|priv|upn|fqdn))*",
    r"hostname(?:\.exe)?|nvidia-smi(?:\.exe)?",
    r"(?:tasklist|systeminfo|driverquery)(?:\.exe)?"
    r"(?:[ \t]+/(?:v|svc|m|nh|si|fo[ \t]+\w+|fi[ \t]+\"[^\"$`\x02]*\"))*",
    r"wmic(?:\.exe)?[ \t]+(?:os|cpu|memorychip|logicaldisk|diskdrive|partition|volume|bios|baseboard"
    r"|computersystem|csproduct|nic|nicconfig|process|service|startup|useraccount|sounddev|desktopmonitor|printer)"
    r"(?:[ \t]+where[ \t]+(?:\"[^\"$`\x02]*\"|'[^'\"\x02]*'|\w+='[^'\"\x02]*'))?"
    r"[ \t]+get[ \t]+\w+(?:[ \t]*,[ \t]*\w+)*(?:[ \t]+/value)?",
    r"fsutil(?:\.exe)?[ \t]+"
    r"(?:fsinfo[ \t]+drives|(?:volume[ \t]+diskfree|fsinfo[ \t]+volumeinfo)[ \t]+[a-z]:?\\?)",
    r"tree(?:\.com)?(?:[ \t]+(?:/[af]|[\w.:\\][\w.:\\-]*|\"[^\"$`\x02]*\"))*",
    r"findstr(?:\.exe)?(?:[ \t]+(?:/\w+(?::\"[^\"$`\x02]*\")?|\"[^\"$`\x02]*\"|'[^'\"\x02]*'"
    r"|[\w.*?:\\][\w.*?:\\-]*))*",
)
# Tam adıyla yazılmış, zararsızlığı bilinen parametreler. Kısaltma kabul edilmez: "-Comp" ve "-IPAddress"
# başka bilgisayara bağlanır, "-OutVariable" değişken yazar.
_PARAMETERS = (
    "Path|LiteralPath|ChildPath|Filter|Include|Exclude|Recurse|Force|Depth|File|Directory|Hidden|ReadOnly|System"
    "|Attributes|Name|Property|ExpandProperty|ExcludeProperty|First|Last|Skip|Unique|Index|Descending|CaseSensitive"
    "|Sum|Average|Maximum|Minimum|Line|Word|Character|IgnoreWhiteSpace|NoElement|AsHashTable|AsString|FilterScript"
    "|Pattern|AllMatches|SimpleMatch|NotMatch|List|Quiet|Context|Encoding|Raw|TotalCount|Head|Tail|ReadCount|Delimiter"
    "|Header|AutoSize|Wrap|HideTableHeaders|GroupBy|View|Column|Width|Stream|InputObject|ReferenceObject"
    "|DifferenceObject|IncludeEqual|ExcludeDifferent|PassThru|Compress|NoTypeInformation|UseCulture"
    "|Object|NoNewline|Separator|ForegroundColor|BackgroundColor|Parent|Leaf|LeafBase|Extension|Qualifier|NoQualifier"
    "|PathType|IsValid|Format|UFormat|Date|Year|Month|Day|Hour|Minute|Second|DisplayHint|Id|IncludeUserName"
    "|FileVersionInfo|DisplayName|DependentServices|RequiredServices|Class|ClassName|DriveLetter|FileSystemLabel"
    "|PSProvider|Number|DiskNumber|PartitionNumber|Algorithm|LogName|ListLog|Newest|EntryType|After|Before|Source"
    "|MaxEvents|FilterHashtable|FilterXPath|Oldest|ListAvailable|All|AllUsers|CommandType|Module|Noun|Verb|TaskName"
    "|TaskPath|Physical|InterfaceAlias|InterfaceIndex|AddressFamily|State|LocalPort|RemotePort|LocalAddress"
    "|OwningProcess|Detailed|SID|Culture|Count|ErrorAction|EA"
)
_COMPARISONS = "[ci]?(?:eq|ne|gt|ge|lt|le|(?:not)?(?:like|match|contains|in))"

# Hiçbir yerde geçemez: başka bilgisayara giden \\yol (içinde veri taşıyabilir) ve WinRM sürücüsü.
_REFUSED = _pattern(
    r"\x02|(?:(?<![\w:])|(?<=::)|\$[\w:]+)[\\/]{2}|\?\?[\\/]|::[\\/]|wsman:|filesystem::|registry::"
)
_EDGE = r"(?=[\s;|)}]|$)"
_REMARK = r"#(?!requires)[^\r\n\x02]*+"
_GAP = _pattern(rf"(?:[\s;]|{_REMARK})*+")
_END = _pattern(rf"[ \t]*+(?:(?<=[ \t]){_REMARK})?+{_EDGE}")
_SPACE = _pattern(r"[ \t]+|(?=\{)")
_PIPE = _pattern(r"[ \t]*\|(?!\|)\s*")
_COMMA = _pattern(r"[ \t]*,\s*")
# $PSDefaultParameterValues ve benzerleri sonraki komutların davranışını değiştirir.
_NAME = (
    r"\$(?!(?:ps\w*|\w*preference|__\w*|ofs|home|pwd|input|args|host|error|matches|this|true|false|null)(?!\w))"
    r"(?:[a-z]\w*|_\w+)"
)
_ASSIGN = _pattern(rf"({_NAME})[ \t]*\+?=(?!=)\s*")
_IF = _pattern(r"if[ \t]*\(")
_ELSE_IF = _pattern(r"\s*elseif[ \t]*\(")
_ELSE = _pattern(r"\s*else\s*\{")
_LOOP = _pattern(rf"foreach[ \t]*\([ \t]*({_NAME})[ \t]+in[ \t]+")
_LOOP_END = _pattern(r"\s*\)")
_BLOCK = _pattern(r"\s*\{")

_TOOL = _pattern(f"(?:{'|'.join(_TOOLS)}){_END.pattern}")
_FILTER = _pattern(rf"(?:{_FILTERS}){_EDGE}|(?:\?|where|where-object)(?=[ \t]*\{{)|\?(?=[ \t])")
_FINDER = _pattern(rf"(?:{_FINDERS}){_EDGE}")
_OPENER = _pattern(rf"(?:{_FINDERS}|{_LINES}|{_SEARCH}|Import-Csv){_EDGE}")
_LINE_READER = _pattern(rf"(?:{_LINES}){_EDGE}")
_TEXT_SEARCH = _pattern(rf"(?:{_SEARCH}){_EDGE}")
# Çıktısı herhangi bir metin, bir sunucu adresi ya da tek başına "\" olabilir.
_ANY_TEXT = _pattern(rf"(?:{_LINES}|{_SEARCH}|Import-Csv|ConvertFrom-\w+|Split-Path|Get-Date){_EDGE}")
_SOURCE = _pattern(rf"(?:{_SOURCES}){_EDGE}")
_CIM = _pattern(
    rf"(?:Get-CimInstance|Get-WmiObject|gcim|gwmi)(?:[ \t]+-Class(?:Name)?)?[ \t]+(['\"]?){_CLASSES}\1{_EDGE}"
)
_EACH = _pattern(r"(?:%|foreach-object|foreach)[ \t]*\{")  # "% Delete" nesnenin metodunu çağırır
_PASSES_ON = _pattern(r"(?:\?|where|where-object|sort|sort-object)(?![\w-])")

_QUIET = _pattern(rf"(?:[2*]?>[ \t]*\$null|2>&1){_EDGE}")  # $null\a.txt ise bir dosyadır
_PARAMETER = _pattern(rf"-(?:{_PARAMETERS}|{_COMPARISONS})(?::\$(?:true|false))?{_EDGE}")
_WORD = _pattern(r"(?!-)[\w.*?:\\/~+%=-]+|\$env:\w+(?:\\[\w.*?:~+%=-]+)*\\?(?=[\s;|)},]|$)")
_TEXT = _pattern(r"'(?:[^'\x02]|'')*+'")
_ONLY_SLASH = _pattern(r"['\"]?[\\/]['\"]?(?![\w.*?:\\/~+%=-])")
_NUMBER = _pattern(r"\d+(?:\.\d+)?(?:[kmgtp]b)?(?=[\s;|)}\],*/%+-]|\.\.|$)")
_CAST = _pattern(
    r"\[(?:System\.)?(?:int|long|double|decimal|string|datetime"
    r"|timespan|version|pscustomobject)\](?!::)[ \t]*"
)
_VARIABLE = _pattern(r"\$(?:(?:env|global|script|local):)?\w+(?![\w:?])")
_KNOWN_FOLDER = r"\[(?:System\.)?Environment\]::GetFolderPath\([ \t]*(?:'\w+'|\"\w+\")[ \t]*\)"
_STATIC = _pattern(
    r"\[(?:System\.)?DateTime\]::(?:Now|Today|UtcNow)(?!\w)"
    r"|\[(?:System\.)?Environment\]::(?:MachineName|UserName|OSVersion|ProcessorCount)(?!\w)"
    rf"|{_KNOWN_FOLDER}"
    r"|\[(?:System\.)?IO\.DriveInfo\]::GetDrives\(\)"
)
_MATH = _pattern(r"\[(?:System\.)?math\]::(?:Round|Floor|Ceiling|Truncate|Abs|Min|Max)\(")
_GROUP = _pattern(r"[$@]?\(")
_TABLE = _pattern(r"@\{")
_KEY = _pattern(r"(?:\w+|'[^'\x02]*'|\"[^\"$`\x02]*\")[ \t]*=(?!=)\s*")
_PROPERTY = _pattern(r"\.\w+(?![\w:?]|\s*\()")
_METHOD = _pattern(
    r"\.(?:ToString|To(?:Upper|Lower)|To(?:Short|Long)(?:Date|Time)String|Trim(?:Start|End)?|Split|Substring"
    r"|(?:Starts|Ends)With|Contains|IndexOf|Pad(?:Left|Right)|Add(?:Days|Hours|Minutes|Months|Years))\("
)
_CLOSE = _pattern(r"\s*\)")
_INDEX = _pattern(r"\[[ \t]*")
_INDEX_END = _pattern(r"[ \t]*\]")
_UNARY = _pattern(r"(?:!|-(?:not|join|split)(?![\w-]))[ \t]*|-(?=[\d$(])")
_BINARY = _pattern(
    rf"[ \t]*(?:-(?:{_COMPARISONS}|[ci]?(?:replace|split)|join|and|or|xor|f)(?![\w-])"
    r"|\.\.|[*/%,](?!=)|\+(?![+=])|-(?![a-z_=-]))\s*"
)
_JOINS = _pattern(r"\s*(?:-[ci]?(?:replace|split|join|f)(?!\w)|[+*])")  # metin birleştirebilen işleçler
_QUOTE = _pattern(r'"')
# İçinde değişken olmayan ya da yalnızca bir ortam değişkeniyle başlayan metin.
_LITERAL = _pattern(r"\"(?:\$env:\w+)?(?:[^\"$`\x02]|\"\")*+\"")
_PLAIN = _pattern(rf"(?:{_LITERAL.pattern}|{_TEXT.pattern}|{_KNOWN_FOLDER}){_END.pattern}")
_IN_QUOTES = _pattern(r"(?:[^\"$`\x02]|\"\"|`[\"$`'nrt0]|\$(?=[\s\"%.,!)-]))+")
_EXPANSION = _pattern(r"\$(?:env:)?\w+")
_SUBEXPRESSION = _pattern(r"\$\(")
_MAX_DEPTH = 30


def only_reads(command: str) -> bool:
    text = "".join(map(_simplify, command))
    if not text.strip() or _REFUSED.search(text):
        return False
    reader = _Reader(text)
    # Parçalardan kurulan bir metin \\sunucu\yol olabilir; onu bir yol olarak açan komut okuma sayılmaz.
    return reader.statements("") and not (reader.opens and reader.may_build_a_path())


def _simplify(char: str) -> str:
    """PowerShell'in farklı okuduğu her şey tek işarete iner: harf "_", metin içinde zararsız olan \\x01."""
    if char in "\t\r\n" or " " <= char <= "~":
        return char
    if char < " " or char in "\x7f“”„‘’‚‛":  # bu tırnaklar PowerShell'de düz tırnak yerine geçer
        return "\x02"
    return "_" if char < "\u0250" and char.isalpha() else "\x01"


class _Reader:
    """Soldan sağa okur; her yöntem tanıdığı parçanın sonuna ilerler, tanımazsa ``False`` döner."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._at = 0
        self._depth = 0
        self.opens = False  # bir komuta, yazılışından görünmeyen bir değer veriliyor
        self.builds = False  # parçalardan metin kuruluyor
        self._starts: set[str] = set()  # "$klasor\a.txt" gibi bir metnin başında duran değişkenler
        self._plain: set[str] = set()  # düz yazılmış bir yol alan değişkenler
        self._other: set[str] = set()  # başka bir değer alanlar

    def may_build_a_path(self) -> bool:
        return self.builds or not self._starts <= self._plain - self._other

    def _sees(self, pattern: re.Pattern[str]) -> bool:
        return bool(pattern.match(self._text, self._at))

    def _eat(self, pattern: re.Pattern[str]) -> bool:
        match = pattern.match(self._text, self._at)
        if match:
            self._at = match.end()
        return bool(match)

    def _until(self, closing: str, entry: Callable[[], bool]) -> bool:
        self._depth += 1
        while self._depth <= _MAX_DEPTH:
            self._eat(_GAP)
            if self._text[self._at : self._at + 1] == closing:  # metnin sonunda ikisi de boş
                self._at += 1
                self._depth -= 1
                return True
            if not entry():
                break
        return False

    def statements(self, closing: str) -> bool:
        return self._until(closing, self._statement)

    def _statement(self) -> bool:
        if self._eat(_IF):
            return self._condition()
        if loop := _LOOP.match(self._text, self._at):
            self._at = loop.end()
            self._other.add(loop[1].lower())
            return self._pipeline() and self._eat(_LOOP_END) and self._eat(_BLOCK) and self.statements("}")
        while assign := _ASSIGN.match(self._text, self._at):
            self._at = assign.end()
            plain = "+" not in assign[0] and self._sees(_PLAIN)
            (self._plain if plain else self._other).add(assign[1].lower())
        return self._pipeline()

    def _condition(self) -> bool:
        while self.statements(")") and self._eat(_BLOCK) and self.statements("}"):
            if not self._eat(_ELSE_IF):
                return not self._eat(_ELSE) or self.statements("}")
        return False

    def _pipeline(self) -> bool:
        # Boru hattından ne geçiyor: bulunmuş dosyalar, bir dosyanın satırları ya da belirsiz bir şey.
        flow = "dosyalar" if self._sees(_FINDER) else "satırlar" if self._sees(_LINE_READER) else ""
        start = self._at
        # Yarısı okunmuş komutun kalanı ifade sayılmaz.
        if not self._command(first=True, flow="") and (self._at > start or not self._expression()):
            return False
        while self._eat(_PIPE):
            passes_on = self._sees(_PASSES_ON)
            if not self._command(first=False, flow=flow):
                return False
            flow = flow if passes_on else ""
        return self._eat(_END)

    def _command(self, *, first: bool, flow: str) -> bool:
        if self._eat(_TOOL):
            return True
        if self._eat(_EACH):
            return self.statements("}")
        self.builds |= self._sees(_ANY_TEXT)
        if self._eat(_FILTER):
            return self._arguments(opener=False)
        if first and (self._eat(_CIM) or self._eat(_SOURCE)):
            return self._arguments(opener=True)
        searches_lines = flow == "satırlar" and self._sees(_TEXT_SEARCH)
        if not self._eat(_OPENER):
            return False
        self.opens |= not (first or searches_lines or flow == "dosyalar")
        return self._arguments(opener=True)

    def _arguments(self, *, opener: bool) -> bool:
        while not self._sees(_END):
            if not self._eat(_SPACE):
                return False
            if self._eat(_QUIET) or self._eat(_PARAMETER):
                continue
            while self._argument(opener):
                if not self._eat(_COMMA):
                    break
            else:
                return False
        return True

    def _argument(self, opener: bool) -> bool:
        self.builds |= self._sees(_ONLY_SLASH)
        if self._eat(_WORD) or self._eat(_TEXT):
            return True
        if self._sees(_QUOTE):
            opener = opener and not self._sees(_LITERAL)
            self.opens |= opener
            return self._string()
        self.opens |= opener
        if self._eat(_VARIABLE):
            return self._members()
        return self._grouped()

    def _expression(self) -> bool:
        while True:
            while self._sees(_UNARY):
                self.builds |= self._sees(_JOINS)
                self._eat(_UNARY)
            if not self._value():
                return False
            self.builds |= self._sees(_JOINS)
            if not self._eat(_BINARY):
                return True

    def _value(self) -> bool:
        if self._eat(_CAST):
            return self._value()
        if self._eat(_NUMBER):
            return True
        self.builds |= self._sees(_ONLY_SLASH)
        if self._eat(_TEXT) or self._eat(_VARIABLE) or self._eat(_STATIC):
            return self._members()
        if self._eat(_MATH):
            return self._call()
        if self._sees(_QUOTE):
            return self._string() and self._members()
        return self._grouped()

    def _grouped(self) -> bool:
        if self._eat(_GROUP):
            return self.statements(")") and self._members()
        if self._eat(_TABLE):
            return self._until("}", lambda: self._eat(_KEY) and self._statement())
        return self._eat(_BLOCK) and self.statements("}")

    def _members(self) -> bool:
        while (
            self._text[self._at : self._at + 1] in (".", "[") and self._text[self._at : self._at + 2] != ".."
        ):
            if self._eat(_PROPERTY):
                continue
            self.builds = True
            if self._eat(_METHOD):
                if not self._call():
                    return False
            elif not (self._eat(_INDEX) and self._expression() and self._eat(_INDEX_END)):
                return False
        return True

    def _call(self) -> bool:
        return self._eat(_CLOSE) or (self._expression() and self._eat(_CLOSE))

    def _string(self) -> bool:
        self._eat(_QUOTE)
        if start := _EXPANSION.match(self._text, self._at):
            self._at = start.end()
            if ":" not in start[0]:  # ortam değişkenine komut değer veremez
                self._starts.add(start[0].lower())
        while not self._eat(_QUOTE):
            if self._eat(_IN_QUOTES):
                continue
            self.builds = True
            if self._eat(_EXPANSION):
                continue
            if not (self._eat(_SUBEXPRESSION) and self.statements(")")):
                return False
        return True
