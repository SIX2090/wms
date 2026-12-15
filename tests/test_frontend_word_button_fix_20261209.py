"""2026-12-09 全站逐页·逐按钮·逐字深度体检修复回归测试（v2026.12.120）。"""

from __future__ import annotations

import os
import re
import sys
from datetime import date
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
TEMPLATES = APP_DIR / 'templates'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _read(rel: str) -> str:
    return (TEMPLATES / rel).read_text(encoding='utf-8')


@pytest.fixture
def isolated_env(monkeypatch):
    monkeypatch.setenv('FLASK_ENV', 'testing')
    monkeypatch.setenv('WMS_NO_DB_TOUCH', '1')
    monkeypatch.setenv('WMS_SECRET_KEY', 'test-secret-word-btn-fix-only')
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///:memory:')
    monkeypatch.setenv('WMS_DATABASE_URI', 'sqlite:///:memory:')

    import app as app_mod

    app_mod.app.config['TESTING'] = True
    app_mod.app.config['WTF_CSRF_ENABLED'] = False
    app_mod.app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'

    with app_mod.app.app_context():
        app_mod.db.drop_all()
        app_mod.db.create_all()

        admin = app_mod.User(
            username='admin_wb',
            password_hash=generate_password_hash('AdminPass#2026'),
            role='admin',
            status='normal',
            must_change_password=False,
        )
        viewer = app_mod.User(
            username='viewer_wb',
            password_hash=generate_password_hash('ViewerPass#2026'),
            role='viewer',
            status='normal',
            must_change_password=False,
        )
        unit = app_mod.Unit(code='PCS', name='个')
        cat = app_mod.MaterialCategory(code='C1', name='标准件')
        sup = app_mod.Supplier(code='S1', name='测试供应商')
        cust = app_mod.Customer(code='CU1', name='测试客户')
        wh = app_mod.Warehouse(code='W1', name='主仓', status='active')
        app_mod.db.session.add_all([admin, viewer, unit, cat, sup, cust, wh])
        app_mod.db.session.flush()

        mat = app_mod.Material(
            code='M-001', name='测试轴承', spec='6204',
            category_id=cat.id, unit_id=unit.id, supplier_id=sup.id,
            price=10.0, stock=50, status='active',
        )
        app_mod.db.session.add(mat)
        app_mod.db.session.flush()

        today = date.today()
        aso = app_mod.AfterSaleOutOrder(
            order_no='SH-TEST-1', date=today, warehouse=wh.name,
            customer=cust.name, customer_id=cust.id, status='pending', operator_id=admin.id,
        )
        pr = app_mod.PurchaseRequest(
            request_no='PR-TEST-1', date=today, applicant='测试员',
            urgency='normal', status='pending', operator_id=admin.id,
        )
        po = app_mod.PurchaseOrder(
            order_no='PO-TEST-1', date=today, supplier_id=sup.id,
            status='pending', operator_id=admin.id,
        )
        so = app_mod.SalesOrder(
            order_no='SO-TEST-1', date=today, customer_id=cust.id,
            status='confirmed', operator_id=admin.id, total_amount=100.0,
        )
        sub = app_mod.SubcontractOrder(
            order_no='WW-TEST-1', date=today, supplier_id=sup.id,
            warehouse=wh.name, status='pending', operator_id=admin.id,
        )
        app_mod.db.session.add_all([aso, pr, po, so, sub])
        app_mod.db.session.flush()
        app_mod.db.session.add(app_mod.SalesOrderItem(
            sales_order_id=so.id, material_id=mat.id, quantity=10, price=10.0, amount=100.0,
        ))
        app_mod.db.session.commit()

        yield app_mod, {
            'aso_id': aso.id, 'pr_id': pr.id, 'po_id': po.id,
            'so_id': so.id, 'sub_id': sub.id,
        }
        app_mod.db.session.remove()
        app_mod.db.drop_all()


def test_edit_and_add_forms_never_render_literal_none(isolated_env):
    """P1: 编辑售后出库/采购申请/采购订单空字段与新增入库/调整单隐藏域均不得输出字面量 None。"""
    app_mod, ids = isolated_env
    client = app_mod.app.test_client()
    client.post('/login', data={'username': 'admin_wb', 'password': 'AdminPass#2026'})

    for url in (
        f'/after_sale_out/{ids["aso_id"]}/edit',
        f'/purchase_request/{ids["pr_id"]}/edit',
        f'/purchase_order/{ids["po_id"]}/edit',
        '/in_order/add',
        '/other_in_order/add',
        '/adjustment/add',
    ):
        resp = client.get(url)
        assert resp.status_code == 200, f'{url} 返回 {resp.status_code}'
        soup = BeautifulSoup(resp.get_data(as_text=True), 'html.parser')
        for inp in soup.find_all('input'):
            assert (inp.get('value') or '').strip() != 'None', f'{url} input name={inp.get("name")} 裸露 None'
        for ta in soup.find_all('textarea'):
            assert ta.get_text().strip() != 'None', f'{url} textarea name={ta.get("name")} 裸露 None'


