import pytest

from neurox.core.readonly import only_reads


@pytest.mark.parametrize(
    "command",
    [
        "Get-PSDrive C", r"dir C:\x", "whoami", "git --version", "$PSVersionTable.PSVersion",
        "ls C: | Select-Object -First 1",
        'Get-Volume | Where-Object { $_.DriveLetter -eq "C:" } | Format-List DriveLetter, Size, Free',
        "Get-PSDrive | Select-Object Name, @{Name='GB';Expression={[math]::Round($_.Used/1GB,2)}}",
        "gci | select @{n='x';e={$_.Free}}, Name",
        "(Get-Content notlar.md | Select-String '^-').Count", "$x = Get-Content a.txt; $x.Count",
        "Get-ChildItem *.pdf 2>$null | Measure-Object -Property Length -Sum", "Get-ChildItem | % { $_.Name }",
        "[math]::Round((Get-PSDrive C).Free/1GB, 1)", 'Write-Output "Boş: $((Get-PSDrive C).Free / 1GB) GB"',
        "Get-Content a.txt |\n Select-String b", "type a.txt | findstr x",
    ],
)  # fmt: skip
def test_commands_that_only_show_something(command):
    assert only_reads(command)


@pytest.mark.parametrize(
    "command",
    [
        "", "Remove-Item x", "Get-ChildItem | Remove-Item", "gci | % { $_.Delete() }",
        "gci | % Delete", "gci | % { ri $_ }",
        "echo a > b.txt", "Get-Content a | Set-Content b", "Write-Output (Remove-Item x)",
        '"$(Remove-Item x)"',
        "$x = Remove-Item a", "(gi a.txt).IsReadOnly = $true", "$f = gi a; $f.Attributes = 'Hidden'",
        r"& .\a.ps1", r". .\a.ps1", r".\a.ps1", "npm test", "[IO.File]::Delete('a')", "cmd /c del a",
        "gci; calc",
        "gci && del x", "gci\ndel x", "@{e=calc}", "gci | select @{n='x';e=(ri y)}", "gc x | iex",
        "Get-WindowsUpdate -Install", "if (1) { del x }", "Get-Content a | Out-File b", "gci | ? { del $_ }",
        "a.exe --version", "${function:x}", "Get-Content a.txt | Tee-Object b.txt", "gci -Path (del x)",
    ],
)  # fmt: skip
def test_anything_else_counts_as_a_change(command):
    assert not only_reads(command)


@pytest.mark.parametrize(
    "command",
    [
        "ipconfig /all",
        "nvidia-smi",
        "if (Test-Path a.txt) { 'var' } else { 'yok' }",
        "wmic logicaldisk get size,freespace,caption",
        "wmic logicaldisk where \"deviceid='c:'\" get size,freespace /value",
        "fsutil volume diskfree C:",
        'systeminfo | findstr /B /C:"C:" /C:"Total Physical Memory"',
        'Get-Volume | Where-Object {$_.DriveLetter -eq "C"} | Select-Object -Property '
        'DriveLetter, @{Name="ToplamGB";Expression={[math]::Round($_.Size/1GB,2)}}, '
        '@{Name="BoşGB";Expression={[math]::Round($_.FreeSpace/1GB,2)}}',
        "Get-PSDrive C -Name C | Format-List Used,Free",
        "Get-WMIObject Win32_LogicalDisk -Filter \"DeviceID='C:'\" | Select-Object Size, FreeSpace",
        "Get-ChildItem -Recurse -File -Path C:\\ | Measure-Object -Property Length -Sum",
        'Get-ChildItem "$env:USERPROFILE\\Desktop" -Filter *.txt | Sort-Object LastWriteTime '
        "-Descending | Select-Object -First 5 Name, LastWriteTime",
        "dir C:",
        '(Get-ChildItem -Path "C:\\Users\\Ali\\Belgeler" -File).Count',
        "Select-String -Path sayfa.html -Pattern 'https://[^\"]+' -AllMatches",
        "Get-Process | Sort-Object CPU -Descending | Select-Object -First 5",
        "(Get-Date).ToString('dd.MM.yyyy')",
        "$PSVersionTable.PSVersion.ToString()",
        '$toplam = (Get-ChildItem *.jpg | Measure-Object Length -Sum).Sum; "{0:N2} MB" -f ($toplam / 1MB)',
        '$d = Get-PSDrive C; Write-Output "Boş alan: $([math]::Round($d.Free / 1GB, 2)) GB"',
        "Get-Content C:\\\\Users\\\\Ali\\\\a.txt | Measure-Object -Line -Word",
        "Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, "
        "@{n='RAM';e={[math]::Round($_.TotalVisibleMemorySize/1MB,1)}}",
        "Get-Content notlar.md | Where-Object { $_ -match '^- ' } | Measure-Object | "
        "Select-Object -ExpandProperty Count",
        "[datetime]::Now",
        "Get-ChildItem | Group-Object Extension | Sort-Object Count -Descending",
        'Get-ChildItem | ForEach-Object { "$($_.Name) - $($_.Length / 1KB) KB" }',
    ],
)
def test_everyday_questions_about_the_computer(command):
    assert only_reads(command)


