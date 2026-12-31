"""已保存运单删除，使用独立企业及合成运单。"""
import pytest
from tests.test_hll_enterprise import (  # noqa: F401
    COMPANY, URL, VIEW, _commit, _file, _row, hll, menu_documents, shipped, soup, w,
)

DELETE = VIEW + '/delete'


def _request(client, rows=(), query='', **fields):
    panel = soup(client.get(VIEW + query)).select_one('#hllPanel')
    return dict(scope=COMPANY, profile=panel['data-profile'], mode='selected' if rows else 'filtered',
                numbers=[row['订单号'] for row in rows], **fields)


def _preview(client, body, query=''):
    resp = client.post(DELETE + query, json=body)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.json['data']


def _numbers(scope=COMPANY):
    from models import HllWaybill
    with w.app.app_context():
        return {row.waybill for row in HllWaybill.query.filter_by(scope=scope)}


def test_hll_delete(hll):
    from models import HllImport, OperationLog
    c = hll[0]('admin')
    rows = [_row(i) for i in range(3)]
    batch = _commit(c, _file(rows))['batch']
    page = soup(c.get(VIEW + '?q=测试&embedded=1'))
    assert page.find('a', string='重置筛选')['href'] == VIEW + '?embedded=1'
    assert len(page.select('#hllTable [data-delete-one]')) == 3
    assert page.select_one('#hllDeleteFiltered') and page.select_one('#hllDeleteSelected')
    assert c.get(DELETE).status_code == 405
    for group in (rows[:1], rows[1:]):
        body = _request(c, group)
        result = _preview(c, body)
        assert result['count'] == len(group) and not result['protected']
        assert set(result['sample']) == {r['订单号'] for r in group} == _numbers() & set(result['sample'])
        body['token'] = result['token']
        assert c.post(DELETE, json=body).json['data']['deleted'] == len(group)
        assert c.post(DELETE, json=body).status_code == 409
    assert not _numbers()
    with w.app.app_context():
        assert w.db.session.get(HllImport, batch).stats['added'] == 3
        logs = OperationLog.query.filter_by(target_type='hll_waybill').all()
        assert len(logs) == 2 and all(log.user_id for log in logs)
        assert all(any(r['订单号'] in log.operation_content for log in logs) for r in rows)
        assert not any('13900001234' in log.operation_content for log in logs)
    assert _commit(c, _file(rows))['added'] == 3


def test_filtered_all_pages_protects_registered_and_other_enterprises(hll, monkeypatch):
    clients, _, data = hll
    c = clients('admin')
    rows = [_row(i, 订单状态='已取消') for i in range(33)]
    assert c.post(URL + '/save', json=dict(data, carrier=' 货拉拉企业版　', waybill=rows[0]['订单号'])).status_code == 200
    with w.app.app_context():
        w.SalesShipment.query.one().hll_scope = None
        w.db.session.commit()
    _commit(c, _file(rows + [_row(50), _row(51, 订单状态='已取消', 车型='小面')]))
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', '888')
    _commit(c, _file([_row(1, 企业ID='888')]))
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', COMPANY)
    query = '?status=已取消&q=中货&start=2026-12-14&done_end=2026-12-14'
    body = _request(c, query=query)
    result = _preview(c, body, query)
    assert result['count'] == 32 and result['protected'] == 1
    assert len(_numbers()) == 35
    confirm = dict(body, token=result['token'])
    assert c.post(DELETE + '?status=已取消', json=confirm).status_code == 409
    assert c.post(DELETE + query, json=confirm).json['data']['deleted'] == 32
    assert _numbers() == {rows[0]['订单号'], _row(50)['订单号'], _row(51)['订单号']}
    assert _numbers('888') == {rows[1]['订单号']}
    with w.app.app_context():
        assert len(w.SalesShipment.query.one().notes) == len(data['notes'])


def test_delete_rechecks_shipment_and_snapshot(hll):
    clients, _, data = hll
    c = clients('admin')
    rows = [_row(), _row(1)]
    _commit(c, _file(rows))
    body = _request(c, rows)
    first = _preview(c, body)
    assert c.post(DELETE, json=dict(_request(c, rows[:1]), token=first['token'])).status_code == 409
    with w.app.app_context():
        from models import HllWaybill
        HllWaybill.query.filter_by(waybill=rows[0]['订单号']).one().paid = 12
        w.db.session.commit()
    assert c.post(DELETE, json=dict(body, token=first['token'])).status_code == 409
    second = _preview(c, body)
    assert c.post(URL + '/save', json=dict(data, carrier='货拉拉', waybill=rows[1]['订单号'])).status_code == 200
    assert c.post(DELETE, json=dict(body, token=second['token'])).status_code == 409
    assert c.post(DELETE, json=body).status_code == 409
    assert len(_numbers()) == 2


