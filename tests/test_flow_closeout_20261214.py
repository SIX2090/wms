"""Manufacturing closeout regression tests on synthetic data only."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Template

from app import BOM, ProductionRequisition, db


TEMPLATES = Path(__file__).resolve().parents[1] / 'app/templates'


@pytest.mark.parametrize('page', ['requisition_print.html', 'subcontract_detail.html'])
def test_unknown_material_price_keeps_printable_and_distinct_from_zero(page):
    text = (TEMPLATES / page).read_text(encoding='utf8')
    if page == 'subcontract_detail.html':
        assert "{% extends 'subcontract.html' %}" in text or '{% extends "subcontract.html" %}' in text
        text = (TEMPLATES / 'subcontract.html').read_text(encoding='utf8')
    cell = next(line for line in text.splitlines()
                if 'format(item.material.price' in line or 'format((item.material.price' in line
                or ('item.material.price' in line and '待核' in line))
    def render(price, enabled=True):
        return Template(cell).render(item=SimpleNamespace(material=SimpleNamespace(price=price), quantity=3),
                                     price_dimension_enabled=enabled)
    assert '待核' in render(None)
    assert '0.00' in render(0) and '1.23' in render(1.23)
    assert not render(1.23, False).strip()


def test_requisition_archive_name_and_standalone_actions(bom_case):
    client, ids = bom_case
    from app import Warehouse
    store = Warehouse(code='B-WH', name='测试仓', status='active')
    db.session.add(store)
    db.session.commit()
    doc = client.post(f"/bom/{ids['bom']}/create_requisition", json={'sets': 2, 'warehouse_id': store.id})
    assert doc.status_code == 200, doc.json
    bom = db.session.get(BOM, ids['bom'])
    assert ProductionRequisition.query.one().bom_id == bom.id
    html = client.get('/requisition').get_data(as_text=True)
    assert bom.bom_no in html and bom.product_name in html
    assert 'href="/requisition/add"' in html and '批量删除' in html


def test_missing_purchase_material_still_identifies_the_line():
    source = (TEMPLATES / 'purchase_order_detail.html').read_text(encoding='utf8')
    field = next(line for line in source.splitlines() if 'col-12 fw-semibold' in line and 'item.material' in line)
    assert '失效' in Template(field).render(item=dict(id=1, material_id=31, material=None))
    assert 'RM01' in Template(field).render(item=dict(material=dict(code='RM01', name='原料')))

@pytest.mark.parametrize('value', [1.235, 1.234, 0.004])
def test_bom_refuses_excess_precision_without_rounding(bom_case, value):
    from tests.test_bom_management_audit import payload
    from tests.document_revision_client import document_post
    client, ids = bom_case
    data = payload(ids)
    data['items'][0]['quantity'] = value
    result = document_post(client, '/bom/save_table', json=data)
    assert result.status_code == 400 and '两位' in result.json['msg'], result.json
    db.session.remove()
    assert db.session.get(BOM, ids['bom']).items[0].quantity == 2


def test_mrp_requires_unambiguous_recipe():
    from services.mrp_engine import compute_mrp_low_level_codes
    profiles = {1: {'code':'FG', 'default_bom_id':11}}
    nodes = {key: {'product_code':'FG', 'items':[]} for key in (11,12)}
    demand = {'material_id':1, 'quantity':1}
    with pytest.raises(ValueError, match='多份'):
        compute_mrp_low_level_codes([demand], nodes, material_profiles=profiles)
    compute_mrp_low_level_codes([dict(demand, bom_id=12)], nodes, material_profiles=profiles)


def test_active_bom_default_requires_one_choice(bom_case):
    from routes import work_order, mrp
    _, ids = bom_case
    assert work_order._load_active_bom_nodes()[1]['B-P']['id'] == ids['bom']
    db.session.add(BOM(bom_no='BOM2', product_code='B-P', product_name='审计产品',
                       version='V2', status='active'))
    db.session.commit()
    assert not work_order._load_active_bom_nodes()[1]['B-P'].get('id')
    assert not mrp._load_active_bom_nodes()[1].get('B-P')


def test_ambiguous_component_never_selects_first_or_last():
    from services.work_order_service import build_work_order_material_snapshot
    nodes = {1:{'product_code':'A', 'items':[{'material_id':2,'material_code':'B','quantity':2}]},
             2:{'product_code':'B', 'items':[]}, 3:{'product_code':'B', 'items':[]}}
    result = build_work_order_material_snapshot(1, nodes, 1)
    assert result.get('ambiguous_codes') == ['B'] and not result['lines']
    nodes[1]['items'][0]['child_bom_id'] = 3
    assert not build_work_order_material_snapshot(1, nodes, 1).get('ambiguous_codes')


def test_bom_version_duplicate_rejected(bom_case):
    from tests.test_bom_management_audit import payload
    client, ids = bom_case
    data = payload(ids)
    data.pop('order_id')
    data.pop('order_no')
    result = client.post('/bom/save_table', json=data)
    assert result.status_code == 400 and '版本' in result.json['msg'], result.json
    assert BOM.query.count() == 1


def test_mobile_pushable_lines():
    from routes.mobile_requisition import mobile_pushable_lines
    draft = SimpleNamespace(items=[SimpleNamespace(material_id=1, quantity=15)])
    row = dict(material_id=1, planned_qty=100, issued_qty=65, returned_qty=5)
    for plan in [row, dict(row, pending_issue=15)]:
        assert mobile_pushable_lines([plan], [draft])[0]['remaining_to_issue'] == 25
    assert mobile_pushable_lines([row], [])[0]['remaining_to_issue'] == 40


def test_subcontract_selects_and_freezes_one_version(bom_case):
    from app import (Material, BOMItem, Warehouse, Supplier, SubcontractOrder, SubcontractItem,
                     SubcontractIssue, StockTransaction)
    client, ids = bom_case
    product = Material(code='B-P', name='产品', unit_id=ids['unit'])
    bom = BOM(bom_no='ALT', product_code='B-P', product_name='产品', version='V2', status='active')
    wh = Warehouse(code='WH1', name='原料仓', status='active')
    vendor = Supplier(code='V1', name='供应商')
    db.session.add_all([product, bom, wh, vendor])
    db.session.flush()
    order = SubcontractOrder(order_no='SC-1', supplier_id=vendor.id, warehouse=wh.name)
    db.session.add_all([order, BOMItem(bom_id=bom.id, material_id=ids['material'], quantity=3,
                                     unit_id=ids['unit'], unit_cost=5, total_cost=15)])
    db.session.flush()
    db.session.add(SubcontractItem(subcontract_order_id=order.id, material_id=product.id, quantity=4))
    db.session.commit()
    uri = f'/subcontract/{order.id}'
    bid, oid, pid = bom.id, order.id, product.id
    plan = client.get(uri+'/bom_issue_plan').json
    assert not plan['items'] and len(plan.get('bom_choices', {}).get('B-P', [])) == 2, plan
    for choices in [[], [999], [bid, ids['bom']]]:
        bad = client.post(uri+'/create_bom_issue_draft', json={'bom_ids':choices,
                          'items':[dict(material_id=ids['material'], quantity=1)]})
        assert bad.status_code == 400 and 'BOM' in bad.json['msg'], bad.json
    assert SubcontractIssue.query.count() == 0
    selected = client.get(uri+'/bom_issue_plan', query_string={'bom_id':bid}).json
    assert selected['items'][0]['suggest_qty'] == 12, selected
    good = client.post(uri+'/create_bom_issue_draft', json={'bom_ids':[bid]})
    assert good.status_code == 200, good.json
    db.session.remove()
    assert db.session.get(SubcontractOrder, oid).bom_snapshot[str(pid)]['bom_id'] == bid
    assert SubcontractIssue.query.one().items[0].quantity == 12
    assert StockTransaction.query.count() == 0
    frozen = client.get(uri+'/bom_issue_plan').json
    assert not frozen['bom_choices'] and frozen['items'][0]['suggest_qty'] == 0


def test_inactive_return_does_not_skip_other_material_checks(bom_case):
    from types import SimpleNamespace as Row
    from services.in_order_completion import check_inbound_materials
    first = Row(material=Row(status='inactive', code='OLD'))
    order = Row(business_type='销售退货入库', items=[first, Row(material=None)], id=-1, order_no='RETURN-UNLINKED')
    assert '物料不存在' in check_inbound_materials(order)
