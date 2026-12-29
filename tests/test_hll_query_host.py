"""Check the Windows host boundary separately from the simulated portal and WMS page."""
from pathlib import Path


def test_read_only_query_has_its_own_host_boundary():
    folder = Path(__file__).resolve().parents[1] / 'tools' / 'shipment_browser'
    shell = (folder / 'ShipmentBrowser.cs').read_text(encoding='utf-8')
    host = (folder / 'HllSync.cs').read_text(encoding='utf-8')
    assert 'window.wmsHllQuery = true;' in shell
    assert 'login|logout|sync|query' in host
    assert 'bool query = mode == "query";' in host
    show = host.split('private async Task ShowHll(', 1)[1]
    assert '(mode == "sync" || query)' in show.split('DateTime.TryParseExact(start,', 1)[0]
    assert 'DateTime.TryParseExact(end,' in show and 'first > lastDay || lastDay > DateTime.Today' in show
    assert 'queryReady:t.queryReady' in host
    # No query path can fall through to a creation, download or import prompt.
    progress = host.split('if (data.ContainsKey("error"))', 1)[1].split('data.ContainsKey("readyCount")', 1)[0]
    branch = progress.split('if (query)', 1)[1]
    assert 'queryReady' in branch and 'continue;' in branch
    assert branch.index('await CheckHllReply(request, reply)') < branch.index('window.wmsHllTask.readQuery()')
    assert branch.index('window.wmsHllTask.readQuery()') < branch.index('ValidateQueryRows(')
    assert '!currentTask()' in branch.split('window.wmsHllTask.readQuery()', 1)[1]
    assert 'return;' in branch.split('ValidateQueryRows(', 1)[1]
    assert 'reviewExport(' not in branch and 'download(' not in branch
    assert 'if (query)' in host.split('dialog.ShowDialog(this);', 1)[1].split('if (file != null)', 1)[0]
    assert 'orders' in host.split('dialog.ShowDialog(this);', 1)[1].split('if (file != null)', 1)[0]


def test_hll_failed_query_waits_for_operator_without_logging_out():
    host = (Path(__file__).resolve().parents[1] / 'tools/shipment_browser/HllSync.cs').read_text(encoding='utf-8')
    cleanup = host.split('finally', 1)[-1].rsplit('try { dialog.ShowDialog(this); }', 1)[0].rsplit('finally', 1)[1]
    assert 'if (!closing && !dialog.IsDisposed && dialog.Visible) dialog.Close();' not in cleanup
    assert 'PresentHllFailure(' in cleanup and 'owner.Cancelled' in cleanup
    assert 'owner.Interrupt' in cleanup and 'dialog.Close()' in cleanup
    assert 'ClearBrowsingDataAsync' not in cleanup
    assert 'queryStep:t.queryStep' in host
    assert 'HllQueryFailure(' in host.split('case "query_failed":', 1)[1].split('break;', 1)[0]
    detail = host.split('private static string HllQueryFailure(', 1)[1].split('\n    }', 1)[0]
    for step in ('filters', 'dates', 'refresh', 'total', 'page', 'rows', 'company', 'empty', 'verify'):
        assert f'case "{step}"' in detail
    assert 'data["error"]' not in host
    assert host.count('ClearBrowsingDataAsync()') == 1
    assert '返回工作台' in host and '未退出登录' in host


def test_hll_queries_keep_one_blank_session_for_the_same_account_and_company():
    folder = Path(__file__).resolve().parents[1] / 'tools' / 'shipment_browser'
    host = (folder / 'HllSync.cs').read_text(encoding='utf-8')
    shell = (folder / 'ShipmentBrowser.cs').read_text(encoding='utf-8')
    show = host.split('private async Task ShowHll(', 1)[1]
    assert 'if (activeScope != scope) { ClosePortals(); activeScope = scope; }' in show
    assert 'mode == "logout" || hllCompany != company' in show
    create = show.index('await CreateView(dialog, "hll-" + scope)')
    # A picker can be the last live WebView. Only dispose it after the new one is ready.
    assert create < show.index('old.Dispose()') < show.index('await core.Profile.ClearBrowsingDataAsync()')
    keep = show.index('await KeepHllSession(')
    assert show.index('await core.Profile.ClearBrowsingDataAsync()') < keep < show.index('core.Navigate(OrderPage)')
    assert 'ReleaseHllSession();' in shell.split('private void ClosePortals()', 1)[1]
    blank = shell.split('private async Task KeepHllSession(', 1)[1].split('\n    }', 1)[0]
    assert 'if (hllSession != null) return;' in blank
    assert 'EnsureCoreWebView2Async(' in blank and 'Visible = false' in blank
    assert 'ProcessFailed' in blank and 'ReleaseHllSession();' in blank
    assert '.Navigate(' not in blank and 'ExecuteScriptAsync' not in blank
    assert 'CookieManager' not in host + shell and 'GetCookiesAsync' not in host + shell
    assert 'core.Profile.ClearBrowsingDataAsync()' not in show[keep:]


def test_missing_order_table_is_not_evidence_of_login_expiry():
    host = (Path(__file__).resolve().parents[1] / 'tools/shipment_browser/HllSync.cs').read_text(encoding='utf-8')
    check = host.split('bool login = await core.ExecuteScriptAsync(', 1)[1].split('else if (!started)', 1)[0]
    assert 'getClientRects()' in check
    assert 'tip.Text = login ?' in check and '正在等待官网订单列表' in check
    assert 'timeout && atLogin ? "login_expired"' not in host
    assert 'state = login ? "登录已失效" : "无法确认登录状态";' in check
    assert 'if (pageLost || viewFailed)' in host.split('if (code != "success") orders = null;', 1)[1]
