# -*- coding: utf-8 -*-
"""卡片 5 端到端行为回归：统一价格可见性策略在期初、报表与导出中的双态行为验证。"""
from __future__ import annotations

from tests.template_config import read_config
from datetime import date
import io

import openpyxl
import pytest
from werkzeug.security import generate_password_hash

import app as w
from tests.document_revision_client import document_post


def _workbook_sheet_rows(xlsx_bytes: bytes, sheet_name: str | None = None) -> list[tuple]:
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    try:
        ws = wb[sheet_name] if sheet_name else wb.active
        return list(ws.iter_rows(values_only=True))
    finally:
        wb.close()


def _client_for(user_id: int):
    client = w.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user_id)
        sess['_fresh'] = True
    return client


@pytest.fixture
def policy_env(monkeypatch):
    monkeypatch.setitem(w.app.config, 'TESTING', True)
    monkeypatch.setitem(w.app.config, 'WTF_CSRF_ENABLED', False)
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()

        pw = generate_password_hash('Test@12345')
        admin_u = w.User(username='p5_admin', role='admin', status='normal', password_hash=pw, must_change_password=False)
        wh_u = w.User(username='p5_wh', role='warehouse', status='normal', password_hash=pw, must_change_password=False)
        fin_u = w.User(username='p5_fin', role='finance', status='normal', password_hash=pw, must_change_password=False)

        wh1 = w.Warehouse(code='WH-P5-1', name='策略主仓', status='active', is_default=True)
        wh2 = w.Warehouse(code='WH-P5-2', name='策略备仓', status='active', is_default=False)
        unit = w.Unit(code='PCS', name='个')
        cat = w.MaterialCategory(code='CAT-P5', name='默认分类')
        sup = w.Supplier(code='SUP-P5', name='策略供应商')
        cust = w.Customer(code='CUST-P5', name='策略客户')
        w.db.session.add_all([admin_u, wh_u, fin_u, wh1, wh2, unit, cat, sup, cust])
        w.db.session.flush()

        mat = w.Material(
            code='MAT-P5', name='策略测试料', spec='SPEC-1',
            category_id=cat.id, unit_id=unit.id, supplier_id=sup.id,
            price=88.88, stock=0, status='active',
        )
        w.db.session.add(mat)
        w.db.session.flush()

        # 期初单据 + 明细（带非零单价 45.67，用于验证关价下维护 vs 查询分流）
        os_doc = w.OpeningStockDoc(
            doc_no='QS26120099', date=date(2026, 12, 1), warehouse_id=wh1.id,
            status='active', remark='策略期初单', operator_id=admin_u.id,
        )
        w.db.session.add(os_doc)
        w.db.session.flush()
        os_line = w.OpeningStock(
            doc_id=os_doc.id, material_id=mat.id, warehouse_id=wh1.id,
            quantity=10, price=45.67, amount=456.70, date=date(2026, 12, 1), remark='期初行',
        )
        w.db.session.add(os_line)
        from services.warehouse_stock_service import apply_opening_balance
        apply_opening_balance(mat, 10.0, warehouse=wh1, operator_id=admin_u.id, remark='策略期初')

        # 入库单（含非零单价与真实 0 元单价）
        in_order = w.InOrder(
            order_no='IN-P5-01', date=date(2026, 12, 2), business_type='采购入库',
            warehouse=wh1.name, supplier_id=sup.id, status='completed',
            total_amount=666.60, operator_id=admin_u.id,
        )
        w.db.session.add(in_order)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(
            in_order_id=in_order.id, material_id=mat.id, quantity=10, price=66.66, amount=666.60,
        ))

        # 采购申请单
        pr = w.PurchaseRequest(
            request_no='PR-P5-01', date=date(2026, 12, 2), applicant='张三',
            department='采购部', urgency='normal', status='approved', operator_id=admin_u.id,
        )
        w.db.session.add(pr)
        w.db.session.flush()
        w.db.session.add(w.PurchaseRequestItem(
            purchase_request_id=pr.id, material_id=mat.id, quantity=4,
            estimated_price=33.33, estimated_amount=133.32,
        ))

        # 售后出库单
        aso = w.AfterSaleOutOrder(
            order_no='AS-P5-01', date=date(2026, 12, 2), customer='策略客户',
            customer_id=cust.id, warehouse=wh1.name, status='completed',
            total_amount=99.90, operator_id=admin_u.id,
        )
        w.db.session.add(aso)
        w.db.session.flush()
        w.db.session.add(w.AfterSaleOutOrderItem(
            after_sale_out_order_id=aso.id, material_id=mat.id,
            quantity=2, price=49.95, amount=99.90,
        ))

        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
        ids = {
            'admin_id': admin_u.id,
            'wh_user_id': wh_u.id,
            'fin_id': fin_u.id,
            'wh1_id': wh1.id,
            'wh2_id': wh2.id,
            'mat_id': mat.id,
            'os_doc_id': os_doc.id,
            'os_line_id': os_line.id,
        }

    yield ids
    with w.app.app_context():
        w.db.session.remove()


