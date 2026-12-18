from types import SimpleNamespace

import pytest

from services.device_quantities import check_device_quantity


@pytest.mark.parametrize('quantity', ['0.01', '0.5', '1.01', '1.5', '24.5', '1.00001', 'NaN'])
def test_device_purchase_and_delivery_quantities_reject_fraction(quantity):
    material = SimpleNamespace(unit=SimpleNamespace(name='台'))
    with pytest.raises(ValueError, match='整台'):
        check_device_quantity(material, quantity)


def test_device_quantity_separates_aggregate_serial_and_bulk():
    device = SimpleNamespace(unit=SimpleNamespace(name='台'))
    cable = SimpleNamespace(unit=SimpleNamespace(name='米'))
    check_device_quantity(device, 24)
    check_device_quantity(device, 0)
    check_device_quantity(cable, '.5')
    check_device_quantity(None, 1, serialized=True)
    with pytest.raises(ValueError, match='固定为 1 台'):
        check_device_quantity(device, 2, serialized=True)


def test_equipment_document_error():
    from services.device_quantities import equipment_document_error
    row = SimpleNamespace(material=None, quantity=2, box_no='001-A')
    order = SimpleNamespace(items=[row], order_no='PI-1')
    assert 'PI-1' in equipment_document_error(order)
    assert row.quantity == 2
    row.quantity = 1
    assert equipment_document_error(order) is None


def test_check_device_quantity():
    for unit in (' 台 ', '台'):
        with pytest.raises(ValueError, match='整台'):
            check_device_quantity(None, '1.00001', unit_hint=unit)
    with pytest.raises(ValueError, match='整台'):
        check_device_quantity(SimpleNamespace(category=SimpleNamespace(name='配电箱')), '.5')
    check_device_quantity(SimpleNamespace(unit=SimpleNamespace(name='千克')), '3.25')


def test_document_terms():
    from services.document_contracts import document_terms, line_terms
    a = SimpleNamespace(contract_id=1, contract_no='A', project_name='同名')
    b = SimpleNamespace(contract_id=2, contract_no='B', project_name='同名')
    order = SimpleNamespace(items=[a, b])
    assert document_terms(order) == ('多合同，查看明细', '见明细')
    assert line_terms(b, order) == (2, 'B', '同名')
    order.items = [a, SimpleNamespace()]
    assert document_terms(order) == ('待核对', '待核对')
    order.items = [a]
    assert document_terms(order) == ('A', '同名')


def test_check_replacement_box():
    from services.sales_returns import check_replacement_box, original_return_boxes
    assert original_return_boxes([]) == {}
    source = SimpleNamespace(box_no='004-L', material_id=3)
    with pytest.raises(ValueError, match='实际补发箱号'):
        check_replacement_box(source, 3, '')
    with pytest.raises(ValueError, match='更换物料'):
        check_replacement_box(source, 4, '004-l')


def test_validate_equipment_lines():
    from models.documents import InOrderItem, validate_equipment_lines
    item = InOrderItem(quantity=2, box_no='004-L')
    with pytest.raises(ValueError, match='固定为 1 台'):
        validate_equipment_lines(SimpleNamespace(new={item}, dirty=set()), None, None)


def test_print_projection_redacts_existing_view_without_widening():
    from print_display import _project, PrintFieldError
    row = SimpleNamespace(price=1600, quantity=1)
    view = _project(row, frozenset(('quantity', 'price')))
    safe = _project(view, frozenset(('quantity', 'price', 'amount')), {'price': ''})
    assert (safe.price, safe.quantity, view.price) == ('', 1, 1600)
    with pytest.raises(PrintFieldError):
        safe.resolve('amount')


@pytest.mark.parametrize('raw', ['0.5', '1.5', '2.01', '1.00001', '0.99999'])
def test_device_line_error(raw):
    from services.device_quantities import device_line_error
    from services.document_ocr_numbers import exact_ocr_quantity

    device = SimpleNamespace(unit=SimpleNamespace(name='台'), name='配电箱', code='V001')
    error = device_line_error(device, exact_ocr_quantity(raw + '台'), 7, document='请购')
    assert all(text in error for text in ('请购', '第7行', 'V001', '配电箱', raw, '整台'))
    assert device_line_error(device, 24, 7) is None


