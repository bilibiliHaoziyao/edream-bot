; 慕寒忆梦启动器安装程序（Inno Setup 6）。
;
; 编译（Windows CI）：
;   ISCC.exe /DMyAppVersion=<版本> launcher\installer\edream-launcher.iss
; 产物：dist-installer\edream-launcher-setup-<版本>.exe
;
; 解压（免安装 / 便携）：
;   edream-launcher-setup-<版本>.exe /TASKS="portablemode" /VERYSILENT /DIR=D:\EDream
; 只把文件铺到目标目录：不写注册表、不建快捷方式、不装卸载器、装完不自动启动。
; 也可以在安装向导里勾选「便携模式」（/VERYSILENT 省略时）。
;
; 便携模式由「任务」切换：Uninstallable / CreateUninstallRegKey 接受脚本布尔表达式，
; 官方文档给的便携模式示例就是 not IsTaskSelected('portablemode')。本脚本不含 Pascal 代码段。
;
; 本文件含中文，必须存成 UTF-8 with BOM（Inno Setup 6 的要求）。

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0.8"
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
SetupIconFile=..\assets\app.ico
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
RestartApplications=no
Uninstallable=not IsTaskSelected('portablemode')
CreateUninstallRegKey=not IsTaskSelected('portablemode')
; 简体中文界面：Inno Setup 安装包（含 chocolatey 版）不带中文语言文件，
; 随仓库携带（languages/ChineseSimplified.isl，来自 kira-96/Inno-Setup-Chinese-Simplified-Translation），
; 用脚本相对路径引用，不依赖编译机装了哪些语言。
ShowLanguageDialog=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "languages\ChineseSimplified.isl"

[Tasks]
Name: "portablemode"; Description: "便携模式（不写注册表、不建快捷方式、不装卸载器）"; GroupDescription: "安装方式:"; Flags: unchecked
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加图标:"; Flags: checkedonce
Name: "startmenuicon"; Description: "创建「开始」菜单快捷方式"; GroupDescription: "附加图标:"; Flags: checkedonce

[Files]
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Check: not IsTaskSelected('portablemode')
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"; Check: not IsTaskSelected('portablemode')
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon; Check: not IsTaskSelected('portablemode')
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: startmenuicon; Check: not IsTaskSelected('portablemode')

[Run]
; runasoriginaluser：管理员安装（装进 Program Files）时首启也要降回普通用户身份，
; 否则首启会把 runtime/core（GB 级）与 edream.toml 写进 Program Files，
; 之后用户普通双击时 app_dir() 回退到 %LOCALAPPDATA%，读不到核心与配置。
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallDelete]
; 便携配置与运行时数据跟随卸载删除（普通安装在 {app} 内的这些目录同样会被清理）
Type: filesandordirs; Name: "{app}\runtime"
; 配置文件与备份：管理员安装时 {app} 里会有 edream.toml / edream.toml.bak，不删会残留
Type: files; Name: "{app}\edream.toml"
Type: files; Name: "{app}\edream.toml.bak"