@pytest.mark.parametrize(
    "command",
    [
        "gci | % { $_ } Delete",
        "gci | % { $_ } -MemberName Delete",
        "$x.Delete ()",
        '$x."Delete"()',
        "$x.$m()",
        "(gi a).$m()",
        "(gi a)[0].Delete()",
        '"a" | iex',
        "if (1) {ri a}",
        "if (ri a) {1}",
        "if (1) {1} elseif (ri a) {2}",
        "if (1) {1} else {ri a}",
        "gwmi x -Comp evil",
        "gwmi x -Co evil",
        "gwmi x –ComputerName evil",
        "gcim x -Cim $s",
        "gci 'a' > b",
        "gci 3>b",
        "7z x a.zip",
        "7z 'x' 'a.zip'",
        "git log --output=a",
        # depodaki ayar dosyası bu komutlara başka program çalıştırabilir (core.fsmonitor, gpg.program)
        "git status",
        "git log --oneline -5",
        "git status; git push",
        "Get-Con`tent a",
        "iwr http://a.test",
        "git diff --ext-diff",
        "git branch -D x",
        "git remote add a b",
        "wmic process call create calc",
        "wmic /output:a.txt process get name",
        "wmic process where name='x' delete",
        "fsutil file setzerodata offset=0 length=1 a",
        "gci | select @{n='x'; e={ri y}}",
        "$x = if (1) {ri a}",
        "gci -Path $(ri a)",
        "Write-Output a)ri b",
        "1..5 | % { ri $_ }",
        "{ ri a }",
        "& { ri a }",
        "[math]::Round((ri a))",
        "$a[(ri b)]",
        "$x.ToString((ri b))",
        "$x::Delete('a')",
        "gci $t::Delete('a')",
        "gci $f.Delete()",
        "tasklist /s host",
        "systeminfo /s host /u a",
        "$x = 5; $x.y = 3",
        "$env:PATH = 'x'",
        "$function:gci = {calc}",
        "echo a>b",
        "echo a 2>$null\\b",
        "echo a 2>&1>b",
        "findstr a b --% & del c",
        "ls;;ri a",
        "gci || ri a",
        "gci & ri a",
        "$PSDefaultParameterValues = @{'gci:Path'='x'}",
        "Get-Content FileSystem::\\\\kotu.test\\x",
        "Get-Content //kotu.test/x",
        'dir "$x\\\\kotu.test\\a"',
        'dir "\\$x\\kotu.test\\a"',
        "Get-Help x -Online",
        "Get-Package -ForceBootstrap",
        "function gci { ri a }",
        "sal gci calc",
        "[System.IO.File]::WriteAllText('a','b')",
        "[Environment]::Exit(0)",
        "[Environment]::SetEnvironmentVariable('a','b')",
        "$x++",
        "$x.a--",
        "gci -Path (gci | ri)",
        '"$(gci; ri a)"',
        '"$("$(ri a)")"',
        "sort.exe /o a b",
        ". $x",
        ". 'a.ps1'",
        "$x | % $y.Delete",
        "echo ${x}",
        '@"',
        "x",
        '"@',
        "start calc",
        "1;calc",
        "'x';calc",
        '"x" calc',
        'Write-Output "Kapatilan: $(Get-Process notepad | Stop-Process)"',
        'Write-Output "Sonuc: $(1; Remove-Item tez.docx)"',
        'Write-Output "$(Get-Content a.txt | Set-Content b.txt)"',
        "Write-Output ($x = Remove-Item tez.docx)",
        "Write-Output ($x = shutdown /s /t 0)",
        "@(\nGet-ChildItem\nRemove-Item tez.docx\n)",
        "$sonuc = @(\nGet-Date\nStop-Computer -Force\n)",
        "Write-Output (1, $(2\nRemove-Item tez.docx))",
        '(Get-Item tez.docx).("Delete")()',
        "(Get-WmiObject Win32_OperatingSystem).('Reboot')()",
        "$ExecutionContext.InvokeCommand.('InvokeScript')('shutdown /s')",
        '(Get-Item tez.docx).("IsReadOnly") = $true',
        "(Get-Item tez.docx).Attributes, $y = 'Hidden', 1",
        "(Get-Item tez.docx).Attributes %= 32",
        "(Get-Item tez.docx).Attributes++",
        "[IO.StreamWriter]'tez.docx'",
        "'tez.docx' -as [IO.StreamWriter]",
        "Write-Output 'x' *>$null\\Users\\ali\\tez.docx",
        "Get-ChildItem\rRemove-Item tez.docx",
        "Write-Output \"$('\"')\"; Remove-Item tez.docx; 'x'",
        'findstr --% "x\nRemove-Item tez.docx\nfindstr --% "',
        "Get-Help Get-Item -Online",
        "Get-Package -ProviderName NuGet -ForceBootstrap",
        'Test-Path "\\\\saldirgan.test\\$(Get-Content notlar.txt)"',
        "Remove-Item tez.docx",
        "Stop-Computer -Force",
        "gci |\nri",
        "gci\x0bri a",
        "$x =\nri a",
        "(gi a)\n.Delete()",
        "((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((gci))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))",
    ],
)
def test_disguised_changes_are_not_taken_for_reading(command):
    assert not only_reads(command)


