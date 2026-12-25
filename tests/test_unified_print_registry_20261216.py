# -*- coding: utf-8 -*-
"""全系统统一打印底座回归测试（BUG-2026-12-16-008）。

覆盖：
1. A9：`services/print_registry.py` 全部 8 个公开函数单测；
2. 通用泛型打印路由 `/print/doc/<doc_code>/<id>/{options,preview,excel}`（含 404/403 边界）；
3. 普通入库/出库打通统一模板中心 `ExcelPrintTemplate`（`center:<id>` + 默认生效 + 兼容旧表）；
4. 销售报价单（`sales_quote`）纳入统一打印、销售出库箱号勾选框收口、6 张列表页行级打印图标。
"""
from __future__ import annotations

import io
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent


# ==================== 1. A9 新增业务函数直指回归 ====================

def test_get_print_doc_spec():
    from services.print_registry import get_print_doc_spec

    spec = get_print_doc_spec('work_order')
    assert spec is not None and spec['model'] == 'WorkOrder' and spec['number_attr'] == 'work_order_no'
    q_spec = get_print_doc_spec('sales_quote')
    assert q_spec is not None and q_spec['model'] == 'SalesQuotation' and q_spec['number_attr'] == 'quote_no'
    assert get_print_doc_spec('nonexistent_doc_xyz') is None


def test_list_print_doc_codes():
    from services.print_registry import list_print_doc_codes

    all_codes = list_print_doc_codes(include_subcodes=True)
    model_codes = list_print_doc_codes(include_subcodes=False)
    assert 'sales_out' in all_codes and 'sales_out' not in model_codes
    for expected in ('work_order', 'sales_quote', 'in_order', 'out_order', 'sales_order', 'bom'):
        assert expected in model_codes


def test_doc_url_prefix():
    from services.print_registry import doc_url_prefix

    assert doc_url_prefix('sales_order') == 'sales'
    assert doc_url_prefix('work_order') == 'work_order'
    assert doc_url_prefix('sales_quote') == 'sales_quote'
    assert doc_url_prefix('custom_future_doc') == 'custom_future_doc'


def test_print_doc_options_url():
    from services.print_registry import print_doc_options_url

    assert print_doc_options_url('sales_order', 7) == '/sales/7/print_options'
    assert print_doc_options_url('work_order', 12) == '/work_order/12/print_options'
    assert print_doc_options_url('sales_quote', 3) == '/sales_quote/3/print_options'


def test_build_doc_excel_print_types():
    from services.print_registry import build_doc_excel_print_types

    types_map = build_doc_excel_print_types()
    assert {'work_order', 'sales_quote', 'sales_out', 'in_order', 'out_order', 'bom'} <= set(types_map)
    assert types_map['sales_quote']['label'] == '销售报价单'


def test_build_doc_route_models():
    from services.print_registry import build_doc_route_models

    models_map = build_doc_route_models()
    assert models_map['sales_quote'] == ('sales_quote', 'SalesQuotation')
    assert models_map['work_order'] == ('work_order', 'WorkOrder')
    assert 'in_order' not in models_map
    assert 'out_order' not in models_map
    assert 'sales_out' not in models_map


def test_build_doc_print_role_map():
    from services.print_registry import build_doc_print_role_map

    roles = build_doc_print_role_map()
    assert 'sales' in roles['sales_quote']
    assert 'production' in roles['work_order']
    assert 'warehouse' in roles['in_order']


def test_get_doc_number():
    from services.print_registry import get_doc_number

    assert get_doc_number(SimpleNamespace(work_order_no='WO-999'), 'work_order') == 'WO-999'
    assert get_doc_number(SimpleNamespace(quote_no='QT-888'), 'sales_quote') == 'QT-888'
    assert get_doc_number(SimpleNamespace(id=42), 'bom') == '42'
    assert get_doc_number(None, 'bom', fallback='N/A') == 'N/A'


def test_get_doc_items():
    from services.print_registry import get_doc_items

    wo = SimpleNamespace(materials=['m1', 'm2'])
    op = SimpleNamespace(lines=['l1'])
    so = SimpleNamespace(items=['i1'])
    assert get_doc_items(wo, 'work_order') == ['m1', 'm2']
    assert get_doc_items(op, 'opening_stock') == ['l1']
    assert get_doc_items(so, 'sales_order') == ['i1']
    assert get_doc_items(None, 'sales_order') == []


def test_resolve_print_model():
    from services.print_registry import resolve_print_model
    from models import SalesQuotation, WorkOrder

    assert resolve_print_model('SalesQuotation') is SalesQuotation
    assert resolve_print_model('WorkOrder') is WorkOrder
    assert resolve_print_model('NonexistentModelXYZ') is None
    assert resolve_print_model('') is None


