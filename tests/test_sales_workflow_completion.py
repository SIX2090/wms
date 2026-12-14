"""Offline regressions for sales report and return source rules."""

from pathlib import Path
import sys
from types import SimpleNamespace as Record

import pytest


APP_DIR = Path(__file__).resolve().parents[1] / 'app'
sys.path.insert(0, str(APP_DIR))


def test_return_rate_does_not_borrow_another_customers_shipments():
    from services.aging_return_reports import aggregate_return_quality_rows

    rows = aggregate_return_quality_rows([
        {'direction': 'sales', 'order_no': 'RET-1', 'party': '甲', 'material_id': 11, 'quantity': 2},
    ], {('sales', 11, '乙'): 100, ('sales', 11): 100})

    assert rows[0]['base_quantity'] == 0
    assert rows[0]['return_rate_pct'] is None


@pytest.mark.parametrize('rate,untaxed,tax', [(None, 113, 0), (0, 113, 0), (.13, 100, 13)])
def test_sales_outflow_tax_amounts(rate, untaxed, tax):
    from services.sales_report_analytics import sales_outflow_tax_amounts

    fields = sales_outflow_tax_amounts(113, rate)

    assert fields == {'tax_rate': rate, 'untaxed_amount': untaxed, 'tax_amount': tax}


def test_add_sales_trend_return():
    from services.sales_report_analytics import add_sales_trend_return

    months = {}
    add_sales_trend_return(months, '2026-12', 226)

    assert months['2026-12']['orders'] == 0
    assert months['2026-12']['amount'] - months['2026-12']['return_amount'] == -226


def test_sales_trend_month():
    from services.sales_report_analytics import sales_trend_month

    months = {}
    sales_trend_month(months, '2026-12')['orders'] = 3
    assert sales_trend_month(months, '2026-12')['orders'] == 3
    assert sales_trend_month(months, '2026-11')['orders'] == 0


def test_dates_in_order():
    from pydantic import ValidationError
    from routes.sales_quote import QuoteInput

    with pytest.raises(ValidationError, match='有效期不能早于'):
        QuoteInput.model_validate({'customer_id': 1, 'date': '2026-12-10', 'valid_until': '2026-12-09',
            'currency': 'CNY', 'items': [{'code': 'M', 'quantity': 1, 'price': 113, 'tax_rate': .13}]})


def test_sales_return_customer():
    from services.sales_returns import sales_return_customer

    shipment = Record(out_order=Record(customer='同名客户'))
    line = Record(sales_order=Record(customer_id=2))
    assert sales_return_customer(shipment, line) == 2


def test_has_completed_shipment_return(monkeypatch):
    from services import sales_returns

    monkeypatch.setattr(sales_returns, 'returned_by_shipment', lambda shipment_id: {shipment_id: 0})
    assert sales_returns.has_completed_shipment_return(Record(id=11)) is False
    monkeypatch.setattr(sales_returns, 'returned_by_shipment', lambda shipment_id: {shipment_id: 2})
    assert sales_returns.has_completed_shipment_return(Record(id=11)) is True


def test_sales_return_terms():
    from services.sales_returns import sales_return_terms

    master = Record(contract_no='HT-C', contract_id=40, contract=None, project_name='项目', customer_id=1)
    sales_line = Record(id=7, material_id=8, sales_order=master, contract_no='HT-B', contract_id=30,
                        contract=None, project_name='项目', price=80, tax_rate=.13)
    outbound = Record(contract_no='HT-C', contract_id=40, contract=None, project_name='', source_sales_order=master)
    row = Record(out_order=outbound, source_sales_order_item=sales_line, source_sales_order_item_id=7,
                 material_id=8, price=113, contract_no='HT-A', contract_id=20,
                 contract=Record(contract_no='HT-A', project_name='工程'), project_name='工程')

    assert sales_return_terms(row) == (sales_line, 20, 'HT-A', '工程', 113)


