; Inno Setup 6 tarifi. Sürüm ve klasörler paket/yap.py'den gelir.
#ifndef Surum
  #error "Doğrudan değil: uv run --group paket python paket/yap.py"
#endif

[Setup]
AppId={{6B0F6C1E-6E0B-4C0D-9B57-2D3B5E0A7C41}
AppName=Doti
AppVersion={#Surum}
AppVerName=Doti {#Surum}
AppPublisher=Doti
VersionInfoVersion={#Surum}
; Yönetici izni istemez, yalnızca kuran kullanıcıya kurulur.
PrivilegesRequired=lowest
DefaultDirName={autopf}\Doti
DisableProgramGroupPage=yes
DisableDirPage=auto
; llama.cpp ve WebView2 64 bit; pythonnet .NET Framework 4.7.2 ister (Windows 10 1809'da var).
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
; doti/core/program.py: RUNNING. Açıkken ne üstüne kurulur ne kaldırılır.
AppMutex=DotiAcik
; Eski sürüm silindikten sonra vazgeçilirse geride çalışmayan bir Doti kalırdı.
AllowCancelDuringInstall=no
SetupIconFile=..\src\doti\gui\doti.ico
UninstallDisplayIcon={app}\doti-pencere.exe
UninstallDisplayName=Doti
WizardStyle=modern dynamic
Compression=lzma2/max
SolidCompression=yes
; doti.exe ile doti-pencere.exe'nin 26 MB'ı aynıdır; sözlük (KB) ikisini de görünce bir kez yazılır.
LZMADictionarySize=65536
OutputDir=..\dist
OutputBaseFilename=Doti-Kurulum-{#Surum}

[Languages]
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Messages]
; Inno'nun Türkçesi burada olmayan "Sonraki" düğmesini söylüyor.
tr.ReadyLabel2a=Başlamak için Kur'a, seçimlerini değiştirmek için Önceki'ye bas.
tr.ReadyLabel2b=Başlamak için Kur'a bas.
tr.SetupAppRunningError=Doti şu anda açık.%n%nSaatin yanındaki Doti simgesine sağ tıklayıp "Çık" de, sonra devam etmek için Tamam'a bas.
tr.UninstallAppRunningError=Doti şu anda açık.%n%nSaatin yanındaki Doti simgesine sağ tıklayıp "Çık" de, sonra devam etmek için Tamam'a bas.
en.SetupAppRunningError=Doti is currently running.%n%nRight-click the Doti icon next to the clock and choose "Çık" (Exit), then click OK to continue.
en.UninstallAppRunningError=Doti is currently running.%n%nRight-click the Doti icon next to the clock and choose "Çık" (Exit), then click OK to continue.

[CustomMessages]
tr.RemoveData=Doti'nin verileri de silinsin mi?%n%nSohbetler, hafıza, ayarlar, kayıtlı API anahtarları ve indirilen modeller (birkaç GB). Bu geri alınamaz.%n%nYeniden kuracaksan Hayır de.
en.RemoveData=Also delete Doti's data?%n%nChats, memory, settings, saved API keys and downloaded models (several GB). This cannot be undone.%n%nChoose No if you plan to reinstall.
tr.LeftRecords=Windows'taki bazı Doti kayıtları silinemedi.%n%nElle silebilirsin: Kimlik Bilgileri Yöneticisi'nde adında "Doti" geçen kayıtlar, Görev Zamanlayıcı'da "Doti" klasörü.
en.LeftRecords=Some Doti records in Windows could not be deleted.%n%nYou can delete them yourself: entries with "Doti" in their name in Credential Manager, and the "Doti" folder in Task Scheduler.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Eski sürümün artık kullanılmayan dosyaları yenisine karışmasın.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Doti\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; Kimlik gui/shell.py'dekiyle aynı: görev çubuğuna sabitlenen simge ile açılan pencere tek düğme olur.
Name: "{autoprograms}\Doti"; Filename: "{app}\doti-pencere.exe"; AppUserModelID: "Doti"
Name: "{autodesktop}\Doti"; Filename: "{app}\doti-pencere.exe"; AppUserModelID: "Doti"; Tasks: desktopicon

[Run]
Filename: "{app}\doti-pencere.exe"; Description: "{cm:LaunchProgram,Doti}"; Flags: nowait postinstall skipifsilent

[Code]
var
  RemoveData: Boolean;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Arguments: String;
  Code: Integer;
begin
  if Step = usUninstall then
  begin
    // Sessiz kaldırmada sorulmaz, veriler kalır.
    RemoveData := not UninstallSilent and
      (MsgBox(CustomMessage('RemoveData'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES);
    // Windows Görev Zamanlayıcı'daki Doti görevleri her durumda silinir: açacakları program artık yok.
    Arguments := '--kaldir';
    if RemoveData then
      Arguments := Arguments + ' anahtarlar';
    if not Exec(ExpandConstant('{app}\doti.exe'), Arguments, '', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then
      if not UninstallSilent then
        MsgBox(CustomMessage('LeftRecords'), mbInformation, MB_OK);
  end
  else if (Step = usPostUninstall) and RemoveData then
  begin
    DelTree(ExpandConstant('{localappdata}\Doti\v3'), True, True, True);
    RemoveDir(ExpandConstant('{localappdata}\Doti'));
  end;
end;
