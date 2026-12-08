# -*- coding: utf-8 -*-
"""全站前端全景体检 批 2 修复回归测试（2026-12-09）。"""
from __future__ import annotations

import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _read(rel: str) -> str:
    return (APP_DIR / rel).read_text(encoding='utf-8')


def test_session_401_top_redirect_and_xss_guards():
    assert '(window.top || window).location.href = \'/login\'' in _read('templates/base.html')
    assert '(global.top || global).location.href = \'/login\'' in _read('static/js/api.js')

    so_sel = _read('templates/sales_outbound_selection.html')
    assert '&quot;' in so_sel and '&#39;' in so_sel

    ai_js = _read('static/js/pages/ai-assistant.js')
    assert 'Math.max(0, Math.min(100' in ai_js
    assert 'startsWith(\'//\')' in ai_js

    for tpl in (
        'templates/ai_purchase_workbench.html',
        'templates/ai_sales_workbench.html',
        'templates/ai_warehouse_workbench.html',
        'templates/document_ocr.html',
    ):
        src = _read(tpl)
        assert ("startsWith('//')" in src) or ('startsWith("//")' in src) or ('/^\\/\\//' in src), tpl


def test_master_data_forms_and_action_locks():
    app_js = _read('static/js/app.js')
    assert 'withActionLock' in app_js
    assert 'clearDirty' in app_js

    for js_file in (
        'static/js/pages/warehouse.js',
        'static/js/pages/department.js',
        'static/js/pages/employee.js',
        'static/js/pages/material-category.js',
        'static/js/pages/material-unit.js',
    ):
        src = _read(js_file)
        assert 'reportValidity' in src, js_file
        assert 'getOrCreateInstance' in src, js_file
        assert ('withActionLock' in src) or ('WriteBusy' in src), js_file

    contract = _read('templates/contract.html')
    assert 'wms-read-only-actionbar' in contract
    assert 'reportValidity' in contract
    assert 'withActionLock' in contract


def test_price_dimension_switch_and_unknown_material_import_confirm():
    for tpl in (
        'templates/material.html',
        'templates/material_add.html',
        'templates/opening_stock_list.html',
        'templates/opening_stock_read.html',
        'templates/after_sale_out.html',
        'templates/after_sale_out_add.html',
        'templates/after_sale_out_detail.html',
        'templates/mobile_scan.html',
    ):
        assert 'price_dimension_enabled' in _read(tpl), tpl

    for rel in (
        'static/js/pages/out-order-list.js',
        'static/js/pages/after-sale-out-list.js',
        'templates/transfer.html',
        'templates/check.html',
        'templates/adjustment.html',
        'templates/subcontract.html',
        'templates/subcontract_issue.html',
        'templates/subcontract_receive.html',
    ):
        assert 'handleImportUnknownMaterialsConfirm' in _read(rel), rel


def test_document_interaction_and_role_guards():
    so_detail = _read('templates/sales_order_detail.html')
    assert 'can_manage_sales and order.status==\'confirmed\'' in so_detail
    assert '本次出库数量不能超过可新建数量' in so_detail

    approval = _read('templates/approval.html')
    assert 'can_approve' in approval
    assert 'withActionLock' in approval

    in_push = _read('templates/in_order_push.html')
    assert '本次下推数量不能超过可下推数量' in in_push
    assert 'beforeunload' in in_push

    index_html = _read('templates/index.html')
    assert index_html.index('{% if can_view_stock_orders %}') < index_html.index('<h4>待完成入库单</h4>')

    batch_js = _read('static/js/pages/sales-batch-dialog.js')
    assert 'scheduleSave' in batch_js

    mat_add_js = _read('static/js/pages/material-add.js')
    assert 'beforeunload' in mat_add_js
