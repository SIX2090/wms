"""Project BOM quantities and revision persistence without importing the WMS process."""
from pathlib import Path
import sqlite3
import sys

import pytest
from flask import Flask
from sqlalchemy.dialects.sqlite import dialect
from sqlalchemy.schema import CreateTable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))

import models
from db import db
from routes.project_bom import ProjectMaterialInput
from schema_upgrade import apply_schema_upgrade, plan_schema_upgrade
from services.project_bom import (
    latest_project_bom, prepare_project_bom_rows, project_bom_difference,
    project_sales_quantities, save_project_bom_revision,
)


@pytest.fixture
def project():
    app = Flask('synthetic-project-bom')
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
    db.init_app(app)
    with app.app_context():
        assert db.session.connection().exec_driver_sql('PRAGMA database_list').first()[2] == ''
        db.create_all()
        unit = models.Unit(name='只', code='EA')
        user = models.User(username='technical', password_hash='unused', role='production')
        contract = models.Contract(contract_no='PROJECT', project_name='配电工程')
        db.session.add_all([unit, user, contract])
        db.session.flush()
        db.session.add_all([models.Material(code=code, name=code, unit_id=unit.id) for code in ('A', 'B')])
        db.session.commit()
        yield contract, user
        db.session.rollback()


def _line(code, quantity=None, **kw):
    return ProjectMaterialInput(code=code, quantity=quantity, **kw)


def _save(contract, user, current, lines, replace=True):
    rows = prepare_project_bom_rows(current, lines, replace=replace)
    revision = save_project_bom_revision(
        contract, current, rows, operator_id=user.id, source_name='技术用料.xlsx', note='确认总量',
    )
    db.session.commit()
    return revision


def test_prepare_project_bom_rows(project):
    contract, user = project
    r1 = _save(contract, user, None, [_line('A', 100), _line('B', 50)])
    assert {row['code']: row['quantity'] for row in prepare_project_bom_rows(
        r1, [_line('A', 103)], replace=False,
    ).values()} == {'A': 103, 'B': 50}
    for submitted in ([_line('A', 113, unit='箱')], [_line('A', 'NaN')],
                      [_line('A', 1), _line('A', 2)], [_line('missing', 3)]):
        with pytest.raises(ValueError):
            prepare_project_bom_rows(r1, submitted, replace=False)
    assert latest_project_bom(contract.id).id == r1.id


def test_project_bom_difference(project):
    contract, user = project
    first = _save(contract, user, None, [_line('A', 100), _line('B', 50)])
    candidate = prepare_project_bom_rows(first, [_line('A', 108)], replace=True)
    assert [(row['code'], row['before'], row['after']) for row in project_bom_difference(first, candidate)] == [
        ('A', 100, 108), ('B', 50, 0),
    ]


def test_latest_project_bom(project):
    contract, user = project
    r1 = _save(contract, user, None, [_line('A', 100)])
    r2 = _save(contract, user, r1, [_line('A', 108)])
    other = models.Contract(contract_no='OTHER', project_name='另一个工程')
    db.session.add(other)
    db.session.commit()
    _save(other, user, None, [_line('A', 73)])
    assert latest_project_bom(contract.id).id == r2.id and r2.number == 2
    assert r1.items[0].quantity == 100


def test_project_sales_quantities(project):
    contract, user = project
    material = models.Material.query.filter_by(code='A').one()
    customer = models.Customer(code='C', name='客户')
    db.session.add(customer)
    db.session.flush()
    order = models.SalesOrder(order_no='S1', status='confirmed', contract_id=contract.id,
                              customer_id=customer.id, warehouse='成品仓')
    db.session.add(order)
    db.session.flush()
    for quantity in (24, 97):
        db.session.add(models.SalesOrderItem(sales_order_id=order.id, material_id=material.id,
                                             quantity=quantity, price=1))
    db.session.commit()
    saved = _save(contract, user, None, [_line('A', 100)])
    assert sum(project_sales_quantities(contract.id).values()) == 121
    order.items[0].quantity = 26
    db.session.commit()
    assert project_sales_quantities(contract.id) != saved.sales_quantities
    assert latest_project_bom(contract.id).items[0].quantity == 100


