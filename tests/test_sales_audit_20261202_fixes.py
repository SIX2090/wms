# -*- coding: utf-8 -*-
"""2026-12-02 销售管理完整功能审计修复回归测试（SALES-DEF-01/02排除锁定/03/04/05/06 + 草稿占用上限）。"""
from __future__ import annotations

import io
from datetime import date

import openpyxl
import pytest
from werkzeug.security import generate_password_hash

from scripts.verify_db_guard import require_isolated_test_runtime

require_isolated_test_runtime()

import app as app_module  # noqa: E402
from app import db  # noqa: E402
from tests.document_revision_client import document_post  # noqa: E402


@pytest.fixture
def sales_fix_env(monkeypatch):
    monkeypatch.setitem(app_module.app.config, 'TESTING', True)
    monkeypatch.setitem(app_module.app.config, 'WTF_CSRF_ENABLED', False)
    with app_module.app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        pwhash = generate_password_hash('fixture-pw', method='pbkdf2:sha256:1000')
        users = {}
        for role in ('admin', 'warehouse', 'purchase', 'sales', 'finance', 'viewer', 'production', 'manager', 'user'):
            u = app_module.User(username=f't-{role}', role=role, password_hash=pwhash, must_change_password=False)
            db.session.add(u)
            users[role] = u
        wh_a = app_module.Warehouse(code='WH-A', name='A仓', status='active', is_default=True)
        wh_b = app_module.Warehouse(code='WH-B', name='B仓', status='active')
        unit = app_module.Unit(code='U1', name='件')
        cat = app_module.MaterialCategory(code='C1', name='测试分类')
        cus_a = app_module.Customer(code='CUS-A', name='客户甲')
        cus_b = app_module.Customer(code='CUS-B', name='客户乙')
        cus_s1 = app_module.Customer(code='CUS-S1', name='同名客户丙')
        cus_s2 = app_module.Customer(code='CUS-S2', name='同名客户丙 ')
        db.session.add_all([wh_a, wh_b, unit, cat, cus_a, cus_b, cus_s1, cus_s2])
        db.session.flush()
        mat_m = app_module.Material(code='M-01', name='物料M', unit_id=unit.id, category_id=cat.id, stock=15.0, price=10.0)
        mat_d1 = app_module.Material(code='D-01', name='螺栓D1', unit_id=unit.id, category_id=cat.id, stock=40.0, price=10.0)
        mat_d2 = app_module.Material(code='D-02', name='螺栓D2', unit_id=unit.id, category_id=cat.id, stock=30.0, price=15.0)
        db.session.add_all([mat_m, mat_d1, mat_d2])
        db.session.flush()
        db.session.add_all([
            app_module.StockTransaction(material_id=mat_m.id, warehouse_id=wh_a.id, location=wh_a.name, quantity=12.0, transaction_type='opening', reference_type='opening_stock', reference_id=1),
            app_module.StockTransaction(material_id=mat_m.id, warehouse_id=wh_b.id, location=wh_b.name, quantity=3.0, transaction_type='opening', reference_type='opening_stock', reference_id=2),
            app_module.StockTransaction(material_id=mat_d1.id, warehouse_id=wh_a.id, location=wh_a.name, quantity=40.0, transaction_type='opening', reference_type='opening_stock', reference_id=3),
            app_module.StockTransaction(material_id=mat_d2.id, warehouse_id=wh_a.id, location=wh_a.name, quantity=30.0, transaction_type='opening', reference_type='opening_stock', reference_id=4),
        ])
        app_module.set_system_setting('location_management_enabled', '0')
        app_module.set_system_setting('sales_outbound_requires_order', '1')
        db.session.commit()
        ids = {
            'users': {k: u.id for k, u in users.items()},
            'wh_a': wh_a.id, 'wh_b': wh_b.id,
            'cus_a': cus_a.id, 'cus_b': cus_b.id, 'cus_s1': cus_s1.id, 'cus_s2': cus_s2.id,
            'mat_m': mat_m.id, 'mat_d1': mat_d1.id, 'mat_d2': mat_d2.id,
        }
    yield ids
    with app_module.app.app_context():
        db.session.remove()


def _login(ids, role):
    c = app_module.app.test_client()
    with c.session_transaction() as sess:
        sess['_user_id'] = str(ids['users'][role])
        sess['_fresh'] = True
    return c


def _make_shipped_order(c_sales, c_wh, cus_id, wh_id, items):
    r = c_sales.post('/sales/add', json={
        'date': date.today().isoformat(), 'customer_id': cus_id, 'warehouse_id': wh_id, 'items': items,
    })
    assert r.status_code == 200, r.get_json()
    so_id = r.get_json()['id']
    assert c_sales.post(f'/sales/{so_id}/confirm', json={}).status_code == 200
    pr = c_wh.post(f'/sales/{so_id}/create_outbound', json={})
    assert pr.status_code == 200, pr.get_json()
    out_id = pr.get_json()['id']
    assert c_wh.post(f'/out_order/{out_id}/complete?force=true', json={}).status_code == 200
    with app_module.app.app_context():
        so = db.session.get(app_module.SalesOrder, so_id)
        return so_id, so.order_no, [it.id for it in so.items]


