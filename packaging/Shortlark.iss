#define AppName "Shortlark"
#ifndef AppVersion
  #define AppVersion "1.1.5"
#endif

[Setup]
AppId={{32B6C7CF-7A29-4F96-A24F-62CE16310715}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Shortlark contributors
DefaultDirName={localappdata}\Programs\Shortlark
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
MinVersion=10.0
OutputDir=..
OutputBaseFilename=Shortlark-{#AppVersion}-windows-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
LicenseFile=..\LICENSE
UninstallDisplayIcon={app}\Shortlark.exe

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[InstallDelete]
; The app was called Stream Clipper before 1.2. Same AppId, so this upgrades in place;
; remove the old program files and shortcuts. Settings in %APPDATA%\StreamClipper are kept.
Type: files; Name: "{app}\StreamClipperGUI.exe"
Type: files; Name: "{app}\StreamClipper.exe"
Type: files; Name: "{app}\StreamClipperTray.exe"
Type: files; Name: "{autoprograms}\Stream Clipper.lnk"
Type: files; Name: "{autodesktop}\Stream Clipper.lnk"

[Files]
Source: "..\dist\Shortlark.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\ShortlarkCLI.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\ShortlarkTray.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\CHANGELOG.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.toml"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\docs\GETTING_STARTED_FOR_STREAMERS.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\packaging\FFMPEG-THIRD-PARTY-NOTICE.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "..\dist\licenses\ffmpeg\*"; DestDir: "{app}\licenses\ffmpeg"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\Shortlark.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Shortlark.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Shortlark.exe"; Description: "Launch Shortlark"; Flags: postinstall nowait skipifsilent
