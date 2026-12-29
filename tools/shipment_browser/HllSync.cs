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
        var match = Regex.Match(json, "^\"hll:(login|logout|sync):([a-f0-9]{64}):([a-f0-9]{32}):([0-9]{1,32}):([0-9-]{0,10}):([0-9-]{0,10})\"$");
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

    private async Task ShowHll(Match match, Action<string> reply)
    {
        string mode = match.Groups[1].Value, scope = match.Groups[2].Value, request = match.Groups[3].Value;
        string company = match.Groups[4].Value, start = match.Groups[5].Value, end = match.Groups[6].Value;
        var json = new JavaScriptSerializer { MaxJsonLength = 13000000 };
        DateTime first, lastDay;
        if (mode == "sync" &&
            (!DateTime.TryParseExact(start, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out first) ||
             !DateTime.TryParseExact(end, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out lastDay) ||
             first > lastDay || lastDay > DateTime.Today))
        {
            reply(json.Serialize(new {request, message="请核对同步起止日期。", code="query_failed", done=true}));
            return;
        }
        string state = "无法确认登录状态", message = "已取消操作。", file = null, expected = null;
        string code = mode == "logout" ? "cancelled" : "login_cancel";
        if (mode == "sync")
        {
            code = "query_cancelled";
            message = "已取消查询，工作台未创建导出任务。";
        }
        var owner = hllCheck;
        if (activeScope != scope) { ClosePortals(); activeScope = scope; }
        Form old;
        if (portals.TryGetValue("hll", out old)) { old.Dispose(); portals.Remove("hll"); }
        using (var cancel = new CancellationTokenSource(TimeSpan.FromMinutes(10)))
        using (var dialog = new Form { Text = "货拉拉企业运单", WindowState = FormWindowState.Maximized })
        {
            var token = cancel.Token;
            bool started = false, attempted = false, downloading = false, closing = false, atLogin = false;
            bool pageLost = false, viewFailed = false, reviewing = false;
            var bar = new FlowLayoutPanel { Dock = DockStyle.Top, AutoSize = true, Padding = new Padding(6) };
            string loginHint = mode == "login" ? "核验成功后自动返回工作台。" : "";
            var tip = new Label { AutoSize = true, Text = "正在检查登录状态…" + loginHint };
            var stop = new Button { Text = "取消", AutoSize = true };
            var resume = new Button { Text = "登录后继续", AutoSize = true, Enabled = false };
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
                    var core = await CreateView(dialog, "hll-" + scope);
                    token.ThrowIfCancellationRequested();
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
                        if (navigation.Failed) throw new HttpRequestException();
                        if (navigation.Cancelled)
                        {
                            state = "无法确认登录状态";
                            message = "页面加载已取消，请重新核验。";
                            return;
                        }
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
                                        readyCount:t.readyCount, historyCount:t.historyCount, canCreate:t.canCreate};
                                }
                                if (!document.querySelector('#useCarTimeRange')) return null;
                                const rows = [...document.querySelectorAll('tr.ant-table-row')].filter(r => r.getClientRects().length);
                                const table = [...document.querySelectorAll('table')].find(t => t.getClientRects().length &&
                                    t.innerText.includes('企业ID') && t.innerText.includes('订单号'));
                                if (!table) return null;
                                const i = [...table.querySelectorAll('th')].findIndex(th => th.innerText.trim()==='企业ID');
                                const ids = rows.filter(r => table.contains(r)).map(r => r.cells[i]?.innerText.trim());
                                return {company:ids.length && ids.every(id => id === ids[0]) ? ids[0] : ''};
                            })()") : "null";
                        token.ThrowIfCancellationRequested();
                        if (!navigation.IsCurrent(pageId) || current != core.Source) continue;
                        var data = json.Deserialize<Dictionary<string,string>>(info);
                        if (data == null)
                        {
                            bool login = await core.ExecuteScriptAsync(
                                "!!document.querySelector('input[type=password],input[autocomplete=one-time-code]')") == "true";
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
                            atLogin = login;
                            resume.Enabled = true;
                            state = "正在检查登录";
                            tip.Text = "请本人登录并完成验证，返回同城货运发货单列表，或点「登录后继续」。" + loginHint;
                        }
                        else if (!started)
                        {
                            atLogin = false;
                            if (!data.ContainsKey("company") || String.IsNullOrEmpty(data["company"]))
                            {
                                tip.Text = "需至少一笔可见发货单核对企业 ID，请选择有数据的日期，或改用手动导入。";
                                if (tip.Text != last)
                                {
                                    last = tip.Text;
                                    reply(json.Serialize(new {request, state, message=last, done=false}));
                                }
                                continue;
                            }
                            if (data["company"] != company)
                            {
                                state = "企业 ID 不符";
                                code = "company_mismatch";
                                message = "企业 ID 不符，请退出后登录正确企业。";
                                return;
                            }
                            state = "已登录";
                            if (mode == "login") { code = "success"; message = "企业已核对，已返回工作台，未同步订单。"; return; }
                            resume.Visible = false;
                            taskPage = pageId;
                            started = true;
                            string script;
                            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("hll-export.js"))
                            using (var reader = new StreamReader(stream)) script = reader.ReadToEnd();
                            var result = await core.ExecuteScriptAsync(script.Trim() + "(" + json.Serialize(company) +
                                "," + json.Serialize(start) + "," + json.Serialize(end) + ")");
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
                                        message = "无法核对订单。请检查日期、筛选及全部分页，或分段导入官方文件。";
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
                        state = timeout && atLogin ? "登录已失效" : "无法确认登录状态";
                        code = timeout && atLogin ? "login_expired" : mode == "logout" ? "workbench_error" :
                            mode == "sync" ? "query_failed" : ex is HttpRequestException ? "login_network" : "workbench_error";
                        message = timeout ? "工作台响应超时，请重新核验登录状态。" : ex is HttpRequestException ?
                            "无法加载平台，请检查网络后重试。" : "工作台未完成操作，请检查 WebView2 后重试。";
                        if (mode == "sync") message += "工作台未创建导出任务。";
                    }
                    else state = "无法确认登录状态";
                }
                finally { if (!closing && !dialog.IsDisposed && dialog.Visible) dialog.Close(); }
            };
            owner.Interrupt = cancel.Cancel;
            try { dialog.ShowDialog(this); }
            finally { owner.Interrupt = null; }
        }
        if (state == "正在检查登录") state = "无法确认登录状态";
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
}