def test_quote_confirm_and_convert_once(sales_fix_env):
    import re
    from models import DocumentPushLine, SalesQuotation

    ids = sales_fix_env
    client = _login(ids, 'sales')
    date_now = date.today().isoformat()
    response = client.post('/sales/quotes/save', json={
        'customer_id': ids['cus_a'], 'date': date_now, 'valid_until': date_now,
        'currency': 'CNY', 'items': [{'code': 'M-01', 'quantity': 10, 'price': 113, 'tax_rate': .13}],
    })
    assert response.status_code == 200, response.get_json()
    quote_id = response.get_json()['id']
    quote = client.get(f'/sales/quotes/{quote_id}')
    assert quote.status_code == 200
    revision = re.search(r'data-revision="([^"]+)"', quote.text).group(1)
    action = f'/sales/quotes/{quote_id}/action'
    confirmed = client.post(action, json={'action': 'confirm', 'revision': revision})
    assert confirmed.status_code == 200, confirmed.get_json()
    payload = {'action': 'convert', 'warehouse_id': ids['wh_a']}
    converted = client.post(action, json=payload)
    assert converted.status_code == 200, converted.get_json()
    replay = client.post(action, json=payload)
    assert replay.status_code == 200 and replay.get_json()['redirect_url'] == converted.get_json()['redirect_url']
    with app_module.app.app_context():
        record = db.session.get(SalesQuotation, quote_id)
        assert record.status == 'converted'
        assert record.sales_order.status == 'draft'
        assert record.sales_order.total_amount == 1130
        assert record.sales_order.tax_amount == 130
        assert DocumentPushLine.query.filter_by(source_document_type='sales_quote', source_document_id=quote_id).count() == 1
        assert app_module.SalesOrder.query.count() == 1
        assert app_module.OutOrder.query.count() == 0
        assert db.session.get(app_module.Material, ids['mat_m']).stock == 15


def test_contract_return_net_and_exchange_trace(sales_fix_env):
    from models import AfterSaleOutOrder, DocumentPushLine

    ids = sales_fix_env
    client = _login(ids, 'warehouse')
    sale_id, _, _ = _make_shipped_order(_login(ids, 'sales'), client, ids['cus_a'], ids['wh_a'], [
        {'code': 'M-01', 'quantity': 10, 'price': 113, 'tax_rate': .13},
    ])
    with app_module.app.app_context():
        out = app_module.OutOrder.query.filter_by(source_sales_order_id=sale_id).one()
        out.items[0].contract_no = 'HT-A'
        shipment_id, item_id = out.id, out.items[0].id
        db.session.commit()
    response = client.post('/sales/returns/new', json={
        'shipment_id': shipment_id, 'warehouse_id': ids['wh_b'], 'date': date.today().isoformat(),
        'items': [{'source_id': item_id, 'quantity': 2}],
    })
    assert response.status_code == 200, response.get_json()
    return_id = response.get_json()['id']
    completed = client.post(f'/in_order/{return_id}/complete?force=true', json={})
    assert completed.status_code == 200 and completed.get_json()['status'] == 'success', completed.get_json()
    with app_module.app.app_context():
        statement = app_module._customer_statement_rows({'all_warehouses': True, 'customer_id': ids['cus_a']})
        assert sorted((row['amount'], row['contract_no']) for row in statement) == [(-226, 'HT-A'), (1130, 'HT-A')]
        assert sum(row['amount'] for row in statement) == 904
        return_item = db.session.get(app_module.InOrder, return_id).items[0]
        assert return_item.price == 113
        return_item_id = return_item.id
    payload = {'target_type': 'after_sale_out', 'request_id': 'exchange-1', 'warehouse_id': ids['wh_a'],
               'reason': '换货', 'items': [{'source_item_id': return_item_id, 'quantity': 2, 'replacement_code': 'D-01'}]}
    first = client.post(f'/in_order/{return_id}/push', json=payload)
    second = client.post(f'/in_order/{return_id}/push', json=payload)
    assert first.status_code == second.status_code == 200, (first.get_json(), second.get_json())
    assert first.get_json()['id'] == second.get_json()['id']
    with app_module.app.app_context():
        order = db.session.get(AfterSaleOutOrder, first.get_json()['id'])
        assert order.source_out_order_id == shipment_id and order.source_sales_order_id == sale_id
        assert order.items[0].contract_no == 'HT-A' and order.items[0].material_id == ids['mat_d1']
        assert DocumentPushLine.query.filter_by(source_document_type='sales_return', source_document_id=return_id).count() == 1
        assert db.session.get(app_module.Material, ids['mat_d1']).stock == 40


