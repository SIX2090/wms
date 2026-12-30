"""Only synthetic shipments and in-memory carrier fixtures."""
from base64 import b64encode
from datetime import date, timedelta
from io import BytesIO
from uuid import uuid4

from PIL import Image
import pytest

from tests.test_sales_shipments import shipped, menu_documents, w, URL, soup  # noqa: F401


def picture(color='blue'):
    buffer = BytesIO()
    Image.new('RGB', (12, 10), color).save(buffer, 'PNG')
    return b64encode(buffer.getvalue()).decode()


@pytest.fixture
def trip(shipped, tmp_path, monkeypatch):
    clients, ids, doc = shipped
    monkeypatch.setenv('WMS_SHIPMENT_RECEIPT_DIR', str(tmp_path / 'archive'))
    doc.update(waybill='KY1234567890', signed=True, signed_at=doc['shipped_on']+'T00:00:00')
    doc['notes'][0].update(phone='13800000001', returned_on=doc['shipped_on'])
    c = clients('sales')
    res = c.post(URL + '/save', json=doc)
    assert res.status_code == 200, res.data
    doc.update(id=res.json['data']['id'], version=1)
    return clients, doc, f"{URL}/{doc['id']}/receipts"


def test_active_receipt_files(trip):
    clients, doc, path = trip
    client = clients('warehouse')
    upload = client.post(path, json=dict(version=1, action='upload', files=[dict(content=picture())]))
    assert upload.status_code == 200
    files = client.get(path).json['data']['files']
    assert len(files) == 1
    result = client.post(URL+'/kye', json=dict(action='records', waybill=doc['waybill']))
    assert result.json['data']['shipments'][0]['files'] == files


def test_track_registered_receipts(trip, monkeypatch):
    from services import runtime_status
    clients, doc, path = trip
    c = clients('warehouse')
    upload = c.post(path, json=dict(version=1, action='upload', files=[dict(content=picture())]))
    assert upload.status_code == 200
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: True)
    body = dict(action='records', waybill=doc['waybill'])
    res = c.post(URL+'/kye', json=body)
    assert res.status_code == 200
    row, = res.json['data']['shipments']
    assert row['freight'] == '913.47' and row['signed']
    assert [n['returned'] for n in row['notes']] == [doc['shipped_on'], '']
    assert c.get(row['files'][0]['url']).mimetype == 'image/png'
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert c.post(URL+'/kye', json=body).json['data']['shipments'][0]['freight'] == '913.47'
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    assert 'freight' not in c.post(URL+'/kye', json=body).json['data']['shipments'][0]
    assert not c.post(URL+'/kye', json=dict(body, waybill='KY1234567891')).json['data']['shipments']


def test_shipment_horizontal(trip):
    clients, doc, path = trip
    page = soup(clients('finance').get(URL))
    grid = page.select_one('#salesShipmentGroupedTable')
    assert len(grid.select('tbody > tr')) == 1
    assert [th.get_text(strip=True) for th in grid.select('thead th')][:15] == (
        '发货日期 送货单号 客户名称 物流公司 物流单号 物流签收 送货单签回 签回日期 回单照片 '
        '发货地址 收货地址 收货人电话 实际运费 备注 操作').split()
    assert '部分签回 1/2' in grid.text and '138****0001' in grid.text
    assert '13800000001' in page.select_one('details[data-phone]').text
    assert not page.select_one('details[data-phone]').has_attr('open')
    assert '13800000001' in str(soup(clients('sales').get(path[:-9])))
    assert not grid.select('[data-open-receipts]')
    assert 'KY1234567890' in soup(clients('sales').get(URL+'?receipt=pending')).text