def test_viewer_cannot_see_write_forms_in_print_center_or_write_modals(isolated_env):
    """P1: 只读角色 viewer 访问打印模板中心与受控单据页不得看到写操作表单或写弹窗。"""
    app_mod, ids = isolated_env
    vclient = app_mod.app.test_client()
    vclient.post('/login', data={'username': 'viewer_wb', 'password': 'ViewerPass#2026'})

    r_pt = vclient.get('/print_templates')
    assert r_pt.status_code == 200
    pt_html = r_pt.get_data(as_text=True)
    # 2026-12-15 口径：所有已登录用户可在线新建/编辑/另存为打印模板，仅设为默认/停用/删除限 admin/warehouse
    assert 'onclick="setDefault(' not in pt_html
    assert 'onclick="toggleActive(' not in pt_html
    assert 'onclick="removeTemplate(' not in pt_html

    for url, forbidden_modal_id in (
        ('/check', 'addModal'),
        ('/requisition', 'orderModal'),
        ('/subcontract', 'addModal'),
        (f'/subcontract/{ids["sub_id"]}', 'issueModal'),
        (f'/subcontract/{ids["sub_id"]}', 'receiveModal'),
    ):
        resp = vclient.get(url)
        assert resp.status_code == 200
        soup = BeautifulSoup(resp.get_data(as_text=True), 'html.parser')
        assert soup.find(id=forbidden_modal_id) is None, f'viewer 在 {url} 仍渲染了写弹窗 #{forbidden_modal_id}'


def test_sales_print_status_chinese_and_no_raw_english(isolated_env):
    """P2: 销售订单打印页状态必须显示中文「已确认」「草稿」，不得裸露英文 confirmed/draft。"""
    app_mod, ids = isolated_env
    assert app_mod._print_status_label('confirmed') == '已确认'
    assert app_mod._print_status_label('draft') == '草稿'
    assert app_mod._print_status_label('reverted') == '已反审'
    assert app_mod._print_status_label('void') == '已作废'

    client = app_mod.app.test_client()
    client.post('/login', data={'username': 'admin_wb', 'password': 'AdminPass#2026'})
    resp = client.get(f'/sales/{ids["so_id"]}/print')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert '已确认' in body
    assert '>confirmed<' not in body


def test_wording_cleanup_and_button_accessibility_static_contracts():
    """P2: 系统状态时间/布尔中文化、审计中文 placeholder、AI 页去内部类名/需求号、纯图标按钮 title 与 form 按钮 type。"""
    sys_status = _read('system_status.html')
    assert "replace('T', ' ')" in sys_status
    assert "'已开启' if runtime.safe_config.session_cookie_secure" in sys_status

    audit_html = _read('operation_audit.html')
    assert 'placeholder="material/order"' not in audit_html
    assert '入库单/物料/用户' in audit_html

    assert 'AIFieldFeedback' not in _read('ai_business_quality.html')
    assert 'AIDraftIdempotency' not in _read('ai_business_quality.html')
    assert 'AI-FEEDBACK-LOOP-001' not in _read('ai_feedback_review.html')

    assert '{{ status }}' not in _read('document_table_form.html')
    assert '{{ order.urgency }}' not in _read('purchase_request.html')
    assert '{{ order.urgency }}' not in _read('purchase_request_detail.html')

    # 10 处纯图标按钮均已补齐 title 与 aria-label
    for fname, marker in (
        ('supplier.html', 'aria-label="删除供应商"'),
        ('unit.html', 'aria-label="删除单位"'),
        ('user.html', 'aria-label="删除用户"'),
        ('subcontract_detail.html', 'id="openSearchBtn" title="搜索物料" aria-label="搜索物料"'),
        ('subcontract_detail.html', 'id="openReceiveSearchBtn" title="搜索物料" aria-label="搜索物料"'),
        ('in_order_detail.html', 'class="anomaly-modal-close" title="关闭" aria-label="关闭"'),
        ('out_order_detail.html', 'class="anomaly-modal-close" title="关闭" aria-label="关闭"'),
        ('document_ocr.html', 'title="关闭结果" aria-label="关闭结果"'),
        ('ai_supplier_evaluation.html', 'title="关闭" aria-label="关闭"'),
        ('report_dashboard.html', 'title="关闭" aria-label="关闭"'),
    ):
        assert marker in _read(fname), f'{fname} 缺少无障碍按钮提示: {marker}'

    # form 内按钮显式 type & 边框下拉语义化 button
    ptc = _read('print_template_center.html')
    assert '<button type="submit" class="btn btn-success w-100">新建并在线设计</button>' in ptc
    assert '<button type="submit" class="btn btn-primary w-100">上传</button>' in ptc
    assert '<button type="submit" class="btn btn-primary">查询</button>' in _read('sales_trend_report.html')
    assert '<button type="submit" class="btn btn-outline-primary text-nowrap">查询</button>' in _read('mobile_material_detail.html')

    pte = _read('print_template_editor.html')
    assert 'href="javascript:void(0)" data-border=' not in pte
    assert '<button type="button" class="dropdown-item" data-border="bottom">' in pte