def test_delete_permissions_and_empty_filter(hll):
    c = hll[0]('admin')
    _commit(c, _file([_row()]))
    body = _request(c, [_row()])
    token = _preview(c, body)['token']
    for role in ['finance', 'warehouse', 'sales', 'viewer']:
        other = hll[0](role)
        assert other.post(DELETE, json=dict(body, token=token)).status_code == 403
        assert 'hllDeleteSelected' not in other.get(VIEW).get_data(as_text=True)
    assert c.post(DELETE, json=dict(body, scope='555')).status_code == 403
    assert c.post(DELETE, json=dict(body, profile='x')).status_code == 403
    assert c.post(DELETE, json=dict(body, token='fake')).status_code == 409
    for query in ['', '?sort=old', '?q=%20', '?linked=invalid', '?q=中货&q=小面', '?statu=已取消', '?start=bad']:
        assert c.post(DELETE + query, json=_request(c)).status_code == 400
    for numbers in [[], [1], body['numbers'] * 2]:
        assert c.post(DELETE, json=dict(body, numbers=numbers)).status_code == 400
    assert _numbers() == {_row()['订单号']}


def test_delete_audit_failure_rolls_back(hll, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    c = hll[0]('admin')
    _commit(c, _file([_row()]))
    body = _request(c, [_row()])
    body['token'] = _preview(c, body)['token']

    def fail(*args, **kwargs):
        raise SQLAlchemyError('audit')

    monkeypatch.setattr('routes.hll_enterprise.log_operation', fail)
    assert c.post(DELETE, json=body).status_code == 503
    assert _numbers() == {_row()['订单号']}


def test_delete_filter_stale_after_new_import(hll, pytestconfig):
    import json
    from pathlib import Path
    c = hll[0]('admin')
    query = '?status=已取消'
    rows = [_row(i, 订单状态='已取消') for i in range(31)]
    _commit(c, _file(rows + [_row(99)]))
    body = _request(c, query=query)
    first = _preview(c, body, query)
    _commit(c, _file([_row(50, 订单状态='已取消')]))
    assert c.post(DELETE + query, json=dict(body, token=first['token'])).status_code == 409
    assert len(_numbers()) == 33
    page = c.get(VIEW + query)
    one = _request(c, [_row(50)])
    pair = _request(c, [_row(50), _row(30)])
    single, selected = (_preview(c, item, query) for item in (one, pair))
    assert single['count'] == 1 and selected['count'] == 2
    preview = _preview(c, body, query)
    result = c.post(DELETE + query, json=dict(body, token=preview['token']))
    assert result.status_code == 200 and result.json['data']['deleted'] == 32
    assert _numbers() == {_row(99)['订单号']}
    final = c.get(VIEW + query)
    empty = soup(final)
    assert empty.select_one('select[name=status] option[selected]').text == '已取消'
    assert not empty.select('[data-hll-select]')
    reset = empty.find('a', string='重置筛选')['href']
    assert [e['value'] for e in soup(c.get(reset)).select('[data-hll-select]')] == [_row(99)['订单号']]
    log = pytestconfig.getoption('log_file')
    if log and Path(log).parent == Path(__file__).resolve().parents[2] / 'logs':
        Path(log).with_name('hll-delete.json').write_text(json.dumps(dict(
            page=page.text, query=query, body=body, preview=preview, result=result.json, single=single,
            selected=selected, final=final.text), ensure_ascii=False), encoding='utf-8')


def test_hll_deleted_link_cannot_open_reused_id(hll):
    c = hll[0]('admin')
    _commit(c, _file([_row()]))
    link = soup(c.get(VIEW)).select_one('a[href*="hll_id="]')['href']
    assert c.get(link).status_code == 200
    body = _request(c, [_row()])
    body['token'] = _preview(c, body)['token']
    assert c.post(DELETE, json=body).status_code == 200
    _commit(c, _file([_row(1)]))
    assert c.get(link).status_code in (400, 409)
    assert c.get(soup(c.get(VIEW)).select_one('a[href*="hll_id="]')['href']).status_code == 200