def test_exact_ocr_quantity():
    from decimal import Decimal
    from services.document_ocr_numbers import exact_ocr_quantity
    assert exact_ocr_quantity('1,024.0001台') == Decimal('1024.0001')
    assert exact_ocr_quantity('未录入') is None


def test_production_terms():
    from services.document_contracts import production_terms
    row = SimpleNamespace(sales_order_id=4, contract_id=8, contract_no='C8', project_name='柜')
    work = SimpleNamespace(work_order_no='W1', source_sales_order_item=row,
                           source_sales_order=SimpleNamespace(id=4))
    assert production_terms(work) == (8, 'C8', '柜')
    row.sales_order_id = 9
    assert production_terms(work) == (None, '', '')


def test_project_receipt_resolves_original_revision_and_contract(monkeypatch):
    from db import db
    from models import Contract
    from models.documents import ProductionRequisition, ProjectBOMRevision
    from services.document_contracts import document_terms

    receipt = SimpleNamespace(source_project_requisition_id=4, source_work_order_id=7,
                              items=[SimpleNamespace()])
    source = SimpleNamespace(work_order_id=7, project_bom_revision_id=12)
    records = {
        (ProductionRequisition, 4): source,
        (ProjectBOMRevision, 12): SimpleNamespace(contract_id=10),
        (Contract, 10): SimpleNamespace(id=10, contract_no='C10', project_name='成套工程'),
    }
    monkeypatch.setattr(db, 'session', SimpleNamespace(get=lambda model, key: records.get((model, key))))
    assert document_terms(receipt) == ('C10', '成套工程')
    source.project_bom_revision_id = 13
    assert document_terms(receipt) == ('待核对', '待核对')


def test_line_terms():
    from services.document_contracts import line_terms
    header = SimpleNamespace(contract_id=1, contract_no='A', project_name='工程A')
    assert line_terms(None, header) == (1, 'A', '工程A')
    assert line_terms(SimpleNamespace(contract_id=2, contract_no='B'), header) == (2, 'B', '')


def test_original_return_boxes():
    from services.sales_returns import RETURN_KIND, original_return_boxes
    link = SimpleNamespace(source_document_type=RETURN_KIND, target_document_type='after_sale_out',
                           status='released', target_item_id=3)
    assert original_return_boxes([link]) == {}


def test_import_quantity_error():
    from services.device_import_quantities import import_quantity_error
    from openpyxl import Workbook
    sheet = Workbook().active
    sheet.append(['物料编码', '数量'])
    sheet.append([None, 0.5])
    assert import_quantity_error(sheet, {'material_code': 0, 'quantity': 1}, '采购') is None
    assert import_quantity_error(sheet, {'material_code': 0}, '采购') is None


def test_cell(monkeypatch):
    from services.device_import_quantities import import_quantity_error
    from openpyxl import Workbook
    import models
    from sqlalchemy.orm import Session
    from sqlalchemy import create_engine
    sheet = Workbook().active
    sheet.append(['物料编码', '单位', '数量'])
    sheet.append([' 001-Q ', ' 台 ', 0.5])
    with Session(create_engine('sqlite:///:memory:')) as session:
        query = session.query(models.Material)
        models.Material.metadata.create_all(session.get_bind())
        monkeypatch.setattr(models, 'Material', SimpleNamespace(query=query, unit=models.Material.unit,
                                                               category=models.Material.category, code=models.Material.code))
        error = import_quantity_error(sheet, {'material_code': 0, 'unit': 1, 'quantity': 2}, '采购')
        assert '001-Q' in error and '0.5' in error and '整台' in error


def test_other_in_optional_terms_do_not_hide_conflicting_contracts():
    from services.document_contracts import document_terms
    order = SimpleNamespace(business_type='其他入库', items=[])
    assert document_terms(order) == ('', '')
    order.items = [SimpleNamespace(contract_no='A'), SimpleNamespace(contract_no='A')]
    assert document_terms(order) == ('A', '')
    order.items[1].contract_no = 'B'
    assert document_terms(order) == ('多合同，查看明细', '见明细')
    order.items = [SimpleNamespace(contract_no='A', project_name=name) for name in ('甲', '乙')]
    assert document_terms(order) == ('待核对', '待核对')
