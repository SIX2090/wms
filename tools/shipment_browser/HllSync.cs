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
                if (bytes.Length < 4 || bytes[0] != 'P' || bytes[1] != 'K') throw new InvalidDataException();
                return Convert.ToBase64String(bytes);
            }
        }
    }

    private void HllRequest(string json, Action<string> reply)
    {
        var match = Regex.Match(json, "^\"hll:(login|logout|sync):([a-f0-9]{64}):([a-f0-9]{32}):([0-9]{1,32}):([0-9-]{0,10}):([0-9-]{0,10})\"$");
        if (!match.Success) return;
        busy = true;
        BeginInvoke(new Action(() => {
            try { ShowHll(match, reply); }
            catch (Exception) { MessageBox.Show(this, "工作台连接中断，请重新打开货拉拉企业运单。"); }
            finally { busy = false; }
        }));
    }

    private void ShowHll(Match match, Action<string> reply)
    {
        string mode = match.Groups[1].Value, scope = match.Groups[2].Value, request = match.Groups[3].Value;
        string company = match.Groups[4].Value, start = match.Groups[5].Value, end = match.Groups[6].Value;
        DateTime first, lastDay;
        if (mode == "sync" &&
            (!DateTime.TryParseExact(start, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out first) ||
             !DateTime.TryParseExact(end, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out lastDay) ||
             first > lastDay || lastDay > DateTime.Today)) throw new InvalidDataException();
        var json = new JavaScriptSerializer { MaxJsonLength = 13000000 };
        string state = "无法确认登录状态", message = "已取消，未导入。", file = null, expected = null;
        if (activeScope != scope) { ClosePortals(); activeScope = scope; }
        Form old;
        if (portals.TryGetValue("hll", out old)) { old.Dispose(); portals.Remove("hll"); }
        using (var cancel = new CancellationTokenSource(TimeSpan.FromMinutes(10)))
        using (var dialog = new Form { Text = "货拉拉企业运单", WindowState = FormWindowState.Maximized })
        {
            var token = cancel.Token;
            var bar = new FlowLayoutPanel { Dock = DockStyle.Top, AutoSize = true, Padding = new Padding(6) };
            var tip = new Label { AutoSize = true, Text = "正在检查登录状态…" };
            var stop = new Button { Text = "取消", AutoSize = true };
            var resume = new Button { Text = "登录后继续", AutoSize = true, Enabled = false };
            var confirm = new Button { Text = "确认本次任务并下载", AutoSize = true, Visible = false };
            bar.Controls.AddRange(new Control[] {stop, resume, confirm, tip});
            dialog.Controls.Add(bar);
            stop.Click += (s,e) => dialog.Close();
            dialog.FormClosing += (s,e) => cancel.Cancel();
            dialog.Shown += async (s,e) => {
                bool started = false;
                try
                {
                    var core = await CreateView(dialog, "hll-" + scope);
                    token.ThrowIfCancellationRequested();
                    core.Settings.IsWebMessageEnabled = false;
                    if (mode == "logout")
                    {
                        await core.Profile.ClearBrowsingDataAsync();
                        state = "未登录";
                        message = "已清除当前账号货拉拉工作台的本机登录资料。";
                        return;
                    }
                    string download = null;
                    bool armed = false;
                    core.NewWindowRequested += (sender, ev) => {
                        ev.Handled = true;
                        if (armed && ExportFile(ev.Uri)) { download = ev.Uri; armed = false; }
                        else if (!started && Portal(ev.Uri)) core.Navigate(ev.Uri);
                    };
                    core.NavigationStarting += (sender, ev) => {
                        if (ExportFile(ev.Uri))
                        {
                            if (armed) { download = ev.Uri; armed = false; }
                            ev.Cancel = true;
                        }
                        else if (!Portal(ev.Uri)) ev.Cancel = true;
                    };
                    core.DownloadStarting += (sender, ev) => {
                        if (armed && ExportFile(ev.DownloadOperation.Uri)) {
                            download = ev.DownloadOperation.Uri;
                            armed = false;
                        }
                        ev.Cancel = true;
                    };
                    resume.Click += (sender, ev) => { if (!started) core.Navigate(OrderPage); };
                    core.Navigate(OrderPage);
                    string last = "";
                    while (true)
                    {
                        await Task.Delay(500, token);
                        string current = core.Source;
                        if (!Portal(current)) continue;
                        bool here = current == OrderPage;
                        var info = here ? await core.ExecuteScriptAsync(
                            @"(() => {
                                if (window.wmsHllTask) {
                                    const t = window.wmsHllTask;
                                    return {message:t.message, error:t.error, expected:t.expected, time:t.time};
                                }
                                if (!document.querySelector('#useCarTimeRange')) return null;
                                const rows = [...document.querySelectorAll('tr.ant-table-row')];
                                const table = [...document.querySelectorAll('table')].find(t => t.innerText.includes('企业ID'));
                                if (!table) return null;
                                const i = [...table.querySelectorAll('th')].findIndex(th => th.innerText.trim()==='企业ID');
                                const ids = rows.filter(r => table.contains(r)).map(r => r.cells[i]?.innerText.trim());
                                return {company:ids.length && ids.every(id => id === ids[0]) ? ids[0] : ''};
                            })()") : "null";
                        token.ThrowIfCancellationRequested();
                        if (current != core.Source) continue;
                        var data = json.Deserialize<Dictionary<string,string>>(info);
                        if (data == null)
                        {
                            if (started) { state = "登录已失效"; message = "页面已切换，请先核对导出记录，勿重复提交。"; return; }
                            resume.Enabled = true;
                            state = here ? "正在检查登录" : "未登录";
                            tip.Text = "请本人登录并完成验证，返回同城货运发货单列表，或点「登录后继续」。";
                        }
                        else if (!started)
                        {
                            if (!data.ContainsKey("company") || String.IsNullOrEmpty(data["company"]))
                            {
                                tip.Text = "需至少一笔可见发货单核对企业 ID，请选择有数据的日期，或改用手动导入。";
                                continue;
                            }
                            if (data["company"] != company) { message = "企业 ID 不符，请退出后登录正确企业。"; return; }
                            state = "已登录";
                            if (mode == "login") { message = "已核对企业身份。"; return; }
                            resume.Enabled = false;
                            started = true;
                            string script;
                            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("hll-export.js"))
                            using (var reader = new StreamReader(stream)) script = reader.ReadToEnd();
                            var result = await core.ExecuteScriptAsync(script.Trim() + "(" + json.Serialize(company) +
                                "," + json.Serialize(start) + "," + json.Serialize(end) + ")");
                            if (result != "true") throw new InvalidOperationException();
                            tip.Text = "正在查询订单，请勿切换页面。";
                        }
                        else
                        {
                            if (data.ContainsKey("error")) { message = data["error"]; return; }
                            if (!data.ContainsKey("message")) throw new InvalidOperationException();
                            tip.Text = data["message"];
                            if (data.ContainsKey("expected"))
                            {
                                expected = data["expected"];
                                if (!Regex.IsMatch(expected, @"^[0-9]{19}(,[0-9]{19})*$")) throw new InvalidDataException();
                                // The records view does not expose an owner or task ID.
                                // Never infer ownership from the timestamp alone.
                                bool approved = false;
                                confirm.Click += (sender, ev) => { approved = true; confirm.Enabled = false; };
                                confirm.Visible = true;
                                tip.Text = "请核对本次导出 " + data["time"] + "，用车日期 " + start + " 至 " + end +
                                    "，共 " + expected.Split(',').Length + " 单。无法确认归属请取消。";
                                reply(json.Serialize(new {request, state, message="等待人工验证导出归属", done=false}));
                                while (!approved) await Task.Delay(200, token);
                                token.ThrowIfCancellationRequested();
                                if (core.Source != OrderPage) throw new InvalidOperationException();
                                tip.Text = "正在下载";
                                reply(json.Serialize(new {request, state, message=tip.Text, done=false}));
                                armed = true;
                                if (await core.ExecuteScriptAsync("window.wmsHllTask.download()") != "true")
                                    throw new InvalidOperationException();
                                for (int n=0; download == null && n<80; n++) await Task.Delay(200, token);
                                file = await ReadExport(download, token);
                                token.ThrowIfCancellationRequested();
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
                catch (OperationCanceledException) { message = "操作已取消或超时，请核对导出记录。"; }
                catch (Exception) { message = "平台加载或下载失败，请核对官方导出记录，改用文件导入。"; }
                finally { if (!dialog.IsDisposed && dialog.Visible) dialog.Close(); }
            };
            dialog.ShowDialog(this);
        }
        reply(json.Serialize(new {request, state, message, file, expected, done=true}));
    }
}
