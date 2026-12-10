# -*- coding: utf-8 -*-
"""Windows 一键 EXE 安装包与图形化桌面启动器回归锁（2026-12-09）。"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_CS = ROOT / "tools" / "wms_launcher.cs"
LAUNCHER_HELPERS_PY = ROOT / "tools" / "launcher_helpers.py"
WMS_ICO = ROOT / "tools" / "wms.ico"
INSTALLER_ISS = ROOT / "tools" / "wms_installer.iss"
BUILD_INSTALLER_PS1 = ROOT / "tools" / "build_windows_installer.ps1"
BUILD_PORTABLE_PS1 = ROOT / "tools" / "build_portable_dist.ps1"
WORKFLOW_YML = ROOT / ".github" / "workflows" / "windows-release.yml"


def _load_launcher_helpers():
    spec = importlib.util.spec_from_file_location("tested_launcher_helpers", LAUNCHER_HELPERS_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_custom_ico_asset_exists_and_valid():
    assert WMS_ICO.is_file()
    raw = WMS_ICO.read_bytes()
    assert raw[:4] == b"\x00\x00\x01\x00" and len(raw) > 2048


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
    # 5 项小白体验优化契约：专属图标、8080 端口精确识别、手机扫码弹窗、一键热备份、开机自启托盘
    assert "Icon.ExtractAssociatedIcon(Application.ExecutablePath)" in src
    assert "EndpointProbeState.OccupiedByOther" in src
    assert "LooksLikeWmsLoginResponse" in src
    assert "class MobileQrForm" in src
    assert "一键备份数据" in src
    assert "WMSWarehouseLauncher" in src
    assert "--minimized" in src
    # 局域网访问与 8080→8081 自动端口回退契约
    assert 'psi.EnvironmentVariables["WMS_HOST"] = "0.0.0.0";' in src
    assert 'psi.EnvironmentVariables["WMS_PORT"] = selectedPort.ToString();' in src
    assert 'psi.EnvironmentVariables["WMS_ANDROID_APK_URL"] = "https://gd2026.top/mobile/app";' in src
    assert "FallbackPort = 8081" in src
    assert "wms_port.txt" in src
    assert 'stop --port " + activePort' in src
    assert "DetectLanBaseUrl" in src
    # 冷启动动态进度条与实时耗时提示
    assert "ProgressBarStyle.Marquee" in src
    assert "正在安全校验并启动服务" in src
    assert "正在启动服务，请稍候..." in src


def test_mobile_app_qr_download_page_and_slash_restore_contract():
    mobile_py = (ROOT / "app" / "routes" / "mobile.py").read_text(encoding="utf-8")
    assert "@app.route('/mobile/app/download')" in mobile_py
    assert "@app.route('/mobile/app/get')" in mobile_py
    assert "OFFICIAL_ANDROID_APK_URL = 'https://gd2026.top/mobile/app'" in mobile_py
    assert "OFFICIAL_ANDROID_QR_LANDING_URL = 'https://gd2026.top/mobile/app/get'" in mobile_py
    assert "'gd2026.top'" in mobile_py
    assert "_render_qr_data_uri" in mobile_py

    qr_tpl = (ROOT / "app" / "templates" / "mobile_app_download.html").read_text(encoding="utf-8")
    assert "qr_data_uri" in qr_tpl
    assert "手机微信扫一扫" in qr_tpl
    assert "在浏览器中打开" in qr_tpl
    assert "直接下载 APK 到电脑" not in qr_tpl

    landing_tpl = (ROOT / "app" / "templates" / "mobile_app_qr_landing.html").read_text(encoding="utf-8")
    assert "MicroMessenger" in landing_tpl
    assert "在浏览器中打开" in landing_tpl
    assert "立即下载 WMS App 到手机" in landing_tpl

    label_py = (ROOT / "app" / "routes" / "label_barcode.py").read_text(encoding="utf-8")
    assert "_restore_url_scheme_slashes" in label_py


def test_inno_setup_installer_chinese_wizard_and_data_safety():
    iss = INSTALLER_ISS.read_text(encoding="utf-8")
    assert "AppName=WMS仓库管理系统" in iss
    assert "DefaultDirName={code:GetDefaultInstallDir}" in iss
    assert "DisableDirPage=no" in iss
    assert "DisableWelcomePage=no" in iss
    assert "SetupIconFile={#SourceDir}\\tools\\wms.ico" in iss
    assert "ReadyMemoDir=安装位置：" in iss
    assert "ReadyMemoTasks=附加任务：" in iss
    assert "PrivilegesRequired=lowest" in iss
    assert "PrivilegesRequiredOverridesAllowed=dialog commandline" in iss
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
    # 桌面快捷方式 + 可选开机自启（卸载自动清理） + 安装完成直接启动 WMS.exe
    assert 'Name: "{autodesktop}\\WMS仓库管理系统"; Filename: "{app}\\WMS.exe"' in iss
    assert 'Name: "autostart";' in iss and "Flags: unchecked" in iss
    assert 'ValueName: "WMSWarehouseLauncher"' in iss and "uninsdeletevalue" in iss
    assert "RegDeleteValue(HKCU, 'Software\\Microsoft\\Windows\\CurrentVersion\\Run', 'WMSWarehouseLauncher')" in iss
    assert 'Filename: "{app}\\WMS.exe"' in iss and "postinstall skipifsilent" in iss
    assert "if not WizardSilent then" in iss
    assert "choose-port" in iss and "--fallback 8081" in iss


def test_portable_builder_and_workflow_wire_one_click_exe():
    portable_ps1 = BUILD_PORTABLE_PS1.read_text(encoding="utf-8")
    assert "tools\\wms_launcher.cs" in portable_ps1
    assert "/win32icon:" in portable_ps1
    assert "System.Windows.Forms.dll" in portable_ps1
    assert "Microsoft.CSharp.CSharpCodeProvider" in portable_ps1
    assert "CompileAssemblyFromSource" in portable_ps1
    assert "Add-Type -TypeDefinition $exeSource -CompilerParameters" not in portable_ps1
    assert "wms_port.txt" in portable_ps1

    installer_ps1 = BUILD_INSTALLER_PS1.read_text(encoding="utf-8")
    assert "Refusing to build installer from a package containing inventory.db" in installer_ps1
    assert "New-Object System.Text.UTF8Encoding($true)" in installer_ps1
    assert "/VERYSILENT" in installer_ps1
    assert "/CURRENTUSER" in installer_ps1
    assert "manage_release_manifest.py" in installer_ps1

    workflow = WORKFLOW_YML.read_text(encoding="utf-8")
    assert "./tools/build_windows_installer.ps1" in workflow
    assert "-VerifySilentInstall" in workflow
    assert "WMS-Setup-$ver-windows-x64.exe" in workflow
    assert "gh release upload $tag $exe $sha" in workflow


def test_launcher_helpers_qr_and_hot_backup(tmp_path):
    mod = _load_launcher_helpers()
    # 1. 二维码生成（合法 URL 生成 PNG，非法 URL 拒绝）
    qr_file = tmp_path / "lan_qr.png"
    out = mod.generate_qr_png("http://192.168.1.49:8080/login", qr_file)
    assert out == qr_file.resolve()
    assert qr_file.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    with pytest.raises(ValueError):
        mod.generate_qr_png("javascript:alert(1)", tmp_path / "bad.png")

    # 2. 在线热备份（缺失源库拒绝，存在源库完整拷贝数据且不损坏源库）
    with pytest.raises(FileNotFoundError):
        mod.backup_sqlite_database(tmp_path / "missing_install")

    install_root = tmp_path / "install_ok"
    db_file = install_root / "app" / "instance" / "inventory.db"
    db_file.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO item (name) VALUES ('6204轴承')")
        conn.commit()
    finally:
        conn.close()

    res = mod.backup_sqlite_database(install_root)
    assert res["ok"] is True
    bak_path = Path(res["path"])
    assert bak_path.is_file() and bak_path.parent == (install_root / "app" / "backups").resolve()
    check_conn = sqlite3.connect(str(bak_path))
    try:
        rows = check_conn.execute("SELECT name FROM item").fetchall()
        assert rows == [("6204轴承",)]
    finally:
        check_conn.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows .NET Add-Type compilation check")
def test_desktop_launcher_compiles_with_custom_icon_on_windows(tmp_path):
    ps = shutil.which("powershell.exe") or shutil.which("powershell")
    if not ps:
        pytest.skip("Windows PowerShell required for Add-Type compilation")
    out_exe = tmp_path / "WMS.exe"
    cmd = (
        "$ErrorActionPreference='Stop'; "
        f"$src = [System.IO.File]::ReadAllText('{LAUNCHER_CS}', [System.Text.Encoding]::UTF8); "
        "$cp = New-Object System.CodeDom.Compiler.CompilerParameters; "
        "$cp.GenerateExecutable = $true; "
        f"$cp.OutputAssembly = '{out_exe}'; "
        f"$cp.CompilerOptions = '/target:winexe /win32icon:\"{WMS_ICO}\"'; "
        "foreach ($a in @('System.dll','System.Drawing.dll','System.Windows.Forms.dll')) { [void]$cp.ReferencedAssemblies.Add($a) }; "
        "Add-Type -TypeDefinition $src -CompilerParameters $cp"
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
    assert out_exe.is_file() and out_exe.stat().st_size > 20000


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_launcher_helpers_choose_install_port(tmp_path):
    mod = _load_launcher_helpers()

    # 1. 首选端口空闲时选中 preferred 并写入 app/instance/wms_port.txt
    root1 = tmp_path / "inst_free"
    p_pref = _free_local_port()
    p_fall = _free_local_port()
    while p_fall == p_pref:
        p_fall = _free_local_port()

    res1 = mod.choose_install_port(root1, preferred=p_pref, fallback=p_fall)
    assert res1["ok"] is True
    assert res1["port"] == p_pref
    assert res1["fallback_used"] is False
    assert (root1 / "app" / "instance" / "wms_port.txt").read_text(encoding="ascii").strip() == str(p_pref)

    # 2. 首选端口被非 WMS 程序占用时自动切换至 fallback
    root2 = tmp_path / "inst_fallback"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(32)
        busy_port = blocker.getsockname()[1]
        free_port = _free_local_port()
        while free_port == busy_port:
            free_port = _free_local_port()

        res2 = mod.choose_install_port(root2, preferred=busy_port, fallback=free_port)
        assert res2["ok"] is True
        assert res2["port"] == free_port
        assert res2["fallback_used"] is True
        assert (root2 / "app" / "instance" / "wms_port.txt").read_text(encoding="ascii").strip() == str(free_port)

        # 再次调用时沿用已配置的可用端口
        res2_reuse = mod.choose_install_port(root2, preferred=busy_port, fallback=free_port)
        assert res2_reuse["ok"] is True
        assert res2_reuse["port"] == free_port
        assert res2_reuse["reused"] is True

        # 3. 两个端口均被占用时返回失败
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker2:
            blocker2.bind(("127.0.0.1", 0))
            blocker2.listen(32)
            busy_port2 = blocker2.getsockname()[1]
            root3 = tmp_path / "inst_both_busy"
            res3 = mod.choose_install_port(root3, preferred=busy_port, fallback=busy_port2)
            assert res3["ok"] is False
            assert str(busy_port) in res3["error"] and str(busy_port2) in res3["error"]

    # 4. CLI choose-port 子命令返回 0 与有效 JSON
    root4 = tmp_path / "inst_cli"
    cli_pref = _free_local_port()
    cli_fall = _free_local_port()
    while cli_fall == cli_pref:
        cli_fall = _free_local_port()
    rc = mod.main(["choose-port", "--root", str(root4), "--preferred", str(cli_pref), "--fallback", str(cli_fall)])
    assert rc == 0
    assert mod.read_configured_port(root4) == cli_pref
