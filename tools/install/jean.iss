; J.E.A.N. 0.1.0-beta.3
; Copies the program, then runs the dependency repair with no questions.
; jean.exe, jean-tray.exe, and jean-voice.exe are included when a Windows
; build has produced them. This script does not invent those files.

[Setup]
AppId={{3B9C1A7E-6A2B-4C0E-9A2B-1A2B3C4D5E6F}
AppName=J.E.A.N.
AppVersion=0.1.0-beta.3
AppPublisher=J.E.A.N.
DefaultDirName={autopf}\JEAN
PrivilegesRequired=admin
OutputBaseFilename=J.E.A.N.-0.1.0-beta.3-setup
OutputDir=..\..\dist
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64

[Files]
Source: "..\..\target\release\jean.exe"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesn'texist
Source: "..\..\target\release\jean-tray.exe"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesn'texist
Source: "..\..\target\release\jean-voice.exe"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesn'texist
Source: "..\..\Open JEAN Desktop.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\Open JEAN.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\config\defaults.toml"; DestDir: "{app}\config"; Flags: ignoreversion
Source: "..\..\config\tools.example.toml"; DestDir: "{app}\config"; Flags: ignoreversion
Source: "..\..\tools\install\*"; DestDir: "{app}\tools\install"; Flags: ignoreversion recursesubdirs
Source: "..\..\tools\jean-desktop\*"; DestDir: "{app}\tools\jean-desktop"; Flags: ignoreversion recursesubdirs
Source: "..\..\tools\ocr-sidecar\*"; DestDir: "{app}\tools\ocr-sidecar"; Flags: ignoreversion recursesubdirs
Source: "..\..\bundled\*"; DestDir: "{app}\bundled"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\9 - Local Whisper and Windows Speech\*"; DestDir: "{app}\9 - Local Whisper and Windows Speech"; Flags: ignoreversion recursesubdirs
Source: "..\..\2 - Streaming Dictation\*"; DestDir: "{app}\2 - Streaming Dictation"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\J.E.A.N."; Filename: "{app}\Open JEAN Desktop.cmd"
Name: "{autoprograms}\J.E.A.N. Tray"; Filename: "{app}\jean-tray.exe"; Flags: createonlyiffileexists

[Run]
; runasoriginaluser so a repaired runtime lands in the person's own profile.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\tools\install\bootstrap.ps1"""; WorkingDir: "{app}"; Flags: runhidden waituntilterminated runasoriginaluser; StatusMsg: "Checking J.E.A.N. dependencies..."
