# -*- coding: utf-8 -*-
"""AI 视觉提取与物料别名纯解析服务（app/ai/documents/vision_parsing.py）单元测试。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from ai.documents.vision_parsing import (  # noqa: E402
    _ai_extract_json_object,
    _ai_material_alias_key,
    _ai_vision_extracted_fallback_reply,
    _ai_vision_parse_extracted,
)


def test_ai_extract_json_object_variants():
    assert _ai_extract_json_object('') is None
    assert _ai_extract_json_object('   ') is None
    assert _ai_extract_json_object('not json at all') is None
    assert _ai_extract_json_object('{broken: json}') is None

    assert _ai_extract_json_object('{"intent": "stock_query"}') == {'intent': 'stock_query'}
    assert _ai_extract_json_object('```json\n{"document_type": "in_order"}\n```') == {
        'document_type': 'in_order'
    }
    assert _ai_extract_json_object('识别说明如下：{"order_no": "DN-01", "items": []} 请核对') == {
        'order_no': 'DN-01',
        'items': [],
    }


def test_ai_vision_parse_extracted_and_fallback_reply():
    assert _ai_vision_parse_extracted('') == ('', None)
    assert _ai_vision_parse_extracted('纯文字说明') == ('纯文字说明', None)

    clean, data = _ai_vision_parse_extracted(
        '这是送货单识别结果\n```json\n{"document_type": "in_order", "order_no": "SH-100", "items": [{"code": "M1", "name": "轴承", "spec": "6204", "quantity": 10, "unit": "套"}]}\n```'
    )
    assert clean == '这是送货单识别结果'
    assert data['order_no'] == 'SH-100'

    # 非字典 JSON 代码块不作为 extracted dict 返回
    raw_arr = '数组代码块\n```json\n[1, 2, 3]\n```'
    assert _ai_vision_parse_extracted(raw_arr) == (raw_arr, None)

    # 兜底回复边界：非字典、空字典、无单号无明细返回空串
    assert _ai_vision_extracted_fallback_reply(None) == ''
    assert _ai_vision_extracted_fallback_reply({}) == ''
    assert _ai_vision_extracted_fallback_reply({'document_type': 'in_order', 'items': []}) == ''

    # 超过 20 条明细截断渲染 + 0 数量不冗余输出
    many_items = [
        {'code': f'C{i:02d}', 'name': f'物料{i}', 'quantity': 0 if i == 0 else i, 'unit': '个'}
        for i in range(23)
    ]
    reply = _ai_vision_extracted_fallback_reply({
        'document_type': 'in_order',
        'order_no': 'PO-2026',
        'supplier': '鑫达五金',
        'items': many_items,
    })
    assert '单据类型：入库单' in reply
    assert 'order_no：PO-2026' in reply
    assert 'supplier：鑫达五金' in reply
    assert '数量 0' not in reply
    assert '编码 C19' in reply and '编码 C20' not in reply
    assert '……共 23 条明细' in reply


def test_ai_material_alias_key_normalization_and_app_reexport():
    assert _ai_material_alias_key(None) == ''
    assert _ai_material_alias_key('  6204-2RS / 轴承_A#1:老张，测试;  ') == '62042rs轴承a1老张测试'
    long_val = 'A' * 150
    assert len(_ai_material_alias_key(long_val)) == 120

    import app as m

    assert m._ai_extract_json_object is _ai_extract_json_object
    assert m._ai_vision_parse_extracted is _ai_vision_parse_extracted
    assert m._ai_vision_extracted_fallback_reply is _ai_vision_extracted_fallback_reply
    assert m._ai_material_alias_key is _ai_material_alias_key
