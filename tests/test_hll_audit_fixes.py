"""HLL-01 至 HLL-12 货拉拉企业版历史订单同步全面整改回归测试。"""
from datetime import datetime
from pathlib import Path
import subprocess

import pytest

from tests.test_hll_relay import (  # noqa: F401
    CHECK, COMPANY, DAYS, ROWS, VIEW, _begin, _commit, _file, _row, _stage,
    hll, menu_documents, relay, shipped, soup, w,
)

ROOT = Path(__file__).resolve().parents[1]


def _order_entry(row):
    paid = row.get('实付金额(元)')
    cents = '' if paid in (None, '') else str(int(round(float(paid) * 100)))
    return f"{row['订单号']}|{row['订单状态']}|{cents}|{row['用车时间']}"


def test_hll01_login_failure_recovers_same_day(relay, monkeypatch):
    """HLL-01：零点官网登录失效不消耗当天任务，恢复后继续完成同步；导出后结果未知不自动重试。"""
    import services.hll_relay as mod
    from models import HllImport, HllWaybill

    send, _, _ = relay
    clock = [100.0]
    wall = [datetime(2026, 12, 15, 0, 0, 2)]
    monkeypatch.setattr(mod, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(mod, '_now_dt', lambda: wall[0])

    first = send('claim').json['data']
    assert first['state'] == 'reading' and first['start'] == first['end'] == '2026-12-14'
    assert send('stop', reason='login', job=first['job']).status_code == 200

    # 5 分钟后冷却结束，再次 claim 必须自动恢复未完成的 2026-12-14（先断言核心业务行为，避免回退时被字段缺失掩盖）
    clock[0] += 301.0
    wall[0] = datetime(2026, 12, 15, 0, 5, 5)
    retry = send('claim').json['data']
    assert retry['state'] == 'reading' and retry['start'] == retry['end'] == '2026-12-14'

    status_after_login = send('inspect', 'sales').json['data']
    assert status_after_login.get('portal_login') == 'expired'
    assert status_after_login.get('auto_sync_state') == 'running'

    row = _row(101, 用车时间='2026-12-14 09:00:00', 完成时间='2026-12-14 10:00:00', **{'实付金额(元)': 120.50})
    chk = dict(expected=row['订单号'], completed=row['订单号'] + ':12050', orders=_order_entry(row))
    assert send('compare', job=retry['job'], **chk).json['data']['state'] == 'missing'
    assert send('authorize', job=retry['job'], prior='0', **chk).json['data']['state'] == 'export'
    assert send('download', job=retry['job']).json['data']['state'] == 'download'
    res = send('file', job=retry['job'], file=_file([row]))
    assert res.status_code == 200 and res.json['data']['added'] == 1
    with w.app.app_context():
        assert HllWaybill.query.count() == 1
        assert HllImport.query.filter_by(source='浏览器同步').count() == 1

    # 次日已授权导出后结果不明 -> 绝不自动重试
    clock[0] += 400.0
    wall[0] = datetime(2026, 12, 16, 0, 0, 5)
    next_job = send('claim').json['data']
    assert next_job['start'] == next_job['end'] == '2026-12-15'
    row2 = _row(102, 用车时间='2026-12-15 09:00:00', 完成时间='2026-12-15 10:00:00', **{'实付金额(元)': 80.00})
    chk2 = dict(expected=row2['订单号'], completed=row2['订单号'] + ':8000', orders=_order_entry(row2))
    assert send('compare', job=next_job['job'], **chk2).json['data']['state'] == 'missing'
    assert send('authorize', job=next_job['job'], prior='0', **chk2).json['data']['state'] == 'export'
    assert send('stop', reason='unknown', job=next_job['job']).status_code == 200

    clock[0] += 600.0
    wall[0] = datetime(2026, 12, 16, 0, 15, 0)
    assert send('claim').json['data'] == {'state': 'online'}
    assert send('inspect', 'sales').json['data'].get('auto_sync_state') == 'needs_review'


@pytest.mark.parametrize('hour,minute', [(0, 16), (1, 0), (8, 0)])
def test_hll02_late_connection_and_restart_compensation(relay, monkeypatch, hour, minute):
    """HLL-02：00:16 / 01:00 / 08:00 才连接或服务重启后仍补偿昨日未完成任务。"""
    import services.hll_relay as mod

    send, _, _ = relay
    clock = [200.0]
    wall = [datetime(2026, 12, 15, hour, minute, 0)]
    monkeypatch.setattr(mod, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(mod, '_now_dt', lambda: wall[0])

    claimed = send('claim').json['data']
    assert claimed['state'] == 'reading'
    assert claimed['start'] == claimed['end'] == '2026-12-14'

    # 模拟导出前因服务重启中断，重启恢复后仍能重新补偿 2026-12-14
    monkeypatch.setitem(w.app.extensions, 'hll_relay', None)
    clock[0] += 90.0
    wall[0] = datetime(2026, 12, 15, hour, minute, 59)
    recovered = send('claim').json['data']
    assert recovered['state'] == 'reading'
    assert recovered['start'] == recovered['end'] == '2026-12-14'
    assert send('empty', job=recovered['job']).status_code == 200


def test_hll03_overnight_and_rolling_7day_backfill(relay, monkeypatch):
    """HLL-03：跨夜完成订单、跨月/跨年及 7 天滚动回查与超 7 天未完成跟踪。"""
    import services.hll_relay as mod
    from models import HllWaybill

    send, users, _ = relay
    # 预先写入一笔超 7 天仍未完成的旧订单，验证被持续跟踪并暴露提醒
    old_unfinished = _row(110, 用车时间='2026-12-20 10:00:00', 完成时间='', 订单状态='运输中', **{'实付金额(元)': None})
    _commit(users['warehouse'], _file([old_unfinished]))

    clock = [100.0]
    # 1 月 1 日 00:00 跨年先查 2026-12-31（模拟此时 23:30 单还在运输中 -> empty）
    wall = [datetime(2027, 1, 1, 0, 0, 2)]
    monkeypatch.setattr(mod, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(mod, '_now_dt', lambda: wall[0])

    j1 = send('claim').json['data']
    assert j1['start'] == j1['end'] == '2026-12-31'
    assert send('empty', job=j1['job']).status_code == 200

    # 1 月 2 日 00:00 先查前一天 2027-01-01，随后限速后自动滚动回查最近 7 天区间（覆盖 2026-12-31！）
    clock[0] += 300.0
    wall[0] = datetime(2027, 1, 2, 0, 0, 3)
    j2 = send('claim').json['data']
    assert j2['start'] == j2['end'] == '2027-01-01'
    assert send('empty', job=j2['job']).status_code == 200

    # 推进限速冷却，自动触发最近 7 天滚动回查，覆盖 2026-12-31 的跨夜完成单
    clock[0] += 120.0
    wall[0] = datetime(2027, 1, 2, 0, 2, 5)
    backfill = send('claim').json['data']
    assert backfill['state'] == 'reading'
    assert backfill['start'] <= '2026-12-31' <= backfill['end']

    overnight = _row(111, 用车时间='2026-12-31 23:30:00', 完成时间='2027-01-01 00:30:00', **{'实付金额(元)': 188.00})
    chk = dict(expected=overnight['订单号'], completed=overnight['订单号'] + ':18800', orders=_order_entry(overnight))
    assert send('compare', job=backfill['job'], **chk).json['data']['state'] == 'missing'
    assert send('authorize', job=backfill['job'], prior='0', **chk).json['data']['state'] == 'export'
    assert send('download', job=backfill['job']).json['data']['state'] == 'download'
    assert send('file', job=backfill['job'], file=_file([overnight])).status_code == 200

    info = send('inspect', 'sales').json['data']
    assert info.get('overdue_unfinished_count', 0) >= 1
    with w.app.app_context():
        assert HllWaybill.query.filter_by(waybill=overnight['订单号'], status='已完成').count() == 1


def test_hll04_blank_initial_page_queries_history():
    """HLL-04：官网默认日期列表为空时仍可查询指定历史日期，企业不符仍拒绝。"""
    js = r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const code = fs.readFileSync('tools/hll_browser/portal.js', 'utf8');
for (const variant of ['blank', 'wrong', 'correct']) {
    const scope = '123', posts = [];
    let onReady, onCommand, queries = 0;
    const visible = {getClientRects() { return [1]; }};
    const table = {...visible, innerText: '企业ID 订单号', querySelectorAll(s) {
        if (s === 'th') return [{innerText: '企业ID'}, {innerText: '订单号'}];
        if (s === 'tbody tr.ant-table-row') return variant === 'blank' ? [] : [{...visible, cells: [{innerText: variant === 'wrong' ? '456' : scope}]}];
        return [];
    }};
    const port = {onMessage: {addListener(fn) { onCommand = fn; }}, postMessage(m) { posts.push(m); }, onDisconnect: {addListener() {}}};
    const ctx = {
        chrome: {runtime: {onMessage: {addListener(fn) { onReady = fn; }}, connect() { return port; }}},
        window: {addEventListener() {}, removeEventListener() {}},
        document: {
            body: {innerText: '企业ID 123 广东惠电'},
            querySelectorAll(s) { return s === 'table' ? [table] : s === '#useCarTimeRange' ? [visible] : []; }
        },
        location: {href: 'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list', origin: 'https://bfe-epc-web-v.huolala.cn'},
        clearInterval, setInterval() { return 1; },
        startBrowserExport(company, start, end) {
            queries++;
            assert.equal(company, scope);
            assert.equal(start, '2026-12-14');
            assert.equal(end, '2026-12-14');
            return false;
        }
    };
    vm.runInNewContext(code, ctx);
    onReady({type: 'ready'}, {}, () => {});
    onCommand({type: 'read', scope, start: '2026-12-14', end: '2026-12-14', relay: true});
    if (variant === 'wrong') {
        assert.equal(queries, 0);
        assert.equal(posts[0].reason, 'company');
    } else {
        assert.equal(queries, 1, variant + ' must query target date');
    }
}
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)


def test_hll05_unknown_batch_resolved_by_import_or_admin(relay):
    """HLL-05：人工补导覆盖范围后自动核销旧结果未知批次；管理员也可填原因核对解除并保留原记录。"""
    from models import HllImport

    send, users, _ = relay
    j1 = _begin(send)
    assert _stage(send, j1, 'authorize', **CHECK).json['data']['state'] == 'export'
    assert send('stop', reason='unknown', **j1).status_code == 200

    # 人工补导覆盖 2026-12-01..2026-12-30 的官方文件后，自动核销原结果未知批次
    r_start = _row(0, 用车时间='2026-12-01 09:00:00', 完成时间='2026-12-01 10:00:00')
    r_end = _row(1, 用车时间='2026-12-30 09:00:00', 完成时间='2026-12-30 10:00:00')
    assert _commit(users['warehouse'], _file([r_start, r_end]))['added'] == 2

    j2 = _begin(send)
    r_new = _row(8, 用车时间='2026-12-15 09:00:00', 完成时间='2026-12-15 10:00:00')
    data = dict(expected=r_new['订单号'], completed=r_new['订单号'] + ':19922', orders=_order_entry(r_new))
    assert _stage(send, j2, 'compare', **data).json['data']['state'] == 'missing'
    assert _stage(send, j2, 'authorize', prior='0', **data).json['data']['state'] == 'export'
    with w.app.app_context():
        old_batch = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.asc()).first()
        assert old_batch.stats['outcome'] == '已核对解除'
        assert old_batch.stats.get('resolved_by_batch')

    # 再造一条结果未知批次，测试管理员人工核对解除接口（保留原始记录与处理人/时间/原因）
    assert send('stop', reason='unknown', **j2).status_code == 200
    with w.app.app_context():
        u_batch = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.desc()).first()
        assert u_batch.stats['outcome'] == '结果未知'
        bid = u_batch.id
    resolve_url = f'{VIEW}/history/{bid}/resolve'
    assert users['sales'].post(resolve_url, json={'reason': '已核对官网无导出'}).status_code == 403
    assert users['admin'].post(resolve_url, json={'reason': '短'}).status_code == 400
    ok = users['admin'].post(resolve_url, json={'reason': '已核对官网导出记录确认该批次未生成文件'})
    assert ok.status_code == 200
    with w.app.app_context():
        resolved = w.db.session.get(HllImport, bid)
        assert resolved.stats['outcome'] == '已核对解除'
        assert resolved.stats['resolved_reason'] == '已核对官网导出记录确认该批次未生成文件'
        assert resolved.stats['resolved_by'] and resolved.stats['resolved_at']


