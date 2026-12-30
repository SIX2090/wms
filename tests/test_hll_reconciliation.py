"""货拉拉批次、失败、筛选与相邻业务的合成回归。"""
import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from tests.test_hll_enterprise import (
    COMPANY, URL, VIEW, _commit, _file, _post, _row, hll, menu_documents, shipped, soup, w,
)


@pytest.mark.parametrize('mode', ['old', 'hidden', 'unchecked'])
def test_hll_old_workbench_manual_fallback(mode):
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const elements = {}, el = name => elements[name] ??= {};
const sync = {dataset:{hll:'sync'}};
const hidden = process.argv[1] === 'hidden';
el('hllPanel').dataset = {profile:'sales', scope:'1', paused:'0', price:hidden?'0':'1'};
el('hllPanel').querySelectorAll = () => [sync];
const ctx = {document:{getElementById:el},window:{wmsHllSync:true,chrome:{webview:{addEventListener(){}}}},
    sessionStorage:{getItem(){}, removeItem(){}}};
if (hidden || process.argv[1] === 'unchecked') ctx.window.wmsHllSyncVersion = 2;
if (hidden) ctx.window.wmsHllCheck = true;
require('node:vm').runInNewContext(require('node:fs').readFileSync('app/static/js/pages/hll-enterprise.js','utf8'),ctx);
assert.equal(sync.disabled,true);
assert.equal(el('hllFile').disabled,false);
assert.match(el('loginState').textContent,hidden?/价格/:/更新/);
""", mode], cwd=Path(__file__).resolve().parents[1], check=True)


def test_hll_transfer_checks_account_and_price_again():
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const els={}, el=id=>els[id]??={};
const sync={dataset:{hll:'sync'}}, panel=el('hllPanel');
panel.dataset={price:'1', paused:'0',profile:'sales',scope:'1'};
panel.querySelectorAll=()=>[sync];
el('syncStart').value=el('syncEnd').value=el('syncEnd').max='2026-12-15';
const sent=[], session={profile:'sales',scope:'1',price:true,paused:false};
let listen;
const webview={postMessage:m=>sent.push(m),addEventListener:(type,handler)=>{listen=handler;}};
const ctx={window:{wmsHllSync:true,wmsHllSyncVersion:2,wmsHllCheck:true,wmsHllConfirmExport:true,chrome:{webview}},
    document:{getElementById:el},WMS:{api:{get:async()=>session}},crypto:require('node:crypto'),
    sessionStorage:{getItem(){},removeItem(){}},setTimeout:()=>1,clearTimeout(){}};
require('node:vm').runInNewContext(require('node:fs').readFileSync('app/static/js/pages/hll-enterprise.js','utf8'),ctx);
(async()=>{
    for (const change of [{price:false},{paused:true},{profile:'other'},{scope:'2'},{}]) {
        const before={...session};
        await sync.onclick();
        const request=sent.at(-1).split(':')[3];
        for (const challenge of ['b'.repeat(32), 'c'.repeat(32)]) {
            await listen({data:{request,check:true,carrier:'hll',challenge}});
            assert.equal(sent.at(-1),'hll-check:'+challenge+':1');
        }
        Object.assign(session,change);
        await listen({data:{request,check:true,carrier:'hll'}});
        assert.equal(sent.at(-1),'hll-check:'+request+':'+(Object.keys(change).length?'0':'1'));
        assert.equal(sync.disabled,true);
        await listen({data:{request,done:true,message:'failed'}});
        Object.assign(session,before);
    }
})().catch(e=>{console.error(e);process.exitCode=1;});
"""], cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)