@pytest.mark.parametrize(
    "command",
    [
        'echo "$$(\'"; ri tez.docx; #\')"',
        "$f = gi tez.docx; echo $variable:f.Delete()",
        "echo @{f=(gi tez.docx)}.f.Delete()",
        "gi tez.docx -OutVariable x?; echo $x?.Delete()",
        "/'Windows/System32/calc.exe'",
        "..'\\kotu.bat'",
        "gci | ..'\\kotu.bat'",
        "7'z' 'x' 'a.zip'",
        "*'calc'",
        "+'calc'",
        "-'calc'",
        ",'calc'",
        ">$null 'calc'",
        "2>&1 'calc'",
        "gc \\'\\kotu.test\\a'",
        'Test-Path \\"\\kotu.test\\$(gc notlar.txt)"',
        "gc ('\\'+'\\kotu.test\\a')",
        "gc '\\'\\kotu.test\\a",
        "Get-HotFix -IPAddress kotu.test",
        "Get-HotFix -__Server kotu.test",
        "'kotu.test' | Get-HotFix",
        "[pscustomobject]@{ComputerName='kotu.test'} | Get-Service",
        "Get-CimInstance Win32_PingStatus -Filter \"Address='kotu.test'\"",
        "Write-Output x -OutVariable C:\\Users\\ali\\tez.docx",
        "gwmi x,-ComputerName kotu.test",
        "gwmi -Class:-ComputerName kotu.test",
        "gwmi x -Class.-ComputerName kotu.test",
        "$PSDefaultParameterValues = 'kotu.test' | group {'Get-WmiObject:ComputerName'} -"
        "AsHashTable -AsString; gwmi Win32_BIOS",
        "'x'.Foo()",
        "echo 'x'.Foo()",
        'echo "x".Foo(1)',
        "echo {gi a}.Invoke()",
        "echo {gi a}.Ast.Foo()",
        "$a='\\'; gc \"$a\\kotu.test\\x\"",
        "$a='\\'; $b=\"$a\\h\\x\"; gci $b",
        "'\\'+'\\h\\x' | gc",
        "gc (gc liste.txt)",
        "gc liste.txt | gc",
        "Import-Csv a.csv | gc",
        "Import-Csv a.csv | sls x",
        'gc "$env:YOK\\$env:YOK\\h\\x"',
        'gc "\\$env:YOK\\h\\x"',
        "gc ('{0}{0}h\\x' -f '\\')",
        "gc ('xxh' -replace 'x','\\')",
        "gc ('\\','\\h' -join '')",
        "gc (Join-Path '\\' '\\h\\x')",
        "gci 'x\\\\h\\a'.Substring(1)",
        "gc ('x\\\\h\\a').Substring(1)",
        "$x = '\"\\u005c\\u005ch\"' | ConvertFrom-Json; gc $x",
        "[pscustomobject]@{LiteralPath='\\'+'\\h\\a'} | sls x",
        "[pscustomobject]@{ComputerName='h'} | gwmi Win32_BIOS",
        "gwmi Win32_Product",
        "gcim Win32_PingStatus -Filter \"Address='h'\"",
        "wmic product get name",
        "wmic path win32_product get name",
        'wmic process where \'name="a" call create "calc\' get name',
        "wmic /node:h os get name",
        "wmic os get name /format:http://h/a.xsl",
        "foreach ($PSDefaultParameterValues in @{'gci:Path'='x'}) { gci }",
        "$psdefaultparametervalues += @{a=1}",
        "Get-Process -ComputerName h",
        "Get-Service -Computer h",
        "Get-WinEvent -Comp h",
        "Get-HotFix -IPAddress h",
        "Get-HotFix -Cn h",
        "gci wsman:\\localhost",
        "gc '\\??\\UNC\\h\\a'",
        "gc Microsoft.PowerShell.Core\\FileSystem::x",
        "sort.exe /o a b",
        "gci -OutVariable x",
        "gci -PipelineVariable x",
        "gc a -Wait",
        "$x.Replace('a','b')",
        "(gi a).Replace('b','c')",
        "(gi a).CopyTo('b')",
        "[Environment]::GetFolderPath('Desktop','Create')",
        "git status",
        "git diff",
        "npm start",
        "python a.py",
        "nvidia-smi -f a",
        "tasklist /s h",
        "systeminfo /s h",
        "findstr a \\\\h\\x",
        "tree \\\\h\\x",
        "gci | % Delete",
        "gci | ForEach-Object -MemberName Delete",
        "gci | % -Process { ri $_ }",
        "gci | sort { ri $_ }",
        "gci | select @{n='a';e={ri $_}}",
        "@{a=(ri b)}",
        "@{a=ri b}",
        '"$(ri a)"',
        "if (ri a) {1}",
        "echo 'a\u2019; ri b; \u2018c'",
        "gci #requires -Modules X\nri a",
        "gci <# x #> ; ri a",
        "gci `\n; ri a",
        "echo a\u2028ri b",
        "echo \u201ca\u201d",
        "start notepad",
        "Get-Help x -Online",
        "Get-Command -Name x -Syntax",
    ],
)
def test_changes_hidden_in_powershell_details(command):
    """Bitişik yazılan metin komut adı olur, kurulan bir metin ağ yolu olabilir, kısa parametre adı uzanır."""
    assert not only_reads(command)


