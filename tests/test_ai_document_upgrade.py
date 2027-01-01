"""AI-R08-F02-FIX-ABILITY-20270101 识别、核对和建稿必须使用同一份业务事实。"""
import json
from datetime import date
from uuid import uuid4

import pytest
from flask_login import login_user

from tests.test_ai_delivery_unit_review import delivery
from tests.test_ai_notice_replay import arrival, w
from tests.test_ai_text_query_regressions import ask, query_case
from ai.documents.confirmation_payloads import _ai_confirmation_payload
from ai.documents.matching import _ai_learn_material_alias


def _client(key):
    client = w.app.test_client()
    with client.session_transaction() as state:
        state['_user_id'], state['_fresh'] = key, True
    return client


def _confirmation(client, text, stream=False):
    answer = ask([client], text, stream)
    path, = [a['url'] for a in answer['actions'] if '/ai/document_confirm/' in a.get('url', '')]
    with client.session_transaction() as state:
        payload = state['_ai_document_confirmations'][path.rsplit('/', 1)[-1]]
    return path, payload, answer


def _line(mid, quantity='2'):
    return dict(row_count='1', use_row_0='1', material_id_0=str(mid), quantity_0=quantity)


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('question,detail,expected', [
    ('把 PO26110002 生成采购入库单', False, 'A004'),
    ('把PO26110002生成采购入库单', False, 'A004'),
    ('把 PO26110002 生成采购入库单', True, '核对'),
    ('把PO26999999生成采购入库单', True, '未找到'),
    ('把这张采购单生成入库单', True, 'A001'),
    ('把PO26110001和PO26110002生成采购入库单', False, '一张'),
])
def test_purchase_order_from_context_or_message(query_case, monkeypatch, stream, question, detail, expected):
    client, _, _, _, first, second, supplier, po = query_case
    monkeypatch.setattr(w, '_ai_llm_configured', lambda: False)
    another = w.PurchaseOrder(order_no='PO26110002', date=date.today(), status='pending', supplier_id=supplier.id)
    another.items.append(w.PurchaseOrderItem(material_id=second.id, quantity=9, received_quantity=0, price=1))
    w.db.session.add(another)
    w.set_system_setting('ai_feature_global_enabled', '1')
    w.set_system_setting('ai_feature_drafts_enabled', '1')
    w.db.session.commit()
    url = '/api/ai/chat/stream' if stream else '/api/ai/warehouse_assistant'
    result = client.post(url, json=dict(request_id=str(uuid4()), message=question,
                                       page_url=f'/purchase_order/{po.id}' if detail else '/stock_query'))
    assert result.status_code == 200
    if stream:
        events = [json.loads(x[6:]) for x in result.text.splitlines() if x.startswith('data: ')]
        reply = ''.join(e['content'] for e in events if e.get('type') == 'token')
    else:
        reply = result.json['reply']
    with client.session_transaction() as state:
        pending = list(state.get('_ai_document_confirmations', {}).values())
    if expected in ('A001', 'A004'):
        order, material, quantity = (po, first, 4) if expected == 'A001' else (another, second, 9)
        assert len(pending) == 1, reply
        assert pending[0]['source_purchase_order_id'] == order.id
        assert pending[0]['source_purchase_order_no'] == order.order_no
        assert [(r['material_id'], r['quantity']) for r in pending[0]['rows']] == [(material.id, quantity)]
    else:
        assert not pending and expected in reply, reply
        assert w.AIDocumentJob.query.count() == 0
    assert (po.items[0].received_quantity, another.items[0].received_quantity) == (6, 0)
    assert w.InOrder.query.count() == w.StockTransaction.query.count() == 3


