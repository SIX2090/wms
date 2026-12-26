"""Offline acceptance for BUG-2026-12-18-018. No credentials or external calls."""
import datetime as dt
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from flask_login import login_user
import app as w
from ai import local_replies, query_memory, v2_routes
from core.settings import set_system_setting
from tests.test_ai_text_query_regressions import query_case, ask


classify_intent = w._ai_call_llm_intent


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('question,previous,required,absent', [
    ('查九号仓库的A001库存', '', '没有找到仓库', '库存 8'),
    ('那Z999呢', 'A001有多少库存', '物料', 'A001'),
    ('那成品仓B呢', '九号仓A001库存', '库存 100', '没有找到仓库'),
    ('那A004库存呢', 'A001有10套够不够', '库存 3', '缺口 7'),
    ('没有采购订单可以手工入库吗', '', '保存即完成', '点击完成后才'),
    ('账面10个，实盘8个怎么处理', '', '自动过账', '调整草稿人工'),
])
def test_scope(query_case, stream, question, previous, required, absent):
    history = [{'role':'user','content':previous}] if previous else []
    reply = ask(query_case, question, stream, history)['reply']
    assert required in reply and absent not in reply
    assert query_case[4].stock == 108


@pytest.mark.parametrize('stream', [False, True])
def test_priority(query_case, monkeypatch, stream):
    import ai.read_queries as read
    seen = []
    original = read.read_query_response
    def query(*a, **kw):
        seen.append('query')
        return original(*a, **kw)
    def classify(text):
        seen.append('model')
        return {'intent':'general_chat', 'params':{}}
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', classify)
    monkeypatch.setattr(read, 'read_query_response', query)
    assert '库存 100' in ask(query_case, '成品仓B的A001库存', stream)['reply']
    assert seen[:2] == ['model','query'] and seen.count('model') == 1
    seen.clear()
    assert '你好' in ask(query_case, '你好', stream)['reply']
    assert 'model' not in seen


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('month,place,expected', [(12,'华盛顿','12-18 02:15:59'), (7,'华盛顿','07-18 03:15:59'),
                                                (12,'华盛顿州','12-17 23:15:59')])
def test_zone(query_case, monkeypatch, stream, month, place, expected):
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            instant = dt.datetime(2026, month, 18, 7, 15, 59, tzinfo=dt.timezone.utc)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None, hour=15)
    monkeypatch.setattr(local_replies, 'datetime', Clock)
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda text: {'intent':'current_time','params':{}})
    reply = ask(query_case, '你好，现在美国'+place+'时间', stream)['reply']
    assert expected in reply and place in reply


def test_history_window(query_case):
    client,user = query_case[:2]
    with w.app.test_request_context('/'):
        login_user(user)
        for i in range(1,25):
            w._ai_append_history(user.id,'user' if i%2 else 'assistant',f'TURN-{i:02}')
    latest = client.get('/api/ai/conversations?limit=1&entry=pc').get_json()['conversations'][0]
    got = client.get('/api/ai/conversations/'+str(latest['id'])+'?limit=20').get_json()['messages']
    assert [msg['content'] for msg in got] == [f'TURN-{i:02}' for i in range(5,25)]
    client.post('/api/ai/chat/clear',json={})
    assert not client.get('/api/ai/conversations?limit=1&entry=pc').get_json()['conversations']


@pytest.mark.parametrize('flag', ['ai_feature_global_enabled','ai_degrade_local_only','ai_llm_enabled'])
def test_local_settings(query_case, monkeypatch, flag):
    for k,v in dict(ai_llm_enabled='1',ai_llm_base_url='https://test.invalid/v1/chat/completions',
                    ai_llm_model='default-model',ai_llm_model_text='text-model',ai_llm_api_key='fake',
                    ai_llm_timeout_seconds='11',ai_degrade_local_only='0').items():
        set_system_setting(k,v)
    w.db.session.commit()
    monkeypatch.setitem(w.app.extensions,v2_routes._DECRYPT_SETTING_KEY,lambda value:'synthetic')
    fake = Mock(return_value='synthetic')
    monkeypatch.setattr(v2_routes,'call_llm_chat',fake)
    monkeypatch.setattr(v2_routes,'call_llm_intent',fake)
    def post(mode):
        return query_case[0].post('/api/ai/v2/llm/'+mode,json={'message':'synthetic'})
    assert post('chat').status_code == 200
    config = fake.call_args.args[0]
    set_system_setting(flag,'1' if flag=='ai_degrade_local_only' else '0')
    w.db.session.commit()
    fake.reset_mock()
    for mode in ('chat','intent'):
        assert post(mode).status_code == 503
    fake.assert_not_called()
    assert config.model=='text-model' and config.timeout_seconds==11


def test_examples(query_case,monkeypatch,tmp_path):
    monkeypatch.setattr(w.app,'instance_path',str(tmp_path))
    user1 = query_case[1]
    user2 = w.User(username='QUERY-QA-2', password_hash='synthetic',role='admin',must_change_password=False)
    w.db.session.add(user2)
    w.db.session.commit()
    monkeypatch.setattr(w,'_ai_stock_query_response',lambda *args:None)
    monkeypatch.setattr(w,'_voice_llm_chat',lambda *a,**k:'{"tool":"query_stock","params":{"material_name":"指示灯"}}')
    question='查红色指示灯的剩余库存，样例甲'
    with w.app.test_request_context('/'):
        login_user(user1)
        assert w._ai_tool_call_dispatch_response(question) is None
        assert not query_memory.find_similar(question)
        assert query_memory.record_query_memory(question,'query_stock',{'material_name':'红色指示灯'})
        assert query_memory.find_similar(question)
    with w.app.test_request_context('/'):
        login_user(user2)
        assert not query_memory.find_similar(question)


