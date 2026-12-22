"""Komut yalnızca bilgi mi gösteriyor?

Böyle bir komut, okuma araçları gibi, bir şey değiştirmez: niyet sorusu gerekmez, "yaptım" sözünü de
doğrulamaz. Bu bir izin kararı değildir. Emin olunmayan her yazılış değiştiren komut sayılır.
"""

from __future__ import annotations

import re

from neurox.core.command_guard import _stages

_NOUNS = (
    "ChildItem|Content|Item|ItemProperty|ItemPropertyValue|Location|Process|Service|Date|Volume|PSDrive|Disk"
    "|PhysicalDisk|Partition|ComputerInfo|CimInstance|WmiObject|NetAdapter|NetIPAddress|NetIPConfiguration"
    "|NetTCPConnection|FileHash|Acl|Command|Help|Member|Unique|Culture|TimeZone|HotFix|EventLog|WinEvent"
    "|Package|AppxPackage|StartApps|Printer|ScheduledTask|LocalUser|Random|Module|Alias|Uptime"
)
_READER = re.compile(
    rf"(?:Get-(?:{_NOUNS})|(?:Select|Where|Sort|Measure|Group|Compare)-Object|Select-String|Test-Path"
    r"|Resolve-Path|Split-Path|Join-Path|Format-(?:Table|List|Wide)|Out-String|Write-(?:Output|Host)"
    r"|ConvertTo-(?:Json|Csv)|ConvertFrom-(?:Json|Csv)|Import-Csv"
    r"|gci|gc|gi|gp|gl|gm|gps|gsv|gcim|gwmi|dir|ls|cat|type|pwd|echo|select|sls|where|\?|measure|group|ft|fl"
    r"|findstr|tree|hostname|ver|systeminfo|tasklist|whoami|driverquery)(?:\.exe)?",
    re.IGNORECASE,
)
_VERSION = re.compile(
    r"\s*(?:python|py|node|npm|git|java|dotnet|uv|pip)(?:\.exe)?\s+(?:--version|-v)\s*", re.IGNORECASE
)
_EACH = re.compile(r"\s*(?:%|foreach|foreach-object)\s*", re.IGNORECASE)  # ardından { ... } gelir
_QUIET = re.compile(r"[2*]>\s*(?:\$null|&1)(?!\w)", re.IGNORECASE)
# Metodlar dosya silebilir, > yazar, & ve . betik çalıştırır, .IsReadOnly = $true dosyayı değiştirir;
# ` ile # komutun kalanını saklayabilir.
_UNSURE = re.compile(
    r"[>&`#“”„‘’‚‛]|@[\"']|\.\s*[\w$\"']+\s*(?:\(|[-+*/]?=(?!=))|(?<!\[math\])::|\$\{", re.IGNORECASE
)
_NESTED = re.compile(r"\(\s*([a-z?%.\\][^\s()]*)", re.IGNORECASE)  # Write-Output (Remove-Item x)
_ASSIGN = re.compile(r"\s*\$\w+\s*=(?!=)")
_COLUMN = re.compile(
    r"\s*@?\s*[a-z]+\s*=\s*(\"[^\"$]*\"|'[^']*'|\$\w+|\d+)?\s*", re.IGNORECASE
)  # @{Name='GB'; ...}
_VALUE = re.compile(r"\s*(?:[$\"'\d@(\[,-]|$)")  # $_.Length -gt 5, "metin", (1 + 2)


def only_reads(command: str) -> bool:
    command = _QUIET.sub(" ", command)
    if _UNSURE.search(command) or not all(_READER.fullmatch(word) for word in _NESTED.findall(command)):
        return False
    return bool(command.strip()) and all(_stage_reads(text) for _, text in _stages(command))


def _stage_reads(text: str) -> bool:
    if assigned := _ASSIGN.match(text):
        text = text[assigned.end() :]
    if _VERSION.fullmatch(text) or _EACH.fullmatch(text) or _COLUMN.fullmatch(text):
        return True
    word = text.strip().lstrip("@($").split(maxsplit=1)[:1]
    if word and _READER.fullmatch(word[0].rstrip(")")):
        return True
    return bool(_VALUE.match(text)) and "=" not in text
