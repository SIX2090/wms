using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

// The companion launches only our per-account Edge profile. Commands and replies travel
// over redirected streams, never via a public port, clipboard or a shared data file.
internal sealed class EdgeOrderPicker : Form
{
    private readonly string profile;
    private readonly Label message = new Label { Left = 12, Top = 12, Width = 414, Height = 46 };
    private readonly Button open = new Button { Text = "显示 Edge", Left = 12, Top = 62, Width = 102, Height = 32 };
    private readonly Button pick = new Button { Text = "选取当前订单", Left = 158, Top = 62, Width = 134, Height = 32,
        BackColor = Color.RoyalBlue, ForeColor = Color.White, FlatStyle = FlatStyle.Flat };
    private Process worker;
    private string pending;

    internal EdgeOrderPicker(string dataDirectory)
    {
        profile = dataDirectory;
        Text = "WMS · 跨越速运选单";
        TopMost = true;
        FormBorderStyle = FormBorderStyle.FixedToolWindow;
        StartPosition = FormStartPosition.Manual;
        ClientSize = new Size(438, 108);
        var cancel = new Button { Text = "取消", Left = 322, Top = 62, Width = 100, Height = 32,
            DialogResult = DialogResult.Cancel };
        Controls.AddRange(new Control[] { message, open, pick, cancel });
        CancelButton = cancel;
        open.Click += (s, e) => Send("show");
        pick.Click += (s, e) => Send("pick");
    }

    internal Dictionary<string, string> SelectOrder(Form owner)
    {
        var bounds = Screen.FromControl(owner).WorkingArea;
        Location = new Point(bounds.Right - Width - 20, bounds.Bottom - Height - 20);
        Tag = null;
        DialogResult = DialogResult.None;
        var result = ShowDialog(owner);
        pending = null;
        owner.Activate();
        return result == DialogResult.OK ? (Dictionary<string, string>)Tag : null;
    }

    protected override void OnVisibleChanged(EventArgs e)
    {
        base.OnVisibleChanged(e);
        if (Visible) Send("show");
    }

    private void Launch()
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        var info = new ProcessStartInfo {
            FileName = Path.Combine(root, "driver", "node.exe"),
            WorkingDirectory = root, Arguments = "\"kye-edge.cjs\" \"" + profile + "\"",
            UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8
        };
        info.EnvironmentVariables.Remove("NODE_OPTIONS");
        info.EnvironmentVariables.Remove("DEBUG");
        info.EnvironmentVariables.Remove("PWDEBUG");
        var child = new Process { StartInfo = info };
        child.OutputDataReceived += (s, e) => {
            if (!IsHandleCreated || IsDisposed) return;
            try
            {
                BeginInvoke(new Action(() => {
                    if (child == worker && Visible) Receive(e.Data);
                }));
            }
            catch (InvalidOperationException) { /* Dialog closed during delivery. */ }
        };
        try
        {
            child.Start();
            child.BeginOutputReadLine();
            worker = child;
        }
        catch
        {
            child.Dispose();
            throw;
        }
    }

    private void Send(string action)
    {
        open.Enabled = pick.Enabled = false;
        message.Text = action == "show" ? "正在打开本机 Microsoft Edge，请稍候…" : "正在读取所选订单…";
        pending = Guid.NewGuid().ToString("N");
        try
        {
            if (worker == null || worker.HasExited)
            {
                StopWorker();
                Launch();
                action = "show";
            }
            worker.StandardInput.WriteLine(action + ":" + pending);
            worker.StandardInput.Flush();
        }
        catch (Exception) { Disconnected(); }
    }

    private void Receive(string line)
    {
        if (line == null) { Disconnected(); return; }
        if (pending == null || line.Length > 8192) return;
        try
        {
            var packet = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(line);
            if ((string)packet["id"] != pending) return;
            pending = null;
            open.Enabled = pick.Enabled = true;
            var reply = packet["reply"];
            var order = reply as Dictionary<string, object>;
            if (order != null && order.ContainsKey("waybill"))
            {
                var fields = new Dictionary<string, string>();
                foreach (string key in new[] { "waybill", "origin", "destination", "freight", "signed" })
                    if (order.ContainsKey(key)) fields[key] = (string)order[key];
                Tag = fields;
                DialogResult = DialogResult.OK;
                return;
            }
            if ((string)reply == "ready")
                message.Text = "请在专用 Edge 窗口登录跨越，打开一张运单详情或选中一行文字，再点「选取当前订单」。";
            else if ((string)reply == "failed")
                message.Text = "跨越页面打开失败，请检查网络，再点「显示 Edge」重试。";
            else
                message.Text = "未识别到唯一订单。请保留一个跨越窗口，打开运单详情或选中含单号的订单行后重试。";
        }
        catch (Exception) { Disconnected(); }
    }

    private void Disconnected()
    {
        pending = null;
        open.Enabled = true;
        pick.Enabled = false;
        message.Text = "Edge 未连接。请确认已完整解压工作台并安装 Edge，点「显示 Edge」重试。";
        StopWorker();
    }

    private void StopWorker()
    {
        var child = worker;
        worker = null;
        if (child == null) return;
        try { child.StandardInput.Close(); }
        catch (IOException) { /* Edge was already closed. */ }
        finally { child.Dispose(); }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) StopWorker();
        base.Dispose(disposing);
    }
}
