; Install the Windows desktop bundle for the current user.
[Setup]
AppId={{52A0A7D3-F972-4C4A-A4D1-9E860610DCF1}
AppName=AI CLI Monitoring
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductTextVersion={#AppVersion}
AppPublisher=AI CLI Monitoring
DefaultDirName={localappdata}\Programs\AI CLI Monitoring
DefaultGroupName=AI CLI Monitoring
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
SetupIconFile=..\ai-cli-monitor.ico
UninstallDisplayIcon={app}\AI CLI 모니터.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Files]
Source: "{#BundleDir}\AI CLI 모니터.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\ai-cli-monitor-hook.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{group}\AI CLI Monitoring"; Filename: "{app}\AI CLI 모니터.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\AI CLI 모니터.exe"; Description: "{cm:LaunchProgram,AI CLI Monitoring}"; Flags: nowait postinstall skipifsilent
