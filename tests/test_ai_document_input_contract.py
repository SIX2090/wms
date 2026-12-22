"""AI-C07 文本、表格和视觉提取的输入输出契约。"""
from copy import deepcopy

import pytest

import app as wms


def test_normalization_preserves_source_quantity_and_metadata():
    raw = {'document_type': 'sales_out', 'items': [
        {'物料编码': 'A001', '品名': '垫片', '数量': '1.235', '单位': '个', '批号': 'P1',
         'confidence': '93%', 'rawText': 'A001 垫片 1.235 个'},
        {'barcode': 'B02', 'quantity': -2, 'box_count': 3, 'pcs_per_box': 4},
        {'spec': 'M8', 'quantity': 0, 'box_count': 3, 'pcs_per_box': 4},
        {}, None,
    ]}
    before = deepcopy(raw)
    doc = wms._ai_normalize_document_extraction(raw, '客户：合成甲')
    assert raw == before
    assert (doc['document_type'], doc['customer']) == ('sales_out_order', '合成甲')
    assert [row['quantity'] for row in doc['items']] == [1.24, -2, 12]
    first, second, third = doc['items']
    assert first['code'] == 'A001' and first['raw_quantity'] == '1.235'
    assert first['confidence'] == 0.93 and first['batch_no'] == 'P1'
    assert second['code'] == 'B02' and third['name'] == 'M8'


@pytest.mark.parametrize('raw', [None, {}, {'document_type': 'in_order', 'items': 'bad'},
                                 {'document_type': 'unknown', 'items': [{'code': 'A'}]}])
def test_unusable_input_is_not_a_document(raw):
    assert wms._ai_normalize_document_extraction(raw) is None


def test_vision_text_order_and_deduplication():
    raw = {'source_text': 'ABC', 'ocr_text': 'abc', 'remarks': '备注',
           'items': [None, {'物料名称': '螺母', '规格': 'M8', 'qty': '3', 'unit': '件'}]}
    assert wms._ai_collect_vision_ocr_text(raw, '说明') == '说明\nABC\n备注\n螺母 M8 3 件'


@pytest.mark.parametrize('separator', ['\t', '|', ',', '  '])
def test_pasted_table_keeps_raw_quantity_and_asks_for_type(separator):
    text = '\n'.join(separator.join(row) for row in [
        ['物料编码', '物料名称', '数量', '单位'],
        ['M01', '垫圈', '-3', '件'], ['M02', '垫片', '1.235', '个'],
    ])
    doc = wms._ai_extract_document_table_from_text(text)
    assert doc['needs_doc_type'] is True
    assert [(row['code'], row['unit'], row['raw_quantity']) for row in doc['items']] == [
        ('M02', '个', '1.235')]


def test_transfer_table_preserves_warehouse_direction():
    text = '调拨\n调出仓库：东仓\n调入仓库：西仓\n编码,名称,数量\nA001,垫片,2'
    doc = wms._ai_extract_document_table_from_text(text)
    assert doc['document_type'] == 'transfer'
    assert (doc['from_location'], doc['to_location']) == ('东仓', '西仓')
    assert doc['items'][0]['quantity'] == 2


def test_job_fields_and_vision_warnings_use_their_own_thresholds():
    items = [{'code': name, 'confidence': confidence} for name, confidence in [
        ('unset', 0), ('low', 0.74), ('boundary', 0.75), ('high', 0.80),
    ]]
    rows = [{'item': item} for item in items]
    assert wms._ai_low_confidence_field_names(rows[2:]) == ['material_id', 'quantity']
    assert wms._ai_low_confidence_field_names([rows[0], rows[3]]) == []
    assert wms._ai_vision_low_confidence_items(items) == [{'label': 'low', 'confidence': 0.74}]
    assert wms._ai_document_generated_type('sales_out_order') == 'out_order'
    assert wms._ai_document_generated_type('check') == 'check'
    assert wms._ai_document_summary_text({'items': items}) == 'unset\nlow\nboundary\nhigh'
    assert wms._ai_document_summary_text({'source_text': '甲' * 550}) == '甲' * 500