def test_register_shipment_receipts(trip, monkeypatch):
    from services import kye_api, runtime_status
    clients, doc, path = trip
    c = clients('warehouse')
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    monkeypatch.setattr(kye_api, 'query_kye_receipts', lambda bill: dict(waybill=bill, sandbox=True, entries=[
        dict(kind='photo', value='data:image/png;base64,' + picture()),
        dict(kind='electronic', value='data:image/png;base64,' + picture('red')),
        dict(kind='photo', value='data:image/png;base64,AAAA')], skipped=0))
    before = c.post(path, json=dict(action='query', version=1))
    assert before.status_code == 200, before.data
    preview = before.json['data']
    assert len(preview['files']) == 2 and preview['failed'] == 1
    assert c.get(path).json['data']['files'] == []
    batch = [dict(content=f['content'], proof=f['proof']) for f in preview['files']]
    payload = dict(action='archive', version=1, files=batch)
    assert clients('sales').post(path, json=payload).status_code == 400
    assert c.post(path, json=dict(payload, files=[dict(batch[0], content=picture('yellow'))])).status_code == 400
    saved = c.post(path, json=payload)
    assert saved.status_code == 200, saved.data
    assert saved.json['data']['version'] == 2
    assert c.post(path, json=payload).status_code == 409
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: True)
    assert c.post(path, json=dict(action='query', version=2)).status_code == 503
    files = c.get(path).json['data']['files']
    assert {f['kind'] for f in files} == {'photo', 'electronic'}
    for f in files:
        assert c.get(f['url']).data.startswith(b'\x89PNG')
        assert 'attachment' in c.get(f['url']+'?download=1').headers['Content-Disposition']
    assert '部分签回 1/2' in soup(c.get(URL)).text
    finance = clients('finance')
    assert finance.get(path).status_code == 200
    assert finance.get(files[0]['url']+'?download=1').data == c.get(files[0]['url']).data
    assert soup(finance.get(URL)).select_one('[data-open-receipts]')
    for url in (path, files[0]['url']):
        assert clients('purchase').get(url, headers={'Accept':'application/json'}).status_code == 403
    for role in ('finance','purchase'):
        assert clients(role).post(path, json=payload).status_code == 403


def test_archive_receipts(trip):
    clients, doc, path = trip
    c = clients()
    payload = dict(action='upload', version=1, files=[dict(content=picture())]*2)
    assert c.post(path, json=payload).status_code == 200
    old = c.get(path).json['data']
    assert len(old['files']) == 1
    assert c.post(path, json=dict(payload, version=2)).status_code == 200
    assert len(c.get(path).json['data']['files']) == 1
    doc.update(waybill='KY987654321', version=c.get(path).json['data']['version'])
    assert c.post(URL+'/save', json=doc).status_code == 409
    assert c.post(URL+'/save', json=dict(doc, confirm_change=True)).status_code == 200
    assert not c.get(path).json['data']['files']
    assert c.get(old['files'][0]['url']).status_code == 404
    assert c.post(path, json=payload).status_code == 409
    assert c.post(URL+'/save', json=dict(doc, key=uuid4().hex, id=None)).status_code == 409


def test_receipt_dates_and_upload(trip):
    clients, doc, path = trip
    c = clients('sales')
    for bad in ('not-image',picture()[:12]):
        assert c.post(path,json=dict(action='upload',version=1,files=[dict(content=bad)])).status_code == 400
    for offset in (-1,1):
        doc['notes'][0]['returned_on'] = (date.today()+timedelta(days=offset)).isoformat()
        assert c.post(URL+'/save', json=doc).status_code == 400
    assert not c.get(path).json['data']['files']
    assert c.post(path,json=dict(action='upload',version=1,files=[dict(content=picture())])).status_code == 200
    assert c.post(URL+'/save', json=doc).status_code == 409

def test_receipt_bytes(trip):
    from services.shipment_receipts import receipt_bytes, _path
    from models import ShipmentReceipt
    clients, doc, path = trip
    c = clients()
    assert c.post(path,json=dict(action='upload',version=1,files=[dict(content=picture())])).status_code == 200
    with w.app.app_context():
        record = ShipmentReceipt.query.one()
        assert b64encode(receipt_bytes(record)).decode() == picture()
        folder = _path(record.storage_key)
        folder.write_bytes(b'corrupt')
        with pytest.raises(ValueError):
            receipt_bytes(record)


