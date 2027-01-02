"""Sales entry and price-scope regressions on a new in-memory component app."""
import ast
from datetime import date
from io import BytesIO
from pathlib import Path
import re
import sys
from types import ModuleType

import pytest
from flask import Flask, g, has_request_context, jsonify, request
from flask_login import LoginManager, current_user
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
from openpyxl import Workbook, load_workbook
from sqlalchemy import case as sa_case, func, update as sa_update
from sqlalchemy.orm import joinedload

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))

from core.audit import log_operation
from db import db
from models import (Contract, Customer, Department, DocumentPushLine, InOrder, InOrderItem, LocationInventory, Material,
                    MobileApiRequest, OperationAudit, OperationLog, OutOrder, OutOrderItem, OutOrderPrintTemplate,
                    SalesOrder, SalesOrderItem, StockTransaction, User, Warehouse)
from routes import out_order as outbound_routes, sales as sales_routes
from services.warehouse_identity import _keyed_warehouse_deduction, resolve_warehouse_text
from utils import (READ_ONLY_ALLOWED_POST_ENDPOINTS, READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS, READ_ONLY_DENY_MSG,
                   STOCK_COMPARE_EPSILON, WRITE_RESTRICTED_ROLES, WRITE_RESTRICTED_SELF_GATED_ENDPOINTS,
                   is_read_only_role, is_stock_sufficient, normalize_stock_quantity, parse_date_value,
                   parse_float_value, read_only_path_denied, recalculate_order_total, require_role,
                   round_money_product, round_to_2_decimals)


