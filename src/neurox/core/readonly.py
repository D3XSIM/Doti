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
    "|NetIPConfiguration|NetTCPConnection|Culture|TimeZone|HotFix|EventLog|WinEvent|AppxPackage"
    "|StartApps|Host|Printer|ScheduledTask|LocalUser|Module|Alias|NetRoute|DnsClientServerAddress|Counter)"
    "|pwd|gps|ps|gsv"
)
# Win32_Product sormak kurulu programları onarmaya başlar, Win32_PingStatus ağa çıkar.
_CLASSES = (
    "Win32_(?:OperatingSystem|ComputerSystem|ComputerSystemProduct|Processor|PhysicalMemory|LogicalDisk|DiskDrive"
    "|DiskPartition|Volume|VideoController|BIOS|BaseBoard|Process|Service|StartupCommand|NetworkAdapter"
    "|NetworkAdapterConfiguration|Battery|SoundDevice|DesktopMonitor|UserAccount|Printer|PageFileUsage|TimeZone)"
)
# Bir programa verilen tırnaklı metin. "\\" ile bitemez, yoksa program sonraki sözcüğü de aynı metne katar.
_QUOTED = r"(?:\"[^\"$`\x02]*(?<!\\)\"|'[^'\"\x02]*(?<!\\)')"
_CONDITION = r"\w+[ \t]*(?:=|like)[ \t]*(?:'[\w.%: -]*'|\d+|true|false)"
_TOOLS = (
    # npm ve dotnet, klasördeki ayar dosyasının gösterdiği programı başlatır; "python -v" sürüm değildir.
    r"(?:python|py|node|java|uv|pip|git)(?:\.exe)?[ \t]+--version|(?:node|git)(?:\.exe)?[ \t]+-v",
    r"(?:python|py)(?:\.exe)?[ \t]+(?-i:-V)|java(?:\.exe)?[ \t]+-version",
    r"arp(?:\.exe)?[ \t]+-a|netstat(?:\.exe)?[ \t]+-[ao]*n[ano]*",  # -n olmadan adları ağa sorar
    r"ipconfig(?:\.exe)?(?:[ \t]+/all)?",
    r"whoami(?:\.exe)?(?:[ \t]+/(?:all|user|groups|priv|upn|fqdn))*",
    r"hostname(?:\.exe)?|nvidia-smi(?:\.exe)?",
    r"(?:tasklist|systeminfo|driverquery)(?:\.exe)?"
    rf"(?:[ \t]+/(?:v|svc|m|nh|si|fo[ \t]+\w+|fi[ \t]+{_QUOTED}))*",
    r"wmic(?:\.exe)?[ \t]+(?:os|cpu|memorychip|logicaldisk|diskdrive|partition|volume|bios|baseboard"
    r"|computersystem|csproduct|nic|nicconfig|process|service|startup|useraccount|sounddev|desktopmonitor|printer)"
    rf"(?:[ \t]+where[ \t]+\"{_CONDITION}(?:[ \t]+(?:and|or)[ \t]+{_CONDITION})*\")?"
    r"[ \t]+get[ \t]+\w+(?:[ \t]*,[ \t]*\w+)*(?:[ \t]+/value)?",
    r"fsutil(?:\.exe)?[ \t]+"
    r"(?:fsinfo[ \t]+drives|(?:volume[ \t]+diskfree|fsinfo[ \t]+volumeinfo)[ \t]+[a-z]:?\\?)",
    rf"tree(?:\.com)?(?:[ \t]+(?:/[af]|[\w.:\\][\w.:\\-]*|(?!.\s*[/-]){_QUOTED}))*",
    # /F: açılacak dosyaların adını başka bir dosyadan alır.
    rf"findstr(?:\.exe)?(?:[ \t]+(?:/c:{_QUOTED}|/\w+(?!:)|(?!.\s*[/-]){_QUOTED}|[\w.*?:\\][\w.*?:\\-]*))*",
)
# Tam adıyla yazılmış, zararsızlığı bilinen parametreler. Kısaltma kabul edilmez: "-Comp" ve "-IPAddress"
# başka bilgisayara bağlanır, "-OutVariable" değişken yazar.
_PARAMETERS = (
    "Path|LiteralPath|ChildPath|Filter|Include|Exclude|Recurse|Force|Depth|File|Directory|Hidden|ReadOnly|System"
    "|Attributes|Name|Property|ExpandProperty|Exp|ExcludeProperty|First|Last|Skip|Unique|Index|Descending|Desc"
    "|CaseSensitive"
    "|Sum|Average|Maximum|Minimum|Line|Word|Character|IgnoreWhiteSpace|NoElement|AsHashTable|AsString|FilterScript"
    "|Pattern|AllMatches|SimpleMatch|NotMatch|List|Quiet|Context|Encoding|Raw|TotalCount|Head|Tail|ReadCount|Delimiter"
    "|Header|AutoSize|Wrap|HideTableHeaders|GroupBy|View|Column|Width|Stream|InputObject|ReferenceObject"
    "|DifferenceObject|IncludeEqual|ExcludeDifferent|PassThru|Compress|NoTypeInformation|UseCulture"
    "|Object|NoNewline|Separator|ForegroundColor|BackgroundColor|Parent|Leaf|LeafBase|Extension|Qualifier|NoQualifier"
    "|PathType|IsValid|Format|UFormat|Date|Year|Month|Day|Hour|Minute|Second|DisplayHint|Id|IncludeUserName"
    "|FileVersionInfo|DisplayName|DependentServices|RequiredServices|DriveLetter|FileSystemLabel"
    "|PSProvider|Number|DiskNumber|PartitionNumber|Algorithm|LogName|ListLog|Newest|EntryType|After|Before|Source"
    "|MaxEvents|FilterHashtable|FilterXPath|Oldest|ListAvailable|All|AllUsers|CommandType|Module|Noun|Verb|TaskName"
    "|TaskPath|Physical|InterfaceAlias|InterfaceIndex|AddressFamily|State|LocalPort|RemotePort|LocalAddress"
    "|OwningProcess|Detailed|SID|Culture|Count|Counter|ListSet|MaxSamples|SampleInterval|ErrorAction|EA"
)
# Değeri bir sayı, tarih ya da bilgisayardaki bir dosyanın yolu olan özellikler. Ötekiler (pencere başlığı,
# programın içindeki açıklama, betiğin metni) başkasının yazdığı bir metin olabilir.
_PROPERTIES = (
    "FullName|Name|BaseName|Extension|Directory|DirectoryName|Path|PSPath|PSParentPath|PSChildName|Parent|Root"
    "|PSIsContainer|Exists|Length|Count|Size|Used|Free|FreeSpace|Id|CPU|WS|WorkingSet(?:64)?|ProcessName"
    "|(?:Creation|LastAccess|LastWrite|Start)Time|Date|Year|Month|Day|Hour|Minute|Second"
    "|(?:Total)?(?:Days|Hours|Minutes|Seconds)|DriveLetter|DeviceID|Sum|Average|OwningProcess"
)
# Hep var olan ve bir klasör gösteren değişkenler. $env:LOGONSERVER ise "\\\\SUNUCU" biçimindedir, olmayan bir
# değişken de boştur; ikisinin de ardına eklenen metin bir sunucu adı oluşturabilir.
_FOLDER = (
    r"\$(?:env:(?:userprofile|appdata|localappdata|temp|tmp|public|programfiles|programdata|systemroot|windir"
    r"|systemdrive|onedrive(?![\\/]+(?:[\s;|)},\"]|$)))|home|pshome|pwd)(?![\w:?])"
)
_COMPARISONS = "[ci]?(?:eq|ne|gt|ge|lt|le|(?:not)?(?:like|match|contains|in))"

