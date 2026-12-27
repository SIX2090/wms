# -*- coding: utf-8 -*-
"""95分达标整改批次4回归：普通工单阻塞直达领料、其他入库粘贴上限统一及全字段重入保焦点。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_work_order_finish_guide_has_direct_issue_button_for_non_project_orders():
    """D05-09：无 bom_contract_id 的普通工单阻塞提示区直接提供下推工单领料按钮。"""
    html = (ROOT / 'app' / 'templates' / 'work_order_detail.html').read_text(encoding='utf-8')
    guide_start = html.index('id="woFinishGuide"')
    guide_end = html.index('</section>', guide_start)
    guide = html[guide_start:guide_end]
    assert 'data-wo-guide-push-issue' in guide
    assert "create_requisition_from_work_order" in guide


def test_other_in_compact_paste_uses_effective_5000_limit():
    """D05-16/17：其他入库紧凑粘贴使用与 maxPasteRows 一致的 5000 行上限，不再被 1001 截断。"""
    js = (ROOT / 'app' / 'static' / 'js' / 'pages' / 'in-order-add.js').read_text(encoding='utf-8')
    assert 'const effectiveMaxRows = isOtherIn ? 5000 : grid.MAX_PASTE_ROWS;' in js
    assert 'if (rows.length > effectiveMaxRows + 1)' in js


def test_document_workspace_tracks_all_non_lookup_sheet_fields():
    """D04-15：单据工作区聚焦追踪涵盖表头与明细全部非查找控件，切回菜单可恢复焦点。"""
    js = (ROOT / 'app' / 'static' / 'js' / 'document-workspace.js').read_text(encoding='utf-8')
    assert "const inSheet = target?.closest?.('#wmsDocumentBody');" in js
    assert "const selector = 'input:not([type=hidden]),textarea,select,[contenteditable=true]';" in js
