"""跨越企业运单只保存平台快照，实际发货仍由经办人核对。"""
from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from tests.test_sales_shipments import URL, shipped, menu_documents, w, soup  # noqa: F401

VIEW = URL + '/kye/enterprise'
SYNC = VIEW + '/sync'
DAY = date.today()
RANGE = dict(start=str(DAY), end=str(DAY))


@pytest.fixture
def enterprise(shipped, monkeypatch):
    from services import kye_api, runtime_status
    clients, _, data = shipped
    for k in ('APP_KEY', 'APP_SECRET', 'CUSTOMER_CODE', 'PLATFORM_FLAG'):
        monkeypatch.setenv('WMS_KYE_' + k, 'fixture')
    monkeypatch.setenv('WMS_KYE_ENV', 'sandbox')
    monkeypatch.setenv('WMS_KYE_SYNC_ENV', 'sandbox')
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    rows = [dict(waybillNumber=f'KY1100000{i:03}', pickupTime=f'{DAY} 11:20:00',
                 sendPerson=f'寄件员{i}', sendMobile='13800000001', collectMobile='13900000002',
                 address='合成起点', collectAddress='合成终点', totalAmount='876.54',
                 waybillSource='20' if i else '10', receiptFlag='10') for i in range(21)]
    calls = []

    def query(self, method, payload):
        assert method == 'open.api.openCommon.queryWaybillInfo' and self.key == 'fixture'
        calls.append(payload)
        size, page = payload['pageSize'], payload['page']
        return dict(rowTotal=len(rows), pageTotal=(len(rows)+size-1)//size, page=page, pageSize=size,
                    esWaybills=rows[(page-1)*size:page*size])

    monkeypatch.setattr(kye_api._Client, '_call', query)
    return clients, data, rows, calls


def test_sales_shipment_enterprise_sync(enterprise):
    clients, data, rows, calls = enterprise
    c = clients('sales')
    assert soup(c.get(URL)).find('a', href=VIEW)
    r = c.post(SYNC, json=RANGE)
    assert r.status_code == 200 and r.json['data']['added'] == 21
    assert [x['page'] for x in calls] == [1, 2]
    assert c.post(SYNC, json=RANGE).json['data']['added'] == 0
    assert c.post(SYNC, json={**RANGE, 'start': str(DAY-timedelta(days=7))}).status_code == 400
    assert c.post(SYNC, json={**RANGE, 'customerCode':'other'}).status_code == 400
    assert c.post(SYNC, json={**RANGE, 'end': str(DAY+timedelta(days=1))}).status_code == 400
    page = c.get(VIEW).get_data(as_text=True)
    for text in ('寄件员20', '寄件员0', '系统对接', '非系统对接', '合成终点', '13900000002'):
        assert text in page
    assert '876.54' not in page and 'fixture' not in page
    assert len(calls) == 4
    with w.app.app_context():
        assert w.SalesShipment.query.count() == 0
    assert clients('finance').post(SYNC, json=RANGE).status_code == 403
    read = clients('finance').get(VIEW).get_data(as_text=True)
    assert '合成终点' in read and '立即同步' not in read and '关联送货单' not in read


def test_sales_shipment_enterprise(enterprise, monkeypatch):
    clients, data, rows, calls = enterprise
    c = clients('warehouse')
    # 只模拟正式环境的登记权限，_call 已由本地合成数据替换。
    monkeypatch.setenv('WMS_KYE_ENV', 'production')
    rows[:] = rows[:2]
    bill = rows[1]['waybillNumber']
    assert c.post(SYNC, json=RANGE).status_code == 200
    path = soup(c.get(VIEW + '?q=' + bill)).find('a', string='关联送货单')['href']
    page = soup(c.get(path))
    for name, value in [('waybill', bill), ('origin', '合成起点'), ('carrier', '跨越速运')]:
        assert page.select_one(f'[name={name}]')['value'] == value
    assert '合成终点' in str(page)
    data.update(waybill=bill.lower(), carrier='跨越', kye_id=int(page.select_one('#shipmentForm')['data-kye-id']))
    assert c.post(URL + '/save', json={**data,'waybill':'KY11111111'}).status_code == 409
    result = c.post(URL + '/save', json=data)
    assert result.status_code == 200
    assert c.get(path).status_code == 409
    rows[1].update(address='变更起点', operateEndTime=f'{DAY} 12:00:00')
    assert c.post(SYNC, json=RANGE).json['data']['added'] == 0
    assert bill not in c.get(VIEW + '?pending=1').get_data(as_text=True)
    assert bill in c.get(VIEW + '?q=寄件员1').get_data(as_text=True)
    assert bill not in c.get(VIEW + '?q=寄件员0').get_data(as_text=True)
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        assert str(row.freight) == '913.47' and not row.signed and row.origin == '发货路3号'
        assert all(n.returned_on is None for n in row.notes)
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert '913.47' not in c.get(VIEW).get_data(as_text=True)


