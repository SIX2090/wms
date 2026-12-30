"""合成发货与官方文件，验证选单、手工、补号、签回共用的业务边界。"""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
import subprocess
from threading import Barrier
from uuid import uuid4

import pytest

from tests.test_hll_enterprise import (
    COMPANY, URL, VIEW, _commit, _file, _row, hll, menu_documents, shipped, soup, w,  # noqa: F401
)
from tests.test_shipment_receipts import picture

SAVE = URL + '/save'
BILL = _row()['订单号']


def _selected(client, data):
    link = soup(client.get(VIEW)).select_one('a[href*="hll_id="]')
    form = soup(client.get(link['href'])).select_one('#shipmentForm')
    body = dict(data, notes=[dict(n) for n in data['notes']], carrier='货拉拉',
                waybill=form.select_one('[name=waybill]')['value'],
                key=form['data-key'], hll_id=int(form['data-hll-id']),
                freight=form.select_one('[name=freight]')['value'])
    # 按实际表单传参，旧版选单没有版本字段。另有用例强制检查新版缺失版本时拒绝提交。
    if 'data-hll-version' in form.attrs:
        body['hll_version'] = form['data-hll-version']
    body['notes'][0].update(destination=form['data-destination'], phone=form['data-phone'])
    return body


def test_hll_freight_without_material_prices(hll):
    clients, _, data = hll
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    c = clients('sales')
    assert c.get(VIEW + '/session').json['data']['price'] is True
    free = _row(1, 用车时间='2026-12-13 10:00:00', **{'实付金额(元)': 0})
    assert _commit(c, _file([_row(), free]))['added'] == 2
    for role in ('sales', 'warehouse', 'finance', 'admin'):
        page = soup(clients(role).get(VIEW))
        assert '199.22 元' in page.text
        assert sorted(cell.get_text(strip=True) for cell in page.select('td[data-column-key=paid]')) == ['0.00', '199.22']
    assert clients('finance').get(VIEW + '/session').status_code == 403
    assert clients('finance').post(SAVE, json=data).status_code == 403
    selected = _selected(c, data)
    assert selected['freight'] == '199.22'
    assert c.post(SAVE, json=selected).status_code == 200
    assert '199.22' in soup(clients('finance').get(URL)).text
    assert not soup(c.get(URL)).select_one('[data-open-bills]')
    with w.app.app_context():
        from core.settings import price_dimension_enabled
        assert not price_dimension_enabled()
        assert w.SalesShipment.query.one().freight == Decimal('199.22')


def test_hll_alias_one_trip_two_notes(hll):
    clients, _, data = hll
    c = clients('warehouse')
    first = dict(data, carrier=' 货拉拉企业版　', waybill=' ' + BILL + ' ')
    assert c.post(SAVE, json=first).status_code == 200
    _commit(c, _file([_row()]))
    assert c.post(SAVE, json=dict(data, carrier='货拉拉', waybill=BILL, key=uuid4().hex)).status_code == 409
    assert c.post(SAVE, json=first).status_code == 409
    assert '核对发货' in soup(c.get(VIEW + '?linked=yes')).text
    assert BILL not in soup(c.get(VIEW + '?linked=no')).text
    with w.app.app_context():
        from models import HllWaybill
        trip = w.SalesShipment.query.one()
        assert trip.freight == Decimal('913.47')
        assert sorted(n.number for n in trip.notes) == sorted(n['number'] for n in data['notes'])
        key = HllWaybill.query.one().id
    assert c.get(URL + '/new?hll_id=' + str(key)).status_code == 409


@pytest.mark.parametrize('carrier', ['货拉拉', '　货拉拉企业版 '])
@pytest.mark.parametrize('status', ['已取消', '待接单', '已接单', '状态待定'])
def test_hll_refuse_inactive_manual_and_copy(hll, carrier, status):
    clients, _, data = hll
    c = clients('sales')
    _commit(c, _file([_row(订单状态=status)]))
    assert not soup(c.get(VIEW)).select('a[href*="hll_id="]')
    assert c.post(SAVE, json=dict(data, carrier=carrier, waybill=BILL)).status_code == 409
    assert c.post(SAVE, json=dict(data, carrier=carrier, waybill=BILL, key=uuid4().hex)).status_code == 409
    with w.app.app_context():
        assert not w.SalesShipment.query.count()