def test_check_shipment_return():
    from datetime import date
    from flask import Flask
    from db import db
    from models import Customer, DocumentPushLine, InOrder, InOrderItem, Material, OutOrder, OutOrderItem, SalesOrder, SalesOrderItem, User
    from services.sales_returns import check_shipment_return, returned_by_shipment

    component = Flask('sales-return-component')
    component.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
    db.init_app(component)
    with component.app_context():
        assert db.engine.url.database == ':memory:'
        db.create_all()
        cust = Customer(code='AUD-A', name='客户甲')
        material = Material(code='AUD-M', name='物料', price=80)
        actor = User(username='audit-warehouse', password_hash='fixture', role='warehouse')
        db.session.add_all([cust, material, actor])
        db.session.flush()
        sales = SalesOrder(order_no='AUD-SO', customer_id=cust.id, contract_no='HT-A')
        db.session.add(sales)
        db.session.flush()
        sales_item = SalesOrderItem(sales_order=sales, material_id=material.id, quantity=10,
                                    shipped_quantity=10, price=113, tax_rate=.13)
        db.session.add(sales_item)
        db.session.flush()
        rows = []
        for index, quantity in enumerate([6, 4], start=1):
            shipment = OutOrder(order_no=f'AUD-OUT-{index}', date=date.today(), business_type='销售出库',
                                status='completed', warehouse='A仓', source_sales_order_id=sales.id)
            db.session.add(shipment)
            db.session.flush()
            row = OutOrderItem(out_order=shipment, material_id=material.id, quantity=quantity, price=113,
                               amount=quantity * 113, source_sales_order_item_id=sales_item.id)
            db.session.add(row)
            rows.append(row)
        db.session.flush()

        shipment = rows[1].out_order

        def build_return(number, quantity, status):
            order = InOrder(order_no=number, customer_id=cust.id, warehouse='B仓', business_type='销售退货入库', status=status)
            db.session.add(order)
            item = InOrderItem(in_order=order, material_id=material.id, quantity=quantity, price=113,
                               amount=quantity * 113, source_sales_order_item_id=sales_item.id, contract_no='HT-A')
            db.session.add(item)
            db.session.flush()
            link = DocumentPushLine(source_document_type='sales_out', source_document_id=shipment.id,
                                    source_document_no=shipment.order_no, source_item_id=rows[1].id,
                                    target_document_type='sales_return', target_document_id=order.id,
                                    target_document_no=order.order_no, target_item_id=item.id,
                                    pushed_quantity=quantity, request_id=number, created_by=actor.id)
            db.session.add(link)
            db.session.flush()
            return order, item, link

        first, _, first_link = build_return('AUD-RET-1', 2, 'completed')
        second, item, link = build_return('AUD-RET-2', 2, 'pending')
        assert returned_by_shipment(rows[0].out_order_id) == {}
        assert returned_by_shipment(shipment.id) == {rows[1].id: 2}
        assert check_shipment_return(second) == (True, '')
        item.quantity, item.amount = 3, 339
        assert '可退数量为 2' in check_shipment_return(second)[1]
        first.status = 'pending'
        assert '可退数量为 2' in check_shipment_return(second)[1]
        assert check_shipment_return(second, posting=True) == (True, '')
        first_link.status = 'released'
        assert check_shipment_return(second) == (True, '')
        item.contract_no = 'HT-B'
        assert '合同' in check_shipment_return(second)[1]
        item.contract_no = 'HT-A'
        item.price, item.amount = 80, 240
        assert '单价' in check_shipment_return(second)[1]
        item.price, item.amount = 113, 339
        link.status = 'released'
        assert '原销售出库' in check_shipment_return(second)[1]


