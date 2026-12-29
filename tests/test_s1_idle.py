"""F20/F21：已反提交的出库不可刷新发生日期，原流水必须保留。"""
from datetime import datetime, timedelta

from tests.test_inventory_activity_reversals import _summary, make_sale, flow_case, w


def test_s1_idle_days_before_and_after_issue(flow_case):
    client, ids = flow_case
    with w.app.app_context():
        mat = w.db.session.get(w.Material, ids['mat'])
        mat.created_at = datetime.now() - timedelta(days=150)
        w.db.session.add_all(w.Warehouse(code='S1-' + k, name='合成仓' + k, status='active') for k in 'CD')
        _, line, (order,) = make_sale(ids, [4])
        assert w.Warehouse.query.count() == 4
    before = _summary(client, ids['wh'])
    assert (before['stock'], before['idle_days'], before['last_out_date']) == (100, 150, '')
    for action, balance, shipped, movements in (
        ('complete', 96, 4, [100, -4]),
        ('revert', 100, 0, [100, -4, 4]),
    ):
        result = client.post(f'/out_order/{order}/{action}')
        assert result.status_code == 200 and result.json['status'] == 'success', result.json
        with w.app.app_context():
            w.db.session.remove()
            tx = w.StockTransaction.query.filter_by(material_id=ids['mat']).order_by(w.StockTransaction.id).all()
            assert [t.quantity for t in tx] == movements
            assert all(t.warehouse_id == ids['wh'] for t in tx)
            assert sum(movements) == w.db.session.get(w.Material, ids['mat']).stock == balance
            assert w.db.session.get(w.SalesOrderItem, line).shipped_quantity == shipped
        after = _summary(client, ids['wh'])
        if shipped:
            assert after['stock'] == 96 and after['last_out_date'] and after['idle_flag'] == ''
        else:
            for key in ('stock', 'last_out_date', 'idle_days', 'idle_flag'):
                assert after[key] == before[key], key
