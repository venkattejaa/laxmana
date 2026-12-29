; The Windows installer, made with Inno Setup by packaging/build.py. It installs for one user and needs no administrator.
; Chats, settings and the audit log are in %LOCALAPPDATA%\Laxmana. Updating and removing Laxmana leave them alone.
#define Name "Laxmana"

[Setup]
AppId={{7C0B7B1E-3C0E-4C53-9E0B-1A1D5B5F2C61}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name} {#Version}
AppPublisher=Venkatteja
AppPublisherURL=https://github.com/venkattejaa/laxmana
AppSupportURL=https://github.com/venkattejaa/laxmana/issues
AppUpdatesURL=https://github.com/venkattejaa/laxmana/releases
VersionInfoVersion={#Version}
DefaultDirName={localappdata}\Programs\Laxmana
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
SetupIconFile=..\icons\Laxmana.ico
UninstallDisplayIcon={app}\Laxmana.exe
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=no
OutputDir={#Out}
OutputBaseFilename=Laxmana-{#Version}-Windows-Setup

[Tasks]
Name: desktop; Description: "Put an icon on the desktop"; Flags: unchecked

[InstallDelete]
; Files of an older version must not stay between the new ones. Until 0.3.4 there was a Python in it.
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Laxmana"; Filename: "{app}\Laxmana.exe"
Name: "{autodesktop}\Laxmana"; Filename: "{app}\Laxmana.exe"; Tasks: desktop

[Registry]
; Written by the menu "Start when I sign in". Here only so that it is removed too.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Laxmana"; Flags: dontcreatekey uninsdeletevalue

[Run]
Filename: "{app}\Laxmana.exe"; Description: "Start Laxmana"; Flags: nowait postinstall skipifsilent
; Laxmana itself started this installer, so it comes back when the installer is done.
Filename: "{app}\Laxmana.exe"; Flags: nowait; Check: IsUpdate

[UninstallRun]
Filename: "{app}\Laxmana.exe"; Parameters: "--quit"; Flags: runhidden; RunOnceId: "quit"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"

[Code]
function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|no}') = 'yes';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Result := '';
  if FileExists(ExpandConstant('{app}\Laxmana.exe')) then
    if Exec(ExpandConstant('{app}\Laxmana.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code <> 0) then
      Result := 'Laxmana is still running. Quit it with its icon next to the clock, then try again.';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if (Step = usPostUninstall) and not UninstallSilent then
    MsgBox('Your chats and settings are still in' + #13#10 + ExpandConstant('{localappdata}\Laxmana') + #13#10 +
      'Delete that folder too if you don''t need them. API keys you saved are in the Windows Credential Manager.', mbInformation, MB_OK);
end;
