#define Binary "mon_solaire_mobile.exe"
[Setup]
AppId=MonSolaire.Windows.120
AppName=Mon solaire
AppVersion=0.1.20
VersionInfoVersion=0.1.20.21
DefaultDirName={localappdata}\Programs\Mon solaire
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=.
OutputBaseFilename=Mon-solaire-0.1.20-Windows-x64-Setup
UninstallDisplayIcon={app}\{#Binary}
WizardStyle=modern
SolidCompression=yes
[Languages]
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"
[Tasks]
Name: "desktopicon"; Description: "Créer un raccourci sur le Bureau"; Flags: unchecked
[Files]
Source: "build\windows\x64\runner\Release\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion; Excludes: "*.pdb,*.lib,*.exp"
Source: "C:\Program Files\Microsoft Visual Studio\18\Community\VC\Redist\MSVC\14.52.37025\x64\Microsoft.VC145.CRT\*.dll"; DestDir: "{app}"
[Icons]
Name: "{userprograms}\Mon solaire"; Filename: "{app}\{#Binary}"
Name: "{userdesktop}\Mon solaire"; Filename: "{app}\{#Binary}"; Tasks: desktopicon