def test_def01_sales_return_rejects_cross_customer_same_name_mixed_edit_and_completions(sales_fix_env):
    """SALES-DEF-01：退货新增/编辑/单张完成/批量完成/手机确认均按 customer_id 严禁跨客户退货；正例 A发退B 正常。"""
    ids = sales_fix_env
    from models import DocumentPushLine
    c_sales = _login(ids, 'sales')
    c_wh = _login(ids, 'warehouse')

    so_a, _, items_a = _make_shipped_order(c_sales, c_wh, ids['cus_a'], ids['wh_a'], [{'code': 'M-01', 'quantity': 10, 'price': 11.30, 'tax_rate': 0.13}])
    so_b, _, items_b = _make_shipped_order(c_sales, c_wh, ids['cus_b'], ids['wh_a'], [{'code': 'D-01', 'quantity': 3, 'price': 10.0, 'tax_rate': 0.13}])
    so_s1, _, items_s1 = _make_shipped_order(c_sales, c_wh, ids['cus_s1'], ids['wh_a'], [{'code': 'D-01', 'quantity': 4, 'price': 10.0, 'tax_rate': 0.13}])

    with app_module.app.app_context():
        tx_before = app_module.StockTransaction.query.count()

    with app_module.app.app_context():
        original = app_module.OutOrder.query.filter_by(source_sales_order_id=so_a).one()
        original.contract_no = 'HT-A'
        shipment, outbound_row = original.id, original.items[0].id
        stem_b = app_module.OutOrder.query.filter_by(source_sales_order_id=so_b).one().items[0].id
        same_name = app_module.OutOrder.query.filter_by(source_sales_order_id=so_s1).one()
        same_name.contract_no = 'HT-S1'
        same_name_id, same_name_row = same_name.id, same_name.items[0].id
        shipment_no = original.order_no
        db.session.commit()

    payload = dict(shipment_id=shipment, date=date.today().isoformat(), warehouse_id=ids['wh_b'],
                   items=[dict(source_id=outbound_row, quantity=2)])
    url = '/sales/returns/new'
    assert c_wh.post(url, json=dict(payload, customer_id=ids['cus_b'])).status_code == 400
    assert c_wh.post(url, json=dict(payload, shipment_id=same_name_id, customer_id=ids['cus_s2'],
                                   items=[dict(source_id=same_name_row, quantity=1)])).status_code == 400
    assert c_wh.post(url, json=dict(payload, items=[dict(source_id=stem_b, quantity=1)])).status_code == 400
    assert c_wh.post('/in_order/add', json=dict(payload, business_type='销售退货入库')).status_code == 409
    assert c_wh.get(f'{url}?shipment_id={shipment}').status_code == 200
    r_ok = c_wh.post(url, json=payload)
    assert r_ok.status_code == 200, r_ok.get_json()
    ret_id = r_ok.get_json()['id']
    r_edit = document_post(c_wh, f'/in_order/{ret_id}/update', json={
        'date': date.today().isoformat(), 'business_type': '销售退货入库', 'warehouse_id': ids['wh_b'],
        'customer_id': ids['cus_b'],
    })
    assert r_edit.status_code == 409, r_edit.get_json()
    with app_module.app.app_context():
        saved = db.session.get(app_module.InOrder, ret_id)
        assert saved.customer_id == ids['cus_a']
        assert saved.items[0].source_sales_order_item_id == items_a[0]
        assert saved.items[0].contract_no == 'HT-A'
        assert saved.items[0].amount == 22.6

    # 5. 模拟存量跨客户草稿：单张完成、批量完成、手机确认均写锁内复核拦截且不动库
    with app_module.app.app_context():
        legacy = app_module.InOrder(
            order_no='SR-LEGACY-CROSS', date=date.today(), business_type='销售退货入库',
            warehouse='B仓', customer_id=ids['cus_b'], source_sales_order_id=so_a,
            status='pending', operator_id=ids['users']['warehouse'],
        )
        db.session.add(legacy)
        db.session.flush()
        bad_item = app_module.InOrderItem(
            in_order_id=legacy.id, material_id=ids['mat_m'],
            source_sales_order_item_id=items_a[0], quantity=1.0, price=11.30, amount=11.30, contract_no='HT-A',
        )
        db.session.add(bad_item)
        db.session.flush()
        db.session.add(DocumentPushLine(
            source_document_type='sales_out', source_document_id=shipment, source_document_no=shipment_no,
            source_item_id=outbound_row, target_document_type='sales_return', target_document_id=legacy.id,
            target_document_no=legacy.order_no, target_item_id=bad_item.id, pushed_quantity=1,
            request_id='fixture-cross-customer', created_by=ids['users']['warehouse'],
        ))
        db.session.commit()
        legacy_id = legacy.id

    rejected = c_wh.post(f'/in_order/{legacy_id}/complete?force=true', json={})
    assert rejected.status_code == 400 and '客户不一致' in rejected.get_json()['msg']
    assert c_wh.post('/in_order/batch_complete', json={'ids': [legacy_id]}).status_code == 400
    assert c_wh.post(f'/mobile/api/scan_draft_confirm/{legacy_id}', json={'order_type': 'in'}).status_code == 400
    with app_module.app.app_context():
        assert db.session.get(app_module.InOrder, legacy_id).status == 'pending'
        assert app_module.StockTransaction.query.count() == tx_before

    # 6. 正例：客户甲 A仓发10 -> 退2件到B仓完成 -> 分次退/超退/反提交正常
    assert c_wh.post(f'/in_order/{ret_id}/complete?force=true', json={}).status_code == 200
    r_over = c_wh.post(url, json=dict(payload, items=[dict(source_id=outbound_row, quantity=9)]))
    assert r_over.status_code == 400
    assert c_wh.post(f'/in_order/{ret_id}/revert', json={}).status_code == 200


