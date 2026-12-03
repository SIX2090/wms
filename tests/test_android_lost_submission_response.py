"""Replay after a one-shot forwarder discards the response of a committed native request."""
from contextlib import contextmanager
from datetime import date, datetime
from http.client import HTTPConnection, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import sys
from threading import Thread
from wsgiref.simple_server import make_server

import pytest

from tests.test_android_audit_batch2_20261203 import _ctx, _seed_stock
from tests.test_android_field_data_20261203 import material


def http_post(port, path, body, headers):
    connection = HTTPConnection('127.0.0.1', port, timeout=8)
    try:
        connection.request('POST', path, body=body, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


@contextmanager
def serving(server):
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


@contextmanager
def one_shot_forwarder(wms, tcp):
    received = []

    def remember(path, key, body, status, response):
        received.append(dict(path=path, key=key, request=json.loads(body), status=status, response=json.loads(response)))

    if not tcp:
        backend = wms.app.test_client(use_cookies=False)

        def submit(path, body, headers):
            result = backend.post(path, data=body, headers=headers)
            remember(path, headers['X-Idempotency-Key'], body, result.status_code, result.data)
            if len(received) == 1:
                raise RemoteDisconnected('forwarder discarded committed response')
            return result.status_code, result.data

        yield submit, received
        return

    # Linux CI's verified network-none container has its own loopback namespace.
    with serving(make_server('127.0.0.1', 0, wms.app)) as backend_port:
        class OneShotProxy(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                headers = {name: self.headers[name] for name in ('Content-Type', 'Authorization', 'X-Idempotency-Key')}
                status, response = http_post(backend_port, self.path, body, headers)
                remember(self.path, headers['X-Idempotency-Key'], body, status, response)
                if len(received) == 1:
                    self.close_connection = True
                    return  # The upstream response is complete. Close downstream TCP without a status line.
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        with serving(HTTPServer(('127.0.0.1', 0), OneShotProxy)) as proxy_port:
            yield lambda path, body, headers: http_post(proxy_port, path, body, headers), received


@pytest.mark.parametrize('tcp', [False, pytest.param(True, marks=pytest.mark.skipif(
    sys.platform != 'linux', reason='Windows LPAC denies loopback TCP; real proxy runs in isolated Linux CI'))],
    ids=['wsgi-forwarder', 'tcp-forwarder'])
@pytest.mark.parametrize('operation', ['inbound', 'outbound', 'stocktake'])
def test_replay_uses_original_warehouse_key_and_committed_document(tcp, operation, record_property):
    with _ctx() as (w, client, ids):
        mat = material(w, ids)
        a = w.db.session.get(w.Warehouse, ids['wa_id'])
        b = w.db.session.get(w.Warehouse, ids['wb_id'])
        _seed_stock(w, mat, 2, a)
        _seed_stock(w, mat, 10, b)
        batch = w.InventoryCheck(check_no='CK-LOST-1', date=date.today(), warehouse=b.name,
                                 status='pending', operator_id=ids['wh_user_id'], frozen_at=datetime.now())
        w.db.session.add(batch)
        w.db.session.commit()
        warehouse_id, batch_id = b.id, batch.id
        code = mat.code
        request = {'warehouse_code': b.code, 'lines': [{'material_code': code, 'quantity': 2}]}
        key = 'lost-response-' + operation
        if operation == 'inbound':
            key = 'G-receive-001'
            request['business_type'] = '其他入库'
            request['lines'][0]['quantity'] = 3
        if operation == 'stocktake':
            request.update(check_id=batch_id, lines=[{'material_code': code, 'actual_stock': 8}])
        endpoint = '/api/' + operation
        request['request_id'] = key
        headers = {**ids['login_token']('b2_wh'), 'Content-Type': 'application/json', 'X-Idempotency-Key': key}
        body = json.dumps(request).encode('utf-8')
        orders = {'inbound': w.InOrder, 'outbound': w.OutOrder, 'stocktake': w.InventoryCheckScan}[operation]
        number = 'check_no' if operation == 'stocktake' else 'order_no'

        def snapshot():
            w.db.session.expire_all()
            documents = [(getattr(doc, number), doc.warehouse, doc.status, doc.operator_id) for doc in orders.query.all()]
            lines = [
                dict(number=getattr(doc, number), date=doc.date.isoformat(), material_id=row.material_id,
                     material_code=code, row_id=row.id,
                     quantity=row.actual_stock if operation == 'stocktake' else row.quantity,
                     source_line=getattr(row, 'batch_item_id', None) if operation == 'stocktake'
                     else getattr(row, 'source_purchase_order_item_id', None) or getattr(row, 'source_sales_order_item_id', None))
                for doc in orders.query.all() for row in doc.items
            ]
            return dict(documents=documents, lines=lines, warehouse_a=w.get_warehouse_stock_quantities(a)[mat.id],
                        warehouse_b=w.get_warehouse_stock_quantities(b)[mat.id], total=mat.stock,
                        movements=[(row.id, row.warehouse_id, row.quantity) for row in w.StockTransaction.query.order_by(w.StockTransaction.id)],
                        receipt_count=w.MobileApiRequest.query.filter_by(user_id=ids['wh_user_id'], request_key=key).count())

        before = snapshot()
        with one_shot_forwarder(w, tcp) as (submit, received):
            with pytest.raises(RemoteDisconnected):
                submit(endpoint, body, headers)
            status = received[0]['status']
            assert status == 200, received[0]
            committed = snapshot()
            assert len(committed['documents']) == committed['receipt_count'] == 1
            assert committed['documents'][0][0] == received[0]['response']['data'][number]
            assert committed['documents'][0][1] == b.name
            assert len(committed['lines']) == 1 and committed['lines'][0]['material_id'] == mat.id
            assert committed['lines'][0]['quantity'] == (8 if operation == 'stocktake' else request['lines'][0]['quantity'])
            assert committed['documents'][0][3] == ids['wh_user_id']
            delta = {'inbound': 3, 'outbound': -2, 'stocktake': 0}[operation]
            assert (committed['warehouse_a'], committed['warehouse_b'], committed['total']) == (2, 10 + delta, 12 + delta)
            if delta:
                assert committed['documents'][0][2] == 'completed'
                assert [(row[1], row[2]) for row in committed['movements'][len(before['movements']):]] == [(warehouse_id, delta)]
            else:
                scan = w.InventoryCheckScan.query.one()
                assert scan.check_id == batch_id and batch.status == 'pending'
                assert committed['movements'] == before['movements']
            status, replay = submit(endpoint, body, headers)
            assert status == 200 and json.loads(replay) == received[0]['response']
            assert received[0] == received[1]
            after = snapshot()
            assert after == committed
            record_property('forwarded_requests', json.dumps(received, ensure_ascii=False))
            record_property('inventory_snapshots', json.dumps([before, committed, after], ensure_ascii=False))
