; 网吧空调控制中心 安装脚本
; 需要 Inno Setup 6+ (https://jrsoftware.org/isinfo.php)
; 需要预先从 https://nssm.cc/download 下载 nssm.exe 放到 installer\ 目录

#define AppName "网吧空调控制中心"
#define AppVersion "2.0.0"
#define AppPublisher "CybercafeAC"
#define AppExeName "CybercafeACServer.exe"
#define ServiceName "CybercafeACServer"

[Setup]
AppId={{A1B2C3D4-E5F6-7890-ABCD-EF1234567890}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\CybercafeACServer
DefaultGroupName={#AppName}
OutputDir=output
OutputBaseFilename=CybercafeACServer_Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "chs"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
; 主程序（PyInstaller 打包输出）
Source: "..\server\dist\CybercafeACServer\*"; DestDir: "{app}\server"; Flags: ignoreversion recursesubdirs createallsubdirs
; NSSM（服务管理工具）
Source: "nssm.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\打开控制面板"; Filename: "{app}\open_panel.bat"
Name: "{group}\卸载"; Filename: "{uninstallexe}"
Name: "{commondesktop}\网吧空调控制中心"; Filename: "{app}\open_panel.bat"

[Run]
; 用 NSSM 注册主程序为 Windows 服务
Filename: "{app}\nssm.exe"; Parameters: "install {#ServiceName} ""{app}\server\{#AppExeName}"""; Flags: runhidden waituntilterminated; StatusMsg: "注册主服务..."
Filename: "{app}\nssm.exe"; Parameters: "set {#ServiceName} AppDirectory ""{app}\server"""; Flags: runhidden waituntilterminated
Filename: "{app}\nssm.exe"; Parameters: "set {#ServiceName} DisplayName ""{#AppName}"""; Flags: runhidden waituntilterminated
Filename: "{app}\nssm.exe"; Parameters: "set {#ServiceName} Description ""网吧空调自动控制服务"""; Flags: runhidden waituntilterminated
Filename: "{app}\nssm.exe"; Parameters: "set {#ServiceName} Start SERVICE_AUTO_START"; Flags: runhidden waituntilterminated
Filename: "net"; Parameters: "start {#ServiceName}"; Flags: runhidden waituntilterminated shellexec; StatusMsg: "启动主服务..."
; 安装完成后打开浏览器
Filename: "{app}\open_panel.bat"; Description: "打开控制面板"; Flags: postinstall nowait shellexec

[UninstallRun]
Filename: "net"; Parameters: "stop {#ServiceName}"; RunOnceId: "StopACService"; Flags: runhidden waituntilterminated shellexec
Filename: "{app}\nssm.exe"; Parameters: "remove {#ServiceName} confirm"; RunOnceId: "RemoveACService"; Flags: runhidden waituntilterminated

[Code]
procedure CreateOpenPanelScript();
var
  ScriptPath: string;
  Lines: TArrayOfString;
begin
  ScriptPath := ExpandConstant('{app}\open_panel.bat');
  SetArrayLength(Lines, 3);
  Lines[0] := '@echo off';
  Lines[1] := 'start http://localhost:8080';
  Lines[2] := '';
  SaveStringsToFile(ScriptPath, Lines, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    CreateOpenPanelScript();
end;
