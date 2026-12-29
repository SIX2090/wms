"""Isolated SQLite component checks for the sales fulfillment workflow."""
import ast
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest
from flask import Flask, jsonify, request
from flask_login import LoginManager, current_user
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))

from db import db
from models import (AfterSaleOutOrder, AfterSaleOutOrderItem, Customer, DocumentPushLine, InOrder,
                    InOrderItem, Material, OperationAudit, OutOrder, OutOrderItem, SalesOrder,
                    SalesOrderItem, SystemSetting, User, Warehouse)
from routes.sales_fulfillment import register_sales_fulfillment_routes
from services.document_edit_guard import HEADER, document_row_revision
from services.sales_fulfillment import contract_fulfillment_rows, sales_warehouse_availability
from utils import (READ_ONLY_ALLOWED_POST_ENDPOINTS, READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS, READ_ONLY_DENY_MSG,
                   STOCK_COMPARE_EPSILON, WRITE_RESTRICTED_ROLES, WRITE_RESTRICTED_SELF_GATED_ENDPOINTS,
                   is_read_only_role, read_only_path_denied, round_money_product, round_to_2_decimals)


@pytest.fixture
def fulfillment_component(monkeypatch):
    app = Flask('sales-fulfillment-component')
    app.config.update(TESTING=True, SECRET_KEY='synthetic-only', SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
    app.jinja_loader = ChoiceLoader([
        DictLoader({'base.html': '<meta content="{{ document_revision.token if document_revision is defined else "" }}">{% block content %}{% endblock %}'}),
        FileSystemLoader(str(ROOT / 'app' / 'templates')),
    ])
    app.jinja_env.filters['quantity'] = str
    db.init_app(app)
    login = LoginManager(app)
    login.user_loader(lambda identity: db.session.get(User, int(identity)))
    register_sales_fulfillment_routes(app)
    app.add_url_rule('/report/view/<report_type>', 'report_view', lambda report_type: report_type)
    for endpoint in ('sales_order_detail', 'out_order_detail', 'in_order_detail', 'after_sale_out_detail'):
        app.add_url_rule(f'/{endpoint}/<int:id>', endpoint, lambda id: str(id))

    shim = ModuleType('app')
    shim.STOCK_COMPARE_EPSILON = STOCK_COMPARE_EPSILON
    shim.db, shim.SalesOrder, shim.OperationAudit = db, SalesOrder, OperationAudit
    shim.get_request_ip = lambda: '127.0.0.1'
    shim.get_active_warehouses = lambda: Warehouse.query.all()
    shim.validate_sales_warehouse = lambda value=None, warehouse_id=None: (
        (db.session.get(Warehouse, warehouse_id), None) if warehouse_id in (1, 2) else (None, '请选择有效仓库'))
    shim.get_warehouse_stock_quantities = lambda warehouse: {1: 12 if warehouse.id == 1 else 100}
    shim.get_committed_quantities = lambda warehouse_id: {1: 12 if warehouse_id == 1 else 0}
    shim.find_pending_sales_outbound_by_source_line = lambda order: OutOrder.query.filter_by(
        source_sales_order_id=order.id, status='pending').first()
    shim.__dict__.update(round_money_product=round_money_product, round_to_2_decimals=round_to_2_decimals)
    code = (ROOT / 'app' / 'app.py').read_text(encoding='utf-8-sig')
    original = ast.parse(code)
    original.body.extend(ast.parse((ROOT / 'app/services/sales_fulfillment.py').read_text(encoding='utf-8-sig')).body)
    from services import stock_primitives
    monkeypatch.setattr(stock_primitives, 'get_warehouse_stock_quantities', shim.get_warehouse_stock_quantities)
    monkeypatch.setattr(stock_primitives, 'get_committed_quantities', shim.get_committed_quantities)
    monkeypatch.setattr(stock_primitives, 'get_warehouse_stock_quantities_for_materials',
                        lambda wh, material_ids: {
                            mid: qty for mid, qty in shim.get_warehouse_stock_quantities(wh).items()
                            if mid in material_ids
                        })
    for name in ('recalculate_sales_order',):
        function = next(node for node in original.body if isinstance(node, ast.FunctionDef) and node.name == name)
        function.decorator_list = []
        exec(compile(ast.Module(body=[function], type_ignores=[]), 'app.py', 'exec'), shim.__dict__)
    shim.__dict__.update(request=request, current_user=current_user, jsonify=jsonify,
                         is_read_only_role=is_read_only_role, read_only_path_denied=read_only_path_denied,
                         READ_ONLY_ALLOWED_POST_ENDPOINTS=READ_ONLY_ALLOWED_POST_ENDPOINTS,
                         READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS=READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS,
                         READ_ONLY_DENY_MSG=READ_ONLY_DENY_MSG, WRITE_RESTRICTED_ROLES=WRITE_RESTRICTED_ROLES,
                         WRITE_RESTRICTED_SELF_GATED_ENDPOINTS=WRITE_RESTRICTED_SELF_GATED_ENDPOINTS,
                         wants_json_error_response=lambda: request.is_json)
    from core.request_hooks import enforce_read_only_role
    app.before_request(enforce_read_only_role)
    monkeypatch.setitem(sys.modules, 'app', shim)

    with app.app_context():
        assert db.engine.url.database == ':memory:'
        db.create_all()
        db.session.add_all([
            User(id=1, username='销售甲', password_hash='fixture', role='sales'),
            User(id=2, username='销售乙', password_hash='fixture', role='sales'),
            User(id=3, username='财务', password_hash='fixture', role='finance'),
            Customer(id=1, code='C1', name='客户'),
            Material(id=1, code='M1', name='物料'),
            Material(id=2, code='M2', name='替换物料'),
            Warehouse(id=1, code='WA', name='A仓'), Warehouse(id=2, code='WB', name='B仓'),
            SystemSetting(key='price_dimension_enabled', value='1'),
        ])
        db.session.flush()
        order = SalesOrder(id=1, order_no='SO1', customer_id=1, warehouse='A仓', warehouse_id=1,
                           status='confirmed', shipment_status='partial', contract_no='HT-A',
                           date=date(2026, 12, 1), delivery_date=date(2026, 12, 20), total_amount=1130)
        item = SalesOrderItem(id=1, sales_order=order, quantity=10, shipped_quantity=6,
                              material_id=1, price=113, tax_rate=.13)
        db.session.add_all([order, item])
        shim.recalculate_sales_order(order)
        for identity, number, status, quantity in ((1, 'OUT-6', 'completed', 6), (2, 'DRAFT-3', 'pending', 3)):
            outbound = OutOrder(id=identity, order_no=number, source_sales_order_id=order.id,
                                warehouse='A仓', status=status, business_type='销售出库')
            db.session.add(OutOrderItem(id=identity, out_order=outbound, source_sales_order_item_id=1,
                                       material_id=1, quantity=quantity, price=113, amount=quantity * 113))
        inbound = InOrder(id=1, order_no='RETURN-2', status='completed', warehouse='B仓', customer_id=1,
                          business_type='销售退货入库')
        db.session.add(InOrderItem(id=1, in_order=inbound, source_sales_order_item_id=1, material_id=1,
                                  quantity=2, price=113, amount=226, contract_no='HT-A'))
        after = AfterSaleOutOrder(id=1, order_no='REPLACE-1', status='completed', warehouse='B仓')
        db.session.add(AfterSaleOutOrderItem(id=1, after_sale_out_order=after, material_id=2,
                                            quantity=1, price=0, amount=0))
        db.session.add(DocumentPushLine(source_document_type='sales_return', source_document_id=1,
            source_document_no='RETURN-2', source_item_id=1, target_document_type='after_sale_out',
            target_document_id=1, target_document_no='REPLACE-1', target_item_id=1, pushed_quantity=1,
            created_by=1, request_id='replace-1', status='active'))
        db.session.commit()
    return app


def _signed_client(app, actor):
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(actor), True
    with app.app_context():
        revision = document_row_revision('sales', db.session.get(SalesOrder, 1), actor)
    return client, revision


def test_amend_confirmed_sale(fulfillment_component):
    app = fulfillment_component
    client, revision = _signed_client(app, 1)
    other, other_revision = _signed_client(app, 2)
    path = '/sales/1/amend'
    assert client.get(path).status_code == 200

    def post(quantity, price=None, *, token=revision, browser=client):
        return browser.post(path, headers={HEADER: token}, json={
            'reason': '客户调整', 'delivery_date': '2026-12-22',
            'items': [{'id': 1, 'quantity': quantity, 'price': price}],
        })

    assert post(8, token='').json['code'] == 'DOCUMENT_REVISION_REQUIRED'
    assert '不能低于' in post(5).json['msg']
    assert 'DRAFT-3（3）' in post(8).json['msg']
    assert 'DRAFT-3' in post(10, 150).json['msg']
    with app.app_context():
        assert OperationAudit.query.count() == 0
        assert db.session.get(SalesOrderItem, 1).quantity == 10
        db.session.get(OutOrder, 2).status = 'cancelled'
        db.session.commit()
    assert post(8, 150).status_code == 200
    assert post(8, 150).json['code'] == 'DOCUMENT_EDIT_CONFLICT'
    assert post(9, token=other_revision, browser=other).json['code'] == 'DOCUMENT_EDIT_CONFLICT'
    assert '客户调整' in client.get(path).get_data(as_text=True)
    finance, token = _signed_client(app, 3)
    assert post(9, token=token, browser=finance).status_code == 403
    with app.app_context():
        order = db.session.get(SalesOrder, 1)
        before, future = sorted(order.items, key=lambda row: row.id)
        assert (before.id, before.quantity, before.shipped_quantity, before.price) == (1, 6, 6, 113)
        assert (future.quantity, future.shipped_quantity, future.price) == (2, 0, 150)
        assert (order.total_amount, order.shipped_amount, order.remaining_amount) == (978, 678, 300)
        assert db.session.get(OutOrderItem, 1).amount == 678
        assert db.session.get(InOrderItem, 1).amount == 226
        audit = OperationAudit.query.one()
        assert audit.reason == '客户调整' and audit.user_id == 1
        assert '2026-12-20' in audit.old_data and '2026-12-22' in audit.new_data


def test_sales_warehouse_availability(fulfillment_component):
    app = fulfillment_component
    client, _ = _signed_client(app, 1)
    with app.app_context():
        a = db.session.get(Warehouse, 1)
        order = db.session.get(SalesOrder, 1)
        earlier = SalesOrder(order_no='SO-EARLIER', customer_id=order.customer_id, warehouse=a.name,
                             warehouse_id=a.id, status='confirmed', shipment_status='pending',
                             delivery_date=date(2026, 12, 19))
        db.session.add(SalesOrderItem(sales_order=earlier, material_id=1, quantity=8, shipped_quantity=0))
        db.session.commit()
        assert sales_warehouse_availability(a, [1], order=order)[1] == {
            'physical': 12, 'other_committed': 8, 'available': 4,
        }
    assert client.get('/sales/availability?order_id=1&code=M1').json['items']['M1']['available'] == 4
    assert client.get('/sales/availability?warehouse_id=2&order_id=1&code=M1').json['items']['M1']['available'] == 100
    assert client.get('/sales/availability?code=M1').status_code == 400
    assert client.get('/sales/availability?warehouse_id=99999999999999999999&code=M1').status_code == 400
    selection = client.get('/sales/availability/selection?order_id=1').json['items']['1']
    assert (selection['available'], selection['open_draft'], selection['pushable']) == (4, 'DRAFT-3', 0)


def test_contract_fulfillment_rows(fulfillment_component):
    from io import BytesIO
    from openpyxl import load_workbook

    app = fulfillment_component
    finance, _ = _signed_client(app, 3)
    with app.app_context():
        # Same customer/material, different contract and actual outbound warehouse.
        other_order = SalesOrder(id=2, order_no='SO2', customer_id=1, warehouse='A仓', warehouse_id=1,
                                 status='closed', shipment_status='closed', contract_no='HT-B')
        other_line = SalesOrderItem(id=2, sales_order=other_order, quantity=5, shipped_quantity=4,
                                    material_id=1, price=200, tax_rate=.13)
        other_ship = OutOrder(order_no='OUT-B', source_sales_order_id=2, warehouse='B仓',
                              status='completed', business_type='销售出库')
        db.session.add_all([other_line, other_ship])
        db.session.flush()
        db.session.add(OutOrderItem(out_order=other_ship, material_id=1, quantity=4, price=200, amount=800,
                                   source_sales_order_item_id=2))
        legacy = InOrder(order_no='LEGACY-RET', source_sales_order_id=2, warehouse='A仓',
                         business_type='销售退货入库', status='completed', customer_id=1)
        db.session.add(InOrderItem(in_order=legacy, material_id=1, quantity=1, price=200, amount=200))
        db.session.commit()
        rows = contract_fulfillment_rows(SalesOrder.query, db.session.get(Warehouse, 1), contract='HT-A')
        row, = rows
        assert [row[key] for key in ('ordered', 'held', 'shipped', 'returned', 'net', 'pending',
                                    'replacement', 'closed_balance')] == [10, 3, 6, 2, 4, 4, 1, 0]
        assert row['references']['returned'] == {(1, 'RETURN-2', 'B仓')}
        assert row['references']['replacement'] == {(1, 'REPLACE-1', 'B仓')}
        needs_review, = contract_fulfillment_rows(SalesOrder.query, db.session.get(Warehouse, 1), unresolved=True)
        assert (needs_review['contract'], needs_review['closed_balance'], needs_review['returned']) == ('HT-B', 1, 0)
        assert 'LEGACY-RET' in str(needs_review['references']['unlinked_return'])
    path = '/sales/contracts/fulfillment'
    query = '?warehouse_id=1&contract=HT-A&customer_id=1&material=M1'
    html = finance.get(path + query).get_data(as_text=True)
    printed = finance.get(path + query + '&format=print').get_data(as_text=True)
    assert all(marker in html and marker in printed for marker in ('SO1', 'RETURN-2', 'REPLACE-1', 'B仓'))
    exported = finance.get(path + query + '&format=xlsx')
    assert exported.status_code == 200
    workbook = load_workbook(BytesIO(exported.data), read_only=True)
    try:
        headings, values = tuple(workbook['合同履约明细'].values)
        assert dict(zip(headings, values))['净实发'] == 4
        assert dict(zip(headings, values))['退货单据 / 实际仓'] == 'RETURN-2 / B仓'
        headings, totals = tuple(workbook['合同履约汇总'].values)
        assert dict(zip(headings, totals))['累计补发'] == 1
    finally:
        workbook.close()
    assert finance.get(path + '?format=xlsx').status_code == 400
    assert 'SO1' not in finance.get(path + '?warehouse_id=2').get_data(as_text=True)


def test_sales_execution_context_groups_money_and_filters_order_lines(fulfillment_component, monkeypatch):
    from services.sales_report_print import sales_execution_context

    app = fulfillment_component
    from services import sales_report_print
    monkeypatch.setattr(sales_report_print, '_sales_report_filters_context', lambda: {'warehouse_id': 1})
    monkeypatch.setattr(sales_report_print, '_sales_report_orders',
                        lambda: SalesOrder.query.order_by(SalesOrder.id).all())
    with app.app_context():
        original = db.session.get(SalesOrder, 1)
        original.currency = 'CNY'
        original.items[0].contract_no = 'HT-A'
        original.items[0].tax_included_amount = 1130
        # A separate line with the same material is not part of HT-A.
        sibling = SalesOrderItem(sales_order=original, quantity=1, material_id=1,
                                 contract_no='HT-B', price=200, tax_included_amount=200)
        original.total_amount = 1330
        foreign = SalesOrder(order_no='SO-USD', warehouse='A仓', warehouse_id=1, customer_id=1,
                             status='confirmed', currency='USD', total_amount=100)
        unknown = SalesOrder(order_no='SO-UNKNOWN', warehouse='A仓', warehouse_id=1, customer_id=1,
                             status='confirmed', currency='', total_amount=5)
        db.session.add_all([sibling, foreign, unknown])
        db.session.flush()

        with app.test_request_context('/sales/execution_report?warehouse_id=1'):
            context = sales_execution_context()
            assert context['total_amount'] is None
            assert [(group['currency'], group['amount']) for group in context['currency_totals']] == [
                ('CNY', 1330), ('USD', 100),
            ]
            assert context['rows'][-1]['review'] == '币别待核'

        with app.test_request_context('/sales/execution_report?warehouse_id=1&contract_no=HT-A'):
            row, = sales_execution_context()['rows']
            assert (row['line_id'], row['currency'], row['contract_no'], row['held']) == (1, 'CNY', 'HT-A', 3)
            assert (row['amount'], row['shipped_amount'], row['returned_amount'], row['net_shipped_amount']) == (
                1130, 678, 226, 452,
            )
            assert row['return_numbers'] == 'RETURN-2' and row['material_name'] == 'M1 物料'


def test_statement_return_links(fulfillment_component):
    from services.sales_returns import statement_return_links

    with fulfillment_component.app_context():
        detail = db.session.get(InOrderItem, 1)
        assert not statement_return_links([detail])
        link = DocumentPushLine(source_document_type='sales_out', source_document_id=1,
                                source_document_no='OUT-6', source_item_id=1,
                                target_document_type='sales_return', target_document_id=1,
                                target_document_no='RETURN-2', target_item_id=1,
                                pushed_quantity=2, created_by=1, request_id='historical-return', status='active')
        db.session.add(link)
        db.session.flush()
        (found, source), = statement_return_links([detail])[(1, 1)]
        assert found.id == link.id and source.id == 1
        link.source_item_id = 999
        db.session.flush()
        (_, source), = statement_return_links([detail])[(1, 1)]
        assert source is None


def test_statement_return_source(fulfillment_component):
    from services.sales_returns import statement_return_source

    with fulfillment_component.app_context():
        detail = db.session.get(InOrderItem, 1)
        sale = detail.source_sales_order_item.sales_order
        other = Customer(id=2, code='C2', name=sale.customer.name + ' ')
        db.session.add(other)
        db.session.flush()
        assert other.name.strip() == sale.customer.name
        detail.in_order.customer_id = 2
        _, source, party, reason = statement_return_source(detail, [])
        assert source.id == 1 and party.id == 1
        assert reason == '退货单客户与来源客户不一致'
        detail.in_order.customer_id = None
        assert statement_return_source(detail, [(
            type('Link', (), {'source_document_id': 1, 'source_document_no': 'OUT-6',
                              'target_document_no': 'RETURN-2'})(), None)])[3] == '原出库明细缺失、未完成或关联不一致'
        assert statement_return_source(detail, [])[3] == ''


def test_amend_quantity_preserves_unset_delivery_date(fulfillment_component):
    app = fulfillment_component
    with app.app_context():
        db.session.get(OutOrder, 2).status = 'cancelled'
        db.session.commit()
    client, token = _signed_client(app, 1)
    path = '/sales/1/amend'
    response = client.post(path, headers={HEADER: token}, json={
        'reason': '只改数量', 'items': [{'id': 1, 'quantity': 9}],
    })
    assert response.status_code == 200, response.json
    with app.app_context():
        assert db.session.get(SalesOrder, 1).delivery_date == date(2026, 12, 20)
        assert db.session.get(SalesOrderItem, 1).quantity == 9
        assert db.session.get(SalesOrderItem, 1).price == 113
    client, token = _signed_client(app, 1)
    response = client.post(path, headers={HEADER: token}, json={
        'reason': '客户暂未确定新交期', 'delivery_date': None,
    })
    assert response.status_code == 200, response.json
    with app.app_context():
        assert db.session.get(SalesOrder, 1).delivery_date is None
        assert db.session.get(SalesOrderItem, 1).quantity == 9
    with app.app_context():
        SystemSetting.query.filter_by(key='price_dimension_enabled').one().value = '0'
        db.session.commit()
    html = client.get(path).get_data(as_text=True)
    assert '部分发货后改价' not in html and '含税单价' not in html


def test_line_delivery_independent(fulfillment_component):
    with fulfillment_component.app_context():
        order = SalesOrder(id=2, order_no='SO-DATES', customer_id=1, warehouse='A仓', warehouse_id=1,
                           delivery_date=date(2027, 1, 1), status='confirmed', contract_no='HT-DATES')
        first = SalesOrderItem(id=2, sales_order=order, quantity=4, shipped_quantity=0, material_id=1, price=5)
        second = SalesOrderItem(id=3, sales_order=order, quantity=6, shipped_quantity=6, material_id=1, price=5)
        first.delivery_date, second.delivery_date = date(2027, 1, 10), date(2027, 1, 25)
        shipment = OutOrder(order_no='SHIP-6', source_sales_order_id=2, warehouse='A仓',
                            status='completed', business_type='销售出库')
        db.session.add_all([order, first, second, shipment])
        db.session.flush()
        db.session.add(OutOrderItem(out_order=shipment, material_id=1, quantity=6, price=5, amount=30,
                                    source_sales_order_item_id=3))
        db.session.commit()
        db.session.remove()
        rows = contract_fulfillment_rows(SalesOrder.query, db.session.get(Warehouse, 1), contract='HT-DATES')
        assert sorted((r['line_id'], r['delivery_date'], r['shipped']) for r in rows) == [
            (2, date(2027, 1, 10), 0), (3, date(2027, 1, 25), 6)]
        assert db.session.get(SalesOrderItem, 2).delivery_date == date(2027, 1, 10)
        assert db.session.get(SalesOrderItem, 3).delivery_date == date(2027, 1, 25)
