"""只使用合成消息、假 provider 与 Flask 请求上下文检查实际回复和路由契约。"""
import ast
from contextlib import nullcontext
import json
from pathlib import Path
from types import CellType, CodeType, FunctionType, SimpleNamespace
from unittest.mock import Mock

from flask import jsonify
import pytest

import app as wms
from services.import_rows import DocumentImportRow


def test_get_val():
    row = DocumentImportRow(('  001 ', None, 0), {'code': 0, 'spec': 1, 'stock': 2, 'extra': 3})
    assert row.get_val('code') == '001' and row.get_val('stock') == '0'
    assert row.get_val('spec') == row.get_val('extra') == row.get_val('missing') == ''


def test_get_num():
    row = DocumentImportRow(('0.257', None, '错误'), {'qty': 0, 'blank': 1, 'bad': 2, 'extra': 3})
    assert float(row.get_num('qty')) == 0.26
    assert all(row.get_num(field) == 0 for field in ('blank', 'bad', 'extra', 'missing'))


def test_col():
    parsed = wms._ai_extract_document_table_from_text(
        '物料编码\t数量\t备注\nA01\t1.25\t样品\nB02\t2\nC03\t0')
    assert [(row['code'], row['quantity'], row['remark']) for row in parsed['items']] == [
        ('A01', 1.25, '样品'), ('B02', 2, ''),
    ]


def _capture_helper(owner, name, **values):
    # 绑定局部的展示函数，隔离外层的全库聚合和图片写入；执行真实函数体。
    code, = [c for c in owner.__code__.co_consts if isinstance(c, CodeType) and c.co_name == name]
    closure = tuple(CellType(values[k]) for k in code.co_freevars)
    return FunctionType(code, owner.__globals__, closure=closure)


def test_add_task():
    tasks, cards = [], []
    add = _capture_helper(wms._ai_system_fix_list_response, 'add_task', tasks=tasks, cards=cards)
    add('P1', '检查', '库存预警', '复核', '/alert')
    assert tasks[0]['action_url'] == cards[0]['url'] == '/alert'
    assert 'P1' in cards[0]['meta'] and '库存预警' in cards[0]['meta']

    from ai.analysis.task_list import _build_task_list

    assert '_build_task_list' in wms._ai_task_list_response.__code__.co_names
    assert wms._build_task_list is _build_task_list
    scored = _capture_helper(_build_task_list, 'add_task', tasks=tasks)
    scored(90, '销售', '发货复核', '待办', '检查', None, None, '人工确认')
    assert tasks[1]['priority'] == 'P0' and tasks[1]['url'] == '#'


def test_add_suggestion():
    rows = []
    add = _capture_helper(wms._ai_product_suggestion_response, 'add_suggestion', suggestions=rows)
    add('P2', '销售', '发运', '待复核', '核对')
    assert rows == [{'priority': 'P2', 'module': '销售', 'title': '发运',
                     'reason': '待复核', 'action': '核对'}]


def test_rounded_box():
    draw = Mock()
    from services.document_share_render import _render_order_image

    box = _capture_helper(_render_order_image, 'rounded_box', draw=draw)
    box(1, 2, 3, 4, 'white', 'black', 6, 2)
    draw.rounded_rectangle.assert_called_once_with(
        (1, 2, 3, 4), radius=6, fill='white', outline='black', width=2)


@pytest.fixture
def stream(monkeypatch):
    from ai import read_queries

    # 未绑定会话时 record_turn 返回 None，无编号事件。成功绑定及重放另见 test_stream_turn。
    history = Mock(return_value=None)
    monkeypatch.setattr(wms, '_ai_global_enabled', lambda: True)
    monkeypatch.setattr(wms, '_ai_append_history', history)
    monkeypatch.setattr('ai.chat_stream.current_user', SimpleNamespace(id=7, is_authenticated=True))
    monkeypatch.setattr(read_queries, 'read_query_response', lambda *_: None)
    for name in (
        '_ai_high_risk_denied_response', '_ai_try_text_document_response', '_ai_call_llm_intent',
        '_ai_basic_conversation_response', '_ai_draft_check_response', '_ai_vision_status_response',
        '_ai_delivery_note_inbound_response', '_ai_excel_table_document_response',
        '_ai_create_purchase_request_draft_response', '_ai_product_suggestion_response',
        '_ai_benchmark_roadmap_response', '_ai_dispatch_registered_tool', '_ai_alias_management_response',
        '_ai_should_try_llm_document', '_ai_should_try_general_chat', '_ai_should_try_business_chat',
    ):
        monkeypatch.setattr(wms, name, lambda *_: None)
    monkeypatch.setattr(wms, 'safe_ai_post', Mock(side_effect=AssertionError('不能连接真实模型')))

    def _invoke():
        with wms.app.test_request_context('/api/ai'):
            response = wms._ai_handle_chat_stream_request({'message': '复核订单', 'history': []})
            assert response.mimetype == 'text/event-stream'
            content = response.get_data(as_text=True)
        return [json.loads(line[6:]) for line in content.splitlines() if line.startswith('data: ')]

    return _invoke, history


