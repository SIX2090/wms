using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace WmsDesktopLauncher
{
    internal static class LauncherPaths
    {
        public static string BaseDir
        {
            get { return AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/'); }
        }

        public static string AppDir
        {
            get { return Path.Combine(BaseDir, "app"); }
        }

        public static string PythonExe
        {
            get { return Path.Combine(BaseDir, "python", "python.exe"); }
        }

        public static string RunServerPy
        {
            get { return Path.Combine(AppDir, "run_server.py"); }
        }

        public static string ServiceControlPy
        {
            get { return Path.Combine(AppDir, "service_control.py"); }
        }

        public static string InitDatabasePy
        {
            get { return Path.Combine(BaseDir, "tools", "init_portable_database.py"); }
        }

        public static string DatabaseFile
        {
            get { return Path.Combine(AppDir, "instance", "inventory.db"); }
        }

        public static string LogsDir
        {
            get { return Path.Combine(AppDir, "logs"); }
        }

        public static string LauncherLogFile
        {
            get { return Path.Combine(LogsDir, "launcher.log"); }
        }

        public static string AppLogFile
        {
            get { return Path.Combine(LogsDir, "app.log"); }
        }

        public static string LoginUrl
        {
            get { return "http://127.0.0.1:8080/login"; }
        }

        public static string BuildMutexName()
        {
            string normalized = BaseDir.ToLowerInvariant();
            using (SHA256 sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(Encoding.UTF8.GetBytes(normalized));
                StringBuilder sb = new StringBuilder();
                for (int i = 0; i < 8; i++)
                {
                    sb.Append(hash[i].ToString("x2"));
                }
                return "Local\\WMS_Desktop_Launcher_" + sb.ToString();
            }
        }
    }

    internal static class LauncherHelpers
    {
        public static bool IsLoginEndpointReady(int timeoutMs)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(LauncherPaths.LoginUrl);
                req.Method = "GET";
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.AllowAutoRedirect = true;
                req.Proxy = null;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    int code = (int)resp.StatusCode;
                    return code >= 200 && code < 400;
                }
            }
            catch
            {
                return false;
            }
        }

        public static void OpenBrowser(string url)
        {
            try
            {
                Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "无法自动打开浏览器，请手动访问：\n" + url + "\n\n详细信息：" + ex.Message,
                    "WMS仓库管理系统",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning);
            }
        }

        public static string DetectLanLoginUrl()
        {
            try
            {
                NetworkInterface[] interfaces = NetworkInterface.GetAllNetworkInterfaces();
                foreach (NetworkInterface ni in interfaces)
                {
                    if (ni.OperationalStatus != OperationalStatus.Up)
                    {
                        continue;
                    }
                    if (ni.NetworkInterfaceType == NetworkInterfaceType.Loopback ||
                        ni.NetworkInterfaceType == NetworkInterfaceType.Tunnel)
                    {
                        continue;
                    }
                    string desc = (ni.Description ?? string.Empty).ToLowerInvariant();
                    if (desc.Contains("virtual") || desc.Contains("vmware") ||
                        desc.Contains("hyper-v") || desc.Contains("loopback"))
                    {
                        continue;
                    }
                    IPInterfaceProperties props = ni.GetIPProperties();
                    foreach (UnicastIPAddressInformation addr in props.UnicastAddresses)
                    {
                        if (addr.Address.AddressFamily != AddressFamily.InterNetwork)
                        {
                            continue;
                        }
                        if (IPAddress.IsLoopback(addr.Address))
                        {
                            continue;
                        }
                        string ip = addr.Address.ToString();
                        if (ip.StartsWith("169.254."))
                        {
                            continue;
                        }
                        return "http://" + ip + ":8080/login";
                    }
                }
            }
            catch
            {
                // 忽略网卡读取异常，回退提示
            }
            return string.Empty;
        }
    }

    internal sealed class FirstRunSetupForm : Form
    {
        private readonly TextBox _pwdBox;
        private readonly TextBox _confirmBox;
        private readonly Button _okButton;
        private readonly Button _cancelButton;
        private readonly Label _statusLabel;
        private bool _busy;

        public FirstRunSetupForm()
        {
            Text = "WMS仓库管理系统 - 首次使用初始化";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(430, 270);
            Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);
            BackColor = Color.White;

            Label title = new Label();
            title.Text = "首次使用，请为管理员账号 admin 设置登录密码";
            title.Font = new Font("Microsoft YaHei UI", 10.5F, FontStyle.Bold);
            title.AutoSize = false;
            title.Bounds = new Rectangle(24, 18, 382, 26);
            Controls.Add(title);

            Label hint = new Label();
            hint.Text = "程序将为您创建全新空仓库数据库（不会覆盖已有数据）。\n密码至少 6 位，且不能为默认弱口令 admin。";
            hint.ForeColor = Color.FromArgb(95, 107, 122);
            hint.AutoSize = false;
            hint.Bounds = new Rectangle(24, 48, 382, 38);
            Controls.Add(hint);

            Label pwdLabel = new Label();
            pwdLabel.Text = "管理员密码：";
            pwdLabel.AutoSize = true;
            pwdLabel.Location = new Point(24, 102);
            Controls.Add(pwdLabel);

            _pwdBox = new TextBox();
            _pwdBox.UseSystemPasswordChar = true;
            _pwdBox.Bounds = new Rectangle(126, 98, 280, 26);
            Controls.Add(_pwdBox);

            Label confirmLabel = new Label();
            confirmLabel.Text = "确认密码：";
            confirmLabel.AutoSize = true;
            confirmLabel.Location = new Point(24, 142);
            Controls.Add(confirmLabel);

            _confirmBox = new TextBox();
            _confirmBox.UseSystemPasswordChar = true;
            _confirmBox.Bounds = new Rectangle(126, 138, 280, 26);
            Controls.Add(_confirmBox);

            _statusLabel = new Label();
            _statusLabel.Text = string.Empty;
            _statusLabel.ForeColor = Color.FromArgb(192, 57, 43);
            _statusLabel.AutoSize = false;
            _statusLabel.Bounds = new Rectangle(24, 174, 382, 34);
            Controls.Add(_statusLabel);

            _okButton = new Button();
            _okButton.Text = "初始化并启动";
            _okButton.BackColor = Color.FromArgb(13, 110, 253);
            _okButton.ForeColor = Color.White;
            _okButton.FlatStyle = FlatStyle.Flat;
            _okButton.FlatAppearance.BorderSize = 0;
            _okButton.Bounds = new Rectangle(196, 218, 120, 34);
            _okButton.Click += OnInitializeClick;
            Controls.Add(_okButton);

            _cancelButton = new Button();
            _cancelButton.Text = "取消";
            _cancelButton.Bounds = new Rectangle(326, 218, 80, 34);
            _cancelButton.DialogResult = DialogResult.Cancel;
            Controls.Add(_cancelButton);

            AcceptButton = _okButton;
            CancelButton = _cancelButton;
        }

        private void OnInitializeClick(object sender, EventArgs e)
        {
            if (_busy)
            {
                return;
            }
            string pwd = _pwdBox.Text ?? string.Empty;
            string confirm = _confirmBox.Text ?? string.Empty;
            if (pwd.Trim().Length < 6)
            {
                _statusLabel.Text = "密码长度至少需要 6 位，请重新输入。";
                _pwdBox.Focus();
                return;
            }
            if (string.Equals(pwd.Trim(), "admin", StringComparison.OrdinalIgnoreCase))
            {
                _statusLabel.Text = "出于安全要求，初始密码不能设为 admin。";
                _pwdBox.Focus();
                return;
            }
            if (!string.Equals(pwd, confirm, StringComparison.Ordinal))
            {
                _statusLabel.Text = "两次输入的密码不一致，请核对后重试。";
                _confirmBox.Focus();
                return;
            }

            _busy = true;
            _okButton.Enabled = false;
            _cancelButton.Enabled = false;
            _pwdBox.Enabled = false;
            _confirmBox.Enabled = false;
            _statusLabel.ForeColor = Color.FromArgb(13, 110, 253);
            _statusLabel.Text = "正在初始化数据库，请稍候（约 5-15 秒）...";

            Thread worker = new Thread(delegate()
            {
                string errorText = RunDatabaseInit(pwd);
                BeginInvoke(new Action(delegate()
                {
                    _busy = false;
                    if (string.IsNullOrEmpty(errorText))
                    {
                        DialogResult = DialogResult.OK;
                        Close();
                    }
                    else
                    {
                        _okButton.Enabled = true;
                        _cancelButton.Enabled = true;
                        _pwdBox.Enabled = true;
                        _confirmBox.Enabled = true;
                        _statusLabel.ForeColor = Color.FromArgb(192, 57, 43);
                        _statusLabel.Text = "初始化失败：" + errorText;
                    }
                }));
            });
            worker.IsBackground = true;
            worker.Start();
        }

        private static string RunDatabaseInit(string password)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = LauncherPaths.PythonExe;
                psi.Arguments = "\"" + LauncherPaths.InitDatabasePy + "\" --initialize";
                psi.WorkingDirectory = LauncherPaths.BaseDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                psi.StandardErrorEncoding = Encoding.UTF8;
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                psi.EnvironmentVariables["WMS_BOOTSTRAP_PASSWORD"] = password;

                using (Process proc = Process.Start(psi))
                {
                    string stdout = proc.StandardOutput.ReadToEnd();
                    string stderr = proc.StandardError.ReadToEnd();
                    proc.WaitForExit();
                    if (proc.ExitCode == 0 || File.Exists(LauncherPaths.DatabaseFile))
                    {
                        return string.Empty;
                    }
                    string detail = !string.IsNullOrWhiteSpace(stderr) ? stderr.Trim() : stdout.Trim();
                    if (detail.Length > 180)
                    {
                        detail = detail.Substring(detail.Length - 180);
                    }
                    return string.IsNullOrWhiteSpace(detail) ? "初始化进程返回异常代码 " + proc.ExitCode : detail;
                }
            }
            catch (Exception ex)
            {
                return ex.Message;
            }
        }
    }

    internal sealed class LauncherMainForm : Form
    {
        private readonly Label _statusDot;
        private readonly Label _statusText;
        private readonly Label _localUrlValue;
        private readonly Label _lanUrlValue;
        private readonly Button _openBrowserBtn;
        private readonly Button _copyLanBtn;
        private readonly Button _openLogsBtn;
        private readonly Button _stopBtn;
        private readonly NotifyIcon _trayIcon;
        private readonly object _logLock = new object();
        private readonly Queue<string> _recentLogLines = new Queue<string>();

        private Process _serverProcess;
        private bool _externalRunning;
        private bool _stopping;
        private bool _allowClose;
        private string _lanUrl = string.Empty;

        public LauncherMainForm()
        {
            Text = "WMS仓库管理系统";
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(460, 310);
            Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);
            BackColor = Color.White;

            Panel header = new Panel();
            header.BackColor = Color.FromArgb(245, 248, 255);
            header.Bounds = new Rectangle(0, 0, 460, 68);
            Controls.Add(header);

            Label appTitle = new Label();
            appTitle.Text = "WMS 仓库管理系统";
            appTitle.Font = new Font("Microsoft YaHei UI", 13F, FontStyle.Bold);
            appTitle.ForeColor = Color.FromArgb(31, 45, 61);
            appTitle.AutoSize = true;
            appTitle.Location = new Point(22, 12);
            header.Controls.Add(appTitle);

            _statusDot = new Label();
            _statusDot.Text = "●";
            _statusDot.Font = new Font("Microsoft YaHei UI", 10F, FontStyle.Bold);
            _statusDot.ForeColor = Color.FromArgb(13, 110, 253);
            _statusDot.AutoSize = true;
            _statusDot.Location = new Point(22, 41);
            header.Controls.Add(_statusDot);

            _statusText = new Label();
            _statusText.Text = "正在启动服务，请稍候...";
            _statusText.ForeColor = Color.FromArgb(64, 78, 92);
            _statusText.AutoSize = true;
            _statusText.Location = new Point(40, 41);
            header.Controls.Add(_statusText);

            Label localLabel = new Label();
            localLabel.Text = "本机登录地址：";
            localLabel.ForeColor = Color.FromArgb(95, 107, 122);
            localLabel.AutoSize = true;
            localLabel.Location = new Point(24, 88);
            Controls.Add(localLabel);

            _localUrlValue = new Label();
            _localUrlValue.Text = LauncherPaths.LoginUrl;
            _localUrlValue.Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold);
            _localUrlValue.AutoSize = true;
            _localUrlValue.Location = new Point(132, 88);
            Controls.Add(_localUrlValue);

            Label lanLabel = new Label();
            lanLabel.Text = "手机/局域网：";
            lanLabel.ForeColor = Color.FromArgb(95, 107, 122);
            lanLabel.AutoSize = true;
            lanLabel.Location = new Point(24, 118);
            Controls.Add(lanLabel);

            _lanUrl = LauncherHelpers.DetectLanLoginUrl();
            _lanUrlValue = new Label();
            _lanUrlValue.Text = string.IsNullOrEmpty(_lanUrl) ? "未检测到局域网连接（仅本机可用）" : _lanUrl;
            _lanUrlValue.AutoSize = false;
            _lanUrlValue.Bounds = new Rectangle(132, 118, 304, 22);
            Controls.Add(_lanUrlValue);

            Label accountHint = new Label();
            accountHint.Text = "默认管理员账号：admin（密码为安装或首次启动时设置的密码）\n提示：使用期间请保持本程序运行，可最小化到右下角托盘。";
            accountHint.ForeColor = Color.FromArgb(108, 117, 125);
            accountHint.AutoSize = false;
            accountHint.Bounds = new Rectangle(24, 150, 412, 42);
            Controls.Add(accountHint);

            _openBrowserBtn = new Button();
            _openBrowserBtn.Text = "打开系统（浏览器）";
            _openBrowserBtn.BackColor = Color.FromArgb(13, 110, 253);
            _openBrowserBtn.ForeColor = Color.White;
            _openBrowserBtn.FlatStyle = FlatStyle.Flat;
            _openBrowserBtn.FlatAppearance.BorderSize = 0;
            _openBrowserBtn.Enabled = false;
            _openBrowserBtn.Bounds = new Rectangle(24, 206, 200, 38);
            _openBrowserBtn.Click += delegate { LauncherHelpers.OpenBrowser(LauncherPaths.LoginUrl); };
            Controls.Add(_openBrowserBtn);

            _copyLanBtn = new Button();
            _copyLanBtn.Text = "复制手机访问地址";
            _copyLanBtn.Enabled = !string.IsNullOrEmpty(_lanUrl);
            _copyLanBtn.Bounds = new Rectangle(236, 206, 200, 38);
            _copyLanBtn.Click += OnCopyLanClick;
            Controls.Add(_copyLanBtn);

            _openLogsBtn = new Button();
            _openLogsBtn.Text = "打开日志目录";
            _openLogsBtn.Bounds = new Rectangle(24, 256, 200, 34);
            _openLogsBtn.Click += OnOpenLogsClick;
            Controls.Add(_openLogsBtn);

            _stopBtn = new Button();
            _stopBtn.Text = "安全停止并退出";
            _stopBtn.ForeColor = Color.FromArgb(192, 57, 43);
            _stopBtn.Bounds = new Rectangle(236, 256, 200, 34);
            _stopBtn.Click += delegate { StopAndExit(); };
            Controls.Add(_stopBtn);

            ContextMenuStrip trayMenu = new ContextMenuStrip();
            trayMenu.Items.Add("显示控制面板", null, delegate { RestoreFromTray(); });
            trayMenu.Items.Add("打开系统（浏览器）", null, delegate { LauncherHelpers.OpenBrowser(LauncherPaths.LoginUrl); });
            trayMenu.Items.Add(new ToolStripSeparator());
            trayMenu.Items.Add("安全停止并退出", null, delegate { StopAndExit(); });

            _trayIcon = new NotifyIcon();
            _trayIcon.Icon = SystemIcons.Application;
            _trayIcon.Text = "WMS仓库管理系统";
            _trayIcon.ContextMenuStrip = trayMenu;
            _trayIcon.Visible = true;
            _trayIcon.DoubleClick += delegate { RestoreFromTray(); };

            Shown += delegate { BeginStartServer(); };
            FormClosing += OnMainFormClosing;
        }

        private void OnCopyLanClick(object sender, EventArgs e)
        {
            if (string.IsNullOrEmpty(_lanUrl))
            {
                return;
            }
            try
            {
                Clipboard.SetText(_lanUrl);
                MessageBox.Show("已复制手机访问地址：\n" + _lanUrl + "\n\n手机连接同一 Wi-Fi 后用浏览器打开即可。",
                    "WMS仓库管理系统", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            catch
            {
                MessageBox.Show("手机访问地址：" + _lanUrl, "WMS仓库管理系统",
                    MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
        }

        private void OnOpenLogsClick(object sender, EventArgs e)
        {
            try
            {
                Directory.CreateDirectory(LauncherPaths.LogsDir);
                Process.Start(new ProcessStartInfo("explorer.exe", "\"" + LauncherPaths.LogsDir + "\"") { UseShellExecute = true });
            }
            catch (Exception ex)
            {
                MessageBox.Show("打开日志目录失败：" + ex.Message, "WMS仓库管理系统",
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private void RestoreFromTray()
        {
            Show();
            WindowState = FormWindowState.Normal;
            Activate();
        }

        private void OnMainFormClosing(object sender, FormClosingEventArgs e)
        {
            if (_allowClose)
            {
                _trayIcon.Visible = false;
                _trayIcon.Dispose();
                return;
            }
            if (e.CloseReason == CloseReason.UserClosing)
            {
                DialogResult choice = MessageBox.Show(
                    "是否最小化到右下角托盘继续保持 WMS 运行？\n\n" +
                    "• 点击「是」：隐藏到托盘，仓库系统继续工作（推荐）\n" +
                    "• 点击「否」：安全停止仓库服务并退出\n" +
                    "• 点击「取消」：保持窗口打开",
                    "WMS仓库管理系统",
                    MessageBoxButtons.YesNoCancel,
                    MessageBoxIcon.Question);
                if (choice == DialogResult.Yes)
                {
                    e.Cancel = true;
                    Hide();
                    _trayIcon.ShowBalloonTip(2500, "WMS仍在后台运行", "双击右下角图标可重新打开控制面板。", ToolTipIcon.Info);
                    return;
                }
                if (choice == DialogResult.Cancel)
                {
                    e.Cancel = true;
                    return;
                }
                e.Cancel = true;
                StopAndExit();
            }
        }

        private void UpdateStatus(Color dotColor, string text, bool ready)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action(delegate() { UpdateStatus(dotColor, text, ready); }));
                return;
            }
            _statusDot.ForeColor = dotColor;
            _statusText.Text = text;
            _openBrowserBtn.Enabled = ready;
            _trayIcon.Text = ready ? "WMS仓库管理系统（运行中）" : "WMS仓库管理系统";
        }

        private void AppendLog(string line)
        {
            if (line == null)
            {
                return;
            }
            lock (_logLock)
            {
                _recentLogLines.Enqueue(line);
                while (_recentLogLines.Count > 25)
                {
                    _recentLogLines.Dequeue();
                }
                try
                {
                    Directory.CreateDirectory(LauncherPaths.LogsDir);
                    File.AppendAllText(LauncherPaths.LauncherLogFile, line + Environment.NewLine, Encoding.UTF8);
                }
                catch
                {
                    // 日志写入失败不影响主流程
                }
            }
        }

        private string GetRecentLogTail()
        {
            lock (_logLock)
            {
                if (_recentLogLines.Count == 0)
                {
                    return "（无控制台输出，请查看 logs\\app.log）";
                }
                List<string> lines = new List<string>(_recentLogLines);
                int take = Math.Min(8, lines.Count);
                return string.Join(Environment.NewLine, lines.GetRange(lines.Count - take, take).ToArray());
            }
        }

        private void BeginStartServer()
        {
            Thread starter = new Thread(StartServerWorker);
            starter.IsBackground = true;
            starter.Start();
        }

        private void StartServerWorker()
        {
            if (LauncherHelpers.IsLoginEndpointReady(1500))
            {
                _externalRunning = true;
                UpdateStatus(Color.FromArgb(25, 135, 84), "运行中（已连接到现有 8080 服务）", true);
                LauncherHelpers.OpenBrowser(LauncherPaths.LoginUrl);
                return;
            }

            try
            {
                Directory.CreateDirectory(LauncherPaths.LogsDir);
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = LauncherPaths.PythonExe;
                psi.Arguments = "\"" + LauncherPaths.RunServerPy + "\"";
                psi.WorkingDirectory = LauncherPaths.AppDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                psi.StandardErrorEncoding = Encoding.UTF8;
                psi.EnvironmentVariables["FLASK_ENV"] = "production";
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                psi.EnvironmentVariables["WMS_NO_DB_TOUCH"] = "1";
                psi.EnvironmentVariables["WMS_ALLOW_AUTO_SECRET_KEY"] = "1";
                psi.EnvironmentVariables["WMS_ALLOW_INSECURE_COOKIE"] = "1";
                psi.EnvironmentVariables["WMS_SKIP_AUTO_UPDATE"] = "1";
                psi.EnvironmentVariables["WMS_LOCAL_PRINT_AGENT"] = "0";
                psi.EnvironmentVariables["LOG_FILE"] = LauncherPaths.AppLogFile;
                psi.EnvironmentVariables["PYTHONPATH"] = LauncherPaths.AppDir;

                Process proc = new Process();
                proc.StartInfo = psi;
                proc.OutputDataReceived += delegate(object s, DataReceivedEventArgs ev) { AppendLog(ev.Data); };
                proc.ErrorDataReceived += delegate(object s, DataReceivedEventArgs ev) { AppendLog(ev.Data); };
                proc.Start();
                proc.BeginOutputReadLine();
                proc.BeginErrorReadLine();
                _serverProcess = proc;

                DateTime deadline = DateTime.UtcNow.AddSeconds(60);
                while (DateTime.UtcNow < deadline)
                {
                    if (_stopping)
                    {
                        return;
                    }
                    if (proc.HasExited)
                    {
                        UpdateStatus(Color.FromArgb(192, 57, 43), "启动失败（服务已退出）", false);
                        ShowStartupFailure("WMS 服务未能正常启动（退出代码 " + proc.ExitCode + "）。\n\n最近日志：\n" + GetRecentLogTail());
                        return;
                    }
                    if (LauncherHelpers.IsLoginEndpointReady(1200))
                    {
                        UpdateStatus(Color.FromArgb(25, 135, 84), "运行中（端口 8080 已就绪）", true);
                        LauncherHelpers.OpenBrowser(LauncherPaths.LoginUrl);
                        return;
                    }
                    Thread.Sleep(500);
                }

                UpdateStatus(Color.FromArgb(192, 57, 43), "启动超时，请查看日志", false);
                ShowStartupFailure("等待 WMS 服务就绪超时（60 秒）。请检查 8080 端口是否被其他软件占用。\n\n最近日志：\n" + GetRecentLogTail());
            }
            catch (Exception ex)
            {
                UpdateStatus(Color.FromArgb(192, 57, 43), "启动异常", false);
                ShowStartupFailure("启动 WMS 时发生异常：\n" + ex.Message);
            }
        }

        private void ShowStartupFailure(string message)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action(delegate() { ShowStartupFailure(message); }));
                return;
            }
            MessageBox.Show(message, "WMS启动失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }

        private void StopAndExit()
        {
            if (_stopping)
            {
                return;
            }
            _stopping = true;
            _stopBtn.Enabled = false;
            _openBrowserBtn.Enabled = false;
            UpdateStatus(Color.FromArgb(108, 117, 125), "正在安全停止服务...", false);

            Thread stopper = new Thread(delegate()
            {
                try
                {
                    if (!_externalRunning && File.Exists(LauncherPaths.ServiceControlPy))
                    {
                        ProcessStartInfo stopPsi = new ProcessStartInfo();
                        stopPsi.FileName = LauncherPaths.PythonExe;
                        stopPsi.Arguments = "\"" + LauncherPaths.ServiceControlPy + "\" stop";
                        stopPsi.WorkingDirectory = LauncherPaths.AppDir;
                        stopPsi.UseShellExecute = false;
                        stopPsi.CreateNoWindow = true;
                        stopPsi.EnvironmentVariables["PYTHONUTF8"] = "1";
                        using (Process sp = Process.Start(stopPsi))
                        {
                            sp.WaitForExit(8000);
                        }
                    }
                }
                catch
                {
                    // 继续由托管子进程兜底退出
                }

                try
                {
                    if (_serverProcess != null && !_serverProcess.HasExited)
                    {
                        if (!_serverProcess.WaitForExit(3000))
                        {
                            _serverProcess.Kill();
                            _serverProcess.WaitForExit(3000);
                        }
                    }
                }
                catch
                {
                    // 忽略已退出进程异常
                }

                BeginInvoke(new Action(delegate()
                {
                    _allowClose = true;
                    Close();
                }));
            });
            stopper.IsBackground = true;
            stopper.Start();
        }
    }

    public static class Program
    {
        [STAThread]
        public static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            if (!File.Exists(LauncherPaths.PythonExe) || !File.Exists(LauncherPaths.RunServerPy))
            {
                MessageBox.Show(
                    "程序文件不完整（缺少内置 Python 运行环境或 app\\run_server.py）。\n请重新运行 WMS 安装包修复安装。",
                    "WMS仓库管理系统",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return;
            }

            bool createdNew;
            using (Mutex instanceMutex = new Mutex(true, LauncherPaths.BuildMutexName(), out createdNew))
            {
                if (!createdNew)
                {
                    if (LauncherHelpers.IsLoginEndpointReady(1500))
                    {
                        LauncherHelpers.OpenBrowser(LauncherPaths.LoginUrl);
                    }
                    else
                    {
                        MessageBox.Show(
                            "WMS 仓库管理系统已在运行或正在启动中，请查看右下角系统托盘图标。",
                            "WMS仓库管理系统",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Information);
                    }
                    return;
                }

                if (!File.Exists(LauncherPaths.DatabaseFile))
                {
                    using (FirstRunSetupForm setup = new FirstRunSetupForm())
                    {
                        if (setup.ShowDialog() != DialogResult.OK)
                        {
                            return;
                        }
                    }
                }

                Application.Run(new LauncherMainForm());
            }
        }
    }
}
