"""采购交期分段、实收与 AI 各入口的同口径回归。"""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from flask_login import login_user

import app as w
from services.purchase_monitor import purchase_due_summary
from tests.document_revision_client import document_post
from tests.test_ai_text_query_regressions import ask, query_case
from tests.test_purchase_audit_batch2_20261203 import _create_po, env as purchase_env


def _split(case, *, posted=0, promised=4, days=1):
    _, _, wh, _, _, _, _, order = case
    order.expected_date = date.today() - timedelta(days=1)
    line = order.items[0]
    line.confirmed_receipt_date = date.today() + timedelta(days=days)
    line.confirmed_receipt_quantity = promised
    line.confirmed_receipt_base_qty = 0
    line.confirmed_warehouse_id = wh.id
    receipt = w.InOrder.query.filter_by(order_no='QA-IN-1').one()
    receipt.status = 'completed' if posted else 'pending'
    receipt.items[0].quantity = posted or 1
    line.received_quantity = receipt.items[0].quantity + 2  # 另有未完成入库草稿 2
    w.db.session.commit()
    return receipt


@pytest.mark.parametrize('posted', [0, 2])
@pytest.mark.parametrize('stream', [False, True])
def test_pending_purchase_lines(query_case, posted, stream):
    _split(query_case, posted=posted)
    order = query_case[-1]
    due = purchase_due_summary([order], date.today())[order.id]
    assert (due['overdue_quantity'], due['promised_quantity']) == (6, 4 - posted)
    overdue = ask(query_case, '逾期未到货的采购订单有哪些', stream)
    assert '待收6套' in str(overdue['cards'])
    upcoming = ask(query_case, '明天待收的采购单有哪些', stream)
    assert f'待收{4 - posted}套' in str(upcoming['cards'])
    full = ask(query_case, '待收采购订单有哪些', stream)
    assert '1 张待收采购订单，1 行物料' in full['reply']
    assert f'{10 - posted}套' in full['reply']
    assert len(full['cards']) == 2
    assert not ask(query_case, '明天成品仓B待收的采购单有哪些', stream)['cards']


def test_purchase_delivery_segments(query_case):
    _split(query_case)
    late, upcoming = w._ai_pf_query_delayed_arrival(), w._ai_pf_query_pending_arrival()
    assert late[0] == upcoming[0] == 1
    pair = [result[1][0]['extra'] for result in (late, upcoming)]
    assert [row['pending_receipt_qty'] for row in pair] == [6, 4]
    assert sum(row['remaining_to_push_qty'] for row in pair) == 7
    assert w._ai_pf_query_delayed_arrival(offset=1) == (1, [])
    assert w._ai_pf_query_short_delivery()[1][0]['extra']['shortage'] == 6
    followup, = w._ai_pf_query_supplier_followup_list()
    assert (followup['pending_count'], followup['delayed_count'], followup['short_delivery_count']) == (1, 1, 1)
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        text = w._ai_supplier_followup_response('合成供应商', force=True).get_json()['reply']
        assert '6套' in text and '4套' in text and '10套' not in text
        assert '覆盖 1 张' in text


@pytest.mark.parametrize('mode, late', [('replace', 7), ('terminate', 6)])
def test_return_after_partially_kept_promise(query_case, mode, late):
    receipt = _split(query_case, posted=2)
    src = receipt.items[0]
    out = w.OutOrder(order_no='R-1', warehouse=receipt.warehouse, date=date.today(), status='completed',
                     purchase_return_disposition=mode, business_type='采购退货出库')
    w.db.session.add(out)
    w.db.session.flush()
    w.db.session.add(w.OutOrderItem(out_order_id=out.id, material_id=src.material_id, source_in_order_item_id=src.id,
                                   quantity=1, price=1, amount=1))
    if mode == 'replace':
        query_case[-1].items[0].received_quantity -= 1
    w.db.session.commit()
    assert w._ai_pf_query_delayed_arrival()[1][0]['extra']['pending_receipt_qty'] == late
    assert w._ai_pf_query_pending_arrival()[1][0]['extra']['pending_receipt_qty'] == 2
    assert w._ai_pf_query_short_delivery()[1][0]['extra']['shortage'] == late
    assert f'待收{late}套' in str(ask(query_case, '逾期采购订单有哪些')['cards'])


