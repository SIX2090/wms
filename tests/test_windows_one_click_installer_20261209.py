# -*- coding: utf-8 -*-
"""Windows 一键 EXE 安装包与图形化桌面启动器回归锁（2026-12-09）。"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_CS = ROOT / "tools" / "wms_launcher.cs"
INSTALLER_ISS = ROOT / "tools" / "wms_installer.iss"
BUILD_INSTALLER_PS1 = ROOT / "tools" / "build_windows_installer.ps1"
BUILD_PORTABLE_PS1 = ROOT / "tools" / "build_portable_dist.ps1"
WORKFLOW_YML = ROOT / ".github" / "workflows" / "windows-release.yml"


def test_desktop_launcher_contracts_and_security():
    src = LAUNCHER_CS.read_text(encoding="utf-8")
    # 单实例防多开 + 自动打开浏览器
    assert "new Mutex(true, LauncherPaths.BuildMutexName(), out createdNew)" in src
    assert "LauncherHelpers.OpenBrowser(LauncherPaths.LoginUrl)" in src
    # G10：首次初始化图形引导，密码长度 >= 6，禁止弱口令 admin，且通过环境变量传密不拼命令行
    assert "FirstRunSetupForm" in src
    assert 'string.Equals(pwd.Trim(), "admin", StringComparison.OrdinalIgnoreCase)' in src
    assert 'psi.EnvironmentVariables["WMS_BOOTSTRAP_PASSWORD"] = password;' in src
    assert "--initialize" in src
    # 与 service_control.py 严格进程身份对齐 + 安全无黑框停服 + 托盘防误关
    assert 'psi.FileName = LauncherPaths.PythonExe;' in src
    assert 'psi.Arguments = "\\"" + LauncherPaths.RunServerPy + "\\"";' in src
    assert 'psi.EnvironmentVariables["WMS_NO_DB_TOUCH"] = "1";' in src
    assert "LauncherPaths.ServiceControlPy" in src
    assert "NotifyIcon" in src
    assert "DetectLanLoginUrl" in src


def test_inno_setup_installer_chinese_wizard_and_data_safety():
    iss = INSTALLER_ISS.read_text(encoding="utf-8")
    assert "AppName=WMS仓库管理系统" in iss
    assert "DefaultDirName={code:GetDefaultInstallDir}" in iss
    assert "DisableDirPage=no" in iss
    assert "DisableWelcomePage=no" in iss
    assert "ReadyMemoDir=安装位置：" in iss
    assert "ReadyMemoTasks=附加任务：" in iss
    assert "PrivilegesRequired=lowest" in iss
    assert "OutputBaseFilename=WMS-Setup-{#AppVersion}-windows-x64" in iss
    # 数据保护：排除运行期目录，升级跳过初始化并先停旧实例
    assert 'Excludes: "app\\instance\\*,app\\backups\\*,app\\logs\\*,app\\static\\uploads\\*' in iss
    assert "TargetDatabaseExists()" in iss
    assert "if WizardSilent or TargetDatabaseExists() then" in iss
    assert "PrepareToInstall" in iss and "stop_wms.bat" in iss
    # G10 密码设置走环境变量并立即清空，不拼进命令行
    assert "SetEnvironmentVariableW('WMS_BOOTSTRAP_PASSWORD', Pwd)" in iss
    assert "ClearEnvironmentVariableW('WMS_BOOTSTRAP_PASSWORD', 0)" in iss
    assert "CompareText(Pwd1, 'admin') = 0" in iss
    # 桌面快捷方式 + 安装完成直接启动 WMS.exe
    assert 'Name: "{autodesktop}\\WMS仓库管理系统"; Filename: "{app}\\WMS.exe"' in iss
    assert 'Filename: "{app}\\WMS.exe"' in iss and "postinstall skipifsilent" in iss


def test_portable_builder_and_workflow_wire_one_click_exe():
    portable_ps1 = BUILD_PORTABLE_PS1.read_text(encoding="utf-8")
    assert "tools\\wms_launcher.cs" in portable_ps1
    assert "System.Windows.Forms, System.Drawing" in portable_ps1

    installer_ps1 = BUILD_INSTALLER_PS1.read_text(encoding="utf-8")
    assert "Refusing to build installer from a package containing inventory.db" in installer_ps1
    assert "New-Object System.Text.UTF8Encoding($true)" in installer_ps1
    assert "/VERYSILENT" in installer_ps1
    assert "manage_release_manifest.py" in installer_ps1

    workflow = WORKFLOW_YML.read_text(encoding="utf-8")
    assert "./tools/build_windows_installer.ps1" in workflow
    assert "-VerifySilentInstall" in workflow
    assert "WMS-Setup-$ver-windows-x64.exe" in workflow
    assert "gh release upload $tag $exe $sha" in workflow


@pytest.mark.skipif(os.name != "nt", reason="Windows .NET Add-Type compilation check")
def test_desktop_launcher_compiles_cleanly_on_windows(tmp_path):
    ps = shutil.which("powershell.exe") or shutil.which("powershell")
    if not ps:
        pytest.skip("Windows PowerShell required for Add-Type compilation")
    out_exe = tmp_path / "WMS.exe"
    cmd = (
        "$ErrorActionPreference='Stop'; "
        f"$src = [System.IO.File]::ReadAllText('{LAUNCHER_CS}', [System.Text.Encoding]::UTF8); "
        "Add-Type -TypeDefinition $src -ReferencedAssemblies System.Windows.Forms, System.Drawing "
        f"-OutputAssembly '{out_exe}' -OutputType WindowsApplication"
    )
    proc = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out_exe.is_file() and out_exe.stat().st_size > 4096