def test_hll06_and_07_100_orders_classify_and_explicit_rejection(relay):
    """HLL-06 & HLL-07：100 单中 99 笔正常单入库、1 笔差异旧单保留原值待核对；明确拒收不残留结果未知。"""
    from models import HllImport, HllWaybill

    send, users, _ = relay
    # 预存 1 笔车牌不同的旧单 + 1 笔可正常推进的运输中旧单
    existing_diff = _row(0, 用车时间='2026-12-10 09:00:00', 完成时间='2026-12-10 10:00:00', 车牌号='粤B00001')
    existing_progress = _row(1, 用车时间='2026-12-10 11:00:00', 完成时间='', 订单状态='运输中', **{'实付金额(元)': None})
    assert _commit(users['warehouse'], _file([existing_diff, existing_progress]))['added'] == 2

    # 构造 100 笔：第 0 笔车牌变化（业务差异），第 1 笔由运输中->已完成（正常推进），其余 98 笔全新已完成订单
    batch_rows = [
        _row(0, 用车时间='2026-12-10 09:00:00', 完成时间='2026-12-10 10:00:00', 车牌号='粤B99999'),
        _row(1, 用车时间='2026-12-10 11:00:00', 完成时间='2026-12-10 12:30:00', 订单状态='已完成', **{'实付金额(元)': 199.22}),
    ] + [
        _row(i, 用车时间='2026-12-12 09:00:00', 完成时间='2026-12-12 10:00:00', **{'实付金额(元)': 100.00})
        for i in range(2, 100)
    ]
    payload = dict(
        expected=','.join(r['订单号'] for r in batch_rows),
        completed=','.join(f"{r['订单号']}:{int(round(r['实付金额(元)'] * 100))}" for r in batch_rows),
        orders=','.join(_order_entry(r) for r in batch_rows),
    )

    j = _begin(send)
    assert _stage(send, j, 'compare', **payload).json['data']['state'] == 'missing'
    assert _stage(send, j, 'authorize', prior='0', **payload).json['data']['state'] == 'export'
    assert _stage(send, j, 'download').status_code == 200
    assert send('file', file=_file(batch_rows), **j).status_code == 200
    fin = send('finish', 'sales', **j)
    assert fin.status_code == 200
    data = fin.json['data']
    assert data['added'] == 98 and data['updated'] == 1 and data['review'] == 1
    assert data['outcome'] == '部分完成'
    with w.app.app_context():
        assert HllWaybill.query.count() == 100
        kept_diff = HllWaybill.query.filter_by(waybill=existing_diff['订单号']).one()
        assert kept_diff.plate == '粤B00001' and kept_diff.details.get('_hll_review') is True
        progressed = HllWaybill.query.filter_by(waybill=existing_progress['订单号']).one()
        assert progressed.status == '已完成' and float(progressed.paid) == 199.22

    # HLL-07：全批文件金额篡改明确拒绝入库时，批次不再停留「结果未知」
    j2 = _begin(send)
    r_bad = _row(200, 用车时间='2026-12-18 09:00:00', 完成时间='2026-12-18 10:00:00', **{'实付金额(元)': 50.00})
    p2 = dict(expected=r_bad['订单号'], completed=r_bad['订单号'] + ':5000', orders=_order_entry(r_bad))
    assert _stage(send, j2, 'compare', **p2).json['data']['state'] == 'missing'
    assert _stage(send, j2, 'authorize', prior='0', **p2).json['data']['state'] == 'export'
    assert _stage(send, j2, 'download').status_code == 200
    assert send('file', file=_file([dict(r_bad, **{'实付金额(元)': 88.00})]), **j2).status_code == 200
    assert send('finish', 'sales', **j2).status_code in (400, 409)
    with w.app.app_context():
        latest = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.desc()).first()
        assert latest.stats['outcome'] != '结果未知'
        assert latest.stats['outcome'] in ('同步失败', '待核对')