@pytest.mark.parametrize('carrier,number,correct', [
    ('货拉拉', '', True), ('货拉拉企业版', 'HL-1', True), ('自送', BILL, False),
])
def test_hll_reject_cancelled_on_waybill_change(hll, carrier, number, correct):
    clients, _, data = hll
    c = clients('warehouse')
    _commit(c, _file([_row(订单状态='已取消')]))
    saved = c.post(SAVE, json=dict(data, carrier=carrier, waybill=number, signed=True))
    assert saved.status_code == 200
    update = dict(data, id=saved.json['data']['id'], version=1, carrier='货拉拉企业版',
                  waybill=BILL, correct_waybill=correct, confirm_change=True)
    assert c.post(SAVE, json=update).status_code == 409
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        assert row.version == 1 and row.signed and (row.waybill or '') == number
        assert row.freight == Decimal('913.47') and len(row.notes) == 2


@pytest.mark.parametrize('change', [
    {'实付金额(元)': 33}, {'收货人信息': '新地址\\张工\\13900001234'},
    {'收货人信息': '终点路8号\\张工\\13900009999'}, {'订单状态': '已取消'},
    {'收货人信息': '新地址\\张工\\13900009999', '实付金额(元)': 33},
])
def test_hll_selected_version(hll, change):
    clients, _, data = hll
    sales, warehouse = clients('sales'), clients('warehouse')
    _commit(warehouse, _file([_row()]))
    selected = _selected(sales, data)
    assert selected['freight'] == '199.22' and selected['notes'][0]['destination'] == '终点路8号'
    changed = _commit(warehouse, _file([_row(**change)]), confirm_changes='1')
    assert changed['updated'] == 1
    result = sales.post(SAVE, json=selected)
    assert result.status_code == 409
    assert '货拉拉' in result.json['msg'] and '核对' in result.json['msg']
    with w.app.app_context():
        from models import HllWaybill, ShipmentNote
        assert not w.SalesShipment.query.count() and not ShipmentNote.query.count()
        assert HllWaybill.query.one().details['收货人信息'] == _row(**change)['收货人信息']


def test_hll_repeat_import_user_and_actual_freight(hll):
    clients, _, data = hll
    sales, warehouse = clients('sales'), clients('warehouse')
    raw = _file([_row()])
    _commit(sales, raw)
    selected = _selected(sales, data)
    assert selected.get('hll_version')
    without_version = dict(selected)
    del without_version['hll_version']
    assert sales.post(SAVE, json=without_version).status_code == 409
    assert warehouse.post(SAVE, json=selected).status_code == 409
    assert _commit(warehouse, raw)['skipped'] == 1
    assert sales.post(SAVE, json=dict(selected, freight='913.47')).status_code == 200
    with w.app.app_context():
        assert w.SalesShipment.query.one().freight == Decimal('913.47')


def test_hll_price_switch_stales_selection(hll):
    clients, _, data = hll
    c = clients('sales')
    _commit(c, _file([_row()]))
    selected = _selected(c, data)
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    assert c.post(SAVE, json=selected).status_code == 403
    del selected['freight']
    assert c.post(SAVE, json=selected).status_code == 409
    with w.app.app_context():
        assert not w.SalesShipment.query.count()


def test_hll_save_rechecks_price_under_lock(hll):
    from sqlalchemy import event
    from core.setting_record import SystemSetting
    clients, _, data = hll
    c = clients('warehouse')
    data.update(carrier='货拉拉', waybill=BILL)
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '1')
        w.db.session.commit()

    def switch_off(mapper, connection, target):
        # 在请求已预取价格设置和锁内复核之间切换，验证复查未复用请求缓存。
        connection.execute(w.db.update(SystemSetting).where(
            SystemSetting.key == 'shipment_freight_enabled').values(value='0'))

    event.listen(w.SalesShipment, 'before_insert', switch_off)
    try:
        assert c.post(SAVE, json=data).status_code == 403
    finally:
        event.remove(w.SalesShipment, 'before_insert', switch_off)
    with w.app.app_context():
        assert not w.SalesShipment.query.count()