@pytest.fixture
def sales_component(monkeypatch):
    app = Flask('isolated-sales-entry')
    app.config.update(TESTING=True, SECRET_KEY='synthetic-only', SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
    app.jinja_loader = ChoiceLoader([
        DictLoader({'base.html': '{% block title %}{% endblock %}{% block body_class %}{% endblock %}{% block content %}{% endblock %}{% block extra_js %}{% endblock %}'}),
        FileSystemLoader(str(ROOT / 'app' / 'templates')),
    ])
    db.init_app(app)
    login = LoginManager(app)
    login.user_loader(lambda identity: db.session.get(User, int(identity)))
    sales_routes.register_sales_routes(app)
    outbound_routes.register_out_order_routes(app)

    settings = {'price': True, 'location': False, 'strict': False}
    shim = ModuleType('app')
    def warehouse_scope(name='', identity=None):
        wh = db.session.get(Warehouse, identity) if identity else Warehouse.query.filter_by(name=name).first()
        return (wh, None) if wh else (None, '请选择有效仓库')

    def canonical_stock(warehouse):
        # Both test warehouses use canonical warehouse_id ledger rows.
        return dict(db.session.query(StockTransaction.material_id, func.sum(StockTransaction.quantity))
                    .filter_by(warehouse_id=warehouse.id).group_by(StockTransaction.material_id).all())

    shim.__dict__.update(db=db, OutOrder=OutOrder, OutOrderItem=OutOrderItem, Customer=Customer,
                         Material=Material, SalesOrder=SalesOrder, SalesOrderItem=SalesOrderItem,
                         Contract=Contract, Department=Department, DocumentPushLine=DocumentPushLine,
                         InOrder=InOrder, InOrderItem=InOrderItem, LocationInventory=LocationInventory,
                         re=re, func=func, sa_update=sa_update,
                         _keyed_warehouse_deduction=_keyed_warehouse_deduction,
                         OutOrderPrintTemplate=OutOrderPrintTemplate,
                         OperationAudit=OperationAudit, StockTransaction=StockTransaction, Warehouse=Warehouse,
                         g=g, has_request_context=has_request_context, case=sa_case,
                         STOCK_COMPARE_EPSILON=STOCK_COMPARE_EPSILON, jsonify=jsonify, request=request,
                         joinedload=joinedload, date=date, require_role=require_role, current_user=current_user,
                         round_money_product=round_money_product, round_to_2_decimals=round_to_2_decimals,
                         parse_float_value=parse_float_value, price_dimension_enabled=lambda: settings['price'],
                         location_management_enabled=lambda: settings['location'],
                         sales_outbound_requires_order=lambda: settings['strict'],
                         generate_order_no=lambda prefix: f'{prefix}-{OutOrder.query.count() + 1}',
                         validate_sales_warehouse=warehouse_scope, validate_inventory_warehouse=warehouse_scope,
                         get_default_warehouse=lambda: None, is_future_date=lambda d: d > date.today(),
                         _check_out_order_anomalies=lambda _order: [], allow_negative_stock=lambda: False,
                         assert_warehouse_active=lambda *_a, **_kw: (True, None),
                         get_warehouse_stock_quantities=canonical_stock, is_stock_sufficient=is_stock_sufficient,
                         normalize_stock_quantity=normalize_stock_quantity, get_request_ip=lambda: '127.0.0.1',
                         resolve_warehouse_text=resolve_warehouse_text,
                         _warehouse_location_filter_values=lambda _id, name, code: (name, code),
                         update_location_inventory=lambda *_a, **_kw: pytest.fail('测试库位管理关闭，不应写库位账'),
                         parse_date_value=parse_date_value, api_error=lambda msg, code=400: (jsonify(status='error', msg=msg), code),
                         purchase_return_requires_order=lambda: False,
                         purchase_return_remaining_check=lambda *_a, **_kw: (True, ''),
                         validate_purchase_return_quantity=lambda *_a: (True, ''),
                         find_pending_sales_outbound_by_source_line=lambda order: OutOrder.query.join(OutOrderItem).join(
                             SalesOrderItem, OutOrderItem.source_sales_order_item_id == SalesOrderItem.id
                         ).filter(OutOrder.status == 'pending', SalesOrderItem.sales_order_id == order.id).first(),
                         recalculate_order_total=recalculate_order_total,
                         resolve_item_contract=lambda order, **kwargs: (None, order.contract_no, ''),
                         log_operation=log_operation)
    source = ast.parse((ROOT / 'app/app.py').read_text(encoding='utf-8-sig'))
    for rel in ('app/services/sales_fulfillment.py', 'app/services/sales_dispatch.py',
                'app/services/warehouse_validation.py'):
        source.body.extend(ast.parse((ROOT / rel).read_text(encoding='utf-8-sig')).body)
    lookup = ast.parse((ROOT / 'app/routes/sales_order_lookup.py').read_text(encoding='utf-8-sig'))
    source.body.extend(n for n in ast.walk(lookup)
                       if isinstance(n, ast.FunctionDef) and n.name == 'api_sales_order_selectable')
    shim.get_warehouse_stock_quantities_for_materials = lambda wh, material_ids: {
        key: qty for key, qty in canonical_stock(wh).items() if key in material_ids
    }
    for name in ('api_sales_order_selectable', 'validate_sales_outbound_warehouse',
                 '_has_active_product_sales_source', 'sales_outbound_remaining_check',
                 'recalculate_sales_order', 'sync_sales_order_shipment'):
        route = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == name)
        route.decorator_list = []
        exec(compile(ast.Module(body=[route], type_ignores=[]), 'sales_component_source', 'exec'), shim.__dict__)
    from services.stock_trace import _stage_movement
    shim._stage_movement = _stage_movement
    primitives_source = ast.parse((ROOT / 'app/services/stock_primitives.py').read_text(encoding='utf-8-sig'))
    for name in ('resolve_inventory_warehouse_id', '_stock_location_from_warehouse', '_material_stock_unattributed', '_wh_stock_guards',
                 'add_stock', 'deduct_stock_atomic', '_acquire_order_write_lock'):
        fn = next(node for node in primitives_source.body if isinstance(node, ast.FunctionDef) and node.name == name)
        fn.decorator_list = []
        exec(compile(ast.Module(body=[fn], type_ignores=[]), 'sales_component_source', 'exec'), shim.__dict__)
    shim.__dict__.update(is_read_only_role=is_read_only_role, read_only_path_denied=read_only_path_denied,
                         READ_ONLY_ALLOWED_POST_ENDPOINTS=READ_ONLY_ALLOWED_POST_ENDPOINTS,
                         READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS=READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS,
                         READ_ONLY_DENY_MSG=READ_ONLY_DENY_MSG, WRITE_RESTRICTED_ROLES=WRITE_RESTRICTED_ROLES,
                         WRITE_RESTRICTED_SELF_GATED_ENDPOINTS=WRITE_RESTRICTED_SELF_GATED_ENDPOINTS,
                         wants_json_error_response=lambda: request.is_json)
    from core.request_hooks import enforce_read_only_role
    app.before_request(enforce_read_only_role)
    app.add_url_rule('/api/sales_order/selectable', view_func=shim.api_sales_order_selectable)
    monkeypatch.setitem(sys.modules, 'app', shim)
    # 路由现在直接导入服务；测试替身绑定在实际取值的位置。
    for module in (sales_routes, outbound_routes):
        for name, value in vars(shim).items():
            if not name.startswith('__') and name in vars(module):
                monkeypatch.setattr(module, name, value)
    monkeypatch.setitem(sys.modules, 'services.stock_primitives', shim)
    import core.settings as _core_settings
    monkeypatch.setattr(_core_settings, 'location_management_enabled', lambda: settings['location'])
    monkeypatch.setattr(_core_settings, 'allow_negative_stock', lambda: False)
    monkeypatch.setattr(_core_settings, 'price_dimension_enabled', lambda: settings['price'])
    monkeypatch.setattr(sales_routes, '_sales_push_shortages', lambda warehouse, quantities, **kwargs: [])

    with app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.create_all()
        db.session.add_all([
            User(id=1, username='audit-warehouse', password_hash='synthetic', role='warehouse'),
            User(id=2, username='audit-finance', password_hash='synthetic', role='finance'),
            Customer(id=1, code='C1', name='合成客户甲'), Customer(id=2, code='C2', name='合成客户乙'),
            Warehouse(id=1, code='WH-A', name='甲仓'), Warehouse(id=2, code='WH-B', name='乙仓'),
            Material(id=1, code='M1', name='选单物料', stock=14),
        ])
        db.session.flush()
        db.session.add_all([StockTransaction(material_id=1, warehouse_id=wid, quantity=quantity,
                                             location=name, transaction_type='opening')
                            for wid, quantity, name in ((1, 10, '甲仓'), (2, 4, '乙仓'))])
        for identity, customer, warehouse, status in ((1, 1, 1, 'confirmed'), (2, 1, 2, 'confirmed'),
                                                       (3, 2, 1, 'confirmed'), (4, 1, 1, 'draft')):
            order = SalesOrder(id=identity, order_no=f'AUDIT-{identity}', customer_id=customer,
                               warehouse_id=warehouse, warehouse='甲仓' if warehouse == 1 else '乙仓',
                               status=status, shipment_status='pending', date=date(2026, 12, identity),
                               contract_no=f'合同-{identity}')
            db.session.add(SalesOrderItem(id=identity, sales_order=order, material_id=1,
                                          quantity=6, shipped_quantity=1, price=13.25))
        db.session.commit()
    return app, settings


