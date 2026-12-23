# Komutları yalnızca ayrıştırır, hiçbirini çalıştırmaz. Bilinen parçaların dışında kalan her şeyi yazar.
param([string]$In, [string]$Out)
$commands = 'get-childitem gci dir ls get-item gi get-itemproperty gp get-filehash test-path resolve-path get-content gc cat type select-string sls import-csv get-process gps get-service gsv get-volume get-psdrive get-disk get-computerinfo get-date get-location pwd get-command get-hotfix get-winevent get-ciminstance gcim get-wmiobject gwmi get-nettcpconnection get-printer get-netadapter select-object select where-object where ? sort-object sort measure-object measure group-object group compare-object foreach-object foreach % format-table ft format-list fl out-string write-output echo write-host convertto-json convertfrom-json convertto-csv get-member gm get-random join-path split-path python node git ipconfig whoami hostname nvidia-smi tasklist systeminfo wmic fsutil tree findstr netstat arp'.Split(' ')
$parameters = 'path literalpath childpath filter include exclude recurse force depth file directory hidden name property expandproperty first last skip unique descending sum average maximum minimum line word pattern allmatches simplematch quiet context encoding raw totalcount head tail autosize wrap object parent leaf format id class classname algorithm logname newest maxevents listavailable erroraction ea eq ne gt ge lt le like match notmatch contains in cmatch version v desc exp ano a'.Split(' ')
$methods = 'tostring toupper tolower toshortdatestring trim trimend trimstart split substring startswith endswith contains indexof padleft padright adddays addhours addminutes round floor ceiling truncate abs min max getfolderpath getdrives'.Split(' ')
$types = 'int long double decimal string datetime timespan version pscustomobject math environment system.math system.environment system.datetime io.driveinfo system.io.driveinfo'.Split(' ')
$nodes = 'ScriptBlockAst NamedBlockAst PipelineAst CommandExpressionAst StatementBlockAst IfStatementAst ForEachStatementAst ParenExpressionAst SubExpressionAst ArrayExpressionAst ArrayLiteralAst HashtableAst ScriptBlockExpressionAst ExpandableStringExpressionAst ConstantExpressionAst StringConstantExpressionAst MemberExpressionAst IndexExpressionAst BinaryExpressionAst'.Split(' ')
$self = 'ps\w*|\w*preference|ofs|home|pwd|input|args|host|error|matches|this|true|false|null'
$found = foreach ($text in ([IO.File]::ReadAllText($In) | ConvertFrom-Json)) {
  $tokens = $null; $errors = $null
  $tree = [Management.Automation.Language.Parser]::ParseInput([string]$text, [ref]$tokens, [ref]$errors)
  if ($errors.Count) { continue }  # ayrıştırılamayan komutun hiçbir parçası çalışmaz
  foreach ($node in $tree.FindAll({ $true }, $true)) {
    $kind = $node.GetType().Name; $bad = $false
    switch ($kind) {
      'CommandAst' {
        $name = $node.GetCommandName()
        $bad = "$($node.InvocationOperator)" -ne 'Unknown' -or $null -eq $name -or $commands -notcontains $name
      }
      'CommandParameterAst' { $bad = $parameters -notcontains $node.ParameterName }
      'InvokeMemberExpressionAst' {
        $bad = $node.Member -isnot [Management.Automation.Language.StringConstantExpressionAst] -or
          $methods -notcontains $node.Member.Value
      }
      'AssignmentStatementAst' {
        $bad = $node.Left -isnot [Management.Automation.Language.VariableExpressionAst] -or
          $node.Left.VariablePath.UserPath -match "^($self)$|:"
      }
      'VariableExpressionAst' { $bad = $node.Splatted -or $node.VariablePath.UserPath -match '^(function|alias):' }
      'FileRedirectionAst' { $bad = $node.Location.Extent.Text -ne '$null' }
      'MergingRedirectionAst' { }
      'UnaryExpressionAst' { $bad = "$($node.TokenKind)" -match 'PlusPlus|MinusMinus' }
      'TypeExpressionAst' { $bad = $types -notcontains $node.TypeName.FullName }
      'TypeConstraintAst' { $bad = $types -notcontains $node.TypeName.FullName }
      'ConvertExpressionAst' { }
      default { $bad = $nodes -notcontains $kind }
    }
    if ($kind -like '*String*' -and $node.Value -match '^[\\/]{2}') { $bad = $true }
    if ($bad) { "$text`t<<$kind>>`t$($node.Extent.Text)"; break }
  }
}
[IO.File]::WriteAllText($Out, ($found -join "`0"), (New-Object Text.UTF8Encoding $false))
