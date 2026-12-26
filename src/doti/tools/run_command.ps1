# Modelin komutunu çalıştırır. shell.py bu metni, açıklamaları atıp -Command ile verir; dosya olarak çalışmaz.
$ProgressPreference='SilentlyContinue'
$OutputEncoding=[Console]::OutputEncoding=[Console]::InputEncoding=New-Object Text.UTF8Encoding $false
# Gizli pencere 120 sütundur; uzun yol ve ondan sonraki sütunlar sessizce atılmasın.
try{$host.UI.RawUI.BufferSize=New-Object Management.Automation.Host.Size 300,3000}catch{}
$PSDefaultParameterValues['Format-Table:AutoSize']=$true
&{
$text=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}'))
$errors=$null
$tree=[Management.Automation.Language.Parser]::ParseInput($text,[ref]$null,[ref]$errors)
if($errors){
$global:__nxErrors=@('Söz dizimi hatası, komut çalıştırılmadı.')+@($errors|%{'{0}. satır: {1}' -f $_.Extent.StartLineNumber,$_.Message})
$function:global:komut={$global:__nxErrors;$global:__nxOk=$false}
return
}
$edits=New-Object Collections.ArrayList
function Edit($at,$cut,$new){[void]$edits.Add(@($at,$edits.Count,$cut,$new))}
$own=@{}
foreach($f in $tree.FindAll({$args[0] -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){$own[$f.Name]=$f.Body}
# Çıktısı değişkene giden program boruyu tutmaz.
function Find-Native($block,$nested){
[bool]($block.FindAll({$args[0] -is [Management.Automation.Language.PipelineAst] -and $args[0].Parent.GetType().Name -match 'Block|Return'},$nested)|?{Test-Native $_})
}
function Test-Native($pipeline){
$last=$pipeline.PipelineElements[-1]
if($last -isnot [Management.Automation.Language.CommandAst]){return $false}
$name=$last.GetCommandName()
$body=if($name){$own[$name]}else{$last.CommandElements[0].ScriptBlock}
if($body){
if($name){$own[$name]=$null}
$found=Find-Native $body $true
if($name){$own[$name]=$body}
return $found
}
$found=if($name){$ExecutionContext.InvokeCommand.GetCommand($name,'All')}
if($found -is [Management.Automation.AliasInfo]){$found=$found.ResolvedCommand}
return "$($found.CommandType)" -notmatch 'Cmdlet|Function|Filter'
}
# PowerShell bütün komutu tek tabloya döker: sütunları farklı ikinci tablo görünmez, exit ya da hata bekleyen
# tabloyu siler. Bu yüzden her deyim kendi çıktısını yazar. Programlar buna katılmaz: arka planda bıraktıkları
# süreç boruyu açık tutup komutu bekletirdi.
function Split-Output($statements){
foreach($one in $statements){
switch($one.GetType().Name){
'PipelineAst'{
$value=$one.PipelineElements[-1].Expression
if($value -isnot [Management.Automation.Language.UnaryExpressionAst] -and $value.StaticType -ne [void] -and -not(Test-Native $one)){Edit $one.Extent.EndOffset 0 '|Out-Default'}
}
'IfStatementAst'{
foreach($clause in $one.Clauses){Split-Output $clause.Item2.Statements}
if($one.ElseClause){Split-Output $one.ElseClause.Statements}
}
'TryStatementAst'{
foreach($block in @($one.Body)+@($one.CatchClauses|%{$_.Body})+@($one.Finally)){if($block){Split-Output $block.Statements}}
}
{$one -is [Management.Automation.Language.LabeledStatementAst]}{
$inner=$one.FindAll({$args[0] -is [Management.Automation.Language.PipelineBaseAst] -or $args[0] -is [Management.Automation.Language.StatementAst]},$false)
if(-not($inner|?{$_.GetType().Name -match '^(Return|Exit)'}) -and -not(Find-Native $one $false)){
Edit $one.Extent.StartOffset 0 '.{'
# Dıştaki $? döngünün değil, blokunkidir; başarısızlık yeniden kurulur.
Edit $one.Extent.EndOffset 0 "`n`$global:__nxOk=`$?}|Out-Default;if(!`$global:__nxOk){gv __nxYok -ea Ignore}"
}
}
}
}
}
# Komut yarıda return ile biterse sona eklenen satır çalışmaz; başarısı return'den önce okunur. Eklenenler ayrı
# satırda durur: hata metni yalnızca kullanıcının yazdığı satırı göstersin.
foreach($jump in $tree.FindAll({$args[0].GetType().Name -match '^(Return|Break|Continue)StatementAst$'},$false)){
if($jump.Pipeline){
Edit $jump.Extent.StartOffset 6 ''
Edit $jump.Extent.EndOffset 0 "`n`$global:__nxOk=`$?;return"
}else{Edit $jump.Extent.StartOffset 0 "`n`$global:__nxOk=`$?`n"}
}
if($tree.EndBlock.Unnamed){
Split-Output $tree.EndBlock.Statements
Edit $text.Length 0 "`n`$global:__nxOk=`$?"
}elseif($tree.EndBlock){Edit ($tree.EndBlock.Extent.EndOffset-1) 0 "`n`$global:__nxOk=`$?`n"}
# Sondan başa: önceki yerler kaymaz, aynı yere eklenenler ekleniş sırasında kalır.
foreach($edit in @($edits|Sort-Object{$_[0]},{$_[1]} -Descending)){$text=$text.Remove($edit[0],$edit[2]).Insert($edit[0],$edit[3])}
$function:global:komut=[ScriptBlock]::Create($text)
}
$Error.Clear()
$global:__nxOk=$null
$global:LASTEXITCODE=0
# Döngü dışındaki bir break aşağıdaki satırları da atlamasın.
$global:__nxRan=$true
do{. komut
$global:__nxRan=$?}while($false)
if($null -eq $global:__nxOk){$global:__nxOk=$global:__nxRan -and -not $LASTEXITCODE}
# Uyarısını hata akışına yazan program (2>&1) başarısız sayılmaz.
if($LASTEXITCODE -eq 0 -and $Error.Count -and $Error[0].FullyQualifiedErrorId -like 'NativeCommandError*'){$global:__nxOk=$true}
# exit burada kullanılmaz: henüz ekrana dökülmemiş çıktıyı atar.
$host.SetShouldExit($(if($global:__nxOk){0}elseif($LASTEXITCODE){$LASTEXITCODE}else{1}))