@pytest.mark.parametrize('role', [' ADMIN ', 'Warehouse'])
@pytest.mark.parametrize('page', ['add', 'detail'])
def test_opening_maintenance_requires_exact_account_role(policy_env, role, page):
    """历史角色即使可被价格策略规范化，也不能取得仓管的页面权限。"""
    ids = policy_env
    with w.app.app_context():
        actor = w.db.session.get(w.User, ids['wh_user_id'])
        actor.role = role
        w.db.session.commit()
        assert actor.role == role
        assert not w.price_dimension_enabled()
    client = _client_for(ids['wh_user_id'])
    if page == 'add':
        assert client.get('/opening_stock/add').status_code == 403
    else:
        detail = client.get(f"/opening_stock/{ids['os_doc_id']}")
        assert detail.status_code == 200
        html = detail.get_data(as_text=True)
        assert '45.67' not in html and '456.7' not in html
        assert 'id="openingGrid"' in html and 'saveDocument()' not in html
        assert 'id="openingStockReadTable"' not in html and 'disabled id="headerDocDate"' in html
    assert client.post('/opening_stock/save', json={}).status_code == 403


def test_opening_maintenance_vs_query_under_price_off_and_on(policy_env):
    """核心双口径验证：关价时 admin/warehouse 仍可维护期初计价，finance 与明细查询一律隐价。"""
    ids = policy_env

    # 1) 全局关价（price_dimension_enabled='0'）
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()

    # admin / warehouse 进入期初维护页仍保留单价/金额供维护，且可正常保存修改计价
    for uid in (ids['admin_id'], ids['wh_user_id']):
        client = _client_for(uid)
        add_resp = client.get('/opening_stock/add')
        assert add_resp.status_code == 200

        detail_resp = client.get(f"/opening_stock/{ids['os_doc_id']}")
        assert detail_resp.status_code == 200
        detail_html = detail_resp.get_data(as_text=True)
        assert '45.67' in detail_html, '关价时管理员/仓管期初维护页必须保留单价供维护'
        assert read_config(detail_html, 'openingConfigData')['showPrice'] is False

        # 但同一角色调用明细查询 JSON（DOCUMENT_QUERY）仍须遵循关价隐藏
        line_resp = client.get(f"/opening_stock/line/{ids['os_line_id']}")
        assert line_resp.status_code == 200
        rec = line_resp.get_json()['record']
        assert rec['quantity'] == 10
        assert 'price' not in rec and 'amount' not in rec

    # warehouse 在关价状态下经正常单据页带乐观锁版本提交保存，更新期初单价为 51.25 仍须生效
    wh_client = _client_for(ids['wh_user_id'])
    save_resp = document_post(wh_client, '/opening_stock/save', json={
        'doc_id': ids['os_doc_id'],
        'date': '2026-12-01',
        'warehouse_id': ids['wh1_id'],
        'remark': '关价维护计价',
        'items': [{
            'line_id': ids['os_line_id'],
            'material_id': ids['mat_id'],
            'warehouse_id': ids['wh1_id'],
            'quantity': 10,
            'price': 51.25,
            'remark': '调价后',
        }],
    })
    assert save_resp.status_code == 200 and save_resp.get_json()['status'] == 'success'
    with w.app.app_context():
        refreshed = w.db.session.get(w.OpeningStock, ids['os_line_id'])
        assert refreshed.price == pytest.approx(51.25)
        assert refreshed.amount == pytest.approx(512.50)

    # finance 只读角色关价访问详情走只读页且不泄价，无权进新建页，明细 JSON 不含价格键
    fin_client = _client_for(ids['fin_id'])
    denied = fin_client.get('/opening_stock/add')
    assert denied.status_code == 302 and denied.headers['Location'] == '/'
    assert fin_client.get('/opening_stock/add', headers={'Accept': 'application/json'}).status_code == 403
    fin_detail = fin_client.get(f"/opening_stock/{ids['os_doc_id']}")
    assert fin_detail.status_code == 200
    fin_html = fin_detail.get_data(as_text=True)
    assert '51.25' not in fin_html and '512.5' not in fin_html
    def finance_record():
        # 维护用的单行接口对财务始终关闭。通过财务有权访问的分仓明细核验同一行。
        path = f"/opening_stock/line/{ids['os_line_id']}"
        denied_line = fin_client.get(path)
        assert denied_line.status_code == 302 and denied_line.headers['Location'] == '/'
        assert fin_client.get(path, headers={'Accept': 'application/json'}).status_code == 403
        result = fin_client.get('/api/opening_stock', query_string={'warehouse_id': ids['wh1_id']})
        assert result.status_code == 200
        data = result.get_json()['data']
        assert data['total'] == 1
        line, = data['items']
        assert line['id'] == ids['os_line_id'] and line['quantity'] == 10
        return line

    fin_line = finance_record()
    assert 'price' not in fin_line and 'amount' not in fin_line

    # 2) 开启全局价格（price_dimension_enabled='1'）：查询接口立即恢复展示最新计价
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()

    for uid in (ids['admin_id'], ids['wh_user_id']):
        rec_on = _client_for(uid).get(f"/opening_stock/line/{ids['os_line_id']}").get_json()['record']
        assert rec_on['price'] == pytest.approx(51.25)
        assert rec_on['amount'] == pytest.approx(512.50)
    fin_on = finance_record()
    assert fin_on['price'] == pytest.approx(51.25)
    assert fin_on['amount'] == pytest.approx(512.50)