def test_denied_generate(stream, monkeypatch):
    invoke, history = stream
    monkeypatch.setattr(wms, '_ai_high_risk_denied_response', lambda *_: jsonify(reply='请人工确认'))
    assert invoke()[-1] == {'type': 'done', 'content': '请人工确认'}
    history.assert_not_called()
    wms.safe_ai_post.assert_not_called()


def test_priority_generate(stream, monkeypatch):
    invoke, history = stream
    monkeypatch.setattr(wms, '_ai_try_text_document_response',
                        lambda *_: jsonify(reply='确认单据', cards=[{'title': '草稿'}]))
    events = invoke()
    assert [e['type'] for e in events][-2:] == ['cards', 'done']
    assert history.call_args_list[0].args == (7, 'user', '复核订单')
    assert history.call_args_list[1].args == (7, 'assistant', '确认单据')
    wms.safe_ai_post.assert_not_called()


def test_business_generate(stream, monkeypatch):
    invoke, history = stream
    monkeypatch.setattr(wms, '_ai_try_local_skills',
                        lambda *_: (jsonify(reply='本地业务结果'), 'example'))
    assert invoke()[-1] == {'type': 'done', 'content': '本地业务结果'}
    assert history.call_args.args == (7, 'assistant', '本地业务结果')
    wms.safe_ai_post.assert_not_called()


def test_generate(stream, monkeypatch):
    invoke, history = stream
    # 本例验证意图成功后上游流的终止帧。空意图由 test_ai_context_1222 单独断言终止。
    classify = Mock(return_value={'intent': 'general_chat', 'params': {}})
    monkeypatch.setattr(wms, '_ai_call_llm_intent', classify)
    for name, result in {'_ai_should_try_general_chat': True, '_ai_llm_configured': True,
                         '_ai_llm_model': 'synthetic', '_ai_llm_headers': {},
                         '_ai_llm_endpoint': 'https://unit.invalid', '_ai_llm_max_tokens': 100,
                         '_ai_llm_timeout_seconds': 1}.items():
        monkeypatch.setattr(wms, name, Mock(return_value=result))
    upstream = Mock(ok=True)
    upstream.iter_lines.return_value = [
        'data: {"choices":[{"delta":{"content":"收到"}}]}', 'data: [DONE]',
        'data: {"choices":[{"delta":{"content":"不能出现"}}]}',
    ]
    post = Mock(return_value=nullcontext(upstream))
    monkeypatch.setattr(wms, 'safe_ai_post', post)
    assert invoke() == [{'type': 'token', 'content': '收到'}, {'type': 'done', 'content': '收到'}]
    classify.assert_called_once_with('复核订单')
    post.assert_called_once()
    assert history.call_args.args == (7, 'assistant', '收到')
    assert post.call_args.kwargs['stream'] and post.call_args.kwargs['timeout'] >= 10


def _route(path, method='GET'):
    return wms.app.url_map.bind('unit.invalid').match(path, method=method)[0]


def test_register_inventory_alert_routes():
    assert _route('/alert') == 'alert_list'
    assert _route('/alert/batch_update_thresholds', 'POST') == 'batch_update_alert_thresholds'


def test_register_print_template_center_routes():
    assert _route('/print_templates') == 'print_templates'
    assert _route('/print_templates/create_blank', 'POST') == 'create_blank_print_template'
    assert any(fn.__name__ == '_block_anonymous_print_template_static'
               for fn in wms.app.before_request_funcs[None])


def test_register_sales_routes():
    assert _route('/sales') == 'sales_order_list'
    assert _route('/sales/2/equipment') == 'sales_equipment_page'
    assert _route('/sales/2/amend', 'POST') == 'sales_order_amend'
    assert _route('/sales/shipments') == 'sales_shipment_list'


def test_push_print_alert_wechat(monkeypatch):
    from routes import print_alerts

    gate = Mock(return_value=False)
    monkeypatch.setattr(print_alerts, 'get_system_setting_bool', gate)
    assert print_alerts.push_print_alert_wechat(SimpleNamespace(id=7)) is False
    gate.assert_called_once_with('print_alert_wechat_enabled', False)


def test_init_test_data():
    # run_server 顶层有启动副作用。仅提取初始化函数，已有物料必须原样保留。
    p = Path(__file__).resolve().parents[1] / 'app/run_server.py'
    tree = ast.parse(p.read_text(encoding='utf-8-sig'))
    init, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'init_test_data']
    material, db = Mock(), Mock()
    material.query.count.return_value = 1
    context = {'Material': material, 'db': db}
    exec(compile(ast.Module([init], type_ignores=[]), str(p), 'exec'), context)
    context['init_test_data']()
    db.session.add.assert_not_called()
    db.session.commit.assert_not_called()