# Hiçbir yerde geçemez: başka bilgisayara giden \\yol (içinde veri taşıyabilir) ve WinRM sürücüsü.
_REFUSED = _pattern(
    r"\x02|(?:(?<![\w:])|(?<=::)|\$[\w:]+)[\\/]{2}|\?\?[\\/]|::[\\/]|wsman:|pstypename|filesystem::|registry::"
    r"|['\"]--%['\"]"  # tırnak içinde de olsa satırın kalanını ham metin yapar
)
# Eski programlar Türkçe dışındaki bazı işaretleri "\\" diye okur; "/G:\\\\sunucu" da bir ağ yoludur.
_REFUSED_IN_TOOL = _pattern(r"\x01|:[\\/]{2}")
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
_TEXT_SEARCH = _pattern(rf"(?:{_SEARCH}){_EDGE}")
# Çıktısı herhangi bir metin, bir sunucu adresi ya da tek başına "\" olabilir.
_ANY_TEXT = _pattern(
    rf"(?:{_LINES}|{_SEARCH}|Import-Csv|Convert\w+-\w+|Split-Path|Get-Date|Get-ItemProperty(?:Value)?|gp"
    rf"|Out-String|Group-Object|group|(?:findstr|wmic|tasklist|systeminfo|driverquery|tree)(?:\.\w+)?){_EDGE}"
)
_SOURCE = _pattern(rf"(?:{_SOURCES}){_EDGE}")
# Get-WmiObject sorguyu metin ekleyerek kurar: -Property içindeki "from" başka bir sınıfı sordurur.
_WMI = _pattern(
    rf"(?:Get-WmiObject|gwmi)(?:[ \t]+-Class)?[ \t]+(['\"]?){_CLASSES}\1{_EDGE}"
    r"(?:[ \t]+(?:(?:-Property[ \t]+)?(?:\*|\w+(?:[ \t]*,[ \t]*\w+)*)|-(?:ErrorAction|EA)[ \t]+\w+"
    rf"|2>[ \t]*\$null|-Filter[ \t]+(?:\"[^\"$`\x02]*\"|'[^'\x02]*')))*{_END.pattern}"
)
_CIM = _pattern(rf"(?:Get-CimInstance|gcim)(?:[ \t]+-ClassName)?[ \t]+(['\"]?){_CLASSES}\1{_EDGE}")
# Yol gibi yazılmış bir modül adı ("./a.psm1\\x") o dosyayı çalıştırır; yalnızca düz adlar kabul edilir.
_LOOKUP = _pattern(
    r"Get-Command(?:[ \t]+(?:-(?:Name|Module|Noun|Verb|CommandType|All|ErrorAction|EA)(?![\w:-])"
    r"|(?!-)[\w.*?-]+(?:[ \t]*,[ \t]*[\w.*?-]+)*|\"[\w.*? -]+\"|'[\w.*? -]+'|2>[ \t]*\$null))*" + _END.pattern
)
# Select-String bunların çıktısını metin olarak arar, içindeki yolları açmaz.
_LINES_FIRST = _pattern(rf"(?:{_LINES}){_EDGE}|{_SOURCE.pattern}|{_LOOKUP.pattern}|{_TOOL.pattern}")
_EACH = _pattern(r"(?:%|foreach-object|foreach)[ \t]*\{")  # "% Delete" nesnenin metodunu çağırır
_PASSES_ON = _pattern(r"(?:\?|where|where-object|sort|sort-object)(?![\w-])")