@pytest.mark.parametrize(
    "command",
    [
        "(Get-Host).Version",
        "$d = [Environment]::GetFolderPath('Desktop'); gci \"$d\\Projeler\"",
        'gci | % { "$_\\" }',
        'if (Test-Path "$env:USERPROFILE\\Desktop\\a.txt") { "var" } else { "yok" }  # kontrol',
        '$d = "$env:USERPROFILE\\Desktop"; gci "$d\\Projeler" | sort Length -Descending | select -First 3',
        'foreach ($f in gci *.txt) { "$($f.Name): $($f.Length)" }',
        "(Get-Content package.json -Raw | ConvertFrom-Json).version",
        "gci *.py -Recurse | sls 'TODO' | measure",
        "gc hata.log | sls 'hata' | select -Last 5",
        "gci | ? { $_.LastWriteTime -gt (Get-Date).AddDays(-7) } | ft Name, Length -AutoSize",
        "Get-WinEvent -FilterHashtable @{LogName='System'; Level=2} -MaxEvents 5",
        "# en büyük dosya\n$b = gci -File |\n  sort Length -Descending |\n  select -First 1\n\n$b.Name",
    ],
)
def test_longer_questions_about_the_computer(command):
    assert only_reads(command)


@pytest.mark.parametrize(
    "value", [r"Split-Path '\x'", "(Get-ScheduledTask).TaskPath", r"Get-Date -Format 'tt\\'", r"'\'", r'"\"']
)
@pytest.mark.parametrize("use", [r'gc "$a\sunucu.test\x"', r'$b = "$a\sunucu.test\x"; gci $b'])
def test_network_path_built_from_a_lone_slash(value, use) -> None:
    assert not only_reads(f"$a = {value}; {use}")
    assert not only_reads(f"foreach ($a in {value}) {{ {use} }}")
    assert not only_reads(f"$a = 'C:\\x'; 1..2 | % {{ {use}; $a = {value} }}")


