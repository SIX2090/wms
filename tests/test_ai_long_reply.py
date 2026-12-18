"""BUG-2026-12-18-022: preserve model output and mark provider limits."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import app as w
from ai import providers
from tests.test_ai_text_query_regressions import ask, query_case

chat = w._ai_call_llm_chat
BODY = '测试物料' * 530 + '最后一行'


@pytest.mark.parametrize('mode', ['text', 'image', 'stream'])
@pytest.mark.parametrize('reason', ['stop', 'length'])
def test_long_reply(query_case, monkeypatch, mode, reason):
    import json
    monkeypatch.setattr(w, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(w, '_ai_llm_vision_enabled', lambda: True)
    monkeypatch.setattr(w, '_ai_llm_max_tokens', lambda: 1800)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda: {})
    monkeypatch.setattr(w, '_ai_llm_endpoint', lambda: 'https://wms.invalid/v1')
    monkeypatch.setattr(w, '_ai_call_llm_chat', chat)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda *a, **k: {'intent': 'chat'})
    post = MagicMock()
    response = post.return_value
    response.ok = True
    response.json.return_value = {'choices': [{'message': {'content': BODY}, 'finish_reason': reason}]}
    response.__enter__.return_value = response
    response.iter_lines.return_value = [
        'data: ' + json.dumps({'choices': [{'delta': {'content': BODY}}]}),
        'data: ' + json.dumps({'choices': [{'delta': {}, 'finish_reason': reason}]}),
        'data: [DONE]',
    ]
    monkeypatch.setattr(w, 'safe_ai_post', post)
    if mode == 'stream':
        reply = ask(query_case, '介绍一下高效整理货架的方法', True)['reply']
        assert post.call_args.kwargs.get('stream')
    else:
        with w.app.test_request_context('/'):
            if mode == 'image':
                reply, fields, error = w._ai_call_llm_vision('说明', [{'data_url': 'sample'}], chat_timeout=20)
                assert not fields and not error
            else:
                reply = chat('说明')
    assert post.call_count == 1
    if reason == 'stop':
        assert reply == BODY
    else:
        assert reply.startswith(BODY) and '输出上限' in reply
    assert post.call_args.kwargs['json']['max_tokens'] == 1800


def test_provider_default_does_not_clip(monkeypatch):
    monkeypatch.setattr(providers, 'call_llm', lambda *a, **k: BODY)
    config = SimpleNamespace(configured=True, vision_enabled=True, timeout_seconds=10)
    assert providers.call_llm_chat(config, '', '说明') == BODY
    assert providers.call_llm_vision(config, '', [])[0] == BODY
    assert providers.call_llm_chat(config, '', '说明', max_reply_length=5) == BODY[:5]
