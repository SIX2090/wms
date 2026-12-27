# -*- coding: utf-8 -*-
"""95分达标整改批次5回归：补齐库存调整、调拨/盘点/领料/BOM与发货信息共6类单据的 data-sheet-* 原位翻单标记。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_shared_document_base_templates_declare_all_sheet_markers():
    """D04-15/D12-11：三大公共单据基模板必须完整标注 data-sheet-form/fields/lines 以支持原位翻单。"""
    for rel in (
        'app/templates/adjustment_add.html',
        'app/templates/document_table_form.html',
        'app/templates/sales_shipment_form.html',
    ):
        html = (ROOT / rel).read_text(encoding='utf-8')
        assert 'data-sheet-form' in html, f'{rel} missing data-sheet-form'
        assert 'data-sheet-fields' in html, f'{rel} missing data-sheet-fields'
        assert 'data-sheet-lines' in html, f'{rel} missing data-sheet-lines'