def test_save_project_bom_revision(project):
    contract, user = project
    first = _save(contract, user, None, [_line('A', 100)])
    second = _save(contract, user, first, [_line('A', 108)])
    restored = _save(contract, user, second, [_line('A', 100)])
    assert [(row.number, row.items[0].quantity) for row in (first, second, restored)] == [
        (1, 100), (2, 108), (3, 100),
    ]
    with sqlite3.connect(':memory:') as connection:
        for table in db.metadata.sorted_tables:
            if not table.name.startswith('project_bom_'):
                connection.execute(str(CreateTable(table).compile(dialect=dialect())))
        connection.commit()
        assert apply_schema_upgrade(connection, db.metadata)
        assert plan_schema_upgrade(connection, db.metadata) == {'statements': [], 'blocked': []}

def test_project_work_order_contract():
    from types import SimpleNamespace
    from services.project_bom_supply import project_work_order_contract

    line = SimpleNamespace(contract_id=7, sales_order=None)
    order = SimpleNamespace(contract_id=3)
    assert project_work_order_contract(SimpleNamespace(source_sales_order_item=line, source_sales_order=order)) == 7
    assert project_work_order_contract(SimpleNamespace(source_sales_order_item=None, source_sales_order=order)) == 3


def test_project_issue_quantities(project):
    from services.project_bom_supply import project_issue_quantities

    contract, user = project
    first = _save(contract, user, None, [_line('A', 100)])
    material = models.Material.query.filter_by(code='A').one()
    req = models.ProductionRequisition(req_no='PROJECT-REQ', warehouse='甲仓', status='completed',
                                       project_bom_revision_id=first.id)
    db.session.add(req)
    db.session.flush()
    db.session.add(models.StockTransaction(material_id=material.id, quantity=-60,
                                           transaction_type='out', reference_type='requisition', reference_id=req.id))
    db.session.commit()
    second = _save(contract, user, first, [_line('A', 50)])
    usage = project_issue_quantities(second)[material.id]
    assert usage['surplus'] == 10 and usage['available_to_issue'] == 0
    receipt = models.InOrder(order_no='PROJECT-RET', warehouse='甲仓', status='completed',
                             business_type='其他入库', source_project_requisition_id=req.id)
    db.session.add(receipt)
    db.session.flush()
    db.session.add(models.StockTransaction(material_id=material.id, quantity=10,
                                           transaction_type='in', reference_type='in_order', reference_id=receipt.id))
    db.session.commit()
    assert project_issue_quantities(second)[material.id]['net'] == 50


