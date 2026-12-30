"""AI-C07-FIX-MESSAGE-20261230-001：核对原文、识别任务与待人工确认的数量及方向。"""
import json
from pathlib import Path

import pytest
from flask_login import login_user

from tests.test_ai_notice_replay import arrival, w
from ai.documents.delivery_matcher import _is_delivery_notice_text
from ai.documents.extractor import extract_from_text
from ai.documents.message_extraction import _ai_extract_document_from_text, _ai_is_wechat_delivery_notice


def _record_recognition(actor, message):
    with w.app.test_request_context('/api/ai/warehouse_assistant', method='POST'):
        login_user(w.db.session.get(w.User, actor))
        response = w._ai_try_text_document_response(message)
        assert response is not None
    w.db.session.remove()
    job = w.AIDocumentJob.query.one()
    assert job.user_id == actor
    assert job.status == 'pending_confirmation'
    assert job.confirmation_status == 'pending' and job.generated_document_id is None
    assert w.InOrder.query.count() == w.OutOrder.query.count() == w.StockTransaction.query.count() == 0
    return job


@pytest.mark.parametrize('sample_id', ['GS-068', 'GS-077'])
def test_ai_extract_document_from_text_keeps_distinct_duplicate_lines(arrival, sample_id):
    source = Path(__file__).resolve().parents[1] / 'samples' / 'ai_documents' / f'{sample_id}.json'
    sample = json.loads(source.read_text(encoding='utf-8'))
    message = sample['source_text']
    expected = [row['quantity'] for row in sample['expected']['items']]
    with w.app.app_context():
        job = _record_recognition(arrival[0], message)
        assert job.document_type == 'in_order'
        assert sorted(item.quantity for item in job.items) == sorted(expected)
        assert [item.quantity for item in job.items if item.code == 'SW-10A'] == [500, 500]
        assert [r['quantity'] for r in _ai_extract_document_from_text(message)['items']] == expected
        assert [line.quantity for line in extract_from_text(message).lines] == expected


@pytest.mark.parametrize('body,expected', [
    ('6204轴承 100套，6204轴承 20套', [100, 20]),
    ('6204轴承 100套，6204轴承 100套，再确认一下 6204轴承 100套', [100, 100]),
    ('SW-10A 开关 500个，再确认一下 SW-10A 开关 600个', [500, 600]),
    ('SW-10A 开关 500个，再确认一下 SW-10A 开关 500个', [500]),
])
def test_ai_extract_document_from_text_only_skips_explicit_identical_recap(arrival, body, expected):
    message = '明天发鑫达，' + body
    with w.app.app_context():
        extracted = _ai_extract_document_from_text(message)
        assert extracted['supplier'] == '鑫达'
        assert [row['quantity'] for row in extracted['items']] == expected
        assert [line.quantity for line in extract_from_text(message).lines] == expected


@pytest.mark.parametrize('message,expected', [
    ('今天生产领料，6204 轴承 10 套', 'out_order'),
    ('生产领料，6204 轴承 10 套', 'out_order'),
    ('下午发料，6204 轴承 10 套', 'out_order'),
    ('明天发货给客户，6204 轴承 10 套', 'sales_out_order'),
    ('明天发给客户，6204 轴承 10 套', 'sales_out_order'),
    ('明天发鑫达 6204 轴承 10 套', 'in_order'),
])
def test_ai_guess_doc_type_from_text_uses_action_before_time(arrival, message, expected):
    with w.app.app_context():
        job = _record_recognition(arrival[0], message)
        assert job.document_type == expected
        assert [item.quantity for item in job.items] == [10]
        assert extract_from_text(message).header.document_type.value == expected
        if expected != 'in_order':
            assert not _ai_is_wechat_delivery_notice(message)
            assert w._ai_try_wechat_document_from_vision_json({'ocr_text': message}) is None


@pytest.mark.parametrize('text,expected', [
    ('明天发货给客户，6204 轴承 10 套', False),
    ('今天生产领料，6204 轴承 10 套', False),
    ('明天发鑫达 6204 轴承 10 套', True),
])
def test_explicit_document_action_agrees_with_delivery_notice_guard(text, expected):
    assert _is_delivery_notice_text(text) is expected


@pytest.mark.parametrize('message,expected', [
    ('明天发鑫达，TZ01 调整垫片 10个', 'in_order'),
    ('销售出库\n收货客户：甲方\n6204 轴承 10 套', 'sales_out_order'),
    ('今天调拨，6204 轴承 10 套', 'transfer'),
    ('下午盘点，6204 轴承 10 套', 'check'),
    ('供应商发货，6204 轴承 10 套', 'in_order'),
    ('请创建调整单，6204 轴承 10 套', 'adjustment'),
])
def test_explicit_document_action_distinguishes_instructions_and_fields(arrival, message, expected):
    with w.app.app_context():
        document = _ai_extract_document_from_text(message)
        assert document and document['document_type'] == expected
        assert [item['quantity'] for item in document['items']] == [10]
        assert extract_from_text(message).header.document_type.value == expected
        if expected == 'in_order':
            assert _ai_is_wechat_delivery_notice(message)
            assert _is_delivery_notice_text(message)
        if 'TZ01' in message:
            assert document['items'][0]['name'] == '调整垫片'
            assert document['supplier'] == '鑫达'
        if expected == 'sales_out_order':
            assert document['customer'] == '甲方'


@pytest.mark.parametrize('copies', [1, 2])
def test_ai_try_wechat_document_from_vision_json_uses_source_rows_once(arrival, copies):
    line = 'SW-10A 开关 500个'
    body = '【鑫达】明天发货清单：\n' + '\n'.join([line] * copies)
    raw = {'ocr_text': body, 'items': [{'raw_text': line}] * copies}
    with w.app.app_context():
        doc = w._ai_try_wechat_document_from_vision_json(raw)
        assert doc['document_type'] == 'in_order'
        assert [item['quantity'] for item in doc['items']] == [500] * copies


@pytest.mark.parametrize('copies', [1, 2])
def test_ai_try_wechat_document_from_vision_json_matches_fields_without_raw_text(arrival, copies):
    body = '【鑫达】明天发货清单：\n' + '\n'.join(['6204轴承 100套'] * copies)
    bearing = {'name': '6204轴承', 'quantity': 100, 'unit': '套'}
    extra = {'物料名称': 'M8螺母', '数量': 20, '单位': '个'}
    raw = {'ocr_text': body, 'items': [bearing] * copies + [extra]}
    with w.app.app_context():
        doc = w._ai_try_wechat_document_from_vision_json(raw)
        assert doc['document_type'] == 'in_order'
        assert doc['supplier'] == '鑫达'
        assert [(item['code'], item['quantity'], item['unit']) for item in doc['items']] == (
            [('6204轴承', 100, '套')] * copies + [('M8螺母', 20, '个')]
        )


@pytest.mark.parametrize('stream', [False, True])
def test_duplicate_notice_lines_reach_assistant_confirmation(arrival, stream):
    from tests.test_ai_text_query_regressions import ask

    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = arrival[1], True
    reply = ask((client,), '明天发鑫达 6204 轴承 100 套，6204 轴承 20 套', stream)
    assert any('/ai/document_confirm/' in row['url'] for row in reply['actions'])
    with w.app.app_context():
        job = w.AIDocumentJob.query.one()
        assert (job.status, job.document_type) == ('pending_confirmation', 'in_order')
        assert sorted(item.quantity for item in job.items) == [20, 100]
        assert w.InOrder.query.count() == w.OutOrder.query.count() == w.StockTransaction.query.count() == 0