def client_for(app, actor=1):
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(actor), True
    return client


def test_selectable_applies_price_scope_and_search_before_limit(sales_component):
    app, settings = sales_component
    client = client_for(app)
    url = '/api/sales_order/selectable'
    response = client.get(url, query_string={'limit': 1}).json
    assert response['truncated'] is True
    assert [row['sales_order_no'] for row in response['items']] == ['AUDIT-1']
    found = client.get(url, query_string={'limit': 1, 'search': 'AUDIT-3'}).json['items']
    assert len(found) == 1 and found[0]['sales_order_no'] == 'AUDIT-3'
    assert found[0]['price'] == 13.25 and found[0]['amount'] == 66.25
    settings['price'] = False
    hidden = client.get(url, query_string={'search': 'AUDIT-3'}).json['items']
    assert hidden == [{key: value for key, value in found[0].items() if key not in ('price', 'amount')}]
    assert client.get(url, query_string={'search': 'AUDIT-4'}).json['items'] == []


def test_selection_receipt_replays_same_draft_and_keeps_stock(sales_component):
    app, _ = sales_component
    client = client_for(app)
    url = '/sales/create_outbound_from_selection'
    headers = {'X-Idempotency-Key': 'synthetic-sales-selection'}
    body = {'items': [{'sales_order_item_id': 1, 'quantity': 2}]}
    first = client.post(url, json=body, headers=headers)
    assert first.status_code == 200, first.json
    replay = client.post(url, json=body, headers=headers)
    assert replay.status_code == 200 and replay.json == first.json
    assert client.post(url, json={'items': [{'sales_order_item_id': 1, 'quantity': 3}]}, headers=headers).status_code == 409
    assert client.post(url, json=body).status_code == 400
    with app.app_context():
        outbound = OutOrder.query.one()
        assert (outbound.status, outbound.warehouse, outbound.customer, outbound.total_amount) == ('pending', '甲仓', '合成客户甲', 26.50)
        assert (outbound.items[0].source_sales_order_item_id, outbound.items[0].quantity) == (1, 2)
        assert db.session.get(SalesOrderItem, 1).shipped_quantity == 1
        assert db.session.get(Material, 1).stock == 14
        assert MobileApiRequest.query.one().status_code == 200