def test_hll_scope_upgrade_rollback(tmp_path, monkeypatch):
    import schema_upgrade
    from sqlalchemy import create_engine

    path = tmp_path / 'synthetic.db'
    metadata = schema_upgrade.load_schema_models()
    engine = create_engine('sqlite:///' + path.as_posix())
    metadata.create_all(engine)
    engine.dispose()
    with closing(sqlite3.connect(path)) as db:
        cols = [r[1] for r in db.execute('pragma table_info(sales_shipment)')]
        assert 'hll_scope' in cols
        db.execute('ALTER TABLE sales_shipment DROP COLUMN hll_scope')
        db.execute("""INSERT INTO sales_shipment
            (request_key,version,shipped_on,carrier,waybill,origin,freight,payment,signed,remark,operator_id)
            VALUES ('synthetic',1,'2026-12-14',' 货拉拉企业版 ','3000000000000000001','甲',913.47,'月结',1,'原单',1)""")
        db.commit()
        before = db.execute("SELECT * FROM sales_shipment").fetchone()
        original = schema_upgrade.plan_schema_upgrade
        plan = original(db, metadata)
        assert plan == dict(statements=['ALTER TABLE "sales_shipment" ADD COLUMN "hll_scope" VARCHAR(32)'], blocked=[])

        def interrupt(conn, meta):
            result = original(conn, meta)
            if not result['statements']:
                raise RuntimeError('模拟 DDL 后中断')
            return result

        with monkeypatch.context() as patch:
            patch.setattr(schema_upgrade, 'plan_schema_upgrade', interrupt)
            with pytest.raises(RuntimeError, match='模拟 DDL 后中断'):
                schema_upgrade.apply_schema_upgrade(db, metadata)
        assert original(db, metadata) == plan
        assert db.execute("SELECT * FROM sales_shipment").fetchone() == before
        assert schema_upgrade.apply_schema_upgrade(db, metadata) == 1
        assert schema_upgrade.apply_schema_upgrade(db, metadata) == 0
        assert db.execute("SELECT * FROM sales_shipment").fetchone() == (*before, None)
        assert db.execute("PRAGMA integrity_check").fetchone() == ('ok',)


def test_hll_event(hll):
    from models import HllImport, HllWaybill
    client = hll[0]('warehouse')
    event = VIEW + '/event'
    cfg = client.get(VIEW + '/session').json['data']
    sample = dict(profile=cfg['profile'], scope=COMPANY, start='2026-12-01', end='2026-12-20')
    for code in ('login_cancel', 'login_expired', 'company_mismatch', 'query_failed', 'export_failed',
                 'export_unknown', 'owner_unknown', 'download_failed', 'download_timeout', 'file_invalid',
                 'network', 'cancelled', 'account_changed'):
        response = client.post(event, json=dict(sample, code=code))
        assert response.status_code == 200, code
    assert client.post(event, json=dict(sample, code='network', message='private')).status_code == 400
    assert client.post(event, json=dict(sample, code='unrecognized')).status_code == 400
    assert client.post(event, json=dict(sample, code='network', scope='101')).status_code == 403
    assert hll[0]('finance').post(event, json=dict(sample, code='network')).status_code == 403
    assert _post(client, _file([_row()]), profile='changed').status_code == 403
    with w.app.app_context():
        assert HllWaybill.query.count() == 0
        assert HllImport.query.count() == 14
        assert all('private' not in str(batch.stats) for batch in HllImport.query.all())
    body = soup(client.get(VIEW + '/history')).text
    assert all(word in body for word in ('结果未知', '已取消', '同步失败', '账号已变化', '核对导出记录'))


def test_hll_pre_export_events(hll):
    from models import HllImport, HllWaybill
    c = hll[0]('sales')
    cfg = c.get(VIEW + '/session').json['data']
    for code, outcome in (('login_network', '登录失败'), ('workbench_error', '工作台异常'),
                          ('query_cancelled', '已取消')):
        r = c.post(VIEW + '/event', json=dict(profile=cfg['profile'], scope=COMPANY, code=code))
        assert r.status_code == 200 and r.json['data']['outcome'] == outcome
        with w.app.app_context():
            stats = HllImport.query.order_by(HllImport.id.desc()).first().stats
            assert stats['errors'] == int(code != 'query_cancelled')
            assert stats['outcome'] == outcome and '结果未知' not in stats['error']
            assert '核对导出记录' not in stats['error']
            assert HllWaybill.query.count() == 0


def test_hll_event_csrf(hll, monkeypatch):
    monkeypatch.setitem(w.app.config, 'WTF_CSRF_ENABLED', True)
    c = hll[0]('sales')
    page = soup(c.get(VIEW))
    token = page.select_one('meta[name="csrf-token"]')['content']
    event = dict(scope=COMPANY, profile=page.select_one('#hllPanel')['data-profile'], code='cancelled')
    assert c.post(VIEW + '/event', json=event).status_code == 400
    assert c.post(VIEW + '/event', headers={'X-CSRFToken': token}, json=event).status_code == 200