_QUIET = _pattern(rf"(?:[2*]?>[ \t]*\$null|2>&1){_EDGE}")  # $null\a.txt ise bir dosyadır
_PARAMETER = _pattern(rf"-(?:{_PARAMETERS}|{_COMPARISONS})(?::\$(?:true|false))?{_EDGE}")
_EXPANDS = _pattern(r"-Exp(?:andProperty)?(?!\w)")
_EXPANDS_KNOWN = _pattern(rf"-Exp(?:andProperty)?[ \t]+(?:{_PROPERTIES}){_EDGE}")
_WORD = _pattern(rf"(?!-)[\w.*?:\\/~+%=-]+|{_FOLDER}(?:\\[\w.*?:~+%=-]+)*\\?(?=[\s;|)}},]|$)")
_TEXT = _pattern(r"'(?:[^'\x02]|'')*+'")
_ONLY_SLASH = _pattern(r"['\"]?[\\/]['\"]?(?![\w.*?:\\/~+%=-])")
_NUMBER = _pattern(r"\d+(?:\.\d+)?(?:[kmgtp]b)?(?=[\s;|)}\],*/%+-]|\.\.|$)")
_CAST = _pattern(
    r"\[(?:System\.)?(?:int|long|double|decimal|string|datetime"
    r"|timespan|version|pscustomobject)\](?!::)[ \t]*"
)
_VARIABLE = _pattern(r"\$(?:(?:env|global|script|local):)?\w+(?![\w:?])")
_MATCHES = _pattern(r"\$(?:\w+:)?matches(?!\w)")  # bir metinden kesilmiş parçalar
_KNOWN_FOLDER = r"\[(?:System\.)?Environment\]::GetFolderPath\([ \t]*(?:'\w+'|\"\w+\")[ \t]*\)"
_STATIC = _pattern(
    r"\[(?:System\.)?DateTime\]::(?:Now|Today|UtcNow)(?!\w)"
    r"|\[(?:System\.)?Environment\]::(?:MachineName|UserName|OSVersion|ProcessorCount)(?!\w)"
    rf"|{_KNOWN_FOLDER}"
    r"|\[(?:System\.)?IO\.DriveInfo\]::GetDrives\(\)"
)
_MATH = _pattern(r"\[(?:System\.)?math\]::(?:Round|Floor|Ceiling|Truncate|Abs|Min|Max)\(")
_GROUP = _pattern(r"[$@]\(")
_PARENTHESIS = _pattern(r"\(")
_TABLE = _pattern(r"@\{")
_KEY = _pattern(r"(?:\w+|'[^'\x02]*'|\"[^\"$`\x02]*\")[ \t]*=(?!=)\s*")
# @{n='Path';e='MainWindowTitle'}: sütunun değeri, adı yazılan herhangi bir özelliktir.
_NAMED_COLUMN = _pattern(
    r"['\"]?e(?:x(?:p(?:r(?:e(?:s(?:s(?:i(?:o(?:n)?)?)?)?)?)?)?)?)?['\"]?[ \t]*=\s*+(?!\{)"
)
_PROPERTY = _pattern(r"\.\w+(?![\w:?]|\s*[({])")  # ".Delete{}" de bir metot çağrısıdır
_KNOWN_PROPERTY = _pattern(rf"\.(?:{_PROPERTIES})(?!\w)")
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
# İçinde değişken olmayan ya da yalnızca bir klasör değişkeniyle başlayan metin.
_LITERAL = _pattern(rf"\"(?:{_FOLDER})?(?:[^\"$`\x02]|\"\")*+\"")
_ON_DRIVE = _pattern(r"\"[a-z]:[\\/](?![\\/])")  # ardına ne eklenirse eklensin o diskte kalır
_BY_VARIABLE = _pattern(r"\"?(\$\w+)(?=(?:[\\/][^\"$`\x02]*)?\"|[\s;|)},]|$)")
_PLAIN = _pattern(rf"(?:{_LITERAL.pattern}|{_TEXT.pattern}|{_KNOWN_FOLDER}){_END.pattern}(?!\|)")
_IN_QUOTES = _pattern(r"(?:[^\"$`\x02]|\"\"|`[\"$`'nrt0]|\$(?=[\s\"%.,!)-]))+")
_EXPANSION = _pattern(r"\$(?:env:)?\w+(?![\w:?])")
_STARTS_WITH_FOLDER = _pattern(_FOLDER)
_SUBEXPRESSION = _pattern(r"\$\(")
_MAX_DEPTH = 30