def test_selection_rejects_wrong_customer_warehouse_state_and_quantities(sales_component):
    app, settings = sales_component
    client = client_for(app)
    url = '/sales/create_outbound_from_selection'
    for selected, qty in (((1, 2), 1), ((1, 3), 1), ((4,), 1), ((1,), 6), ((999,), 1), ((1,), 0)):
        response = client.post(url, json={'items': [{'sales_order_item_id': i, 'quantity': qty} for i in selected]},
                               headers={'X-Idempotency-Key': 'retry-after-validation'})
        assert response.status_code == 400, response.json
    body = {'items': [{'sales_order_item_id': 1, 'quantity': 2}]}
    assert client_for(app, 2).post(url, json=body).status_code == 403
    settings['location'] = True
    headers = {'X-Idempotency-Key': 'retry-after-validation'}
    assert client.post(url, json=body, headers=headers).status_code == 400
    with app.app_context():
        assert OutOrder.query.count() == MobileApiRequest.query.count() == 0
    response = client.post(url, json={**body, 'location': '甲仓-A1'}, headers=headers)
    assert response.status_code == 200, response.json
    with app.app_context():
        assert OutOrder.query.one().location == '甲仓-A1'
        assert MobileApiRequest.query.one().status_code == 200


def test_manual_draft_uses_its_warehouse_and_respects_explicit_strict_mode(sales_component):
    app, settings = sales_component
    client = client_for(app)
    url = '/out_order/add'
    body = {'business_type': '销售出库', 'customer': '合成现销客户', 'warehouse_id': 2,
            'date': date.today().isoformat(), 'items': [{'code': 'M1', 'quantity': 3, 'price': 9}]}
    settings['strict'] = True
    assert client.post(url, json=body).status_code == 400
    settings['strict'] = False
    assert client.post(url, json={**body, 'warehouse_id': None}).status_code == 400
    response = client.post(url, json=body)
    assert response.status_code == 200, response.json
    with app.app_context():
        outbound = OutOrder.query.one()
        assert (outbound.status, outbound.warehouse, outbound.customer) == (
            'pending', '乙仓', '合成现销客户')
        assert outbound.source_sales_order_id is None and outbound.items[0].source_sales_order_item_id is None
        assert outbound.total_amount == 27 and db.session.get(Material, 1).stock == 14
    result = client.post(f"/out_order/{response.json['id']}/complete", json={})
    assert result.status_code == 200, result.json
    with app.app_context():
        assert db.session.get(Material, 1).stock == 11
        log = OperationLog.query.filter_by(operation_type='完成销售出库', target_type='out_order').one()
        assert (log.target_id, log.user_id) == (response.json['id'], 1)
        movement = StockTransaction.query.filter_by(transaction_type='out').one()
        assert (movement.quantity, movement.warehouse_id) == (-3, 2)
        assert movement.location == '乙仓'
        assert db.session.get(SalesOrderItem, 1).shipped_quantity == 1