# ==================== 2. 模板与列表页统一入口静态契约 ====================

def test_unified_print_templates_and_list_buttons():
    out_detail = (ROOT / 'app/templates/out_order_detail.html').read_text(encoding='utf-8')
    assert '送货单（隐藏箱号）' not in out_detail
    assert "document_print_menu('out_order', order.id)" in out_detail

    opts = (ROOT / 'app/templates/document_print_options.html').read_text(encoding='utf-8')
    assert 'documentPrintShowBox' in opts
    assert 'has_box_numbers' in opts

    quote = (ROOT / 'app/templates/sales_quote.html').read_text(encoding='utf-8')
    assert "document_print_menu('sales_quote', quote.id" in quote
    assert 'data-print-quote' not in quote

    for tpl_name, expected in (
        ('sales_order.html', "document_print_menu('sales_order', order.id, icon_only=true)"),
        ('purchase_order.html', "document_print_menu('purchase_order', order.id, icon_only=true)"),
        ('purchase_request.html', "document_print_menu('purchase_request', order.id, icon_only=true)"),
        ('requisition.html', "document_print_menu('requisition', requisition.id, icon_only=true)"),
        ('work_order_list.html', "document_print_menu('work_order', wo.id, icon_only=true)"),
        ('sales_quote_list.html', "document_print_menu('sales_quote', entry.id, icon_only=true)"),
    ):
        text = (ROOT / 'app/templates' / tpl_name).read_text(encoding='utf-8')
        assert expected in text, f'{tpl_name} 缺少统一行级打印宏 {expected}'


# ==================== 3. 泛型路由、报价单打印与入出库模板中心打通端到端 ====================

