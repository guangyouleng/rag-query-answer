#define AppName "AITrain"
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#define Bundle "dist\windows\AITrain"

[Setup]
AppId={{1D791FAE-8A78-465D-BBDD-A14E331F1FD2}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist\windows\installer
OutputBaseFilename=AITrain-Setup-x64
SetupIconFile=packaging\windows\aitrain.ico
UninstallDisplayIcon={app}\AITrain.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#Bundle}\AITrain.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Bundle}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\AITrain.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\AITrain.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\AITrain.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent unchecked
