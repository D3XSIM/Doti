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
; INSTALLING. Kurulum sürerken açılan Doti hemen kapanır.
SetupMutex=DotiKuruluyor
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
; Dil yalnızca Windows'unki aşağıda yoksa sorulur. Doti'nin kendi dili buna değil Windows'a ve ayara bakar.
ShowLanguageDialog=auto

[Languages]
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "de"; MessagesFile: "compiler:Languages\German.isl"
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"
; Inno'nun Çincesi yok, orada İngilizce sorulur.

[Messages]
; Inno'nun Türkçesi burada olmayan "Sonraki" düğmesini söylüyor.
tr.ReadyLabel2a=Başlamak için Kur'a, seçimlerini değiştirmek için Önceki'ye bas.
tr.ReadyLabel2b=Başlamak için Kur'a bas.
; Inno bunu başka bir Doti kurulumu açıkken de gösterir.
tr.SetupAppRunningError=Doti ya da başka bir Doti kurulumu şu anda açık.%n%nDoti açıksa saatin yanındaki simgesine sağ tıklayıp "Çık" de, kurulum açıksa bitmesini bekle. Sonra Tamam'a bas.
tr.UninstallAppRunningError=Doti şu anda açık.%n%nSaatin yanındaki Doti simgesine sağ tıklayıp "Çık" de, sonra devam etmek için Tamam'a bas.
en.SetupAppRunningError=Doti or another Doti setup is currently running.%n%nIf Doti is open, right-click its icon next to the clock and choose "Exit" ("Çık" in versions before 3.2). If another setup is open, wait until it finishes. Then click OK to continue.
en.UninstallAppRunningError=Doti is currently running.%n%nRight-click the Doti icon next to the clock and choose "Exit" ("Çık" in versions before 3.2), then click OK to continue.
de.SetupAppRunningError=Doti oder ein anderes Doti-Setup ist gerade geöffnet.%n%nWenn Doti geöffnet ist, klicken Sie mit der rechten Maustaste auf das Symbol neben der Uhr und wählen Sie „Beenden“ (vor Version 3.2: „Çık“). Wenn ein anderes Setup läuft, warten Sie, bis es fertig ist. Klicken Sie dann auf OK.
de.UninstallAppRunningError=Doti ist gerade geöffnet.%n%nKlicken Sie mit der rechten Maustaste auf das Doti-Symbol neben der Uhr, wählen Sie „Beenden“ (vor Version 3.2: „Çık“) und klicken Sie dann auf OK.
es.SetupAppRunningError=Doti u otro instalador de Doti está abierto.%n%nSi Doti está abierto, haz clic derecho en su icono junto al reloj y elige "Salir" ("Çık" en versiones anteriores a la 3.2). Si hay otro instalador abierto, espera a que termine. Después haz clic en Aceptar.
es.UninstallAppRunningError=Doti está abierto.%n%nHaz clic derecho en el icono de Doti junto al reloj, elige "Salir" ("Çık" en versiones anteriores a la 3.2) y después haz clic en Aceptar.
fr.SetupAppRunningError=Doti ou un autre programme d'installation de Doti est ouvert.%n%nSi Doti est ouvert, faites un clic droit sur son icône près de l'horloge et choisissez « Quitter » (« Çık » avant la version 3.2). Si une autre installation est en cours, attendez qu'elle se termine. Cliquez ensuite sur OK.
fr.UninstallAppRunningError=Doti est ouvert.%n%nFaites un clic droit sur l'icône de Doti près de l'horloge, choisissez « Quitter » (« Çık » avant la version 3.2), puis cliquez sur OK.
pt.SetupAppRunningError=O Doti ou outro instalador do Doti está aberto.%n%nSe o Doti estiver aberto, clique com o botão direito no ícone ao lado do relógio e escolha "Sair" ("Çık" nas versões anteriores à 3.2). Se outro instalador estiver aberto, espere que ele termine. Depois clique em OK.
pt.UninstallAppRunningError=O Doti está aberto.%n%nClique com o botão direito no ícone do Doti ao lado do relógio, escolha "Sair" ("Çık" nas versões anteriores à 3.2) e depois clique em OK.
ru.SetupAppRunningError=Сейчас открыт Doti или другая программа установки Doti.%n%nЕсли открыт Doti, щёлкните правой кнопкой по его значку рядом с часами и выберите «Выход» («Çık» в версиях до 3.2). Если идёт другая установка, дождитесь её окончания. Затем нажмите «ОК».
ru.UninstallAppRunningError=Сейчас открыт Doti.%n%nЩёлкните правой кнопкой по значку Doti рядом с часами, выберите «Выход» («Çık» в версиях до 3.2), затем нажмите «ОК».

