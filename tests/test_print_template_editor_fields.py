"""Shared editor field metadata and generated Excel values for synthetic templates."""
from datetime import date
from pathlib import Path
import sys
from types import SimpleNamespace

from openpyxl import Workbook, load_workbook
from pydantic import ValidationError
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))

import doc_print_excel
from print_fill import _is_supported_placeholder
from print_preview import build_field_catalog, build_preview_context


def test_build_field_catalog():
    fields = build_field_catalog('document', 'after_sale_out')
    by_token = {entry['value']: entry for entry in fields}
    for token, label in {
        '{order.contact}': '联系人', '{order.phone}': '电话', '{order.warehouse}': '仓库',
        '{order.reason}': '售后原因', '{order.status}': '状态',
        '{order.operator.username}': '制单人', '{item.project_name}': '工程名称',
    }.items():
        assert by_token[token]['label'] == label
    assert '{order.supplier.name}' not in by_token
    assert '{order.picker}' not in by_token
    assert '{order.purpose}' not in by_token
    assert by_token['{item.project_name}']['group'] == '明细'
    assert by_token['{order.contact}']['group'] == '单据'
    assert by_token['{total_quantity}']['group'] == '汇总'

    preview = build_preview_context('document', 'after_sale_out')
    assert preview['order']['status'] == '已完成'
    assert preview['order']['contact'] == '王经理'
    assert preview['order']['operator']['username'] == '张三'
    assert preview['items'][0]['project_name'] == '示例工程项目'
    assert preview['items'][0]['contract_no'] == 'HT20260825001'


@pytest.mark.parametrize(('target_type', 'target_code', 'expected', 'excluded'), [
    ('in_order', '', '{order.supplier.name}', '{order.picker}'),
    ('out_order', '', '{order.picker}', '{order.supplier.name}'),
    ('document', 'purchase_request', '{item.material_name}', '{item.material.code}'),
    ('label', 'material_label', '{img_barcode:item.barcode}', '{order.order_no}'),
    ('report', 'report_inout', '{item.order_no}', '{order.order_no}'),
])
def test_editor_catalog_choices_follow_template_type(target_type, target_code, expected, excluded):
    options = {field['value'] for field in build_field_catalog(target_type, target_code)}
    assert expected in options
    assert excluded not in options
    assert all(_is_supported_placeholder(token[1:-1]) for token in options)


def test_dynamic_report_suggestions_respect_existing_save_whitelist():
    columns = [
        {'title': '物料编码', 'field': 'material_code'},
        {'title': '不可公开', 'field': 'secret_key'},
    ]
    fields = build_field_catalog('report', 'report_inventory', report_columns=columns)
    assert fields[0] == {'label': '物料编码', 'value': '{item.material_code}', 'group': '报表'}
    assert '{item.secret_key}' not in {field['value'] for field in fields}
    preview = build_preview_context('report', 'report_inventory', report_columns=columns)
    assert preview['items'][0] == {'material_code': 'M0001'}


@pytest.mark.parametrize(('raw_status', 'expected'), [('pending', '待完成'), ('completed', '已完成')])
def test_actual_after_sale_workbook_fills_the_advertised_fields(tmp_path, monkeypatch, raw_status, expected):
    source = tmp_path / 'synthetic_template.xlsx'
    book = Workbook()
    book.active.append(['{order.contact}', '{order.phone}', '{order.reason}', '{order.status}',
                        '{order.warehouse}', '{order.operator.username}'])
    book.active.append(['{item.material.code}', '{item.project_name}', '{item.quantity}'])
    book.active.append(['合计', '{total_quantity}', '{total_amount}'])
    book.save(source)
    book.close()
    monkeypatch.setattr(doc_print_excel, 'resolve_excel_template', lambda *args: None)
    monkeypatch.setattr(doc_print_excel, '_template_path_or_builtin', lambda *args: source)
    order = SimpleNamespace(order_no='SH-TEST', date=date(2026, 11, 29), contact='陈经理',
                            phone='13800001234', reason='退换货', status=raw_status,
                            warehouse='合成仓', operator=SimpleNamespace(username='售后经办人'),
                            total_amount=10)
    item = SimpleNamespace(material=SimpleNamespace(code='M001'), project_name='合成工程', quantity=2)
    content, _ = doc_print_excel.render_doc_excel_print('after_sale_out', order, [item], preserve_layout=True)
    rendered = load_workbook(content)
    try:
        page = rendered.active
        assert [cell.value for cell in page[1]] == [
            '陈经理', '13800001234', '退换货', expected, '合成仓', '售后经办人',
        ]
        assert [page.cell(2, column).value for column in range(1, 4)] == ['M001', '合成工程', 2]
        assert order.status == raw_status
    finally:
        rendered.close()


def test_editor_can_send_explicit_null_to_restore_default_dimensions():
    from routes.print_template_editor import PrintTemplateGridRequest

    payload = PrintTemplateGridRequest.model_validate({'sheets': [{
        'name': '售后出库单', 'row_heights': {'1': None, '2': 30}, 'col_widths': {'3': None},
    }]}).sheets[0].to_engine_payload()
    assert payload['row_heights'] == {'1': None, '2': 30}
    assert payload['col_widths'] == {'3': None}
    with pytest.raises(ValidationError):
        PrintTemplateGridRequest.model_validate({'sheets': [{'name': '文本', 'row_heights': {'0': None}}]})
