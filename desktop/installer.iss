; Built by .github/workflows/windows.yml. Installs for the current user, no administrator rights.
[Setup]
AppId={{6E0B6C1E-6B9D-4E4C-9C57-7A2E4B0F5D21}
AppName=Phoenix
AppVersion=0.1.0
AppPublisher=Smartclues Technologies LLP
DefaultDirName={localappdata}\Programs\Phoenix
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Phoenix-Setup
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\dist\Phoenix\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\Phoenix"; Filename: "{app}\Phoenix.exe"
Name: "{userdesktop}\Phoenix"; Filename: "{app}\Phoenix.exe"

[Run]
Filename: "{app}\Phoenix.exe"; Description: "Start Phoenix"; Flags: postinstall nowait skipifsilent