def test_def02_source_guard_independent_drafts_all_three_channels(sales_fix_env):
    """SALES-DEF-02 排除锁定：单张(含force=true)/批量/手机独立草稿均拦全无来源及同料多价歧义草稿；唯一可恢复历史单正确累计回写。"""
    ids = sales_fix_env
    c_sales = _login(ids, 'sales')
    c_wh = _login(ids, 'warehouse')

    # 同料多价订单（无法唯一恢复） + 单行订单（可唯一恢复）
    r_amb = c_sales.post('/sales/add', json={
        'date': date.today().isoformat(), 'customer_id': ids['cus_a'], 'warehouse_id': ids['wh_a'],
        'items': [{'code': 'D-01', 'quantity': 5, 'price': 10, 'tax_rate': 0.13}, {'code': 'D-01', 'quantity': 5, 'price': 20, 'tax_rate': 0.13}],
    })
    amb_so_id = r_amb.get_json()['id']
    assert c_sales.post(f'/sales/{amb_so_id}/confirm', json={}).status_code == 200

    r_uniq = c_sales.post('/sales/add', json={
        'date': date.today().isoformat(), 'customer_id': ids['cus_a'], 'warehouse_id': ids['wh_a'],
        'items': [{'code': 'D-02', 'quantity': 2, 'price': 15, 'tax_rate': 0.13}],
    })
    uniq_so_id = r_uniq.get_json()['id']
    assert c_sales.post(f'/sales/{uniq_so_id}/confirm', json={}).status_code == 200

    with app_module.app.app_context():
        amb_items = app_module.SalesOrderItem.query.filter_by(sales_order_id=amb_so_id).all()
        uniq_item = app_module.SalesOrderItem.query.filter_by(sales_order_id=uniq_so_id).first()
        amb_drafts = []
        for idx in range(3):
            oo = app_module.OutOrder(
                order_no=f'SO-AMB-{idx}', date=date.today(), business_type='销售出库',
                warehouse='A仓', customer='客户甲', source_sales_order_id=amb_so_id,
                status='pending', operator_id=ids['users']['warehouse'],
            )
            db.session.add(oo)
            db.session.flush()
            db.session.add_all([
                app_module.OutOrderItem(out_order_id=oo.id, material_id=ids['mat_d1'], source_sales_order_item_id=amb_items[0].id, quantity=1, price=10, amount=10),
                app_module.OutOrderItem(out_order_id=oo.id, material_id=ids['mat_d1'], source_sales_order_item_id=None, quantity=1, price=20, amount=20),
            ])
            amb_drafts.append(oo.id)
        uniq_oo = app_module.OutOrder(
            order_no='SO-UNIQ-HIST', date=date.today(), business_type='销售出库',
            warehouse='A仓', customer='客户甲', source_sales_order_id=uniq_so_id,
            status='pending', operator_id=ids['users']['warehouse'],
        )
        db.session.add(uniq_oo)
        db.session.flush()
        db.session.add_all([
            app_module.OutOrderItem(out_order_id=uniq_oo.id, material_id=ids['mat_d2'], source_sales_order_item_id=uniq_item.id, quantity=1, price=15, amount=15),
            app_module.OutOrderItem(out_order_id=uniq_oo.id, material_id=ids['mat_d2'], source_sales_order_item_id=None, quantity=1, price=15, amount=15),
        ])
        db.session.commit()
        uniq_oo_id, uniq_si_id = uniq_oo.id, uniq_item.id
        tx_before = app_module.StockTransaction.query.count()

    # 歧义草稿：单张(force=true)、批量、手机(order_type='out') 各自独立单全部 400 拒绝
    assert c_wh.post(f'/out_order/{amb_drafts[0]}/complete?force=true', json={}).status_code == 400
    assert c_wh.post('/out_order/batch_complete', json={'ids': [amb_drafts[1]]}).status_code == 400
    assert c_wh.post(f'/mobile/api/scan_draft_confirm/{amb_drafts[2]}', json={'order_type': 'out'}).status_code == 400
    with app_module.app.app_context():
        assert app_module.StockTransaction.query.count() == tx_before

    # 可唯一恢复历史单：允许完成且两行累计回写 shipped_quantity == 2.0
    assert c_wh.post(f'/out_order/{uniq_oo_id}/complete?force=true', json={}).status_code == 200
    with app_module.app.app_context():
        assert db.session.get(app_module.SalesOrderItem, uniq_si_id).shipped_quantity == pytest.approx(2.0)


def test_def03_reconciliation_counts_cross_order_merged_outbound_once(sales_fix_env):
    """SALES-DEF-03：跨订单合并发货后，销售对账页面、导出Excel和打印预览均准确归属且每条出库明细只计一次。"""
    ids = sales_fix_env
    with app_module.app.app_context():
        app_module.set_system_setting('price_dimension_enabled', '1')
        app_module.db.session.commit()
    c_sales = _login(ids, 'sales')
    c_wh = _login(ids, 'warehouse')

    r1 = c_sales.post('/sales/add', json={
        'date': date.today().isoformat(), 'customer_id': ids['cus_a'], 'warehouse_id': ids['wh_a'],
        'items': [
            {'code': 'D-01', 'quantity': 5, 'price': 10.0, 'tax_rate': 0.13},
            {'code': 'D-01', 'quantity': 4, 'price': 20.0, 'tax_rate': 0.13},
        ],
    })
    so1_id, so1_no = r1.get_json()['id'], r1.get_json()['order_no']
    assert c_sales.post(f'/sales/{so1_id}/confirm', json={}).status_code == 200

    r2 = c_sales.post('/sales/add', json={
        'date': date.today().isoformat(), 'customer_id': ids['cus_a'], 'warehouse_id': ids['wh_a'],
        'items': [{'code': 'D-02', 'quantity': 3, 'price': 15.0, 'tax_rate': 0.13}],
    })
    so2_id, so2_no = r2.get_json()['id'], r2.get_json()['order_no']
    assert c_sales.post(f'/sales/{so2_id}/confirm', json={}).status_code == 200

    with app_module.app.app_context():
        i1 = app_module.SalesOrderItem.query.filter_by(sales_order_id=so1_id).order_by(app_module.SalesOrderItem.id.asc()).all()
        i2 = app_module.SalesOrderItem.query.filter_by(sales_order_id=so2_id).first()
        i1_ids, i2_id = [x.id for x in i1], i2.id

    # 第1单先发 3 件（40元）
    p1 = c_wh.post(f'/sales/{so1_id}/create_outbound', json={'items': [{'sales_order_item_id': i1_ids[0], 'quantity': 2}, {'sales_order_item_id': i1_ids[1], 'quantity': 1}]})
    assert p1.status_code == 200
    assert c_wh.post(f"/out_order/{p1.get_json()['id']}/complete?force=true", json={}).status_code == 200

    # 选单跨订单合并发第1单余6件（90元）+ 第2单3件（45元）
    pm = c_wh.post('/sales/create_outbound_from_selection', json={
        'items': [
            {'sales_order_item_id': i1_ids[0], 'quantity': 3},
            {'sales_order_item_id': i1_ids[1], 'quantity': 3},
            {'sales_order_item_id': i2_id, 'quantity': 3},
        ],
    })
    assert pm.status_code == 200
    assert c_wh.post(f"/out_order/{pm.get_json()['id']}/complete?force=true", json={}).status_code == 200

    # 核对页面、打印预览、导出 Excel 三端均为 9/130 通过 与 3/45 通过
    page_html = c_sales.get(f'/sales/reconciliation?warehouse_id={ids["wh_a"]}').get_data(as_text=True)
    tbody_start = page_html.find('<tbody')
    tbody_end = page_html.find('</tbody>', tbody_start)
    tbody_html = page_html[tbody_start:tbody_end] if tbody_start >= 0 and tbody_end > tbody_start else page_html
    assert so1_no in tbody_html and so2_no in tbody_html
    assert '不一致' not in tbody_html and '待核对' not in tbody_html
    assert '<div class="fs-3 fw-bold text-danger">0</div>' in page_html

    prev_html = c_sales.get(f'/sales/reconciliation/print_preview?warehouse_id={ids["wh_a"]}').get_data(as_text=True)
    assert so1_no in prev_html and so2_no in prev_html and '不一致' not in prev_html

    exp_r = c_sales.get(f'/sales/reconciliation/export?warehouse_id={ids["wh_a"]}')
    assert exp_r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(exp_r.data), data_only=True)
    rows = {r[0]: r for r in list(wb.active.iter_rows(values_only=True))[1:]}
    assert rows[so1_no][2] == 9 and rows[so1_no][3] == 9 and rows[so1_no][4] == 130 and rows[so1_no][5] == '通过'
    assert rows[so2_no][2] == 3 and rows[so2_no][3] == 3 and rows[so2_no][4] == 45 and rows[so2_no][5] == '通过'

    # 补充边界：反提交合并单再重新完成，且新增一张未完成的草稿不计入对账、流水不双计
    assert c_wh.post(f"/out_order/{pm.get_json()['id']}/revert", json={}).status_code == 200
    # 此时合并单为 pending 草稿：so1 应回落到 3 件/40 元，so2 回落到 0 件/0 元，均仍对平
    exp_mid = c_sales.get(f'/sales/reconciliation/export?warehouse_id={ids["wh_a"]}')
    wb_mid = openpyxl.load_workbook(io.BytesIO(exp_mid.data), data_only=True)
    rows_mid = {r[0]: r for r in list(wb_mid.active.iter_rows(values_only=True))[1:]}
    assert rows_mid[so1_no][2] == 3 and rows_mid[so1_no][3] == 3 and rows_mid[so1_no][4] == 40 and rows_mid[so1_no][5] == '通过'
    assert rows_mid[so2_no][2] == 0 and rows_mid[so2_no][3] == 0 and rows_mid[so2_no][4] == 0 and rows_mid[so2_no][5] == '通过'

    # 重新完成后核对流水与明细均恢复 9/130、3/45 且不双计
    assert c_wh.post(f"/out_order/{pm.get_json()['id']}/complete?force=true", json={}).status_code == 200
    with app_module.app.test_request_context(f'/sales/reconciliation?warehouse_id={ids["wh_a"]}'):
        from services.sales_report_print import sales_reconciliation_context
        ctx = sales_reconciliation_context()
        ctx_map = {r['order'].order_no: r for r in ctx['rows']}
        assert ctx_map[so1_no]['completed_qty'] == 9 and ctx_map[so1_no]['inventory_qty'] == 9 and ctx_map[so1_no]['ok'] is True
        assert ctx_map[so2_no]['completed_qty'] == 3 and ctx_map[so2_no]['inventory_qty'] == 3 and ctx_map[so2_no]['ok'] is True


