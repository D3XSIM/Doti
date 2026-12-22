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
        "Get-Content a # açıklama", "Get-Con`tent a", "iwr http://a.test", "git status; git push",
    ],
)  # fmt: skip
def test_anything_else_counts_as_a_change(command):
    assert not only_reads(command)
