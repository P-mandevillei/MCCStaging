[Setup]
AppId=MCCStagingWorkbench
AppName=MCC Staging Workbench
AppVersion=0.1.1
DefaultDirName={localappdata}\Programs\MCCStaging
PrivilegesRequired=lowest
OutputDir=dist\installer
OutputBaseFilename=MCCStaging-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\MCCStaging.exe

[Files]
Source: "dist\MCCStaging\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\MCC Staging Workbench"; Filename: "{app}\MCCStaging.exe"

[Run]
Filename: "{app}\MCCStaging.exe"; Description: "Launch MCC Staging Workbench"; Flags: nowait postinstall skipifsilent