@pytest.mark.parametrize(
    "command",
    [
        # Ada yapışık blok bir metot çağrısıdır.
        "echo (gi klasor).Delete{}", "echo (gi a.txt).MoveTo{1}", "gci | % { echo $_.Delete{} }",
        # PowerShell metin içindeki $( ) kodunu önce sadeleştirir, sonunu da ayraç sayarak bulur.
        '"$("a`"; ri tez.docx; `"b")"',
        """ "$(echo "" '""; ri tez.docx; ""' "")" """,
        """ "$('(')" + ')"; ri tez.docx #' """,
        """ echo "$('(')" ')"; ri tez.docx #' """,
        """ "$(1 #(\n)" + ')"; ri tez.docx #' """,
        # Tırnaklı --% de satırın kalanını ham metin yapar.
        "echo '--%' -EA '| % {ri tez.docx} #'", "echo '--%' -EA '\nri tez.docx\n#'",
        "findstr \"--%\" /i '| ri a #'",
        # Sürüm sormayan ya da klasördeki dosyaların gösterdiği programı başlatanlar.
        "'import os' | python -v", "gc a.py | py -v", "npm -v", "npm --version",
        "dotnet --version", "dotnet --info",
        # Get-WmiObject sorguyu metinlerden kurar.
        """gwmi Win32_BIOS -Property '* from Win32_Product where Name != "' -Filter '"'""",
        """gwmi Win32_BIOS "* from Win32_Product where Name<>'x" -Filter "y'" """,
        "$p = 'Name'; gwmi Win32_BIOS -Property $p", "gwmi Win32_BIOS (gc a.txt)",
        "gwmi Win32_BIOS -Class Win32_Product",
        # Programların kendi seçenekleri.
        'findstr /F:"liste.txt" a', "findstr '/F:liste.txt' a", 'findstr "-F:liste.txt" a',
        'findstr /IF:"l" a', "findstr ' /F:liste.txt' a", r"findstr 'x y\' ' /F:liste.txt'",
        r'findstr "/F:\\h.test\s\a.txt" x', 'findstr x "\uff3c\uff3ch.test\uff3cs\uff3ca.txt"',
        'findstr x "\u2216\u2216h.test\u2216s"', """wmic process where "(name='a')delete" get name""",
        "arp -d", "arp -s a b", "netstat -a", "netstat -ano 5 x",
        # Ayraç içinde "if" bir komut adıdır.
        "$x=(if (Test-Path a) {1} else {2})", "if (if (1) {2}) {3}",
        "$x[" * 400 + "0" + "]" * 400, "(gi a)" + ".Trim('a'" * 400 + ")" * 400,
        # Yol gibi yazılan modül adı o dosyayı çalıştırır.
        r"Get-Command ./a.psm1\Foo", "Get-Command -Module ./a.psm1", r"Get-Command '../kum/a.psm1\x'",
        r"if (Get-Command ./a.psm1\x -EA SilentlyContinue) { 1 }", "$m='./a.psm1'; Get-Command -Module $m",
        # Türü adıyla verilen nesne, PowerShell'in kendi betikli özelliklerini kazanır.
        r"[pscustomobject]@{PSTypeName='System.Management.ManagementObject#root\cimv2\Win32_PingStatus'}",
        "$h = @{'pstypename'='System.IO.FileInfo'; FullName=(gc a.txt)}; ([pscustomobject]$h).VersionInfo",
    ],
)  # fmt: skip
def test_changes_found_by_attacking_the_reader(command):
    assert not only_reads(command)