def only_reads(command: str) -> bool:
    text = "".join(map(_simplify, command))
    if not text.strip() or _REFUSED.search(text):
        return False
    reader = _Reader(text)
    try:
        # Parçalardan kurulan bir metin \\sunucu\yol olabilir; onu bir yol olarak açan komut okuma sayılmaz.
        return reader.statements("") and not (reader.opens_unseen() and reader.may_build_a_path())
    except RecursionError:  # yüzlerce iç içe ayraç
        return False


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
        self._opened: set[str] = set()  # yol olarak verilen değişkenler
        self._starts: set[str] = set()  # "$klasor\a.txt" gibi bir metnin başında duran değişkenler
        self._plain: set[str] = set()  # düz yazılmış bir yol alan değişkenler
        self._other: set[str] = set()  # başka bir değer alanlar

    def may_build_a_path(self) -> bool:
        return self.builds or not self._starts <= self._written()

    def opens_unseen(self) -> bool:
        return self.opens or not self._opened <= self._written()

    def _written(self) -> set[str]:
        return self._plain - self._other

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
        return self._assignment()

    def _assignment(self) -> bool:
        while assign := _ASSIGN.match(self._text, self._at):
            self._at = assign.end()
            adds = "+" in assign[0]
            self.builds |= adds
            plain = not adds and self._sees(_PLAIN) and not self._sees(_ONLY_SLASH)
            (self._plain if plain else self._other).add(assign[1].lower())
        return self._pipeline()

    def _in_parentheses(self) -> bool:
        return self._until(")", self._assignment)  # burada "if" bir komut adı sayılır

    def _condition(self) -> bool:
        while self._in_parentheses() and self._eat(_BLOCK) and self.statements("}"):
            if not self._eat(_ELSE_IF):
                return not self._eat(_ELSE) or self.statements("}")
        return False

    def _pipeline(self) -> bool:
        # Boru hattından ne geçiyor: bulunmuş dosyalar, içinde aranacak satırlar ya da belirsiz bir şey.
        flow = ""
        if self._sees(_FINDER):
            flow = "" if self._sees(_ANY_TEXT) else "dosyalar"
        elif self._sees(_LINES_FIRST):
            flow = "satırlar"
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
        self.builds |= self._sees(_ANY_TEXT)
        if tool := _TOOL.match(self._text, self._at):
            self._at = tool.end()
            return not _REFUSED_IN_TOOL.search(tool[0])
        if self._eat(_EACH):
            return self.statements("}")
        if self._eat(_FILTER):
            return self._arguments(opener=False)
        if first and (self._eat(_WMI) or self._eat(_LOOKUP)):
            return True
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
            self.builds |= self._sees(_EXPANDS) and not self._sees(_EXPANDS_KNOWN)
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
            opener = opener and not self._sees(_LITERAL) and not self._sees(_ON_DRIVE)
            self._open(opener)
            return self._string()
        self._open(opener)
        self.builds |= self._sees(_MATCHES)
        if self._eat(_VARIABLE):
            return self._members()
        return self._grouped()

    def _open(self, opener: bool) -> None:
        variable = _BY_VARIABLE.match(self._text, self._at) if opener else None
        if variable:
            self._opened.add(variable[1].lower())
        else:
            self.opens |= opener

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
        self.builds |= self._sees(_ONLY_SLASH) or self._sees(_MATCHES)
        if self._eat(_TEXT) or self._eat(_VARIABLE) or self._eat(_STATIC):
            return self._members()
        if self._eat(_MATH):
            return self._call()
        if self._sees(_QUOTE):
            return self._string() and self._members()
        return self._grouped()

    def _grouped(self) -> bool:
        if self._eat(_PARENTHESIS):
            return self._in_parentheses() and self._members()
        if self._eat(_GROUP):
            return self.statements(")") and self._members()
        if self._eat(_TABLE):
            return self._until("}", self._entry)
        return self._eat(_BLOCK) and self.statements("}")

    def _entry(self) -> bool:
        self.builds |= self._sees(_NAMED_COLUMN)
        return self._eat(_KEY) and self._statement()

    def _members(self) -> bool:
        while (
            self._text[self._at : self._at + 1] in (".", "[") and self._text[self._at : self._at + 2] != ".."
        ):
            known = self._sees(_KNOWN_PROPERTY)
            if self._eat(_PROPERTY):
                self.builds |= not known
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
        if self._eat(_STARTS_WITH_FOLDER):
            pass
        elif start := _EXPANSION.match(self._text, self._at):
            self._at = start.end()
            self._starts.add(start[0].lower())
        while not self._eat(_QUOTE):
            if self._eat(_IN_QUOTES):
                continue
            self.builds = True
            if self._eat(_EXPANSION):
                continue
            if not self._eat(_SUBEXPRESSION):
                return False
            start = self._at
            if not self.statements(")") or not _ends_there(self._text[start : self._at]):
                return False
        return True


def _ends_there(code: str) -> bool:
    """PowerShell metin içindeki $( ) kodunun sonunu, tırnaklara bakmadan ayraç sayarak bulur.

    Kodun içindeki `" ve "" işaretlerini de önce sadeleştirir; o zaman kod burada okunandan başka olur.
    """
    if "`" in code or '""' in code:
        return False
    depth = 1
    for index, char in enumerate(code):
        depth += (char == "(") - (char == ")")
        if depth == 0:
            return index == len(code) - 1
    return False