def test_split_delivery_warehouse_and_reverse(purchase_env):
    module, client_for, ids = purchase_env
    buyer, store = client_for(ids['buyer_id']), client_for(ids['wh_user_id'])
    today = date.today()
    with module.app.app_context():
        oid, lid = _create_po(module, ids, 'PO-DUE-1', 10, expected_date=today - timedelta(days=1))
    path = f'/purchase_order/{oid}/lines/{lid}/change'
    payload = {'revision': 0, 'quantity': 10, 'receipt_date': (today + timedelta(days=1)).isoformat(),
               'warehouse_id': ids['wh_a_id'], 'confirmed_quantity': 4, 'reason': '分批确认'}
    assert document_post(buyer, path, json=payload).json['status'] == 'success'
    assert document_post(buyer, path, json=payload).status_code == 409
    receipt = store.post(f'/purchase_order/{oid}/create_in_order', json={
        'warehouse_id': ids['wh_b_id'], 'items': [{'item_id': lid, 'quantity': 2}],
    }).json
    assert receipt['status'] == 'success', receipt
    url = f"/in_order/{receipt['id']}"
    assert store.post(url + '/complete?force=1').json['status'] == 'success'
    with module.app.app_context():
        assert module._ai_pf_query_pending_arrival()[1][0]['extra']['pending_receipt_qty'] == 4
        assert module._ai_pf_query_delayed_arrival()[1][0]['extra']['pending_receipt_qty'] == 4
    assert store.post(url + '/revert').json['status'] == 'success'
    with module.app.app_context():
        assert module._ai_pf_query_delayed_arrival()[1][0]['extra']['pending_receipt_qty'] == 6
        assert module.get_purchase_in_transit(ids['mat_id']) == 10
        assert module.get_purchase_in_transit(ids['mat_id'], include_draft_as_pending=False) == 8
        wh_b = module.db.session.get(module.Warehouse, ids['wh_b_id'])
        assert module.get_warehouse_stock_quantities(wh_b).get(ids['mat_id'], 0) == 0


def test_supplier_profile_complete_totals(query_case):
    _, user, _, _, material, _, supplier, first = query_case
    first.expected_date = date.today() - timedelta(days=1)
    for index in range(11):
        order = w.PurchaseOrder(order_no=f'QA-OPEN-{index}', date=date.today(), status='pending',
                                supplier_id=supplier.id, total_amount=123.45,
                                expected_date=date.today() + timedelta(days=-1 if index < 9 else 1))
        order.items.append(w.PurchaseOrderItem(material_id=material.id, quantity=1, price=123.45, amount=123.45))
        w.db.session.add(order)
    w.set_system_setting('price_dimension_enabled', '0')
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(user)
        data = w._ai_supplier_profile_response('合成供应商', force=True).get_json()
        assert '未完成 12 张；逾期 10 张' in data['reply']
        assert '金额' not in str(data) and '123.45' not in str(data)
        assert len([c for c in data['cards'] if '未完成采购' in c['title']]) <= 8
    assert w._ai_pf_query_delayed_arrival(limit=2)[0] == 10


def test_supplier_last_posted_receipt(query_case):
    for order in w.InOrder.query.filter_by(status='completed'):
        order.date = date.today() - timedelta(days=1)
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        data = w._ai_supplier_profile_response('合成供应商', force=True).get_json()
        assert 'QA-IN-3' not in str(data)
        assert f'最近到货：{date.today() - timedelta(days=1)}' in data['reply']


def test_purchase_due_orders(query_case):
    from ai.patrol_scheduler import RULE_TYPE_OVERDUE_ORDER, _evaluate_rule
    from services.purchase_order_execution_report import _sql_paged_purchase_execution_report
    from services.supplier_purchase_report import _sql_paged_supplier_purchase_report

    _split(query_case, promised=10)
    models = {key: getattr(w, key) for key in (
        'Material', 'PurchaseOrder', 'InOrder', 'OutOrder', 'TransferOrder', 'InventoryCheck', 'AdjustmentOrder')}
    rule = SimpleNamespace(rule_type=RULE_TYPE_OVERDUE_ORDER, threshold_days=0)
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        filters = {'all_warehouses': True}
        assert _sql_paged_purchase_execution_report(filters)[1][0]['overdue_quantity'] == 0
        assert _sql_paged_supplier_purchase_report(filters)[1][0]['overdue_count'] == 0
        assert not _evaluate_rule(rule, w.db, models)
        bench = w._ai_purchase_workbench_response('采购工作台', force=True).get_json()
        assert '即将到货 PO26110001' in str(bench['cards'])
        profile = w._ai_supplier_profile_response('合成供应商', force=True).get_json()
        assert '逾期 0 张' in profile['reply']
        assert '风险' not in w._ai_stage4_supplier_performance_report()