def test_calculate_project_shortages(project, monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from services import project_bom_supply as supply

    contract, user = project
    material = models.Material.query.filter_by(code='A').one()
    mid = material.id
    first = _save(contract, user, None, [_line('A', 100)])
    second = _save(contract, user, first, [_line('A', 108)])
    stock = {mid: 25}
    covered = {mid: dict(unordered=5, inbound=10, received=0, other_supply=0)}
    from services import stock_primitives
    monkeypatch.setattr(stock_primitives, 'get_committed_quantities', lambda _: {})
    monkeypatch.setattr(stock_primitives, 'get_warehouse_stock_quantities_for_materials', lambda _, **kw: stock)
    monkeypatch.setattr(supply, '_net_issued', lambda _: ({mid: 60}, {}))
    monkeypatch.setattr(supply, '_purchase_coverage', lambda *args: covered)
    warehouse = SimpleNamespace(id=1)
    assert supply.calculate_project_shortages(first, warehouse, date.today())[mid]['requestable'] == 0
    assert supply.calculate_project_shortages(second, warehouse, date.today())[mid]['requestable'] == 8
    stock[mid] = 35
    covered[mid].update(inbound=0, received=10)
    assert supply.calculate_project_shortages(second, warehouse, date.today())[mid]['requestable'] == 8
    stock[mid] = 29
    covered[mid].update(received=4, other_supply=6)
    balance = supply.calculate_project_shortages(second, warehouse, date.today())[mid]
    assert balance['shortage'] == balance['requestable'] == 14
    assert balance['other_supply'] == 6
    covered[mid].update(inbound=6, other_supply=0)
    assert supply.calculate_project_shortages(second, warehouse, date.today())[mid]['requestable'] == 8


def test_project_requested_quantities():
    from types import SimpleNamespace
    from services.project_bom_supply import project_requested_quantities

    row = SimpleNamespace(material_id=3, quantity=2)
    assert project_requested_quantities([row], {3: {'requestable': 2}}, field='requestable') == {3: 2}
    with pytest.raises(ValueError):
        project_requested_quantities([row, row], {3: {'requestable': 20}}, field='requestable')
    with pytest.raises(ValueError):
        project_requested_quantities([row], {3: {'requestable': 1}}, field='requestable')


def test_validate_project_requisition(project):
    from services.project_bom_supply import validate_project_requisition

    contract, user = project
    old = _save(contract, user, None, [_line('A', 100)])
    req = models.ProductionRequisition(req_no='DRAFT', warehouse='甲仓', project_bom_revision_id=old.id)
    db.session.add(req)
    db.session.commit()
    _save(contract, user, old, [_line('A', 95)])
    assert '已更新' in validate_project_requisition(req)


def test_project_mrp_scope(project):
    from services.project_bom_supply import project_mrp_scope

    contract, user = project
    _save(contract, user, None, [_line('A', 100)])
    customer = models.Customer(code='MRP-CLIENT', name='客户')
    db.session.add(customer)
    db.session.flush()
    order = models.SalesOrder(order_no='MRP-SALES', contract_id=contract.id, warehouse='甲仓', customer_id=customer.id)
    db.session.add(order)
    db.session.commit()
    assert project_mrp_scope([order.id], []).contract_id == contract.id
    assert project_mrp_scope([], []) is None

def test_sales_equipment_scope():
    from types import SimpleNamespace
    from services.sales_equipment import sales_equipment_scope

    order = SimpleNamespace(contract_id=51, id=3)
    assert sales_equipment_scope(SimpleNamespace(contract_id=None, sales_order=order)) == 'contract:51'
    assert sales_equipment_scope(SimpleNamespace(contract_id=72, sales_order=order)) == 'contract:72'


def test_sales_equipment_box_key():
    from services.sales_equipment import sales_equipment_box_key

    assert sales_equipment_box_key(' 001-A ') == '001-a'
    assert sales_equipment_box_key('001-A') != sales_equipment_box_key('1-A')


def test_save_sales_equipment(project):
    from routes.sales_equipment import EquipmentInput
    from services.sales_equipment import save_sales_equipment

    contract, user = project
    material = models.Material.query.filter_by(code='A').one()
    customer = models.Customer(code='E-C', name='客户')
    db.session.add(customer)
    db.session.flush()
    order = models.SalesOrder(order_no='E-SO', contract_id=contract.id, warehouse='甲仓', customer_id=customer.id)
    db.session.add(order)
    db.session.flush()
    item = models.SalesOrderItem(sales_order_id=order.id, material_id=material.id, quantity=2, price=1)
    db.session.add(item)
    db.session.commit()
    registered = save_sales_equipment(order, [
        EquipmentInput(line_id=item.id, box_no='001-A', spec='型号一'),
        EquipmentInput(line_id=item.id, box_no='002-A', spec='型号二'),
    ], for_shipment=True)
    db.session.commit()
    assert [record.box_no for _, record in registered] == ['001-A', '002-A']
    with pytest.raises(ValueError):
        save_sales_equipment(order, [EquipmentInput(line_id=item.id, box_no='003-A')])


def test_register_equipment_from_exact_finished_receipt(project):
    from routes.sales_equipment import EquipmentInput
    from services.sales_equipment import save_sales_equipment

    contract, _ = project
    material = models.Material.query.filter_by(code='A').one()
    customer = models.Customer(code='RECEIPT-C', name='客户')
    warehouse = models.Warehouse(code='R-Q', name='完工仓', status='active')
    db.session.add_all([customer, warehouse])
    db.session.flush()
    sale = models.SalesOrder(order_no='RECEIPT-SO', contract_id=contract.id,
                             warehouse=warehouse.name, warehouse_id=warehouse.id,
                             customer_id=customer.id)
    db.session.add(sale)
    db.session.flush()
    line = models.SalesOrderItem(sales_order_id=sale.id, material_id=material.id, quantity=2, price=1)
    db.session.add(line)
    db.session.flush()
    work = models.WorkOrder(work_order_no='RECEIPT-WO', material_id=material.id, planned_quantity=1,
                            issue_warehouse_id=warehouse.id, receipt_warehouse_id=warehouse.id,
                            source_sales_order_id=sale.id, source_sales_order_item_id=line.id)
    db.session.add(work)
    db.session.flush()
    receipt = models.InOrder(order_no='RECEIPT-IN', business_type='产品入库', status='completed',
                             warehouse=warehouse.name, customer_id=customer.id, source_work_order_id=work.id)
    db.session.add(receipt)
    db.session.flush()
    item = models.InOrderItem(in_order_id=receipt.id, material_id=material.id, quantity=1, price=0, amount=0, box_no='001-Q')
    db.session.add(item)
    db.session.commit()
    request = EquipmentInput(line_id=line.id, receipt_item_id=item.id, box_no='001-Q')

    (_, device), = save_sales_equipment(sale, [request])
    db.session.commit()
    assert device.receipt_item_id == item.id
    assert device.box_no == '001-Q'

    reopened = EquipmentInput(line_id=line.id, id=device.id)
    (_, selected), = save_sales_equipment(sale, [reopened], for_shipment=True)
    assert selected.receipt_item_id == item.id
    with pytest.raises(ValueError, match='箱号'):
        save_sales_equipment(sale, [EquipmentInput(line_id=line.id, id=device.id, box_no='002-Q')])
    db.session.rollback()

    receipt.warehouse = '其他仓'
    db.session.commit()
    with pytest.raises(ValueError, match='发货仓'):
        save_sales_equipment(sale, [request])


def test_shipment_device_counts():
    from types import SimpleNamespace
    from services.sales_equipment import shipment_device_counts

    a, b = SimpleNamespace(id=1), SimpleNamespace(id=2)
    assert shipment_device_counts([(a, None)] * 8 + [(b, None)] * 30) == {1: 8, 2: 30}


def test_stamp_device_on_outbound():
    from types import SimpleNamespace
    from services.sales_equipment import stamp_device_on_outbound

    line = SimpleNamespace()
    stamp_device_on_outbound(line, SimpleNamespace(id=3, box_no='001-A', name='柜', spec='型号 A'))
    assert (line.sales_equipment_id, line.box_no, line.equipment_name, line.equipment_spec) == (3, '001-A', '柜', '型号 A')


def test_validate_equipment_outbound(project):
    from types import SimpleNamespace
    from services.sales_equipment import validate_equipment_outbound

    contract, _ = project
    mat = models.Material.query.filter_by(code='A').one()
    customer = models.Customer(code='E-GUARD', name='客户')
    db.session.add(customer)
    db.session.flush()
    order = models.SalesOrder(order_no='E-GUARD', customer_id=customer.id, contract_id=contract.id, warehouse='甲仓')
    db.session.add(order)
    db.session.flush()
    line = models.SalesOrderItem(sales_order_id=order.id, material_id=mat.id, quantity=1, price=0)
    db.session.add(line)
    db.session.flush()
    device = models.SalesEquipment(sales_order_item_id=line.id, name='柜', box_no='01', scope_key='contract')
    db.session.add(device)
    db.session.flush()
    item = SimpleNamespace(sales_equipment_id=device.id, source_sales_order_item_id=line.id, box_no='01', quantity=1)
    assert validate_equipment_outbound(SimpleNamespace(items=[item])) == ''
    item.quantity = 2
    assert '每行' in validate_equipment_outbound(SimpleNamespace(items=[item]))


def test_resolve_project_requisition(project, monkeypatch):
    from types import ModuleType, SimpleNamespace

    from routes.mobile_requisition import _create_requisition_from_work_order_tx
    from services.project_bom_supply import project_issue_quantities, resolve_project_requisition, validate_project_requisition
    from utils import round_to_2_decimals

    contract, user = project
    version = _save(contract, user, None, [_line('A', 2)])
    material = models.Material.query.filter_by(code='A').one()
    customer = models.Customer(code='MOBILE-C', name='customer')
    warehouse = models.Warehouse(code='MOBILE-W', name='warehouse')
    db.session.add_all([customer, warehouse])
    db.session.flush()
    sales = models.SalesOrder(order_no='MOBILE-SO', contract_id=contract.id, customer_id=customer.id)
    db.session.add(sales)
    db.session.flush()
    work = models.WorkOrder(work_order_no='MOBILE-WO', source_sales_order_id=sales.id, material_id=material.id,
                            planned_quantity=10, issue_warehouse_id=warehouse.id, receipt_warehouse_id=warehouse.id,
                            status='released')
    db.session.add(work)
    db.session.flush()
    db.session.add(models.WorkOrderMaterial(work_order_id=work.id, material_id=material.id,
                                           planned_qty=10, per_unit_qty=1))
    db.session.commit()
    fake_app = ModuleType('app')
    for name in ('Material', 'ProductionRequisition', 'ProductionRequisitionItem', 'WorkOrder'):
        setattr(fake_app, name, getattr(models, name))
    fake_app._acquire_order_write_lock = lambda *args: (work, True)
    fake_app.generate_order_no = lambda _: 'MOBILE-REQ'
    fake_app.log_operation = lambda *args: None
    fake_app.round_to_2_decimals = round_to_2_decimals
    monkeypatch.setitem(sys.modules, 'app', fake_app)
    payload = SimpleNamespace(requisition_kind='standard', items=[SimpleNamespace(material_id=material.id, quantity=8)],
                              over_issue_reason='', remark='', picker='', location='')
    result = _create_requisition_from_work_order_tx(work.id, payload, actor=user)
    assert result[0] is False and result[3] == 409
    assert '工程 BOM' in result[2]
    assert models.ProductionRequisition.query.count() == 0
    assert project_issue_quantities(version)[material.id]['available_to_issue'] == 2

    draft = models.ProductionRequisition(req_no='LEGACY-PROJECT', warehouse=warehouse.name, work_order_id=work.id)
    db.session.add(draft)
    db.session.flush()
    db.session.add(models.ProductionRequisitionItem(requisition_id=draft.id, material_id=material.id, quantity=2))
    db.session.flush()
    assert resolve_project_requisition(draft) == (None, contract.id)
    assert '核对' in validate_project_requisition(draft)
    draft.project_bom_revision_id = version.id
    assert resolve_project_requisition(draft) == (version, contract.id)
    assert validate_project_requisition(draft) == ''
    draft.items[0].quantity = 8
    assert '可办理量为 2' in validate_project_requisition(draft)


def test_kitting_includes_work_order_scrap_rate(monkeypatch):
    from types import ModuleType, SimpleNamespace

    from services.production_reconciliation import calculate_bom_kitting

    fake_app = ModuleType('app')
    fake_app.get_warehouse_stock_quantities = lambda _: {1: 10}
    fake_app.get_committed_quantities = lambda _: {}
    monkeypatch.setitem(sys.modules, 'app', fake_app)
    monkeypatch.setitem(sys.modules, 'services.stock_primitives', fake_app)
    material = SimpleNamespace(code='A', name='material', spec='', unit=None, status='active')
    item = SimpleNamespace(material_id=1, material=material, quantity=1, scrap_rate=0.1, unit=None, usage='')
    bom = SimpleNamespace(id=1, bom_no='B', product_code='P', product_name='product', version='1', items=[item])
    result = calculate_bom_kitting(bom, SimpleNamespace(id=1, name='warehouse'), sets=10)
    assert result['max_producible_sets'] == 9
    assert not result['is_kitted']
    assert result['items'][0]['required_qty'] == 11
    assert result['items'][0]['shortage_qty'] == 1



def test_check_work_order_finished_receipt(project):
    from services.work_order_sync import check_work_order_finished_receipt, work_order_finished_receipt_remaining

    _, user = project
    material = models.Material.query.filter_by(code='A').one()
    wrong_material = models.Material.query.filter_by(code='B').one()
    warehouse = models.Warehouse(code='FIN-W', name='finished warehouse')
    db.session.add(warehouse)
    db.session.flush()
    work = models.WorkOrder(work_order_no='FIN-WO', material_id=material.id, planned_quantity=10,
                            issue_warehouse_id=warehouse.id, receipt_warehouse_id=warehouse.id, status='in_progress')
    db.session.add(work)
    db.session.flush()
    first = models.InOrder(order_no='FIN-DONE', warehouse=warehouse.name, business_type='产品入库', status='completed',
                           work_order_in_kind='finished_goods', source_work_order_id=work.id, operator_id=user.id)
    first.items.append(models.InOrderItem(material_id=material.id, quantity=8, price=0, amount=0))
    draft = models.InOrder(order_no='FIN-PENDING', warehouse=warehouse.name, business_type='产品入库', status='pending',
                           work_order_in_kind='finished_goods', source_work_order_id=work.id, operator_id=user.id)
    draft.items.append(models.InOrderItem(material_id=material.id, quantity=1, price=0, amount=0))
    db.session.add_all([first, draft])
    db.session.flush()
    assert work_order_finished_receipt_remaining(work) == 1
    assert work_order_finished_receipt_remaining(work, include_pending=False) == 2
    draft.items[0].quantity = 2
    assert check_work_order_finished_receipt(draft, include_pending=True) == ''
    draft.items[0].quantity = 5
    assert '2' in check_work_order_finished_receipt(draft)
    draft.items[0].material_id = wrong_material.id
    assert '成品物料' in check_work_order_finished_receipt(draft)
    draft.items[0].material_id = material.id
    draft.items[0].quantity = 2
    first.status = 'pending'
    assert work_order_finished_receipt_remaining(work, include_pending=False) == 10
    assert work_order_finished_receipt_remaining(work) == 0



def test_use_variance_reads_versioned_engineering_plan_once(project):
    import ast

    from sqlalchemy.orm import joinedload, selectinload

    contract, user = project
    version = _save(contract, user, None, [_line('A', 100)])
    material = models.Material.query.filter_by(code='A').one()
    for number, quantity in ((1, 25), (2, 15)):
        req = models.ProductionRequisition(req_no=f'VAR-{number}', status='completed', warehouse='warehouse',
                                           project_bom_revision_id=version.id)
        db.session.add(req)
        db.session.flush()
        db.session.add(models.ProductionRequisitionItem(requisition_id=req.id, material_id=material.id, quantity=quantity))
    db.session.flush()
    module = ast.parse((Path(__file__).resolve().parents[1] / 'app/services/requisition_variance_report.py').read_text(encoding='utf-8'))
    report_filters = ast.parse((Path(__file__).resolve().parents[1] / 'app/services/report_filters.py').read_text(encoding='utf-8'))
    functions = [node for node in module.body + report_filters.body if isinstance(node, ast.FunctionDef)
                 and node.name in ('_safe_float', '_build_requisition_variance_report')]
    scope = dict(db=db, joinedload=joinedload, selectinload=selectinload,
                 _statement_scope_ready=lambda _: True, _requisition_return_map=lambda *args, **kw: ({}, {}),
                 _collect_work_order_return_map=lambda *args, **kw: {})
    scope.update({name: getattr(models, name) for name in ('Contract', 'Material', 'BOM', 'BOMItem', 'WorkOrder',
                  'WorkOrderMaterial', 'ProductionRequisition', 'ProductionRequisitionItem')})
    exec(compile(ast.Module(body=functions, type_ignores=[]), 'isolated-report', 'exec'), scope)
    _, rows, summary = scope['_build_requisition_variance_report']({
        'all_warehouses': True, 'production_order': contract.contract_no,
    })
    assert len(rows) == 1
    assert (rows[0]['planned_qty'], rows[0]['net_issued_qty']) == (100, 40)
    assert rows[0]['variance_status'] == '低于计划'
    assert '工程总量' in rows[0]['remark']
    assert summary['unplanned_count'] == 0

    warehouse = models.Warehouse(code='VAR-WH', name='warehouse')
    db.session.add(warehouse)
    db.session.flush()
    for name, quantity in (('GROUP-FIRST', 12), ('GROUP-SECOND', 8)):
        order = models.WorkOrder(work_order_no=name, material_id=material.id, status='in_progress', planned_quantity=10,
                                 issue_warehouse_id=warehouse.id, receipt_warehouse_id=warehouse.id)
        db.session.add(order)
        db.session.flush()
        db.session.add(models.WorkOrderMaterial(work_order_id=order.id, material_id=material.id,
                                               planned_qty=10, per_unit_qty=1))
        req = models.ProductionRequisition(req_no=f'REQ-{name}', status='completed', warehouse=warehouse.name,
                                           work_order_id=order.id, production_order=name)
        db.session.add(req)
        db.session.flush()
        db.session.add(models.ProductionRequisitionItem(requisition_id=req.id, material_id=material.id, quantity=quantity))
    db.session.flush()
    _, rows, _ = scope['_build_requisition_variance_report']({'all_warehouses': True, 'production_order': 'GROUP-'})
    assert rows[0]['variance_qty'] == 0
    assert 'GROUP-FIRST +2' in rows[0]['remark'] and 'GROUP-SECOND' not in rows[0]['remark']

    # Two independent work sheets for the same contract and material must each count once.
    for req in models.ProductionRequisition.query.filter(models.ProductionRequisition.req_no.like('REQ-GROUP-%')):
        candidate = prepare_project_bom_rows(None, [_line('A', 10)], replace=True)
        sheet = save_project_bom_revision(contract, None, candidate, operator_id=user.id,
                                          source_name='工单总表', note='', work_order_id=req.work_order_id)
        req.project_bom_revision_id = sheet.id
    db.session.flush()
    _, rows, _ = scope['_build_requisition_variance_report']({'all_warehouses': True, 'production_order': 'GROUP-'})
    assert (rows[0]['planned_qty'], rows[0]['net_issued_qty']) == (20, 20)
    assert 'GROUP-FIRST +2' in rows[0]['remark'] and 'GROUP-SECOND' not in rows[0]['remark']



def test_freeze_subcontract_bom(project, monkeypatch):
    from types import ModuleType

    from services.production_reconciliation import build_subcontract_reconciliation, freeze_subcontract_bom

    _, user = project
    finished = models.Material.query.filter_by(code='A').one()
    raw = models.Material.query.filter_by(code='B').one()
    nodes = {10: {'product_code': 'A', 'bom_no': 'A1', 'items': [
        {'material_id': raw.id, 'material_code': 'B', 'quantity': 2, 'scrap_rate': 0.1},
    ]}}
    snapshot = freeze_subcontract_bom([{'material_id': finished.id, 'material_code': 'A'}], nodes, {'A': 10})
    order = models.SubcontractOrder(order_no='SUB-RECON', warehouse='warehouse', operator_id=user.id,
                                    bom_snapshot=snapshot)
    order.items.append(models.SubcontractItem(material_id=finished.id, quantity=10))
    issue = models.SubcontractIssue(issue_no='SF-RECON', status='completed', warehouse='warehouse')
    issue.items.append(models.SubcontractIssueItem(material_id=raw.id, quantity=20))
    receipt = models.SubcontractReceive(receive_no='SR-RECON', status='completed', warehouse='warehouse')
    receipt.items.append(models.SubcontractReceiveItem(material_id=finished.id, quantity=6, scrap_quantity=1))
    order.issue_orders.append(issue)
    order.receive_orders.append(receipt)
    db.session.add(order)
    db.session.commit()
    db.session.expire(order, ['bom_snapshot'])
    nodes[10]['items'][0]['quantity'] = 99
    fake_app = ModuleType('app')
    for name in ('InOrder', 'InOrderItem', 'Material'):
        setattr(fake_app, name, getattr(models, name))
    monkeypatch.setitem(sys.modules, 'app', fake_app)
    calculated = build_subcontract_reconciliation(order)
    result = calculated['materials'][0]
    assert calculated['products'][0]['bom_no'] == 'A1'
    assert (result['theoretical_consumed_qty'], result['vendor_remaining_qty']) == (15.4, 4.6)
    assert result['vendor_remaining_verified']
    order.bom_snapshot = None
    result = build_subcontract_reconciliation(order)['materials'][0]
    assert result['theoretical_consumed_qty'] is None and not result['vendor_remaining_verified']
    assert (result['issued_qty'], result['returned_qty']) == (20, 0)


def test_work_order_finished_receipt_remaining(project):
    from services.work_order_sync import work_order_finished_receipt_remaining

    material = models.Material.query.filter_by(code='A').one()
    warehouse = models.Warehouse(code='WO-REM-WH', name='warehouse')
    db.session.add(warehouse)
    db.session.flush()
    work = models.WorkOrder(work_order_no='WO-REM', material_id=material.id, planned_quantity=3,
                            issue_warehouse_id=warehouse.id, receipt_warehouse_id=warehouse.id)
    db.session.add(work)
    db.session.flush()
    receipt = models.InOrder(order_no='WO-REM-RETURN', status='completed', warehouse=warehouse.name,
                             business_type='其他入库', source_work_order_id=work.id,
                             work_order_in_kind='production_return')
    receipt.items.append(models.InOrderItem(material_id=material.id, quantity=2, price=0, amount=0))
    db.session.add(receipt)
    db.session.flush()
    assert work_order_finished_receipt_remaining(work) == 3
    receipt.work_order_in_kind = None
    receipt.business_type = '产品入库'
    assert work_order_finished_receipt_remaining(work) == 1


def test_shared_project_balances(project):
    from datetime import date
    from services.project_bom_supply import shared_project_balances

    today = date.today()
    late = date.fromordinal(today.toordinal() + 1)
    def case(number, due, delivery):
        return dict(number=number, due=due, delivery=delivery, rows={
            1: dict(total=6, net=0, unordered=0, inbound=0, stock=2, shortage=4, requestable=4),
        })
    a, b = case('A', today, late), case('B', today, late)
    shared_project_balances([b, a])
    assert (a['rows'][1]['shortage'], b['rows'][1]['shortage']) == (4, 6)
    assert b['rows'][1]['allocated'] == 0 and b['rows'][1]['prior'] == 2
    for b in (case('B', today, today), case('B', today, None)):
        a = case('A', late if not b['delivery'] else today, late)
        shared_project_balances([a, b])
        assert b['rows'][1]['allocated'] == 2
        assert a['rows'][1]['requestable'] == 6


def test_work_order_net_materials(project):
    from services.work_order_sync import check_work_order_finished_receipt
    _, user = project
    fg, raw = models.Material.query.order_by(models.Material.id).all()
    wh = models.Warehouse(code='RAW', name='RAW')
    db.session.add(wh)
    db.session.flush()
    wo = models.WorkOrder(work_order_no='CHECK', status='released', material_id=fg.id, planned_quantity=1,
                          issue_warehouse_id=wh.id, receipt_warehouse_id=wh.id)
    db.session.add(wo)
    db.session.flush()
    doc = models.InOrder(order_no='FIN', source_work_order_id=wo.id, warehouse=wh.name, status='pending',
                         business_type='产品入库', work_order_in_kind='finished_goods', operator_id=user.id)
    doc.items.append(models.InOrderItem(material_id=fg.id, quantity=1, price=0, amount=0))
    req = models.ProductionRequisition(req_no='ISSUE', work_order_id=wo.id, warehouse=wh.name, status='pending')
    req.items.append(models.ProductionRequisitionItem(material_id=raw.id, quantity=1))
    db.session.add_all([doc, req])
    db.session.flush()
    assert '领料' in check_work_order_finished_receipt(doc)
    req.status = 'completed'
    db.session.add(models.StockTransaction(material_id=raw.id, warehouse_id=wh.id, quantity=-1,
                                            transaction_type='out', reference_type='requisition', reference_id=req.id))
    db.session.flush()
    assert check_work_order_finished_receipt(doc) == ''
    from services.work_order_sync import check_work_order_requisition_revert_allowed
    wo.completed_quantity = 1
    db.session.flush()
    allowed, message = check_work_order_requisition_revert_allowed(req)
    assert not allowed and '归零' in message
    ret = models.InOrder(order_no='RET', source_work_order_id=wo.id, warehouse=wh.name, status='completed',
                         business_type='其他入库', work_order_in_kind='production_return', operator_id=user.id)
    ret.items.append(models.InOrderItem(material_id=raw.id, quantity=1, price=0, amount=0))
    db.session.add(ret)
    db.session.flush()
    assert '领料' in check_work_order_finished_receipt(doc)