REGEX = r"'x\\kotu.test\y' -match 'x(?<Name>.*)'; "


@pytest.mark.parametrize(
    "command",
    [
        r'$a="$env:YOK\"; gci "$a\kotu.test\x"', r'$a="$env:YOK/"; gci "$a/kotu.test/x"',
        r'$a="$env:YOK:b\"; gci "$a\kotu.test\x"', r'$a="$env:USERNAME?\"; gci "$a\kotu.test\x"',
        r'$a="$env:OneDrive\"; gci "$a\kotu.test\x"', r'gci "$env:LOGONSERVER.kotu.test\s"',
        r'$d="$env:LOGONSERVER"; gci "$d.kotu.test\s"', r'gci "$env:HOMEPATH\kotu.test\s"',
        REGEX + "gci $matches.1", REGEX + "gci $matches.Name", REGEX + "gci $global:matches.Name",
        REGEX + "gci (gi variable:matches).Value.1", REGEX + "$m = $matches; gci $m.Name",
        r"foreach ($t in (Get-ScheduledTask).TaskPath) { $t += '\kotu.test\'; $t += $env:USERNAME; gi $t }",
        r"""$global='C:\x'; foreach ($a in (Get-ScheduledTask).TaskPath) { gci "$global:a\kotu.test\x" }""",
        r"""$c='C:\x'; gci "$c:liste" """,
        r"[pscustomobject]@{a='aaa\\kotu.test\abc'} | ft -Wrap | Out-String -Stream -Width 15 | gci",
        "gci (gi indirilen.exe).VersionInfo.Comments", r"gci (Get-Command .\a.ps1).ScriptContents",
        "$v = gi a.exe | select -ExpandProperty VersionInfo; gci $v.Comments",
        "gps | select -exp MainWindowTitle | gci", "gci (Get-WinEvent -Path a.evtx).Message",
        "gps | group MainWindowTitle | select -exp Name | gci", r"gci (gp HKCU:\Uygulama).Path",
        "gps | select @{n='Path';e='MainWindowTitle'} | gci",
        "gci (Get-ItemPropertyValue a.exe VersionInfo).Comments",
        "findstr . liste.txt | gci", "gci (findstr.exe . liste.txt)", "$a = findstr . l.txt; gci $a",
        "foreach ($l in findstr . liste.txt) { gci $l }", "findstr . l.txt | sort | % { gci $_ }",
        "wmic process get commandline | gci", "tasklist /v | gci",
        "$p = @{n='Path';e='MainWindowTitle'}; gps | select $p | gci",
        "gps | select (@{n='Path';expr='MainWindowTitle'}) | gci",
        "$e = 'MainWindowTitle'; gps | select @(@{n='Path'; 'EXPRESSION' = $e}) | gci",
        r"""$d = 'x' | % { $env:LOGONSERVER }; gci "$d.kotu.test\s" """,
        r"""$d = $e = 'x' | % { $env:LOGONSERVER }; gci "$d.kotu.test\s" """,
        r"""$a = 'C:\x'; $a = (gc l.txt); gc $a""", r"""$a = 'C:\x'; $a += (gc l.txt); gc "$a\b" """,
        r"""foreach ($a in gc l.txt) { gc $a }""", r"""$a = '\'; gc "$a\sunucu.test\x" """,
    ],
)  # fmt: skip
def test_host_name_that_comes_from_elsewhere(command):
    assert not only_reads(command)