def test_hll08_status_change_detected_by_compare(relay):
    """HLL-08：已保存的已完成订单在官网变为已取消时，compare 绝不返回 current。"""
    send, users, _ = relay
    r0 = _row(0, 用车时间='2026-12-14 09:00:00', 完成时间='2026-12-14 10:00:00', 订单状态='已完成')
    r1 = _row(1, 用车时间='2026-12-14 11:00:00', 完成时间='2026-12-14 12:00:00', 订单状态='已完成')
    assert _commit(users['warehouse'], _file([r0, r1]))['added'] == 2

    j = _begin(send)
    r1_cancelled = dict(r1, 订单状态='已取消')
    resp = _stage(
        send, j, 'compare',
        expected=f"{r0['订单号']},{r1['订单号']}",
        completed=f"{r0['订单号']}:19922",
        orders=f"{_order_entry(r0)},{_order_entry(r1_cancelled)}",
    )
    assert resp.json['data']['state'] == 'missing'


def test_hll09_pickup_date_change_detected_by_compare(relay):
    """HLL-09：同查询范围内同单号同金额但用车日期变化时，compare 绝不返回 current。"""
    send, users, _ = relay
    r0 = _row(0, 用车时间='2026-12-06 11:00:00', 完成时间='2026-12-06 12:00:00')
    assert _commit(users['warehouse'], _file([r0]))['added'] == 1

    j = _begin(send)
    r0_shifted = dict(r0, 用车时间='2026-12-07 11:00:00')
    resp = _stage(
        send, j, 'compare',
        expected=r0['订单号'],
        completed=f"{r0['订单号']}:19922",
        orders=_order_entry(r0_shifted),
    )
    assert resp.json['data']['state'] == 'missing'


def test_hll10_multidimensional_login_and_sync_status(relay):
    """HLL-10：官网登录失效后页面明确告警且不再只显绿色已连接；恢复核验后转正常。"""
    send, _, _ = relay
    j = _begin(send)
    assert send('stop', reason='login', **j).status_code == 200
    view = send('inspect', 'sales').json['data']
    assert view.get('portal_login') == 'expired', '官网登录失效必须显式暴露 portal_login=expired 而非仅 state=online'
    assert view.get('server_state') == 'online'
    assert view.get('portal_checked_at')

    # 验证前端 hll-relay.js 渲染登录失效状态不误导为纯绿灯
    js = r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const elMap = {};
const el = id => elMap[id] ??= {dataset: {}, textContent: '', className: '', hidden: false};
const panel = elMap.hllPanel = Object.assign(new EventTarget(), {
    isConnected: true, dataset: {profile: 'p', scope: '123', browserSync: '1', price: '1', paused: '0'}
});
el('hllPortal').hidden = false;
el('hllRelay').dataset = {agent: '0', url: '/relay'};
const ctx = {
    document: {getElementById: el, addEventListener() {}, hidden: false},
    window: {addEventListener() {}, location: {reload() {}}},
    FormData, setTimeout() { return 1; }, clearTimeout() {},
    WMS: {api: {post: async () => ({
        state: 'online', server_state: 'online', extension_state: 'normal',
        portal_login: 'expired', portal_checked_at: '2027-01-01 00:01:00',
        company_state: 'unverified', auto_sync: true, auto_sync_state: 'waiting_login',
        last_seen: '2027-01-01 00:01:00', last_success: '', last_result: 'login'
    })}}
};
vm.runInNewContext(fs.readFileSync('app/static/js/pages/hll-relay.js', 'utf8'), ctx);
setImmediate(() => {
    assert.match(el('hllConnection').textContent, /登录已失效/);
    assert.ok(!el('hllConnection').className.includes('text-success'));
    assert.match(el('hllConnectionDetail').textContent, /同步服务器.*货拉拉官网.*登录已失效/);
});
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)


def test_hll11_tab_reuse_and_30_rounds_no_leak():
    """HLL-11：连续 30 轮同步自动回收系统创建标签、复用登录标签、不关用户手工标签且无监听器泄漏。"""
    js = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync('tools/hll_browser/worker.js', 'utf8');
const origin = 'http://127.0.0.1:8080', portal = 'https://bfe-epc-web-v.huolala.cn';
const site = portal + '/#/order-center/order-list';
function ev() {
    const s = new Set();
    return {addListener: fn => s.add(fn), removeListener: fn => s.delete(fn),
        fire: async m => { for (const fn of [...s]) await fn(m); }, count: () => s.size};
}
function port(name, id, url) {
    const messages = [];
    return {name, sender: {tab: {id}, frameId: 0, url, origin: new URL(url).origin, documentId: 'd' + id, id: 'ext'},
        messages, postMessage: m => messages.push(m), onDisconnect: ev(), onMessage: ev(), disconnect() { this.closed = true; }};
}
(async () => {
    const runtime = {id: 'ext', onConnect: ev(), onMessage: ev(), onStartup: ev()};
    let nextId = 100;
    const openTabs = new Set([1, 2, 3]); // 1,2,3 为用户和 WMS 原有标签，绝不可关闭
    const removed = [];
    const tabs = {
        onCreated: ev(), onRemoved: ev(),
        get: async id => ({id, url: site}),
        create: async ({url}) => { const id = ++nextId; openTabs.add(id); return {id, url}; },
        update: async (id, opts) => { if (!openTabs.has(id)) throw Error('missing'); return {id, ...opts}; },
        remove: async id => { assert.ok(id >= 100, 'must not close user tab'); openTabs.delete(id); removed.push(id); await tabs.onRemoved.fire(id); },
        sendMessage: async () => ({})
    };
    const onBeforeRequest = ev();
    const ctx = {
        chrome: {runtime, tabs, webRequest: {onBeforeRequest}},
        URL, AbortController, btoa, setTimeout, clearTimeout, setInterval, clearInterval,
        fetch: async () => new Response(new Uint8Array([80, 75, 3, 4, 1]))
    };
    vm.runInNewContext(src, ctx);

    for (let round = 0; round < 30; round++) {
        const wms = port('wms', 3, origin + '/sales/shipments/hll');
        await runtime.onConnect.fire(wms);
        await wms.onMessage.fire({type: 'begin', relay: true, scope: '123', start: '2026-12-14', end: '2026-12-14'});
        const tabId = [...openTabs].find(id => id >= 100);
        const hll = port('portal', tabId, site);
        await runtime.onConnect.fire(hll);
        await hll.onMessage.fire({type: 'stop', empty: true, message: '无订单'});
        await new Promise(r => setImmediate(r));
    }
    assert.deepEqual([...openTabs].sort((a, b) => a - b), [1, 2, 3], 'all 30 temp portal tabs must be reclaimed');
    assert.equal(removed.length, 30);
    assert.equal(onBeforeRequest.count(), 0);
    assert.equal(tabs.onCreated.count(), 0);
})().catch(e => { process.stderr.write(String(e.stack)); process.exit(1); });
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=30)