def test_sales_return_and_quote_routes_with_component_database(monkeypatch):
    from datetime import date
    from itertools import count
    from types import ModuleType
    from flask import Flask
    from flask_login import LoginManager
    from routes.sales_quote import quote_revision
    from db import db
    from models import Customer, InOrder, Material, OutOrder, OutOrderItem, SalesOrder, SalesOrderItem, SalesQuotation, User, Warehouse
    from routes.sales_quote import register_sales_quote_routes
    from routes.sales_return import register_sales_return_routes

    component = Flask('sales-routes-component')
    component.config.update(SQLALCHEMY_DATABASE_URI='sqlite:///:memory:', SECRET_KEY='fixture-only', TESTING=True)
    db.init_app(component)
    login = LoginManager(component)
    login.user_loader(lambda id: db.session.get(User, int(id)))
    component.add_url_rule('/in_order/<int:id>', 'in_order_detail', lambda id: str(id))
    component.add_url_rule('/sales/<int:id>', 'sales_order_detail', lambda id: str(id))
    register_sales_quote_routes(component)
    register_sales_return_routes(component)

    shim = ModuleType('app')
    counter = count(1)
    def locked(model, id, expected):
        row = db.session.get(model, id)
        return row, row is not None and row.status in (expected if isinstance(expected, tuple) else (expected,))

    def warehouse(warehouse_id=None):
        return db.session.get(Warehouse, warehouse_id), None

    shim._acquire_order_write_lock = locked
    shim._release_document_push_lines = lambda *args: None
    shim.generate_order_no = lambda prefix: f'{prefix}-COMPONENT-{next(counter)}'
    shim.get_request_ip = lambda: '127.0.0.1'
    shim.location_management_enabled = lambda: False
    shim.material_selectable_filter = lambda _: Material.status == 'active'
    shim.recalculate_order_total = lambda order: setattr(order, 'total_amount', sum(row.amount for row in order.items))
    shim.recalculate_sales_order = lambda order: setattr(order, 'total_amount', sum(row.quantity * row.price for row in order.items))
    shim.sales_return_remaining_check = lambda order: (True, '')
    shim.validate_inventory_warehouse = shim.validate_sales_warehouse = warehouse
    monkeypatch.setitem(sys.modules, 'app', shim)

    day = date.today().isoformat()
    with component.app_context():
        assert db.engine.url.database == ':memory:'
        db.create_all()
        actor = User(username='w', role='admin', password_hash='fixture')
        party = Customer(code='A', name='客户甲')
        material = Material(code='M1', name='测试物料', price=80)
        warehouse_a = Warehouse(code='WH-A', name='甲仓')
        warehouse_b = Warehouse(code='WH-B', name='乙仓')
        db.session.add_all([actor, party, material, warehouse_a, warehouse_b])
        db.session.flush()
        sale = SalesOrder(order_no='ORIGIN', customer_id=party.id, contract_no='HT-A', warehouse=warehouse_a.name)
        db.session.add(sale)
        db.session.flush()
        sale_line = SalesOrderItem(sales_order=sale, material_id=material.id, quantity=10, price=113, shipped_quantity=10)
        shipment = OutOrder(order_no='SHIPMENT', warehouse=warehouse_a.name, status='completed',
                            business_type='销售出库', source_sales_order=sale)
        db.session.add_all([sale_line, shipment])
        db.session.flush()
        source = OutOrderItem(out_order=shipment, material_id=material.id, quantity=4, price=113, amount=452,
                              source_sales_order_item_id=sale_line.id)
        db.session.add(source)
        db.session.flush()
        actor_id, party_id, warehouse_id, return_warehouse_id = actor.id, party.id, warehouse_a.id, warehouse_b.id
        shipment_id, source_id = shipment.id, source.id
        db.session.commit()

    client = component.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(actor_id), True
    returned = client.post('/sales/returns/new', json={'shipment_id': shipment_id, 'warehouse_id': return_warehouse_id,
        'date': day, 'items': [{'source_id': source_id, 'quantity': 2}]})
    assert returned.status_code == 200, returned.json
    with component.app_context():
        order = db.session.get(InOrder, returned.json['id'])
        assert order.customer_id == party_id
        assert order.warehouse == '乙仓'
        assert order.items[0].contract_no == 'HT-A'
        assert order.items[0].amount == 226

    saved = client.post('/sales/quotes/save', json={'customer_id': party_id, 'date': day, 'valid_until': day,
        'currency': 'CNY', 'items': [{'code': 'M1', 'quantity': 10, 'price': 113, 'tax_rate': .13}]})
    assert saved.status_code == 200, saved.json
    quote_id = saved.json['id']
    with component.app_context():
        quote = db.session.get(SalesQuotation, quote_id)
        revision = quote_revision(quote, actor_id)
    path = f'/sales/quotes/{quote_id}/action'
    denied = client.post(f'/sales/quotes/{quote_id}/save', json={'customer_id': party_id, 'date': day,
        'valid_until': day, 'currency': 'CNY', 'revision': 'invalid',
        'items': [{'code': 'M1', 'quantity': 9, 'price': 113, 'tax_rate': .13}]})
    assert denied.status_code == 400 and '版本' in denied.json['msg']
    denied = client.post(path, json={'action': 'confirm', 'revision': 'invalid'})
    assert denied.status_code == 400 and '版本' in denied.json['msg']
    assert client.post(path, json={'action': 'confirm', 'revision': revision}).status_code == 200
    payload = {'action': 'convert', 'warehouse_id': warehouse_id}
    converted = client.post(path, json=payload)
    assert converted.status_code == 200, converted.json
    repeated = client.post(path, json=payload)
    assert repeated.status_code == 200 and repeated.json['redirect_url'] == converted.json['redirect_url']
    with component.app_context():
        quote = db.session.get(SalesQuotation, quote_id)
        assert quote.sales_order.total_amount == 1130
        assert quote.sales_order.status == 'draft'
        assert SalesOrder.query.count() == 2


