"""Ordinary BOM, material and warehouse movements in an isolated database."""
import pytest
import app as w
from tests.test_web_document_idempotency import receipt_case
from tests.test_project_equipment_http import _post


@pytest.mark.parametrize('ambiguous', [False, True])
def test_split_component_supply(receipt_case, ambiguous):
    client, data = receipt_case
    with w.app.app_context():
        unit = w.Unit(code='EA', name='件')
        w.db.session.add(unit)
        w.db.session.flush()
        part = w.Material(code='PART', unit_id=unit.id, name='零件')
        semi = w.Material.query.one()
        semi.unit_id = unit.id
        main = w.BOM(bom_no='B-TOP', product_code='TOP', product_name='设备')
        child = w.BOM(bom_no='B-C', product_code=semi.code, product_name=semi.name)
        if ambiguous:
            w.db.session.add(w.BOM(bom_no='B-C2', product_code=semi.code, product_name=semi.name, version='2'))
        w.db.session.add_all([part,main,child])
        w.db.session.flush()
        w.db.session.add_all([w.BOMItem(unit_id=unit.id,bom_id=main.id,material_id=semi.id,quantity=1),
                              w.BOMItem(unit_id=unit.id,bom_id=child.id,material_id=part.id,quantity=2,scrap_rate=0.05)])
        w.db.session.commit()
        bid, mid, pid = main.id, semi.id, part.id
    doc = _post(client,'/in_order/add',dict(data,business_type='其他入库',items=[
        dict(code='RETRY',quantity=4,price=1),dict(code='PART',quantity=21,price=1)]),'kit-in')
    _post(client,f"/in_order/{doc['id']}/complete",{},'kit-in-ok')
    request = dict(warehouse_id=data['warehouse_id'], sets=10)
    kit = client.get(f'/api/bom/{bid}/kitting', query_string=request)
    draft = client.post(f'/bom/{bid}/create_requisition',json=request)
    if ambiguous:
        assert kit.status_code == draft.status_code == 400
        with w.app.app_context():
            assert w.ProductionRequisition.query.count() == 0
        return
    assert kit.status_code == draft.status_code == 200, (kit.json,draft.json)
    assert {x['material_id']:x['required_qty'] for x in kit.json['items']} == {mid:4, pid:12.6}
    assert kit.json['max_producible_sets'] == 14
    with w.app.app_context():
        row = w.ProductionRequisition.query.one()
        assert {x.material_id:x.quantity for x in row.items} == {mid:4,pid:12.6}
    _post(client,f"/requisition/{draft.json['id']}/complete",{},'kit-out')
    with w.app.app_context():
        assert w.db.session.get(w.Material,mid).stock == 0
        assert w.db.session.get(w.Material,pid).stock == pytest.approx(8.4)


