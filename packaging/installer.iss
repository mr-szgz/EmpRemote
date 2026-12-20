#ifdef TestBuild
#define Product "EmpRemoteInstallerTest"
#define Options " --venv ""{localappdata}\EmpRemoteInstallerTest\venv"""
#define LaunchOptions " --venv """"{localappdata}\EmpRemoteInstallerTest\venv"""""
#else
#define Product "EmpRemote"
#define Options ""
#define LaunchOptions ""
#endif

[Setup]
AppId={#Product}.Desktop
SetupIconFile=..\assets\EmpRemote.ico
UninstallDisplayIcon={app}\EmpRemote.ico
AppName={#Product}
AppVersion={#Version}
VersionInfoVersion={#Version}.0
AppPublisherURL=https://github.com/mr-szgz/EmpRemote
DefaultDirName={localappdata}\Programs\{#Product}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
DisableProgramGroupPage=yes
OutputDir=..\dist\installer
OutputBaseFilename={#Product}-Windows-x64-Setup-{#Version}
WizardStyle=modern
SetupLogging=yes
ArchiveExtraction=full
CloseApplications=yes

[Files]
Source: "..\assets\EmpRemote.ico"; DestDir: "{app}"; Flags: ignoreversion

Source: "https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg"; DestDir: "{app}\runtime"; DestName: "python.zip"; ExternalSize: 39200793; Hash: "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"; Flags: external download extractarchive ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\installer\EmpRemote-Setup-{#Version}.pyz"; DestDir: "{app}"; DestName: "bootstrap.pyz"; Flags: ignoreversion; AfterInstall: InstallPackages

[Tasks]
Name: "startmenuicon"; Description: "Create a &Start Menu shortcut"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Icons]
Name: "{autoprograms}\{#Product}"; Filename: "{app}\runtime\tools\pythonw.exe"; Parameters: "-I ""{app}\bootstrap.pyz"" --run{#LaunchOptions}"; WorkingDir: "{app}"; IconFilename: "{app}\EmpRemote.ico"; AppUserModelID: "{#Product}.Desktop"; Tasks: startmenuicon; Check: Installed
Name: "{autodesktop}\{#Product}"; Filename: "{app}\runtime\tools\pythonw.exe"; Parameters: "-I ""{app}\bootstrap.pyz"" --run{#LaunchOptions}"; WorkingDir: "{app}"; IconFilename: "{app}\EmpRemote.ico"; AppUserModelID: "{#Product}.Desktop"; Tasks: desktopicon; Check: Installed

[Run]
Filename: "{app}\runtime\tools\pythonw.exe"; Parameters: "-I ""{app}\bootstrap.pyz"" --run{#LaunchOptions}"; Description: "{cm:LaunchProgram,{#Product}}"; Flags: postinstall nowait skipifsilent; Check: Installed

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\{#Product}\venv"
Type: filesandordirs; Name: "{app}\runtime"

[Code]
var
  BootstrapExitCode: Integer;

procedure CurPageChanged(CurPageID: Integer);
var
  Observer: String;
begin
  Observer := ExpandConstant('{param:EmpRemoteWindow}');
  if Observer <> '' then
    PostMessage(StrToInt(Observer), $8001, WizardForm.Handle, 0);
end;

procedure InstallPackages;
begin
  WizardForm.StatusLabel.Caption := 'Installing Python packages...';
  ExecAndLogOutput(ExpandConstant('{app}\runtime\tools\python.exe'),
    ExpandConstant('-I -u "{app}\bootstrap.pyz"{#Options}'),
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, BootstrapExitCode, nil);
end;

function Installed: Boolean;
begin
  Result := BootstrapExitCode = 0;
end;

function GetCustomSetupExitCode: Integer;
begin
  Result := BootstrapExitCode;
end;