def test_hll_another_operator_linked_first(hll):
    clients, _, data = hll
    sales, warehouse = clients('sales'), clients('warehouse')
    _commit(sales, _file([_row()]))
    selected = _selected(sales, data)
    assert warehouse.post(SAVE, json=dict(data, carrier='货拉拉企业版', waybill=BILL)).status_code == 200
    assert sales.post(SAVE, json=selected).status_code == 409
    with w.app.app_context():
        assert w.SalesShipment.query.one().freight == Decimal('913.47')


def test_hll_registration_race(hll, tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    clients, _, data = hll
    _commit(clients('sales'), _file([_row()]))
    engine = create_engine('sqlite:///' + (tmp_path / 'synthetic.db').as_posix())
    try:
        with w.app.app_context(), monkeypatch.context() as patch:
            assert str(w.db.engine.url) == 'sqlite:///:memory:'
            with w.db.engine.connect() as src, engine.connect() as dst:
                src.connection.driver_connection.backup(dst.connection.driver_connection)
            patch.setitem(w.db.engines, None, engine)
            ready = Barrier(2, timeout=20)

            def register(role):
                client = clients(role)
                body = (_selected(client, data) if role == 'sales'
                        else dict(data, carrier='货拉拉企业版', waybill=BILL))
                ready.wait()
                return client.post(SAVE, json=body).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                assert sorted(pool.map(register, ['sales', 'warehouse'])) == [200, 409]
            assert len(w.SalesShipment.query.one().notes) == 2
    finally:
        engine.dispose()


def test_hll_legacy_carrier_and_distinct_logistics(hll):
    clients, _, data = hll
    c = clients('warehouse')
    original = dict(data, carrier='货拉拉', waybill=BILL, signed=True)
    record_id = c.post(SAVE, json=original).json['data']['id']
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        row.carrier, row.waybill = '\t货拉拉企业版　', ' ' + BILL + '\t'
        w.db.session.commit()
        version = row.version
    _commit(c, _file([_row()]))
    assert c.post(SAVE, json=dict(original, key=uuid4().hex)).status_code == 409
    assert c.post(SAVE, json=dict(original, id=record_id, version=version)).status_code == 200
    assert c.post(SAVE, json=dict(original, key=uuid4().hex, carrier='货拉拉专线运输')).status_code == 200
    with w.app.app_context():
        trip = w.db.session.get(w.SalesShipment, record_id)
        assert trip.carrier == '\t货拉拉企业版　' and trip.waybill == ' ' + BILL + '\t'
        assert trip.signed and trip.freight == Decimal('913.47')
    assert '核对发货' in soup(c.get(VIEW + '?linked=yes')).text


def test_kye_historical_alias_whitespace(hll):
    clients, _, data = hll
    c = clients('sales')
    assert c.post(SAVE, json=data).status_code == 200
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        row.carrier = ' 跨越物流　'
        w.db.session.commit()
    assert c.post(SAVE, json=dict(data, key=uuid4().hex, carrier='跨越')).status_code == 409


def test_hll_duplicate_history_no_fanout(hll):
    clients, _, data = hll
    c = clients('sales')
    _commit(c, _file([_row()]))
    assert c.post(SAVE, json=dict(data, carrier='货拉拉', waybill=BILL)).status_code == 200
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        other = w.SalesShipment(request_key=uuid4().hex, carrier='货拉拉企业版', waybill=BILL,
                                origin=row.origin, freight=row.freight, shipped_on=row.shipped_on,
                                signed=True, operator_id=row.operator_id, remark='', payment='')
        w.db.session.add(other)
        w.db.session.commit()
    page = soup(c.get(VIEW + '?linked=duplicate'))
    tbody = page.select_one('#hllTable tbody')
    assert '重复' in tbody.text and '2 笔待核对' in tbody.text
    assert len(page.select('#hllTable tbody tr')) == 1 and '共 1 单' in page.text
    assert '12.345 公里' in page.text and '199.22 元' in page.text
    assert not page.select('a[href*="hll_id="]')
    with w.app.app_context():
        rows = w.SalesShipment.query.all()
        assert len(rows) == 2 and sum(r.freight for r in rows) == Decimal('1826.94')


def test_hll_unsynced_history_read_only_duplicates(hll):
    clients, _, data = hll
    assert clients('sales').post(SAVE, json=dict(data, carrier='货拉拉', waybill=BILL)).status_code == 200
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        w.db.session.add(w.SalesShipment(request_key=uuid4().hex, carrier=' 货拉拉企业版　', waybill=BILL,
            origin=row.origin, freight=row.freight, shipped_on=row.shipped_on, signed=True,
            operator_id=row.operator_id, remark='', payment=''))
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    page = soup(clients('finance').get(URL + '?q=' + BILL))
    rows = page.select('#salesShipmentGroupedTable tbody tr')
    assert len(rows) == 2 and all('重复登记' in row.text and '待核对' in row.text for row in rows)
    assert '913.47' not in page.text
    with w.app.app_context():
        assert sorted(r.carrier for r in w.SalesShipment.query.all()) == [' 货拉拉企业版　', '货拉拉']


def test_hll_cancelled_notice_only_for_same_owner(hll, monkeypatch):
    clients, _, data = hll
    c = clients('warehouse')
    assert c.post(SAVE, json=dict(data, carrier='货拉拉企业版', waybill=BILL)).status_code == 200
    _commit(c, _file([_row(订单状态='已取消')]))
    path = URL + '?q=' + BILL
    row = soup(c.get(path)).select_one('#salesShipmentGroupedTable tbody tr')
    assert '已取消' in row.text and '待核对' in row.text
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', '555666777')
    _commit(c, _file([_row(订单状态='已取消', 企业ID='555666777', 企业名称='合成二')]))
    other = soup(c.get(path)).select_one('#salesShipmentGroupedTable tbody tr')
    assert '已取消' not in other.text and '企业归属待核对' in other.text


def test_hll_company_switch(hll, monkeypatch):
    clients, _, data = hll
    c = clients('sales')
    _commit(c, _file([_row()]))
    assert c.post(SAVE, json=dict(data, carrier='货拉拉', waybill=BILL)).status_code == 200
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', '555666777')
    _commit(c, _file([_row(企业ID='555666777', 企业名称='合成二')]))
    assert BILL not in soup(c.get(VIEW + '?linked=yes')).text
    page = soup(c.get(VIEW))
    assert '企业归属待核对' in page.select_one('#hllTable tbody').text and '核对发货' not in page.text
    assert not page.select('a[href*="hll_id="]')
    assert c.post(SAVE, json=dict(data, carrier='货拉拉企业版', waybill=BILL, key=uuid4().hex)).status_code == 409
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', COMPANY)
    assert '核对发货' in soup(c.get(VIEW + '?linked=yes')).text


def test_hll_unscoped_history_never_assumed(hll, monkeypatch):
    clients, _, data = hll
    c = clients('sales')
    manual = dict(data, carrier='货拉拉', waybill=BILL)
    with monkeypatch.context() as patch:
        patch.delenv('WMS_HLL_ENTERPRISE_ID')
        saved = c.post(SAVE, json=manual)
        assert saved.status_code == 200
    _commit(c, _file([_row()]))
    assert c.post(SAVE, json=dict(manual, id=saved.json['data']['id'], version=1)).status_code == 200
    assert BILL not in soup(c.get(VIEW + '?linked=yes')).text
    page = soup(c.get(VIEW))
    assert '企业归属待核对' in page.select_one('#hllTable tbody').text and not page.select('a[href*="hll_id="]')
    assert c.post(SAVE, json=dict(manual, carrier='货拉拉企业版', key=uuid4().hex)).status_code == 409


def test_hll_same_trip_correction_cannot_transfer_owner(hll, monkeypatch):
    clients, _, data = hll
    c = clients('sales')
    _commit(c, _file([_row()]))
    data.update(carrier='货拉拉', waybill=BILL, signed=True)
    data['notes'][0]['returned_on'] = data['shipped_on']
    record_id = c.post(SAVE, json=data).json['data']['id']
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', '555666777')
    other = _row(1, 企业ID='555666777', 企业名称='合成二')
    _commit(c, _file([other]))
    correction = dict(data, id=record_id, version=1, correct_waybill=True, confirm_change=True,
                      waybill=other['订单号'])
    assert c.post(SAVE, json=correction).status_code == 409
    assert other['订单号'] not in soup(c.get(VIEW + '?linked=yes')).text
    with w.app.app_context():
        original = w.SalesShipment.query.one()
        assert original.waybill == BILL and original.signed and original.freight == Decimal('913.47')
        assert original.notes[0].returned_on == original.shipped_on


def test_hll_single_pick_selection(hll):
    clients, _, data = hll
    c, sync = clients('sales'), clients('warehouse')
    url = VIEW + '/selection?waybill='
    _commit(sync, _file([_row(), _row(1, 订单状态='已取消')]))
    response = c.get(url + BILL)
    assert response.status_code == 200
    assert 'no-store' in response.headers['Cache-Control']
    result = response.json['data']
    assert result['waybill'] == BILL and set(result) == {'waybill', 'version', 'profile'}
    assert result['profile'] == soup(c.get(URL + '/new')).select_one('#shipmentPlatforms')['data-profile']
    assert c.get(url + _row(1)['订单号']).status_code == 409
    assert clients('finance').get(url + BILL, headers={'Accept': 'application/json'}).status_code == 403
    assert c.get(url + 'bad/number').status_code == 409
    _commit(sync, _file([_row(**{'实付金额(元)': 33})]), confirm_changes='1')
    data.update(carrier='货拉拉', waybill=BILL, hll_version=result['version'])
    assert c.post(SAVE, json=data).status_code == 409
    fresh = c.get(url + BILL).json['data']
    assert fresh['version'] != result['version']
    assert c.post(SAVE, json=dict(data, hll_version=fresh['version'])).status_code == 200


def test_hll_unsynced_single_pick(hll):
    clients, _, data = hll
    c = clients('warehouse')
    url = VIEW + '/selection?waybill='
    pre = c.get(url + BILL)
    assert pre.status_code == 200
    _commit(clients('sales'), _file([_row()]))
    data.update(carrier='货拉拉企业版', waybill=BILL, hll_version=pre.json['data']['version'])
    assert c.post(SAVE, json=data).status_code == 409
    manual = c.get(url + 'HL-90122').json['data']
    assert c.post(SAVE, json=dict(data, waybill='HL-90122', hll_version=manual['version'])).status_code == 200


def test_hll_cancelled_record_keeps_receipt_but_forbids_new_notes(hll):
    clients, _, data = hll
    c = clients('sales')
    _commit(c, _file([_row()]))
    data.update(carrier='货拉拉', waybill=BILL)
    record_id = c.post(SAVE, json=dict(data, notes=data['notes'][:1])).json['data']['id']
    _commit(c, _file([_row(订单状态='已取消')]), confirm_changes='1')
    data.update(id=record_id, version=1)
    assert c.post(SAVE, json=data).status_code == 409
    data['notes'][0]['returned_on'] = data['shipped_on']
    assert c.post(SAVE, json=dict(data, notes=data['notes'][:1])).status_code == 200
    with w.app.app_context():
        original = w.SalesShipment.query.one()
        assert len(original.notes) == 1 and original.notes[0].returned_on == original.shipped_on
        assert original.freight == Decimal('913.47')


def test_hll_cancel_after_link_preserves_documents(hll, tmp_path, monkeypatch):
    from models import LocationInventory, SalesOrderItem, StockTransaction
    clients, ids, data = hll
    monkeypatch.setenv('WMS_SHIPMENT_RECEIPT_DIR', str(tmp_path / 'archive'))
    c = clients('sales')
    _commit(c, _file([_row()]))
    data['notes'][0]['returned_on'] = data['shipped_on']
    saved = c.post(SAVE, json=dict(data, carrier='货拉拉', waybill=BILL, signed=True))
    path = URL + '/' + str(saved.json['data']['id']) + '/receipts'
    uploaded = c.post(path, json=dict(version=1, action='upload', files=[dict(content=picture())]))
    assert uploaded.status_code == 200
    receipt = c.get(path).json['data']
    photo = c.get(receipt['files'][0]['url']).data
    assert photo
    _commit(clients('warehouse'), _file([_row(订单状态='已取消', **{'实付金额(元)': 0})]), confirm_changes='1')
    assert c.get(path).json['data'] == receipt
    assert c.get(receipt['files'][0]['url']).data == photo
    with w.app.app_context():
        trip = w.SalesShipment.query.one()
        assert trip.signed and trip.freight == Decimal('913.47')
        assert trip.notes[0].returned_on == trip.shipped_on and len(trip.notes) == 2
        for source in ids['out_order']['销售出库']:
            order = w.db.session.get(w.OutOrder, source)
            assert order.status == 'completed' and order.items[0].quantity == 2
        assert SalesOrderItem.query.one().shipped_quantity == 0
        assert w.db.session.get(w.Material, ids['material']).stock == 0
        assert not StockTransaction.query.count() and not LocationInventory.query.count()
    assert '待核对' in soup(c.get(VIEW + '?linked=yes')).select_one('#hllTable tbody').text


@pytest.mark.parametrize('mode', ['draft', 'handoff', 'legacy'])
def test_hll_single_pick_and_stale_form_controls(mode):
    """运行完整前端控制器，只使用合成表单、工作台消息和本地响应。"""
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const code = require('node:fs').readFileSync('app/static/js/pages/sales-shipment.js','utf8');
const ids = {}, elem = () => ({
    value:'', defaultValue:'', dataset:{}, addEventListener(){}, setAttribute(){}, append(){},
    showModal(){this.open=true;},close(){this.open=false;},replaceChildren(){},insertRow(){return {insertCell:elem};}
});
const byId = id => ids[id] ??= elem();
const platform = byId('shipmentPlatforms'), form = byId('shipmentForm'), line = elem();
platform.dataset = {profile:'sales',hllSession:'/session',hllSelection:'/check'};
form.isConnected = true;
form.dataset.hllNames = JSON.stringify(['货拉拉','货拉拉企业版']);
const save = {type:'submit'};
const inputs = form.elements = [save];
for (const key of ['carrier','waybill','origin','signed','signed_at','shipped_on','freight','payment','remark']) {
    inputs[key] = elem();
}
line.dataset.source = '12';
line.querySelector = selector => byId(selector);
byId('noteRows').rows = [line];
const destination = byId('destinationRow');
destination.options = [];
destination.replaceChildren = (...items)=>{destination.options = items;};
destination.add = item=>destination.options.push(item);
let handle, profile='other', payload, agree=false, price=false;
const messages=[];
const webview = {postMessage(v){messages.push(v);},addEventListener(type,fn){handle=fn;}};
const window = {wmsShipmentBrowser:true,chrome:{webview},initKyeDetails:()=>({}),initShipmentSources(){},
    confirm:()=>agree};
const latest = {dataset:{hllId:'3',hllVersion:'latest',phone:'13900008888',destination:'新址'},elements:{
    waybill:{value:'HL-90122'},freight:{value:'33.00'},origin:{value:'新起点'},shipped_on:{value:'2026-12-14'}
}};
const WMS = {api:{
    get:async(path,opt) => path==='/session' ? {profile,paused:false,price} :
        {profile,waybill:opt.query.waybill,version:'selected'},
    post:async(_,data)=>{payload=data;throw {status:409,message:'核对运单'};},
    getResponse:async()=>({text:async()=>'<form></form>'})
}};
class DOMParser {
    parseFromString(){return {getElementById:id=>id==='shipmentForm'?latest:byId(id)};}
}
let draft,initial;
WMS.DocumentDraft = {attach(options){
    draft=options;
    initial=draft.captureHeaderExtras?.() || {};
}};
const mount=()=>require('node:vm').runInNewContext(code,{window,WMS,DOMParser,crypto:require('node:crypto'),
    document:{getElementById:byId,createElement:elem},Option:function(label,value){this.text=label;this.value=value;}});
mount();
(async()=>{
    const pick=()=>platform.onclick({target:{dataset:{platform:'hll'}}});
    const send=()=>handle({data:{request:messages.at(-1).split(':')[3],carrier:'hll',order:{waybill:'HL-90122'}}});
    await pick();
    assert.equal(messages.length,0);
    profile='sales';
    await pick();
    assert.equal(messages.length,0);
    price=true;
    if (process.argv[1]==='legacy') {
        await pick();
        assert.match(messages.at(-1),/^shipment:hll:sales:[a-f0-9]{32}:0$/);
        price=false;
        await send();
        assert.ok(!byId('platformPreview').open);
        price=true;
        await pick();
        await send();
        assert.equal(byId('platformPreview').open,true);
        return;
    }
    if (process.argv[1]==='handoff') {
        window.wmsHllCheck=true;
        for(const enabled of [false,true]) {
            await pick();
            assert.match(messages.at(-1),/:1:check$/);
            const request=messages.at(-1).split(':')[3];
            price=enabled;
            await handle({data:{request,check:true,carrier:'hll'}});
            assert.equal(messages.at(-1),'hll-check:'+request+':'+Number(enabled));
            price=true;
            await handle({data:{request,carrier:'hll',done:true,order:null,message:'重新选单'}});
            assert.equal(byId('platformTip').textContent,'重新选单');
        }
        return;
    }
    await pick();
    assert.equal(messages.length,1);
    profile='other';
    await send();
    assert.ok(!byId('platformPreview').open);
    profile='sales';
    await pick();
    await send();
    assert.equal(byId('platformPreview').open,true,byId('platformTip').textContent);
    assert.equal(destination.options.length,2);
    byId('applyPlatform').onclick();
    const submit=()=>form.onsubmit({preventDefault(){}});
    await submit();
    assert.equal(payload.hll_version,'selected');
    assert.equal(payload.notes[0].source_id,12);
    // 只保存原表头中发生变化的键，模拟 document-draft-autosave 的刷新及恢复。
    const extra=Object.fromEntries(Object.entries(draft.captureHeaderExtras?.() || {})
        .filter(([key,value])=>Object.hasOwn(initial,key) && initial[key]!==value));
    const restored=JSON.parse(JSON.stringify(extra));
    inputs.carrier.value=inputs.waybill.value='';
    mount();
    inputs.carrier.value='货拉拉企业版';
    inputs.waybill.value='HL-90122';
    draft.restoreHeaderExtras?.(restored);
    payload=null;
    await submit();
    assert.equal(payload.hll_version,'selected','恢复草稿不能丢失货拉拉单笔选单的业务版本');
    inputs.waybill.value='HL-90123';
    await submit();
    assert.equal(payload.hll_version,undefined);
    inputs.waybill.value='HL-90122';
    form.dataset.hllId='3'; form.dataset.hllVersion='stale';
    form.dataset.destination='原地址'; form.dataset.phone='13900001234';
    byId('[name="destination"]').value='员工修改地址';
    byId('[name="phone"]').value=form.dataset.phone;
    inputs.freight.defaultValue=inputs.freight.value='199.22';
    await submit();
    assert.equal(payload.hll_version,'stale');
    assert.equal(save.disabled,false);
    assert.equal(byId('hllReview').hidden,false);
    await byId('hllReview').onclick();
    assert.equal(form.dataset.hllVersion,'stale');
    agree=true;
    await byId('hllReview').onclick();
    await submit();
    assert.equal(payload.hll_version,'latest');
    assert.equal(payload.notes[0].source_id,12);
    assert.equal(payload.notes[0].destination,'员工修改地址');
    assert.equal(payload.notes[0].phone,'13900008888');
    assert.equal(payload.freight,'33.00');
})().catch(err=>{console.error(err);process.exitCode=1;});
""", mode], cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)