def test_preview_receipts(trip, monkeypatch):
    import requests
    from services.shipment_receipts import preview_receipts
    from models import SalesShipment
    clients,doc,path = trip
    calls = []
    def get(self,url,*,timeout,stream,allow_redirects):
        assert not self.trust_env and not allow_redirects and stream
        calls.append(url)
        response = requests.Response()
        response.status_code = 302 if url.endswith('expired') else 200
        response._content_consumed = True
        from base64 import b64decode
        response._content = b64decode(picture())
        return response
    monkeypatch.setattr(requests.Session,'get',get)
    base='https://api.ky-express.com/router/download/waybill_upload_image_receipt/'
    with w.app.app_context():
        row=w.db.session.get(SalesShipment,doc['id'])
        payload=dict(waybill=doc['waybill'], sandbox=False, skipped=0, entries=[
            dict(kind='photo', value=v) for v in [base+'demo',base+'expired',base+'../x',
            'https://evil.invalid/image', 'https://api.ky-express.com@evil.invalid/image']])
        result=preview_receipts(row,1,payload)
        assert len(result['files'])==1 and result['failed']==4
        assert calls==[base+'demo',base+'expired']
        with pytest.raises(ValueError):
            preview_receipts(row,1,dict(payload,waybill='KY999999'))


def test_shipment_schema_restore(tmp_path):
    import sqlite3
    from sqlalchemy import MetaData
    from schema_upgrade import apply_schema_upgrade
    from models import SalesShipment, ShipmentNote, ShipmentReceipt
    schema = MetaData()
    for model in [w.User, SalesShipment, ShipmentNote, ShipmentReceipt]:
        model.__table__.to_metadata(schema)
    con = sqlite3.connect(':memory:')
    try:
        con.execute('CREATE TABLE sales_shipment(id INTEGER PRIMARY KEY, request_key TEXT, version INTEGER, '
                    'shipped_on DATE,carrier TEXT,waybill TEXT,origin TEXT,freight NUMERIC,payment TEXT,'
                    'signed BOOLEAN,remark TEXT,operator_id INTEGER)')
        con.execute('CREATE TABLE shipment_note(id INTEGER PRIMARY KEY, shipment_id INTEGER, source_id INTEGER, '
                    'number TEXT,customer TEXT,contract_no TEXT,project_name TEXT,destination TEXT,returned_on DATE)')
        con.execute("INSERT INTO sales_shipment VALUES (1,'a',1,'2026-01-01','货拉拉','S1','甲',44.5,'月结',1,'',1)")
        con.execute("INSERT INTO shipment_note VALUES (1,1,NULL,'S','乙',NULL,NULL,'丙','2026-02-02')")
        con.commit()
        assert apply_schema_upgrade(con,schema) >= 3
        assert apply_schema_upgrade(con,schema) == 0
        assert con.execute('SELECT freight,payment,signed,signed_at FROM sales_shipment').fetchone()==(44.5,'月结',1,None)
        assert con.execute('SELECT returned_on,phone FROM shipment_note').fetchone()==('2026-02-02',None)
        assert not con.execute('SELECT * FROM shipment_receipt').fetchall()
    finally:
        con.close()


def test_shipment_storage_failure_and_permissions(trip,monkeypatch,tmp_path):
    clients,doc,path = trip
    c=clients()
    payload=dict(action='upload',version=1,files=[dict(content=picture())])
    with monkeypatch.context() as m:
        m.delenv('WMS_SHIPMENT_RECEIPT_DIR')
        assert c.post(path,json=payload).status_code==400
    with monkeypatch.context() as m:
        from sqlalchemy.exc import SQLAlchemyError
        def broken():
            raise SQLAlchemyError('storage fixture')
        m.setattr(w.db.session,'commit',broken)
        assert c.post(path,json=payload).status_code==503
    assert not list((tmp_path/'archive').iterdir())
    assert c.get(path).json['data']['version']==1
    assert c.post(path,json=payload).status_code==200
    url=c.get(path).json['data']['files'][0]['url']
    assert c.get(url.replace(path,URL+'/999/receipts')).status_code==404
    assert c.post(path,json=dict(payload,version=2,action='archive')).status_code==400