def test_hll12_export_history_pagination_integrity():
    """HLL-12：导出记录弹窗存在多页分页时须完整核对或分页异常安全停止，禁止盲目只读第 1 页。"""
    js = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const code = fs.readFileSync('tools/shipment_browser/hll-export.js', 'utf8');
for (const mode of ['paginated_incomplete', 'paginated_complete']) {
    let now = Date.parse('2026-12-14T08:00:00+08:00'), open = false, hPage = 1, exports = 0, queried = false;
    const el = (innerText='', props={}) => ({
        getClientRects: () => [1], classList: {contains: () => false}, focus() {}, dispatchEvent() {},
        click() {}, innerText, querySelectorAll() { return []; }, ...props
    });
    const btn = (label, click) => el(label, {click});
    const row = (...vals) => el('', {cells: vals.map(v => el(v)), querySelectorAll: s => s === 'button' ? [btn('下载', () => {})] : []});
    const oldP1 = row('2026-12-14 07:00:00', '已完成');
    const oldP2 = row('2026-12-14 06:00:00', '导出中'); // 第 2 页存在处理中任务！
    let fresh = [];
    const modal = el('导出记录 导出时间 状态 共 2 条', {
        querySelectorAll(s) {
            if (s === 'th') return ['导出时间', '状态', '操作'].map(v => el(v));
            if (s === 'tbody tr.ant-table-row') return hPage === 1 ? [...fresh, oldP1] : [oldP2];
            if (s === '.ant-pagination-total-text') return [el(mode === 'paginated_incomplete' ? '共 5 条' : '共 ' + (2 + fresh.length) + ' 条')];
            if (s === 'li.ant-pagination-item-active') return [el(String(hPage), {title: String(hPage)})];
            if (s === 'li[title="下一页"]') return [el('', {
                classList: {contains: c => c === 'ant-pagination-disabled' && hPage === 2},
                click() { if (hPage === 1) hPage = 2; }
            })];
            if (s === 'li[title="上一页"]') return [el('', {
                classList: {contains: c => c === 'ant-pagination-disabled' && hPage === 1},
                click() { if (hPage === 2) hPage = 1; }
            })];
            if (s === 'button[aria-label="Close"]') return [btn('', () => { open = false; })];
            return [];
        }
    });
    const table = el('企业ID 订单号 用车时间', {
        closest: () => null,
        querySelectorAll(s) {
            if (s === 'th') return ['企业ID', '订单号', '用车时间', '订单状态', '实付金额（元）'].map(v => el(v));
            if (s === 'tbody tr.ant-table-row') return queried
                ? [row('321', '1234567890000000001', '2026-12-14 12:00:00', '已完成', '9.99')]
                : [row('321', '1234567890000000099', '2026-12-14 10:00:00', '已完成', '1.00')];
            return [];
        }
    });
    const inputs = [el('', {value: '2026-12-14'}), el('', {value: '2026-12-14'})];
    const range = el('', {querySelectorAll: s => s === 'input' ? inputs : []});
    const document = {
        querySelector(s) {
            if (s === '#useCarTimeRange') return {closest: () => range};
            if (s === 'input[type=radio]:checked') return {closest: () => el('发货单')};
            return {value: ''};
        },
        querySelectorAll(s) {
            if (s === 'button') return [
                btn('重置', () => {}), btn('查询', () => { queried = true; }),
                btn('导出记录', () => { hPage = 1; open = true; }),
                btn('导出', () => { exports++; fresh = [row('2026-12-14 08:00:05', '已完成')]; })
            ];
            if (s === '[role=dialog]') return open ? [modal] : [];
            if (s === '[role=tab][aria-selected=true]') return [el('同城货运')];
            if (s === '.ant-picker-content' || s.startsWith('td.ant-picker-cell-in-view')) return [el()];
            if (s === 'table') return [table];
            if (s === 'li.ant-pagination-item-active') return [el('1', {title: '1'})];
            if (s === '.ant-pagination-total-text') return [el('共 1 条')];
            if (s === 'li[title="下一页"]') return [el('', {classList: {contains: () => true}})];
            return [];
        }
    };
    const window = {addEventListener() {}};
    const ctx = {window, document, location: {href: 'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list'},
        Date: class extends Date { static now() { return now; } },
        MouseEvent: class { constructor(t, i={}) { this.type = t; Object.assign(this, i); } },
        setTimeout: (fn, ms) => { now += ms; queueMicrotask(fn); }};
    const start = vm.runInNewContext(code, ctx);
    assert.equal(start('321', '2026-12-14', '2026-12-14', false, true, true, true), true);
    setImmediate(async () => {
        const task = window.wmsHllTask;
        for (let i = 0; i < 20 && !task.compareReady && !task.error; i++) await new Promise(r => setImmediate(r));
        assert.equal(task.compareReady, true, 'compareReady should be true, err=' + task.error);
        task.checkHistory();
        for (let i = 0; i < 40 && task.prior === undefined && !task.error; i++) await new Promise(r => setImmediate(r));
        if (mode === 'paginated_incomplete') {
            assert.ok(task.error && task.code === 'owner_unknown', 'must stop when pagination total does not match');
        } else {
            // 第 2 页有一条「导出中」必须被识别，prior 必须为 1 而不能误判为 0！
            assert.equal(task.prior, 1, 'must read page 2 pending export record, err=' + task.error);
            assert.equal(hPage, 1, 'must return to page 1 after full pagination check');
        }
    });
}
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)


def test_auto_sync_enabled(relay, monkeypatch):
    from services.hll_auto_schedule import auto_sync_enabled
    monkeypatch.setenv('WMS_HLL_AUTO_SYNC', '1')
    with w.app.app_context():
        assert auto_sync_enabled() is True
    monkeypatch.setenv('WMS_HLL_AUTO_SYNC', '0')
    with w.app.app_context():
        assert auto_sync_enabled() is False


def test_load_auto_state(relay):
    from services.hll_auto_schedule import load_auto_state
    with w.app.app_context():
        rec = load_auto_state('UNIT_LOAD')
        assert rec['auto_state'] == 'idle' and rec['checked_days'] == []


def test_save_auto_state(relay):
    from services.hll_auto_schedule import load_auto_state, save_auto_state
    with w.app.app_context():
        rec = load_auto_state('UNIT_SAVE')
        rec['checked_days'] = ['2026-12-10']
        save_auto_state('UNIT_SAVE', rec)
        assert load_auto_state('UNIT_SAVE')['checked_days'] == ['2026-12-10']


def test_has_unresolved_unknown(relay):
    from models import HllImport
    from services.hll_auto_schedule import has_unresolved_unknown
    with w.app.app_context():
        assert has_unresolved_unknown('UNIT_UNK', '2026-12-18', '2026-12-18') is False
        w.db.session.add(HllImport(
            scope='UNIT_UNK', source='浏览器同步', operator_id=1, created=datetime(2026, 12, 18, 12, 0, 0),
            stats={'outcome': '结果未知', 'start': '2026-12-18', 'end': '2026-12-18'},
        ))
        w.db.session.commit()
        assert has_unresolved_unknown('UNIT_UNK', '2026-12-18', '2026-12-18') is True