def test_report_and_export_endpoints_respect_unified_price_policy(policy_env):
    """首批接入的报表与通用导出在关价/开价双态下保持完全一致的隐价与展示行为。"""
    ids = policy_env
    admin_c = _client_for(ids['admin_id'])

    # 1) 关价状态
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()

    assert admin_c.get('/report/view/purchase_price_analysis').status_code == 302
    assert admin_c.get('/report/api/purchase_price_analysis').status_code == 400
    assert admin_c.get('/report/purchase_price_analysis/print_excel').status_code == 400

    inout_off = admin_c.get(f"/report/inout/export?warehouse_id={ids['wh1_id']}")
    assert inout_off.status_code == 200
    in_rows_off = _workbook_sheet_rows(inout_off.data, '入库统计')
    assert in_rows_off[1][0] == 'IN-P5-01' and in_rows_off[1][8] is None

    in_exp_off = admin_c.get(f"/export/in_order?warehouse_id={ids['wh1_id']}")
    assert in_exp_off.status_code == 200
    in_exp_rows_off = _workbook_sheet_rows(in_exp_off.data)
    assert '单价' not in in_exp_rows_off[0] and '金额' not in in_exp_rows_off[0]

    pr_exp_off = admin_c.get('/export/purchase_request')
    assert pr_exp_off.status_code == 200
    pr_rows_off = _workbook_sheet_rows(pr_exp_off.data)
    assert '预估单价' not in pr_rows_off[0] and '预估金额' not in pr_rows_off[0]

    aso_exp_off = admin_c.get(f"/export/after_sale_out?warehouse_id={ids['wh1_id']}")
    assert aso_exp_off.status_code == 200
    aso_rows_off = _workbook_sheet_rows(aso_exp_off.data)
    assert '单价' not in aso_rows_off[0] and '金额' not in aso_rows_off[0]

    # 2) 开价状态
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()

    assert admin_c.get('/report/view/purchase_price_analysis').status_code == 200

    inout_on = admin_c.get(f"/report/inout/export?warehouse_id={ids['wh1_id']}")
    assert inout_on.status_code == 200
    in_rows_on = _workbook_sheet_rows(inout_on.data, '入库统计')
    assert in_rows_on[1][8] == pytest.approx(666.60)

    in_exp_on = admin_c.get(f"/export/in_order?warehouse_id={ids['wh1_id']}")
    assert in_exp_on.status_code == 200
    in_exp_rows_on = _workbook_sheet_rows(in_exp_on.data)
    assert '单价' in in_exp_rows_on[0] and '金额' in in_exp_rows_on[0]
    assert in_exp_rows_on[1][in_exp_rows_on[0].index('单价')] == pytest.approx(66.66)

    pr_exp_on = admin_c.get('/export/purchase_request')
    assert pr_exp_on.status_code == 200
    pr_rows_on = _workbook_sheet_rows(pr_exp_on.data)
    assert '预估单价' in pr_rows_on[0]
    assert pr_rows_on[1][pr_rows_on[0].index('预估单价')] == pytest.approx(33.33)

    aso_exp_on = admin_c.get(f"/export/after_sale_out?warehouse_id={ids['wh1_id']}")
    assert aso_exp_on.status_code == 200
    aso_rows_on = _workbook_sheet_rows(aso_exp_on.data)
    assert '单价' in aso_rows_on[0]
    assert aso_rows_on[1][aso_rows_on[0].index('单价')] == pytest.approx(49.95)
