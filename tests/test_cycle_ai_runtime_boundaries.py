"""Registration and policy injection without AI providers, live credentials or a WMS server."""
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask


def test_register_ai_v2_routes(monkeypatch):
    from ai import v2_routes
    from models import core as core_models

    settings = {'ai_llm_api_key': 'fixture-synthetic-ciphertext', 'ai_llm_model': 'fixture-model'}
    query = Mock()
    query.filter_by.side_effect = lambda key: SimpleNamespace(
        first=lambda: SimpleNamespace(value=settings[key]) if key in settings else None)
    monkeypatch.setattr(core_models, 'SystemSetting', SimpleNamespace(query=query))

    first = Flask('cycle_ai_v2_first', static_folder=None)
    second = Flask('cycle_ai_v2_second', static_folder=None)
    decrypt_first = Mock(return_value='fixture-first')
    decrypt_second = Mock(return_value='fixture-second')
    v2_routes.register_ai_v2_routes(first, decrypt_setting=decrypt_first)
    v2_routes.register_ai_v2_routes(second, decrypt_setting=decrypt_second)

    for app, expected in ((first, 'fixture-first'), (second, 'fixture-second')):
        rule, = app.url_map.iter_rules('ai_v2.v2_llm_chat')
        assert rule.rule == '/api/ai/v2/llm/chat'
        assert rule.methods == {'POST', 'OPTIONS'}
        with app.app_context():
            config = v2_routes._get_llm_config()
        assert config.api_key == expected
        assert config.model == 'fixture-model'
    decrypt_first.assert_called_once_with('fixture-synthetic-ciphertext')
    decrypt_second.assert_called_once_with('fixture-synthetic-ciphertext')


def test_ai_idempotency_keeps_live_permissions_for_saved_results(monkeypatch):
    from ai import idempotency
    app = Flask('cycle_ai_replay', static_folder=None)
    query = Mock()
    query.filter_by.return_value.all.return_value = [SimpleNamespace(tool_name='inventory_health')]
    enabled = Mock(return_value=False)
    allowed = Mock(return_value=False)
    db = Mock()
    service = idempotency.create_ai_idempotency_service(
        db, object, object, lambda: 'fixture-model', tool_call_model=SimpleNamespace(query=query),
        global_enabled=enabled, capability_allowed=allowed,
    )
    record = SimpleNamespace(ai_run_id=42, response_body='{"status":"success"}',
                             response_status=200, response_content_type='application/json')
    visible = Mock(return_value=True)
    monkeypatch.setattr(idempotency, 'report_prices_visible', visible)
    with app.test_request_context('/api/ai/chat', method='POST'):
        disabled, status = service.replay(record)
        assert status == 403 and '已关闭' in disabled.get_json()['msg']
        query.filter_by.assert_not_called()
        visible.assert_not_called()

        enabled.return_value = True
        denied, status = service.replay(record)
        assert status == 403 and '权限已变化' in denied.get_json()['msg']
        query.filter_by.assert_called_once_with(ai_run_id=42, permission_allowed=True)
        allowed.assert_called_once_with('inventory_health', audit=False)
        visible.assert_not_called()

        allowed.return_value = True
        replay = service.replay(record)
        assert replay.status_code == 200
        assert replay.get_data(as_text=True) == record.response_body
        db.session.commit.assert_not_called()


def test_configure_ocr_excel_actions():
    from routes.ai_excel import OcrExcelActions, _excel_actions, configure_ocr_excel_actions

    a = Flask('ocr_excel_test_a', static_folder=None)
    b = Flask('ocr_excel_test_b', static_folder=None)
    first = OcrExcelActions(Mock(), Mock(), Mock(), Mock())
    second = OcrExcelActions(Mock(), Mock(), Mock(), Mock())
    configure_ocr_excel_actions(a, first)
    configure_ocr_excel_actions(b, second)
    with a.app_context():
        assert _excel_actions() is first
    with b.app_context():
        assert _excel_actions() is second