[CustomMessages]
tr.RemoveData=Doti'nin verileri de silinsin mi?%n%nSohbetler, hafıza, ayarlar, kayıtlı API anahtarları ve indirilen modeller (birkaç GB). Bu geri alınamaz.%n%nYeniden kuracaksan Hayır de.
en.RemoveData=Also delete Doti's data?%n%nChats, memory, settings, saved API keys and downloaded models (several GB). This cannot be undone.%n%nChoose No if you plan to reinstall.
de.RemoveData=Sollen auch die Daten von Doti gelöscht werden?%n%nChats, Gedächtnis, Einstellungen, gespeicherte API-Schlüssel und heruntergeladene Modelle (mehrere GB). Das lässt sich nicht rückgängig machen.%n%nWählen Sie Nein, wenn Sie Doti wieder installieren möchten.
es.RemoveData=¿Eliminar también los datos de Doti?%n%nChats, memoria, configuración, claves de API guardadas y modelos descargados (varios GB). Esto no se puede deshacer.%n%nElige No si vas a volver a instalarlo.
fr.RemoveData=Supprimer aussi les données de Doti ?%n%nConversations, mémoire, paramètres, clés API enregistrées et modèles téléchargés (plusieurs Go). Cette action est irréversible.%n%nChoisissez Non si vous comptez réinstaller Doti.
pt.RemoveData=Excluir também os dados do Doti?%n%nConversas, memória, configurações, chaves de API salvas e modelos baixados (vários GB). Isso não pode ser desfeito.%n%nEscolha Não se for reinstalar.
ru.RemoveData=Удалить и данные Doti?%n%nЧаты, память, настройки, сохранённые ключи API и загруженные модели (несколько ГБ). Это действие нельзя отменить.%n%nВыберите «Нет», если собираетесь установить Doti снова.
tr.LeftRecords=Windows'taki bazı Doti kayıtları silinemedi.%n%nElle silebilirsin: Kimlik Bilgileri Yöneticisi'nde adında "Doti" geçen kayıtlar, Görev Zamanlayıcı'da "Doti" klasörü.
en.LeftRecords=Some Doti records in Windows could not be deleted.%n%nYou can delete them yourself: entries with "Doti" in their name in Credential Manager, and the "Doti" folder in Task Scheduler.
de.LeftRecords=Einige Einträge von Doti in Windows konnten nicht gelöscht werden.%n%nSie können sie selbst löschen: Einträge mit „Doti“ im Namen in der Anmeldeinformationsverwaltung und den Ordner „Doti“ in der Aufgabenplanung.
es.LeftRecords=No se pudieron eliminar algunos registros de Doti en Windows.%n%nPuedes eliminarlos tú: las entradas con "Doti" en el nombre en el Administrador de credenciales y la carpeta "Doti" en el Programador de tareas.
fr.LeftRecords=Certaines entrées de Doti dans Windows n'ont pas pu être supprimées.%n%nVous pouvez les supprimer vous-même : les entrées dont le nom contient « Doti » dans le Gestionnaire d'identification et le dossier « Doti » dans le Planificateur de tâches.
pt.LeftRecords=Alguns registros do Doti no Windows não puderam ser excluídos.%n%nVocê pode excluí-los: as entradas com "Doti" no nome no Gerenciador de Credenciais e a pasta "Doti" no Agendador de Tarefas.
ru.LeftRecords=Некоторые записи Doti в Windows удалить не удалось.%n%nИх можно удалить вручную: записи с «Doti» в названии в диспетчере учётных данных и папку «Doti» в планировщике заданий.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Her sürümün kitaplıkları kendi klasöründedir (paket/doti.spec). Önce onlar, en son programlar yazılır; eskisi hepsi
; bitince silinir. Kurulum yarıda kesilirse eski Doti çalışmaya devam eder.
Source: "..\dist\Doti\*"; Excludes: "\*.exe"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\Doti\*.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; Kimlik gui/shell.py'dekiyle aynı: görev çubuğuna sabitlenen simge ile açılan pencere tek düğme olur.
Name: "{autoprograms}\Doti"; Filename: "{app}\doti-pencere.exe"; AppUserModelID: "Doti"
Name: "{autodesktop}\Doti"; Filename: "{app}\doti-pencere.exe"; AppUserModelID: "Doti"; Tasks: desktopicon

[Run]
Filename: "{app}\doti-pencere.exe"; Parameters: "--guncellendi"; Description: "{cm:LaunchProgram,Doti}"; Flags: nowait postinstall skipifsilent
; doti/app/update.py: Doti kendini güncellerken kurulum sessizdir, Doti'yi istenirse yeniden açar.
Filename: "{app}\doti-pencere.exe"; Parameters: "--guncellendi"; Flags: nowait; Check: ShouldReopen

[UninstallDelete]
; Yarıda kesilmiş bir güncellemenin dosyaları kaldırma listesinde yoktur.
Type: filesandordirs; Name: "{app}\_internal*"
Type: files; Name: "{app}\is-*.tmp"
Type: dirifempty; Name: "{app}"

[Code]
var
  RemoveData: Boolean;

function ShouldReopen: Boolean;
begin
  Result := ExpandConstant('{param:YENIDENAC|0}') = '1';
end;

procedure CurStepChanged(Step: TSetupStep);
var
  Found: TFindRec;
begin
  if (Step = ssPostInstall) and FindFirst(ExpandConstant('{app}\_internal*'), Found) then
  try
    repeat
      if CompareText(Found.Name, '_internal-{#Surum}') <> 0 then
        DelTree(ExpandConstant('{app}\') + Found.Name, True, True, True);
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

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
