"""入口拆分 G 组。核对同一对象、调用时读取和历史调用点。"""
from unittest.mock import Mock

import pytest
import app as w


def test_entry_default_owners():
    from core import settings, setting_secrets
    from services.outbound_qr_confirm import OUTBOUND_QR_SETTING_DEFINITIONS, OUTBOUND_QR_SETTING_GROUP_KEY
    from services import master_defaults, print_layout_defaults, print_template_defaults, report_paging
    from ai import knowledge_store
    from ai.analysis import replenishment_answers
    from ai.documents import recognition_jobs
    from ai.ops import agent_run_store, retention_store

    assert w.SYSTEM_SETTING_DEFINITIONS is settings.SYSTEM_SETTING_DEFINITIONS
    qr_keys = []
    for group in w.SYSTEM_SETTING_GROUPS:
        for item in group['settings']:
            if group['key'] == OUTBOUND_QR_SETTING_GROUP_KEY:
                # 扫码设置在基础字典之后独立注册，两个容器各持有一份副本。
                registered = w.SYSTEM_SETTING_DEFINITIONS[item['key']]
                assert registered == item and registered is not item
                qr_keys.append(item['key'])
            else:
                assert w.SYSTEM_SETTING_DEFINITIONS[item['key']] is item
    assert qr_keys == [setting['key'] for setting in OUTBOUND_QR_SETTING_DEFINITIONS]
    assert w.SecretEncryptionError is setting_secrets.SecretEncryptionError
    assert w.DEFAULT_WAREHOUSES is master_defaults.DEFAULT_WAREHOUSES
    assert [row['code'] for row in w.DEFAULT_WAREHOUSES] == ['WH001', 'WH002', 'WH003']
    assert w.DEFAULT_LABEL_CELLS is print_layout_defaults.DEFAULT_LABEL_CELLS
    assert w.DEFAULT_LABEL_LAYOUT is print_layout_defaults.DEFAULT_LABEL_LAYOUT
    for cell in w.DEFAULT_LABEL_CELLS:
        position = f"{cell['row']}-{cell['col']}"
        assert w.DEFAULT_LABEL_LAYOUT[position]['field'] == cell['field']
    assert w.DEFAULT_IN_ORDER_HTML_TEMPLATE is print_template_defaults.DEFAULT_IN_ORDER_HTML_TEMPLATE
    assert w.DEFAULT_OUT_ORDER_HTML_TEMPLATE is print_template_defaults.DEFAULT_OUT_ORDER_HTML_TEMPLATE
    assert w.AI_KNOWLEDGE_VERSION_STATUSES is knowledge_store.AI_KNOWLEDGE_VERSION_STATUSES
    assert w.AI_KNOWLEDGE_VERSION_STATUS_LABELS is knowledge_store.AI_KNOWLEDGE_VERSION_STATUS_LABELS
    assert w.AI_KNOWLEDGE_VERSION_SOURCES is knowledge_store.AI_KNOWLEDGE_VERSION_SOURCES
    assert w.AI_AGENT_LOCK_STATUSES is agent_run_store.AI_AGENT_LOCK_STATUSES
    assert w.AI_AGENT_HUMAN_CONFIRM_STATUSES is agent_run_store.AI_AGENT_HUMAN_CONFIRM_STATUSES
    assert w.AI_CLEANUP_LOG_CATEGORIES is retention_store.AI_CLEANUP_LOG_CATEGORIES
    assert w.AI_DOCUMENT_JOB_STATUSES is recognition_jobs.AI_DOCUMENT_JOB_STATUSES
    assert w.AI_DOCUMENT_JOB_STATUS_LABELS is recognition_jobs.AI_DOCUMENT_JOB_STATUS_LABELS
    assert set(w.AI_DOCUMENT_JOB_STATUSES) == set(w.AI_DOCUMENT_JOB_STATUS_LABELS)
    assert w.AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD == replenishment_answers.AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD == 0.6
    assert w.REPORT_EXPORT_BATCH_SIZE == report_paging.REPORT_EXPORT_BATCH_SIZE == 5000
    assert w.REPORT_ROW_LIMIT == report_paging.REPORT_ROW_LIMIT == 50000
    assert w.LEDGER_ROW_LIMIT == report_paging.LEDGER_ROW_LIMIT == 50000


def test_entry_seeds_keep_late_inputs(monkeypatch):
    custom = ({'code': 'SYN', 'name': '合成仓'},)
    warehouse = Mock(return_value=object())
    templates = Mock(side_effect=ValueError('synthetic failure'))
    excel = Mock()
    monkeypatch.setattr(w, 'DEFAULT_WAREHOUSES', custom)
    monkeypatch.setattr(w, 'DEFAULT_IN_ORDER_HTML_TEMPLATE', 'synthetic in')
    monkeypatch.setattr(w, 'DEFAULT_OUT_ORDER_HTML_TEMPLATE', 'synthetic out')
    monkeypatch.setattr(w, '_seed_warehouses', warehouse)
    monkeypatch.setattr(w, '_seed_print_templates', templates)
    monkeypatch.setattr(w, '_ensure_builtin_excel_template_file', excel)
    assert w.ensure_default_warehouses() is warehouse.return_value
    warehouse.assert_called_once_with(custom)
    with pytest.raises(ValueError, match='synthetic failure'):
        w.ensure_default_print_templates()
    templates.assert_called_once_with('synthetic in', 'synthetic out', ensure_excel=excel)
    excel.assert_not_called()
