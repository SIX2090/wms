; WMS仓库管理系统 Windows 一键安装包脚本（Inno Setup 6）
; 由 tools/build_windows_installer.ps1 调用 ISCC.exe 传入：
;   /DAppVersion=<version> /DSourceDir=<portable_dir> /DOutputDir=<out_dir>

#ifndef AppVersion
  #define AppVersion "2026.12.125"
#endif
#ifndef SourceDir
  #error "SourceDir must be provided via /DSourceDir=..."
#endif
#ifndef OutputDir
  #define OutputDir "dist"
#endif

[Setup]
AppId={{8E92C4A7-3F19-4C8B-B65A-2C1D9A7E4B01}
AppName=WMS仓库管理系统
AppVersion={#AppVersion}
AppVerName=WMS仓库管理系统 {#AppVersion}
AppPublisher=OK1949-2024
DefaultDirName={code:GetDefaultInstallDir}
DisableWelcomePage=no
DisableDirPage=no
AlwaysShowDirOnReadyPage=yes
DefaultGroupName=WMS仓库管理系统
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=WMS-Setup-{#AppVersion}-windows-x64
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
SetupIconFile={#SourceDir}\tools\wms.ico
UninstallDisplayIcon={app}\WMS.exe
UninstallDisplayName=WMS仓库管理系统 {#AppVersion}
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Default.isl"

[Messages]
SetupWindowTitle=安装 - %1
SetupAppTitle=安装程序
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=立即安装(&I)
ButtonFinish=完成(&F)
ButtonCancel=取消
ButtonYes=是(&Y)
ButtonNo=否(&N)
ButtonBrowse=浏览(&R)...
ButtonOK=确定
WelcomeLabel1=欢迎使用 [name] 安装向导
WelcomeLabel2=本程序将在您的电脑上安装 [name/ver]（离线免环境版，无需额外安装 Python 或联网下载依赖）。%n%n安装完成后，双击桌面上的「WMS仓库管理系统」图标即可自动启动并打开浏览器登录。%n%n如果目标目录已有历史业务数据，本次安装将自动保留全部数据库、备份与附件。
WizardSelectDir=选择安装位置
SelectDirDesc=您想将 [name] 安装到哪里？
SelectDirLabel3=安装程序将把 [name] 安装到以下文件夹中。
SelectDirBrowseLabel=点击「下一步」继续；如需更换安装路径，请点击「浏览」。
WizardSelectTasks=选择快捷方式
SelectTasksDesc=请选择需要创建的快捷方式：
SelectTasksLabel2=勾选您希望安装程序执行的附加任务，然后点击「下一步」。
WizardReady=准备安装
ReadyLabel1=安装程序已准备好在您的电脑上安装 [name]。
ReadyLabel2a=点击「立即安装」开始安装；如需修改设置，请点击「上一步」。
WizardInstalling=正在安装
InstallingLabel=正在安装 [name]，请稍候...
FinishedHeadingLabel=[name] 安装完成
FinishedLabelNoIcons=[name] 已成功安装到您的电脑中。
FinishedLabel=[name] 已成功安装到您的电脑中。双击桌面上的「WMS仓库管理系统」图标即可随时启动。
ClickFinish=点击「完成」退出安装向导。
ReadyMemoDir=安装位置：
ReadyMemoTasks=附加任务：
ReadyMemoGroup=开始菜单文件夹：
DiskSpaceMBLabel=至少需要 [mb] MB 可用磁盘空间。
DiskSpaceGBLabel=至少需要 [gb] GB 可用磁盘空间。
DirExistsTitle=文件夹已存在
DirExists=文件夹：%n%n%1%n%n已经存在。是否安装到此文件夹？（如内含已有业务数据库，将自动保留不覆盖）
InvalidPath=请输入包含盘符的完整路径，例如：%n%nD:\WMS
ExitSetupTitle=退出安装
ExitSetupMessage=安装尚未完成。如果现在退出，程序将不会被安装。%n%n确定要退出安装向导吗？
ConfirmUninstall=确定要卸载 %1 吗？%n%n提示：您的业务数据库、备份和上传附件将保留在安装目录中，不会被删除。
UninstalledAll=%1 已成功卸载。您的业务数据库与备份文件已保留在原目录中。

[Tasks]
Name: "desktopicon"; Description: "在桌面创建「WMS仓库管理系统」快捷方式（推荐，双击即可启动）"; GroupDescription: "快捷方式："
Name: "autostart"; Description: "开机自动启动 WMS（静默缩到右下角托盘，适合主机/主力电脑）"; GroupDescription: "开机启动："; Flags: unchecked

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "WMSWarehouseLauncher"; ValueData: """{app}\WMS.exe"" --minimized"; Tasks: autostart; Flags: uninsdeletevalue

[Files]
; 仅释放已校验的程序与便携 Python，显式排除全部运行期数据目录
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "app\instance\*,app\backups\*,app\logs\*,app\static\uploads\*,setup.log,server.log,console.log"

[Icons]
Name: "{autodesktop}\WMS仓库管理系统"; Filename: "{app}\WMS.exe"; WorkingDir: "{app}"; Tasks: desktopicon; Comment: "双击启动 WMS 仓库管理系统并自动打开浏览器"
Name: "{group}\WMS仓库管理系统"; Filename: "{app}\WMS.exe"; WorkingDir: "{app}"
#if FileExists(SourceDir + "\shipment\WmsShipment.exe")
Name: "{group}\WMS 发货工作台"; Filename: "{app}\shipment\WmsShipment.exe"; WorkingDir: "{app}\shipment"; Comment: "货拉拉企业运单、货拉拉与跨越速运选单"
#endif
Name: "{group}\打开登录页面"; Filename: "{app}\open_login.bat"; WorkingDir: "{app}"
Name: "{group}\安全停止 WMS 服务"; Filename: "{app}\stop_wms.bat"; WorkingDir: "{app}"
Name: "{group}\卸载 WMS仓库管理系统"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\WMS.exe"; WorkingDir: "{app}"; Description: "立即启动 WMS仓库管理系统并打开浏览器"; Flags: nowait postinstall skipifsilent

[Code]
var
  AdminPwdPage: TInputQueryWizardPage;

function SetEnvironmentVariableW(lpName: string; lpValue: string): BOOL;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function ClearEnvironmentVariableW(lpName: string; lpValue: Integer): BOOL;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function GetDefaultInstallDir(Param: string): string;
begin
  if DirExists('D:\') then
    Result := 'D:\WMS'
  else
    Result := ExpandConstant('{localappdata}\WMS');
end;

function TargetDatabaseExists(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\app\instance\inventory.db'));
end;

procedure InitializeWizard();
begin
  AdminPwdPage := CreateInputQueryPage(
    wpSelectTasks,
    '设置管理员初始密码',
    '首次安装需为默认管理员账号 admin 设置登录密码',
    '请设置至少 6 位的密码（出于安全要求，不能设为 admin）。安装完成后将自动为您创建全新空仓库数据库。'
  );
  AdminPwdPage.Add('管理员密码（账号 admin）：', True);
  AdminPwdPage.Add('确认管理员密码：', True);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if PageID = AdminPwdPage.ID then
  begin
    if WizardSilent or TargetDatabaseExists() then
      Result := True;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Pwd1, Pwd2: string;
begin
  Result := True;
  if CurPageID = AdminPwdPage.ID then
  begin
    Pwd1 := Trim(AdminPwdPage.Values[0]);
    Pwd2 := Trim(AdminPwdPage.Values[1]);
    if Length(Pwd1) < 6 then
    begin
      MsgBox('管理员密码长度至少需要 6 位，请重新输入。', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if CompareText(Pwd1, 'admin') = 0 then
    begin
      MsgBox('出于安全要求，初始密码不能设为弱口令 admin，请设置其他密码。', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if AdminPwdPage.Values[0] <> AdminPwdPage.Values[1] then
    begin
      MsgBox('两次输入的密码不一致，请重新核对。', mbError, MB_OK);
      Result := False;
      Exit;
    end;
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo,
  MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: string): string;
begin
  Result := MemoDirInfo + NewLine + NewLine;
  if TargetDatabaseExists() then
    Result := Result + '数据保护状态：' + NewLine + Space + '检测到目标目录已有历史数据库，本次仅升级程序，完整保留全部业务数据。' + NewLine + NewLine
  else if not WizardSilent then
    Result := Result + '首次初始化：' + NewLine + Space + '安装后将自动创建空仓库数据库并设置管理员（admin）密码。' + NewLine + NewLine;
  if MemoTasksInfo <> '' then
    Result := Result + MemoTasksInfo;
end;

function PrepareToInstall(var NeedsRestart: Boolean): string;
var
  StopBat: string;
  ResultCode: Integer;
begin
  Result := '';
  StopBat := ExpandConstant('{app}\stop_wms.bat');
  if FileExists(StopBat) and FileExists(ExpandConstant('{app}\python\python.exe')) then
  begin
    Exec(ExpandConstant('{cmd}'), '/d /c "' + StopBat + '"', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(1000);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'WMSWarehouseLauncher');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  PythonExe, InitScript, HelperScript, Pwd: string;
  ResultCode: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    if not WizardSilent then
    begin
      PythonExe := ExpandConstant('{app}\python\python.exe');
      HelperScript := ExpandConstant('{app}\tools\launcher_helpers.py');
      if FileExists(PythonExe) and FileExists(HelperScript) then
      begin
        Exec(PythonExe, '"' + HelperScript + '" choose-port --root "' + ExpandConstant('{app}') + '" --preferred 8080 --fallback 8081', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
      end;
    end;
    if WizardSilent or TargetDatabaseExists() then
      Exit;
    Pwd := AdminPwdPage.Values[0];
    if Trim(Pwd) = '' then
      Exit;
    PythonExe := ExpandConstant('{app}\python\python.exe');
    InitScript := ExpandConstant('{app}\tools\init_portable_database.py');
    if FileExists(PythonExe) and FileExists(InitScript) then
    begin
      SetEnvironmentVariableW('PYTHONUTF8', '1');
      SetEnvironmentVariableW('PYTHONIOENCODING', 'utf-8');
      SetEnvironmentVariableW('WMS_BOOTSTRAP_PASSWORD', Pwd);
      try
        if (not Exec(PythonExe, '"' + InitScript + '" --initialize', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode)) or (ResultCode <> 0) then
        begin
          MsgBox('数据库自动初始化未完成（错误码 ' + IntToStr(ResultCode) + '）。您仍可在点击「完成」启动 WMS 后按向导完成初始化。', mbInformation, MB_OK);
        end;
      finally
        ClearEnvironmentVariableW('WMS_BOOTSTRAP_PASSWORD', 0);
      end;
    end;
  end;
end;
