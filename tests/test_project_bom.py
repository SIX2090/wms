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
    monkeypatch.setitem(sys.modules, 'app', SimpleNamespace(
        get_committed_quantities=lambda _: {},
        get_warehouse_stock_quantities_for_materials=lambda _, **kw: stock,
    ))
    monkeypatch.setattr(supply, '_net_issued', lambda _: ({mid: 60}, {}))
    monkeypatch.setattr(supply, '_purchase_coverage', lambda *args: covered)
    warehouse = SimpleNamespace(id=1)
    assert supply.calculate_project_shortages(first, warehouse, date.today())[mid]['requestable'] == 0
    assert supply.calculate_project_shortages(second, warehouse, date.today())[mid]['requestable'] == 8
    stock[mid] = 35
    covered[mid].update(inbound=0, received=10)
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
