"""公共数值、导入、基础资料和 BOM 返回值的行为边界。"""
from datetime import date, datetime
from io import BytesIO
from types import SimpleNamespace as Row

import pytest
from werkzeug.datastructures import FileStorage

import utils
from tests.test_purchase_selection_search_scope import selection_case


def test_normalize_stock_quantity():
    assert utils.normalize_stock_quantity(0.004) == 0
    assert utils.normalize_stock_quantity(-1.236) == -1.24


def test_is_stock_sufficient():
    assert utils.is_stock_sufficient(2.004, 2)
    assert not utils.is_stock_sufficient(2.004, 2.01)


def test_check_stock_sufficient():
    assert utils.check_stock_sufficient(None, 1) == (False, 0, '物料不存在')
    part = Row(code='M9', stock=1.23)
    ok, available, msg = utils.check_stock_sufficient(part, 1.24)
    assert not ok and available == 1.23 and 'M9' in msg and '1.24' in msg
    assert utils.check_stock_sufficient(part, 1.23) == (True, 1.23, '')


@pytest.mark.parametrize('value', ['nan', '-inf', 'inf', '-1', '', None, 'not-a-number'])
def test_parse_float_value(value):
    assert utils.parse_float_value(value, None) is None
    assert utils.parse_float_value(value, 3.5) == 3.5
    assert utils.parse_float_value('0', None) == 0


def test_parse_int_value():
    assert utils.parse_int_value('xyz', None, minimum=1) is None
    assert utils.parse_int_value('', 0, minimum=1) == 1
    assert utils.parse_int_value('201', maximum=200) == 200


def test_parse_date_value():
    leap = date(2024, 2, 29)
    assert utils.parse_date_value('2024-02-29') == leap
    assert utils.parse_date_value('2025-02-29', leap) == leap
    assert utils.parse_date_value('2025-02-29') is None


def test_parse_bounded_number():
    from app import parse_bounded_number
    assert parse_bounded_number('10', maximum=10) == 10
    for value in (True, -1, 10.01, 'inf', 'NaN'):
        assert parse_bounded_number(value, maximum=10) is None


def test_is_future_date():
    from app import is_future_date
    today = date(2026, 12, 31)
    assert is_future_date(date(2027, 1, 1), today)
    assert not is_future_date(today, today)
    assert not is_future_date(None, today)


def test_parse_api_lines(selection_case):
    w, _, ids = selection_case
    line = {'code': ' M1 ', 'quantity': '2'}
    parsed, error = w.parse_api_lines({'lines': [line]})
    assert error is None
    assert parsed == [(w.db.session.get(w.Material, ids['materials'][0]), 2, line)]
    for bad in (None, {}, {'code': 'M1', 'quantity': 'nan'}, {'code': 'M1', 'quantity': 0}):
        parsed, error = w.parse_api_lines({'lines': [line, bad]})
        assert parsed is None and '第 2 行' in error


def test_purchase_request_item_has_material():
    from app import purchase_request_item_has_material
    assert purchase_request_item_has_material(Row(material_id=9))
    assert purchase_request_item_has_material(Row(material_code='A'))
    assert not purchase_request_item_has_material(Row(material_name='  '))


def test_purchase_request_item_data_has_material():
    from app import purchase_request_item_data_has_material
    assert purchase_request_item_data_has_material({'code': 'M1'})
    assert purchase_request_item_data_has_material({'name': '钢板'})
    assert not purchase_request_item_data_has_material({'material_code': ' '})
    assert not purchase_request_item_data_has_material(['M1'])


def test_serialize_unit():
    assert utils.serialize_unit(None) is None
    assert utils.serialize_unit(Row(id=2, code=None, name='件')) == dict(id=2, code='', name='件')


def test_serialize_supplier():
    supplier = Row(id=7, name='上游', code='S', contact=None, phone=None, address='仓一')
    assert utils.serialize_supplier(supplier) == dict(id=7, name='上游', code='S', contact='', phone='', address='仓一')
    assert utils.serialize_supplier(None) is None


def test_serialize_customer():
    customer = Row(id=8, name='下游', code=None, contact='李', phone='123', address=None)
    assert utils.serialize_customer(customer) == dict(id=8, name='下游', code='', contact='李', phone='123', address='')
    assert utils.serialize_customer(None) is None


def test_serialize_material_legacy():
    material = Row(id=2, name='钢板', code='M2', brand=None, spec=None, purpose=None,
                   stock=2.4, price=None, unit=Row(name='件'))
    assert utils.serialize_material_legacy(material) == dict(
        id=2, name='钢板', code='M2', brand='', spec='', purpose='', stock=2.4, price=0,
        storage_location='', supply_type='', lead_time_days=0, unit='件')
    assert utils.serialize_material_legacy(None) is None


@pytest.fixture
def bom_line():
    return Row(id=3, material_id=8, material=Row(code='B8', name='螺母', spec='M8'),
               quantity=2, unit_id=1, unit_cost=1.5, total_cost=3, scrap_rate='0.01',
               usage=None, remark=None)


def test_serialize_bom_item(bom_line):
    data = utils.serialize_bom_item(bom_line)
    assert data['material_code'] == 'B8' and data['material_spec'] == 'M8'
    assert data['scrap_rate'] == 0.01 and data['total_cost'] == 3
    bom_line.material = None
    assert utils.serialize_bom_item(bom_line)['material_code'] == ''


def test_serialize_bom(bom_line):
    bom = Row(id=2, bom_no='B', product_code='P', product_name='成品', version=3,
              status='active', level=None, total_cost=3, created_at=datetime(2026, 1, 2, 3, 4),
              remark=None, items=[bom_line])
    data = utils.serialize_bom(bom)
    assert data['created_at'] == '2026-01-02 03:04' and data['level'] == 1
    assert [(m['material_id'], m['quantity']) for m in data['materials']] == [(8, 2)]


def test_validate_excel_extension():
    assert utils.validate_excel_extension('采购.XLSX') == (True, '')
    for name in ('', '表.xls', '表.xlsx.html'):
        ok, msg = utils.validate_excel_extension(name)
        assert not ok and msg


def test_validate_excel_size():
    size = 5 * 1024 * 1024
    stream = BytesIO(b'x' * size)
    stream.seek(31)
    assert utils.validate_excel_size(stream) == (True, '')
    assert stream.tell() == 31
    stream.seek(size)
    stream.write(b'x')
    stream.seek(25)
    ok, msg = utils.validate_excel_size(FileStorage(stream=stream, filename='bom.xlsx'))
    assert not ok and '5MB' in msg and stream.tell() == 25


def test_document_warehouse_filter():
    from sqlalchemy import column, create_engine, select, table
    from services.warehouse_scope import document_warehouse_filter
    orders = table('documents', column('warehouse'), column('qty'))
    model = Row(warehouse=orders.c.warehouse)
    assert document_warehouse_filter(model, ' ', None) is None
    with create_engine('sqlite:///:memory:').begin() as conn:
        conn.exec_driver_sql('CREATE TABLE documents (warehouse TEXT, qty INTEGER)')
        conn.execute(orders.insert(), [dict(warehouse=wh, qty=q) for wh, q in
                                      [('一仓', 3), ('A', 2), ('二仓', 4), ('B', 1), (None, 5)]])
        quantities = select(orders.c.qty)
        totals = []
        for name, code in [('一仓', 'A'), ('二仓', 'B')]:
            rows = conn.scalars(quantities.where(document_warehouse_filter(model, name, code))).all()
            totals.append(sum(rows))
        assert totals == [5, 5]
        assert sum(conn.scalars(quantities)) == sum(totals) + 5