@pytest.mark.parametrize('message', [
    '如何把这张采购单生成入库单？', '不要把PO26110001生成采购入库单',
    '打开采购单的入库记录', '采购单转仓后的入库明细', '这张采购单生成入库单了吗？',
    'PO26110001 打开采购入库单', '查询采购单下推结果',
    '不要生成采购入库单 WX101 2件', '不要把PO26110001生成采购入库单 A001 2套',
])
def test_receipt_order_inquiries_are_not_instructions(query_case, message):
    from ai.documents.purchase_context import _ai_is_purchase_order_receive_request

    context = {'page_url': f'/purchase_order/{query_case[-1].id}'}
    assert not _ai_is_purchase_order_receive_request(message, context)
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        assert w._ai_try_text_document_response(message, context) is None
    assert not w.AIDocumentJob.query.count()


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('tail,quantity,unit', [
    ('M8螺母 500个', 500, '个'), ('润滑油 5公斤', 5, '公斤'), ('6204轴承 20套', 20, '套'),
])
def test_notice_keeps_each_quantity_and_unit(arrival, stream, tail, quantity, unit):
    client = _client(arrival[1])
    _, payload, _ = _confirmation(client, '明天发鑫达 6204轴承 100套，' + tail, stream)
    assert payload['document_type'] == 'in_order'
    assert [(r['quantity'], r['unit']) for r in payload['rows']] == [(100, '套'), (quantity, unit)]
    with w.app.app_context():
        assert not w.InOrder.query.count() and not w.StockTransaction.query.count()


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('action,direction,signed', [('盘盈', 'surplus', 2), ('盘亏', 'loss', -2)])
@pytest.mark.parametrize('reopen', [False, True])
def test_adjustment_kind_survives_confirmation(delivery, stream, action, direction, signed, reopen):
    client, _, mid, _ = delivery
    path, payload, _ = _confirmation(client, f'主仓 {action} WX101 2件', stream)
    assert payload['adjustment_type'] == direction
    if reopen:
        path = client.post(f"/ai/document_jobs/{payload['document_job_id']}/confirm").location
    page = client.get(path)
    assert page.status_code == 200 and f'value="{direction}" selected' in page.text
    assert client.post(path, data=_line(mid)).status_code == 302
    with w.app.app_context():
        order = w.AdjustmentOrder.query.one()
        assert (order.status, order.adjustment_type, order.items[0].quantity) == ('pending', direction, signed)
        assert w.db.session.get(w.Material, mid).stock == 12 and w.StockTransaction.query.count() == 1


@pytest.mark.parametrize('instruction', ['调整', '盘盈还是盘亏'])
def test_uncertain_adjustment_requires_explicit_choice(delivery, instruction):
    client, _, mid, _ = delivery
    url, _, _ = _confirmation(client, f'主仓 {instruction} WX101 2件')
    refused = client.post(url, data=_line(mid))
    assert refused.status_code == 400 and '方向' in refused.text
    with w.app.app_context():
        assert w.AdjustmentOrder.query.count() == 0
    assert client.post(url, data={**_line(mid), 'adjustment_type': 'surplus'}).status_code == 302
    with w.app.app_context():
        assert w.AdjustmentOrder.query.one().items[0].quantity == 2
        assert w.StockTransaction.query.count() == 1


@pytest.mark.parametrize('field,value', [('quantity_1', ''), ('quantity_1', '0'), ('material_id_1', '')])
def test_confirmed_material_rows_cannot_silently_drop_a_selected_row(delivery, field, value):
    client, _, mid, _ = delivery
    url, _, _ = _confirmation(client, '明天发合成供应商 WX101 合成滚针轴承 10 件，WX101 合成滚针轴承 20 件')
    form = dict(_line(mid, '10'), row_count='2', use_row_1='1', material_id_1=str(mid), quantity_1='20',
                inbound_business_type='purchase_in', header_supplier='合成供应商')
    form[field] = value
    result = client.post(url, data=form)
    assert result.status_code == 400 and '第 2 行' in result.text
    with w.app.app_context():
        assert not w.InOrder.query.count() and not w.AIDraftIdempotency.query.count()
        assert w.StockTransaction.query.count() == 1 and w.db.session.get(w.Material, mid).stock == 12
    del form['use_row_1']
    assert client.post(url, data=form).status_code == 302
    with w.app.app_context():
        assert w.InOrderItem.query.one().quantity == 10


@pytest.mark.parametrize('length', [1, 500, 525])
def test_find_same_content_draft_checks_the_whole_notice(arrival, length):
    text = '明天发鑫达 6204轴承 100套，备注：' + '甲' * length
    form = dict(_line(arrival[3], '100'), inbound_business_type='purchase_in', header_supplier='鑫达')
    for repeat in (False, True):
        client = _client(arrival[1])
        url, _, response = _confirmation(client, text)
        assert any('查看原草稿' in a['label'] for a in response['actions']) == repeat
        assert client.post(url, data=form).status_code == (200 if repeat else 302)
        with w.app.app_context():
            assert w.InOrder.query.count() == 1 and not w.StockTransaction.query.count()
    _, _, different = _confirmation(_client(arrival[1]), text + '乙')
    assert not any('查看原草稿' in a['label'] for a in different['actions'])
    assert client.post(url, data={**form, 'confirm_new_arrival': '1'}).status_code == 302
    with w.app.app_context():
        assert w.InOrder.query.count() == 2 and not w.StockTransaction.query.count()


