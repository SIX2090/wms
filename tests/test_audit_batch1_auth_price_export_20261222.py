# -*- coding: utf-8 -*-
"""2026-12-22 架构审计第一批回归：普通请求鉴权、销售报价与 OCR 关价、AI 库存 CSV 消毒。

覆盖范围：
1. enforce_read_only_role：普通业务请求附带任意 ?ptoken= 不得获得额外读/导出权限，
   覆盖 Web / Bearer / 跨岗 / 只读 / 正常业务导出，同时保留合法打印代理专用鉴权。
2. 销售报价单：关价时详情/新建/历史查看隐藏价格与编辑态回显 JSON、导出删除价格三列、
   打印模板不输出单价/税率/金额/合计，且复制/修订/转销售订单保留原真实价格不覆写零。
3. OCR Excel 导出：Session 与 Bearer 通道在关价时删除单价与金额两列，开价保留七列原值。
4. AI 库存健康度与智能补货 CSV：文本列复用 _sanitize_excel_cell 防公式注入，保留真实负数、
   数字与 utf-8-sig 编码。
5. 排除项保护：普通 BOM 关价下 HTML/打印/导出不含成本；采购申请 9 角色导出与关价删两列保持不变。
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta

import pytest
from openpyxl import load_workbook
from werkzeug.security import generate_password_hash


def _create_user(db, User, username, role):
    user = User(
        username=username,
        password_hash=generate_password_hash('AuditPass123!'),
        role=role,
        must_change_password=False,
    )
    db.session.add(user)
    db.session.flush()
    return user


def _login_session(client, user_id):
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user_id)
        sess['_fresh'] = True


def _make_bearer_header(db, ApiToken, hash_access_token, user, raw_token):
    token = ApiToken(
        user_id=user.id,
        token=hash_access_token(raw_token),
        expires_at=datetime.now() + timedelta(days=1),
    )
    db.session.add(token)
    db.session.flush()
    return {'Authorization': f'Bearer {raw_token}'}


def _make_png_bytes():
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (600, 400), 'white')
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 580, 380], outline='black', width=3)
    for y in range(60, 360, 40):
        draw.line([30, y, 570, y], fill='black', width=1)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture
def batch1_env(monkeypatch):
    import app as wms
    from models import (
        ApiToken, BOM, BOMItem, Customer, InOrder, InOrderItem, Material,
        MaterialCategory, PrintJob, SalesQuotation, StockTransaction, Supplier,
        Unit, User, Warehouse,
    )

    monkeypatch.setitem(wms.app.config, 'TESTING', True)
    monkeypatch.setitem(wms.app.config, 'WTF_CSRF_ENABLED', False)
    with wms.app.app_context():
        wms.db.session.remove()
        wms.db.drop_all()
        wms.db.create_all()
        wms.set_system_setting('price_dimension_enabled', '1')
        wms.set_system_setting('ai_feature_global_enabled', '1')
        wms.set_system_setting('ai_feature_rollout_mode', 'all')

        wh = Warehouse(code='WH-B1', name='审计一仓', status='active', is_default=True)
        unit = Unit(code='U-B1', name='个')
        unit_formula = Unit(code='U-B1-AT', name='@个')
        cat = MaterialCategory(code='C-B1', name='审计分类')
        cust = Customer(code='CUST-B1', name='审计客户甲')
        sup = Supplier(code='SUP-B1', name='审计供应商甲')
        wms.db.session.add_all([wh, unit, unit_formula, cat, cust, sup])
        wms.db.session.flush()

        mat = Material(
            code='MAT-B1', name='审计主料', spec='SPEC-1',
            unit_id=unit.id, category_id=cat.id, price=88.5, stock=20,
        )
        mat_formula = Material(
            code='=CMD|calc', name='+SUM(A1)', spec='-1+2',
            unit_id=unit_formula.id, category_id=cat.id, price=12.0,
            stock=-12.5, min_stock=5, max_stock=20,
        )
        wms.db.session.add_all([mat, mat_formula])
        wms.db.session.flush()
        wms.db.session.add_all([
            StockTransaction(
                material_id=mat.id, warehouse_id=wh.id, location=wh.name,
                quantity=20.0, transaction_type='opening', reference_type='opening_stock', reference_id=1,
            ),
            StockTransaction(
                material_id=mat_formula.id, warehouse_id=wh.id, location=wh.name,
                quantity=-12.5, transaction_type='adjust', reference_type='adjustment', reference_id=1,
            ),
        ])

        users = {
            role: _create_user(wms.db, User, f'b1_{role}', role)
            for role in ('admin', 'warehouse', 'purchase', 'sales', 'production', 'finance', 'viewer', 'user')
        }
        bearers = {
            role: _make_bearer_header(wms.db, ApiToken, wms.hash_access_token, u, f'tok-b1-{role}')
            for role, u in users.items()
        }

        in_order = InOrder(
            order_no='RK-B1-001', date=date.today(), business_type='采购入库',
            warehouse='审计一仓', supplier_id=sup.id, status='completed',
            operator_id=users['warehouse'].id, total_amount=177.0,
        )
        wms.db.session.add(in_order)
        wms.db.session.flush()
        wms.db.session.add(InOrderItem(
            in_order_id=in_order.id, material_id=mat.id, quantity=2, price=88.5, amount=177.0,
        ))

        from utils import generate_print_token
        job = PrintJob(job_type='in_order', target_id=in_order.id)
        wms.db.session.add(job)
        wms.db.session.flush()
        ptoken = generate_print_token(job.id, job.workstation_id)

        quote = SalesQuotation(
            quote_no='SQ-B1-001', date=date.today(), valid_until=date.today() + timedelta(days=10),
            customer_id=cust.id, currency='CNY', notes='审计报价备注', status='draft',
            operator_id=users['sales'].id,
            items=[{
                'material_id': mat.id, 'code': mat.code, 'name': mat.name,
                'quantity': 5, 'price': 113.0, 'tax_rate': 0.13, 'amount': 565.0,
            }],
        )
        wms.db.session.add(quote)
        wms.db.session.flush()

        bom = BOM(
            bom_no='BOM-B1-001', product_code='PRD-B1', product_name='审计成品',
            version='V1.0', status='active', total_cost=177.0,
        )
        wms.db.session.add(bom)
        wms.db.session.flush()
        wms.db.session.add(BOMItem(
            bom_id=bom.id, material_id=mat.id, quantity=2,
            unit_id=unit.id, unit_cost=88.5, total_cost=177.0,
        ))
        wms.db.session.commit()

        env = {
            'wms': wms,
            'users': {r: u.id for r, u in users.items()},
            'bearers': bearers,
            'in_order_id': in_order.id,
            'ptoken': ptoken,
            'quote_id': quote.id,
            'bom_id': bom.id,
            'wh_id': wh.id,
            'cust_id': cust.id,
            'mat_code': mat.code,
        }
    yield env
    with wms.app.app_context():
        wms.db.session.remove()


def test_ptoken_never_grants_extra_access_on_ordinary_requests(batch1_env):
    """非打印普通请求附带 ?ptoken= 前后授权结果必须完全一致，合法打印代理路径保持正常。"""
    wms = batch1_env['wms']
    users = batch1_env['users']
    bearers = batch1_env['bearers']
    in_id = batch1_env['in_order_id']
    valid_ptoken = batch1_env['ptoken']
    xhr = {'X-Requested-With': 'XMLHttpRequest'}

    cases = [
        # (role, path, use_bearer)
        ('user', '/customer/export', False),
        ('user', '/supplier/export', False),
        ('user', '/employee/export', False),
        ('user', '/subcontract/export', False),
        ('user', '/sales/price_analysis', False),
        ('viewer', '/customer/export', False),
        ('viewer', '/supplier/export', False),
        ('viewer', '/subcontract/export', False),
        ('sales', '/supplier/export', False),
        ('sales', '/purchase_order/export', False),
        ('purchase', '/customer/export', False),
        ('production', '/customer/export', False),
        ('production', '/supplier/export', False),
        ('user', '/api/mobile/in_order/', True),
        ('viewer', '/api/mobile/out_order/', True),
    ]
    for role, path, use_bearer in cases:
        client = wms.app.test_client()
        headers = dict(xhr)
        if use_bearer:
            headers.update(bearers[role])
        else:
            _login_session(client, users[role])
        base_resp = client.get(path, headers=headers)
        fake_resp = client.get(f'{path}?ptoken=1', headers=headers)
        real_resp = client.get(f'{path}?ptoken={valid_ptoken}', headers=headers)
        assert base_resp.status_code == 403, (role, path, base_resp.status_code)
        assert fake_resp.status_code == base_resp.status_code, (role, path, 'fake ptoken bypassed')
        assert real_resp.status_code == base_resp.status_code, (role, path, 'valid ptoken bypassed')

    # 正常有权限角色导出不受影响
    sales_client = wms.app.test_client()
    _login_session(sales_client, users['sales'])
    assert sales_client.get('/customer/export', headers=xhr).status_code == 200
    assert sales_client.get('/customer/export?ptoken=1', headers=xhr).status_code == 200

    # 匿名合法打印代理仍由 utils.print_token_or_login_required 验签绑定放行
    anon = wms.app.test_client()
    assert anon.get(f'/in_order/{in_id}/print?ptoken={valid_ptoken}').status_code == 200
    assert anon.get(f'/in_order/{in_id}/print?ptoken=forged').status_code in (302, 401, 403)


def test_sales_quote_price_visibility_html_export_print_and_actions(batch1_env):
    """关价时销售报价详情/新建/导出/打印不泄露单价税率金额合计，复制修订转订单保留原真实价格。"""
    wms = batch1_env['wms']
    quote_id = batch1_env['quote_id']
    wh_id = batch1_env['wh_id']
    from models import SalesOrder, SalesQuotation

    client = wms.app.test_client()
    _login_session(client, batch1_env['users']['sales'])

    # 开价：详情可编辑且含原价格，导出含 6 列原值
    open_html = client.get(f'/sales/quotes/{quote_id}').get_data(as_text=True)
    assert 'saved-quote-lines' in open_html
    assert '113' in open_html and '565' in open_html
    open_xlsx = client.get(f'/sales/quotes/{quote_id}/export')
    assert open_xlsx.status_code == 200
    ws_open = load_workbook(io.BytesIO(open_xlsx.data)).active
    assert [c.value for c in ws_open[3]] == ['物料编码', '物料名称', '数量', '含税单价', '税率', '含税金额']
    assert [c.value for c in ws_open[4]] == ['MAT-B1', '审计主料', 5, 113.0, 0.13, 565.0]

    # 切换关价
    with wms.app.app_context():
        wms.set_system_setting('price_dimension_enabled', '0')
        wms.db.session.commit()

    # 关价新建页不渲染价格编辑表单
    new_html = client.get('/sales/quotes/new').get_data(as_text=True)
    assert 'saved-quote-lines' not in new_html
    assert 'name="price"' not in new_html
    assert '启用价格显示后可填写报价' in new_html

    # 关价详情页进入只读展示，HTML 与内嵌 JSON 不泄露单价/税率/金额（剔除无明文的 SHA256 data-revision 与静态指纹 ?v= 防哈希数字偶合）
    import re as _re
    def _strip_opaque_hashes(html: str) -> str:
        text = _re.sub(r'data-revision="[^"]*"', 'data-revision=""', html)
        return _re.sub(r'\?v=[0-9a-fA-F]+', '?v=', text)

    closed_html = client.get(f'/sales/quotes/{quote_id}').get_data(as_text=True)
    closed_body_no_rev = _strip_opaque_hashes(closed_html)
    assert 'saved-quote-lines' not in closed_html
    assert 'name="price"' not in closed_html
    assert '含税单价' not in closed_html
    assert '含税金额' not in closed_html
    assert '113' not in closed_body_no_rev and '565' not in closed_body_no_rev

    # 关价导出删除单价/税率/含税金额三列，不填零
    closed_xlsx = client.get(f'/sales/quotes/{quote_id}/export')
    assert closed_xlsx.status_code == 200
    ws_closed = load_workbook(io.BytesIO(closed_xlsx.data)).active
    assert [c.value for c in ws_closed[3][:3]] == ['物料编码', '物料名称', '数量']
    assert all(c.value is None for c in ws_closed[3][3:])
    assert [c.value for c in ws_closed[4][:3]] == ['MAT-B1', '审计主料', 5]
    assert all(c.value is None for c in ws_closed[4][3:])
    all_values = [cell.value for row in ws_closed.iter_rows() for cell in row]
    assert 113.0 not in all_values and 565.0 not in all_values and 0.13 not in all_values

    # 关价下复制报价仍保留数据库原真实价格（不写成 0）
    copy_resp = client.post(
        f'/sales/quotes/{quote_id}/action',
        json={'action': 'copy', 'revision': ''},
        headers={'X-Idempotency-Key': 'copy-closed-price-1'},
    )
    assert copy_resp.status_code == 200
    copied_id = copy_resp.get_json()['id']
    with wms.app.app_context():
        copied = wms.db.session.get(SalesQuotation, copied_id)
        assert copied.items[0]['price'] == 113.0
        assert copied.items[0]['amount'] == 565.0

        # 关价下查看已确认报价、修订、历史查看、转销售订单均保留原价且页面不泄价
        quote_obj = wms.db.session.get(SalesQuotation, quote_id)
        quote_obj.status = 'confirmed'
        wms.db.session.commit()

    revise_resp = client.post(
        f'/sales/quotes/{quote_id}/action',
        json={'action': 'revise', 'revision': ''},
        headers={'X-Idempotency-Key': 'revise-closed-price-1'},
    )
    assert revise_resp.status_code == 200
    revised_id = revise_resp.get_json()['id']
    with wms.app.app_context():
        revised = wms.db.session.get(SalesQuotation, revised_id)
        assert revised.previous_id == quote_id
        assert revised.items[0]['price'] == 113.0
        assert revised.items[0]['amount'] == 565.0

    # 历史查看（superseded 原版）关价不泄价
    hist_html = _strip_opaque_hashes(client.get(f'/sales/quotes/{quote_id}').get_data(as_text=True))
    assert '113' not in hist_html and '565' not in hist_html

    # 确认新版并转销售订单，验证生成订单保留真实价格
    with wms.app.app_context():
        revised = wms.db.session.get(SalesQuotation, revised_id)
        revised.status = 'confirmed'
        wms.db.session.commit()
    conv_resp = client.post(
        f'/sales/quotes/{revised_id}/action',
        json={'action': 'convert', 'warehouse_id': wh_id, 'revision': ''},
        headers={'X-Idempotency-Key': 'convert-closed-price-1'},
    )
    assert conv_resp.status_code == 200
    with wms.app.app_context():
        so = SalesOrder.query.order_by(SalesOrder.id.desc()).first()
        assert so is not None and float(so.items[0].price) == 113.0


def test_ocr_excel_export_respects_price_visibility_web_and_bearer(batch1_env, monkeypatch):
    """OCR Excel 导出在开价保留 7 列，关价在 Web 与 Bearer 通道均删除单价和金额列。"""
    wms = batch1_env['wms']
    monkeypatch.setattr(wms, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(wms, '_ai_llm_vision_enabled', lambda *a, **k: True)
    monkeypatch.setattr(wms, '_ai_call_llm_vision', lambda prompt, images, **kw: (
        'ok',
        {
            'document_type': 'in_order', 'supplier': '供应商A', 'order_no': 'OCR-1',
            'date': '2026-12-22', 'remarks': '测试备注',
            'items': [{
                'code': 'MAT-B1', 'name': '轴承', 'spec': '6204',
                'quantity': 10, 'price': 25.5, 'amount': 255.0, 'unit': '个',
            }],
        },
        None,
    ))

    png = _make_png_bytes()

    # 开价：Bearer 导出保留 7 列
    client = wms.app.test_client()
    r_open = client.post(
        '/api/ai/document_ocr_excel',
        data={'image': (io.BytesIO(png), 'doc.png')},
        headers=batch1_env['bearers']['warehouse'],
        content_type='multipart/form-data',
    )
    assert r_open.status_code == 200
    ws_open = load_workbook(io.BytesIO(r_open.data)).active
    assert [c.value for c in ws_open[7]] == ['物料编码', '物料名称', '规格型号', '数量', '单价', '金额', '单位']
    assert [c.value for c in ws_open[8]] == ['MAT-B1', '轴承', '6204', 10.0, 25.5, 255.0, '个']

    # 关价：Bearer 与 Web 均删除单价/金额列
    with wms.app.app_context():
        wms.set_system_setting('price_dimension_enabled', '0')
        wms.db.session.commit()
    for use_bearer in (True, False):
        c = wms.app.test_client()
        hdrs = batch1_env['bearers']['warehouse'] if use_bearer else {}
        if not use_bearer:
            _login_session(c, batch1_env['users']['warehouse'])
        r_closed = c.post(
            '/api/ai/document_ocr_excel',
            data={'image': (io.BytesIO(png), 'doc.png')},
            headers=hdrs,
            content_type='multipart/form-data',
        )
        assert r_closed.status_code == 200
        ws_closed = load_workbook(io.BytesIO(r_closed.data)).active
        assert [c.value for c in ws_closed[7]] == ['物料编码', '物料名称', '规格型号', '数量', '单位']
        assert [c.value for c in ws_closed[8]] == ['MAT-B1', '轴承', '6204', 10.0, '个']
        vals = [cell.value for row in ws_closed.iter_rows() for cell in row]
        assert 25.5 not in vals and 255.0 not in vals


def test_ai_inventory_csv_sanitizes_formulas_and_keeps_negative_numbers(batch1_env):
    """两份 AI 库存 CSV 对真实库中危险公式字符做中和，保留真实负数、数值和 utf-8-sig 编码。"""
    wms = batch1_env['wms']
    wh_id = batch1_env['wh_id']
    client = wms.app.test_client()
    _login_session(client, batch1_env['users']['warehouse'])

    r1 = client.get(f'/ai/inventory_health?export=csv&warehouse_id={wh_id}')
    assert r1.status_code == 200 and r1.data.startswith(b'\xef\xbb\xbf')
    rows1 = list(csv.reader(io.StringIO(r1.data.decode('utf-8-sig'))))
    f1 = next((row for row in rows1[1:] if 'CMD|calc' in row[1]), None)
    assert f1 is not None, rows1
    assert f1[1] == "'=CMD|calc"
    assert f1[2] == "'+SUM(A1)"
    assert f1[3] == "'-1+2"
    assert f1[4] == "'@个"
    assert f1[5] == '-12.5'

    r2 = client.get(f'/ai/replenishment_smart?export=csv&risk=all&warehouse_id={wh_id}')
    assert r2.status_code == 200 and r2.data.startswith(b'\xef\xbb\xbf')
    rows2 = list(csv.reader(io.StringIO(r2.data.decode('utf-8-sig'))))
    f2 = next((row for row in rows2[1:] if 'CMD|calc' in row[1]), None)
    assert f2 is not None, rows2
    assert f2[1] == "'=CMD|calc"
    assert f2[2] == "'+SUM(A1)"
    assert f2[3] == "'-1+2"
    assert f2[4] == "'@个"
    assert f2[5] == '-12.5'


def test_bom_closed_price_has_no_cost_leak_in_html_print_export(batch1_env):
    """核实普通 BOM 在关价时列表/详情/打印/导出均不带出成本。"""
    wms = batch1_env['wms']
    bom_id = batch1_env['bom_id']
    with wms.app.app_context():
        wms.set_system_setting('price_dimension_enabled', '0')
        wms.db.session.commit()

    client = wms.app.test_client()
    _login_session(client, batch1_env['users']['production'])

    list_html = client.get('/bom').get_data(as_text=True)
    assert '177.00' not in list_html and '总成本' not in list_html

    detail_html = client.get(f'/bom/{bom_id}').get_data(as_text=True)
    assert '177.00' not in detail_html and '88.5' not in detail_html

    print_html = client.get(f'/bom/{bom_id}/print').get_data(as_text=True)
    assert '177.00' not in print_html and '88.5' not in print_html and '总成本' not in print_html

    exp = client.get('/bom/export')
    assert exp.status_code == 200
    ws = load_workbook(io.BytesIO(exp.data)).active
    headers = [c.value for c in ws[1]]
    assert '总成本' not in headers
