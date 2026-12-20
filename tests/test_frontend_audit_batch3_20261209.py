# -*- coding: utf-8 -*-
"""全站前端全景体检 批 3 修复回归测试（2026-12-09）。"""
from __future__ import annotations

from pathlib import Path
import re
from types import SimpleNamespace

from bs4 import BeautifulSoup
from jinja2 import Template

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'


def _read(rel: str) -> str:
    return (APP_DIR / rel).read_text(encoding='utf-8')


def test_mobile_web_fixes():
    mobile_css = _read('static/css/mobile-app.css')
    assert 'body.mobile-app-page .embedded-content' in mobile_css
    assert ':nth-child(-n+3)' not in mobile_css
    assert '.mobile-scan-tab.mobile-scan-tab-nav-dup' in mobile_css
    assert '.btn-close-sm' in mobile_css

    pick_js = _read('static/js/mobile_pick_confirm.js')
    assert 'isExpired' in pick_js
    assert 'visibilitychange' in pick_js

    pick_html = _read('templates/mobile_pick_confirm.html')
    assert 'user-scalable=no' not in pick_html
    assert 'static_asset_version' in pick_html

    scan_html = _read('templates/mobile_scan.html')
    assert '<select id="warehouseInput"' in scan_html
    assert 'navigator.mediaDevices' in scan_html
    assert "window.addEventListener('offline'" in scan_html
    assert '(pointer: coarse)' in scan_html

    mat_detail = _read('templates/mobile_material_detail.html')
    assert 'dl class="row mb-0" style="overflow-wrap:anywhere"' in mat_detail


def test_tables_responsive_and_mobile_cards_fixed():
    for tpl in (
        'templates/warehouse.html',
        'templates/department.html',
        'templates/employee.html',
        'templates/supplier.html',
        'templates/customer.html',
        'templates/user.html',
        'templates/print_routing.html',
        'templates/ai_feedback_review.html',
        'templates/ai_processing_drafts.html',
        'templates/operation_audit_stock_detail.html',
    ):
        assert 'table-responsive' in _read(tpl), tpl

    assert '暂无仓库记录' in _read('templates/warehouse.html')
    assert '暂无部门记录' in _read('templates/department.html')
    assert '暂无委外加工进度记录' in _read('templates/subcontract_progress.html')

    so = _read('templates/sales_order.html')
    start = so.rindex('<table ', 0, so.index('id="salesOrderTable"'))
    table = Template(so[start:so.index('</table>', start) + len('</table>')])
    for enabled, expected in ((True, 18), (False, 13)):
        html = table.render(price_dimension_enabled=enabled, pagination=SimpleNamespace(items=[]))
        grid = BeautifulSoup(html, 'html.parser')
        headers = grid.select('#salesOrderTable thead th')
        assert len(headers) == expected
        assert int(grid.select_one('#salesOrderTable tbody td[colspan]')['colspan']) == len(headers)
    assert 'name="search"' in so
    assert 'customer_id={{ filters.customer_id or' in so

    assert 'colspan="10"' in _read('templates/requisition_print.html')
    assert 'deadline_end' in _read('templates/subcontract.html')
    assert 'pagination.per_page' in _read('templates/requisition.html')
    assert 'pagination.per_page' in _read('templates/subcontract.html')
    assert 'pagination.per_page' in _read('templates/subcontract_issue.html')
    assert 'pagination.per_page' in _read('templates/subcontract_receive.html')

    app_js = _read('static/js/app.js')
    assert "label || '字段'" not in app_js
    assert 'syncCheckCallbacks' in app_js

    custom_css = _read('static/css/custom.css')
    assert '.wms-mobile-list-source-hidden {\n        display: none;\n    }' in custom_css or '.wms-mobile-list-source-hidden {\r\n        display: none;\r\n    }' in custom_css


def test_standalone_print_icon_assets():
    css = 'cdn/bootstrap-icons-1.10.0.css'
    for tpl in ('templates/print_batch_labels.html', 'templates/print_in.html', 'templates/print_out.html'):
        assert f"url_for('static', filename='{css}')" in _read(tpl), tpl
    stylesheet = _read('static/' + css)
    for suffix in ('woff2', 'woff'):
        font = f'fonts/bootstrap-icons.{suffix}'
        assert f'./{font}?' in stylesheet
        assert (APP_DIR / 'static/cdn' / font).stat().st_size > 0


def test_bootstrap_icon_names():
    """Check literal icon names against the bundled library, excluding dynamic suffixes."""
    css = _read('static/cdn/bootstrap-icons-1.10.0.css')
    supported = set(re.findall(r'\.(bi-[a-z0-9-]+)::before', css))
    missing = {}
    for folder, pattern in (('templates', '*.html'), ('static/js', '*.js')):
        for path in (APP_DIR / folder).rglob(pattern):
            names = set(re.findall(r'\bbi-[a-z0-9-]+(?<!-)(?![\w-])', path.read_text(encoding='utf-8')))
            if names - supported:
                missing[str(path.relative_to(APP_DIR))] = sorted(names - supported)
    assert not missing


def test_print_admin_and_ai_fixes():
    station = _read('templates/print_station.html')
    assert 'MAX_LOG_LINES' in station
    assert 'looksLikeErrorPage' in station
    assert 'SESSION_EXPIRED' in station

    assert 'commitFormula' in _read('static/js/pages/print-template-editor.js')
    assert 'align-items: safe center' in _read('templates/print_template_editor.html')
    assert 'qrLoopbackWarning' in _read('templates/print_batch_labels.html')
    assert 'previewZoomIn' in _read('templates/document_excel_preview.html')

    chg = _read('templates/change_password.html')
    assert 'must_change_password' in chg
    assert '两次输入的新密码不一致' in chg

    assert 'min-width: 960px' in _read('templates/wechat_share.html')
    assert 'masterEnabledBadge' in _read('templates/wechat_share.html')
    assert 'cancelOcrBtn' in _read('templates/document_ocr.html')
    assert '只读查看员' in _read('templates/user.html')
    assert 'csvCell' in _read('templates/ai_supplier_evaluation.html')
    assert 'csvCell' in _read('templates/ai_demand_forecast.html')
    assert '_localDate' in _read('templates/ai_acceptance.html')
