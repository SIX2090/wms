"""从 WMS 已保存的运单下载 Excel，不访问货拉拉官网。"""
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from openpyxl import load_workbook
from tests.test_hll_enterprise import (  # noqa: F401
    COMPANY, URL, VIEW, _commit, _file, _row, hll, menu_documents, shipped, soup, w,
)

EXPORT = VIEW + '/export'


def _excel(response):
    assert response.status_code == 200
    assert 'attachment' in response.headers['Content-Disposition']
    assert 'no-store' in response.headers['Cache-Control']
    sheet = load_workbook(BytesIO(response.data)).active
    rows = iter(sheet.rows)
    titles = [cell.value for cell in next(rows)]
    return [dict(zip(titles, row, strict=True)) for row in rows]


def test_hll_export(hll, monkeypatch):
    clients, _, _ = hll
    c = clients('warehouse')
    rows = [_row(i) for i in range(203)]
    rows[0].update(点位数=2, 起始路线='仓库 至 甲 至 乙', 收货人信息='甲站、乙站')
    rows[1].update(**{'实付金额(元)': 0})
    rows[2].update(**{'实付金额(元)': None})
    _commit(c, _file(rows + [_row(300, 订单状态='已取消'), _row(301, 车型='小面')]))
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', '888')
    _commit(c, _file([_row(400, 企业ID='888')]))
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', COMPANY)
    filters = dict(q='中货', status='已完成', linked='no', sort='old', start='2026-12-14',
                   end='2026-12-14', done_start='2026-12-14', done_end='2026-12-14')
    page = soup(c.get(VIEW, query_string=dict(filters, page=2, embedded=1)))
    href = page.select_one('#hllExportFiltered')['href']
    assert urlsplit(href).path == EXPORT
    assert parse_qs(urlsplit(href).query) == {
        k: [v] for k, v in dict(filters, mode='filtered', scope=COMPANY).items()}
    data = _excel(c.get(href))
    assert [r['订单号'].value for r in data] == [r['订单号'] for r in reversed(rows)]
    assert data[-1]['订单号'].data_type == 's'
    assert data[-1]['起始路线'].value == '仓库 至 甲 至 乙'
    assert data[-1]['收货人信息'].value == '甲站、乙站'
    assert data[-1]['里程（公里）'].value == 12.345
    assert [r['实付运费（元）'].value for r in data[-3:]] == [None, 0, 199.22]
    assert len(_excel(c.get(soup(c.get(VIEW)).select_one('#hllExportFiltered')['href']))) == 205


def test_hll_export_selected_includes_linked_and_respects_freight(hll):
    from models import HllWaybill
    clients, _, payload = hll
    c = clients('admin')
    rows = [_row(i) for i in range(3)]
    _commit(c, _file(rows))
    first = rows[0]['订单号']
    form = soup(c.get(soup(c.get(VIEW)).select_one('a[href*="hll_id="][href*="' + first + '"]')['href']))
    shipment = form.select_one('#shipmentForm')
    assert c.post(URL + '/save', json=dict(payload, carrier='货拉拉', waybill=first,
        hll_id=int(shipment['data-hll-id']), hll_version=shipment['data-hll-version'])).status_code == 200
    page = soup(c.get(VIEW))
    checkbox = page.select_one(f'[data-hll-select][value="{first}"]')
    assert not checkbox.has_attr('disabled') and checkbox.has_attr('data-hll-protected')
    assert not page.select_one(f'[data-delete-one="{first}"]')
    with w.app.app_context():
        HllWaybill.query.filter_by(waybill=first).one().employee = '=1+2'
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    for role in ('finance', 'sales'):
        client = clients(role)
        page = soup(client.get(VIEW))
        assert page.select_one('#hllExportSelected') and not page.select_one('#hllDeleteSelected')
        form = page.select_one('#hllExportForm')
        controls = page.select('[data-hll-select][form="hllExportForm"][name="number"]')
        assert len(controls) == 3 and not any(box.has_attr('disabled') for box in controls)
        args = {i['name']: i['value'] for i in form.select('input[type=hidden]')}
        args['number'] = [first, rows[2]['订单号']]
        data = _excel(client.get(form['action'], query_string=args))
        assert [r['订单号'].value for r in data] == [rows[2]['订单号'], first]
        assert all(note['number'] in data[-1]['关联送货单'].value for note in payload['notes'])
        assert data[-1]['下单员工'].data_type == 's' and data[-1]['下单员工'].value == '=1+2'
        assert not any('运费' in key or '金额' in key for key in data[-1])
        assert all(cell.value not in (199.22, 913.47, '企业钱包') for r in data for cell in r.values())


def test_hll_export_rejects_invalid_or_stale_selection(hll):
    clients, _, _ = hll
    c = clients('admin')
    _commit(c, _file([_row()]))
    selected = dict(scope=COMPANY, mode='selected')
    number = _row()['订单号']
    for args in [selected, dict(selected, number='bad'), dict(selected, number=[number, number]),
                 dict(selected, mode='filtered', number=number), dict(selected, mode='filtered', linked='bad')]:
        assert c.get(EXPORT, query_string=args).status_code == 400
    assert c.get(EXPORT, query_string=dict(selected, number=[number, _row(1)['订单号']])).status_code == 409
    assert c.get(EXPORT, query_string=dict(selected, number=number, scope='888')).status_code == 403
    assert clients('purchase').get(EXPORT, query_string=dict(selected, number=number),
                                  headers={'X-Requested-With': 'XMLHttpRequest'}).status_code == 403
