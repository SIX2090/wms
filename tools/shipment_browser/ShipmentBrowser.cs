using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

// Separate browser profiles for WMS and each carrier. No local HTTP listener.
internal sealed partial class ShipmentBrowser : Form
{
    internal const string Hll = "https://www.hllep.com/";
    private EdgeOrderPicker edge;
    private readonly string origin;
    private readonly string storage;
    private bool busy;
    private string activeScope;
    private WebView2 hllSession;
    private string hllCompany;
    private readonly Dictionary<string, Form> portals = new Dictionary<string, Form>();

    [STAThread]
    private static void Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        if (args.Length > 0)
        {
            int port;
            if (args.Length != 2 || args[0] != "--wms-port" || !Regex.IsMatch(args[1], "^[0-9]{1,5}$") ||
                !Int32.TryParse(args[1], out port) || port < 1 || port > 65535) return;
            Application.Run(new ShipmentBrowser("http://127.0.0.1:" + port) { Text = "制造业务管理系统" });
            return;
        }
        using (var start = new Form { Text = "WMS 发货工作台", StartPosition = FormStartPosition.CenterScreen,
            ClientSize = new Size(480, 126), MaximizeBox = false, FormBorderStyle = FormBorderStyle.FixedDialog })
        {
            var server = new TextBox { Left = 18, Top = 42, Width = 440, Text = "http://127.0.0.1:8080" };
            var open = new Button { Left = 355, Top = 78, Width = 105, Height = 32, Text = "打开 WMS" };
            start.Controls.AddRange(new Control[] { server, open, new Label { Left = 18, Top = 15, AutoSize = true,
                Text = "请输入公司 WMS 的 HTTPS 地址，或使用本机服务地址" } });
            start.AcceptButton = open;
            open.Click += (s, e) => {
                Uri uri;
                if (!Uri.TryCreate(server.Text.Trim(), UriKind.Absolute, out uri) || uri.UserInfo != "" ||
                    !(uri.Scheme == "https" || (uri.IsLoopback && uri.Scheme == "http")))
                {
                    MessageBox.Show(start, "请核对 WMS 地址。非本机地址须使用 HTTPS。");
                    return;
                }
                start.Tag = uri.GetLeftPart(UriPartial.Authority);
                start.DialogResult = DialogResult.OK;
            };
            if (start.ShowDialog() == DialogResult.OK)
                Application.Run(new ShipmentBrowser((string)start.Tag));
        }
    }

    internal ShipmentBrowser(string address)
    {
        origin = address;
        Text = "WMS 发货工作台   " + origin;
        WindowState = FormWindowState.Maximized;
        using (var hash = SHA256.Create())
            storage = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "WmsShipmentBrowser", BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(origin))).Replace("-", ""));
        FormClosed += (s, e) => ClosePortals();
        Shown += async (s, e) => {
            try
            {
                var core = await CreateView(this, "wms");
                core.ProcessFailed += (sender, ev) => {
                    if (ev.ProcessFailedKind != CoreWebView2ProcessFailedKind.BrowserProcessExited &&
                        ev.ProcessFailedKind != CoreWebView2ProcessFailedKind.RenderProcessExited) return;
                    if (hllCheck != null) CancelHllCheck(hllCheck.Sender);
                    if (!IsDisposed) BeginInvoke(new Action(() => MessageBox.Show(this,
                        "工作台页面异常退出，请重新打开工作台。若正在同步，请先核对官网导出记录，勿重复提交。")));
                };
                core.NavigationStarting += (sender, ev) => {
                    ev.Cancel = !SameServer(ev.Uri);
                    if (!ev.Cancel) CancelHllCheck(core);
                };
                core.NewWindowRequested += (sender, ev) => {
                    ev.Handled = true;
                    if (SameServer(ev.Uri)) core.Navigate(ev.Uri);
                };
                core.WebMessageReceived += (sender, msg) => Receive(core, msg, core.PostWebMessageAsJson);
                core.FrameCreated += (sender, ev) => {
                    var frame = ev.Frame;
                    frame.NavigationStarting += (f, e2) => CancelHllCheck(frame);
                    frame.Destroyed += (f, e2) => CancelHllCheck(frame);
                    frame.WebMessageReceived += (f, msg) => Receive(frame, msg, frame.PostWebMessageAsJson);
                };
                await core.AddScriptToExecuteOnDocumentCreatedAsync("window.wmsShipmentBrowser = true; window.wmsHllSync = true; window.wmsHllSyncVersion = 2; window.wmsHllCheck = true; window.wmsHllConfirmExport = true; window.wmsHllQuery = true; window.wmsHllBrowse = true;");
                core.Navigate(origin + "/login");
            }
            catch (Exception)
            {
                MessageBox.Show(this, "无法打开 WMS，请核对网址并确认已安装 Microsoft Edge WebView2 运行时。");
                Close();
            }
        };
    }

    private bool SameServer(string url)
    {
        Uri uri;
        return Uri.TryCreate(url, UriKind.Absolute, out uri) && uri.GetLeftPart(UriPartial.Authority) == origin;
    }

    private async Task<CoreWebView2> CreateView(Form window, string profile)
    {
        var view = new WebView2 { Dock = DockStyle.Fill };
        window.Controls.Add(view);
        view.BringToFront();
        var env = hllSession != null && profile == "hll-" + activeScope
            ? hllSession.CoreWebView2.Environment
            : await CoreWebView2Environment.CreateAsync(null, Path.Combine(storage, profile));
        await view.EnsureCoreWebView2Async(env);
        var core = view.CoreWebView2;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.Settings.IsGeneralAutofillEnabled = false;
        core.Settings.AreHostObjectsAllowed = false;
        return core;
    }

    // Keep the browser session alive between modal dialogs. This view stays
    // blank: no portal page, credentials, background queries or keepalive pings.
    private async Task KeepHllSession(CoreWebView2Environment env, string company, System.Threading.CancellationToken token)
    {
        if (hllSession != null) return;
        var blank = new WebView2 { Visible = false, TabStop = false };
        try
        {
            Controls.Add(blank);
            await blank.EnsureCoreWebView2Async(env);
            token.ThrowIfCancellationRequested();
            blank.CoreWebView2.Settings.IsWebMessageEnabled = false;
            blank.CoreWebView2.ProcessFailed += (sender, ev) => {
                if (ReferenceEquals(hllSession, blank)) ReleaseHllSession();
            };
            hllCompany = company;
            hllSession = blank;
        }
        finally
        {
            if (!ReferenceEquals(hllSession, blank)) blank.Dispose();
        }
    }

    private void ReleaseHllSession()
    {
        var previous = hllSession;
        hllSession = null;
        hllCompany = null;
        if (previous != null) previous.Dispose();
    }

    internal static bool Portal(string url)
    {
        Uri uri;
        if (!Uri.TryCreate(url, UriKind.Absolute, out uri) || uri.Scheme != "https" ||
            !uri.IsDefaultPort || uri.UserInfo != "") return false;
        string[] domains = { "hllep.com", "huolala.cn" };
        return Array.Exists(domains, d => uri.IdnHost == d || uri.IdnHost.EndsWith("." + d, StringComparison.Ordinal));
    }

    // The portal may start its login page before the order page reports
    // ConnectionAborted. A URL alone cannot distinguish a reload either.
    private sealed class PortalNavigation
    {
        public ulong Id { get; private set; }
        public bool Ready { get; private set; }
        public bool Failed { get; private set; }
        public bool Cancelled { get; private set; }

        public void Start(ulong id)
        {
            Id = id;
            Ready = Failed = Cancelled = false;
        }

        public bool Complete(ulong id, bool success, bool cancelled)
        {
            if (id != Id) return false;
            Ready = success;
            Failed = !success && !cancelled;
            Cancelled = !success && cancelled;
            return true;
        }

        public bool IsCurrent(ulong id)
        {
            return Ready && id == Id;
        }
    }

    // Keep the payload in this process until the initiating WMS page has
    // rechecked its session. Neither a sibling frame nor a new document can answer.
    private sealed class HllCheck
    {
        internal object Sender;
        internal string Source, Request;
        internal Stopwatch Clock;
        internal TaskCompletionSource<bool> Answer;
        internal bool Cancelled;
        internal Action Interrupt;
    }

    private HllCheck hllCheck;

    private void CancelHllCheck(object sender)
    {
        var check = hllCheck;
        if (check == null || !ReferenceEquals(check.Sender, sender)) return;
        check.Cancelled = true;
        if (check.Answer != null) check.Answer.TrySetResult(false);
        if (check.Interrupt != null) check.Interrupt();
    }

    private async Task<string> CheckHllReply(string request, Action<string> reply, bool preflight = false)
    {
        var check = hllCheck;
        if (check == null || check.Cancelled || check.Answer != null) return "account_changed";
        // Creation and download each need a fresh response. Neither authorizes
        // transfer to WMS, which keeps the original request-based protocol.
        string challenge = request;
        if (preflight)
            do { challenge = Guid.NewGuid().ToString("N"); } while (challenge == request || challenge == check.Request);
        check.Request = challenge;
        check.Answer = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        check.Clock = Stopwatch.StartNew();
        try
        {
            var serializer = new JavaScriptSerializer();
            if (preflight) reply(serializer.Serialize(new {request, check=true, carrier="hll", challenge=check.Request}));
            else reply(serializer.Serialize(new {request, check=true, carrier="hll"}));
            var first = await Task.WhenAny(check.Answer.Task, Task.Delay(15000));
            if (check.Cancelled) return "account_changed";
            if (first != check.Answer.Task || check.Clock.ElapsedMilliseconds >= 15000) return "network";
            return check.Answer.Task.Result ? null : "account_changed";
        }
        finally { check.Answer = null; }
    }

    private static string HllCheckMessage(string code)
    {
        return code == "network" ? "权限复查超时，未回传数据。请先核对官方记录，勿重复导出。" :
            "账号、企业或权限已变化，未回传数据。请重新打开页面，先核对官方记录。";
    }

    private void Receive(object sender, CoreWebView2WebMessageReceivedEventArgs msg, Action<string> reply)
    {
        if (!SameServer(msg.Source)) return;
        if (busy)
        {
            var check = hllCheck;
            if (check == null || check.Answer == null || check.Cancelled) return;
            var response = Regex.Match(msg.WebMessageAsJson, "^\"hll-check:([a-f0-9]{32}):(0|1)\"$");
            if (response.Success && ReferenceEquals(check.Sender, sender) &&
                check.Source == msg.Source && check.Request == response.Groups[1].Value &&
                check.Clock.ElapsedMilliseconds < 15000)
                check.Answer.TrySetResult(response.Groups[2].Value == "1");
            return;
        }
        if (new Uri(msg.Source).AbsolutePath == "/sales/shipments/hll")
        {
            HllRequest(sender, msg.Source, msg.WebMessageAsJson, reply);
            return;
        }
        if (!Regex.IsMatch(new Uri(msg.Source).AbsolutePath, @"^/sales/shipments/(new|[0-9]+)$")) return;
        var request = Regex.Match(msg.WebMessageAsJson,
            "^\"shipment:(hll|kye):([a-f0-9]{64}):([a-f0-9]{32}):(0|1)(:check)?\"$");
        if (!request.Success || (request.Groups[5].Success && request.Groups[1].Value != "hll")) return;
        if (request.Groups[5].Success) hllCheck = new HllCheck {Sender=sender, Source=msg.Source};
        busy = true;
        // Leave the WebView2 callback before showing a modal window.
        BeginInvoke(new Action(async () => {
            try
            {
                string carrier = request.Groups[1].Value;
                var result = PickOrder(carrier, request.Groups[2].Value);
                if (result != null && request.Groups[4].Value == "0") result.Remove("freight");
                if (result != null && carrier == "hll" && request.Groups[5].Success)
                {
                    var code = await CheckHllReply(request.Groups[3].Value, reply);
                    if (code != null)
                    {
                        reply(new JavaScriptSerializer().Serialize(new {
                            request = request.Groups[3].Value, carrier, order = (object)null,
                            code, message=HllCheckMessage(code), done=true
                        }));
                        return;
                    }
                }
                reply(new JavaScriptSerializer().Serialize(new {
                    request = request.Groups[3].Value, carrier = carrier, order = result
                }));
            }
            catch (Exception)
            {
                MessageBox.Show(this, "选单窗口已失效，请回到原发货单重新选择。");
            }
            finally { hllCheck = null; busy = false; }
        }));
    }

    private Dictionary<string, string> PickOrder(string carrier, string scope)
    {
        if (activeScope != scope)
        {
            ClosePortals();
            activeScope = scope;
        }
        if (carrier == "kye")
        {
            if (edge == null || edge.IsDisposed)
                edge = new EdgeOrderPicker(Path.Combine(storage, "edge-kye-" + scope));
            return edge.SelectOrder(this);
        }

        Form dialog;
        if (!portals.TryGetValue(carrier, out dialog) || dialog.IsDisposed)
        {
            dialog = new Form { Text = "货拉拉企业版",
                WindowState = FormWindowState.Maximized, StartPosition = FormStartPosition.CenterParent };
            portals[carrier] = dialog;
            var bar = new FlowLayoutPanel { Dock = DockStyle.Top, AutoSize = true, Padding = new Padding(6) };
            var back = new Button { Text = "返回", AutoSize = true };
            var reload = new Button { Text = "刷新", AutoSize = true };
            var pick = new Button { Text = "选取当前订单", AutoSize = true, Enabled = false,
                BackColor = Color.RoyalBlue, ForeColor = Color.White, FlatStyle = FlatStyle.Flat };
            var cancel = new Button { Text = "取消", AutoSize = true };
            var tip = new Label { Text = "登录后打开一张订单详情，或用鼠标选中订单行的文字，再点「选取当前订单」。",
                AutoSize = true, Margin = new Padding(8, 8, 0, 0) };
            bar.Controls.AddRange(new Control[] { back, reload, pick, cancel, tip });
            dialog.Controls.Add(bar);
            cancel.Click += (s, e) => dialog.DialogResult = DialogResult.Cancel;
            dialog.Shown += async (s, e) => {
                try
                {
                    if (dialog.Controls.Count > 1) return;
                    var core = await CreateView(dialog, carrier + "-" + scope);
                    if (dialog.IsDisposed) return;
                    core.Settings.IsWebMessageEnabled = false;
                    var navigation = new PortalNavigation();
                    core.NavigationStarting += (sender, ev) => {
                        if (!Portal(ev.Uri))
                        {
                            ev.Cancel = true;
                            tip.Text = "已阻止非本平台链接。请在平台订单页操作。";
                            return;
                        }
                        navigation.Start(ev.NavigationId);
                        pick.Enabled = false;
                        dialog.Text = "货拉拉企业版    " + new Uri(ev.Uri).IdnHost;
                    };
                    core.NewWindowRequested += (sender, ev) => {
                        ev.Handled = true;
                        if (Portal(ev.Uri)) core.Navigate(ev.Uri);
                        else tip.Text = "仅支持在本平台内打开订单。";
                    };
                    core.NavigationCompleted += (sender, ev) => {
                        if (!navigation.Complete(ev.NavigationId, ev.IsSuccess,
                            ev.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled)) return;
                        pick.Enabled = navigation.Ready && Portal(core.Source);
                        tip.Text = ev.IsSuccess ? "打开订单详情，或选中一张订单行的文字，再点「选取当前订单」。"
                            : navigation.Cancelled ? "页面加载已取消，请刷新或返回。" : "页面未能加载，请检查网络后刷新。";
                    };
                    back.Click += (sender, ev) => { if (core.CanGoBack) core.GoBack(); };
                    reload.Click += (sender, ev) => core.Reload();
                    pick.Click += async (sender, ev) => {
                        if (!navigation.Ready) return;
                        ulong pageId = navigation.Id;
                        pick.Enabled = false;
                        try
                        {
                            string source = core.Source;
                            if (!Portal(source)) return;
                            string script;
                            using (var input = Assembly.GetExecutingAssembly().GetManifestResourceStream("read-order.js"))
                            using (var reader = new StreamReader(input)) script = reader.ReadToEnd();
                            var json = await core.ExecuteScriptAsync(script);
                            if (dialog.IsDisposed || !navigation.IsCurrent(pageId) || source != core.Source) return;
                            var order = new JavaScriptSerializer().Deserialize<Dictionary<string, string>>(json);
                            if (order == null || !order.ContainsKey("waybill"))
                            {
                                tip.Text = "未识别到唯一单号。请打开详情或只选中一张订单（含单号和字段名）。";
                                return;
                            }
                            dialog.Tag = order;
                            dialog.DialogResult = DialogResult.OK;
                        }
                        catch (Exception)
                        {
                            if (!dialog.IsDisposed && navigation.IsCurrent(pageId))
                                tip.Text = "订单读取失败，可重新选择，或取消后手工登记。";
                        }
                        finally
                        {
                            if (!dialog.IsDisposed && navigation.IsCurrent(pageId))
                                pick.Enabled = Portal(core.Source);
                        }
                    };
                    core.Navigate(Hll);
                }
                catch (Exception)
                {
                    if (dialog.IsDisposed) return;
                    portals.Remove(carrier);
                    tip.Text = "平台窗口打开失败，请关闭后重试，或手工登记。";
                }
            };
        }
        // Keep the live view (including session-only login) for the next order in this client.
        dialog.Tag = null;
        dialog.DialogResult = DialogResult.None;
        var result = dialog.ShowDialog(this);
        if (!portals.ContainsKey(carrier)) dialog.Dispose();
        return result == DialogResult.OK ? (Dictionary<string, string>)dialog.Tag : null;
    }

    private void ClosePortals()
    {
        ReleaseHllSession();
        if (edge != null) edge.Dispose();
        edge = null;
        foreach (var portal in portals.Values) portal.Dispose();
        portals.Clear();
    }
}