def test_sales_return_order_line():
    from services.sales_returns import sales_return_order_line

    shipment = Record(source_sales_order_id=4, purpose='')
    row = Record(out_order=shipment, source_sales_order_item=None, source_sales_order_item_id=None, material_id=7)
    with pytest.raises(ValueError, match='原出库缺少可核对的销售订单明细'):
        sales_return_order_line(row)
    row.source_sales_order_item_id = 3
    row.source_sales_order_item = Record(id=3, sales_order=Record(id=5), material_id=7)
    with pytest.raises(ValueError, match='归属不一致'):
        sales_return_order_line(row)
    row.source_sales_order_item.sales_order.id = 4
    assert sales_return_order_line(row).id == 3
    row.source_sales_order_item_id = row.source_sales_order_item = shipment.source_sales_order_id = None
    assert sales_return_order_line(row) is None


def test_summarize_contract_movements():
    from services.reconciliation_reports import summarize_contract_movements

    rows = [
        {'line_kind': 'in', 'unit': '件', 'quantity': 6, 'amount': 678, 'currency': 'CNY'},
        {'line_kind': 'return', 'unit': '件', 'quantity': -2, 'amount': -226, 'currency': 'CNY'},
        {'line_kind': 'in', 'unit': '箱', 'quantity': 1, 'amount': 100, 'currency': 'USD'},
        {'line_kind': 'in', 'unit': '件', 'quantity': 1, 'amount': 30, 'currency': '待核'},
    ]
    summary = summarize_contract_movements(rows, True)
    assert summary['currency_totals'] == [{'currency': 'CNY', 'amount': 452}, {'currency': 'USD', 'amount': 100}]
    assert summary['unit_totals'] == [{'unit': '件', 'quantity': 5}, {'unit': '箱', 'quantity': 1}]
    assert '实退（冲减） -2 件' in summary['breakdown_text']
    assert '存在币别待核明细' in summary['breakdown_text']
    masked = summarize_contract_movements(rows, False)
    assert 'currency_totals' not in masked and '226' not in masked['breakdown_text']


def test_quote_revision():
    """Bounded signature tracks actor, content and item order."""
    from datetime import date
    from flask import Flask
    from routes.sales_quote import quote_revision

    app = Flask('quote-revision')
    app.config['SECRET_KEY'] = 'synthetic-test-only'
    quote = Record(id=5, status='draft', date=date.today(), valid_until=date.today(), customer_id=1,
                   currency='CNY', notes='中文', items=[dict(code='A', quantity=1, price=2)])
    with app.app_context():
        length = len(quote_revision(quote, 1))
        quote.items.extend(dict(code=f'柜-{i}', quantity=1, price=i) for i in range(999))
        signed = quote_revision(quote, 1)
        assert len(signed) == length < 1024
        assert signed != quote_revision(quote, 2)
        quote.items.reverse()
        assert signed != quote_revision(quote, 1)
        quote.items.reverse()
        quote.items[-1]['price'] += 1
        assert signed != quote_revision(quote, 1)
