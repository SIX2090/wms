"""删除 WMS 同步记录不能撤销运单、发货或官网导出保护。"""
from datetime import datetime
from urllib.parse import urlsplit

from tests.test_hll_enterprise import (  # noqa: F401
    COMPANY, URL, VIEW, _commit, _file, _row, hll, menu_documents, shipped, soup, w,
)
from tests.test_hll_relay import CHECK, ROWS, _begin, _stage, relay  # noqa: F401

HISTORY = VIEW + '/history'
DELETE = HISTORY + '/delete'
AJAX = {'X-Requested-With': 'XMLHttpRequest'}


def _form(client, batch, page=1):
    row = soup(client.get(HISTORY, query_string={'page': page})).select_one(f'#batch-{batch}')
    form = row.select_one('form')
    assert form and form['action'] == DELETE and form['method'].lower() == 'post'
    assert str(batch) in form['data-wms-confirm']
    body = {field['name']: field['value'] for field in form.select('input[name]')}
    assert (body['batch_id'], body['scope'], body['page']) == (str(batch), COMPANY, str(page))
    assert body['profile'] and body['csrf_token']
    return body


def test_hll_history_delete(hll):
    from models import HllImport, HllWaybill, OperationLog
    clients, ids, data = hll
    c = clients('admin')
    content = _file([_row(i) for i in range(51)])
    batch = _commit(clients('sales'), content)['batch']
    number = _row(50)['订单号']
    detail = HISTORY + f'?batch={batch}&offset=50'
    assert number in soup(c.get(detail)).text
    assert c.post(URL + '/save', json=dict(data, carrier='货拉拉', waybill=number)).status_code == 200
    body = _form(c, batch)
    result = c.post(DELETE, data=body)
    assert result.status_code == 302 and urlsplit(result.location).path == HISTORY
    assert '暂无同步记录' in soup(c.get(result.location)).text
    assert number not in soup(clients('sales').get(detail)).text
    assert c.post(DELETE, data=body).status_code == 409
    with w.app.app_context():
        stats = w.db.session.get(HllImport, batch).stats
        assert stats['outcome'] == '同步成功' and 'records' not in stats
        assert HllWaybill.query.filter_by(batch_id=batch).count() == 51
        bill = HllWaybill.query.filter_by(waybill=number).one()
        assert str(bill.paid) == '199.22' and bill.phone == '13900001234'
        shipment = w.SalesShipment.query.one()
        assert (shipment.waybill, shipment.hll_scope, str(shipment.freight)) == (number, COMPANY, '913.47')
        assert {n.source_id for n in shipment.notes} == {n['source_id'] for n in data['notes']}
        log = OperationLog.query.filter_by(target_type='hll_import', target_id=batch).one()
        assert log.user_id == ids['users']['admin'] and '13900001234' not in log.operation_content
    again = _commit(c, content)
    assert again['skipped'] == 51 and again['batch'] != batch
    assert soup(c.get(HISTORY)).select_one(f'#batch-{again["batch"]}')


def test_history_delete_checks_role_scope_profile_and_csrf(hll, monkeypatch):
    clients = hll[0]
    c = clients('admin')
    batch = _commit(c, _file([_row()]))['batch']
    body = _form(c, batch)
    assert c.get(DELETE).status_code == 405
    for role in ('sales', 'warehouse', 'finance', 'viewer'):
        other = clients(role)
        if role in ('sales', 'warehouse'):
            assert not soup(other.get(HISTORY)).find('form', action=DELETE)
        assert other.post(DELETE, data=body, headers=AJAX).status_code == 403
    assert c.post(DELETE, data=dict(body, profile='x')).status_code == 403
    assert c.post(DELETE, data=dict(body, batch_id='0')).status_code == 400
    assert c.post(DELETE, data=dict(body, batch_id='99999')).status_code == 409
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', '888')
    assert c.post(DELETE, data=body).status_code == 403
    assert c.post(DELETE, data=dict(body, scope='888')).status_code == 409
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', COMPANY)
    monkeypatch.setitem(w.app.config, 'WTF_CSRF_ENABLED', True)
    body = _form(c, batch)
    assert c.post(DELETE, data=dict(body, csrf_token=''), headers=AJAX).status_code == 400
    assert c.post(DELETE, data=body).status_code == 302
    assert '暂无同步记录' in soup(c.get(HISTORY)).text


def test_history_delete_protects_pending_relay_and_keeps_success_time(relay):
    from models import HllImport
    send, users, _ = relay
    c = users['admin']
    job = _begin(send)
    assert _stage(send, job, 'authorize', **CHECK).json['data']['state'] == 'export'
    with w.app.app_context():
        batch = HllImport.query.one().id
    row = soup(c.get(HISTORY)).select_one(f'#batch-{batch}')
    assert '结果未知' in row.text and not row.find('form', action=DELETE)
    profile = c.get(VIEW + '/session').json['data']['profile']
    body = dict(batch_id=batch, scope=COMPANY, profile=profile, page=1)
    assert c.post(DELETE, data=body).status_code == 409
    assert _stage(send, job, 'download').status_code == 200
    assert send('file', file=_file(ROWS), **job).status_code == 200
    assert send('finish', 'sales', **job).json['data']['batch'] == batch
    before = send('inspect', 'warehouse').json['data']['last_success']
    assert before and c.post(DELETE, data=_form(c, batch)).status_code == 302
    assert send('inspect', 'warehouse').json['data']['last_success'] == before


def test_history_delete_legacy_summary_and_last_page(hll):
    from models import HllImport
    clients, ids, _ = hll
    c = clients('admin')
    with w.app.app_context():
        rows = [HllImport(scope=COMPANY, source='文件导入', operator_id=ids['users']['sales'],
                          created=datetime.now(), stats=dict(total=i, added=i)) for i in range(31)]
        w.db.session.add_all(rows)
        w.db.session.commit()
        oldest, latest = rows[0].id, rows[-1].id
    result = c.post(DELETE, data=_form(c, oldest, page=2))
    assert result.status_code == 302
    page = soup(c.get(result.location))
    assert len(page.select('tr[id^="batch-"]')) == 30 and page.select_one(f'#batch-{latest}')
    assert not page.find('a', string='下一页')
    assert not soup(c.get(HISTORY + '?page=2')).select_one(f'#batch-{oldest}')


def test_history_delete_audit_failure_rolls_back(hll, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    c = hll[0]('admin')
    batch = _commit(c, _file([_row()]))['batch']
    body = _form(c, batch)

    def fail(*args, **kwargs):
        raise SQLAlchemyError('audit')

    monkeypatch.setattr('routes.hll_enterprise.log_operation', fail)
    assert c.post(DELETE, data=body).status_code == 503
    assert _row()['订单号'] in soup(c.get(HISTORY)).text
