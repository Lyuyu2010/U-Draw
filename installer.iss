; U Draw 的 Inno Setup 安装脚本。
;
; 由 build_installer.py 调用，构建时会生成 _build_defines.iss 把版本号、
; 源目录、输出目录、图标、语言文件这些路径传进来。也可以直接手改下面的
; 默认值后用「Inno Setup 6 → Compile」编译。

#ifexist "_build_defines.iss"
  #include "_build_defines.iss"
#endif

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppVersion4
  #define AppVersion4 "0.0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\U Draw"
#endif
#ifndef OutputDir
  #define OutputDir ".."
#endif
#ifndef IconFile
  #define IconFile "app_icon.ico"
#endif

[Setup]
; AppId 固定不变：升级时认得出是同一个软件，不会并排装出两份
AppId={{2C4F7E31-9A52-4F0B-9E6A-6E0B4E6C2A11}
AppName=U Draw
AppVersion={#AppVersion}
AppVerName=U Draw {#AppVersion}
AppPublisher=U Draw
AppPublisherURL=https://github.com/Lyuyu2010/U-Draw
AppSupportURL=https://github.com/Lyuyu2010/U-Draw/issues
AppUpdatesURL=https://github.com/Lyuyu2010/U-Draw/releases
VersionInfoVersion={#AppVersion4}
VersionInfoDescription=U Draw 安装程序
VersionInfoProductName=U Draw
VersionInfoProductVersion={#AppVersion}

; 按用户装，不需要管理员权限（和以前的安装包一致）
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\U Draw
DisableProgramGroupPage=yes
DefaultGroupName=U Draw
AllowNoIcons=yes

OutputDir={#OutputDir}
OutputBaseFilename=U Draw Setup {#AppVersion}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\U Draw.exe
UninstallDisplayName=U Draw

; 装出来大约 190MB，lzma2 压到 60~80MB，比原来 PyInstaller 单文件还小
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=no
SetupLogging=yes

; 覆盖安装时如果程序正开着，先请它关闭再替换文件
CloseApplications=yes
RestartApplications=no

ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

#ifdef LangFile
[Languages]
Name: "chs"; MessagesFile: "{#LangFile}"
#endif

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: checkedonce

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\U Draw"; Filename: "{app}\U Draw.exe"; WorkingDir: "{app}"
Name: "{group}\卸载 U Draw"; Filename: "{uninstallexe}"
Name: "{autodesktop}\U Draw"; Filename: "{app}\U Draw.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\U Draw.exe"; Description: "立即启动 U Draw"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\workspace-install.stamp"

[Code]
procedure CurStepChanged(CurStep: TSetupStep);
var
  Stamp: String;
begin
  if CurStep = ssPostInstall then
  begin
    Stamp := GetDateTimeString('yyyymmddhhnnss', '', '') + '-' + IntToStr(Random(1000000));
    if not SaveStringToFile(ExpandConstant('{app}\workspace-install.stamp'), Stamp, False) then
      Log('Could not write the workspace initialization stamp.');
  end;
end;