def test_price_dimension_enabled_page_export_print(sales_fix_env):
    """核验价格维度开关关闭时 302 拦截，开启并读回生效后页面、导出 Excel、打印预览均正常输出。"""
    ids = sales_fix_env
    c_sales = _login(ids, 'sales')

    r = c_sales.post('/sales/add', json={
        'date': date.today().isoformat(), 'customer_id': ids['cus_a'], 'warehouse_id': ids['wh_a'],
        'items': [{'code': 'M-01', 'quantity': 10, 'price': 11.30, 'tax_rate': 0.13}],
    })
    so_id, so_no = r.get_json()['id'], r.get_json()['order_no']
    assert c_sales.post(f'/sales/{so_id}/confirm', json={}).status_code == 200

    q = f'warehouse_id={ids["wh_a"]}&date_start={date.today().replace(day=1).isoformat()}&date_end={date.today().isoformat()}'
    # 默认关闭：页面与导出重定向 302
    assert c_sales.get(f'/sales/price_analysis?{q}').status_code == 302
    assert c_sales.get(f'/sales/price_analysis/export?{q}').status_code == 302

    # 开启并读回实际生效值
    with app_module.app.app_context():
        app_module.set_system_setting('price_dimension_enabled', '1')
        app_module.db.session.commit()
    with app_module.app.app_context():
        assert app_module.get_system_setting('price_dimension_enabled') == '1'
        assert app_module.price_dimension_enabled() is True

    page_r = c_sales.get(f'/sales/price_analysis?{q}')
    assert page_r.status_code == 200
    page_text = page_r.get_data(as_text=True)
    assert 'M-01' in page_text and '11.30' in page_text

    exp_r = c_sales.get(f'/sales/price_analysis/export?{q}')
    assert exp_r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(exp_r.data), data_only=True)
    sheet_rows = list(wb.active.iter_rows(values_only=True))
    assert len(sheet_rows) >= 2
    assert any('M-01' in [str(c or '') for c in row] for row in sheet_rows[1:])

    prev_r = c_sales.get(f'/sales/price_analysis/print_preview?{q}')
    assert prev_r.status_code == 200
    assert 'M-01' in prev_r.get_data(as_text=True)