def test_ten_sets_across_planning_and_issue(receipt_case):
    from routes.mrp import _load_active_bom_nodes, _build_material_profiles
    from services.mrp_engine import run_mrp_calculation
    from services.production_reconciliation import freeze_subcontract_bom
    from services.work_order_service import build_work_order_material_snapshot
    client, data = receipt_case
    with w.app.app_context():
        unit = w.Unit(code='PC',name='件')
        w.db.session.add(unit)
        w.db.session.flush()
        parts = [w.Material(code=code,name=code,unit_id=unit.id)
                 for code in ['CAB','CTRL','BRK','RELAY','TERMINAL']]
        top, child = [w.BOM(bom_no='B-'+p.code, product_code=p.code,product_name=p.name) for p in parts[:2]]
        w.db.session.add_all([*parts,top,child])
        w.db.session.flush()
        for parent, i, qty, rate in [(top,1,2,0),(top,2,3,0),(child,3,2,0),(child,4,5,0.05)]:
            w.db.session.add(w.BOMItem(bom_id=parent.id,material_id=parts[i].id,
                                       unit_id=unit.id,quantity=qty,scrap_rate=rate))
        w.db.session.commit()
        nodes, defaults = _load_active_bom_nodes()
        profiles, _ = _build_material_profiles(defaults)
        bid, mid = top.id, parts[0].id
        expected = {p.id:q for p,q in zip(parts[2:],[30,40,105])}
        plan = build_work_order_material_snapshot(bid,nodes,10)
        assert {x['material_id']:x['planned_qty'] for x in plan['lines']} == expected
        frozen = freeze_subcontract_bom([dict(material_id=mid,material_code='CAB')],nodes,defaults)
        assert {x['material_id']:10*x['planned_qty'] for x in frozen[str(mid)]['lines']} == expected
        mrp = run_mrp_calculation([dict(material_id=mid,quantity=10,contract_no='HT',
                                  project_name='配电柜')],nodes,profiles,{})
        leaves = [x for x in mrp['items'] if x['material_id'] in expected]
        assert {x['material_id']:x['net_requirement'] for x in leaves} == expected
        assert all(x['source_breakdown'][0]['contract_no']=='HT' for x in leaves)
    params = dict(warehouse_id=data['warehouse_id'],sets=10)
    kit = client.get(f'/api/bom/{bid}/kitting',query_string=params)
    assert {x['material_id']:x['required_qty'] for x in kit.json['items']} == expected
    created = _post(client,f'/bom/{bid}/create_requisition',params,'ten-sets')
    with w.app.app_context():
        req = w.db.session.get(w.ProductionRequisition,created['id'])
        assert {x.material_id:x.quantity for x in req.items} == expected
        assert req.status == 'pending' and w.StockTransaction.query.count() == 0


@pytest.fixture
def kit_tree(monkeypatch):
    from types import SimpleNamespace as Row
    from services.production_reconciliation import calculate_bom_kitting
    def part(mid, qty):
        mat = Row(code=str(mid), name=str(mid), status='active', unit=None, spec='')
        return Row(material=mat, material_id=mid, quantity=qty, scrap_rate=0, unit=None, usage='')
    def version(mid, rows):
        return Row(id=mid, product_code=str(mid), product_name=str(mid), items=rows,
                   parent_bom_id=None, bom_no=str(mid), version='1')
    top = version(1,[part(2,1)])
    child = version(2,[part(3,2)])
    stock = {2:4, 3:8}
    committed = {}
    import services.stock_primitives as stock_primitives
    monkeypatch.setattr(w,'get_warehouse_stock_quantities',lambda warehouse:stock)
    monkeypatch.setattr(w,'get_committed_quantities',lambda wid:committed)
    monkeypatch.setattr(stock_primitives,'get_warehouse_stock_quantities',lambda warehouse:stock)
    monkeypatch.setattr(stock_primitives,'get_committed_quantities',lambda wid:committed)
    def calculate(n):
        return calculate_bom_kitting(top, Row(id=1,name='甲仓'), n, active_boms=[top,child])
    return top, child, stock, committed, calculate


def test_prepare(kit_tree):
    top, child, _, _, calculate = kit_tree
    child.items.append(top.items[0])
    with pytest.raises(ValueError,match='循环'):
        calculate(1)


def test_available_qty(kit_tree):
    _, _, _, committed, calculate = kit_tree
    committed[2] = 3
    assert {row['material_id']:row['required_qty'] for row in calculate(3)['items']} == {2:1,3:4}


def test_plan(kit_tree):
    top, _, _, _, calculate = kit_tree
    top.items.append(top.items[0])
    assert {row['material_id']:row['required_qty'] for row in calculate(4)['items']} == {2:4,3:8}


def test_expand(kit_tree):
    top, child, _, _, calculate = kit_tree
    top.items[0].scrap_rate = 0.1
    child.items[0].scrap_rate = 0.05
    assert {row['material_id']:row['required_qty'] for row in calculate(10)['items']} == {2:4,3:14.7}


def test_feasible(kit_tree):
    _, _, _, _, calculate = kit_tree
    for count in [1,4,5,8,9]:
        result = calculate(count)
        assert result['max_producible_sets'] == 8
        assert result['is_kitted'] == (count <= 8)
