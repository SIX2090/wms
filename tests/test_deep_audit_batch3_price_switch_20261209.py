# -*- coding: utf-8 -*-
"""深度体检第 3 批回归：price_dimension_enabled=0/1 双态测试（数据导出、单据 Excel 模板打印、移动端 Native API）。"""
from datetime import date
import io
import openpyxl
import pytest
from werkzeug.security import generate_password_hash

import app as w


def _sc(model, **kw):
    d = {}
    for c in model.__table__.columns:
        if c.name in kw:
            d[c.name] = kw[c.name]
        elif not c.nullable and not c.primary_key and c.default is None and c.server_default is None:
            t = str(c.type).upper()
            d[c.name] = 1 if 'INT' in t else (1.0 if ('FLOAT' in t or 'NUM' in t) else (False if 'BOOL' in t else ''))
    return model(**d)


@pytest.fixture
def price_env():
    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        u = w.User(username='admin', role='admin', status='normal', password_hash=generate_password_hash('Test@12345'))
        wh1 = _sc(w.Warehouse, code='WH01', name='主仓', status='active', is_default=True)
        wh2 = _sc(w.Warehouse, code='WH02', name='辅仓', status='active', is_default=False)
        unit = _sc(w.Unit, code='PCS', name='个')
        sup = _sc(w.Supplier, code='S1', name='供应商A')
        cust = _sc(w.Customer, code='C1', name='客户A')
        w.db.session.add_all([u, wh1, wh2, unit, sup, cust])
        w.db.session.flush()
        m1 = _sc(w.Material, code='M1', name='料A', spec='S', unit_id=unit.id, price=77.77, stock=100, status='active')
        w.db.session.add(m1)
        w.db.session.flush()
        from services.warehouse_stock_service import apply_opening_balance
        apply_opening_balance(m1, 100.0, warehouse=wh1, operator_id=u.id, remark='期初')

        ino = _sc(w.InOrder, order_no='IN1', date=date.today(), business_type='采购入库', warehouse='主仓', supplier_id=sup.id, status='completed', total_amount=777.7, operator_id=u.id)
        w.db.session.add(ino); w.db.session.flush()
        w.db.session.add(_sc(w.InOrderItem, in_order_id=ino.id, material_id=m1.id, quantity=10, price=77.77, amount=777.7))

        outo = _sc(w.OutOrder, order_no='OUT1', date=date.today(), business_type='其他出库', warehouse='主仓', customer='客户A', status='completed', total_amount=388.85, operator_id=u.id)
        w.db.session.add(outo); w.db.session.flush()
        w.db.session.add(_sc(w.OutOrderItem, out_order_id=outo.id, material_id=m1.id, quantity=5, price=77.77, amount=388.85))

        tr = _sc(w.TransferOrder, transfer_no='TR1', date=date.today(), from_warehouse='主仓', to_warehouse='辅仓', from_location='', to_location='', status='completed', operator_id=u.id)
        w.db.session.add(tr); w.db.session.flush()
        w.db.session.add(_sc(w.TransferOrderItem, transfer_order_id=tr.id, material_id=m1.id, quantity=2, price=77.77, amount=155.54))

        aso = _sc(w.AfterSaleOutOrder, order_no='AS1', date=date.today(), warehouse='主仓', customer_id=cust.id, status='completed', total_amount=77.77, operator_id=u.id)
        w.db.session.add(aso); w.db.session.flush()
        w.db.session.add(_sc(w.AfterSaleOutOrderItem, after_sale_out_order_id=aso.id, material_id=m1.id, quantity=1, price=77.77, amount=77.77))

        pr = _sc(w.PurchaseRequest, request_no='PR1', status='approved', operator_id=u.id)
        w.db.session.add(pr); w.db.session.flush()
        w.db.session.add(_sc(w.PurchaseRequestItem, purchase_request_id=pr.id, material_id=m1.id, quantity=4, estimated_price=77.77, estimated_amount=311.08))

        po = _sc(w.PurchaseOrder, order_no='PO1', supplier_id=sup.id, status='pending', total_amount=311.08, operator_id=u.id)
        w.db.session.add(po); w.db.session.flush()
        w.db.session.add(_sc(w.PurchaseOrderItem, purchase_order_id=po.id, material_id=m1.id, quantity=4, price=77.77, amount=311.08))

        so = _sc(w.SalesOrder, order_no='SO1', customer_id=cust.id, warehouse_id=wh1.id, warehouse='主仓', status='confirmed', total_amount=777.7, untaxed_amount=688.23, tax_amount=89.47, shipped_amount=388.85, remaining_amount=388.85, operator_id=u.id)
        w.db.session.add(so); w.db.session.flush()
        w.db.session.add(_sc(w.SalesOrderItem, sales_order_id=so.id, material_id=m1.id, quantity=10, price=77.77, amount=777.7, tax_rate=0.13))

        so_out = _sc(w.OutOrder, order_no='SOUT1', date=date.today(), business_type='销售出库', warehouse='主仓', customer='客户A', status='completed', total_amount=388.85, operator_id=u.id, source_sales_order_id=so.id)
        w.db.session.add(so_out); w.db.session.flush()
        w.db.session.add(_sc(w.OutOrderItem, out_order_id=so_out.id, material_id=m1.id, quantity=5, price=77.77, amount=388.85))

        bom = _sc(w.BOM, bom_no='BOM1', product_code='P1', product_name='成品', version='V1', status='active', total_cost=155.54)
        w.db.session.add(bom); w.db.session.flush()
        w.db.session.add(_sc(w.BOMItem, bom_id=bom.id, material_id=m1.id, quantity=2, unit_id=unit.id, unit_cost=77.77, total_cost=155.54))

        sub = _sc(w.SubcontractOrder, order_no='SC1', supplier_id=sup.id, status='processing', operator_id=u.id)
        w.db.session.add(sub); w.db.session.flush()
        sr = _sc(w.SubcontractReceive, receive_no='SR1', subcontract_order_id=sub.id, supplier_id=sup.id, warehouse='主仓', status='completed', operator_id=u.id)
        w.db.session.add(sr); w.db.session.flush()
        w.db.session.add(_sc(w.SubcontractReceiveItem, subcontract_receive_id=sr.id, material_id=m1.id, quantity=3, price=33.33, amount=99.99))

        w.db.session.commit()
        ids = dict(wh1=wh1.id, ino=ino.id, outo=outo.id, tr=tr.id, aso=aso.id, po=po.id, so=so.id, bom=bom.id, sr=sr.id)

    c = w.app.test_client()
    r = c.post('/login', data={'username': 'admin', 'password': 'Test@12345'})
    assert r.status_code == 302
    yield c, ids
    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()