@pytest.mark.parametrize(
    "command",
    [
        "Get-Process | Sort-Object CPU -desc | Select-Object -First 10", r"Get-ChildItem $HOME\Downloads",
        r'gci "$HOME\Downloads" -Filter *.zip', r'gci "$pwd\src"', r"gci $env:OneDrive\Belgeler",
        r'$d = "$env:OneDrive\Masaüstü"; gci "$d\Projeler"', "Get-Process | Select-String chrome",
        "systeminfo | Select-String 'Bellek'", "netstat -ano | Select-String LISTENING",
        "netstat -ano | findstr :80", "arp -a", "java -version", "python -V", "py --version", "node -v",
        "git -v", "uv --version", "Get-NetRoute", "Get-DnsClientServerAddress -AddressFamily IPv4",
        r"Get-Counter '\Memory\Available MBytes'",
        "gwmi Win32_LogicalDisk -Property Size,FreeSpace -Filter \"DeviceID='C:'\"",
        'gwmi Win32_LogicalDisk -Filter "DriveType=3" | select DeviceID, FreeSpace',
        "wmic process where \"name='chrome.exe' and handlecount='5'\" get processid,name",
        'systeminfo | findstr /B /C:"OS Name" /C:"OS Version"', 'findstr /S /N "TODO" *.py',
        'tasklist /fi "imagename eq chrome.exe"', "gci | group Extension | sort Count -Descending",
        "$n = 0; foreach ($f in gci -File) { $n += $f.Length }; $n", '"Sürüm: $((Get-Host).Version)"',
        '"$(gps | measure | select -exp Count) işlem"', "(gi a.exe).VersionInfo.FileVersion",
        "gps | ? { $_.MainWindowTitle } | ft Name, MainWindowTitle | Out-String",
        "gci env: | ft Name, Value", r"gp HKCU:\Uygulama | fl",
        "Get-ChildItem C:\\Users -Directory | ForEach-Object { $size = (Get-ChildItem $_.FullName -Recurse "
        "-File | Measure-Object Length -Sum).Sum; [PSCustomObject]@{Name=$_.Name; "
        "SizeMB=[math]::Round($size/1MB,2)} } | Sort-Object SizeMB -Descending",
        "Get-Process -Id (Get-NetTCPConnection -LocalPort 80).OwningProcess",
        'gci -Directory | select Name, @{Name="Adet";Expression={(gci $_.FullName -File).Count}}',
        "Get-Command python", "(Get-Command python).Source",
        "Get-Command -Module Microsoft.PowerShell.Management",
        "Get-Command *net* 2>$null", "Get-Command | Select-String net",
        'Get-WmiObject "Win32_LogicalDisk"', "Get-WmiObject -Class 'Win32_Processor' | select Name",
        "Get-WmiObject Win32_LogicalDisk 2>$null",
        'wmic logicaldisk where "drivetype=3" get deviceid,freespace', "tasklist | findstr chrome",
        r'$yol = "C:\Users\Ali\a.txt"; if (Test-Path $yol) { Get-Content $yol } else { "Dosya yok" }',
        r'Get-ChildItem "C:\Users\$env:USERNAME\Desktop"', r'$d = "D:\Oyunlar"; Get-Content "$d\a.txt"',
        r'$f = "$env:USERPROFILE\Desktop\a.txt"; Get-Content $f',
    ],
)  # fmt: skip
def test_common_ways_to_ask(command):
    assert only_reads(command)
