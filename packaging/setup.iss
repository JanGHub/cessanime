; Installer, built by build.py. Per user, needs no administrator rights.
; What the user did (history, bookmarks, likes) is in %LOCALAPPDATA%\CessAnime, apart from the program, and survives an uninstall.
[Setup]
AppId={#Name}
AppName={#Name}
AppVersion={#Version}
AppPublisher=JanGHub
AppPublisherURL=https://github.com/JanGHub/cessanime
DefaultDirName={localappdata}\Programs\{#Name}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
CloseApplications=force
RestartApplications=no
SetupIconFile=..\ani.ico
UninstallDisplayIcon={app}\CessAnime.exe
OutputBaseFilename={#Name}-Setup
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes

[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; files of the version before, and the old script version (its shortcuts have the same names and are replaced)
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{localappdata}\{#Name}\ani_gui.py"
Type: files; Name: "{localappdata}\{#Name}\ani.ico"

[Files]
Source: "..\build\dist\CessAnime\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\CessAnime.exe"; AppUserModelID: "JanGHub.CessAnime"
Name: "{autodesktop}\{#Name}"; Filename: "{app}\CessAnime.exe"; AppUserModelID: "JanGHub.CessAnime"; Tasks: desktopicon

[Run]
Filename: "{app}\CessAnime.exe"; Description: "{cm:LaunchProgram,{#Name}}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\CessAnime.exe"; Flags: nowait skipifnotsilent

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\{#Name}\cache"
Type: dirifempty; Name: "{localappdata}\{#Name}"

[Code]
procedure CloseApp;
var
  Wnd: HWND;
  I: Integer;
begin
  for I := 1 to 50 do begin
    Wnd := FindWindowByWindowName('CessAnime');
    if Wnd = 0 then
      Break;
    PostMessage(Wnd, 16, 0, 0);  { WM_CLOSE }
    Sleep(100);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  CloseApp;
  Result := '';
end;

function InitializeUninstall: Boolean;
begin
  CloseApp;
  Result := True;
end;