def test_hll_conflict_history(hll, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from models import HllWaybill
    c = hll[0]('sales')
    content = _file([_row()])
    token = _post(c, content).json['data']['token']
    _commit(hll[0]('warehouse'), content)
    assert _post(c, content, token=token).status_code == 409
    assert '预览已过期' in soup(c.get(VIEW + '/history')).text
    content = _file([_row(1)])
    token = _post(c, content).json['data']['token']
    commit = w.db.session.commit
    locks = [True]

    def fail_once():
        if locks:
            locks.pop()
            raise OperationalError('busy', (), RuntimeError('database is locked'))
        return commit()

    with monkeypatch.context() as patch:
        patch.setattr(w.db.session, 'commit', fail_once)
        assert _post(c, content, token=token).status_code == 503
    assert '锁定' in soup(c.get(VIEW + '/history')).text
    with w.app.app_context():
        assert HllWaybill.query.count() == 1


def test_hll_preview_semantic_version(hll):
    from models import HllWaybill
    sales, warehouse = hll[0]('sales'), hll[0]('warehouse')
    original = _file([_row()])
    changed = _file([_row(车型='面包车')])
    _commit(sales, original)
    preview = _post(sales, changed).json['data']
    assert _commit(warehouse, original)['skipped'] == 1
    assert _post(sales, changed, token=preview['token'], confirm_changes='1').status_code == 200
    token = _post(sales, original).json['data']['token']
    with w.app.app_context():
        HllWaybill.query.one().phone = '13900000000'
        w.db.session.commit()
    assert _post(sales, original, token=token, selected=_row()['订单号']).status_code == 409


def test_hll_import_price_switch_under_lock(hll, monkeypatch):
    from core.setting_record import SystemSetting
    from core.settings import _shipment_freight_enabled
    from models import HllWaybill
    from routes import hll_enterprise
    c = hll[0]('warehouse')
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '1')
        w.db.session.commit()
    _commit(c, _file([_row()]))
    content = _file([_row(**{'实付金额(元)': 33})])
    token = _post(c, content).json['data']['token']
    parse = hll_enterprise.parse_hll_export

    def disable_after_cache(blob, scope):
        assert _shipment_freight_enabled()
        rows = parse(blob, scope)
        w.db.session.execute(w.db.update(SystemSetting).where(
            SystemSetting.key == 'shipment_freight_enabled').values(value='0'))
        return rows

    monkeypatch.setattr(hll_enterprise, 'parse_hll_export', disable_after_cache)
    response = _post(c, content, token=token, confirm_changes='1')
    assert response.status_code == 409
    with w.app.app_context():
        assert str(HllWaybill.query.one().paid) == '199.22'


def test_hll_large_history_page(hll):
    c = hll[0]('warehouse')
    assert _commit(c, _file([_row(i) for i in range(105)]))['added'] == 105
    page = soup(c.get(VIEW + '/history'))
    seen = []
    for label in ('查看前 50 单', '后 50 单', '后 50 单'):
        link = page.find('a', string=label)
        assert link is not None, label
        page = soup(c.get(link['href']))
        seen.extend(r.text for r in page.select('details strong'))
    assert seen == [_row(i)['订单号'] for i in range(105)]
    assert not page.find('a', string='后 50 单')


def test_hll_review_filters(hll):
    c = hll[0]('sales')
    _commit(c, _file([_row(), _row(1, 订单状态='待接单'), _row(2, 点位数=3), _row(3, 订单状态='特殊状态')]))
    _commit(c, _file([_row(车牌号='更新')]))
    page = soup(c.get(VIEW + '?linked=review'))
    assert '共 3 单' in page.text and _row(1)['订单号'] not in page.text
    assert all(_row(i)['订单号'] in page.text for i in (0, 2, 3))
    assert '最近同步' in page.text
    assert '共 1 单' in soup(c.get(VIEW + '?linked=unfinished')).text
    for value in ('测试客户', '终点路8号', '13900001234', '粤A00000', _row(2)['订单号']):
        expected = _row(2)['订单号'] if value == _row(2)['订单号'] else _row()['订单号']
        assert expected in soup(c.get(VIEW, query_string={'q': value})).text


def test_hll_chinese_keys_in_stored_json(hll):
    """旧 SQLite 的 JSON 路径按原始拼写匹配，两种存储都须能查到。"""
    from sqlalchemy import event
    from models import HllWaybill
    c = hll[0]('sales')
    rows = [_row(i, 点位数=2, 起始路线='起点 至 甲 至 二号仓', 收货人信息='甲路1号\\乙路2号')
            for i in range(2)]
    _commit(c, _file(rows + [_row(2)]))
    with w.app.app_context():
        engine = w.db.engine
        for row, escape in zip(rows, [True, False]):
            bill = HllWaybill.query.filter_by(waybill=row['订单号']).one()
            body = json.dumps(dict(bill.details, 备注='无关词条'), ensure_ascii=escape)
            w.db.session.connection().exec_driver_sql(
                'UPDATE hll_waybill SET details=? WHERE id=?', (body, bill.id))
        w.db.session.commit()

    paths = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        if 'json_extract' in statement.lower() and 'hll_waybill' in statement.lower():
            paths.extend(p for p in parameters if isinstance(p, str) and p.startswith('$.'))

    event.listen(engine, 'before_cursor_execute', observe)
    try:
        for query in ({'q': '二号仓'}, {'q': '乙路2号'}, {'linked': 'review'}):
            page = soup(c.get(VIEW, query_string=query))
            table = page.select_one('#hllTable tbody').text
            assert '共 2 单' in page.text and all(r['订单号'] in table for r in rows)
            assert _row(2)['订单号'] not in table
        assert '当前条件下没有运单' in soup(c.get(VIEW, query_string={'q': '无关词条'})).text
    finally:
        event.remove(engine, 'before_cursor_execute', observe)
    # 新版 SQLite 也能直接匹配转义的中文键，禁止重新依赖这个版本差异。
    assert not [p for p in paths if not p.isascii()]


