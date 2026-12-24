"""第一阶段操作提示，使用原始 HTTP 写入口和隔离测试库。"""
from io import BytesIO

import app as w
from bs4 import BeautifulSoup
from openpyxl import load_workbook
from tests.test_engineering_chain_20261213 import _case, _release, _stock, _reject
from tests.test_flow_chain_20261214 import _masters, _balances
from tests.test_purchase_push_reservation_concurrency import purchase_race
from tests.test_project_equipment_http import engineering_case, receipt_case, _post


def _page(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return BeautifulSoup(response.data, 'html.parser', from_encoding='utf8')


def _guide(client, wid):
    page = _page(client, f'/work_order/{wid}')
    node = page.select_one('#woFinishGuide')
    assert node and page.select_one('#woFinishedError[role=alert]')
    return ' '.join(node.stripped_strings)


def test_finish_guide_drafts_and_sibling(engineering_case):
    client, root, body, ids = _case(engineering_case, 2)
    mid = engineering_case[1][3]
    _stock(engineering_case[1])
    assert '下达' in _guide(client, ids[0])
    _release(client, ids)
    assert '没有实际净领料' in _guide(client, ids[0])
    assert '总表' in _guide(client, ids[1])
    _post(client, root + f'/save?work_order={ids[1]}', dict(mode='replace', items=[dict(code='RETRY', quantity=5)]), 'second')

    def issue(qty, key):
        doc = _post(client, root + '/requisition', dict(body, items=[dict(material_id=mid, quantity=qty)]), key)
        return f"/requisition/{doc['id']}"

    first = issue(1, 'first')
    assert '没有实际净领料' in _guide(client, ids[0])
    _post(client, first + '/complete', {}, 'issued')
    finish = f'/work_order/{ids[0]}/create_finished_in'
    for qty, free in [(0, 5), (3, 2), (5, 0)]:
        if qty:
            draft = issue(qty, f'draft{qty}')
        guide = _guide(client, ids[0])
        assert '尚需领料 5' in guide and f'领料草稿 {qty}' in guide
        assert f'可新增领料 {free}' in guide and '最后' in guide and '分批' in guide
        assert '领料草稿 0' in _guide(client, ids[1])
        if qty == 3:
            _post(client, draft + '/delete', {}, 'delete')
        _reject(client, finish, {'quantity': 2}, f'blocked{qty}', '领齐')
    _post(client, draft + '/complete', {}, 'posted')
    assert '已领齐' in _guide(client, ids[0])
    _reject(client, f'/work_order/{ids[1]}/create_finished_in', {'quantity': 1}, 'sibling', '领料')
    _post(client, draft + '/revert', {}, 'undo')
    assert '领料草稿 5' in _guide(client, ids[0])
    _post(client, finish, {'quantity': 1}, 'partial')
    assert '入库草稿占用 1' in _guide(client, ids[0])
    _reject(client, finish, {'quantity': 2}, 'excess', '超过')


def test_same_work_concurrent_drafts(purchase_race):
    """两个独立仓管同时为同一张工单请求最后 6 件，只能留一张待办。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    users, wh, _, _ = purchase_race
    editor = w.User(username='ux-planner', role='admin', password_hash='unused', must_change_password=False)
    project = w.Contract(contract_no='ENGINEERING-SYN', project_name='合成并发工程')
    customer = w.Customer(code='ENG-C', name='并发客户')
    raw = w.Material(code='RETRY', name='并发用料', unit=w.Unit(code='UX', name='件'))
    w.db.session.add_all([editor, project, customer, raw])
    w.db.session.commit()
    keys = project.id, customer.id, wh, raw.id
    actors = []
    for uid in [editor.id, *users]:
        actor = w.app.test_client()
        with actor.session_transaction() as session:
            session['_user_id'] = str(uid)
            session['_fresh'] = True
        actors.append(actor)
    w.db.session.remove()
    client, root, body, ids = _case((actors[0], keys))
    _release(client, ids)
    receipt = _post(client, '/in_order/add', dict(business_type='其他入库', warehouse_id=wh,
                    items=[dict(code='RETRY', quantity=6, price=1)]), 'ux-start')
    _post(client, f"/in_order/{receipt['id']}/complete", {}, 'ux-start-done')
    w.db.session.remove()
    gate = Barrier(2)

    def send(index):
        gate.wait(timeout=10)
        response = actors[index].post(root + '/requisition', json=body,
                                      headers={'X-Idempotency-Key': f'ux-race-{index}'})
        return response.status_code, response.json

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(send, (1, 2)))
    assert sum(code == 200 and result['status'] == 'success' for code, result in outcomes) == 1, outcomes
    assert all(code in (200, 400, 409, 423) for code, _ in outcomes), outcomes
    w.db.session.remove()
    assert w.ProductionRequisition.query.filter_by(status='pending').count() == 1
    for actor in actors[1:]:
        # purchase_race holds its own app context. Each browser needs a fresh login scope.
        with w.app.app_context():
            text = _guide(actor, ids[0])
            assert '领料草稿 6' in text and '可新增领料 0' in text
    assert _balances(keys[3])[wh] == 6


def test_project_shortage_guide(engineering_case):
    client, root, body, ids = _case(engineering_case)
    _stock(engineering_case[1])
    _release(client, ids)
    _, other = _masters(engineering_case[1])
    for wh, stock in [(other, 0), (body['warehouse_id'], 6)]:
        data = client.get(f"{root}/shortage?work_order={ids[0]}&warehouse_id={wh}").json
        row = data['rows'][0]
        assert row['on_hand'] == stock and row['still_needed'] == 6
        assert row['requestable'] == 6 - stock and row['available_to_issue'] == 6
        assert ('请购' if not stock else '领料') in row['next_step']


def test_paper_and_work_entry(engineering_case):
    client, _ = engineering_case
    assert '普通领料（纸单）' in _page(client, '/').get_text()
    assert '普通领料' in _page(client, '/out_order').get_text()
    assert '无需工单' in _page(client, '/out_order/add').get_text()
    assert '纸单' in _page(client, '/requisition').get_text()


def test_home_scope(engineering_case):
    client, _ = engineering_case
    page = _page(client, '/')
    assert '全部物料档案' in page.get_text()
    assert '不按仓库筛选' in page.get_text()


def test_two_paper_seven_work_report_rows(engineering_case):
    client, root, body, ids = _case(engineering_case)
    _release(client, ids)
    _, _, wh, mid = engineering_case[1]
    vendor, other = _masters(engineering_case[1])
    rec = _post(client, '/in_order/add', dict(business_type='采购入库', supplier_id=vendor,
                warehouse_id=wh, items=[dict(code='RETRY', quantity=20, price=1)]), 'supply')
    _post(client, f"/in_order/{rec['id']}/complete", {}, 'received')
    for i in range(2):
        doc = _post(client, '/out_order/add', dict(business_type='领料单', warehouse_id=wh,
                    purpose=f'部门{i}', items=[dict(code='RETRY', quantity=i+1, price=1)]), f'paper{i}')
        _post(client, f"/out_order/{doc['id']}/complete", {}, f'done{i}')
    for i in range(7):
        item = dict(material_id=mid, quantity=(i + 1) / 10)
        doc = _post(client, root + '/requisition', dict(body, items=[item]), f'pick{i}')
        _post(client, f"/requisition/{doc['id']}/complete", {}, f'post{i}')
    assert round(_balances(mid)[wh], 2) == 14.2
    for typ, expected in [('out_detail', 2), ('all_outbound_detail', 9), ('requisition_detail', 2), ('requisition', 7)]:
        params = dict(warehouse_id=wh, page_size=2)
        if typ == 'out_detail':
            params['business_type'] = 'all'
        api = '/report/api/' + typ
        data = client.get(api, query_string=params).json
        assert data['total'] == expected, (typ, data)
        rows = list(data['data'])
        for i in range(2, data['total_pages'] + 1):
            part = client.get(api, query_string=dict(params, page=i)).json
            assert part['summary'] == data['summary']
            rows.extend(part['data'])
        assert len(rows) == expected
        blob = client.get(api, query_string=dict(params, export='excel')).data
        assert len(list(load_workbook(BytesIO(blob), read_only=True).active.values)) == expected + 1
        preview = _page(client, f'/report/{typ}/print_preview?' + '&'.join(f'{k}={v}' for k,v in params.items()))
        assert len(preview.select('tbody tr')) == expected + 1
    legacy = _page(client, '/report/view/out_detail').get_text()
    combined = _page(client, '/report/view/all_outbound_detail').get_text()
    assert '仅本表' in legacy and '含工单领料' in combined
    assert '「出库明细表」' in legacy and '默认全部仓库' in combined
    assert '「工单用料分析表」' in _page(client, '/report/view/requisition').get_text()


def test_mobile_tasks(engineering_case):
    client, _ = engineering_case
    page = _page(client, '/mobile')
    for mode in ['in', 'out', 'query']:
        assert page.select_one(f'.h5-home button.h5-function-card[type=button][data-scan-tab="{mode}"]')
        assert len(page.select(f'a[data-mobile-tab="{mode}"][href*="mode={mode}"]')) == 1


def test_mobile_scan_order(engineering_case):
    client, _ = engineering_case
    for mode in ('in', 'out'):
        form = _page(client, '/mobile/scan?mode='+mode).select_one('#scanForm')
        controls = [x['id'] for x in form.select('[id]')]
        assert controls.index('batchMode') < controls.index('submitBtn') < controls.index('remarkInput')
        assert form.select_one('#warehouseInput[required]')
    for mode in ('in', 'out', 'query', 'check'):
        page = _page(client, '/mobile/scan?mode=' + mode)
        assert page.select_one('a.mobile-app-download')