def test_def04_def05_def06_and_item7_ui_export_return_and_draft_cap(sales_fix_env):
    """覆盖 SALES-DEF-04 只读详情工具栏、DEF-05 执行报表中文状态、DEF-06 返回保留筛选、第7项草稿占用上限。"""
    ids = sales_fix_env
    c_sales = _login(ids, 'sales')
    c_wh = _login(ids, 'warehouse')

    r = c_sales.post('/sales/add', json={
        'date': date.today().isoformat(), 'customer_id': ids['cus_a'], 'warehouse_id': ids['wh_a'],
        'items': [{'code': 'M-01', 'quantity': 10, 'price': 11.30, 'tax_rate': 0.13}],
    })
    so_id, so_no = r.get_json()['id'], r.get_json()['order_no']
    assert c_sales.post(f'/sales/{so_id}/confirm', json={}).status_code == 200
    with app_module.app.app_context():
        si_id = app_module.SalesOrderItem.query.filter_by(sales_order_id=so_id).first().id

    # 第7项：下推4件草稿后，重开详情页展示待处理草稿横幅且输入框 max="6.0"、标注草稿占用4/可新建6
    p4 = c_wh.post(f'/sales/{so_id}/create_outbound', json={'items': [{'sales_order_item_id': si_id, 'quantity': 4}]})
    assert p4.status_code == 200
    detail_wh = c_wh.get(f'/sales/{so_id}').get_data(as_text=True)
    assert 'data-pending-sales-outbound-banner' in detail_wh
    assert 'max="6.0"' in detail_wh and '草稿占 4.0，可新建 6.0' in detail_wh

    # 完成两批发货使订单变为 closed，供 DEF-05 执行报表检验
    assert c_wh.post(f"/out_order/{p4.get_json()['id']}/complete?force=true", json={}).status_code == 200
    p6 = c_wh.post(f'/sales/{so_id}/create_outbound', json={})
    assert c_wh.post(f"/out_order/{p6.get_json()['id']}/complete?force=true", json={}).status_code == 200

    # SALES-DEF-04：5类只读角色详情页与列表页均含 wms-read-only-actionbar、保留返回列表与打印、隐藏写按钮、后端403
    for role in ('finance', 'viewer', 'production', 'manager', 'user'):
        cr = _login(ids, role)
        html = cr.get(f'/sales/{so_id}').get_data(as_text=True)
        assert 'wms-read-only-actionbar' in html
        assert '返回列表' in html and '打印' in html
        assert '确认订单' not in html and '删除草稿' not in html
        list_ro = cr.get('/sales').get_data(as_text=True)
        assert 'wms-read-only-actionbar' in list_ro
        assert cr.post(f'/sales/{so_id}/delete', json={}).status_code == 403

    # SALES-DEF-05：销售订单执行导出状态列使用中文映射（与页面、打印预览一致）
    q = f'warehouse_id={ids["wh_a"]}&date_start={date.today().replace(day=1).isoformat()}&date_end={date.today().isoformat()}'
    exp = c_sales.get(f'/sales/execution_report/export?{q}')
    assert exp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(exp.data), data_only=True)
    hdr = list(wb.active.iter_rows(values_only=True))[0]
    status_idx = hdr.index('状态')
    data_rows = list(wb.active.iter_rows(values_only=True))[1:]
    row_map = {row[0]: row for row in data_rows}
    assert row_map[so_no][status_idx] == '已完成'
    assert all(row[status_idx] not in ('closed', 'confirmed', 'draft', 'cancelled') for row in data_rows)

    # SALES-DEF-06：带筛选列表链接携带 from_list，详情页返回按钮还原原筛选；直接打开回落 /sales
    list_html = c_sales.get(f'/sales?status=closed&search={so_no}&page=1').get_data(as_text=True)
    assert f'/sales/{so_id}?from_list=' in list_html
    det_from = c_sales.get(f'/sales/{so_id}?from_list=%2Fsales%3Fstatus%3Dclosed%26search%3D{so_no}%26page%3D1').get_data(as_text=True)
    assert f'/sales?status=closed&amp;search={so_no}&amp;page=1' in det_from
    det_direct = c_sales.get(f'/sales/{so_id}').get_data(as_text=True)
    assert 'href="/sales"' in det_direct


