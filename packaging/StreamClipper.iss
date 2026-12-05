#define AppName "Stream Clipper"
#ifndef AppVersion
  #define AppVersion "1.1.4"
#endif

[Setup]
AppId={{32B6C7CF-7A29-4F96-A24F-62CE16310715}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Stream Clipper contributors
DefaultDirName={localappdata}\Programs\Stream Clipper
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
MinVersion=10.0
OutputDir=..
OutputBaseFilename=StreamClipper-{#AppVersion}-windows-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
LicenseFile=..\LICENSE
UninstallDisplayIcon={app}\StreamClipperGUI.exe

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "..\dist\StreamClipperGUI.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\StreamClipper.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\StreamClipperTray.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\CHANGELOG.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.toml"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\docs\GETTING_STARTED_FOR_STREAMERS.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\packaging\FFMPEG-THIRD-PARTY-NOTICE.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "..\dist\licenses\ffmpeg\*"; DestDir: "{app}\licenses\ffmpeg"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\StreamClipperGUI.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\StreamClipperGUI.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\StreamClipperGUI.exe"; Description: "Launch Stream Clipper"; Flags: postinstall nowait skipifsilent
