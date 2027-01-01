; OpenFillet's setup program for Windows (Inno Setup 6). Built by packaging/build_bundle.py:
;   iscc /DVersion=0.6.0 /DStage=<folder> /DOutputDir=<folder> /DOutputName=<name> /DIcon=<ico> openfillet.iss
;
; For the current user only: no administrator rights, installed in %LOCALAPPDATA%\Programs\OpenFillet,
; listed in Settings > Apps, where Uninstall asks whether to delete the projects and settings too and
; then runs `openfillet uninstall --keep-program` for the rest (the AI apps' entries, the menu entries,
; a FreeCAD OpenFillet installed stays). Settings > This computer > Uninstall in the app runs this
; uninstaller with /SILENT /FROMAPP, having asked and done the rest itself.

#ifndef Version
  #define Version "0.0.0"
#endif
#ifndef Stage
  #error Stage (the folder build_bundle.py laid out) is required
#endif
#ifndef OutputName
  #define OutputName "OpenFillet-setup"
#endif
#ifndef OutputDir
  #define OutputDir "."
#endif
#ifndef Icon
  #define Icon "..\icons\openfillet.ico"
#endif

[Setup]
AppId={{6F1D2B7A-4C3E-4F5B-9E21-0F3A7C9D8B41}
AppName=OpenFillet
AppVersion={#Version}
AppVerName=OpenFillet {#Version}
AppPublisher=OpenFillet
AppPublisherURL=https://github.com/Amir-Parsian/openfillet
AppSupportURL=https://github.com/Amir-Parsian/openfillet/issues
DefaultDirName={autopf}\OpenFillet
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename={#OutputName}
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\openfillet.ico
UninstallDisplayName=OpenFillet
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/max
SolidCompression=yes
ChangesEnvironment=yes
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Put OpenFillet on the desktop"; Flags: unchecked
Name: "addtopath"; Description: "Add the openfillet command for terminals and AI apps"

[InstallDelete]
; an upgrade replaces the package whole, so no module of the old version is left behind
Type: filesandordirs; Name: "{app}\app"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\OpenFillet"; Filename: "{app}\python\pythonw.exe"; Parameters: "-s -E -m openfillet.desktop.launcher"; WorkingDir: "{app}"; IconFilename: "{app}\openfillet.ico"; Comment: "AI CAD copilot with FreeCAD as its engine"
Name: "{autodesktop}\OpenFillet"; Filename: "{app}\python\pythonw.exe"; Parameters: "-s -E -m openfillet.desktop.launcher"; WorkingDir: "{app}"; IconFilename: "{app}\openfillet.ico"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}\bin"; Check: NeedsAddPath(ExpandConstant('{app}\bin')); Tasks: addtopath

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-s -E -m openfillet.desktop.launcher"; WorkingDir: "{app}"; Description: "Start OpenFillet"; Flags: postinstall nowait skipifsilent

[Code]
function HasParam(Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), Name) = 0 then
      Result := True;
end;

function NeedsAddPath(Dir: String): Boolean;
var
  Path: String;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Path) then
    Path := '';
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Path) + ';') = 0;
end;

procedure RemovePath(Dir: String);
var
  Path: String;
  P: Integer;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Path) then
    exit;
  Path := ';' + Path + ';';
  P := Pos(';' + Uppercase(Dir) + ';', Uppercase(Path));
  if P = 0 then
    exit;
  Delete(Path, P, Length(Dir) + 1);
  Path := Copy(Path, 2, Length(Path) - 2);
  RegWriteExpandStringValue(HKCU, 'Environment', 'Path', Path);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Params: String;
  Code: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    if not HasParam('/FROMAPP') then
    begin
      // the rest of what OpenFillet added, while its Python is still here
      Params := '-s -E -m openfillet uninstall --yes --keep-program --force';
      if not UninstallSilent and
         (MsgBox('Also delete your OpenFillet projects, settings and saved API keys?' + #13#10#13#10 +
                 'Choose No to keep them, so that a later install finds them again.',
                 mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES) then
        Params := Params + ' --remove-data';
      Exec(ExpandConstant('{app}\python\python.exe'), Params, '', SW_HIDE, ewWaitUntilTerminated, Code);
    end;
  end;
  if CurUninstallStep = usPostUninstall then
  begin
    RemovePath(ExpandConstant('{app}\bin'));
    // byte-compiled files written after the install are not in the uninstaller's list
    DelTree(ExpandConstant('{app}'), True, True, True);
  end;
end;