def test_ai_due_mixed_units_and_pagination(query_case):
    _split(query_case, days=2)
    _, _, _, _, _, other, _, order = query_case
    unit = w.Unit(name='米', code='METRE')
    w.db.session.add(unit)
    w.db.session.flush()
    other.unit_id = unit.id
    for _ in range(21):
        w.db.session.add(w.PurchaseOrderItem(purchase_order_id=order.id, material_id=other.id,
                                            quantity=1.2345, price=1, amount=1.23))
    w.db.session.commit()
    full = ask(query_case, '待收采购订单有哪些')
    assert '1 张待收采购订单，22 行物料' in full['reply']
    assert '10套' in full['reply'] and '25.9245米' in full['reply']
    assert len(full['cards']) == 20 and '前20' in full['reply']
    count, delayed = w._ai_pf_query_delayed_arrival()
    assert count == 1 and len(delayed) == 1
    assert 'pending_receipt_qty' not in delayed[0]['extra']


def test_both_segments_overdue_once(query_case):
    _split(query_case, days=-2)
    item, = w._ai_pf_query_supplier_followup_list()
    assert item['delayed_count'] == item['short_delivery_count'] == 1
    count, rows = w._ai_pf_query_delayed_arrival()
    assert count == 1 and rows[0]['extra']['pending_receipt_qty'] == 10
    assert rows[0]['extra']['remaining_to_push_qty'] == 7
    notes = ask(query_case, '逾期采购订单有哪些')
    assert '1 张待收采购订单，1 行物料' in notes['reply']
    assert len(notes['cards']) == 2 and '待收4套' in str(notes) and '待收6套' in str(notes)


def test_project_partial_promise(query_case):
    from models.documents import ProjectBOMRevision
    from services.project_bom_supply import _purchase_coverage

    _split(query_case)
    _, user, wh, other, material, _, _, order = query_case
    contract = w.Contract(contract_no='PROJECT-DUE', project_name='工程分批到货')
    request = w.PurchaseRequest(request_no='PR-DUE', status='approved')
    w.db.session.add_all([contract, request])
    w.db.session.flush()
    rev = ProjectBOMRevision(contract_id=contract.id, number=1, operator_id=user.id)
    w.db.session.add(rev)
    w.db.session.flush()
    line = w.PurchaseRequestItem(purchase_request_id=request.id, project_bom_revision_id=rev.id,
                                 project_warehouse_id=wh.id, material_id=material.id, quantity=10)
    w.db.session.add(line)
    w.db.session.flush()
    order.items[0].purchase_request_item_id = line.id
    w.db.session.commit()
    today = date.today()
    late = _purchase_coverage(rev, wh, today)[material.id]
    assert (late['overdue'], late['unconfirmed'], late['inbound']) == (6, 6, 0)
    tomorrow = today + timedelta(days=1)
    assert _purchase_coverage(rev, wh, tomorrow)[material.id]['inbound'] == 4
    assert _purchase_coverage(rev, other, tomorrow)[material.id]['inbound'] == 0


def test_price_risk_count_before_card_limit(query_case):
    _, user, _, _, _, _, supplier, _ = query_case
    materials = [w.Material(code=f'RISK-{i}', name='采购价格样本') for i in range(21)]
    w.db.session.add_all(materials)
    w.db.session.flush()
    for i, price in enumerate((1, 1, 2)):
        po = w.PurchaseOrder(order_no=f'RISK-PO-{i}', date=date.today(), supplier_id=supplier.id, status='completed')
        for material in materials:
            po.items.append(w.PurchaseOrderItem(material_id=material.id, quantity=1, price=price, amount=price))
        w.db.session.add(po)
    w.set_system_setting('price_dimension_enabled', '1')
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(user)
        data = w._ai_purchase_workbench_response('采购工作台', force=True).get_json()
        assert '采购价异常：21 项' in data['reply']
        assert len([c for c in data['cards'] if '采购价异常' in c['title']]) <= 5


