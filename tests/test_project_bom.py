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
