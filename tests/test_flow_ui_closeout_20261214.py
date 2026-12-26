"""Rendered template and action contracts for manufacturing follow-up."""
from tests.template_config import read_config
from pathlib import Path
from jinja2 import Template
import pytest

TEMPLATES = Path(__file__).resolve().parents[1] / 'app/templates'


def text(page):
    return (TEMPLATES / (page + '.html')).read_text(encoding='utf8')


def test_rule_event_roundtrip_and_unknown_historical_printer():
    source = text('print_routing')
    select = source.split('id="ruleEvent"', 1)[1].split('</select>', 1)[0]
    assert 'value="material_archive"' in select
    cell = next(line for line in source.splitlines() if "'mixed':'混合'" in line)
    assert '旧设备' in Template(cell).render(p=dict(printer_type='旧设备'))


def test_report_tabs_preserve_active_scope_and_clear_ledger():
    source = text('report_view')
    reset = source.split('function resetReportFilters()', 1)[1].split('function restoreReportFilters', 1)[0]
    assert 'ledgerMaterialId' in reset and 'material_code' in reset
    assert source.count('data-purchase-view=') == 5
    assert 'data-purchase-view]' in source


@pytest.mark.parametrize('name', ['sales_order_add', 'sales_order_edit'])
def test_sales_editor_reuses_entry_fields_and_draft_owner(name):
    source = text(name)
    assert 'window.activeDocumentDraft' not in source
    assert 'class="remove ' in source
    if name == 'sales_order_edit':
        assert '{% extends "sales_order_add.html" %}' in source
        assert '{% block document_form %}' not in source
    assert 'name="warehouse_id" data-master-options="warehouse" required' in text('sales_order_add')
    if name == 'sales_order_add':
        copy = source.split('if (blankTarget) {', 1)[1].split('recalc();', 1)[0]
        assert 'line-contract-no' in copy and 'line-project-name' in copy


def test_work_order_modal_preserves_rejected_input():
    source = text('work_order_detail')
    close = source.split('function submitCloseWo()', 1)[1].split('function openChildWoModal()', 1)[0]
    assert close.index('modal.hide()') > close.index("res.status === 'success'")
    assert 'defaultChecked' in source and 'defaultValue' in source


def test_outbound_quantity_cannot_increase_from_rounding():
    html = text('sales_outbound_selection')
    assert 'Math.min' in html and '可发余量' in html
    assert 'fmt(item.remaining_quantity)' not in html


def test_outbound_search_tabs_and_return_location():
    assert 'data-ks="customer" data-ks-put="name"' in text('sales_outbound_list')
    assert 'id="outOrderTypeTabs"' not in text('out_order')
    assert 'name="warehouse_id"' in text('out_order')
    link = text('base').split('href="/out_order?type=purchase_return', 1)[1].split('</a>', 1)[0]
    assert 'warehouse_id=' in link and '采购退货明细表' in link
    assert "{% extends 'in_order_add.html' %}" in text('sales_return_entry')
    assert "{% set prefill = order or {} %}" in text('sales_return_entry')
    assert "prefill.location if prefill and prefill.location else ''" in text('in_order_add')


def test_visible_values_on_import_export_and_report_print():
    report = text('report_view')
    assert 'Number.isFinite' in report.split('function formatValue(', 1)[1].split('\n}', 1)[0]
    assert "field.type === 'hidden'" in report and "field.id.startsWith('detail_') && field.type" not in report
    assert 'importRowErrors(' in text('batch_import')
    excel = (TEMPLATES.parent/'static/js/excel-import-export.js').read_text(encoding='utf8')
    assert 'data-export-value' in excel and 'data-export-value' in text('purchase_request_detail')


def test_after_sale_does_not_silently_drop_partial_lines():
    from tests.frontend_page_source import page_source
    collect = page_source(TEMPLATES / 'after_sale_out_add.html').split('function collectAfterSaleOutRows()', 1)[1].split('return { items:', 1)[0]
    assert '请填写物料编码' in collect


def test_subcontract_materials_past_first_500(bom_case):
    from app import Material, SubcontractOrder, db
    client, ids = bom_case
    order = SubcontractOrder(order_no='MORE500')
    db.session.add(order)
    db.session.add_all(Material(code=f'EXTRA-{i:03}', name=f'子件{i}', unit_id=ids['unit']) for i in range(505))
    db.session.commit()
    page = client.get(f'/subcontract/{order.id}')
    assert page.status_code == 200
    assert 'EXTRA-504' in [m['code'] for m in read_config(page.text, 'subDetailConfigData')['materials']]


def test_after_sale_form_matches_write_access(bom_case):
    from app import User, db
    client, ids = bom_case
    db.session.get(User, ids['user']).role = 'finance'
    db.session.commit()
    # 财务按全局规则可看业务页，不能写。销售没有仓管建稿入口。
    assert client.get('/after_sale_out/add').status_code == 200
    assert client.post('/after_sale_out/add', json={}).status_code == 403
    db.session.get(User, ids['user']).role = 'sales'
    db.session.commit()
    assert client.get('/after_sale_out/add').status_code == 403


@pytest.mark.parametrize('kind', ['issue', 'receive'])
def test_standalone_subcontract_add(kind):
    page = text('subcontract_' + kind)
    assert 'id="addModal"' in page
    toolbar = page.split('wms-entry-toolbar', 1)[1].split('</div>', 1)[0]
    assert 'can_manage_subcontract' in toolbar and 'data-bs-target="#addModal"' in toolbar