def test_sales_acceptance_return_review_and_cross_warehouse_period(sales_fix_env):
    """Use public document paths, then inject a historical conflict into the synthetic database."""
    ids = sales_fix_env
    sales = _login(ids, 'sales')
    warehouse = _login(ids, 'warehouse')
    with app_module.app.app_context():
        app_module.set_system_setting('price_dimension_enabled', '1')
        db.session.commit()
    sale = sales.post('/sales/add', json={
        'date': '2026-11-20', 'customer_id': ids['cus_a'], 'warehouse_id': ids['wh_a'],
        'items': [{'code': 'M-01', 'quantity': 10, 'price': 113, 'tax_rate': .13}],
    })
    assert sale.status_code == 200, sale.get_json()
    sale_id = sale.get_json()['id']
    with app_module.app.app_context():
        order = db.session.get(app_module.SalesOrder, sale_id)
        order.contract_no = 'HT-A'
        line_id = order.items[0].id
        db.session.commit()
    assert sales.post(f'/sales/{sale_id}/confirm', json={}).status_code == 200

    for quantity in (6, 4):
        shipment = warehouse.post(f'/sales/{sale_id}/create_outbound', json={
            'items': [{'sales_order_item_id': line_id, 'quantity': quantity}],
        })
        assert shipment.status_code == 200, shipment.get_json()
        shipment_id = shipment.get_json()['id']
        with app_module.app.app_context():
            doc = db.session.get(app_module.OutOrder, shipment_id)
            doc.date = date(2026, 11, 25)
            out_item_id = doc.items[0].id
            db.session.commit()
        assert warehouse.post(f'/out_order/{shipment_id}/complete?force=true', json={}).status_code == 200

    payload = {'shipment_id': shipment_id, 'warehouse_id': ids['wh_b'], 'date': '2026-12-05',
               'items': [{'source_id': out_item_id, 'quantity': 2}]}
    returned = warehouse.post('/sales/returns/new', json=payload)
    assert returned.status_code == 200, returned.get_json()
    return_id = returned.get_json()['id']
    assert warehouse.post(f'/in_order/{return_id}/complete?force=true', json={}).status_code == 200
    over = warehouse.post('/sales/returns/new', json=dict(payload, items=[{'source_id': out_item_id, 'quantity': 3}]))
    assert over.status_code == 400 and '可退数量为 2' in over.get_json()['msg']

    url = '/report/api/customer_reconciliation'
    full = 'warehouse_id=0&start_date=2026-11-01&end_date=2026-12-31'
    a_scope = f"{full}&customer_id={ids['cus_a']}"
    b_scope = f"{full}&customer_id={ids['cus_b']}"
    assert sales.get(f'{url}?{a_scope}').get_json()['summary']['amount'] == 904
    period = f"warehouse_id={ids['wh_b']}&start_date=2026-12-01&end_date=2026-12-31&statement_review=period&contract_no=HT-A"
    movement = sales.get(f'{url}?{period}').get_json()
    assert movement['summary']['quantity'] == -2 and movement['summary']['amount'] == -226
    assert movement['data'][0]['source_shipment_no']

    with app_module.app.app_context():
        ret = db.session.get(app_module.InOrder, return_id)
        assert ret.items[0].source_sales_order_item_id == line_id
        assert ret.items[0].contract_no == 'HT-A' and ret.items[0].price == 113
        db.session.get(app_module.InOrder, return_id).customer_id = ids['cus_b']
        db.session.commit()
        from services.sales_returns import returned_by_shipment

        assert returned_by_shipment(shipment_id) == {out_item_id: 2}

    assert sales.get(f'{url}?{a_scope}').get_json()['summary']['amount'] == 1130
    assert sales.get(f'{url}?{b_scope}').get_json()['data'] == []
    assert sales.get(f'{url}?{period}').get_json()['data'] == []
    for scope in (a_scope, b_scope):
        review_scope = f'{scope}&statement_review=1'
        review = sales.get(f'{url}?{review_scope}').get_json()
        row, = review['data']
        assert row['review_reason'] == '退货单客户与来源客户不一致'
        assert row['source_shipment_no'] and row['contract_no'] == 'HT-A'
        assert 'amount' not in row and 'amount' not in review['summary']
        export = sales.get(f'{url}?{review_scope}&export=excel')
        workbook = openpyxl.load_workbook(io.BytesIO(export.data), data_only=True)
        assert any('退货单客户与来源客户不一致' in row for row in workbook.active.values)
        assert sales.get(f'/report/customer_reconciliation/print_preview?{review_scope}').status_code == 200
        assert sales.get(f'/report/customer_reconciliation/print_excel?{review_scope}').status_code == 200

    with app_module.app.app_context():
        db.session.get(app_module.InOrder, return_id).customer_id = ids['cus_a']
        db.session.commit()

    assert sales.get(f'{url}?{a_scope}').get_json()['summary']['amount'] == 904
    assert sales.get(f'{url}?{a_scope}&statement_review=1').get_json()['data'] == []
    assert warehouse.post(f'/in_order/{return_id}/revert', json={}).status_code == 200
    assert sales.get(f'{url}?{a_scope}').get_json()['summary']['amount'] == 1130
    assert sales.get(f'{url}?{period}').get_json()['data'] == []
    with app_module.app.app_context():
        from services.sales_returns import returned_by_shipment

        assert returned_by_shipment(shipment_id) == {}
        db.session.get(app_module.OutOrderItem, out_item_id).source_sales_order_item_id = None
        db.session.commit()
    denied = warehouse.post('/sales/returns/new', json=payload)
    assert denied.status_code == 400 and '原出库缺少可核对的销售订单明细' in denied.get_json()['msg']


def test_sales_execution_currency_page_and_exports(sales_fix_env):
    ids = sales_fix_env
    with app_module.app.app_context():
        app_module.set_system_setting('price_dimension_enabled', '1')
        for identity, currency, value in (('SO-CNY', 'CNY', 1130), ('SO-USD', 'USD', 100)):
            order = app_module.SalesOrder(order_no=identity, customer_id=ids['cus_a'], warehouse='A仓',
                                          warehouse_id=ids['wh_a'], date=date(2026, 12, 1), status='confirmed',
                                          currency=currency, total_amount=value, contract_no=f'HT-{currency}')
            db.session.add(app_module.SalesOrderItem(
                sales_order=order, material_id=ids['mat_m'], quantity=1, price=value,
                tax_included_amount=value, contract_no=f'HT-{currency}',
            ))
        db.session.commit()

    client = _login(ids, 'sales')
    scope = f"?warehouse_id={ids['wh_a']}"
    page = client.get(f'/sales/execution_report{scope}').get_data(as_text=True)
    assert '1130.00' in page and '100.00' in page and '1230.00' not in page and '币别' in page

    export = client.get(f'/sales/execution_report/export{scope}')
    assert export.status_code == 200
    workbook = openpyxl.load_workbook(io.BytesIO(export.data), data_only=True)
    headers, *values = workbook.active.values
    assert {(row[headers.index('币别')], row[headers.index('订单金额')]) for row in values} == {
        ('CNY', 1130), ('USD', 100),
    }
    line_scope = scope + '&contract_no=HT-USD'
    filtered = client.get(f'/sales/execution_report{line_scope}').get_data(as_text=True)
    assert 'SO-USD' in filtered and 'SO-CNY' not in filtered and '草稿占用' in filtered
    assert client.get(f'/sales/execution/print_preview{line_scope}').status_code == 200
    assert client.get(f'/sales/execution/print_excel{line_scope}').status_code == 200

    with app_module.app.app_context():
        app_module.set_system_setting('price_dimension_enabled', '0')
        db.session.commit()
    export = client.get(f'/sales/execution_report/export{scope}')
    workbook = openpyxl.load_workbook(io.BytesIO(export.data), data_only=True)
    headers, *values = workbook.active.values
    assert headers[:9] == ('销售订单号', '日期', '客户', '合同单号', '工程名称',
                            '状态', '订单数量', '已发货数量', '待发货数量')
    assert headers[9:12] == ('订单金额', '已发货金额', '待发货金额')
    assert headers[15:17] == ('已退货金额', '净已发金额')
    assert {row[headers.index('币别')] for row in values} == {'CNY', 'USD'}
    assert all(row[index] is None for row in values for index in (9, 10, 11, 12, 15, 16))

