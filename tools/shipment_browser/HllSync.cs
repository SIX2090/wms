using System;
using System.Collections.Generic;
using System.Globalization;
using System.Drawing;
using System.IO;
using System.Net.Http;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

internal sealed partial class ShipmentBrowser
{
    private const string OrderPage = "https://bfe-epc-web-v.huolala.cn/#/order-center/order-list";

    private static bool ExportFile(string value)
    {
        Uri uri;
        return Uri.TryCreate(value, UriKind.Absolute, out uri) && uri.Scheme == "https" &&
            uri.IdnHost == "oimg.huolala.cn" && uri.IsDefaultPort && uri.UserInfo == "" &&
            Regex.IsMatch(uri.AbsolutePath, @"^/excel/[0-9]{8}/[a-zA-Z0-9_-]+\.xlsx$");
    }

    // Read only the official file opened by the selected Download button. No browser
    // cookies or credentials, no redirects, no shared download directory.
    private static async Task<string> ReadExport(string url, CancellationToken token)
    {
        if (!ExportFile(url)) throw new InvalidDataException();
        using (var client = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false }))
        {
            client.Timeout = TimeSpan.FromSeconds(40);
            client.MaxResponseContentBufferSize = 8 * 1024 * 1024;
            using (var response = await client.GetAsync(url, token))
            {
                response.EnsureSuccessStatusCode();
                var bytes = await response.Content.ReadAsByteArrayAsync();
                if (bytes.Length < 4 || bytes[0] != 'P' || bytes[1] != 'K' || bytes[2] != 3 || bytes[3] != 4 ||
                    (response.Content.Headers.ContentLength.HasValue &&
                     response.Content.Headers.ContentLength.Value != bytes.Length)) throw new InvalidDataException();
                return Convert.ToBase64String(bytes);
            }
        }
    }

    private void HllRequest(object sender, string source, string json, Action<string> reply)
    {
        var match = Regex.Match(json, "^\"hll:(login|logout|sync|query|browse):([a-f0-9]{64}):([a-f0-9]{32}):([0-9]{1,32}):([0-9-]{0,10}):([0-9-]{0,10})\"$");
        if (!match.Success) return;
        busy = true;
        hllCheck = new HllCheck {Sender=sender, Source=source};
        BeginInvoke(new Action(async () => {
            try { await ShowHll(match, reply); }
            catch (Exception)
            {
                bool sync = match.Groups[1].Value == "sync";
                string message = sync ? "工作台连接中断，请先核对官方导出记录，勿重复提交。" : "工作台连接中断，请重新核对登录状态。";
                try
                {
                    reply(new JavaScriptSerializer().Serialize(new {request=match.Groups[3].Value,
                        state="无法确认登录状态", message, code=sync ? "export_unknown" : "workbench_error", done=true}));
                }
                catch (Exception) { MessageBox.Show(this, message); }
            }
            finally { hllCheck = null; busy = false; }
        }));
    }

    // Only these three text fields may cross from the portal to the initiating WMS view.
    private static string[][] ValidateQueryRows(string raw, string start, string end, bool companyVerified)
    {
        if (String.IsNullOrEmpty(raw) || raw.Length > 2000000) throw new InvalidDataException();
        var rows = new JavaScriptSerializer().DeserializeObject(raw) as object[];
        if (rows == null || rows.Length > 10000 || (rows.Length == 0 && !companyVerified))
            throw new InvalidDataException();
        var result = new string[rows.Length][];
        var ids = new HashSet<string>(StringComparer.Ordinal);
        string[] formats = {"yyyy-MM-dd", "yyyy-MM-dd HH:mm", "yyyy-MM-dd HH:mm:ss"};
        string[] statuses = {"", "运输中", "待确认回单", "已完成", "已取消", "待接单", "已接单"};
        for (int i = 0; i < rows.Length; i++)
        {
            var row = rows[i] as object[];
            if (row == null || row.Length != 3) throw new InvalidDataException();
            string id = row[0] as string, time = row[1] as string, status = row[2] as string;
            DateTime when;
            if (id == null || !Regex.IsMatch(id, @"\A[0-9]{19}\z") || !ids.Add(id) ||
                !DateTime.TryParseExact(time, formats, CultureInfo.InvariantCulture, DateTimeStyles.None, out when) ||
                String.CompareOrdinal(time.Substring(0, 10), start) < 0 ||
                String.CompareOrdinal(time.Substring(0, 10), end) > 0 || Array.IndexOf(statuses, status) < 0)
                throw new InvalidDataException();
            result[i] = new[] {id, time, status};
        }
        return result;
    }

    private static string HllQueryFailure(string step)
    {
        switch (step)
        {
            case "filters": return "无法确认同城货运的发货单筛选条件。";
            case "dates": return "官网用车日期未能设置或回显不一致。";
            case "refresh": return "未能确认订单列表已刷新，或官网提示查询异常。";
            case "total": return "官网订单总数缺失、变化或与完整单号数量不一致。";
            case "page": return "未能确认官网页码或下一页订单。";
            case "rows": return "无法完整读取订单号、用车时间或列表栏目。";
            case "company": return "订单所属企业与当前配置不一致。";
            case "empty": return "无法同时核实企业和空列表，不能判断为零单。";
            case "verify": return "返回前列表或日期已变化，无法核实完整清单。";
            default: return "未能核对官网订单，未取得可靠的清单。";
        }
    }

    // Keep the modal open on a failed lookup. Do not leave an unverified
    // portal interactive or run any more actions while the operator reads it.
    private static bool PresentHllFailure(Form dialog, string mode, string code, string message, bool verifiedPage)
    {
        if ((mode != "query" && mode != "login") || code == "success") return false;
        foreach (Control control in dialog.Controls)
        {
            if (verifiedPage && mode == "query" && code == "query_failed" && control.Dock == DockStyle.Fill)
                control.Enabled = false;
            else control.Visible = false;
        }
        var panel = new FlowLayoutPanel { Dock = DockStyle.Top, AutoSize = true, Padding = new Padding(12),
            FlowDirection = FlowDirection.TopDown, AutoScroll = true, WrapContents = false };
        string title = mode == "query" ? "官网历史订单查询未完成" : "登录核验未完成";
        dialog.Text = title;
        panel.Controls.Add(new Label { Text = title, AutoSize = true, ForeColor = Color.DarkRed });
        panel.Controls.Add(new Label { Text = message, MaximumSize = new Size(680, 0), AutoSize = true });
        panel.Controls.Add(new Label { AutoSize = true, MaximumSize = new Size(680, 0),
            Text = "工作台未退出登录，也未清除登录资料。当前登录是否有效以官网为准。" +
                (mode == "query" ? "\r\n未导出或导入订单。可在普通浏览器打开货拉拉企业版，按用车时间查询同城货运发货单。" : "") });
        var back = new Button { Text = "返回工作台", AutoSize = true, Padding = new Padding(10, 4, 10, 4) };
        back.Click += (s, e) => dialog.Close();
        panel.Controls.Add(back);
        dialog.Controls.Add(panel);
        panel.SendToBack();
        return true;
    }

    private async Task ShowHll(Match match, Action<string> reply)
    {
        string mode = match.Groups[1].Value, scope = match.Groups[2].Value, request = match.Groups[3].Value;
        string company = match.Groups[4].Value, start = match.Groups[5].Value, end = match.Groups[6].Value;
        var json = new JavaScriptSerializer { MaxJsonLength = 13000000 };
        DateTime first, lastDay;
        bool query = mode == "query";
        bool browse = mode == "browse";
        bool companyVerified = false;
        string[][] orders = null;
        if ((mode == "sync" || query) &&
            (!DateTime.TryParseExact(start, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out first) ||
             !DateTime.TryParseExact(end, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out lastDay) ||
             first > lastDay || lastDay > DateTime.Today))
        {
            reply(json.Serialize(new {request, message="请核对用车起止日期。", code="query_failed", done=true}));
            return;
        }
        string state = "无法确认登录状态", message = "已取消操作。", file = null, expected = null;
        string code = mode == "logout" ? "cancelled" : "login_cancel";
        if (mode == "sync" || query)
        {
            code = "query_cancelled";
            message = "已取消查询，工作台未创建导出任务。";
        }
        var owner = hllCheck;
        if (activeScope != scope) { ClosePortals(); activeScope = scope; }
        if (mode == "logout" || hllCompany != company) ReleaseHllSession();
        bool pageLost = false, viewFailed = false;
        using (var cancel = browse ? new CancellationTokenSource() : new CancellationTokenSource(TimeSpan.FromMinutes(10)))
        using (var dialog = new Form { Text = browse ? "货拉拉企业运单 · 查看官网订单" : "货拉拉企业运单", WindowState = FormWindowState.Maximized })
        {
            var token = cancel.Token;
            bool started = false, attempted = false, downloading = false, closing = false, reviewing = false;
            var bar = new FlowLayoutPanel { Dock = DockStyle.Top, AutoSize = true, Padding = new Padding(6) };
            string loginHint = query ? "登录后自动按用车日期查询，结果返回工作台，不导出。" :
                mode == "login" ? "核验成功后自动返回工作台。" : "";
            var tip = new Label { AutoSize = true, Text = "正在检查登录状态…" + loginHint };
            var stop = new Button { Text = browse ? "返回制造业务" : "取消", AutoSize = true };
            var resume = new Button { Text = browse ? "回到订单列表" : "登录后继续", AutoSize = true, Enabled = false };
            var create = new Button { Text = "确认新建一次导出", AutoSize = true, Visible = false };
            var confirm = new Button { Text = "确认本次任务并下载", AutoSize = true, Visible = false };
            bar.Controls.AddRange(new Control[] {stop, resume, create, confirm, tip});
            dialog.Controls.Add(bar);
            stop.Click += (s,e) => dialog.Close();
            dialog.FormClosing += (s,e) => {
                closing = true;
                if (owner.Answer != null) owner.Answer.TrySetResult(false);
                cancel.Cancel();
            };
            dialog.Shown += async (s,e) => {
                try
                {
                    if (owner.Cancelled) throw new OperationCanceledException();
                    var nextCheck = DateTime.MinValue;
                    if (browse)
                    {
                        var denied = await CheckBrowseSession(owner, request, reply, token);
                        if (denied != null)
                        {
                            code = denied;
                            message = "无法核实当前账号或企业，已停止打开官网。";
                            return;
                        }
                        nextCheck = DateTime.UtcNow.AddSeconds(15);
                    }
                    var core = await CreateView(dialog, "hll-" + scope);
                    token.ThrowIfCancellationRequested();
                    // Hand off the live profile before closing the single-order picker.
                    Form old;
                    if (portals.TryGetValue("hll", out old)) { old.Dispose(); portals.Remove("hll"); }
                    core.Settings.IsWebMessageEnabled = false;
                    core.ProcessFailed += (sender, ev) => {
                        if (closing || (ev.ProcessFailedKind != CoreWebView2ProcessFailedKind.BrowserProcessExited &&
                            ev.ProcessFailedKind != CoreWebView2ProcessFailedKind.RenderProcessExited)) return;
                        viewFailed = true;
                        if (owner.Answer != null) owner.Answer.TrySetResult(false);
                        cancel.Cancel();
                    };
                    if (mode == "logout")
                    {
                        await core.Profile.ClearBrowsingDataAsync();
                        token.ThrowIfCancellationRequested();
                        state = "未登录";
                        code = "success";
                        message = "已清除当前账号货拉拉工作台的本机登录资料。";
                        return;
                    }
                    await KeepHllSession(core.Environment, company, token);
                    token.ThrowIfCancellationRequested();
                    string download = null;
                    bool armed = false;
                    ulong taskPage = 0;
                    var navigation = new PortalNavigation();
                    Func<bool> currentTask = () => started && !closing && !owner.Cancelled &&
                        !pageLost && !token.IsCancellationRequested && navigation.IsCurrent(taskPage) && core.Source == OrderPage;
                    Action invalidate = () => {
                        if (!started || closing || pageLost) return;
                        pageLost = true;
                        armed = false;
                        download = null;
                        if (owner.Answer != null) owner.Answer.TrySetResult(false);
                        cancel.Cancel();
                    };
                    Action<string> captureDownload = url => {
                        if (!armed || !currentTask() || !ExportFile(url)) return;
                        armed = false;
                        download = url;
                    };
                    core.SourceChanged += (sender, ev) => {
                        if (core.Source != OrderPage) invalidate();
                        if (browse) companyVerified = false;
                    };
                    core.NavigationCompleted += (sender, ev) => {
                        navigation.Complete(ev.NavigationId, ev.IsSuccess,
                            ev.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled);
                    };
                    core.NewWindowRequested += (sender, ev) => {
                        ev.Handled = true;
                        if (ExportFile(ev.Uri)) captureDownload(ev.Uri);
                        else if (!started && Portal(ev.Uri)) core.Navigate(ev.Uri);
                    };
                    core.NavigationStarting += (sender, ev) => {
                        if (ExportFile(ev.Uri))
                        {
                            captureDownload(ev.Uri);
                            ev.Cancel = true;
                        }
                        else if (!Portal(ev.Uri)) ev.Cancel = true;
                        else
                        {
                            navigation.Start(ev.NavigationId);
                            invalidate();
                        }
                    };
                    core.DownloadStarting += (sender, ev) => {
                        captureDownload(ev.DownloadOperation.Uri);
                        ev.Cancel = true;
                    };
                    resume.Click += (sender, ev) => { if (!started) core.Navigate(OrderPage); };
                    core.Navigate(OrderPage);
                    string last = "";
                    while (true)
                    {
                        await Task.Delay(500, token);
                        if (browse && DateTime.UtcNow >= nextCheck)
                        {
                            var error = await CheckBrowseSession(owner, request, reply, token);
                            if (error != null)
                            {
                                code = error;
                                state = "无法确认登录状态";
                                message = "无法复核账号或企业，已停止浏览，请重新打开页面。";
                                return;
                            }
                            nextCheck = DateTime.UtcNow.AddSeconds(15);
                        }
                        if (navigation.Failed) throw new HttpRequestException();
                        if (navigation.Cancelled)
                        {
                            state = "无法确认登录状态";
                            message = "页面加载已取消，请重新核验。";
                            return;
                        }
                        if (browse && !navigation.Ready) companyVerified = false;
                        if (!navigation.Ready) continue;
                        ulong pageId = navigation.Id;
                        string current = core.Source;
                        if (!Portal(current)) continue;
                        bool here = current == OrderPage;
                        var info = here ? await core.ExecuteScriptAsync(
                            @"(() => {
                                if (window.wmsHllTask) {
                                    const t = window.wmsHllTask;
                                    return {code:t.code, error:t.error, expected:t.expected, time:t.time,
                                        queryStep:t.queryStep, queryReady:t.queryReady, readyCount:t.readyCount,
                                        historyCount:t.historyCount, canCreate:t.canCreate};
                                }
                                if (!document.querySelector('#useCarTimeRange')) return null;
                                const rows = [...document.querySelectorAll('tr.ant-table-row')].filter(r => r.getClientRects().length);
                                const table = [...document.querySelectorAll('table')].find(t => t.getClientRects().length &&
                                    t.innerText.includes('企业ID') && t.innerText.includes('订单号'));
                                if (!table) return null;
                                const i = [...table.querySelectorAll('th')].findIndex(th => th.innerText.trim()==='企业ID');
                                const ids = rows.filter(r => table.contains(r)).map(r => r.cells[i]?.innerText.trim());
                                const loading = [...document.querySelectorAll('.ant-spin-spinning')].some(e => e.getClientRects().length);
                                const empty = !ids.length && i >= 0 &&
                                    [...table.querySelectorAll('tr.ant-table-placeholder,.ant-empty-description')]
                                        .some(e => e.getClientRects().length && e.innerText.trim()==='暂无数据');
                                return {company:ids.length && ids.every(id => id === ids[0]) ? ids[0] : '',
                                    empty:empty?'1':'0', loading:loading || !ids.length && !empty ? '1':'0'};
                            })()") : "null";
                        token.ThrowIfCancellationRequested();
                        if (!navigation.IsCurrent(pageId) || current != core.Source) continue;
                        var data = json.Deserialize<Dictionary<string,string>>(info);
                        if (data == null)
                        {
                            if (browse) companyVerified = false;
                            bool login = await core.ExecuteScriptAsync(
                                "[...document.querySelectorAll('input[type=password],input[autocomplete=one-time-code]')]" +
                                ".some(e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible')") == "true";
                            token.ThrowIfCancellationRequested();
                            if (!navigation.IsCurrent(pageId) || current != core.Source) continue;
                            if (started)
                            {
                                state = login ? "登录已失效" : "无法确认登录状态";
                                if (attempted)
                                {
                                    code = "export_unknown";
                                    message = "页面已切换，请重新核对登录及官方导出记录，勿重复提交。";
                                }
                                else
                                {
                                    code = login ? "login_expired" : "query_failed";
                                    message = "页面已切换，工作台未创建导出任务，请重新核验。";
                                }
                                return;
                            }
                            resume.Enabled = true;
                            state = "正在检查登录";
                            tip.Text = login ? "请本人登录并完成验证，返回同城货运发货单列表，或点「登录后继续」。" + loginHint :
                                "正在等待官网订单列表。如官网要求验证，请本人完成后点「登录后继续」。" + loginHint;
                        }
                        else if (!started)
                        {
                            if ((query || browse) && data.ContainsKey("loading") && data["loading"] == "1")
                            {
                                if (browse) companyVerified = false;
                                continue;
                            }
                            companyVerified = data.ContainsKey("company") && data["company"] == company;
                            bool emptyList = query && data.ContainsKey("empty") && data["empty"] == "1";
                            if (!emptyList && (!data.ContainsKey("company") || String.IsNullOrEmpty(data["company"])))
                            {
                                if (query)
                                {
                                    code = "query_failed";
                                    message = "无法确认企业。请核对官网列表中的企业 ID 和订单栏目。";
                                    return;
                                }
                                tip.Text = "需至少一笔可见发货单核对企业 ID，请选择有数据的日期，或改用手动导入。";
                                if (tip.Text != last)
                                {
                                    last = tip.Text;
                                    reply(json.Serialize(new {request, state, message=last, done=false}));
                                }
                                continue;
                            }
                            if (!emptyList && !companyVerified)
                            {
                                state = "企业 ID 不符";
                                code = "company_mismatch";
                                message = "企业 ID 不符，请退出后登录正确企业。";
                                return;
                            }
                            state = companyVerified ? "已登录" : "正在核对企业";
                            if (browse)
                            {
                                resume.Enabled = true;
                                tip.Text = "已登录，企业已核对。可继续查看官网订单，关闭窗口不会退出登录。";
                                if (last != tip.Text)
                                {
                                    last = tip.Text;
                                    reply(json.Serialize(new {request, state, message=last, done=false}));
                                }
                                continue;
                            }
                            if (mode == "login") { code = "success"; message = "企业已核对，已返回工作台，未同步订单。"; return; }
                            resume.Visible = false;
                            taskPage = pageId;
                            started = true;
                            string script;
                            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("hll-export.js"))
                            using (var reader = new StreamReader(stream)) script = reader.ReadToEnd();
                            var result = await core.ExecuteScriptAsync(script.Trim() + "(" + json.Serialize(company) +
                                "," + json.Serialize(start) + "," + json.Serialize(end) +
                                (query ? ",true," + json.Serialize(companyVerified) : "") + ")");
                            if (!currentTask()) throw new OperationCanceledException();
                            if (result != "true") throw new InvalidOperationException();
                            tip.Text = "正在查询订单，请勿切换页面。";
                        }
                        else
                        {
                            string stage;
                            if (!data.TryGetValue("code", out stage)) throw new InvalidOperationException();
                            if (data.ContainsKey("error"))
                            {
                                // Do not forward arbitrary exception messages or links supplied by the portal.
                                switch (stage)
                                {
                                    case "company_mismatch":
                                        state = "企业 ID 不符";
                                        message = "企业 ID 不符，请退出后登录正确企业。";
                                        break;
                                    case "query_failed":
                                        message = query ? HllQueryFailure(data.ContainsKey("queryStep") ? data["queryStep"] : null)
                                            : "无法核对订单。请检查日期、筛选及全部分页，或分段导入官方文件。";
                                        break;
                                    case "export_failed":
                                        message = "平台导出失败，请检查官方导出记录。";
                                        break;
                                    case "owner_unknown":
                                        message = "无法确认本次导出任务归属，请人工核对官方记录。";
                                        break;
                                    default: return;
                                }
                                code = stage;
                                return;
                            }
                            if (query)
                            {
                                if (!data.ContainsKey("queryReady")) continue;
                                if (data["queryReady"] != "1" || !currentTask()) throw new InvalidDataException();
                                var failure = await CheckHllReply(request, reply);
                                if (!currentTask()) throw new OperationCanceledException();
                                if (failure != null)
                                {
                                    code = failure;
                                    state = "无法确认登录状态";
                                    message = "未能复核当前账号和企业，未返回官网订单。";
                                    return;
                                }
                                var raw = await core.ExecuteScriptAsync("window.wmsHllTask.readQuery()");
                                if (!currentTask()) throw new OperationCanceledException();
                                orders = ValidateQueryRows(raw, start, end, companyVerified);
                                code = "success";
                                state = "已登录";
                                message = "已查询官网历史订单，未导出或导入。";
                                return;
                            }
                            if (!reviewing && !attempted && data.ContainsKey("readyCount"))
                            {
                                int count, history;
                                if (!int.TryParse(data["readyCount"], NumberStyles.None, CultureInfo.InvariantCulture, out count) ||
                                    count < 1 || count > 10000 ||
                                    !int.TryParse(data["historyCount"], NumberStyles.None, CultureInfo.InvariantCulture, out history) ||
                                    data["readyCount"] != count.ToString(CultureInfo.InvariantCulture) ||
                                    data["historyCount"] != history.ToString(CultureInfo.InvariantCulture))
                                    throw new InvalidDataException();
                                bool createApproved = false;
                                create.Click += (sender, ev) => { createApproved = true; create.Enabled = false; };
                                create.Visible = true;
                                tip.Text = "企业 ID " + company + " · " + start + " 至 " + end + " · 共 " + count +
                                    " 单。工作台尚未创建导出。\n已检查官网可见导出记录 " + history +
                                    " 条。已有任务或无法确认时请取消。";
                                reply(json.Serialize(new {request, state, done=false, readyCount=data["readyCount"],
                                    historyCount=data["historyCount"], message="先核对官网导出记录，已有任务请取消。工作台尚未创建导出。"}));
                                while (!createApproved)
                                {
                                    await Task.Delay(200, token);
                                    if (!currentTask()) throw new OperationCanceledException();
                                }
                                create.Visible = false;
                                reviewing = true;
                                tip.Text = "正在复核所有订单和导出记录，尚未创建任务。";
                                var review = await core.ExecuteScriptAsync("window.wmsHllTask.reviewExport()");
                                if (!currentTask()) throw new OperationCanceledException();
                                if (review != "true") throw new InvalidOperationException();
                                continue;
                            }
                            if (reviewing && !attempted && data.ContainsKey("canCreate") && data["canCreate"] == "1")
                            {
                                var denied = await CheckHllReply(request, reply, true);
                                if (!currentTask()) throw new OperationCanceledException();
                                if (denied != null)
                                {
                                    code = denied == "network" ? "query_failed" : denied;
                                    state = "无法确认登录状态";
                                    message = "账号、企业或权限复查未通过，工作台未创建导出任务。";
                                    return;
                                }
                                // Once invoked, only a definite portal response can rule out an export.
                                attempted = true;
                                code = "export_unknown";
                                message = "导出结果未知，请先核对官方导出记录，勿重复提交。";
                                var created = await core.ExecuteScriptAsync("window.wmsHllTask.createExport()");
                                if (!currentTask()) throw new OperationCanceledException();
                                if (created != "true") return;
                            }
                            if (!reviewing || attempted)
                                tip.Text = attempted ? "正在等待导出结果。" : "正在查询订单，请勿切换页面。";
                            if (attempted && data.ContainsKey("expected"))
                            {
                                code = "owner_unknown";
                                message = "未确认本次导出归属，请人工核对官方记录后导入。";
                                expected = data["expected"];
                                if (expected.Length > 200000 || !Regex.IsMatch(expected, @"^[0-9]{19}(,[0-9]{19})*$") ||
                                    !Regex.IsMatch(data["time"], @"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$"))
                                    throw new InvalidDataException();
                                // The records view does not expose an owner or task ID.
                                // Never infer ownership from the timestamp alone.
                                bool approved = false;
                                confirm.Click += (sender, ev) => { approved = true; confirm.Enabled = false; };
                                confirm.Visible = true;
                                tip.Text = "请核对本次导出 " + data["time"] + "，用车日期 " + start + " 至 " + end +
                                    "，共 " + expected.Split(',').Length + " 单。无法确认归属请取消。";
                                reply(json.Serialize(new {request, state, message="等待人工验证导出归属", done=false}));
                                while (!approved)
                                {
                                    await Task.Delay(200, token);
                                    if (!currentTask()) throw new OperationCanceledException();
                                }
                                token.ThrowIfCancellationRequested();
                                var denied = await CheckHllReply(request, reply, true);
                                if (!currentTask()) throw new OperationCanceledException();
                                if (denied != null)
                                {
                                    code = denied == "network" ? "owner_unknown" : denied;
                                    state = "无法确认登录状态";
                                    message = "权限复查未通过，未下载文件。请核对官方导出记录，勿重复提交。";
                                    return;
                                }
                                if (!navigation.IsCurrent(pageId)) throw new InvalidOperationException();
                                if (core.Source != OrderPage) throw new InvalidOperationException();
                                tip.Text = "正在下载";
                                reply(json.Serialize(new {request, state, message=tip.Text, done=false}));
                                armed = true;
                                var accepted = await core.ExecuteScriptAsync("window.wmsHllTask.download()");
                                if (!currentTask()) throw new OperationCanceledException();
                                if (accepted != "true") return;
                                downloading = true;
                                code = "cancelled";
                                message = "下载已取消，请核对官方记录，使用已有导出文件。";
                                for (int n=0; download == null && n<80; n++)
                                {
                                    await Task.Delay(200, token);
                                    if (!currentTask()) throw new OperationCanceledException();
                                }
                                armed = false;
                                if (download == null)
                                {
                                    code = "download_timeout";
                                    message = "未在规定时间内取得下载，请从官方导出记录核对文件。";
                                    return;
                                }
                                if (!currentTask()) throw new OperationCanceledException();
                                var payload = await ReadExport(download, token);
                                if (!currentTask()) throw new OperationCanceledException();
                                file = payload;
                                code = "success";
                                message = "正在核对下载的订单。";
                                return;
                            }
                        }
                        if (tip.Text != last)
                        {
                            last = tip.Text;
                            reply(json.Serialize(new {request, state, message=last, done=false}));
                        }
                    }
                }
                catch (Exception ex)
                {
                    if (closing) return;
                    bool timeout = ex is OperationCanceledException;
                    if (viewFailed)
                    {
                        state = "无法确认登录状态";
                        code = attempted ? "export_unknown" : "workbench_error";
                        message = "货拉拉窗口异常退出。" + (attempted ?
                            "请先核对官网导出记录，勿重复提交。" : "请重新打开工作台核验登录状态。");
                    }
                    else if (owner.Cancelled || pageLost)
                    {
                        state = "无法确认登录状态";
                        if (!attempted)
                        {
                            code = owner.Cancelled ? "account_changed" : "query_failed";
                            message = mode == "sync" ? "页面已切换，工作台未创建导出任务。" : "页面已切换，请重新核验登录状态。";
                        }
                        else if (code != "export_unknown")
                        {
                            code = owner.Cancelled ? "account_changed" : "owner_unknown";
                            message = "页面已切换，未回传文件。请核对官方记录，勿重复提交。";
                        }
                    }
                    else if (downloading && timeout)
                    {
                        code = "download_timeout";
                        message = "下载超时，请从官方导出记录核对文件，勿重复提交。";
                    }
                    else if (downloading)
                    {
                        code = ex is InvalidDataException ? "file_invalid" : "download_failed";
                        message = "下载失败或文件不完整，请从官方导出记录重新下载并导入。";
                    }
                    else if (!attempted)
                    {
                        state = "无法确认登录状态";
                        code = mode == "logout" ? "workbench_error" :
                            mode == "sync" ? "query_failed" : ex is HttpRequestException ? "login_network" :
                            query ? "query_failed" : "workbench_error";
                        message = timeout ? "工作台响应超时，请重新核验登录状态。" : ex is HttpRequestException ?
                            "无法加载平台，请检查网络后重试。" : "工作台未完成操作，请检查 WebView2 后重试。";
                        if (mode == "sync") message += "工作台未创建导出任务。";
                        if (query && ex is InvalidDataException) message = HllQueryFailure("verify");
                    }
                    else state = "无法确认登录状态";
                }
                finally
                {
                    if (!closing && !dialog.IsDisposed && dialog.Visible)
                    {
                        bool verifiedPage = companyVerified && started && !pageLost && !viewFailed;
                        // Report only our fixed diagnostic while the modal is still visible.
                        // A long wait for the operator must not hide the failing step.
                        if (query && code != "success" && !owner.Cancelled)
                            reply(json.Serialize(new {request, code, queryFailure=message, done=false}));
                        if (owner.Cancelled || !PresentHllFailure(dialog, mode, code, message, verifiedPage))
                            dialog.Close();
                        else
                            owner.Interrupt = dialog.Close;
                    }
                }
            };
            owner.Interrupt = () => {
                cancel.Cancel();
                if (browse && !dialog.IsDisposed) dialog.BeginInvoke(new Action(dialog.Close));
            };
            try { dialog.ShowDialog(this); }
            finally { owner.Interrupt = null; }
        }
        if (state == "正在检查登录") state = "无法确认登录状态";
        if (browse)
        {
            if (owner.Cancelled) return;
            if (code == "login_cancel" && companyVerified && !viewFailed)
            {
                var error = await CheckBrowseSession(owner, request, reply, CancellationToken.None);
                code = error ?? "success";
                state = error == null ? "已登录" : "无法确认登录状态";
                message = error == null ? "已返回制造业务，未同步订单。" : "无法核实当前账号或企业。";
            }
            else if (code == "login_cancel")
            {
                state = "无法确认登录状态";
                message = "已关闭官网窗口，未清除登录资料。";
            }
            reply(json.Serialize(new {request, state, message, code, done=true}));
            return;
        }
        if (query)
        {
            if (owner.Cancelled) return;
            if (code != "success") orders = null;
            if (pageLost || viewFailed)
            {
                state = "无法确认登录状态";
                orders = null;
                if (code == "success") { code = "query_failed"; message = HllQueryFailure("verify"); }
            }
            reply(json.Serialize(new {request, state, message, code, orders, done=true}));
            return;
        }
        if (file != null)
        {
            var failure = await CheckHllReply(request, reply);
            if (failure != null)
            {
                code = failure;
                state = "无法确认登录状态";
                message = HllCheckMessage(code);
            }
        }
        if (code != "success") { file = null; expected = null; }
        reply(json.Serialize(new {request, state, message, code, file, expected, done=true}));
    }

    // Browsing can outlive a page or an account. A late reply from an old
    // window cannot authorize the next window, even if it uses the same site.
    private async Task<string> CheckBrowseSession(HllCheck owner, string request, Action<string> reply,
        CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        if (owner.Cancelled || !ReferenceEquals(owner, hllCheck)) return "account_changed";
        var error = await CheckHllReply(request, reply, preflight: true);
        token.ThrowIfCancellationRequested();
        return owner.Cancelled || !ReferenceEquals(owner, hllCheck) ? "account_changed" : error;
    }
}