def test_overdue_unfinished_count(relay):
    from datetime import date
    from services.hll_auto_schedule import overdue_unfinished_count
    with w.app.app_context():
        assert overdue_unfinished_count('UNIT_OVERDUE', date(2026, 12, 20)) == 0


def test_pick_next_auto_range(relay, monkeypatch):
    from services.hll_auto_schedule import pick_next_auto_range
    monkeypatch.setenv('WMS_HLL_AUTO_SYNC', '1')
    with w.app.app_context():
        picked, kind = pick_next_auto_range('UNIT_PICK', datetime(2026, 12, 20, 1, 0, 0))
        assert kind == 'daily' and str(picked[0]) == '2026-12-19'


def test_mark_auto_dispatched(relay):
    from services.hll_auto_schedule import load_auto_state, mark_auto_dispatched
    with w.app.app_context():
        mark_auto_dispatched('UNIT_DISP', datetime(2026, 12, 20, 1, 0, 0))
        assert load_auto_state('UNIT_DISP')['auto_state'] == 'running'


def test_record_portal_check(relay):
    from services.hll_auto_schedule import load_auto_state, record_portal_check
    with w.app.app_context():
        record_portal_check('UNIT_PORTAL', datetime(2026, 12, 20, 1, 0, 0), login_state='logged_in', company_state='verified')
        rec = load_auto_state('UNIT_PORTAL')
        assert rec['portal_login'] == 'logged_in' and rec['company_state'] == 'verified'


def test_record_auto_outcome(relay):
    from datetime import date
    from services.hll_auto_schedule import load_auto_state, record_auto_outcome
    with w.app.app_context():
        record_auto_outcome('UNIT_OUT', {'start': date(2026, 12, 19), 'auto_kind': 'daily'}, 'empty', datetime(2026, 12, 20, 1, 0, 0))
        assert '2026-12-19' in load_auto_state('UNIT_OUT')['checked_days']


def test_resolve_covered_unknown_batches(relay):
    from models import HllImport
    from services.hll_auto_schedule import has_unresolved_unknown, resolve_covered_unknown_batches
    with w.app.app_context():
        # 缺少原始订单清单的历史未知批次不得自动解除
        w.db.session.add(HllImport(
            scope='UNIT_RES_NO_LIST', source='浏览器同步', operator_id=1, created=datetime(2026, 12, 18, 12, 0, 0),
            stats={'outcome': '结果未知', 'start': '2026-12-18', 'end': '2026-12-18'},
        ))
        # 带完整原始订单清单且全部覆盖才可解除
        w.db.session.add(HllImport(
            scope='UNIT_RES', source='浏览器同步', operator_id=1, created=datetime(2026, 12, 18, 12, 0, 0),
            stats={
                'outcome': '结果未知', 'start': '2026-12-18', 'end': '2026-12-18',
                'expected_ids': ['3660000000000000099'], 'completed_cents': {},
            },
        ))
        w.db.session.commit()
        assert resolve_covered_unknown_batches(
            'UNIT_RES_NO_LIST', '2026-12-18', '2026-12-18', actor_name='admin', reason='单元验证',
            imported_ids={'3660000000000000099'},
        ) == 0
        cleared = resolve_covered_unknown_batches(
            'UNIT_RES', '2026-12-18', '2026-12-18', actor_name='admin', reason='单元验证核销',
            imported_ids={'3660000000000000099'},
        )
        w.db.session.commit()
        assert cleared == 1 and has_unresolved_unknown('UNIT_RES', '2026-12-18', '2026-12-18') is False


def test_effective_portal_login(relay):
    from services.hll_auto_schedule import effective_portal_login
    rec = {'portal_login': 'logged_in', 'portal_checked_at': '2026-12-20 00:00:00'}
    assert effective_portal_login(rec, datetime(2026, 12, 20, 0, 10, 0)) == 'logged_in'
    assert effective_portal_login(rec, datetime(2026, 12, 20, 0, 45, 0)) == 'unverified'


def test_update_tracked_unfinished(relay):
    from services.hll_auto_schedule import load_auto_state, update_tracked_unfinished
    with w.app.app_context():
        n = update_tracked_unfinished(
            'UNIT_TRK', '2026-12-10', '2026-12-10',
            {'3660000000000000001': ('运输中', None, '2026-12-10 10:00:00')},
            datetime(2026, 12, 11, 0, 0, 0),
        )
        assert n == 1 and '3660000000000000001' in load_auto_state('UNIT_TRK')['tracked_unfinished']


def test_review01_unknown_batch_requires_full_order_and_amount_reconciliation(relay):
    """复审 #01：人工补导仅覆盖日期首尾、缺单或差 0.01 元均不得解除原结果未知批次；全量一致才解除。"""
    from models import HllImport

    send, users, _ = relay
    r0 = _row(0, 用车时间='2026-12-01 09:00:00', 完成时间='2026-12-01 10:00:00', **{'实付金额(元)': 100.00})
    r1 = _row(1, 用车时间='2026-12-15 09:00:00', 完成时间='2026-12-15 10:00:00', **{'实付金额(元)': 200.00})
    r2 = _row(2, 用车时间='2026-12-30 09:00:00', 完成时间='2026-12-30 10:00:00', **{'实付金额(元)': 300.00})
    chk = dict(
        expected=f"{r0['订单号']},{r1['订单号']},{r2['订单号']}",
        completed=f"{r0['订单号']}:10000,{r1['订单号']}:20000,{r2['订单号']}:30000",
        orders=f"{_order_entry(r0)},{_order_entry(r1)},{_order_entry(r2)}",
        prior='0',
    )
    j1 = _begin(send)
    assert _stage(send, j1, 'authorize', **chk).json['data']['state'] == 'export'
    assert send('stop', reason='unknown', **j1).status_code == 200

    # 仅手工补导首尾 2 笔覆盖 12-01..12-30，缺少中间 r1 -> 绝不能解除原 3 单未知批次！
    assert _commit(users['warehouse'], _file([r0, r2]))['added'] == 2
    with w.app.app_context():
        orig = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.asc()).first()
        assert orig.stats['outcome'] == '结果未知', '缺单时绝不能仅凭日期覆盖解除未知批次'

    # 尝试再同步仍须被阻塞
    j_blocked = _begin(send)
    assert _stage(send, j_blocked, 'authorize', **chk).json['data']['state'] == 'history'

    # 补导中间 r1 但实付金额差 0.01 元 -> 仍绝不能解除！
    r1_wrong = dict(r1, **{'实付金额(元)': 200.01})
    assert _commit(users['warehouse'], _file([r0, r1_wrong, r2]))['added'] == 1
    with w.app.app_context():
        orig = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.asc()).first()
        assert orig.stats['outcome'] == '结果未知', '实付差 0.01 元时绝不能解除未知批次'

    # 补导完整 3 单且确认更新 r1 为正确实付 200.00 -> 核对全量一致后才自动解除！
    assert _commit(users['warehouse'], _file([r0, r1, r2]), confirm_changes='1')['updated'] == 1
    with w.app.app_context():
        orig = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.asc()).first()
        assert orig.stats['outcome'] == '已核对解除'