def test_hll_stock_and_sales_invariant(hll):
    from services.warehouse_stock_service import apply_stock_delta
    from models import LocationInventory, StockTransaction
    clients, ids, payload = hll
    c = clients('sales')

    def snapshot():
        tables = (w.Material, LocationInventory, StockTransaction, w.SalesOrder,
                  w.SalesOrderItem, w.OutOrder, w.OutOrderItem)
        return [list(w.db.session.execute(w.db.select(model.__table__).order_by(model.id))) for model in tables]

    with w.app.app_context():
        material = w.db.session.get(w.Material, ids['material'])
        for index, warehouse in enumerate(ids['warehouses']):
            ok, msg = apply_stock_delta(material, 9 + index, transaction_type='in',
                                        warehouse=w.db.session.get(w.Warehouse, warehouse).name,
                                        operator_id=ids['users']['admin'])
            assert ok, msg
        w.db.session.commit()
        assert material.stock == 19 and sum(t.quantity for t in StockTransaction.query.all()) == 19
        assert {t.warehouse_id for t in StockTransaction.query.all()} == set(ids['warehouses'])
        before = snapshot()
    _commit(c, _file([_row(), _row(1, 订单状态='已取消')]))
    assert c.post(URL + '/save', json=dict(payload, carrier='货拉拉企业版', waybill=_row()['订单号'])).status_code == 200
    assert _commit(c, _file([_row(订单状态='已取消')]), confirm_changes='1')['updated'] == 1
    with w.app.app_context():
        assert snapshot() == before


@pytest.mark.parametrize('role', ['sales', 'warehouse', 'admin', 'finance', 'purchase'])
def test_hll_sales_menu_after_tracking(hll, role):
    c = hll[0](role)
    home = soup(c.get('/'))
    if role in ('finance', 'purchase'):
        assert not home.select(f'.sidebar a[href="{VIEW}"]')
        return
    track = home.select_one(f'.sidebar .flyout-link[href="{URL}/kye/track"]')
    assert track and track.find_parent(class_='module-menu').select_one('.module-title').get_text(strip=True) == '销售管理'
    pairs = [(track.find_previous_sibling(), track, track.find_next_sibling())]
    # The hidden historical warehouse menu is restricted by the outer role block.
    legacy = home.select_one(f'.legacy-menu a[href="{URL}/kye/track"]')
    if role == 'sales':
        assert legacy is None and not home.select_one(f'.legacy-menu a[href="{VIEW}"]')
    else:
        assert legacy
        pairs.append((legacy.parent.find_previous_sibling().find('a'), legacy,
                      legacy.parent.find_next_sibling().find('a')))
    for booking, item, link in pairs:
        assert booking['href'] == URL + '/kye/booking'
        assert booking.get_text(strip=True) == '跨越寄件'
        assert item.get_text(strip=True) == '跨越查件'
        assert link and link.get('href') == VIEW
        assert link.get_text(strip=True) == '货拉拉企业运单'
        assert not link.has_attr('data-document-create')
    assert len(home.select(f'.sidebar a.flyout-link[href="{VIEW}"]')) == 1
    assert soup(c.get(VIEW)).select_one('#hllPanel')


@pytest.mark.parametrize('role', ['sales', 'warehouse', 'admin'])
def test_hll_open_from_shipment_menu(hll, role):
    c = hll[0](role)
    home = soup(c.get('/'))
    menu = home.select_one(f'.sidebar a[href="{URL}"][data-document-create]')
    assert menu and menu['data-document-create'] == URL + '/new'
    page = soup(c.get(menu['data-document-create']))
    header = page.select_one('#shipmentPlatforms')
    assert header and header.select_one('button[type=button][data-platform=hll]')
    direct = header.select_one('a[data-wms-leave]')
    assert direct and direct['href'] == VIEW and direct.get_text(strip=True) == '货拉拉企业运单'
    assert soup(c.get(direct['href'])).select_one('#hllPanel')
    assert soup(c.get(URL)).select_one(f'.page-header a[href="{VIEW}"]')
    finance = hll[0]('finance')
    assert soup(finance.get(URL)).select_one(f'.page-header a[href="{VIEW}"]')
    assert not soup(finance.get(VIEW)).select_one('#hllPanel')


