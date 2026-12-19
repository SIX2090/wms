"""业务专页、今日领料和工作台明细必须保持入口范围。"""
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit, parse_qs

import pytest
from flask_login import login_user
from bs4 import BeautifulSoup
import app as w
from tests.document_revision_client import document_post
from tests.test_ai_text_query_regressions import ask, query_case


def page(client, path):
    response = client.get(path)
    assert response.status_code == 200, (path, response.status_code)
    return BeautifulSoup(response.get_data(as_text=True), 'html.parser')


def outbound(case, number, kind, lines=1, state='completed', days=0, wh=2):
    order = w.OutOrder(order_no=number, business_type=kind, status=state,
                       date=date.today()+timedelta(days=days), warehouse=case[wh].name)
    w.db.session.add(order)
    w.db.session.flush()
    for i in range(lines):
        w.db.session.add(w.OutOrderItem(out_order_id=order.id, material_id=case[4].id,
                                        quantity=i+1, price=1, amount=i+1))
    w.db.session.commit()
    return order


def test_dedicated_pages(query_case):
    client = query_case[0]
    for suffix, kind in [('', '领料单'), ('?type=sale', '销售出库'),
                         ('?type=purchase_return', '采购退货出库'), ('?type=other_out', '其他出库')]:
        doc = page(client, '/out_order'+suffix)
        assert not doc.select('#outOrderTypeTabs')
        form = page(client, '/out_order/add'+suffix)
        assert form.select_one('[name="business_type"][readonly]')['value'] == kind
    assert doc.select_one('a[href^="/out_order?type=purchase_return"]')
    empty = page(client, '/in_order?type=sales_return')
    assert len(empty.select('a[href="/in_order/add?type=sales_return"]')) >= 2
    assert not any('新增采购入库' in a.text for a in empty.select('a'))


def test_inbound_lock(query_case):
    client = query_case[0]
    for kind in ('采购入库', '产品入库', '其他入库', '销售退货入库'):
        order = w.InOrder(order_no='TEST-'+kind, status='pending', date=date.today(),
                          business_type=kind, warehouse=query_case[2].name)
        w.db.session.add(order)
        w.db.session.commit()
        doc = page(client, f'/in_order/{order.id}')
        assert bool(doc.select('[data-bs-target="#editHeaderModal"]')) == (kind != '销售退货入库')
        if kind != '销售退货入库':
            assert doc.select_one('#editHeaderForm [name="business_type"][readonly]')['value'] == kind
        for route in (f'/in_order/{order.id}/update', '/in_order/add'):
            data = dict(date=date.today().isoformat(), order_id=order.id, warehouse=order.warehouse,
                        business_type='其他入库' if kind!='其他入库' else '采购入库')
            result = document_post(client, route, json=data)
            assert result.status_code == 409 and any(k in result.get_json()['msg'] for k in ('入库来源', '销售退货')), result.get_json()
            w.db.session.expire_all()
            assert order.business_type == kind


def test_outbound_lock(query_case):
    order = outbound(query_case, 'LOCK', '领料单', state='pending')
    response = document_post(query_case[0], '/out_order/add', json=dict(order_id=order.id, business_type='其他出库',
        date=date.today().isoformat(), warehouse=order.warehouse, customer='测试',
        items=[dict(material_id=query_case[4].id, code=query_case[4].code, material_code=query_case[4].code, quantity=1, price=1)]))
    assert response.status_code == 409 and '业务类型' in response.get_json()['msg'], response.get_json()
    w.db.session.expire_all()
    assert order.business_type == '领料单'