def test_review02_pending_review_batch_not_reexported_next_round(relay, monkeypatch):
    """复审 #02：待核对批次在下一轮自动调度绝不被自动解除并重复导出，须管理员核对解除后恢复。"""
    import services.hll_relay as mod
    from models import HllImport

    send, users, _ = relay
    # 预先存入一笔旧单，制造 2026-12-14 自动同步时全批差异 -> 「待核对」
    old_row = _row(30, 用车时间='2026-12-14 09:00:00', 完成时间='2026-12-14 10:00:00', 车牌号='粤B11111', **{'实付金额(元)': 99.00})
    assert _commit(users['warehouse'], _file([old_row]))['added'] == 1

    clock = [100.0]
    wall = [datetime(2026, 12, 15, 0, 0, 2)]
    monkeypatch.setattr(mod, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(mod, '_now_dt', lambda: wall[0])

    job = send('claim').json['data']
    assert job['state'] == 'reading' and job['start'] == '2026-12-14'
    # 模拟官网同单号但状态由已完成被调整为运输中（或其他差异触发 compare->missing 后下载文件全批差异拒收为「待核对」）
    diff_row = dict(old_row, 用车时间='2026-12-14 09:05:00', 车牌号='粤B22222')
    chk = dict(expected=diff_row['订单号'], completed=diff_row['订单号'] + ':9900', orders=_order_entry(diff_row))
    assert send('compare', job=job['job'], **chk).json['data']['state'] == 'missing'
    assert send('authorize', job=job['job'], prior='0', **chk).json['data']['state'] == 'export'
    assert send('download', job=job['job']).json['data']['state'] == 'download'
    assert send('file', job=job['job'], file=_file([diff_row])).status_code == 409

    with w.app.app_context():
        pending = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.desc()).first()
        assert pending.stats['outcome'] == '待核对'
        pending_id = pending.id

    # 下一轮、下下轮调度绝不能自动重置 needs_review 并重新派发重复导出！
    for delta in (120, 600, 3600):
        clock[0] += delta
        wall[0] = datetime(2026, 12, 15, 1, 30, 0)
        assert send('claim').json['data'] == {'state': 'online'}, '待核对批次不得在下一轮自动重导'

    # 管理员填原因核对解除后，方可恢复自动调度
    assert users['admin'].post(
        f'{VIEW}/history/{pending_id}/resolve', json={'reason': '已人工核对差异原因确认可继续'}
    ).status_code == 200
    clock[0] += 120.0
    wall[0] = datetime(2026, 12, 15, 2, 0, 0)
    resumed = send('claim').json['data']
    assert resumed['state'] == 'reading' and resumed['start'] == '2026-12-14'


def test_review03_final_import_rejects_status_or_pickup_mismatch(relay):
    """复审 #03：官网逐单状态、用车时间必须保留到最终文件入库核验，文件被篡改或口径漂移时整批拒绝。"""
    from models import HllImport, HllWaybill

    send, _, _ = relay
    portal_row = _row(40, 用车时间='2026-12-14 09:00:00', 完成时间='2026-12-14 10:00:00', **{'实付金额(元)': 150.00})
    chk = dict(expected=portal_row['订单号'], completed=portal_row['订单号'] + ':15000', orders=_order_entry(portal_row))
    j = _begin(send)
    assert _stage(send, j, 'compare', **chk).json['data']['state'] == 'missing'
    assert _stage(send, j, 'authorize', prior='0', **chk).json['data']['state'] == 'export'
    assert _stage(send, j, 'download').status_code == 200

    # 两种用车时间都早于 10:00 完成，避免因时间先后错误而误过。
    shifted_excel = dict(portal_row, 用车时间='2026-12-14 09:30:00')
    assert send('file', file=_file([shifted_excel]), **j).status_code == 200
    res = send('finish', 'sales', **j)
    assert res.status_code == 409
    with w.app.app_context():
        assert HllWaybill.query.count() == 0
        latest = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.desc()).first()
        assert latest.stats['outcome'] == '同步失败'


def test_review04_multipage_11_records_full_download_and_verify():
    """复审 #04：导出记录 11 条（2 页每页 10 条、无任务编号）下载前后全分页核对并成功点击下载。"""
    js = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const code = fs.readFileSync('tools/shipment_browser/hll-export.js', 'utf8');
let now = Date.parse('2026-12-14T08:00:00+08:00'), open = false, hPage = 1, queried = false, dlClicks = 0, viewShown = false, freshTime = '';
const fmtNow = ms => {
    const d = new Date(ms + 8 * 3600 * 1000);
    return d.toISOString().slice(0, 19).replace('T', ' ');
};
const el = (innerText='', props={}) => ({
    getClientRects: () => [1], classList: {contains: () => false}, closest: () => null, focus() {}, dispatchEvent() {},
    click() {}, innerText, querySelectorAll() { return []; }, ...props
});
const btn = (label, click) => el(label, {click});
const makeRec = (time, state, isNew=false) => el('', {
    cells: [el(time), el(state)],
    querySelectorAll: s => s === 'button' ? [btn('下载', () => { if (isNew) dlClicks++; })] : []
});
// 预先存在 11 条已完成历史记录（每页 10 条 -> 第 1 页 10 条，第 2 页 1 条）
const allOld = Array.from({length: 11}, (_, i) =>
    makeRec(`2026-12-14 07:${String(50 - i).padStart(2, '0')}:00`, '已完成')
);
let allNow = [...allOld];
const modal = el('导出记录 导出时间 状态', {
    querySelectorAll(s) {
        if (s === 'th') return ['导出时间', '状态', '操作'].map(v => el(v));
        if (s === 'tbody tr.ant-table-row') {
            // 每次翻页返回新 DOM 行集合，真实模拟前端重渲染
            const slice = hPage === 1 ? allNow.slice(0, 10) : allNow.slice(10);
            return slice.map(r => makeRec(r.cells[0].innerText, r.cells[1].innerText, freshTime && r.cells[0].innerText === freshTime));
        }
        if (s === '.ant-pagination-total-text') return [el(`共 ${allNow.length} 条`)];
        if (s === 'li.ant-pagination-item-active') return [el(String(hPage), {title: String(hPage)})];
        if (s === 'li[title="下一页"]') return [el('', {
            classList: {contains: c => c === 'ant-pagination-disabled' && hPage === 2},
            click() { if (hPage === 1) hPage = 2; }
        })];
        if (s === 'li[title="上一页"]') return [el('', {
            classList: {contains: c => c === 'ant-pagination-disabled' && hPage === 1},
            click() { if (hPage === 2) hPage = 1; }
        })];
        if (s === 'button[aria-label="Close"]') return [btn('', () => { open = false; })];
        return [];
    }
});
const orderRow = (...vals) => el('', {cells: vals.map(v => el(v))});
const table = el('企业ID 订单号 用车时间', {
    closest: () => null,
    querySelectorAll(s) {
        if (s === 'th') return ['企业ID', '订单号', '用车时间', '订单状态', '实付金额（元）'].map(v => el(v));
        if (s === 'tbody tr.ant-table-row') return queried
            ? [orderRow('321', '1234567890000000001', '2026-12-14 12:00:00', '已完成', '9.99')]
            : [orderRow('321', '1234567890000000099', '2026-12-14 10:00:00', '已完成', '1.00')];
        return [];
    }
});
const inputs = [el('', {value: '2026-12-14'}), el('', {value: '2026-12-14'})];
const range = el('', {querySelectorAll: s => s === 'input' ? inputs : []});
const document = {
    querySelector(s) {
        if (s === '#useCarTimeRange') return {closest: () => range};
        if (s === 'input[type=radio]:checked') return {closest: () => el('发货单')};
        return {value: ''};
    },
    querySelectorAll(s) {
        if (s === 'button') {
            const list = [
                btn('重置', () => {}), btn('查询', () => { queried = true; }),
                btn('导出记录', () => { hPage = 1; open = true; }),
                btn('导出', () => {
                    viewShown = true;
                    freshTime = fmtNow(now + 1000);
                    allNow = [makeRec(freshTime, '已完成', true), ...allOld];
                })
            ];
            if (viewShown) list.push(btn('查看导出记录', () => { hPage = 1; open = true; }));
            return list;
        }
        if (s === '[role=dialog]') return open ? [modal] : [];
        if (s === '[role=tab][aria-selected=true]') return [el('同城货运')];
        if (s === '.ant-picker-content' || s.startsWith('td.ant-picker-cell-in-view')) return [el()];
        if (s === 'table') return [table];
        if (s === 'li.ant-pagination-item-active') return [el('1', {title: '1'})];
        if (s === '.ant-pagination-total-text') return [el('共 1 条')];
        if (s === 'li[title="下一页"]') return [el('', {classList: {contains: () => true}})];
        return [];
    }
};
const window = {addEventListener() {}};
const ctx = {window, document, location: {href: 'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list'},
    Date: class extends Date { static now() { return now; } },
    MouseEvent: class { constructor(t, i={}) { this.type = t; Object.assign(this, i); } },
    setTimeout: (fn, ms) => { now += ms; queueMicrotask(fn); }};