def test_kye_sandbox_preview_and_scope(enterprise, monkeypatch):
    from models import KyeWaybill
    clients, data, rows, _ = enterprise
    c = clients('warehouse')
    assert c.post(SYNC, json=RANGE).status_code == 200
    assert '关联送货单' not in c.get(VIEW).get_data(as_text=True)
    with w.app.app_context():
        data.update(waybill=rows[0]['waybillNumber'], kye_id=KyeWaybill.query.filter_by(
            waybill=rows[0]['waybillNumber']).one().id)
    for env in ('sandbox', 'production'):
        monkeypatch.setenv('WMS_KYE_ENV', env)
        assert c.get(URL + '/new?kye_id=' + str(data['kye_id'])).status_code == 400
        assert c.post(URL + '/save', json=data).status_code == 409
    assert '合成终点' not in c.get(VIEW).get_data(as_text=True)


def test_kye_paging_and_failed_refresh(enterprise, monkeypatch):
    clients, _, rows, calls = enterprise
    c = clients('sales')
    rows.extend(dict(rows[0], waybillNumber=f'KY33333333{i:02}') for i in range(11))
    assert c.post(SYNC, json=RANGE).json['data']['added'] == 32
    assert len(soup(c.get(VIEW)).select('#kyeEnterpriseTable tbody tr')) == 30
    assert len(soup(c.get(VIEW + '?page=2')).select('#kyeEnterpriseTable tbody tr')) == 2
    rows[0]['address'] = '不应保存'
    rows[-1]['waybillNumber'] = ''
    assert c.post(SYNC, json=RANGE).status_code == 502
    page = c.get(VIEW + '?q=KY1100000000').get_data(as_text=True)
    assert '合成起点' in page and '不应保存' not in page
    rows.clear()
    assert c.post(SYNC, json=RANGE).json['data']['total'] == 0
    assert '合成起点' in c.get(VIEW).get_data(as_text=True)


def test_sync_kye_waybills(enterprise, monkeypatch):
    from services import kye_api, runtime_status
    clients, data, rows, calls = enterprise
    c = clients('warehouse')
    rows[-1]['waybillNumber'] = rows[0]['waybillNumber']
    assert c.post(SYNC, json=RANGE).status_code == 502
    assert '合成终点' not in c.get(VIEW).get_data(as_text=True)
    rows.pop()
    assert c.post(SYNC, json=RANGE).status_code == 200

    def denied(*args, **kwargs):
        raise kye_api.KyePermissionError('查询未成功（10108），请核对应用授权和运单所属渠道')

    monkeypatch.setattr(kye_api._Client, '_call', denied)
    assert c.post(SYNC, json=RANGE).status_code == 502
    page = c.get(VIEW).get_data(as_text=True)
    assert '10108' in page and '合成终点' in page
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: True)
    assert c.post(SYNC, json=RANGE).status_code == 503
    monkeypatch.setenv('WMS_KYE_CUSTOMER_CODE', 'other')
    assert '合成终点' not in c.get(VIEW).get_data(as_text=True)


def test_register_kye_sync(enterprise, monkeypatch):
    from services import kye_enterprise as service
    clients, _, _, calls = enterprise
    scheduler = Mock()
    service.register_kye_sync(scheduler, w.app)
    job = scheduler.add_job.call_args
    assert job.kwargs['max_instances'] == 1
    job.args[0]()
    assert len(calls) == 2 and calls[0]['beginTime'][:10] == str(DAY-timedelta(days=6))
    assert '合成终点' in clients('sales').get(VIEW).get_data(as_text=True)
    with service._sync_lock:
        assert clients('warehouse').post(SYNC, json=RANGE).status_code == 409
    monkeypatch.setenv('WMS_KYE_SYNC_ENV', 'production')
    job.args[0]()
    assert len(calls) == 2


def test_scheduled_sync(enterprise, monkeypatch):
    from services import kye_enterprise, runtime_status
    _, _, _, calls = enterprise
    scheduler = Mock()
    kye_enterprise.register_kye_sync(scheduler, w.app)
    job = scheduler.add_job.call_args
    assert job.kwargs['minutes'] == 30 and job.kwargs['id'] == 'kye_enterprise_sync'
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: True)
    job.args[0]()
    assert not calls
    monkeypatch.delenv('WMS_KYE_SYNC_ENV')
    scheduler.reset_mock()
    kye_enterprise.register_kye_sync(scheduler, w.app)
    scheduler.add_job.assert_not_called()