@pytest.mark.parametrize('stream', [False, True])
def test_today_issued_response_scope(query_case, stream):
    outbound(query_case, 'FIRST', 'Android扫码出库', wh=3)
    outbound(query_case, 'LARGE', '领料单', 18)
    outbound(query_case, 'SOLD', '销售出库')
    outbound(query_case, 'RETURN', '采购退货出库')
    outbound(query_case, 'OTHER', '其他出库')
    outbound(query_case, 'EARLY', '领料单', days=-1)
    outbound(query_case, 'DRAFT', '领料单', state='pending')
    result = ask(query_case, '今天领了什么？', stream)
    assert '2 张' in result['reply'] and '19 行' in result['reply'], result
    assert len(result['cards']) == 19
    assert 'FIRST' in str(result['cards']) and 'LARGE' in str(result['cards'])
    assert len(result['actions']) == 2
    for action in result['actions']:
        link = urlsplit(action['url'])
        q = parse_qs(link.query)
        assert link.path == '/out_order' and q['status'] == ['completed']
        assert q['date_start'] == q['date_end'] == [date.today().isoformat()]
        html = page(query_case[0], action['url']).select_one('tbody').text
        assert ('FIRST' if q['warehouse_id']==[str(query_case[3].id)] else 'LARGE') in html
        assert all(n not in html for n in ('EARLY','DRAFT','SOLD','OTHER','RETURN'))
    for text, number in [('原料仓A领料有哪些物料','LARGE'),('销售出库有哪些','SOLD'),
                         ('采购退货有哪些','RETURN'),('其他出库几张','OTHER')]:
        data = ask(query_case, '今天'+text, stream)
        assert '1 张' in data['reply'] and number in str(data['cards']), data
    assert '5 张' in ask(query_case, '今日出库明细', stream)['reply']
    colloquial = ask(query_case, '今天出了多少材料？', stream)
    assert '5 张' in colloquial['reply'] and '数量合计' in colloquial['reply']
    assert all(n not in str(colloquial['cards']) for n in ('EARLY','DRAFT'))


def test_workbench_scope(query_case):
    client = query_case[0]
    outbound(query_case, 'PAST', '领料单', state='pending', days=-1)
    for i in range(22):
        outbound(query_case, f'WAIT{i:02}', '销售出库' if i%2 else '领料单', state='pending')
    for role, api, size in [('warehouse','warehouse',3),('purchase','purchase_followup',7),('sales','sales_followup',7)]:
        result = client.get('/api/ai/'+api+'_workbench').get_json()['workbench']
        for section in result['sections'][:size]:
            path = '/ai/'+role+'_workbench?section='+section['key']
            assert section['jump_url'] == path
            doc = page(client, path)
            assert section['title'] in doc.h1.text
            if section['key']=='today_outbound_pending':
                assert section['count']==22 and len(section['items'])==5
                rows = doc.select('tbody tr') + page(client, path+'&page=2').select('tbody tr')
                assert len(rows)==22 and {r.select_one('a').text.strip() for r in rows}=={f'WAIT{i:02}' for i in range(22)}
        assert client.get('/ai/'+role+'_workbench?section=not_a_queue').status_code==404


def test_other_in_report(query_case):
    doc = page(query_case[0], '/report/view/in_detail?scope=other_in&business_type=采购入库')
    assert doc.select_one('#business_type[readonly]')['value'] == '其他入库'
    assert page(query_case[0], '/report/view/in_detail').select_one('select#business_type')
    with w.app.test_request_context(f'/?warehouse_id={query_case[2].id}&scope=other_in&business_type=采购入库'):
        assert w._build_report_filters(report_type='in_detail')['business_type'] == '其他入库'


def test_delivery_queues(query_case):
    client, user, _, _, material, _, supplier, po = query_case
    job = w.AIDocumentJob(user_id=user.id, source='text', supplier=supplier.name,
                          document_type='delivery_note', status='recognized')
    w.db.session.add(job)
    w.db.session.flush()
    w.db.session.add(w.AIDocumentItem(job_id=job.id, code=material.code, name=material.name, quantity=1))
    w.db.session.commit()
    path = '/ai/purchase_workbench?section='
    link = f'a[href="/ai/document_jobs/{job.id}"]'
    assert page(client, path+'unlinked_notices').select_one(link)
    assert not page(client, path+'multi_order_candidates').select_one(link)
    second = w.PurchaseOrder(order_no='OPEN2', supplier_id=supplier.id, date=date.today(), status='pending')
    w.db.session.add(second)
    w.db.session.flush()
    w.db.session.add(w.PurchaseOrderItem(purchase_order_id=second.id, material_id=material.id,
                                        quantity=2, price=1, amount=2))
    w.db.session.commit()
    assert page(client, path+'multi_order_candidates').select_one(link)
    job.source_purchase_order_id = po.id
    w.db.session.commit()
    assert not page(client, path+'multi_order_candidates').select_one(link)
    assert not page(client, path+'unlinked_notices').select_one(link)