const start = vm.runInNewContext(code, ctx);
assert.equal(start('321', '2026-12-14', '2026-12-14', false, true, true, true), true);
(async () => {
    const waitTick = async (cond, n=60) => { for (let i=0; i<n && !cond(); i++) await new Promise(r => setImmediate(r)); };
    const task = window.wmsHllTask;
    await waitTick(() => task.compareReady || task.error);
    assert.equal(task.compareReady, true);
    task.checkHistory();
    await waitTick(() => task.readyCount || task.error);
    assert.equal(task.prior, 0);
    assert.equal(task.reviewExport(), true);
    await waitTick(() => task.canCreate || task.error);
    assert.equal(task.createExport(), true);
    await waitTick(() => task.download || task.error);
    assert.equal(task.ownerVerified, true, '11+1 条 2 页无编号唯一新增必须归属验证通过');
    let hooks = [];
    const ok = task.downloadVerified
        ? await task.downloadVerified(() => hooks.push('start'), () => hooks.push('end'))
        : task.download();
    assert.equal(ok, true, '多页下载前全量校验并点击下载必须成功');
    assert.equal(typeof task.downloadVerified, 'function', '多页必须提供完整分页下载入口');
    assert.deepEqual(hooks, ['start', 'end']);
    assert.equal(dlClicks, 1, '必须点击活 DOM 新记录下载按钮 1 次');
    assert.equal(await task.verifyDownloadVerified(), true, '多页下载后全量校验必须通过');
})().catch(e => { process.stderr.write(String(e.stack)); process.exit(1); });
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)


def test_review05_overdue_over_7days_unimported_in_transit_tracked(relay, monkeypatch):
    """复审 #05：超过 7 天才完成且此前从未入库的在途订单，须被持续追踪并在第 10 天自动捕获同步。"""
    import services.hll_relay as mod
    from models import HllWaybill

    send, _, _ = relay
    clock = [100.0]
    wall = [datetime(2027, 1, 1, 0, 0, 5)]
    monkeypatch.setattr(mod, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(mod, '_now_dt', lambda: wall[0])

    # 1 月 1 日 00:00 查 2026-12-31：仅有 1 笔「运输中」订单，从未入库（HllWaybill 仍为 0）
    j1 = send('claim').json['data']
    assert j1['start'] == j1['end'] == '2026-12-31'
    in_transit = _row(55, 用车时间='2026-12-31 18:00:00', 完成时间='', 订单状态='运输中', **{'实付金额(元)': None})
    resp = send('compare', job=j1['job'], expected=in_transit['订单号'], completed='', orders=_order_entry(in_transit))
    assert resp.json['data']['state'] == 'empty'
    with w.app.app_context():
        assert HllWaybill.query.count() == 0

    # 时间推进到 1 月 10 日（已超 7 天窗口！）
    clock[0] += 500.0
    wall[0] = datetime(2027, 1, 10, 0, 0, 5)
    assert send('inspect', 'sales').json['data'].get('overdue_unfinished_count', 0) >= 1

    # 先完成昨日（01-09）与近 7 天回查（01-03..01-08）
    j_daily = send('claim').json['data']
    assert j_daily['start'] == j_daily['end'] == '2027-01-09'
    assert send('empty', job=j_daily['job']).status_code == 200
    clock[0] += 120.0
    wall[0] = datetime(2027, 1, 10, 0, 2, 10)
    j_bf = send('claim').json['data']
    assert j_bf['start'] == '2027-01-03' and j_bf['end'] == '2027-01-08'
    assert send('empty', job=j_bf['job']).status_code == 200

    # 再推进冷却 -> 必须自动派发超 7 天在途追踪回查，覆盖 2026-12-31！
    clock[0] += 120.0
    wall[0] = datetime(2027, 1, 10, 0, 4, 20)
    j_over = send('claim').json['data']
    assert j_over['state'] == 'reading' and j_over['start'] <= '2026-12-31' <= j_over['end']

    done_row = _row(55, 用车时间='2026-12-31 18:00:00', 完成时间='2027-01-09 21:00:00', 订单状态='已完成', **{'实付金额(元)': 266.00})
    chk = dict(expected=done_row['订单号'], completed=done_row['订单号'] + ':26600', orders=_order_entry(done_row))
    assert send('compare', job=j_over['job'], **chk).json['data']['state'] == 'missing'
    assert send('authorize', job=j_over['job'], prior='0', **chk).json['data']['state'] == 'export'
    assert send('download', job=j_over['job']).json['data']['state'] == 'download'
    assert send('file', job=j_over['job'], file=_file([done_row])).status_code == 200
    with w.app.app_context():
        assert HllWaybill.query.filter_by(waybill=done_row['订单号'], status='已完成').count() == 1


def test_review06_blank_page_never_trusts_body_text_as_company_id():
    """复审 #06：禁止凭 document.body.innerText 包含企业 ID 放行空表，未核验企业必须安全停止。"""
    js = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const code = fs.readFileSync('tools/shipment_browser/hll-export.js', 'utf8');
let now = Date.parse('2026-12-14T08:00:00+08:00'), spin = 0;
const el = (innerText='', props={}) => ({
    getClientRects: () => [1], classList: {contains: () => false}, closest: () => null, focus() {}, dispatchEvent() {},
    click() {}, innerText, querySelectorAll() { return []; }, ...props
});
const btn = (label, click) => el(label, {click});
const table = el('企业ID 订单号 用车时间', {
    closest: () => null,
    querySelectorAll(s) {
        if (s === 'th') return ['企业ID', '订单号', '用车时间', '订单状态', '实付金额（元）'].map(v => el(v));
        if (s === 'tbody tr.ant-table-row') return [];
        if (s === '.ant-empty-description') return [el('暂无数据')];
        return [];
    }
});
const inputs = [el('', {value: '2026-12-14'}), el('', {value: '2026-12-14'})];
const range = el('', {querySelectorAll: s => s === 'input' ? inputs : []});
const document = {
    body: {innerText: '系统公告：包含无关数字 688038784 但并非真实企业身份'},
    querySelector(s) {
        if (s === '#useCarTimeRange') return {closest: () => range};
        if (s === 'input[type=radio]:checked') return {closest: () => el('发货单')};
        return {value: ''};
    },
    querySelectorAll(s) {
        if (s === '.ant-spin-spinning') { if (spin > 0) { spin--; return [el()]; } return []; }
        if (s === 'button') return [btn('重置', () => {}), btn('查询', () => { spin = 1; })];
        if (s === '[role=tab][aria-selected=true]') return [el('同城货运')];
        if (s === '.ant-picker-content' || s.startsWith('td.ant-picker-cell-in-view')) return [el()];
        if (s === 'table') return [table];
        if (s === 'li.ant-pagination-item-active') return [el('1', {title: '1'})];
        if (s === '.ant-pagination-total-text') return [el('共 0 条')];
        if (s === 'li[title="下一页"]') return [el('', {classList: {contains: () => true}})];
        return [];
    }
};
const window = {addEventListener() {}};
const ctx = {window, document, location: {href: 'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list'},
    Date: class extends Date { static now() { return now; } },
    MouseEvent: class { constructor(t, i={}) { this.type = t; Object.assign(this, i); } },
    setTimeout: (fn, ms) => { now += ms; queueMicrotask(fn); }};
const start = vm.runInNewContext(code, ctx);
// companyVerified=false 且查询后仍为空表，尽管 body.innerText 含 688038784，绝不可确认 empty！
assert.equal(start('688038784', '2026-12-14', '2026-12-14', false, false, true, true), true);
(async () => {
    const task = window.wmsHllTask;
    for (let i=0; i<40 && !task.error && !task.empty; i++) await new Promise(r => setImmediate(r));
    assert.ok(!task.empty, '禁止凭 body.innerText 包含企业 ID 误认空表通过');
    assert.ok(task.error && task.error.includes('未核验企业身份'), '未核验企业身份的空表必须安全停止, got=' + task.error);
})().catch(e => { process.stderr.write(String(e.stack)); process.exit(1); });
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)