def test_linked_draft_updates_only_its_source_row_when_posted(sales_component):
    app, _ = sales_component
    client = client_for(app)
    response = client.post('/sales/create_outbound_from_selection', json={
        'items': [{'sales_order_item_id': 1, 'quantity': 3}],
    })
    assert response.status_code == 200, response.json
    complete_url = f"/out_order/{response.json['id']}/complete"
    result = client.post(complete_url, json={})
    assert result.status_code == 200, result.json
    assert client.post(complete_url, json={}).status_code == 400
    with app.app_context():
        outbound = OutOrder.query.one()
        assert outbound.status == 'completed'
        assert db.session.get(Material, 1).stock == 11
        log = OperationLog.query.filter_by(operation_type='完成销售出库', target_type='out_order').one()
        assert (log.target_id, log.user_id) == (response.json['id'], 1)
        movement = StockTransaction.query.filter_by(transaction_type='out').one()
        assert (movement.quantity, movement.warehouse_id) == (-3, 1)
        assert movement.location == '甲仓'
        assert db.session.get(SalesOrderItem, 1).shipped_quantity == 4
        assert db.session.get(SalesOrderItem, 2).shipped_quantity == 1
        assert db.session.get(SalesOrder, 1).shipment_status == 'partial'


def test_custom_outbound_print_omits_prices_but_keeps_quantity(sales_component, tmp_path):
    app, settings = sales_component
    app.static_folder = str(tmp_path)
    book = Workbook()
    sheet = book.active
    sheet.append(['{order.order_no}', '{total_amount}', '{order.total_amount}'])
    sheet.append(['{item.quantity}', '{item.price}', '{item.amount}'])
    book.save(tmp_path / 'audit.xlsx')
    book.close()
    with app.app_context():
        db.session.add(OutOrderPrintTemplate(id=1, name='合成销售打印', template_type='excel',
                                            excel_template_path='/static/audit.xlsx', is_default=True))
        db.session.commit()
    client = client_for(app)
    created = client.post('/sales/create_outbound_from_selection', json={
        'items': [{'sales_order_item_id': 1, 'quantity': 2}],
    })
    assert created.status_code == 200, created.json
    url = f"/out_order/{created.json['id']}/print_excel?template_id=1"

    def workbook_rows():
        response = client.get(url)
        assert response.status_code == 200, response.json
        result = load_workbook(BytesIO(response.data))
        try:
            return list(result.active.values)
        finally:
            result.close()

    visible = workbook_rows()
    assert tuple(float(v) for v in visible[0][1:]) == (26.50, 26.50)
    assert tuple(float(v) for v in visible[1]) == (2, 13.25, 26.50)
    settings['price'] = False
    hidden = workbook_rows()
    assert hidden[0][0] == visible[0][0] and float(hidden[1][0]) == 2
    assert all(v in (None, '') for row in hidden[:2] for v in row[1:])


def test_selectable_line_dates(sales_component):
    from datetime import timedelta
    app, settings = sales_component
    with app.app_context():
        order = db.session.get(SalesOrder, 1)
        order.delivery_date = date.today() + timedelta(days=5)
        later = SalesOrderItem(id=5, sales_order=order, material_id=1, quantity=4, price=9)
        later.delivery_date = date.today() - timedelta(days=1)
        db.session.add(later)
        db.session.commit()
    client = client_for(app)
    for price in (True, False):
        settings['price'] = price
        rows = client.get('/api/sales_order/selectable?search=AUDIT-1').json['items']
        assert [(r['sales_order_item_id'], r['delivery_date'], r['is_overdue']) for r in rows] == [
            (5, (date.today() - timedelta(days=1)).isoformat(), True),
            (1, (date.today() + timedelta(days=5)).isoformat(), False)]
        assert all(('price' in r) == price for r in rows)