def test_generic_print_routes_sales_quote_and_unified_center_for_in_out(tmp_path, monkeypatch):
    import app as wms_app
    from doc_print_excel import generate_builtin_template

    monkeypatch.setattr(wms_app.app, 'static_folder', str(tmp_path))

    with wms_app.app.app_context():
        wms_app.db.create_all()
        admin = wms_app.User.query.filter_by(role='admin').first()
        if not admin:
            admin = wms_app.User(username='uni_print_admin', password_hash='x', role='admin')
            wms_app.db.session.add(admin)
            wms_app.db.session.flush()
        purchaser = wms_app.User.query.filter_by(username='uni_print_purchase').first()
        if not purchaser:
            purchaser = wms_app.User(username='uni_print_purchase', password_hash='x', role='purchase')
            wms_app.db.session.add(purchaser)
            wms_app.db.session.flush()
        unit = wms_app.Unit.query.filter_by(name='台').first() or wms_app.Unit.query.filter_by(code='U-UNI').first()
        if not unit:
            unit = wms_app.Unit(code='U-UNI', name='台')
            wms_app.db.session.add(unit)
        wh = wms_app.Warehouse.query.filter_by(code='WH-UNI').first()
        if not wh:
            wh = wms_app.Warehouse(code='WH-UNI', name='统一测试仓', status='active', is_default=True)
            wms_app.db.session.add(wh)
        cust = wms_app.Customer.query.filter_by(code='C-UNI').first()
        if not cust:
            cust = wms_app.Customer(code='C-UNI', name='统一测试客户')
            wms_app.db.session.add(cust)
        wms_app.db.session.flush()
        mat = wms_app.Material.query.filter_by(code='M-UNI-01').first()
        if not mat:
            mat = wms_app.Material(code='M-UNI-01', name='统一低压柜', spec='GGD-800', unit_id=unit.id)
            wms_app.db.session.add(mat)
            wms_app.db.session.flush()

        # 1) 销售报价单样本
        from models import SalesQuotation
        quote = SalesQuotation(
            quote_no='QT-UNI-001',
            date=date(2026, 12, 16),
            valid_until=date(2026, 12, 31),
            customer_id=cust.id,
            currency='CNY',
            notes='统一打印测试条款',
            items=[{
                'code': 'M-UNI-01', 'name': '统一低压柜', 'quantity': 2,
                'price': 100.0, 'tax_rate': 0.13, 'amount': 200.0,
            }],
            status='confirmed',
            operator_id=admin.id,
        )
        # 2) 普通入库单与领料出库单样本
        in_ord = wms_app.InOrder(
            order_no='IN-UNI-001', business_type='采购入库',
            warehouse=wh.name, operator_id=admin.id, status='pending',
        )
        out_ord = wms_app.OutOrder(
            order_no='OUT-UNI-001', business_type='领料单',
            warehouse=wh.name, picker='张三', operator_id=admin.id, status='pending',
        )
        wms_app.db.session.add_all([quote, in_ord, out_ord])
        wms_app.db.session.flush()
        wms_app.db.session.add_all([
            wms_app.InOrderItem(in_order_id=in_ord.id, material_id=mat.id, quantity=3, price=10, amount=30),
            wms_app.OutOrderItem(out_order_id=out_ord.id, material_id=mat.id, quantity=2, price=10, amount=20),
        ])

        # 3) 在统一模板中心 ExcelPrintTemplate 为 in_order 和 out_order 各建 1 张自定义默认模板
        tpl_dir = tmp_path / 'uploads' / 'print_templates'
        tpl_dir.mkdir(parents=True, exist_ok=True)
        wb_in = load_workbook(generate_builtin_template('in_order'))
        wb_in.active['A1'] = '中心定制入库单样式'
        in_file = tpl_dir / 'custom_in_center.xlsx'
        wb_in.save(in_file)

        wb_out = load_workbook(generate_builtin_template('out_order'))
        wb_out.active['A1'] = '中心定制领料单样式'
        out_file = tpl_dir / 'custom_out_center.xlsx'
        wb_out.save(out_file)

        tpl_in = wms_app.ExcelPrintTemplate(
            name='中心入库模板A', target_type='document', target_code='in_order',
            template_type='excel', excel_template_path='/static/uploads/print_templates/custom_in_center.xlsx',
            is_default=True,
        )
        tpl_out = wms_app.ExcelPrintTemplate(
            name='中心领料模板B', target_type='document', target_code='out_order',
            template_type='excel', excel_template_path='/static/uploads/print_templates/custom_out_center.xlsx',
            is_default=True,
        )
        wms_app.db.session.add_all([tpl_in, tpl_out])
        wms_app.db.session.commit()

        admin_id, purchaser_id = admin.id, purchaser.id
        quote_id, in_id, out_id = quote.id, in_ord.id, out_ord.id
        tpl_in_id, tpl_out_id = tpl_in.id, tpl_out.id

    client = wms_app.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(admin_id)
        sess['_fresh'] = True

    # A) 通用泛型路由：销售报价单 options / preview / excel
    q_opt = client.get(f'/print/doc/sales_quote/{quote_id}/options')
    assert q_opt.status_code == 200
    assert 'QT-UNI-001' in q_opt.get_data(as_text=True)

    q_prev = client.get(f'/print/doc/sales_quote/{quote_id}/preview')
    assert q_prev.status_code == 200
    q_prev_html = q_prev.get_data(as_text=True)
    assert 'QT-UNI-001' in q_prev_html and '统一低压柜' in q_prev_html and '已确认' in q_prev_html

    q_xlsx = client.get(f'/print/doc/sales_quote/{quote_id}/excel')
    assert q_xlsx.status_code == 200 and 'spreadsheetml' in q_xlsx.content_type
    assert load_workbook(io.BytesIO(q_xlsx.data)).worksheets

    # B) 未知单据编码 404，越权角色（purchase 打印 sales_quote）403
    assert client.get(f'/print/doc/not_exist_doc/{quote_id}/options').status_code == 404
    p_client = wms_app.app.test_client()
    with p_client.session_transaction() as sess:
        sess['_user_id'] = str(purchaser_id)
        sess['_fresh'] = True
    assert p_client.get(f'/print/doc/sales_quote/{quote_id}/options').status_code == 403

    # C) 普通入库单 & 领料出库单立即看到并命中统一模板中心的模板（不再受两张表割裂影响）
    in_opt = client.get(f'/in_order/{in_id}/print_options')
    assert in_opt.status_code == 200
    in_opt_html = in_opt.get_data(as_text=True)
    assert f'value="center:{tpl_in_id}"' in in_opt_html
    assert '中心入库模板A' in in_opt_html

    in_prev = client.get(f'/in_order/{in_id}/print_preview?template_id=center:{tpl_in_id}')
    assert in_prev.status_code == 200
    assert '中心定制入库单样式' in in_prev.get_data(as_text=True)

    out_opt = client.get(f'/out_order/{out_id}/print_options')
    assert out_opt.status_code == 200
    out_opt_html = out_opt.get_data(as_text=True)
    assert f'value="center:{tpl_out_id}"' in out_opt_html
    assert '中心领料模板B' in out_opt_html

    out_prev = client.get(f'/out_order/{out_id}/print_preview?template_id=center:{tpl_out_id}')
    assert out_prev.status_code == 200
    assert '中心定制领料单样式' in out_prev.get_data(as_text=True)


# ==================== 4. 剩余3项打印遗留清零（BUG-2026-12-16-010） ====================

