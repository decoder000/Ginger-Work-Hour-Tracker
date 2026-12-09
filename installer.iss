; Inno Setup 6 Installer Script for Ginger Tracker
; Produces: dist\GingerTrackerSetup.exe
;
; Installation directory : {autopf}\GingerTracker
; User data directory    : %LOCALAPPDATA%\GingerTracker (preserved on uninstall unless explicitly removed)
; Shortcuts              : Start Menu + Desktop ({autodesktop}\GingerTracker, enabled by default)

#define MyAppName "Ginger Tracker"
#define MyAppShortName "GingerTracker"
#define MyAppVersion "1.1.0"
#define MyAppPublisher "Ridowan Ahmed"
#define MyAppExeName "GingerTracker.exe"

[Setup]
AppId={{7E8E1A4B-5C3D-4F22-A911-3E7B8C1D2025}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=Ridowan Ahmed
VersionInfoCompany=Ridowan Ahmed
VersionInfoCopyright=Copyright (C) 2026 Ridowan Ahmed
DefaultDirName={autopf}\{#MyAppShortName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=dist
OutputBaseFilename=GingerTrackerSetup
SetupIconFile=assets\ginger_tracker.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
AppMutex=Local\GingerTrackerSingleInstance
CloseApplications=yes
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
WelcomeLabel2=This will install [name/ver] by Ridowan Ahmed on your computer.%n%nIt is recommended that you close all other applications before continuing.
FinishedLabel=Setup has finished installing [name] by Ridowan Ahmed on your computer. The application may be launched by selecting the installed shortcuts.

[Tasks]
; Enabled by default (no "unchecked" flag) so a Desktop shortcut is created unless deselected.
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\GingerTracker\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"; Comment: "Ginger 2025 session and map-completion tracker"
Name: "{autodesktop}\{#MyAppShortName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon; Comment: "Launch Ginger Tracker"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  // Preserve %LOCALAPPDATA%\GingerTracker by default (including silent uninstalls);
  // only remove it when the user explicitly chooses Yes in an interactive prompt.
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent) then
  begin
    DataDir := ExpandConstant('{localappdata}\GingerTracker');
    if DirExists(DataDir) then
    begin
      if MsgBox(
        'Do you also want to permanently delete your Ginger Tracker SQLite database, backups, and CSV exports in:' + #13#10 + #13#10 +
        DataDir + #13#10 + #13#10 +
        'Choose No (recommended) to preserve all recorded shift history.',
        mbConfirmation,
        MB_YESNO or MB_DEFBUTTON2
      ) = IDYES then
      begin
        DelTree(DataDir, True, True, True);
      end;
    end;
  end;
end;
