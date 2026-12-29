"""从库存台账查询，按原始单据行和签名流水核实跳转、数值与反提交。"""
from collections import defaultdict
import json

import pytest
import app as w
from tests.document_revision_client import document_post
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import (
    _masters, _snapshot, test_project_issue_gap_through_last_lot as _manufacture,
)
from tests.test_manufacturing_movements_s2 import (
    test_subcontract_two_receipts_and_reversal as _subcontract,
    test_warehouses_and_bins as _movement,
)
from tests.test_manufacturing_returns_s2 import (
    test_purchase_and_sales_returns_origin as _returns,
    test_standard_and_separate_supplement as _supplement,
)
from tests.test_n2_warehouse import _receive


def _service(case, record):
    client, keys = case
    vendor, mid, _, _, wh = _masters(keys)
    _receive(client, vendor, wh, 15)
    receipt = _post(client, '/after_sale_out/add', dict(warehouse_id=wh, customer='合成售后',
                    items=[dict(code='S2-A', material_id=mid['A'], quantity=2, price=2)]), 'after')
    with w.app.app_context():
        oid = w.AfterSaleOutOrder.query.one().id
    for action in ('complete', 'revert'):
        reply = document_post(client, f'/after_sale_out/{oid}/{action}', json={'force': True})
        assert reply.json['status'] == 'success', (receipt, reply.json)


def _lines():
    from models import (InOrder, OutOrder, ProductionRequisition, SubcontractIssue, SubcontractReceive,
                        OpeningStock, AfterSaleOutOrder, TransferOrder, AdjustmentOrder)
    docs = dict(in_order=(InOrder, 'order_no'), out_order=(OutOrder, 'order_no'),
                after_sale_out_order=(AfterSaleOutOrder, 'order_no'), transfer=(TransferOrder, 'transfer_no'),
                adjustment=(AdjustmentOrder, 'adjustment_no'), requisition=(ProductionRequisition, 'req_no'),
                subcontract_issue=(SubcontractIssue, 'issue_no'), subcontract_receive=(SubcontractReceive, 'receive_no'))
    grouped = defaultdict(list)
    with w.app.app_context():
        for t in w.StockTransaction.query.order_by(w.StockTransaction.id):
            kind = t.reference_type
            if kind == 'opening_stock':
                line = w.db.session.get(OpeningStock, t.reference_id)
                doc, number = line.doc, line.doc.doc_no
                assert line.warehouse_id == t.warehouse_id
            else:
                model, attr = docs[kind]
                doc = w.db.session.get(model, t.reference_id)
                number = getattr(doc, attr)
                line, = [l for l in doc.items if l.material_id == t.material_id]
                if kind == 'transfer':
                    assert t.warehouse.name in (doc.from_warehouse, doc.to_warehouse)
                else:
                    assert doc.warehouse == t.warehouse.name
            assert line.material_id == t.material_id and abs(line.quantity) == abs(t.quantity), (kind, number)
            grouped[t.warehouse_id, t.material_id].append(
                (t.id, kind, doc.id, number, line.id, t.quantity, t.transaction_type, t.operator.username))
    return grouped


@pytest.mark.parametrize('scenario', [_manufacture, _returns, _subcontract, _supplement, _movement, _service])
def test_ledger_voucher_drilldown(engineering_case, record_property, scenario):
    client, _ = engineering_case
    if scenario is _movement:
        _movement(engineering_case, record_property, False)
    else:
        scenario(engineering_case, record_property)
    before = _snapshot()
    grouped = _lines()
    assert grouped
    seen = set()
    for (wid, mid), transactions in grouped.items():
        reply = client.get('/report/api/ledger', query_string=dict(
            warehouse_id=wid, material_id=mid, page_size=500))
        assert reply.status_code == 200 and reply.json['total_pages'] == 1
        rows = [r for r in reply.json['data'] if r['reference_type'] not in ('期初结存', '本期合计')]
        assert len(rows) == reply.json['summary']['count'] == len(transactions)
        balance = 0
        for row, txn in zip(rows, transactions):
            tid, kind, did, number, line, delta, action, operator = txn
            balance += delta
            url = row['reference_url']
            record_property('drill', json.dumps([wid, mid, txn, row], ensure_ascii=False))
            assert (row['reference_no'], row['material_id'], row['quantity'], row['balance_quantity'],
                    row['operator']) == (number, mid, delta, balance, operator)
            assert ('反提交冲销' in row['reference_type']) == action.startswith('revert_')
            if action.startswith('revert_'):
                assert (kind, did, line, wid, -delta) in seen
            seen.add((kind, did, line, wid, delta))
            assert url and url.startswith('/') and not url.startswith('//'), (tid, number)
            page = client.get(url, follow_redirects=True)
            assert page.status_code == 200 and number in page.get_data(as_text=True), (url, number, page.status_code)
        assert balance == before['warehouses'][wid][mid]
    assert _snapshot() == before