def test_openai_audio(query_case, monkeypatch):
    monkeypatch.setattr(w,'_ai_llm_configured',lambda:True)
    monkeypatch.setattr(w,'get_system_setting',lambda k,d='':'https://api.openai.com/v1/chat/completions' if k=='ai_llm_base_url' else d)
    monkeypatch.setattr(w,'_ai_llm_headers',lambda:{'Content-Type':'application/json'})
    fake=Mock(return_value=SimpleNamespace(ok=True,json=lambda:{'text':'语音测试'}))
    monkeypatch.setattr(w,'safe_ai_post',fake)
    assert w._asr_call_tokenhub(b'synthetic','wav')==('语音测试','')
    assert fake.call_args.args[0]=='https://api.openai.com/v1/audio/transcriptions'
    options=fake.call_args.kwargs
    assert options['files']['file'][1]==b'synthetic' and 'Content-Type' not in options['headers']
    assert options['data']['model']=='gpt-transcribe'



@pytest.mark.parametrize('message', ['请分析这张图片', '识别送货单'])
@pytest.mark.parametrize('code', [400, 401, 429, 503])
def test_single_image(query_case, monkeypatch, message, code):
    from uuid import uuid4
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    monkeypatch.setattr(w, '_ai_llm_vision_enabled', lambda: True)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda: {})
    monkeypatch.setattr(w, '_ai_llm_timeout_seconds', lambda: 11)
    monkeypatch.setattr(w, '_ai_normalize_image_attachments', lambda _: ([{'data_url':'data:image/png;base64,AAAA'}], None))
    fake = Mock(return_value=SimpleNamespace(status_code=code, ok=False, json=lambda: {'error': {'message':'private'}}))
    monkeypatch.setattr(w, 'safe_ai_post', fake)
    data = query_case[0].post('/api/ai/warehouse_assistant', json={'request_id':str(uuid4()),'message':message}).get_json()
    assert 'private' not in data['reply'] and str(code) in data['reply']
    assert fake.call_count == 1 and fake.call_args.kwargs['timeout'] == 11


@pytest.mark.parametrize('ok', [True, False])
def test_mobile_openai_first(query_case, monkeypatch, ok):
    import io
    monkeypatch.setenv('TENCENTCLOUD_SECRET_ID', 'synthetic')
    monkeypatch.setenv('TENCENTCLOUD_SECRET_KEY', 'synthetic')
    monkeypatch.setattr('tencent_asr.sentence_recognition', lambda *a, **kw: pytest.fail('no Tencent upload'))
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda: {})
    set_system_setting('ai_llm_base_url', 'https://api.openai.com/v1')
    w.db.session.commit()
    fake = Mock(return_value=SimpleNamespace(ok=ok, json=lambda: {'text':'查库存 A001'}))
    monkeypatch.setattr(w, 'safe_ai_post', fake)
    response = query_case[0].post('/mobile/api/asr', data={'audio': (io.BytesIO(b'synthetic'), 'voice.wav')})
    assert response.status_code == (200 if ok else 502)
    if ok:
        assert response.get_json()['text'] == '查库存 A001'
    assert fake.call_count == 1 and fake.call_args.args[0]=='https://api.openai.com/v1/audio/transcriptions'


@pytest.mark.parametrize('mode', ['text', 'vision'])
def test_settings_preview(query_case, monkeypatch, mode):
    monkeypatch.setattr(w, '_ai_call_llm_intent', classify_intent)
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda *a: {})
    data = {'choices':[{'message':{'content':'{"intent":"query_material","params":{}}'}}]}
    fake = Mock(return_value=SimpleNamespace(ok=True, status_code=200, raise_for_status=lambda: None, json=lambda:data))
    monkeypatch.setattr(w, 'safe_ai_post', fake)
    form = dict(ai_llm_enabled='1', ai_llm_base_url='https://api.openai.com/v1', ai_llm_model='default',
                ai_llm_model_text='text', ai_llm_model_vision='vision', ai_llm_model_document='document',
                ai_llm_vision_enabled='1', test_type=mode)
    response = query_case[0].post('/system_settings/test_ai_llm', data=form)
    assert response.status_code == 200, response.get_json()
    assert fake.call_count == 1 and fake.call_args.kwargs['json']['model'] == mode
    assert w._ai_llm_model(form, purpose='document') == 'document'
    assert w._ai_llm_model(form) == 'default'
    form['ai_llm_model_' + mode] = ''
    assert w._ai_llm_model(form, purpose=mode) == 'default'


@pytest.mark.parametrize('stream', [False, True])
def test_local_time_without_model(query_case, monkeypatch, stream):
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: False)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda *a: pytest.fail('offline'))
    assert '华盛顿特区' in ask(query_case, '你好，现在美国华盛顿时间', stream)['reply']
    assert '北京' in ask(query_case, '现在几点', stream)['reply']
    assert '请明确' in ask(query_case, '现在美国时间', stream)['reply']


def test_mobile_command_model(query_case):
    from services.native_api_bindings import native_api_bindings
    set_system_setting('ai_llm_model', 'default-model')
    set_system_setting('ai_llm_model_text', 'voice-command-text')
    w.db.session.commit()
    assert native_api_bindings().ai_llm_model() == 'voice-command-text'
