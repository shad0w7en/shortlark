#define AppName "Shortlark Personal"
#ifndef AppVersion
  #define AppVersion "1.4.3"
#endif

[Setup]
AppId={{1F85C16B-86AB-4A60-8973-639F2BA5A61D}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Shadow7en
DefaultDirName={localappdata}\Programs\Shortlark Personal
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
MinVersion=10.0
OutputDir=..
OutputBaseFilename=ShortlarkPersonal-{#AppVersion}-windows-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
LicenseFile=..\LICENSE
UninstallDisplayIcon={app}\Shortlark.exe
SetupIconFile=..\src\stream_clipper\data\shortlark.ico

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

; Shortlark Personal (own AppId, folder and shortcuts) installs beside the public
; Shortlark and never removes or changes its files, tasks or settings.

[Files]
Source: "..\dist\Shortlark.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\ShortlarkCLI.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\ShortlarkTray.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\CHANGELOG.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.toml"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\docs\GETTING_STARTED_FOR_STREAMERS.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\docs\images\*"; DestDir: "{app}\docs\images"; Flags: ignoreversion
Source: "..\packaging\FFMPEG-THIRD-PARTY-NOTICE.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "..\dist\licenses\ffmpeg\*"; DestDir: "{app}\licenses\ffmpeg"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\Shortlark.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Shortlark.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Shortlark.exe"; Description: "Launch Shortlark Personal"; Flags: postinstall nowait skipifsilent

[Code]
// The Shortlark window uses Microsoft Edge WebView2. It comes with Windows 11 and most
// Windows 10 PCs. Detection follows Microsoft's WebView2 distribution guide: a "pv" value
// above 0.0.0.0 under either key means it is installed. Without it the app still opens,
// using the classic window, so this never blocks the install.
const
  WebView2Client = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2Download = 'https://developer.microsoft.com/microsoft-edge/webview2/consumer/';
  // A line may not start with '#' here: the preprocessor would read it as a directive.
  NewParagraph = #13#10#13#10;

function HasVersion(Root: Integer; Key: String): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(Root, Key, 'pv', Version) and (Version <> '') and
    (Version <> '0.0.0.0');
end;

function WebView2Installed(): Boolean;
begin
  Result := HasVersion(HKLM, 'SOFTWARE\WOW6432Node\' + WebView2Client) or
    HasVersion(HKCU, 'Software\' + WebView2Client);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ErrorCode: Integer;
begin
  if (CurStep = ssPostInstall) and not WizardSilent() and not WebView2Installed() then
    if MsgBox('Shortlark works best with Microsoft Edge WebView2, which is missing on this PC.' +
        NewParagraph + 'Until you install it, Shortlark opens its simpler classic window.' +
        NewParagraph + 'Open Microsoft''s free download page now? Choose "Evergreen ' +
        'Bootstrapper", run it, then start Shortlark again.',
        mbInformation, MB_YESNO) = IDYES then
      ShellExec('open', WebView2Download, '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
end;