_PRICE_SENTINELS = ('77.77', '777.7', '388.85', '155.54', '311.08', '688.23', '33.33', '99.99')


def _workbook_contains_any_price(xlsx_bytes):
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    hits = []
    for ws in wb.worksheets:
        for r_idx, row in enumerate(ws.iter_rows(values_only=True), 1):
            for c_idx, v in enumerate(row, 1):
                if v is None:
                    continue
                sv = str(v)
                if any(s in sv for s in _PRICE_SENTINELS):
                    hits.append(f'{ws.title}!R{r_idx}C{c_idx}={sv}')
    return hits


def test_exports_and_doc_print_excel_respect_price_dimension_switch(price_env):
    """P1-1：关闭 price_dimension_enabled 时所有受控导出与单据打印均不泄露价格数值；开启后恢复正常输出。"""
    c, ids = price_env
    endpoints = [
        f"/transfer/export?warehouse_id={ids['wh1']}",
        f"/transfer/{ids['tr']}/print_excel",
        '/after_sale_out/export',
        '/export/after_sale_out',
        '/bom/export',
        '/purchase_order/export',
        '/purchase_request/export',
        '/export/purchase_request',
        '/sales/export',
        '/sales/outbound/export',
        '/sales/report/export',
        '/sales/execution_report/export',
        '/sales/outflow_report/export',
        '/sales/reconciliation/export',
        '/sales/trend_report/export',
        '/subcontract/receive/export',
        '/subcontract_receive/export',
    ]

    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    for url in endpoints:
        r = c.get(url)
        assert r.status_code == 200, f'{url}: status={r.status_code}'
        hits = _workbook_contains_any_price(r.data)
        assert hits == [], f'price_dimension_enabled=0 leaked on {url}: {hits}'

    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    for url in endpoints:
        r = c.get(url)
        assert r.status_code == 200, f'{url}: status={r.status_code}'
        hits = _workbook_contains_any_price(r.data)
        assert len(hits) > 0, f'price_dimension_enabled=1 expected price values on {url}'


def test_mobile_native_apis_respect_price_dimension_switch(price_env):
    """P1-1：移动端 Native API 在 price_dimension_enabled=0 时置空价格字段，开启后返回准确数值。"""
    c, ids = price_env
    r_tok = c.post('/api/login', json={'username': 'admin', 'password': 'Test@12345'})
    assert r_tok.status_code == 200
    tok = (r_tok.get_json() or {}).get('token') or ((r_tok.get_json() or {}).get('data') or {}).get('token')
    hdr = {'Authorization': f'Bearer {tok}'}

    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()

    r_in = c.get(f"/api/mobile/in_order/{ids['ino']}?warehouse_id={ids['wh1']}", headers=hdr).get_json()['data']
    assert r_in['total_amount'] is None
    assert r_in['items'][0]['price'] is None and r_in['items'][0]['amount'] is None

    r_out = c.get(f"/api/mobile/out_order/{ids['outo']}?warehouse_id={ids['wh1']}", headers=hdr).get_json()['data']
    assert r_out['total_amount'] is None
    assert r_out['items'][0]['price'] is None and r_out['items'][0]['amount'] is None

    r_sq = c.get(f"/api/mobile/stock/query?warehouse_id={ids['wh1']}", headers=hdr).get_json()['data']
    assert r_sq['price_dimension_enabled'] is False
    assert all(it['price'] is None for it in r_sq['items'])

    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()

    r_in_on = c.get(f"/api/mobile/in_order/{ids['ino']}?warehouse_id={ids['wh1']}", headers=hdr).get_json()['data']
    assert r_in_on['total_amount'] == pytest.approx(777.7)
    assert r_in_on['items'][0]['price'] == pytest.approx(77.77)

    r_sq_on = c.get(f"/api/mobile/stock/query?warehouse_id={ids['wh1']}", headers=hdr).get_json()['data']
    assert r_sq_on['price_dimension_enabled'] is True
    assert any(it['price'] == pytest.approx(77.77) for it in r_sq_on['items'])