def test_sales_shipment_history(trip,monkeypatch):
    from services import kye_api, runtime_status
    clients, doc, path = trip
    endpoint=URL+'/kye/history'
    monkeypatch.setattr(runtime_status,'external_operations_paused',lambda:False)
    def denied(start,end,page,*,show_price):
        assert isinstance(show_price, bool)
        raise kye_api.KyePermissionError('无查询权限（10108）')
    monkeypatch.setattr(kye_api,'query_kye_history',denied)
    query=dict(start=doc['shipped_on'],end=doc['shipped_on'])
    assert clients('finance').post(endpoint,json=query).status_code==403
    assert clients('sales').post(endpoint,json=dict(query,page=0)).status_code==400
    response=clients('warehouse').post(endpoint,json=query)
    assert response.status_code==502 and '10108' in response.json['msg']


def test_shipment_recheck_and_trace(shipped):
    from models import StockTransaction
    clients, ids, doc = shipped
    c = clients('sales')
    with w.app.app_context():
        before = StockTransaction.query.count(), w.db.session.get(w.Material, ids['material']).stock
    doc.update(shipped_on=(date.today() - timedelta(days=1)).isoformat(), notes=doc['notes'][:1])
    note = doc['notes'][0]
    note['returned_on'] = doc['shipped_on']
    record = c.post(URL + '/save', json=doc).json['data']
    doc.update(id=record['id'], version=1)
    note['returned_on'] = date.today().isoformat()
    assert c.post(URL + '/save', json=doc).status_code == 200
    with w.app.app_context():
        assert before == (StockTransaction.query.count(), w.db.session.get(w.Material, ids['material']).stock)
        w.db.session.get(w.OutOrder, note['source_id']).status = 'pending'
        w.db.session.commit()
    history = soup(c.get(URL + '?receipt=returned')).text
    assert note['number'] in history and note['returned_on'] in history and doc['waybill'] in history


def test_shipment_electronic_only_and_changed_bill(trip, monkeypatch):
    from services import kye_api, runtime_status
    clients, doc, path = trip
    c = clients('warehouse')
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    entries = []
    monkeypatch.setattr(kye_api, 'query_kye_receipts', lambda bill: dict(
        waybill=bill, sandbox=True, entries=entries, skipped=0))
    query = dict(action='query', version=1)
    assert c.post(path, json=query).json['data']['files'] == []
    entries.append(dict(kind='electronic', value='data:image/png;base64,' + picture()))
    item, = c.post(path, json=query).json['data']['files']
    assert item['kind'] == 'electronic'
    doc.update(waybill='KY9876543210')
    assert clients('sales').post(URL + '/save', json=doc).status_code == 200
    payload = dict(action='archive', version=1, files=[dict(content=item['content'], proof=item['proof'])])
    assert c.post(path, json=payload).status_code == 409
    changed = c.get(path).json['data']
    assert changed['version'] > 1 and changed['waybill'] == doc['waybill']
    rejected = c.post(path, json=dict(payload, version=changed['version']))
    assert rejected.status_code == 400 and '不匹配' in rejected.json['msg']
    assert not c.get(path).json['data']['files']

@pytest.mark.parametrize('alias', ['跨越物流', '跨越'])
def test_kye_identity(trip, alias):
    from models import SalesShipment
    clients, doc, path = trip
    c = clients('warehouse')
    with w.app.app_context():
        original = w.db.session.get(SalesShipment, doc['id'])
        original.carrier = '跨越物流'
        w.db.session.commit()
        doc['version'] = original.version
    other = dict(doc, id=None, key=uuid4().hex, carrier='跨越速运', waybill=doc['waybill'].lower())
    assert c.post(URL+'/save', json=other).status_code == 409
    assert c.post(URL+'/save', json=dict(doc, carrier=alias)).status_code == 200
    assert c.post(URL+'/save', json=dict(other, carrier=alias)).status_code == 409
    with w.app.app_context():
        assert SalesShipment.query.count() == 1
        row = w.db.session.get(SalesShipment, doc['id'])
        assert row.signed and str(row.freight) == '913.47'


