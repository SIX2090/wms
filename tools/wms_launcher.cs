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
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace WmsDesktopLauncher
{
    internal enum EndpointProbeState
    {
        NotListening = 0,
        WmsReady = 1,
        OccupiedByOther = 2
    }

    internal static class LauncherPaths
    {
        public const int DefaultPort = 8080;
        public const int FallbackPort = 8081;
        public const string AutoStartRegistryPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
        public const string AutoStartValueName = "WMSWarehouseLauncher";

        private static readonly object _portLock = new object();
        private static int _activePort = ResolveInitialPort();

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

        public static string HelpersPy
        {
            get { return Path.Combine(BaseDir, "tools", "launcher_helpers.py"); }
        }

        public static string DatabaseFile
        {
            get { return Path.Combine(AppDir, "instance", "inventory.db"); }
        }

        public static string PortConfigFile
        {
            get { return Path.Combine(AppDir, "instance", "wms_port.txt"); }
        }

        public static bool HasExplicitEnvPort()
        {
            string raw = Environment.GetEnvironmentVariable("WMS_PORT");
            int parsed;
            return !string.IsNullOrWhiteSpace(raw) && int.TryParse(raw.Trim(), out parsed) && parsed >= 1 && parsed <= 65535;
        }

        private static int ResolveInitialPort()
        {
            string rawEnv = Environment.GetEnvironmentVariable("WMS_PORT");
            int parsed;
            if (!string.IsNullOrWhiteSpace(rawEnv) && int.TryParse(rawEnv.Trim(), out parsed) && parsed >= 1 && parsed <= 65535)
            {
                return parsed;
            }
            try
            {
                string file = PortConfigFile;
                if (File.Exists(file))
                {
                    string rawFile = File.ReadAllText(file, Encoding.UTF8);
                    if (!string.IsNullOrWhiteSpace(rawFile) && int.TryParse(rawFile.Trim(), out parsed) && parsed >= 1 && parsed <= 65535)
                    {
                        return parsed;
                    }
                }
            }
            catch
            {
                // 读取端口配置失败时回退默认端口
            }
            return DefaultPort;
        }

        public static int ActivePort
        {
            get
            {
                lock (_portLock)
                {
                    return _activePort;
                }
            }
        }

        public static void SetActivePort(int port, bool persist)
        {
            if (port < 1 || port > 65535)
            {
                return;
            }
            lock (_portLock)
            {
                _activePort = port;
            }
            if (persist)
            {
                try
                {
                    string file = PortConfigFile;
                    string dir = Path.GetDirectoryName(file);
                    if (!string.IsNullOrEmpty(dir))
                    {
                        Directory.CreateDirectory(dir);
                    }
                    File.WriteAllText(file, port.ToString() + "\n", Encoding.ASCII);
                }
                catch
                {
                    // 持久化失败不阻断启动
                }
            }
        }

        public static string BuildLoginUrl(int port)
        {
            return "http://127.0.0.1:" + port + "/login";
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
            get { return BuildLoginUrl(ActivePort); }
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
        public static Icon LoadAppIcon()
        {
            try
            {
                Icon extracted = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                if (extracted != null)
                {
                    return extracted;
                }
            }
            catch
            {
                // 回退默认图标
            }
            return SystemIcons.Application;
        }

        private static bool IsTcpPortOpen(int port, int timeoutMs)
        {
            try
            {
                IPEndPoint[] listeners = IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners();
                foreach (IPEndPoint ep in listeners)
                {
                    if (ep.Port == port)
                    {
                        return true;
                    }
                }
                return false;
            }
            catch
            {
                try
                {
                    using (TcpClient client = new TcpClient())
                    {
                        IAsyncResult ar = client.BeginConnect("127.0.0.1", port, null, null);
                        bool ok = ar.AsyncWaitHandle.WaitOne(timeoutMs, false);
                        if (!ok)
                        {
                            return false;
                        }
                        client.EndConnect(ar);
                        return true;
                    }
                }
                catch
                {
                    return false;
                }
            }
        }

        private static bool LooksLikeWmsLoginResponse(HttpWebResponse resp, string body)
        {
            if (resp != null && resp.Headers != null)
            {
                foreach (string key in resp.Headers.AllKeys)
                {
                    if (key != null && key.StartsWith("X-WMS-", StringComparison.OrdinalIgnoreCase))
                    {
                        return true;
                    }
                }
            }
            if (string.IsNullOrEmpty(body))
            {
                return false;
            }
            return body.IndexOf("OK1949-2024", StringComparison.OrdinalIgnoreCase) >= 0 ||
                   body.IndexOf("仓库管理", StringComparison.Ordinal) >= 0 ||
                   (body.IndexOf("WMS", StringComparison.OrdinalIgnoreCase) >= 0 &&
                    body.IndexOf("login", StringComparison.OrdinalIgnoreCase) >= 0);
        }

        public static EndpointProbeState ProbeLoginEndpoint(int timeoutMs)
        {
            return ProbeLoginEndpoint(LauncherPaths.ActivePort, timeoutMs);
        }

        public static EndpointProbeState ProbeLoginEndpoint(int port, int timeoutMs)
        {
            if (!IsTcpPortOpen(port, 300))
            {
                return EndpointProbeState.NotListening;
            }
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(LauncherPaths.BuildLoginUrl(port));
                req.Method = "GET";
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.AllowAutoRedirect = true;
                req.Proxy = null;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    int code = (int)resp.StatusCode;
                    string body = string.Empty;
                    using (Stream stream = resp.GetResponseStream())
                    {
                        if (stream != null)
                        {
                            using (StreamReader reader = new StreamReader(stream, Encoding.UTF8))
                            {
                                char[] buf = new char[16384];
                                int read = reader.Read(buf, 0, buf.Length);
                                if (read > 0)
                                {
                                    body = new string(buf, 0, read);
                                }
                            }
                        }
                    }
                    if (code >= 200 && code < 400 && LooksLikeWmsLoginResponse(resp, body))
                    {
                        return EndpointProbeState.WmsReady;
                    }
                    return EndpointProbeState.OccupiedByOther;
                }
            }
            catch (WebException wex)
            {
                if (wex.Response != null)
                {
                    try { wex.Response.Close(); } catch { }
                    return EndpointProbeState.OccupiedByOther;
                }
                return IsTcpPortOpen(port, 300) ? EndpointProbeState.OccupiedByOther : EndpointProbeState.NotListening;
            }
            catch
            {
                return IsTcpPortOpen(port, 300) ? EndpointProbeState.OccupiedByOther : EndpointProbeState.NotListening;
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

        public static void OpenSystem()
        {
            int port = LauncherPaths.ActivePort;
            string folder = Path.Combine(LauncherPaths.BaseDir, "shipment");
            string client = Path.Combine(folder, "WmsShipment.exe");
            if (File.Exists(client) && File.Exists(Path.Combine(folder, "WebView2Loader.dll")) &&
                File.Exists(Path.Combine(folder, "Microsoft.Web.WebView2.Core.dll")) &&
                File.Exists(Path.Combine(folder, "Microsoft.Web.WebView2.WinForms.dll")))
            {
                try
                {
                    using (Process app = Process.Start(new ProcessStartInfo(client, "--wms-port " + port)
                        { WorkingDirectory = folder, UseShellExecute = false }))
                        if (app != null) return;
                }
                catch (System.ComponentModel.Win32Exception) { /* Use the browser below. */ }
            }
            OpenBrowser(LauncherPaths.BuildLoginUrl(port));
        }

        public static bool IsAutoStartEnabled()
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(LauncherPaths.AutoStartRegistryPath, false))
                {
                    if (key == null)
                    {
                        return false;
                    }
                    string val = key.GetValue(LauncherPaths.AutoStartValueName) as string;
                    if (string.IsNullOrEmpty(val))
                    {
                        return false;
                    }
                    return val.IndexOf(Application.ExecutablePath, StringComparison.OrdinalIgnoreCase) >= 0;
                }
            }
            catch
            {
                return false;
            }
        }

        public static bool SetAutoStartEnabled(bool enabled, out string errorMsg)
        {
            errorMsg = string.Empty;
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(LauncherPaths.AutoStartRegistryPath, true))
                {
                    if (key == null)
                    {
                        errorMsg = "无法访问当前用户开机启动注册表项。";
                        return false;
                    }
                    if (enabled)
                    {
                        string cmd = "\"" + Application.ExecutablePath + "\" --minimized";
                        key.SetValue(LauncherPaths.AutoStartValueName, cmd, RegistryValueKind.String);
                    }
                    else
                    {
                        if (key.GetValue(LauncherPaths.AutoStartValueName) != null)
                        {
                            key.DeleteValue(LauncherPaths.AutoStartValueName, false);
                        }
                    }
                    return true;
                }
            }
            catch (Exception ex)
            {
                errorMsg = ex.Message;
                return false;
            }
        }

        public static string ExtractJsonStringField(string json, string fieldName)
        {
            if (string.IsNullOrEmpty(json))
            {
                return string.Empty;
            }
            Match m = Regex.Match(json, "\"" + Regex.Escape(fieldName) + "\"\\s*:\\s*\"((?:\\\\.|[^\"\\\\])*)\"");
            if (!m.Success)
            {
                return string.Empty;
            }
            return Regex.Unescape(m.Groups[1].Value);
        }

        public static long ExtractJsonLongField(string json, string fieldName)
        {
            if (string.IsNullOrEmpty(json))
            {
                return 0;
            }
            Match m = Regex.Match(json, "\"" + Regex.Escape(fieldName) + "\"\\s*:\\s*(\\d+)");
            long value;
            if (m.Success && long.TryParse(m.Groups[1].Value, out value))
            {
                return value;
            }
            return 0;
        }

        public static string FormatBytes(long bytes)
        {
            if (bytes >= 1024L * 1024L)
            {
                return string.Format("{0:0.00} MB", bytes / (1024.0 * 1024.0));
            }
            if (bytes >= 1024L)
            {
                return string.Format("{0:0.0} KB", bytes / 1024.0);
            }
            return bytes + " B";
        }

        public static string DetectLanBaseUrl(int port)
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
                        return "http://" + ip + ":" + port;
                    }
                }
            }
            catch
            {
                // 忽略网卡读取异常
            }
            return string.Empty;
        }

        public static string DetectLanLoginUrl()
        {
            return DetectLanLoginUrl(LauncherPaths.ActivePort);
        }

        public static string DetectLanLoginUrl(int port)
        {
            string baseUrl = DetectLanBaseUrl(port);
            return string.IsNullOrEmpty(baseUrl) ? string.Empty : baseUrl + "/login";
        }
    }

    internal sealed class MobileQrForm : Form
    {
        private readonly string _tempPngPath;
        private readonly PictureBox _qrBox;

        public MobileQrForm(string lanLoginUrl, string lanAppUrl, int port, string qrPngPath, Icon appIcon)
        {
            _tempPngPath = qrPngPath;
            Text = "手机扫码 / 局域网访问 WMS";
            Icon = appIcon;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterParent;
            ClientSize = new Size(392, 470);
            Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);
            BackColor = Color.White;

            Label title = new Label();
            title.Text = "手机浏览器扫码登录，或 App 填写服务器地址";
            title.Font = new Font("Microsoft YaHei UI", 10.5F, FontStyle.Bold);
            title.TextAlign = ContentAlignment.MiddleCenter;
            title.AutoSize = false;
            title.Bounds = new Rectangle(16, 16, 360, 24);
            Controls.Add(title);

            _qrBox = new PictureBox();
            _qrBox.SizeMode = PictureBoxSizeMode.Zoom;
            _qrBox.BorderStyle = BorderStyle.FixedSingle;
            _qrBox.Bounds = new Rectangle(81, 48, 230, 230);
            if (!string.IsNullOrEmpty(qrPngPath) && File.Exists(qrPngPath))
            {
                byte[] bytes = File.ReadAllBytes(qrPngPath);
                using (MemoryStream ms = new MemoryStream(bytes))
                {
                    _qrBox.Image = new Bitmap(ms);
                }
            }
            Controls.Add(_qrBox);

            Label h5Label = new Label();
            h5Label.Text = "H5 手机网页：" + lanLoginUrl;
            h5Label.Font = new Font("Microsoft YaHei UI", 9.0F, FontStyle.Bold);
            h5Label.ForeColor = Color.FromArgb(13, 110, 253);
            h5Label.TextAlign = ContentAlignment.MiddleCenter;
            h5Label.AutoSize = false;
            h5Label.Bounds = new Rectangle(16, 286, 360, 22);
            Controls.Add(h5Label);

            Label appLabel = new Label();
            appLabel.Text = "原生 App 地址（连接设置）：" + lanAppUrl;
            appLabel.Font = new Font("Microsoft YaHei UI", 9.0F, FontStyle.Bold);
            appLabel.ForeColor = Color.FromArgb(25, 135, 84);
            appLabel.TextAlign = ContentAlignment.MiddleCenter;
            appLabel.AutoSize = false;
            appLabel.Bounds = new Rectangle(16, 312, 360, 22);
            Controls.Add(appLabel);

            Label tip = new Label();
            tip.Text = "要求：手机与本电脑连接同一个 Wi-Fi / 局域网。\n若手机打不开，请在 Windows 防火墙允许 python.exe 放行 " + port + " 端口。\n（H5 局域网 HTTP 仅手工录入，摄像头扫码请使用原生 App）";
            tip.ForeColor = Color.FromArgb(108, 117, 125);
            tip.TextAlign = ContentAlignment.MiddleCenter;
            tip.AutoSize = false;
            tip.Bounds = new Rectangle(16, 340, 360, 60);
            Controls.Add(tip);

            Button copyH5Btn = new Button();
            copyH5Btn.Text = "复制H5链接";
            copyH5Btn.BackColor = Color.FromArgb(13, 110, 253);
            copyH5Btn.ForeColor = Color.White;
            copyH5Btn.FlatStyle = FlatStyle.Flat;
            copyH5Btn.FlatAppearance.BorderSize = 0;
            copyH5Btn.Bounds = new Rectangle(18, 414, 114, 34);
            copyH5Btn.Click += delegate
            {
                try
                {
                    Clipboard.SetText(lanLoginUrl);
                    MessageBox.Show("已复制 H5 访问地址：\n" + lanLoginUrl, "WMS仓库管理系统",
                        MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                catch
                {
                    MessageBox.Show("H5 访问地址：" + lanLoginUrl, "WMS仓库管理系统",
                        MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
            };
            Controls.Add(copyH5Btn);

            Button copyAppBtn = new Button();
            copyAppBtn.Text = "复制App地址";
            copyAppBtn.BackColor = Color.FromArgb(25, 135, 84);
            copyAppBtn.ForeColor = Color.White;
            copyAppBtn.FlatStyle = FlatStyle.Flat;
            copyAppBtn.FlatAppearance.BorderSize = 0;
            copyAppBtn.Bounds = new Rectangle(140, 414, 114, 34);
            copyAppBtn.Click += delegate
            {
                try
                {
                    Clipboard.SetText(lanAppUrl);
                    MessageBox.Show("已复制原生 App 服务器地址：\n" + lanAppUrl + "\n\n请在 App 登录页点「连接设置」填入。",
                        "WMS仓库管理系统", MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                catch
                {
                    MessageBox.Show("原生 App 服务器地址：" + lanAppUrl, "WMS仓库管理系统",
                        MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
            };
            Controls.Add(copyAppBtn);

            Button closeBtn = new Button();
            closeBtn.Text = "关闭";
            closeBtn.Bounds = new Rectangle(262, 414, 112, 34);
            closeBtn.DialogResult = DialogResult.OK;
            Controls.Add(closeBtn);

            AcceptButton = closeBtn;
            CancelButton = closeBtn;
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            base.OnFormClosed(e);
            if (_qrBox.Image != null)
            {
                _qrBox.Image.Dispose();
                _qrBox.Image = null;
            }
            if (!string.IsNullOrEmpty(_tempPngPath) && File.Exists(_tempPngPath))
            {
                try { File.Delete(_tempPngPath); } catch { }
            }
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

        public FirstRunSetupForm(Icon appIcon)
        {
            Text = "WMS仓库管理系统 - 首次使用初始化";
            Icon = appIcon;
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
        private readonly Icon _appIcon;
        private readonly bool _startMinimized;
        private readonly Label _statusDot;
        private readonly Label _statusText;
        private readonly ProgressBar _startupProgress;
        private readonly Label _localUrlValue;
        private readonly Label _lanUrlValue;
        private readonly Button _openBrowserBtn;
        private readonly Button _mobileQrBtn;
        private readonly Button _backupBtn;
        private readonly Button _openLogsBtn;
        private readonly CheckBox _autoStartCheck;
        private readonly Button _stopBtn;
        private readonly NotifyIcon _trayIcon;
        private readonly object _logLock = new object();
        private readonly Queue<string> _recentLogLines = new Queue<string>();

        private Process _serverProcess;
        private bool _externalRunning;
        private bool _stopping;
        private bool _allowClose;
        private bool _backupBusy;
        private bool _initializingAutoStart = true;
        private string _lanUrl = string.Empty;

        public LauncherMainForm(Icon appIcon, bool startMinimized)
        {
            _appIcon = appIcon;
            _startMinimized = startMinimized;

            Text = "WMS仓库管理系统";
            Icon = _appIcon;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(464, 360);
            Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);
            BackColor = Color.White;

            Panel header = new Panel();
            header.BackColor = Color.FromArgb(245, 248, 255);
            header.Bounds = new Rectangle(0, 0, 464, 68);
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
            _statusText.Text = "正在安全校验并启动服务（约需 5-15 秒，请稍候）...";
            _statusText.ForeColor = Color.FromArgb(64, 78, 92);
            _statusText.AutoSize = true;
            _statusText.Location = new Point(40, 41);
            header.Controls.Add(_statusText);

            _startupProgress = new ProgressBar();
            _startupProgress.Style = ProgressBarStyle.Marquee;
            _startupProgress.MarqueeAnimationSpeed = 28;
            _startupProgress.Bounds = new Rectangle(0, 64, 464, 4);
            _startupProgress.Visible = true;
            header.Controls.Add(_startupProgress);

            Label localLabel = new Label();
            localLabel.Text = "本机登录地址：";
            localLabel.ForeColor = Color.FromArgb(95, 107, 122);
            localLabel.AutoSize = true;
            localLabel.Location = new Point(24, 86);
            Controls.Add(localLabel);

            _localUrlValue = new Label();
            _localUrlValue.Text = LauncherPaths.LoginUrl;
            _localUrlValue.Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold);
            _localUrlValue.AutoSize = true;
            _localUrlValue.Location = new Point(132, 86);
            Controls.Add(_localUrlValue);

            Label lanLabel = new Label();
            lanLabel.Text = "手机/局域网：";
            lanLabel.ForeColor = Color.FromArgb(95, 107, 122);
            lanLabel.AutoSize = true;
            lanLabel.Location = new Point(24, 116);
            Controls.Add(lanLabel);

            _lanUrl = LauncherHelpers.DetectLanLoginUrl();
            _lanUrlValue = new Label();
            _lanUrlValue.Text = string.IsNullOrEmpty(_lanUrl) ? "未检测到局域网连接（仅本机可用）" : _lanUrl;
            _lanUrlValue.AutoSize = false;
            _lanUrlValue.Bounds = new Rectangle(132, 116, 308, 22);
            Controls.Add(_lanUrlValue);

            Label accountHint = new Label();
            accountHint.Text = "默认管理员账号：admin（密码为安装或首次启动时设置的密码）\n提示：使用期间请保持本程序运行，点右上角 × 可缩到右下角托盘。";
            accountHint.ForeColor = Color.FromArgb(108, 117, 125);
            accountHint.AutoSize = false;
            accountHint.Bounds = new Rectangle(24, 146, 416, 42);
            Controls.Add(accountHint);

            _openBrowserBtn = new Button();
            _openBrowserBtn.Text = "正在启动服务，请稍候...";
            _openBrowserBtn.BackColor = Color.FromArgb(13, 110, 253);
            _openBrowserBtn.ForeColor = Color.White;
            _openBrowserBtn.FlatStyle = FlatStyle.Flat;
            _openBrowserBtn.FlatAppearance.BorderSize = 0;
            _openBrowserBtn.Enabled = false;
            _openBrowserBtn.Bounds = new Rectangle(24, 200, 202, 38);
            _openBrowserBtn.Click += OnOpenBrowserClick;
            Controls.Add(_openBrowserBtn);

            _mobileQrBtn = new Button();
            _mobileQrBtn.Text = "手机扫码访问";
            _mobileQrBtn.Enabled = !string.IsNullOrEmpty(_lanUrl);
            _mobileQrBtn.Bounds = new Rectangle(238, 200, 202, 38);
            _mobileQrBtn.Click += OnShowMobileQrClick;
            Controls.Add(_mobileQrBtn);

            _backupBtn = new Button();
            _backupBtn.Text = "一键备份数据";
            _backupBtn.Bounds = new Rectangle(24, 250, 202, 36);
            _backupBtn.Click += OnBackupDatabaseClick;
            Controls.Add(_backupBtn);

            _openLogsBtn = new Button();
            _openLogsBtn.Text = "打开日志目录";
            _openLogsBtn.Bounds = new Rectangle(238, 250, 202, 36);
            _openLogsBtn.Click += OnOpenLogsClick;
            Controls.Add(_openLogsBtn);

            _autoStartCheck = new CheckBox();
            _autoStartCheck.Text = "开机自动启动（静默缩到托盘）";
            _autoStartCheck.AutoSize = true;
            _autoStartCheck.Checked = LauncherHelpers.IsAutoStartEnabled();
            _autoStartCheck.Location = new Point(24, 308);
            _autoStartCheck.CheckedChanged += OnAutoStartChanged;
            Controls.Add(_autoStartCheck);
            _initializingAutoStart = false;

            _stopBtn = new Button();
            _stopBtn.Text = "安全停止并退出";
            _stopBtn.ForeColor = Color.FromArgb(192, 57, 43);
            _stopBtn.Bounds = new Rectangle(286, 300, 154, 36);
            _stopBtn.Click += delegate { StopAndExit(); };
            Controls.Add(_stopBtn);

            ContextMenuStrip trayMenu = new ContextMenuStrip();
            trayMenu.Items.Add("显示控制面板", null, delegate { RestoreFromTray(); });
            trayMenu.Items.Add("打开制造业务", null, delegate { LauncherHelpers.OpenSystem(); });
            trayMenu.Items.Add("打开系统（浏览器）", null, delegate { LauncherHelpers.OpenBrowser(LauncherPaths.LoginUrl); });
            trayMenu.Items.Add("手机扫码访问", null, OnShowMobileQrClick);
            trayMenu.Items.Add("一键备份数据", null, OnBackupDatabaseClick);
            trayMenu.Items.Add(new ToolStripSeparator());
            trayMenu.Items.Add("安全停止并退出", null, delegate { StopAndExit(); });

            _trayIcon = new NotifyIcon();
            _trayIcon.Icon = _appIcon;
            _trayIcon.Text = "WMS仓库管理系统";
            _trayIcon.ContextMenuStrip = trayMenu;
            _trayIcon.Visible = true;
            _trayIcon.DoubleClick += delegate { RestoreFromTray(); };

            Shown += OnMainFormShown;
            FormClosing += OnMainFormClosing;
        }

        private void OnMainFormShown(object sender, EventArgs e)
        {
            if (_startMinimized)
            {
                Hide();
            }
            BeginStartServer();
        }

        private void OnOpenBrowserClick(object sender, EventArgs e)
        {
            _openBrowserBtn.Enabled = false;
            _openBrowserBtn.Text = "正在打开制造业务...";
            LauncherHelpers.OpenSystem();
            System.Windows.Forms.Timer restoreTimer = new System.Windows.Forms.Timer();
            restoreTimer.Interval = 2000;
            restoreTimer.Tick += delegate
            {
                restoreTimer.Stop();
                restoreTimer.Dispose();
                if (!IsDisposed && !_stopping)
                {
                    _openBrowserBtn.Text = "打开制造业务";
                    _openBrowserBtn.Enabled = true;
                }
            };
            restoreTimer.Start();
        }

        private void OnAutoStartChanged(object sender, EventArgs e)
        {
            if (_initializingAutoStart)
            {
                return;
            }
            bool target = _autoStartCheck.Checked;
            string err;
            if (!LauncherHelpers.SetAutoStartEnabled(target, out err))
            {
                _initializingAutoStart = true;
                _autoStartCheck.Checked = !target;
                _initializingAutoStart = false;
                MessageBox.Show("设置开机自动启动失败：" + err, "WMS仓库管理系统",
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private void OnShowMobileQrClick(object sender, EventArgs e)
        {
            int port = LauncherPaths.ActivePort;
            string url = LauncherHelpers.DetectLanLoginUrl(port);
            string appUrl = LauncherHelpers.DetectLanBaseUrl(port);
            if (string.IsNullOrEmpty(url))
            {
                url = _lanUrl;
                if (!string.IsNullOrEmpty(url) && url.EndsWith("/login", StringComparison.OrdinalIgnoreCase))
                {
                    appUrl = url.Substring(0, url.Length - "/login".Length);
                }
            }
            else
            {
                RefreshEndpointLabels(port);
            }
            if (string.IsNullOrEmpty(url))
            {
                MessageBox.Show("当前未检测到可用的局域网连接，请确认电脑已接入路由器或 Wi-Fi。",
                    "手机扫码访问", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }

            string pngPath = Path.Combine(Path.GetTempPath(), "wms_lan_qr_" + Guid.NewGuid().ToString("N") + ".png");
            try
            {
                if (File.Exists(LauncherPaths.HelpersPy))
                {
                    ProcessStartInfo psi = new ProcessStartInfo();
                    psi.FileName = LauncherPaths.PythonExe;
                    psi.Arguments = "\"" + LauncherPaths.HelpersPy + "\" qr --url \"" + url + "\" --out \"" + pngPath + "\"";
                    psi.WorkingDirectory = LauncherPaths.BaseDir;
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                    using (Process proc = Process.Start(psi))
                    {
                        proc.WaitForExit(10000);
                    }
                }
            }
            catch
            {
                // 生成失败则退回到复制链接弹窗
            }

            if (File.Exists(pngPath))
            {
                using (MobileQrForm qrForm = new MobileQrForm(url, appUrl, port, pngPath, _appIcon))
                {
                    qrForm.ShowDialog(this);
                }
            }
            else
            {
                try { Clipboard.SetText(url); } catch { }
                MessageBox.Show("已复制手机访问地址：\n" + url + "\n原生 App 服务器地址：\n" + appUrl + "\n\n手机连接同一 Wi-Fi 后使用。",
                    "手机访问地址", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
        }

        private void OnBackupDatabaseClick(object sender, EventArgs e)
        {
            if (_backupBusy)
            {
                return;
            }
            if (!File.Exists(LauncherPaths.HelpersPy))
            {
                MessageBox.Show("缺少备份助手脚本（tools\\launcher_helpers.py），请重新安装修复。",
                    "一键备份数据", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            _backupBusy = true;
            _backupBtn.Enabled = false;
            _backupBtn.Text = "正在备份数据...";

            Thread worker = new Thread(delegate()
            {
                string stdout = string.Empty;
                string stderr = string.Empty;
                int exitCode = -1;
                try
                {
                    ProcessStartInfo psi = new ProcessStartInfo();
                    psi.FileName = LauncherPaths.PythonExe;
                    psi.Arguments = "\"" + LauncherPaths.HelpersPy + "\" backup --root \"" + LauncherPaths.BaseDir + "\"";
                    psi.WorkingDirectory = LauncherPaths.BaseDir;
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.RedirectStandardOutput = true;
                    psi.RedirectStandardError = true;
                    psi.StandardOutputEncoding = Encoding.UTF8;
                    psi.StandardErrorEncoding = Encoding.UTF8;
                    psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                    psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                    using (Process proc = Process.Start(psi))
                    {
                        stdout = proc.StandardOutput.ReadToEnd();
                        stderr = proc.StandardError.ReadToEnd();
                        proc.WaitForExit(30000);
                        exitCode = proc.ExitCode;
                    }
                }
                catch (Exception ex)
                {
                    stderr = ex.Message;
                }

                BeginInvoke(new Action(delegate()
                {
                    _backupBusy = false;
                    _backupBtn.Enabled = true;
                    _backupBtn.Text = "一键备份数据";
                    string backupPath = LauncherHelpers.ExtractJsonStringField(stdout, "path");
                    long size = LauncherHelpers.ExtractJsonLongField(stdout, "size");
                    if (exitCode == 0 && !string.IsNullOrEmpty(backupPath) && File.Exists(backupPath))
                    {
                        DialogResult openDir = MessageBox.Show(
                            "数据库在线热备份成功！\n\n文件位置：" + backupPath +
                            "\n文件大小：" + LauncherHelpers.FormatBytes(size) +
                            "\n\n是否立即打开所在文件夹（方便拷贝到 U 盘或网盘）？",
                            "一键备份成功",
                            MessageBoxButtons.YesNo,
                            MessageBoxIcon.Information);
                        if (openDir == DialogResult.Yes)
                        {
                            try
                            {
                                Process.Start(new ProcessStartInfo("explorer.exe", "/select,\"" + backupPath + "\"") { UseShellExecute = true });
                            }
                            catch { }
                        }
                    }
                    else
                    {
                        string errMsg = LauncherHelpers.ExtractJsonStringField(stdout, "error");
                        if (string.IsNullOrEmpty(errMsg))
                        {
                            errMsg = !string.IsNullOrWhiteSpace(stderr) ? stderr.Trim() : "备份进程异常退出（代码 " + exitCode + "）";
                        }
                        MessageBox.Show("备份失败：" + errMsg, "一键备份数据",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                }));
            });
            worker.IsBackground = true;
            worker.Start();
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

        private void RefreshEndpointLabels(int port)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action(delegate() { RefreshEndpointLabels(port); }));
                return;
            }
            _localUrlValue.Text = LauncherPaths.BuildLoginUrl(port);
            _lanUrl = LauncherHelpers.DetectLanLoginUrl(port);
            _lanUrlValue.Text = string.IsNullOrEmpty(_lanUrl)
                ? "未检测到局域网连接（仅本机可用）"
                : _lanUrl;
            _mobileQrBtn.Enabled = !string.IsNullOrEmpty(_lanUrl);
        }

        private void UpdateStatus(Color dotColor, string text, bool ready)
        {
            UpdateStatus(dotColor, text, ready, false);
        }

        private void UpdateStatus(Color dotColor, string text, bool ready, bool starting)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action(delegate() { UpdateStatus(dotColor, text, ready, starting); }));
                return;
            }
            _statusDot.ForeColor = dotColor;
            _statusText.Text = text;
            _startupProgress.Visible = starting;
            _openBrowserBtn.Enabled = ready;
            _openBrowserBtn.Text = starting ? "正在启动服务，请稍候..." : "打开制造业务";
            _trayIcon.Text = ready ? "WMS仓库管理系统（运行中）" : (starting ? "WMS仓库管理系统（启动中）" : "WMS仓库管理系统");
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
            List<int> candidates = new List<int>();
            bool explicitEnvPort = LauncherPaths.HasExplicitEnvPort();
            if (explicitEnvPort)
            {
                candidates.Add(LauncherPaths.ActivePort);
            }
            else
            {
                int preferred = LauncherPaths.ActivePort;
                candidates.Add(preferred);
                if (preferred != LauncherPaths.DefaultPort)
                {
                    candidates.Add(LauncherPaths.DefaultPort);
                }
                if (preferred != LauncherPaths.FallbackPort)
                {
                    candidates.Add(LauncherPaths.FallbackPort);
                }
            }

            int selectedPort = 0;
            bool fallbackUsed = false;
            foreach (int candidate in candidates)
            {
                EndpointProbeState state = LauncherHelpers.ProbeLoginEndpoint(candidate, 1500);
                if (state == EndpointProbeState.WmsReady)
                {
                    LauncherPaths.SetActivePort(candidate, !explicitEnvPort);
                    RefreshEndpointLabels(candidate);
                    _externalRunning = true;
                    UpdateStatus(Color.FromArgb(25, 135, 84), "运行中（已连接到现有 " + candidate + " WMS 服务）", true);
                    if (!_startMinimized)
                    {
                        LauncherHelpers.OpenSystem();
                    }
                    return;
                }
                if (state == EndpointProbeState.OccupiedByOther)
                {
                    continue;
                }
                if (state == EndpointProbeState.NotListening)
                {
                    selectedPort = candidate;
                    fallbackUsed = !explicitEnvPort && candidate != LauncherPaths.DefaultPort;
                    break;
                }
            }

            if (selectedPort == 0)
            {
                string portText = explicitEnvPort ? LauncherPaths.ActivePort.ToString() : "8080 与 8081";
                UpdateStatus(Color.FromArgb(192, 57, 43), portText + " 端口被其他软件占用", false);
                ShowStartupFailure(
                    "检测到本机 " + portText + " 端口已被其他非 WMS 软件占用，WMS 无法启动。\n\n" +
                    "解决方法：请先关闭占用该端口的其他程序（如本地 Web 服务、代理软件等），然后重新双击桌面「WMS仓库管理系统」图标。");
                return;
            }

            LauncherPaths.SetActivePort(selectedPort, !explicitEnvPort);
            RefreshEndpointLabels(selectedPort);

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
                psi.EnvironmentVariables["WMS_PORT"] = selectedPort.ToString();
                if (string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("WMS_HOST")))
                {
                    psi.EnvironmentVariables["WMS_HOST"] = "0.0.0.0";
                }
                if (string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("WMS_ANDROID_APK_URL")))
                {
                    psi.EnvironmentVariables["WMS_ANDROID_APK_URL"] = "https://gd2026.top/mobile/app";
                }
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

                DateTime startedAt = DateTime.UtcNow;
                DateTime deadline = startedAt.AddSeconds(60);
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
                    int elapsedSec = Math.Max(1, (int)(DateTime.UtcNow - startedAt).TotalSeconds);
                    string prefix = fallbackUsed ? "8080 被占用，已改用 " + selectedPort + " 端口：" : string.Empty;
                    string progressMsg = elapsedSec < 5
                        ? prefix + "正在安全校验并启动服务（已用 " + elapsedSec + " 秒，约需 5-15 秒）..."
                        : prefix + "正在加载数据库与服务引擎（已用 " + elapsedSec + " 秒，就绪后自动打开）...";
                    UpdateStatus(Color.FromArgb(13, 110, 253), progressMsg, false, true);
                    if (LauncherHelpers.ProbeLoginEndpoint(selectedPort, 1200) == EndpointProbeState.WmsReady)
                    {
                        string readyText = fallbackUsed
                            ? "运行中（8080 被占用，已改用 " + selectedPort + " 端口）"
                            : "运行中（端口 " + selectedPort + " 已就绪，支持局域网访问）";
                        UpdateStatus(Color.FromArgb(25, 135, 84), readyText, true);
                        if (_startMinimized)
                        {
                            BeginInvoke(new Action(delegate()
                            {
                                _trayIcon.ShowBalloonTip(2500, "WMS 已随开机启动", "端口 " + selectedPort + " 已就绪，双击托盘图标可打开管理面板。", ToolTipIcon.Info);
                            }));
                        }
                        else
                        {
                            LauncherHelpers.OpenSystem();
                        }
                        return;
                    }
                    Thread.Sleep(500);
                }

                UpdateStatus(Color.FromArgb(192, 57, 43), "启动超时，请查看日志", false);
                ShowStartupFailure("等待 WMS 服务就绪超时（60 秒）。请检查 " + selectedPort + " 端口是否被其他软件占用。\n\n最近日志：\n" + GetRecentLogTail());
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
            if (!Visible)
            {
                RestoreFromTray();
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
                        int activePort = LauncherPaths.ActivePort;
                        ProcessStartInfo stopPsi = new ProcessStartInfo();
                        stopPsi.FileName = LauncherPaths.PythonExe;
                        stopPsi.Arguments = "\"" + LauncherPaths.ServiceControlPy + "\" stop --port " + activePort;
                        stopPsi.WorkingDirectory = LauncherPaths.AppDir;
                        stopPsi.UseShellExecute = false;
                        stopPsi.CreateNoWindow = true;
                        stopPsi.EnvironmentVariables["PYTHONUTF8"] = "1";
                        stopPsi.EnvironmentVariables["WMS_PORT"] = activePort.ToString();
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
        public static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            bool startMinimized = false;
            if (args != null)
            {
                foreach (string arg in args)
                {
                    if (string.Equals(arg, "--minimized", StringComparison.OrdinalIgnoreCase))
                    {
                        startMinimized = true;
                    }
                }
            }

            if (!File.Exists(LauncherPaths.PythonExe) || !File.Exists(LauncherPaths.RunServerPy))
            {
                MessageBox.Show(
                    "程序文件不完整（缺少内置 Python 运行环境或 app\\run_server.py）。\n请重新运行 WMS 安装包修复安装。",
                    "WMS仓库管理系统",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return;
            }

            Icon appIcon = LauncherHelpers.LoadAppIcon();
            bool createdNew;
            using (Mutex instanceMutex = new Mutex(true, LauncherPaths.BuildMutexName(), out createdNew))
            {
                if (!createdNew)
                {
                    int[] checkPorts = LauncherPaths.ActivePort == LauncherPaths.FallbackPort
                        ? new int[] { LauncherPaths.FallbackPort, LauncherPaths.DefaultPort }
                        : new int[] { LauncherPaths.ActivePort, LauncherPaths.FallbackPort };
                    bool opened = false;
                    foreach (int p in checkPorts)
                    {
                        if (LauncherHelpers.ProbeLoginEndpoint(p, 1500) == EndpointProbeState.WmsReady)
                        {
                            LauncherPaths.SetActivePort(p, false);
                            LauncherHelpers.OpenSystem();
                            opened = true;
                            break;
                        }
                    }
                    if (!opened)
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
                    using (FirstRunSetupForm setup = new FirstRunSetupForm(appIcon))
                    {
                        if (setup.ShowDialog() != DialogResult.OK)
                        {
                            return;
                        }
                    }
                }

                Application.Run(new LauncherMainForm(appIcon, startMinimized));
            }
        }
    }
}
