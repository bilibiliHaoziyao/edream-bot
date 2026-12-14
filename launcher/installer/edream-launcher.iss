; 慕寒忆梦启动器安装程序（Inno Setup 6）。
;
; 编译（Windows CI）：
;   ISCC.exe /DMyAppVersion=<版本> launcher\installer\edream-launcher.iss
; 产物：dist-installer\edream-launcher-setup-<版本>.exe
;
; 解压（免安装 / 便携）：
;   edream-launcher-setup-<版本>.exe /PORTABLE=1 /VERYSILENT /DIR=D:\EDream
; 只把文件铺到目标目录：不写注册表、不建快捷方式、不装卸载器、装完不自动启动。
; /VERYSILENT 可省略：静默只能由命令行给（WizardSilent 是只读函数，脚本里设不了），
; 省略时仍是便携模式，只是会显示安装向导。
;
; 本文件含中文，必须存成 UTF-8 with BOM（Inno Setup 6 的要求）。

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0.1"
#endif

#define MyAppName "慕寒忆梦启动器"
#define MyAppExeName "edream-launcher.exe"
#define MyAppPublisher "MuHan Studio"
#define MyAppURL "https://github.com/bilibiliHaoziyao/edream-bot"
#define MySourceDir "..\..\dist-launcher\edream-launcher"

[Setup]
AppId={{54E2CC43-61F0-460C-B4C3-7517715DD807}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
DefaultDirName={autopf}\EDream
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\..\dist-installer
OutputBaseFilename=edream-launcher-setup-{#MyAppVersion}
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加图标:"; Flags: unchecked
Name: "startmenuicon"; Description: "创建「开始」菜单快捷方式"; GroupDescription: "附加图标:"; Flags: unchecked

[Files]
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Check: NotPortable
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"; Check: NotPortable
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: startmenuicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
var
  Portable: Boolean;

function NotPortable(): Boolean;
begin
  Result := not Portable;
end;

function InitializeSetup(): Boolean;
begin
  Portable := ExpandConstant('{param:PORTABLE|0}') = '1';
  if Portable then
  begin
    CreateUninstallRegKey := False;
    Uninstallable := False;
  end;
  Result := True;
end;