def test_replacement_and_old_photos(trip):
    from models import SalesShipment
    clients, doc, path = trip
    c = clients('sales')
    payload = dict(action='upload', version=1, files=[dict(content=picture())])
    data = c.post(path, json=payload).json['data']
    doc.update(version=data['version'], waybill='KY987652221', confirm_change=True)
    assert c.post(URL+'/save', json=doc).status_code == 200
    with w.app.app_context():
        row = w.db.session.get(SalesShipment, doc['id'])
        assert not row.signed and row.signed_at is None and row.freight is None
        assert any(n.returned_on for n in row.notes)
    assert c.get(data['files'][0]['url']).status_code == 404
    current = clients('finance').get(path).json['data']
    assert current['files'] == []
    old, = current['history']
    assert old['waybill'] == 'KY1234567890'
    assert b64encode(clients('finance').get(old['url']+'&download=1').data).decode() == picture()
    assert clients('purchase').get(old['url'], headers={'Accept':'application/json'}).status_code == 403
    assert c.get(old['url'].replace(path, URL+'/999/receipts')).status_code == 404
    assert soup(clients('finance').get(URL)).select_one('[data-open-receipts]')


def test_legacy_photos_separate(trip):
    clients, doc, path = trip
    c = clients('warehouse')
    payload = dict(action='upload', version=1, files=[dict(content=picture())])
    data = c.post(path, json=payload).json['data']
    doc.update(version=data['version'], waybill='KY987652221', confirm_change=True)
    assert c.post(URL+'/save', json=doc).status_code == 200
    assert c.get(path).json['data'].get('history'), '缺少历史回单入口'


def test_hidden_price_replacement_and_correction(trip):
    from models import SalesShipment
    clients, doc, path = trip
    c = clients('warehouse')
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    doc.pop('freight')
    doc.update(waybill='KY999999000')
    for opts in [{}, dict(carrier='货拉拉', correct_waybill=True)]:
        response = c.post(URL+'/save', json=dict(doc, **opts))
        assert response.status_code == 400 and b'913.47' not in response.data
    assert c.post(URL+'/save', json=dict(doc, correct_waybill=True)).status_code == 200
    with w.app.app_context():
        row = w.db.session.get(SalesShipment, doc['id'])
        assert row.signed and row.signed_at and str(row.freight) == '913.47'


def test_omitted_signoff_time(trip):
    clients, doc, path = trip
    doc.pop('signed_at')
    for note in doc['notes']:
        note['returned_on'] = None
    doc['shipped_on'] = (date.today() + timedelta(days=1)).isoformat()
    c = clients('warehouse')
    assert c.post(URL+'/save', json=doc).status_code == 400
    assert c.get(path).json['data']['version'] == 1
    assert c.post(URL+'/save', json=dict(doc, signed=False)).status_code == 200


@pytest.mark.parametrize('days,phrase', [(-1,'晚于'), (7,'七天')])
def test_history_range_input(trip, monkeypatch, days, phrase):
    from services import runtime_status
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    clients, doc, path = trip
    query = dict(start=doc['shipped_on'], end=(date.today()+timedelta(days=days)).isoformat())
    r = clients('sales').post(URL+'/kye/history', json=query)
    assert r.status_code == 400 and phrase in r.json['msg']


def test_timeout_tracking_only(trip, monkeypatch):
    from services import runtime_status, kye_api
    from tests.test_kye_api import BASE, ROUTE, BILL
    import requests
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    for k in ['APP_KEY','APP_SECRET','PLATFORM_FLAG','CUSTOMER_CODE']:
        monkeypatch.setenv('WMS_KYE_'+k, 'fixture')
    monkeypatch.setenv('WMS_KYE_ENV','sandbox')
    monkeypatch.setattr(kye_api._Client, '_token', lambda *args: 'fixture')
    calls = []

    def post(session, url, **kw):
        method = kw['headers']['method']
        calls.append(method)
        if method == BASE:
            raise requests.Timeout('private')
        assert method == ROUTE
        r = requests.Response()
        r.status_code = 200
        r._content = ('{"code":10000,"data":{"esWaybill":[{"waybillNumber":"' + BILL +
                      '","exteriorRouteList":[{"id":100,"routeStep":"signed"}]}]}}').encode()
        r._content_consumed = True
        return r

    monkeypatch.setattr(requests.Session, 'post', post)
    r = trip[0]('sales').post(URL+'/kye',json=dict(waybill=BILL))
    assert r.status_code == 200 and calls == [BASE, ROUTE]
    assert r.json['data']['tracking'] and 'signed' not in r.json['data'] and b'private' not in r.data
