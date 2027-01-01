; Inno Setup script for the VectorZero Windows installer.
; Build:  iscc /DAppVersion=1.0.0 /DAppNumeric=1.0.0 packaging\windows\vectorzero.iss
;         (AppVersion may carry a suffix such as 1.0.0-rc1; AppNumeric must be plain x.y.z)
; Expects dist\VectorZero\ (PyInstaller output). Writes dist\VectorZero-<version>-windows-x64-setup.exe
#ifndef AppVersion
  #define AppVersion "1.2.0"
#endif
#ifndef AppNumeric
  #define AppNumeric "1.2.0"
#endif
#ifndef Arch
  #define Arch "x64"
#endif
#define AppName "VectorZero"
#define AppExe "VectorZero.exe"
#define AppUrl "https://github.com/xilya0x/VectorZero"

[Setup]
; stable GUID: lets a new version upgrade the old one and Windows list one uninstall entry
AppId={{6F1D3C0A-5B7E-4C52-9A44-0E2D7B91C3F8}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=VectorZero contributors
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
AppUpdatesURL={#AppUrl}/releases
VersionInfoVersion={#AppNumeric}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
; per-user install by default (no admin prompt); the user can still choose "all users"
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
#if Arch == "arm64"
ArchitecturesAllowed=arm64
ArchitecturesInstallIn64BitMode=arm64
#else
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#endif
LicenseFile=..\..\LICENSE
SetupIconFile=..\..\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir=..\..\dist
OutputBaseFilename=VectorZero-{#AppVersion}-windows-{#Arch}-setup
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\..\dist\VectorZero\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
