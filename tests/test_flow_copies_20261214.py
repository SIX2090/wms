"""Copy commands must not turn archived product or warehouse data into new orders."""
import pytest
from app import (Customer, Material, SalesOrder, SalesOrderItem, StockTransaction, SubcontractOrder,
                 SubcontractItem, TransferOrder, TransferOrderItem, Warehouse, db, Contract)


@pytest.mark.parametrize('kind,invalid', [
    ('sales', 'material'), ('sales', 'warehouse'), ('sales', None),
    ('subcontract', 'material'), ('transfer', 'from'), ('transfer', 'to'),
])
def test_copy_validates_source_masters(bom_case, kind, invalid):
    client, ids = bom_case
    wh = Warehouse(code='QA-A', name='甲仓', status='active')
    dest = Warehouse(code='QA-B', name='乙仓', status='active')
    partner = Customer(code='QA-C', name='客户')
    contract = Contract(contract_no='QA-CTR', project_name='工程')
    db.session.add_all([wh, dest, partner, contract])
    db.session.flush()
    shared = dict(material_id=ids['material'], quantity=2, unit_id=ids['unit'])
    if kind == 'sales':
        terms = dict(contract_id=contract.id, contract_no=contract.contract_no, project_name=contract.project_name)
        head = SalesOrder(order_no='SALE', customer_id=partner.id, warehouse_id=wh.id, warehouse=wh.name, **terms)
        head.items.append(SalesOrderItem(material_id=ids['material'], quantity=2, price=0, **terms))
    elif kind == 'subcontract':
        head = SubcontractOrder(order_no='SUB', warehouse=wh.name)
        head.items.append(SubcontractItem(**shared))
    else:
        head = TransferOrder(transfer_no='TRANSFER', from_warehouse=wh.name, to_warehouse=dest.name,
                             from_location=wh.name, to_location=dest.name)
        head.items.append(TransferOrderItem(**shared))
    db.session.add(head)
    db.session.commit()
    path = f'/{kind}/{head.id}/copy'
    if invalid == 'material':
        db.session.get(Material, ids['material']).status = 'inactive'
    if invalid in ('warehouse', 'from'):
        wh.status = 'inactive'
    if invalid == 'to':
        dest.status = 'inactive'
    db.session.commit()
    result = client.post(path, json={}, headers={'X-Idempotency-Key':'copy-test'})
    if invalid:
        assert result.status_code == 400 and result.json['status'] == 'error', result.json
        assert ('停用' if invalid == 'material' else '仓库') in result.json['msg'], result.json
        assert type(head).query.count() == 1
    else:
        assert result.status_code == 200, result.json
        duplicate = db.session.get(SalesOrder, result.json['id'])
        assert duplicate.id != head.id and duplicate.status == 'draft'
        assert duplicate.contract_id == duplicate.items[0].contract_id == contract.id
        assert duplicate.items[0].price == 0
    assert StockTransaction.query.count() == 0