def test_patrol_overdue_after_full_reschedule(query_case):
    from ai.patrol_scheduler import RULE_TYPE_OVERDUE_ORDER, _evaluate_rule
    models = {key: getattr(w, key) for key in (
        'Material', 'PurchaseOrder', 'InOrder', 'OutOrder', 'TransferOrder', 'InventoryCheck', 'AdjustmentOrder')}
    rule = SimpleNamespace(rule_type=RULE_TYPE_OVERDUE_ORDER, threshold_days=0)
    _split(query_case, promised=10)
    assert _evaluate_rule(rule, w.db, models) == []
    _split(query_case, promised=4)
    assert _evaluate_rule(rule, w.db, models)[0]['data_context']['order_ids'] == [query_case[-1].id]


@pytest.mark.parametrize('entry', ['stock_alerts', 'shortage_help'])
def test_ai_alerts_count_before_card_limit(query_case, entry):
    from ai.analysis.usage_help import _ai_stock_shortage_help_response

    w.set_system_setting('inventory_alert_enabled', '1')
    w.db.session.add_all([w.Material(code=f'LOW-{i}', name='合成样件', stock=0, min_stock=2)
                          for i in range(12)])
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        response = (_ai_stock_shortage_help_response('库存不足怎么办') if entry == 'shortage_help'
                    else w._ai_execute_intent('库存预警', {'intent': entry}))
        data = response.get_json()
        assert '低库存 12 项' in data['reply']
        assert len(data['cards']) == 8


def test_ai_locked_count_before_card_limit(query_case):
    from datetime import datetime
    from ai.analysis.admin_answers import _ai_user_permission_response

    until = datetime.now() + timedelta(days=1)
    w.db.session.add_all([w.User(username=f'SYNTH-{i}', role='user', password_hash='unusable-synthetic',
                                 locked_until=until) for i in range(12)])
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        data = _ai_user_permission_response('权限', force=True).get_json()
        assert '当前锁定账号：12 个' in data['reply']
        assert '存在 12 个锁定账号' in data['reply']
        assert data['reply'].count('SYNTH-') == 5


@pytest.mark.parametrize('entry', ['find_orders', 'pending_documents', 'read_query'])
def test_ai_document_count_before_card_limit(query_case, entry):
    from ai.read_queries import read_query_response

    w.db.session.add_all([w.InOrder(order_no=f'IN33001{i:02d}', status='pending', date=date.today(),
                                    warehouse=query_case[2].name) for i in range(12)])
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        if entry == 'read_query':
            exact = read_query_response('查询单据 IN33001').get_json()
            assert not exact['cards'] and '没有找到单据 IN33001' in exact['reply']
            data = read_query_response('按前缀查询单据 IN33001').get_json()
        elif entry == 'find_orders':
            intent = {'intent': entry, 'params': {'keyword': 'IN33001'}}
            exact = w._ai_execute_intent('IN33001', intent).get_json()
            assert not exact['cards'] and '没有找到相关单据' in exact['reply']
            data = w._ai_execute_intent('按前缀查询单据 IN33001', intent).get_json()
        else:
            data = w._ai_execute_intent('待处理单据', {'intent': entry}).get_json()
        if entry == 'pending_documents':
            assert '13 张待处理' in data['reply']
            assert len(data['cards']) == 3
        else:
            assert '12 张相关单据' in data['reply']
            assert len(data['cards']) == 8


def _seed_followup_parties(case, module):
    _, _, wh, _, material, *_ = case
    for i in range(21):
        if module == 'purchase':
            supplier = w.Supplier(code=f'CF-S-{i}', name=f'测试供方{i}')
            po = w.PurchaseOrder(order_no=f'CF-PO-{i}', status='pending', date=date.today(),
                                 expected_date=date.today(), supplier=supplier)
            po.items.append(w.PurchaseOrderItem(material_id=material.id, quantity=1, price=1, amount=1))
            w.db.session.add(po)
        else:
            customer = w.Customer(code=f'CF-C-{i}', name=f'测试客户{i}')
            w.db.session.add(customer)
            w.db.session.flush()
            order = w.SalesOrder(order_no=f'CF-SO-{i}', warehouse_id=wh.id, warehouse=wh.name,
                                 customer_id=customer.id, currency='CNY', status='confirmed',
                                 shipment_status='pending', delivery_date=date.today() + timedelta(days=1))
            w.db.session.add(w.SalesOrderItem(sales_order=order, material=material, quantity=1, price=2))
    w.db.session.commit()


