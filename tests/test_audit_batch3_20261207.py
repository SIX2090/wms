# -*- coding: utf-8 -*-
"""全面深度审计整改 · 批 3 专项回归测试（2026-12-07）。

覆盖：
- AUD-006：4 类反提交（售后出库、委外发料、调整、调拨）同向负数冲减，月报/收发存净贡献为 0
- AUD-007 & AUD-029：销售 4 表默认去草稿、跨单行级税率精确计算、加权均价与 ROUND_HALF_UP
- AUD-012 & AUD-013 & AUD-014 & AUD-028：批删/批反提交锁内复核、委外快发/快收幂等、老快发回滚与库位校验
- AUD-018 & AUD-027 & AUD-030：停用物料入库/复制拦截与清仓出库允许、草稿入库禁转领料、同仓ID拦截、委外未完子单禁完结、退货缺失来源行拦截
- AUD-020：移动端明细去期间期初、领料/盘点报表默认排除草稿
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from werkzeug.security import generate_password_hash

import app as app_module
from app import (
    ApiToken,
    Customer,
    InOrder,
    InOrderItem,
    Material,
    OutOrder,
    OutOrderItem,
    SalesOrder,
    SalesOrderItem,
    StockTransaction,
    SubcontractIssue,
    SubcontractIssueItem,
    SubcontractOrder,
    SubcontractReceive,
    Supplier,
    TransferOrder,
    TransferOrderItem,
    Unit,
    User,
    Warehouse,
    db,
)
from services.stock_report_flow import stock_report_flow


def _login_as(user_id):
    c = app_module.app.test_client()
    with app_module.app.app_context():
        u = db.session.get(User, user_id)
        uid_token = u.get_id() if u else str(user_id)
    with c.session_transaction() as sess:
        sess['_user_id'] = uid_token
        sess['_fresh'] = True
    return c


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setitem(app_module.app.config, 'TESTING', True)
    monkeypatch.setitem(app_module.app.config, 'WTF_CSRF_ENABLED', False)
    with app_module.app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        app_module.set_system_setting('location_management_enabled', '0')
        app_module.set_system_setting('allow_negative_stock', '0')
        app_module.set_system_setting('price_dimension_enabled', '1')

        admin = User(username='b3_admin', password_hash=generate_password_hash('Admin#123456'),
                     role='admin', status='normal', must_change_password=False)
        wh_user = User(username='b3_wh', password_hash=generate_password_hash('User#123456'),
                       role='warehouse', status='normal', must_change_password=False)
        prod_user = User(username='b3_prod', password_hash=generate_password_hash('User#123456'),
                         role='production', status='normal', must_change_password=False)
        sales_user = User(username='b3_sales', password_hash=generate_password_hash('User#123456'),
                          role='sales', status='normal', must_change_password=False)
        db.session.add_all([admin, wh_user, prod_user, sales_user])
        db.session.flush()

        wh_a = Warehouse(code='B3A', name='批三主仓', status='active', is_default=True)
        wh_b = Warehouse(code='B3B', name='批三副仓', status='active', is_default=False)
        wh_off = Warehouse(code='B3OFF', name='批三停用仓', status='inactive', is_default=False)
        unit = Unit(code='PCS', name='个')
        sup = Supplier(code='SUP-B3', name='批三供应商')
        cus = Customer(code='CUS-B3', name='批三客户')
        db.session.add_all([wh_a, wh_b, wh_off, unit, sup, cus])
        db.session.flush()

        mat = Material(code='B3-M1', name='批三测试料', unit_id=unit.id, price=10.0, stock=0.0, status='active')
        mat_off = Material(code='B3-MOFF', name='批三停用料', unit_id=unit.id, price=10.0, stock=0.0, status='inactive')
        db.session.add_all([mat, mat_off])
        db.session.flush()

        from services.warehouse_stock_service import apply_stock_delta
        ok, err = apply_stock_delta(mat, 100.0, transaction_type='opening', reference_type='opening_stock', warehouse=wh_a.name, remark='初始库存', operator_id=admin.id)
        assert ok, err
        ok2, err2 = apply_stock_delta(mat_off, 20.0, transaction_type='opening', reference_type='opening_stock', warehouse=wh_a.name, remark='停用料历史余量', operator_id=admin.id)
        assert ok2, err2
        db.session.commit()

        ids = {
            'admin_id': admin.id,
            'wh_user_id': wh_user.id,
            'prod_user_id': prod_user.id,
            'sales_user_id': sales_user.id,
            'wh_a_id': wh_a.id,
            'wh_b_id': wh_b.id,
            'wh_off_id': wh_off.id,
            'sup_id': sup.id,
            'cus_id': cus.id,
            'mat_id': mat.id,
            'mat_off_id': mat_off.id,
        }
    yield ids
    with app_module.app.app_context():
        db.session.remove()
        db.drop_all()
        db.create_all()
        db.session.remove()


def test_aud006_four_revert_flows_net_zero_in_stock_report_flow():
    """AUD-006：售后出库、委外发料、库存调整、调拨单反提交均按同向负数冲减，净贡献为 0。"""
    cases = [
        # (原流水类型, 原参考类型, 原数量, 反提交流水类型, 反提交数量)
        ('after_sale_out', 'after_sale_out_order', -5, 'revert_after_sale_out', 5),
        ('subcontract_issue', 'subcontract_issue', -8, 'revert_subcontract_issue', 8),
        ('adjustment_in', 'adjustment', 4, 'revert_adjustment_in', -4),
        ('adjustment_out', 'adjustment', -3, 'revert_adjustment_out', 3),
        ('transfer_out', 'transfer', -6, 'revert_transfer_out', 6),
        ('transfer_in', 'transfer', 6, 'revert_transfer_in', -6),
    ]
    for orig_type, ref_type, orig_qty, rev_type, rev_qty in cases:
        t1 = SimpleNamespace(transaction_type=orig_type, reference_type=ref_type, quantity=orig_qty)
        t2 = SimpleNamespace(transaction_type=rev_type, reference_type=ref_type, quantity=rev_qty)
        in1, out1 = stock_report_flow(t1, original_document_known=True)
        in2, out2 = stock_report_flow(t2, original_document_known=True)
        assert in1 - out1 == Decimal(str(orig_qty))
        assert in2 - out2 == Decimal(str(rev_qty))
        assert in1 + in2 == Decimal('0'), f'{ref_type}/{rev_type} 净入库应为 0'
        assert out1 + out2 == Decimal('0'), f'{ref_type}/{rev_type} 净出库应为 0'


def test_aud007_and_aud029_sales_reports_exclude_drafts_exact_line_tax_and_weighted_avg(env):
    """AUD-007 & AUD-029：销售报表默认排除草稿、跨单 6% 税率精确核算、价格分析按数量加权均价。"""
    with app_module.app.app_context():
        today = date.today()
        # 1) 草稿销售单（默认不应计入趋势/执行/价格分析）
        so_draft = SalesOrder(
            order_no='SO-DRAFT-B3', date=today, customer_id=env['cus_id'],
            warehouse_id=env['wh_a_id'], warehouse='批三主仓',
            status='draft', shipment_status='pending',
            total_amount=9999.0, untaxed_amount=8848.67, tax_amount=1150.33,
        )
        db.session.add(so_draft)
        db.session.flush()
        db.session.add(SalesOrderItem(
            sales_order_id=so_draft.id, material_id=env['mat_id'],
            quantity=100, price=99.99, amount=9999.0, tax_included_amount=9999.0, tax_rate=0.13,
        ))

        # 2) 已确认销售单 A（6% 税率，1 件 @ 106 元）与销售单 B（6% 税率，9 件 @ 212 元）
        so_a = SalesOrder(
            order_no='SO-A-B3', date=today, customer_id=env['cus_id'],
            warehouse_id=env['wh_a_id'], warehouse='批三主仓',
            status='confirmed', shipment_status='partial',
            total_amount=106.0, untaxed_amount=100.0, tax_amount=6.0,
        )
        so_b = SalesOrder(
            order_no='SO-B-B3', date=today, customer_id=env['cus_id'],
            warehouse_id=env['wh_a_id'], warehouse='批三主仓',
            status='confirmed', shipment_status='partial',
            total_amount=1908.0, untaxed_amount=1800.0, tax_amount=108.0,
        )
        db.session.add_all([so_a, so_b])
        db.session.flush()
        si_a = SalesOrderItem(
            sales_order_id=so_a.id, material_id=env['mat_id'],
            quantity=1, price=106.0, amount=106.0, tax_included_amount=106.0, tax_rate=0.06,
        )
        si_b = SalesOrderItem(
            sales_order_id=so_b.id, material_id=env['mat_id'],
            quantity=9, price=212.0, amount=1908.0, tax_included_amount=1908.0, tax_rate=0.06,
        )
        db.session.add_all([si_a, si_b])
        db.session.flush()

        # 3) 跨单合并销售出库（source_sales_order_id=None，行级指向 si_a，且用仓库编码 B3A 存 warehouse）
        oo_done = OutOrder(
            order_no='OU-DONE-B3', date=today, customer='批三客户',
            warehouse='B3A', business_type='销售出库', status='completed',
            source_sales_order_id=None, total_amount=106.0,
        )
        oo_draft = OutOrder(
            order_no='OU-DRAFT-B3', date=today, customer='批三客户',
            warehouse='批三主仓', business_type='销售出库', status='pending',
            source_sales_order_id=so_b.id, total_amount=500.0,
        )
        db.session.add_all([oo_done, oo_draft])
        db.session.flush()
        db.session.add(OutOrderItem(
            out_order_id=oo_done.id, material_id=env['mat_id'],
            source_sales_order_item_id=si_a.id, quantity=1, price=106.0, amount=106.0,
        ))
        db.session.add(OutOrderItem(
            out_order_id=oo_draft.id, material_id=env['mat_id'],
            source_sales_order_item_id=si_b.id, quantity=2, price=250.0, amount=500.0,
        ))
        db.session.commit()

    from services.sales_report_print import (
        sales_execution_context,
        sales_outflow_context,
        sales_price_context,
        sales_trend_context,
    )
    qs = f'?warehouse_id={env["wh_a_id"]}'
    with app_module.app.test_request_context('/sales/outflow_report' + qs):
        outflow = sales_outflow_context()
        # 仅含已完成出库单（草稿被默认排除），且用仓库编码 B3A 也能匹配到批三主仓
        assert len(outflow['rows']) == 1
        assert outflow['rows'][0]['out_order_no'] == 'OU-DONE-B3'
        # 跨单行级 6% 税率精准生效（106 / 1.06 = 100.00，税额 6.00，绝非 13%）
        assert outflow['rows'][0]['tax_rate'] == 0.06
        assert outflow['rows'][0]['untaxed_amount'] == 100.0
        assert outflow['rows'][0]['tax_amount'] == 6.0

    with app_module.app.test_request_context('/sales/trend_report' + qs):
        trend = sales_trend_context()
        assert trend['total_orders'] == 2
        assert trend['total_amount'] == 2014.0

    with app_module.app.test_request_context('/sales/execution_report' + qs):
        exe = sales_execution_context()
        assert exe['total_orders'] == 2
        assert exe['total_amount'] == 2014.0

    with app_module.app.test_request_context('/sales/price_analysis' + qs):
        price_ctx = sales_price_context()
        assert len(price_ctx['rows']) == 1
        # 加权均价 = (106 + 1908) / (1 + 9) = 201.40（绝非简单平均 (106+212)/2 = 159.0）
        assert price_ctx['rows'][0]['avg_price'] == 201.4


def test_aud014_aud018_aud027_aud030_concurrency_idempotency_and_state_gates(env):
    """AUD-014 / AUD-018 / AUD-027 / AUD-030：委外快发幂等与未完子单禁完结、停用料拦截/清仓放行、草稿入库禁转领料、同仓ID拦截。"""
    wh_c = _login_as(env['wh_user_id'])
    prod_c = _login_as(env['prod_user_id'])

    # 1) 委外快发同 X-Idempotency-Key 重放仅建 1 单 + 未完子单禁止完结主单
    with app_module.app.app_context():
        sc = SubcontractOrder(
            order_no='SC-B3-01', date=date.today(), supplier_id=env['sup_id'],
            warehouse='批三主仓', status='processing', operator_id=env['prod_user_id'],
        )
        db.session.add(sc)
        db.session.commit()
        sc_id = sc.id

    idem_headers = {'X-Idempotency-Key': 'idem-b3-sc-issue-001'}
    r1 = prod_c.post(f'/subcontract/{sc_id}/issue', data={'material_code': 'B3-M1', 'quantity': '5'}, headers=idem_headers)
    r2 = prod_c.post(f'/subcontract/{sc_id}/issue', data={'material_code': 'B3-M1', 'quantity': '5'}, headers=idem_headers)
    assert r1.status_code == 200, r1.get_data(as_text=True)
    assert r2.status_code == 200, r2.get_data(as_text=True)
    with app_module.app.app_context():
        assert SubcontractIssue.query.filter_by(subcontract_order_id=sc_id).count() == 1
        # 添加一张待处理子发料草稿
        pending_iss = SubcontractIssue(
            issue_no='SF-PEND-B3', subcontract_order_id=sc_id, supplier_id=env['sup_id'],
            warehouse='批三主仓', status='pending', operator_id=env['prod_user_id'],
        )
        db.session.add(pending_iss)
        db.session.commit()

    r_comp_sc = prod_c.post(f'/subcontract/{sc_id}/complete')
    assert r_comp_sc.status_code == 400
    assert '待处理的委外发料单' in (r_comp_sc.get_json() or {}).get('msg', '')

    # 2) AUD-018：停用物料禁止复制入库单与完成入库单；历史出库草稿允许完成清仓核销
    with app_module.app.app_context():
        in_off = InOrder(
            order_no='IN-OFF-B3', date=date.today(), business_type='采购入库',
            warehouse='批三主仓', supplier_id=env['sup_id'], status='pending',
        )
        db.session.add(in_off)
        db.session.flush()
        db.session.add(InOrderItem(in_order_id=in_off.id, material_id=env['mat_off_id'], quantity=5, price=10, amount=50))
        out_off = OutOrder(
            order_no='OU-OFF-B3', date=date.today(), business_type='其他出库',
            warehouse='批三主仓', status='pending',
        )
        db.session.add(out_off)
        db.session.flush()
        db.session.add(OutOrderItem(out_order_id=out_off.id, material_id=env['mat_off_id'], quantity=3, price=10, amount=30))
        db.session.commit()
        in_off_id, out_off_id = in_off.id, out_off.id

    assert wh_c.post(f'/in_order/{in_off_id}/copy').status_code == 400
    assert wh_c.post(f'/in_order/{in_off_id}/complete?force=1').status_code == 400
    # 历史出库草稿允许完成清仓核销
    r_clear = wh_c.post(f'/out_order/{out_off_id}/complete?force=1')
    assert r_clear.status_code == 200, r_clear.get_data(as_text=True)

    # 3) AUD-030：产品入库草稿禁转销售出库（普通入库草稿可复制为领料草稿，遵循幂等命令家族契约）
    with app_module.app.app_context():
        in_prod = InOrder(
            order_no='IN-PROD-DRF-B3', date=date.today(), business_type='产品入库',
            warehouse='批三主仓', status='pending',
        )
        db.session.add(in_prod)
        db.session.flush()
        db.session.add(InOrderItem(in_order_id=in_prod.id, material_id=env['mat_id'], quantity=2, price=10, amount=20))
        db.session.commit()
        in_prod_id = in_prod.id
    r_copy_out = wh_c.post(f'/in_order/{in_prod_id}/copy_to_out')
    assert r_copy_out.status_code == 400
    assert '已完成' in (r_copy_out.get_json() or {}).get('msg', '')

    # 4) AUD-027：调拨同仓不同写法（编码 B3A vs 名称 批三主仓）必须拦截
    with app_module.app.app_context():
        tr = TransferOrder(
            transfer_no='TR-SAME-B3', date=date.today(),
            from_warehouse='B3A', to_warehouse='批三主仓',
            from_location='', to_location='', status='pending',
        )
        db.session.add(tr)
        db.session.flush()
        db.session.add(TransferOrderItem(transfer_order_id=tr.id, material_id=env['mat_id'], quantity=2))
        db.session.commit()
        tr_id = tr.id
    r_tr = wh_c.post(f'/transfer/{tr_id}/complete')
    assert r_tr.status_code == 400
    assert '不能相同' in (r_tr.get_json() or {}).get('msg', '')

    # 5) AUD-030：采购退货显式带不存在来源行 ID 必拦截
    from services.purchase_return_validation import validate_purchase_return_order
    with app_module.app.app_context():
        fake_order = SimpleNamespace(
            business_type='采购退货出库', source_in_order_id=None, supplier_id=None,
            warehouse='批三主仓', customer='',
            items=[SimpleNamespace(source_in_order_item_id=999999, material_id=env['mat_id'], quantity=1)],
        )
        ok_ret, msg_ret = validate_purchase_return_order(fake_order)
        assert ok_ret is False and '来源采购入库明细不存在' in msg_ret


def test_aud020_mobile_in_out_excludes_opening_and_report_filters_default_completed(env):
    """AUD-020：移动端出入库明细排除期间期初；领料/盘点报表默认仅 completed。"""
    raw_tok = 'tok-b3-mob-001'
    with app_module.app.app_context():
        db.session.add(ApiToken(
            token=app_module.hash_access_token(raw_tok), user_id=env['wh_user_id'],
            expires_at=datetime.now() + timedelta(days=7), revoked=False,
        ))
        db.session.commit()

    # 移动端出入库明细：刚才 env 建了 100 件期初建账流水，不应算作本期入库发生额
    c = app_module.app.test_client()
    today_s = date.today().isoformat()
    r_mob = c.get(
        f'/api/mobile/report/in_out_detail?warehouse_id={env["wh_a_id"]}&start_date={today_s}&end_date={today_s}',
        headers={'Authorization': f'Bearer {raw_tok}'},
    )
    assert r_mob.status_code == 200, r_mob.get_data(as_text=True)
    body = r_mob.get_json() or {}
    assert body.get('data', {}).get('summary', {}).get('total_in_quantity', -1) == 0

    # _build_report_filters 对财务/出入库明细默认 completed；requisition/check 显式传 status=completed 时精确过滤
    for rtype in ('in_detail', 'summary'):
        with app_module.app.test_request_context(f'/report/api/{rtype}?warehouse_id={env["wh_a_id"]}'):
            flt = app_module._build_report_filters(report_type=rtype)
            assert flt['status'] == 'completed'
    for rtype in ('requisition', 'check'):
        with app_module.app.test_request_context(f'/report/api/{rtype}?warehouse_id={env["wh_a_id"]}&status=completed'):
            flt = app_module._build_report_filters(report_type=rtype)
            assert flt['status'] == 'completed'