def test_today_issued_response_voice_and_local(query_case, monkeypatch):
    outbound(query_case, 'VOICE', '领料单')
    outbound(query_case, 'EXCLUDED', '其他出库')
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        monkeypatch.setattr(w, '_ai_try_local_skills', lambda msg: (None, ''))
        local = w._ai_rule_based_response('今天领了什么').get_json()
        assert 'VOICE' in str(local['cards']) and 'EXCLUDED' not in str(local['cards'])
    w.db.session.add(w.ApiToken(token='synthetic-out-scope', user_id=query_case[1].id,
                                expires_at=datetime.now() + timedelta(hours=1), revoked=False))
    w.db.session.commit()
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda text: {'intent':'today_issued_materials','params':{}})
    response = w.app.test_client().post('/api/mobile/voice_intent', json={'text':'今天领料有哪些'},
                                       headers={'Authorization':'Bearer synthetic-out-scope'})
    assert response.status_code == 200
    data = response.get_json()['data']
    assert data['action'] == 'reply'
    assert 'VOICE' in str(data['cards']) and 'EXCLUDED' not in str(data['cards'])


def test_followup_pages(query_case):
    client, _, wa, _, _, _, supplier, _ = query_case
    customer = w.Customer(code='C-TEST', name='测试客户')
    w.db.session.add(customer)
    w.db.session.flush()
    for i in range(23):
        po = w.PurchaseOrder(order_no=f'PO-SCOPE-{i}', supplier_id=supplier.id,
                             status='pending', expected_date=date.today()-timedelta(days=1))
        po.items.append(w.PurchaseOrderItem(material_id=query_case[4].id, quantity=1, price=1, amount=1))
        w.db.session.add(po)
        w.db.session.add(w.SalesOrder(order_no=f'SO-SCOPE-{i}', customer_id=customer.id,
            status='confirmed', warehouse_id=wa.id, shipment_status='pending', delivery_date=date.today()))
    w.db.session.commit()
    for role, key, prefix in [('sales','pending_shipment','SO'), ('purchase','delayed_arrival','PO')]:
        path = f'/ai/{role}_workbench?section={key}'
        rows = page(client, path).select('tbody tr') + page(client, path+'&page=2').select('tbody tr')
        assert len(rows) == 23
        assert {r.select_one('a').text.strip() for r in rows} == {f'{prefix}-SCOPE-{i}' for i in range(23)}
    grouped = page(client, '/ai/sales_workbench?section=merge_candidates')
    assert grouped.select_one('h1 .badge').text == '1'
    assert '23 笔订单' in grouped.select_one('tbody').text


def test_workbench_section_respects_rollout(query_case):
    client, user, *_ = query_case
    user.role = 'warehouse'
    w.set_system_setting('ai_feature_global_enabled', '1')
    w.set_system_setting('ai_feature_rollout_mode', 'allowlist')
    w.set_system_setting('ai_feature_allowed_user_ids', str(user.id + 99))
    w.db.session.commit()
    paths = ['/ai/warehouse_workbench?section=today_outbound_pending',
             '/ai/purchase_workbench?section=pending_arrival',
             '/ai/sales_workbench?section=pending_shipment']
    for path in paths:
        assert client.get(path).status_code == 403
    w.set_system_setting('ai_feature_allowed_user_ids', str(user.id))
    w.db.session.commit()
    for path in paths:
        assert client.get(path).status_code == 200


@pytest.mark.parametrize('stream', [False, True])
def test_named_picker_query_and_its_list_do_not_mix_other_workers(query_case, stream):
    order = outbound(query_case,'QA-EXACT-WORKER','领料单')
    order.picker = '林一'
    other = outbound(query_case,'QA-DIFFERENT-WORKER','领料单')
    other.picker = '林一备'
    other.status = 'completed'
    w.db.session.commit()
    for question in ('林一今天领了哪些材料？', '今天林一领了什么？'):
        result = ask(query_case,question,stream)
        assert '领料人「林一」' in result['reply'] and '1 张' in result['reply'],result
        assert 'QA-EXACT-WORKER' in str(result['cards']) and 'QA-DIFFERENT-WORKER' not in str(result['cards'])
        for action in result['actions']:
            assert parse_qs(urlsplit(action['url']).query)['picker_exact'] == ['1']
            html = page(query_case[0],action['url']).select_one('tbody').get_text()
            assert 'QA-DIFFERENT-WORKER' not in html
    unknown = ask(query_case,'今天吴陌生领了什么？',stream)
    assert not unknown['cards'] and '没有' in unknown['reply']
    for _ in range(2):
        w.db.session.add(w.Employee(name='林一'))
    w.db.session.commit()
    ambiguous = ask(query_case,'今天林一领了什么？',stream)
    assert not ambiguous['cards'] and '同名' in ambiguous['reply']
