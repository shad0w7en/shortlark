#define AppName "Shortlark"
#ifndef AppVersion
  #define AppVersion "1.5.1"
#endif

[Setup]
AppId={{32B6C7CF-7A29-4F96-A24F-62CE16310715}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Shadow7en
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
SetupIconFile=..\src\stream_clipper\data\shortlark.ico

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
; AI Shorts speech helper: replaced as a whole so old library files never mix with new ones.
Type: filesandordirs; Name: "{app}\speech"

[Files]
Source: "..\dist\Shortlark.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\ShortlarkCLI.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\ShortlarkTray.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\ShortlarkSpeech\*"; DestDir: "{app}\speech"; Flags: ignoreversion recursesubdirs createallsubdirs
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
; 1.3-1.5 could add a daily task that scheduled Shorts without asking. From 1.6 every Short
; needs the user's approval, so remove that task. Ignored when there is none.
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""Shortlark Shorts"" /F"; Flags: runhidden waituntilterminated; StatusMsg: "Removing the old daily scheduling task..."
Filename: "{app}\Shortlark.exe"; Description: "Launch Shortlark"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""Shortlark Shorts"" /F"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveOldShortsTask"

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
