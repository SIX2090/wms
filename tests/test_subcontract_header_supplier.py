"""One pending header edit must never silently skip an invalid supplier."""
import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_bug_2026_08_16_001_subcontract_location_inventory import client


@pytest.mark.parametrize('invalid', ['no-id', 999999, True, 1.5, 0, -1, [], {}])
@pytest.mark.parametrize('transport', ['json', 'form'])
def test_subcontract_header_rejects_partial_edit(client, invalid, transport):
    with w.app.app_context():
        order = w.SubcontractOrder.query.filter_by(order_no='SC001').one()
        order.status = 'pending'
        order.remark = 'before'
        w.db.session.commit()
        key, supplier = order.id, order.supplier_id
        movements = w.StockTransaction.query.count()
    data = dict(supplier_id=invalid if transport == 'json' else str(invalid), remark='after')
    path = f'/subcontract/{key}/edit'
    result = document_post(client, path, **{'json' if transport == 'json' else 'data': data})
    assert result.status_code == 400 and '供应商' in result.json['msg'], result.get_data(as_text=True)
    with w.app.app_context():
        current = w.db.session.get(w.SubcontractOrder, key)
        assert (current.remark, current.supplier_id, current.status) == ('before', supplier, 'pending')
        assert w.StockTransaction.query.count() == movements
    for body in [dict(remark='no-id'), dict(supplier_id='', remark='blank'),
                 dict(supplier_id=str(supplier), remark='valid')]:
        response = document_post(client, path, **{'json' if transport == 'json' else 'data': body})
        assert response.status_code == 200 and response.json['status'] == 'success'
        with w.app.app_context():
            current = w.db.session.get(w.SubcontractOrder, key)
            assert (current.remark, current.supplier_id) == (body['remark'], supplier)


def test_resolve_subcontract_supplier(client):
    from services.subcontract_header import resolve_subcontract_supplier

    with w.app.app_context():
        supplier = w.SubcontractOrder.query.filter_by(order_no='SC001').one().supplier_id
        assert resolve_subcontract_supplier(None) == resolve_subcontract_supplier('') == (None, None)
        assert resolve_subcontract_supplier(f' {supplier} ') == (supplier, None)
        for raw in (True, 0, ' ', '１', '1.0', 2**63, '9' * 5000):
            selected, error = resolve_subcontract_supplier(raw)
            assert selected is None and '供应商' in error
