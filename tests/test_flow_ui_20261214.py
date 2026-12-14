"""Cross-page contracts in addition to the per-controller runtime tests."""
from pathlib import Path
import re
import pytest

APP = Path(__file__).resolve().parents[1] / 'app'


def read(name):
    return (APP / name).read_text(encoding='utf-8-sig')


@pytest.mark.parametrize('file', ['static/js/pages/' + x + '-list.js' for x in ('material','out-order','in-order')]
                         + ['templates/purchase_order.html'])
def test_single_sort_listener(file):
    assert "querySelectorAll('.sortable-header')" not in read(file)
    assert 'setupSortableHeaders();' in read('static/js/app.js')
    if 'out-order' in file:
        assert 'enableColumnReorder: false' in read(file)


def test_receipt_output_selection_has_write_guard():
    assert 'data-output-only' in read('templates/in_order.html')
    js = read('static/js/pages/in-order-list.js')
    assert 'data-output-only' in js and '/in_order/batch_export' in js and '/in_order/batch_print' in js


def test_tab_recovery_scoped_to_operator():
    js = read('static/js/app.js')
    assert 'data-tab-owner' in read('templates/base.html') and 'restored.owner' in js
    assert "type === 'reload'" in js and "pathname !== '/contract/progress'" in js
    assert "window.top.location.href = '/login'" in read('templates/base.html')


def test_opening_columns_follow_rendered_table():
    html = read('templates/opening_stock.html')
    headings = html.split('id="openingGrid"',1)[1].split('</thead>',1)[0]
    columns = len(re.findall(r'<th\s', headings))
    assert f'GRID_COLSPAN = LOCATION_ENABLED ? {columns} : {columns - 1}' in html
    js = read('static/js/pages/opening-stock.js')
    assert "gridBody.querySelectorAll('tr[data-index]')" in js and '#gridBody tr' not in js


def test_wide_mobile_scrolling():
    css = read('static/css/mobile-app.css').replace(' ', '')
    assert 'body.mobile-app-page{height:auto;overflow-y:auto;' in css


def test_document_picker_and_mobile_live_input():
    picker = read('static/js/document-material-picker.js')
    assert 'Object.assign' in picker and 'Object.assign' in read('static/js/material-picker-keyboard.js')
    assert 'updateScanLine(' in read('static/js/mobile-requisition.js')
    assert '/work_order/add' in read('static/js/api.js')


def test_mrp_and_return_actions():
    assert 'wmsConfirm(' not in read('templates/mrp_workbench.html')
    body = read('templates/document_table_form.html').split('function createRequisitionReturnDraft(',1)[1].split('\n}',1)[0]
    assert 'order_id' in body and 'orderId' in body