def test_legacy_header_only_return_is_blocked_on_all_completion_channels(sales_fix_env):
    ids = sales_fix_env
    warehouse = _login(ids, 'warehouse')
    sale_id, _, _ = _make_shipped_order(_login(ids, 'sales'), warehouse, ids['cus_a'], ids['wh_a'], [
        {'code': 'M-01', 'quantity': 10, 'price': 113, 'tax_rate': .13},
    ])
    with app_module.app.app_context():
        shipment = app_module.OutOrder.query.filter_by(source_sales_order_id=sale_id).one()
        shipment.items[0].contract_no = 'HT-A'
        shipment_id, shipment_row = shipment.id, shipment.items[0].id
        db.session.commit()
    path = '/sales/returns/new'
    payload = {'shipment_id': shipment_id, 'warehouse_id': ids['wh_b'], 'date': date.today().isoformat(),
               'items': [{'source_id': shipment_row, 'quantity': 1}]}
    saved = warehouse.post(path, json=payload)
    assert saved.status_code == 200, saved.get_json()
    draft_id = saved.get_json()['id']

    def snapshot():
        with app_module.app.app_context():
            mat = db.session.get(app_module.Material, ids['mat_m'])
            return (
                mat.stock, app_module.StockTransaction.query.count(),
                app_module.get_warehouse_stock_quantities(db.session.get(app_module.Warehouse, ids['wh_b'])),
                app_module.OperationAudit.query.filter_by(target_type='in_order', target_id=draft_id).count(),
                db.session.get(app_module.InOrder, draft_id).status,
            )

    with app_module.app.app_context():
        legacy = app_module.InOrder(order_no='LEGACY-RETURN-TEN', status='completed', warehouse='B仓',
            business_type='销售退货入库', customer_id=ids['cus_a'], source_sales_order_id=sale_id)
        db.session.add(app_module.InOrderItem(in_order=legacy, material_id=ids['mat_m'],
                                             quantity=10, price=113, amount=1130))
        db.session.commit()
    before = snapshot()
    assert 'LEGACY-RETURN-TEN' in warehouse.get(f'{path}?shipment_id={shipment_id}').get_data(as_text=True)
    assert 'LEGACY-RETURN-TEN' in warehouse.post(path, json=payload).get_json()['msg']
    for url, body in (
        (f'/in_order/{draft_id}/complete?force=true', {}),
        ('/in_order/batch_complete', {'ids': [draft_id]}),
        (f'/mobile/api/scan_draft_confirm/{draft_id}', {'order_type': 'in'}),
    ):
        failure = warehouse.post(url, json=body)
        assert failure.status_code == 400, failure.get_json()
        assert 'LEGACY-RETURN-TEN' in str(failure.get_json())
        assert snapshot() == before


def test_exchange_return_error(sales_fix_env):
    from models import AfterSaleOutOrder

    ids = sales_fix_env
    warehouse = _login(ids, 'warehouse')
    sale_id, _, _ = _make_shipped_order(_login(ids, 'sales'), warehouse, ids['cus_a'], ids['wh_a'], [
        {'code': 'M-01', 'quantity': 10, 'price': 113, 'tax_rate': .13},
    ])
    with app_module.app.app_context():
        shipment = app_module.OutOrder.query.filter_by(source_sales_order_id=sale_id).one()
        shipment.items[0].contract_no = 'HT-A'
        shipment_id, shipment_row = shipment.id, shipment.items[0].id
        db.session.commit()
    result = warehouse.post('/sales/returns/new', json={
        'shipment_id': shipment_id, 'warehouse_id': ids['wh_b'], 'date': date.today().isoformat(),
        'items': [{'source_id': shipment_row, 'quantity': 2}],
    })
    assert result.status_code == 200, result.get_json()
    return_id = result.get_json()['id']
    assert warehouse.post(f'/in_order/{return_id}/complete?force=true', json={}).status_code == 200
    with app_module.app.app_context():
        returned = db.session.get(app_module.InOrder, return_id)
        row_id = returned.items[0].id
        returned.customer_id = ids['cus_b']
        db.session.commit()

    push_url = f'/in_order/{return_id}/push'
    payload = {'target_type': 'after_sale_out', 'request_id': 'bad-return-party', 'warehouse_id': ids['wh_a'],
               'reason': '换货', 'items': [{'source_item_id': row_id, 'quantity': 2, 'replacement_code': 'D-01'}]}
    failed = warehouse.post(push_url, json=payload)
    assert failed.status_code == 409 and '客户乙' in failed.json['msg'] and '客户甲' in failed.json['msg']
    with app_module.app.app_context():
        assert AfterSaleOutOrder.query.count() == 0
        db.session.get(app_module.InOrder, return_id).customer_id = ids['cus_a']
        db.session.commit()
    created = warehouse.post(push_url, json=dict(payload, request_id='corrected-return-party'))
    assert created.status_code == 200, created.json
    exchange_id = created.json['id']
    with app_module.app.app_context():
        db.session.get(app_module.InOrder, return_id).customer_id = ids['cus_b']
        db.session.commit()
        stock = db.session.get(app_module.Material, ids['mat_d1']).stock
        before_tx = app_module.StockTransaction.query.count()
    complete_url = f'/after_sale_out/{exchange_id}/complete'
    fail = warehouse.post(complete_url, json={})
    assert fail.status_code == 409 and '客户乙' in fail.json['msg']
    with app_module.app.app_context():
        assert db.session.get(AfterSaleOutOrder, exchange_id).status == 'pending'
        assert db.session.get(app_module.Material, ids['mat_d1']).stock == stock
        assert app_module.StockTransaction.query.count() == before_tx
        db.session.get(app_module.InOrder, return_id).customer_id = ids['cus_a']
        db.session.commit()
    assert warehouse.post(complete_url, json={}).status_code == 200
    assert warehouse.post(f'/after_sale_out/{exchange_id}/revert', json={}).status_code == 200
    with app_module.app.app_context():
        assert db.session.get(app_module.Material, ids['mat_d1']).stock == stock
