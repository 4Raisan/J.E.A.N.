[Setup]
AppId={{3B9C1A7E-6A2B-4C0E-9A2B-1A2B3C4D5E6F}
AppName=J.E.A.N.
AppVersion={#ReleaseVersion}
AppPublisher=J.E.A.N.
DefaultDirName={localappdata}\Programs\JEAN
PrivilegesRequired=lowest
OutputBaseFilename=J.E.A.N.-{#ReleaseVersion}-setup
DisableProgramGroupPage=yes
AllowNoIcons=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
Compression=lzma2/fast
SolidCompression=yes
UsePreviousAppDir=no
CreateUninstallRegKey=not IsSmokeTest
CloseApplications=no

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\J.E.A.N."; Filename: "{app}\Open JEAN Desktop.cmd"; Check: not IsSmokeTest
Name: "{autoprograms}\J.E.A.N. Tray"; Filename: "{app}\jean-tray.exe"; Check: not IsSmokeTest

[Code]
function IsSmokeTest: Boolean;
begin
  Result := ExpandConstant('{param:JEANSMOKE|0}') = '1';
end;