def test_hll_selective_browser_responses(hll, pytestconfig):
    """在受管隔离日志中保留脱离网络的合成页面、请求和回执供离线回放。"""
    c = hll[0]('warehouse')
    _commit(c, _file([_row(), _row(1, 订单状态='运输中', 完成时间='-')]))
    raw = _file([_row(订单状态='运输中', 完成时间='-', 收货人信息='新路1号\\张工\\13900008888'),
                 _row(1), _row(2)])
    previews = _post(c, raw).json
    pages = {path: c.get(path).text for path in ('/', URL, URL + '/new', VIEW)}
    result = _post(c, raw, token=previews['data']['token'], selected=_row(1)['订单号'], kept=_row()['订单号'])
    assert result.status_code == 200
    assert result.json['data']['updated'] == 1 and result.json['data']['added'] == 1
    log = pytestconfig.getoption('log_file')
    if log and Path(log).parent == Path(__file__).resolve().parents[2] / 'logs':
        Path(log).with_name('hll-review.json').write_text(json.dumps(dict(
            pages=pages, preview=previews, result=result.json, final=c.get(VIEW).text,
            session=c.get(VIEW + '/session').json,
            history=c.get(VIEW + '/history').text), ensure_ascii=False), encoding='utf-8')
        Path(log).with_name('hll-synthetic.xlsx').write_bytes(raw)


def test_hll_link_browser_responses(hll, pytestconfig):
    """销售选择首张已出库送货单，仓管更新后拒绝旧页面，复核后保留手填地址。"""
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    clients = hll[0]
    sales, warehouse = clients('sales'), clients('warehouse')
    _commit(warehouse, _file([_row()]))
    listing = sales.get(VIEW).text
    link = soup(sales.get(VIEW)).select_one('a[href*="hll_id="]')['href']
    original = sales.get(link)
    form = soup(original).select_one('#shipmentForm')
    sources = sales.get(URL + '/sources?q=&page=1&unlinked=0').json
    source = sources['data'][0]
    note = dict(source_id=source['source_id'], number=source['number'], customer=source['customer'],
                destination='另行确认地址', phone=form['data-phone'], returned_on=None)
    fields = {name: form.select_one(f'[name="{name}"]').get('value', '')
              for name in ('shipped_on', 'carrier', 'origin', 'waybill', 'payment', 'remark', 'freight')}
    before = dict(key=form['data-key'], id=None, version=None, signed=False, signed_at=None,
                  hll_id=int(form['data-hll-id']), notes=[note], **fields)
    if 'data-hll-version' in form.attrs:
        before['hll_version'] = form['data-hll-version']
    change = _row(收货人信息='新址\\张工\\13900008888', **{'实付金额(元)': 33})
    assert _commit(warehouse, _file([change]), confirm_changes='1')['updated'] == 1
    stale = sales.post(URL + '/save', json=before)
    assert stale.status_code == 409
    latest = sales.get(form.select_one('#hllReview')['data-url'])
    updated = soup(latest).select_one('#shipmentForm')
    after = dict(before, hll_version=updated['data-hll-version'], freight='33.00',
                 notes=[dict(note, phone=updated['data-phone'])])
    success = sales.post(URL + '/save', json=after)
    assert success.status_code == 200
    saved = sales.get(URL + '/' + str(success.json['data']['id']) + '?mode=edit')
    assert saved.status_code == 200 and '另行确认地址' in saved.text
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        assert row.freight == 33 and len(row.notes) == 1
        assert row.notes[0].destination == '另行确认地址' and row.notes[0].phone == '13900008888'
        assert row.notes[0].source_id == note['source_id']
    log = pytestconfig.getoption('log_file')
    if log and Path(log).parent == Path(__file__).resolve().parents[2] / 'logs':
        Path(log).with_name('hll-link.json').write_text(json.dumps(dict(
            initial=original.text, url=link, list=listing, sources=sources, before=before, stale=stale.json,
            latest=latest.text, after=after, success=success.json, saved_list=sales.get(URL).text,
            saved=saved.text), ensure_ascii=False), encoding='utf-8')