def test_retry_never_submits_truncated_summary_as_complete_notice(arrival):
    client = _client(arrival[1])
    _, payload, _ = _confirmation(client, '明天发鑫达 6204轴承 100套，备注：' + '甲' * 500 + '，M8螺母 500个')
    job_id = payload['document_job_id']
    assert len(payload['rows']) == 2
    response = client.post(f'/ai/document_jobs/{job_id}/retry', follow_redirects=True)
    assert '摘要不完整' in response.text
    assert f'/ai/document_jobs/{job_id}/retry' not in response.text
    assert f'/ai/document_jobs/{job_id}/confirm' in response.text
    with w.app.app_context():
        job = w.AIDocumentJob.query.one()
        assert len(job.items) == 2 and len(job.source_text_summary) == 500
        assert not w.InOrder.query.count() and not w.StockTransaction.query.count()


def test_reopened_confirmation_checks_original_notice_digest(arrival):
    text = '明天发鑫达 6204轴承 100套，备注：' + '甲' * 525
    form = dict(_line(arrival[3], '100'), inbound_business_type='purchase_in', header_supplier='鑫达')
    for index, content in enumerate((text, text, text + '乙')):
        client = _client(arrival[1])
        _, payload, _ = _confirmation(client, content)
        renewed = client.post(f"/ai/document_jobs/{payload['document_job_id']}/confirm")
        response = client.post(renewed.location, data=form)
        assert response.status_code == (200 if index == 1 else 302)
        with w.app.app_context():
            assert w.InOrder.query.count() == (2 if index == 2 else 1)
            assert not w.StockTransaction.query.count()


@pytest.mark.parametrize('role', ['admin', 'warehouse', 'purchase'])
@pytest.mark.parametrize('kind', ['purchase_in', 'other_in'])
def test_actual_inbound_kind_rechecks_permissions_before_creation(arrival, role, kind):
    with w.app.app_context():
        user = w.db.session.get(w.User, arrival[2])
        user.role = role
        w.db.session.commit()
        client = _client(user.get_id())
    url, _, _ = _confirmation(client, '明天发鑫达 6204轴承 100套')
    page = client.get(url)
    form = dict(_line(arrival[3], '100'), inbound_business_type=kind, header_supplier='鑫达')
    result = client.post(url, data=form)
    with w.app.app_context():
        assert not w.StockTransaction.query.count()
        if role == 'purchase':
            assert 'value="other_in"' not in page.text
            assert result.status_code in (200, 403) and '权限' in result.text
            assert not w.InOrder.query.count() and not w.AIDraftIdempotency.query.count()
        else:
            assert 'value="other_in"' in page.text
            assert result.status_code == 302
            order = w.InOrder.query.one()
            assert order.status == 'pending'
            assert order.business_type == ('采购入库' if kind == 'purchase_in' else '其他入库')


@pytest.mark.parametrize('kind', ['purchase_in', 'other_in'])
@pytest.mark.parametrize('switch,value', [
    ('ai_feature_rollout_mode', 'off'), ('ai_feature_global_enabled', '0'), ('ai_feature_drafts_enabled', '0'),
])
def test_inbound_draft_allowed_rechecks_switches_before_writes(delivery, kind, switch, value):
    _, uid, mid, _ = delivery
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, uid))
        material = w.db.session.get(w.Material, mid)
        order = w.PurchaseOrder(order_no='PO26110122', date=date.today(), status='pending',
                                supplier_id=material.supplier_id)
        order.items.append(w.PurchaseOrderItem(material_id=mid, quantity=8, received_quantity=0, price=1))
        w.db.session.add(order)
        w.db.session.commit()
        capability = 'in_order_draft' if kind == 'other_in' else 'purchase_receive_draft'
        assert w._ai_capability_allowed(capability)
        w.set_system_setting(switch, value)
        w.db.session.commit()
        assert not w._ai_capability_allowed(capability)
        draft, error = w._ai_create_confirmed_document_draft(
            'in_order', [{'material_id': mid, 'quantity': 2}], source_text='送货到主仓',
            source_purchase_order_id=order.id if kind == 'purchase_in' else None,
            inbound_business_type=kind, confirmation_token='disabled-after-review',
        )
        assert draft is None and '权限' in error
        assert not w.InOrder.query.count() and not w.AIDraftIdempotency.query.count()
        assert order.items[0].received_quantity == 0
        assert material.stock == 12 and w.StockTransaction.query.count() == 1