def test_resolve_label_material_stocks():
    """A9 + R2：标签库存严格按仓库流水聚合，多仓隔离不串仓，绝不裸读 Material.stock 总账。"""
    import app as wms_app
    from services.material_label import resolve_label_material_stocks

    assert resolve_label_material_stocks([]) == {}

    with wms_app.app.app_context():
        assert str(wms_app.db.engine.url) == 'sqlite:///:memory:'
        wms_app.db.create_all()
        # 本场景只准备分仓流水。显式选择非库位模式，避免继承前一调拨测试的库位开关。
        wms_app.set_system_setting('location_management_enabled', '0')
        admin = wms_app.User.query.filter_by(role='admin').first()
        if not admin:
            admin = wms_app.User(username='lbl_stk_admin', password_hash='x', role='admin')
            wms_app.db.session.add(admin)
            wms_app.db.session.flush()
        unit = wms_app.Unit.query.filter_by(name='件').first() or wms_app.Unit.query.filter_by(code='U-LBL').first()
        if not unit:
            unit = wms_app.Unit(code='U-LBL', name='件')
            wms_app.db.session.add(unit)
        wh_a = wms_app.Warehouse.query.filter_by(code='WH-LBL-A').first()
        if not wh_a:
            wh_a = wms_app.Warehouse(code='WH-LBL-A', name='标签测试仓A', status='active')
            wms_app.db.session.add(wh_a)
        wh_b = wms_app.Warehouse.query.filter_by(code='WH-LBL-B').first()
        if not wh_b:
            wh_b = wms_app.Warehouse(code='WH-LBL-B', name='标签测试仓B', status='active')
            wms_app.db.session.add(wh_b)
        wms_app.db.session.flush()

        # 故意将 Material.stock 总账设为错误值 999，验证绝不会读出 999
        mat = wms_app.Material.query.filter_by(code='M-LBL-MULTI').first()
        if not mat:
            mat = wms_app.Material(code='M-LBL-MULTI', name='多仓标签物料', spec='S-90', unit_id=unit.id, stock=999)
            wms_app.db.session.add(mat)
            wms_app.db.session.flush()
        else:
            mat.stock = 999
            wms_app.StockTransaction.query.filter_by(material_id=mat.id).delete()
        wms_app.db.session.add_all([
            wms_app.StockTransaction(material_id=mat.id, transaction_type='in', quantity=12,
                                     warehouse_id=wh_a.id, location=wh_a.name, operator_id=admin.id),
            wms_app.StockTransaction(material_id=mat.id, transaction_type='in', quantity=5,
                                     warehouse_id=wh_b.id, location=wh_b.name, operator_id=admin.id),
        ])
        in_ord = wms_app.InOrder(
            order_no='IN-LBL-B1', business_type='采购入库',
            warehouse=wh_b.name, operator_id=admin.id, status='completed',
        )
        wms_app.db.session.add(in_ord)
        wms_app.db.session.flush()
        in_item = wms_app.InOrderItem(in_order_id=in_ord.id, material_id=mat.id, quantity=5, price=0, amount=0)
        wms_app.db.session.add(in_item)
        wms_app.db.session.commit()

        # 1) 显式指定仓 A / 仓 B：严格隔离不串仓
        assert resolve_label_material_stocks([mat], warehouse=wh_a.id)[mat.id] == 12.0
        assert resolve_label_material_stocks([mat], warehouse=wh_b.name)[mat.id] == 5.0
        # 2) 按来源单仓库映射：精准命中仓 B
        assert resolve_label_material_stocks([mat], warehouse_by_material={mat.id: wh_b.name})[mat.id] == 5.0
        # 3) 未指定仓库：全仓流水之和 12 + 5 = 17（绝非脏总账 999）
        assert resolve_label_material_stocks([mat])[mat.id] == 17.0

        admin_id, mat_id, wh_a_id, wh_b_id, in_item_id = admin.id, mat.id, wh_a.id, wh_b.id, in_item.id

    client = wms_app.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(admin_id)
        sess['_fresh'] = True

    r_a = client.get(f'/label/batch_print?ids={mat_id}&warehouse_id={wh_a_id}')
    assert r_a.status_code == 200
    html_a = r_a.get_data(as_text=True)
    assert '"stock": "12"' in html_a and '"stock": "999"' not in html_a

    r_in_lbl = client.get(f'/print_in_order_labels?ids={in_item_id}')
    assert r_in_lbl.status_code == 200
    html_in_lbl = r_in_lbl.get_data(as_text=True)
    assert '"stock": "5"' in html_in_lbl and '"stock": "999"' not in html_in_lbl

    # 老模板管理地址默认 302 跳转至唯一打印模板中心
    for old_path, code in (('/in_order_print_template', 'in_order'), ('/out_order_print_template', 'out_order')):
        resp = client.get(old_path)
        assert resp.status_code == 302
        assert '/print_templates' in resp.headers['Location']
        assert f'target_code={code}' in resp.headers['Location']