@pytest.mark.parametrize('fail_at', [2, 50])
def test_review07_atomic_rollback_on_2nd_and_50th_order_failure(relay, monkeypatch, fail_at):
    """复审 #07：自动入库写入第 2 笔 / 第 50 笔发生数据库异常时，先完整回滚零部分提交，再独立保存失败状态并释放占用。"""
    from sqlalchemy.exc import OperationalError
    from models import HllImport, HllWaybill

    send, _, _ = relay
    rows = [
        _row(i, 用车时间='2026-12-14 09:00:00', 完成时间='2026-12-14 10:00:00', **{'实付金额(元)': 50.00})
        for i in range(60)
    ]
    chk = dict(
        expected=','.join(r['订单号'] for r in rows),
        completed=','.join(f"{r['订单号']}:5000" for r in rows),
        orders=','.join(_order_entry(r) for r in rows),
    )
    j = _begin(send)
    assert _stage(send, j, 'compare', **chk).json['data']['state'] == 'missing'
    assert _stage(send, j, 'authorize', prior='0', **chk).json['data']['state'] == 'export'
    assert _stage(send, j, 'download').status_code == 200
    assert send('file', file=_file(rows), **j).status_code == 200

    # 故障注入：在写入第 fail_at 笔 HllWaybill 时抛出数据库异常
    orig_add = w.db.session.add
    seen = {'n': 0}

    def faulty_add(obj, *args, **kwargs):
        if isinstance(obj, HllWaybill):
            seen['n'] += 1
            if seen['n'] == fail_at:
                raise OperationalError('INSERT INTO hll_waybill', {}, Exception(f'injected failure at row {fail_at}'))
        return orig_add(obj, *args, **kwargs)

    monkeypatch.setattr(w.db.session, 'add', faulty_add)
    resp = send('finish', 'sales', **j)
    assert resp.status_code == 503

    with w.app.app_context():
        assert HllWaybill.query.count() == 0, f'第 {fail_at} 笔失败后必须完整回滚，严禁部分提交'
        latest = HllImport.query.filter_by(source='浏览器同步').order_by(HllImport.id.desc()).first()
        assert latest.stats['outcome'] == '同步失败', '事务回滚后必须在独立事务记录明确同步失败而非结果未知'
    # 中继占用必须释放，页面可恢复下次操作
    assert send('inspect', 'sales').json['data']['state'] == 'online'


def test_review08_daily_vs_backfill_ttl_retry_and_disable_switch(relay, monkeypatch):
    """复审 #08 & #10：区分昨日与回查结果、登录 30 分钟过期降级、重试与下次执行展示及 WMS_HLL_AUTO_SYNC=0 彻底禁派发。"""
    import services.hll_relay as mod

    send, _, _ = relay
    clock = [100.0]
    wall = [datetime(2026, 12, 15, 0, 0, 2)]
    monkeypatch.setattr(mod, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(mod, '_now_dt', lambda: wall[0])

    # 1. 昨日有单并同步成功
    j1 = send('claim').json['data']
    assert j1['start'] == '2026-12-14'
    r = _row(77, 用车时间='2026-12-14 09:00:00', 完成时间='2026-12-14 10:00:00', **{'实付金额(元)': 88.00})
    chk = dict(expected=r['订单号'], completed=r['订单号'] + ':8800', orders=_order_entry(r))
    assert send('compare', job=j1['job'], **chk).json['data']['state'] == 'missing'
    assert send('authorize', job=j1['job'], prior='0', **chk).json['data']['state'] == 'export'
    assert send('download', job=j1['job']).json['data']['state'] == 'download'
    assert send('file', job=j1['job'], file=_file([r])).status_code == 200

    # 2. 随后近 7 天回查无单 -> 绝不能覆盖为「昨日无订单」(auto_sync_state == 'empty')
    clock[0] += 120.0
    wall[0] = datetime(2026, 12, 15, 0, 2, 10)
    j2 = send('claim').json['data']
    assert j2['start'] == '2026-12-08' and j2['end'] == '2026-12-13'
    assert send('empty', job=j2['job']).status_code == 200
    st = send('inspect', 'sales').json['data']
    assert st.get('auto_sync_state') != 'empty', '历史回查无单绝不可误显昨日无订单'
    assert st.get('daily_state') == 'done'
    assert st.get('backfill_state') == 'empty'
    assert st.get('portal_login') == 'logged_in'

    # 3. 推进 35 分钟未核验 -> 登录态超过 30 分钟有效期必须自动降级为 unverified
    clock[0] += 20.0
    wall[0] = datetime(2026, 12, 15, 0, 38, 0)
    st_ttl = send('inspect', 'sales').json['data']
    assert st_ttl.get('portal_login') == 'unverified', '超过登录有效期必须降级为待核验'

    # 4. 次日发生查询失败 -> 显示真实 retry_count=1 及退避重试时间（而非写死明日 00:00）
    clock[0] += 20.0
    wall[0] = datetime(2026, 12, 16, 0, 0, 5)
    j3 = send('claim').json['data']
    assert send('stop', reason='query', job=j3['job']).status_code == 200
    st_retry = send('inspect', 'sales').json['data']
    assert st_retry.get('retry_count') == 1
    assert '2026-12-16 00:05' in st_retry.get('next_run', '')

    # 5. 复审 #10：WMS_HLL_AUTO_SYNC=0 彻底关闭自动调度，任何时刻上线绝不自动派发
    monkeypatch.setenv('WMS_HLL_AUTO_SYNC', '0')
    clock[0] += 600.0
    wall[0] = datetime(2026, 12, 17, 0, 0, 5)
    assert send('claim').json['data'] == {'state': 'online'}