def test_purchase_actor_can_confirm_the_specified_order_once(delivery):
    _, uid, mid, _ = delivery
    with w.app.app_context():
        actor = w.db.session.get(w.User, uid)
        actor.role = 'purchase'
        order = w.PurchaseOrder(order_no='PO26110122', date=date.today(), status='pending',
                                supplier_id=w.db.session.get(w.Material, mid).supplier_id)
        order.items.append(w.PurchaseOrderItem(material_id=mid, quantity=8, received_quantity=0, price=1))
        w.db.session.add(order)
        w.db.session.commit()
        client, order_id, line_id = _client(actor.get_id()), order.id, order.items[0].id
    path, payload, _ = _confirmation(client, '把PO26110122生成采购入库单')
    assert payload['source_purchase_order_id'] == order_id
    form = dict(_line(mid, '2'), inbound_business_type='purchase_in', header_supplier='合成供应商')
    response = client.post(path, data=form)
    assert response.status_code == 302 and response.location.startswith('/in_order/')
    assert client.post(path, data=form).location == response.location
    with w.app.app_context():
        draft = w.InOrder.query.one()
        assert (draft.operator_id, draft.status, draft.source_purchase_order_id) == (uid, 'pending', order_id)
        assert [(line.source_purchase_order_item_id, line.quantity) for line in draft.items] == [(line_id, 2)]
        assert w.db.session.get(w.PurchaseOrderItem, line_id).received_quantity == 2
        assert w.db.session.get(w.Material, mid).stock == 12 and w.StockTransaction.query.count() == 1


@pytest.mark.parametrize('wechat', [False, True])
def test_wechat_document_from_vision_json_preserves_low_confidence(arrival, wechat):
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, arrival[0]))
        doc = dict(document_type='in_order', supplier='鑫达', source_text='明天发鑫达 6204轴承 100套',
                   items=[dict(name='轴承', spec='6204', quantity=100, unit='套', confidence=0.31,
                               raw_text='6204轴承 100套')])
        if wechat:
            doc = w._ai_try_wechat_document_from_vision_json(doc, '识别送货单')
        body = w._ai_create_draft_from_extracted(doc, source='vision').get_json()
        job = w.AIDocumentJob.query.one()
        assert '置信度偏低' in body['reply']
        assert json.loads(job.low_confidence_fields) == ['material_id', 'quantity']
        assert [(i.confidence, i.raw_text, i.unit) for i in job.items] == [(0.31, '6204轴承 100套', '套')]
        assert not w.InOrder.query.count() and not w.StockTransaction.query.count()


@pytest.mark.parametrize('raw_lines', [False, True])
def test_vision_keeps_split_specs_quantities_and_low_confidence_when_an_item_is_unknown(arrival, raw_lines):
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, arrival[0]))
        items = [
            dict(name='轴承', spec='6204', quantity=100, unit='套', confidence=0.31),
            dict(name='螺母', spec='M8', quantity=20, unit='个', score=99),
        ]
        if raw_lines:
            items[0]['raw_text'] = '6204轴承 100套'
            items[1]['raw_text'] = 'M8螺母 20个'
        doc = w._ai_try_wechat_document_from_vision_json({
            'source_text': '明天发鑫达 6204轴承 100套，M8螺母 20个', 'items': items,
        }, '识别送货单')
        assert [(r['spec'], r['quantity'], r['unit'], r.get('confidence')) for r in doc['items']] == [
            ('6204', 100, '套', 0.31), ('M8', 20, '个', 0.99),
        ]
        body = w._ai_create_draft_from_extracted(doc, source='vision').get_json()
        assert '置信度偏低' in body['reply'] and '未匹配' in body['reply']
        job = w.AIDocumentJob.query.one()
        assert json.loads(job.low_confidence_fields) == ['material_id', 'quantity']
        assert len(job.items) == 2 and not w.InOrder.query.count() and not w.StockTransaction.query.count()


@pytest.mark.parametrize('name,spec,blank,code', [
    ('合成云杉代称', '6204', False, 'A001'), ('合成云杉代称', '6205', False, None),
    ('轴承', '', False, None), ('轴承', '6205', False, 'A004'), ('轴承', '', True, None),
])
def test_material_match_one_checks_alias_and_empty_spec(query_case, name, spec, blank, code):
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        _ai_learn_material_alias('合成云杉代称', query_case[4].id)
        if blank:
            w.db.session.add(w.Material(code='A099', name='轴承', spec='', unit_id=query_case[4].unit_id))
        w.db.session.commit()
        payload = _ai_confirmation_payload({'document_type': 'in_order',
                                            'items': [dict(name=name, spec=spec, quantity=2, unit='套')]})
        row, = payload['rows']
        if code:
            assert (row['match_status'], row['code'], row['spec']) == ('matched', code, spec)
        else:
            assert row['match_status'] == 'unmatched' and row['material_id'] is None
            assert '选择' in row['reason']
        assert w.InOrder.query.count() == w.StockTransaction.query.count() == 3
