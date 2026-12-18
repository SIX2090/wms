# -*- coding: utf-8 -*-
"""全站前端全景体检 批 1 修复回归测试（2026-12-09）。"""
from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import re
import sys

from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

os.environ.setdefault('WMS_BOOTSTRAP_PASSWORD', 'admin')
os.environ['DATABASE_URL'] = 'sqlite:///:memory:'
os.environ['WMS_DATABASE_URI'] = 'sqlite:///:memory:'
os.environ.setdefault('WMS_DEBUG', '0')
os.environ.setdefault('WMS_SKIP_AUTO_UPDATE', '1')

import app as app_module  # noqa: E402
from app import PurchaseOrder, Supplier, User, Warehouse, db  # noqa: E402

app_module.app.config['TESTING'] = True
app_module.app.config['WTF_CSRF_ENABLED'] = False


def test_badge_contrast_and_bs5_migration():
    css = (APP_DIR / 'static/css/custom.css').read_text(encoding='utf-8')
    assert '--bs-bg-opacity: 0.14;' in css
    assert '.badge.bg-success.text-white' in css
    assert '.badge.badge-success' in css
    for tpl in ('subcontract.html', 'subcontract_issue.html', 'subcontract_receive.html', 'subcontract_progress.html'):
        src = (APP_DIR / 'templates' / tpl).read_text(encoding='utf-8')
        assert not re.search(r'badge-(secondary|warning|success|danger|info|primary)\b', src), tpl


def test_floating_buttons_fixed_and_select_no_double_arrow():
    ai_js = (APP_DIR / 'static/js/pages/ai-assistant.js').read_text(encoding='utf-8')
    assert "button.style.position = 'relative'" not in ai_js
    custom_css = (APP_DIR / 'static/css/custom.css').read_text(encoding='utf-8')
    assert 'body.mobile-app-page .print-alert-bell' in custom_css
    assert 'body.tplus-page .print-alert-bell' in custom_css
    assert 'appearance: none;' in custom_css


def test_stock_query_all_warehouses_zero_not_overridden_by_default():
    with app_module.app.app_context():
        db.drop_all()
        db.create_all()
        admin = User(username='admin', password_hash=generate_password_hash('admin'), role='admin', status='normal', must_change_password=False)
        w1 = Warehouse(code='WH-1', name='主仓', status='active', is_default=True)
        w2 = Warehouse(code='WH-2', name='副仓', status='active')
        db.session.add_all([admin, w1, w2])
        db.session.commit()
        admin_id = admin.id

    client = app_module.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(admin_id)
        sess['_fresh'] = True

    resp = client.get('/stock_query?warehouse_id=0')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    m = re.search(r'<select name="warehouse_id"[^>]*>(.*?)</select>', html, re.S)
    assert m
    selected_opts = re.findall(r'<option[^>]*\bselected\b[^>]*>', m.group(1))
    assert len(selected_opts) == 1 and 'value="0"' in selected_opts[0]


def test_purchase_order_list_renders_pagination_when_over_20():
    with app_module.app.app_context():
        db.drop_all()
        db.create_all()
        admin = User(username='admin', password_hash=generate_password_hash('admin'), role='admin', status='normal', must_change_password=False)
        sup = Supplier(code='S1', name='测试供应商')
        db.session.add_all([admin, sup])
        db.session.flush()
        for i in range(1, 24):
            db.session.add(PurchaseOrder(
                order_no=f'PO2612{i:04d}', date=date.today(),
                supplier_id=sup.id, status='pending', operator_id=admin.id,
            ))
        db.session.commit()
        admin_id = admin.id

    client = app_module.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(admin_id)
        sess['_fresh'] = True

    resp = client.get('/purchase_order?view=list')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '共 23 条' in html
    assert '采购单分页导航' in html
    assert 'page=2' in html


def test_p1_structural_and_js_fixes():
    sub_detail = (APP_DIR / 'templates/subcontract_detail.html').read_text(encoding='utf-8')
    receive_idx = sub_detail.index('id="receiveModal"')
    log_idx = sub_detail.index('{{ ui.operation_log_card(operation_logs) }}')
    assert receive_idx < log_idx
    assert sub_detail[receive_idx:log_idx].count('</div>') >= 3

    po_add = (APP_DIR / 'templates/purchase_order_add.html').read_text(encoding='utf-8')
    assert 'materialSearchText(m).includes(normalized)' not in po_add

    so_detail = (APP_DIR / 'templates/sales_order_detail.html').read_text(encoding='utf-8')
    assert '{% extends "sales_order_add.html" %}' in so_detail
    so_shared = (APP_DIR / 'templates/sales_order_add.html').read_text(encoding='utf-8')
    assert re.search(r'</tbody>\s*{% block document_totals %}', so_shared)
    assert re.search(r'{% block document_totals %}\s*<tfoot>', so_detail)

    in_tpl = (APP_DIR / 'templates/in_order_print_template.html').read_text(encoding='utf-8')
    assert 'if (uploadArea) uploadArea.style.display' in in_tpl

    rep = (APP_DIR / 'templates/report_view.html').read_text(encoding='utf-8')
    assert "processing: '加工中'" in rep
    assert 'input.selectedIndex >= 0' in rep
    assert "typeof window.WMSMaterialMovement.formatUnitTotal === 'function'" in rep