def test_ai_sales_followup_full_customer_count(query_case):
    from ai.analysis.workbench_answers import _ai_sales_workbench_response

    _seed_followup_parties(query_case, 'sales')
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        data = _ai_sales_workbench_response('销售工作台', force=True).get_json()
        assert '待跟进客户数：21' in data['reply']


@pytest.mark.parametrize('module,party', [('purchase', 'supplier'), ('sales', 'customer')])
def test_ai_workbench_followup_card_count(query_case, module, party):
    import json
    import subprocess
    from bs4 import BeautifulSoup

    _seed_followup_parties(query_case, module)
    client = query_case[0]
    page = client.get(f'/ai/{module}_workbench')
    assert page.status_code == 200
    html = BeautifulSoup(page.get_data(as_text=True), 'html.parser')
    controller = next(s.get_text() for s in html.find_all('script') if 'async function loadWorkbench()' in s.get_text())
    api_path = f'/api/ai/{module}_followup_workbench'
    data = client.get(api_path).get_json()
    wb = data['workbench']
    key = f'{party}_followup_list'
    section = next(row for row in wb['sections'] if row['key'] == key)
    assert section['count'] == 21 and len(wb[key]) == 20
    script = """
const nodes = {};
const document = {getElementById(id) {return nodes[id] ||= {};}, addEventListener() {}};
const window = {};
const escapeHtml = value => String(value);
const WMS = {api: {getRaw: async path => {
    if (path !== expectedPath) throw Error(path);
    return data;
}}};
""" + f'const expectedPath = {json.dumps(api_path)}, data = {json.dumps(data)};\n' + controller + """
loadWorkbench().then(() => process.stdout.write(nodes.summaryCards.innerHTML));
"""
    output = subprocess.run(['node', '-'], input=script, capture_output=True, check=True, encoding='utf-8')
    summary = BeautifulSoup(output.stdout, 'html.parser')
    assert summary.select_one('.h4.text-success').get_text(strip=True) == '21'


@pytest.mark.parametrize('assertion', ['material', 'duplicate'])
def test_ai_master_data_fix_totals(query_case, assertion):
    from ai.analysis.master_data_answers import _ai_master_data_fix_list_response

    w.db.session.add_all([w.Material(code=f'FIX-{i}', name=f'测试配件{i // 2 if i < 14 else i}')
                          for i in range(300)])
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        data = _ai_master_data_fix_list_response('基础资料修复清单', force=True).get_json()
        if assertion == 'material':
            assert '待修物料：302 个' in data['reply']
        else:
            assert '重复物料线索：7 组' in data['reply']


@pytest.mark.parametrize('posted', [0, 2])
def test_linked_receipts_override_legacy_reservation(query_case, posted):
    from services.purchase_followup import purchase_followup_supply

    _split(query_case, posted=posted)
    _, user, wh, _, mat, _, supplier, order = query_case
    order.items[0].received_quantity = 9  # 历史占用大于已完成和已关联草稿的合计
    w.db.session.commit()
    expected = 10 - posted
    assert w.get_purchase_in_transit(material_id=mat.id) == expected
    assert w.get_purchase_in_transit_by_material([mat.id])[mat.id] == expected
    assert w.get_purchase_in_transit(material_id=mat.id, include_draft_as_pending=False) == 1
    plans, unconfirmed = purchase_followup_supply([mat.id], wh)
    assert sum(plan['quantity'] for plan in plans) == 4 - posted
    assert sum(plan['quantity'] for plan in unconfirmed[mat.id]) == 6
    with w.app.test_request_context('/'):
        login_user(user)
        reply = w._ai_supplier_profile_response(supplier.name, force=True).get_json()['reply']
        assert f'未入库数量合计：{expected}套' in reply


def test_over_receipt_uses_posted_facts(query_case):
    receipt = _split(query_case, posted=2)
    item = query_case[-1].items[0]
    item.received_quantity = 15
    w.db.session.commit()
    assert w._ai_pf_query_over_receive() == (0, [])
    item.received_quantity = 9
    receipt.items[0].quantity = 12
    w.db.session.commit()
    count, rows = w._ai_pf_query_over_receive()
    assert count == 1 and rows[0]['extra']['over'] == 2
