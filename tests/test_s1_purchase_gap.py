"""AI-C01-FIX-TRANSIT-20261227-001 复验四个连续时点，使用已有隔离问答夹具。"""
from datetime import timedelta

from tests.test_ai_purchase_gap import _question, ask, gap, query_case, w


def test_s1_purchase_gap_through_full_receipt(query_case, gap):
    line, due = gap
    line_id, mid = line.id, line.material_id
    client = query_case[0]
    w.db.session.add_all(w.Warehouse(code='S1-' + k, name='合成仓' + k, status='active') for k in 'CD')
    w.db.session.commit()
    assert w.Warehouse.query.count() == 4

    def check(stock, transit, missing, add):
        counts = [t.query.count() for t in (w.PurchaseRequest, w.PurchaseOrder, w.InOrder, w.StockTransaction)]
        text = ask(query_case, _question(due))['reply']
        for phrase in (f'库存 {stock}套', f'按期在途 {transit}套', '未转订单的请购 2套',
                       f'净缺口 {missing}套', f'需新增请购 {add}套'):
            assert phrase in text, text
        assert [t.query.count() for t in (w.PurchaseRequest, w.PurchaseOrder, w.InOrder, w.StockTransaction)] == counts
        assert w.db.session.get(w.Material, mid).stock == stock
        assert sum(t.quantity for t in w.StockTransaction.query.filter_by(material_id=mid)) == stock

    check(4, 6, 2, 0)
    line.confirmed_receipt_date = due + timedelta(days=1)
    w.db.session.commit()
    check(4, 0, 8, 6)
    line.confirmed_receipt_date = due
    w.db.session.commit()
    check(4, 6, 2, 0)

    # 静态样本已占用 4+2，这里把该来源草稿的预留改为最后 6 套，再通过人工办理路由过账。
    order = w.InOrder.query.filter_by(order_no='GAP-pending').one()
    order.business_type = '采购入库'
    item, = order.items
    assert item.source_purchase_order_item_id == line_id and item.quantity == 2
    item.quantity = item.amount = 6
    line.received_quantity = 10
    w.db.session.commit()
    oid = order.id
    result = client.post(f'/in_order/{oid}/complete', json={})
    assert result.status_code == 200 and result.json['status'] == 'success', result.json
    w.db.session.expire_all()
    assert w.db.session.get(w.InOrder, oid).status == 'completed'
    assert w.db.session.get(w.PurchaseOrderItem, line_id).received_quantity == 10
    check(10, 0, 2, 0)
