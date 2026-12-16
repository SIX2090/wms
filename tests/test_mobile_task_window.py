from datetime import date

from sqlalchemy import event

import app as w
from tests.test_web_document_idempotency import receipt_case


def test_mobile_task_window_and_draft_scope(receipt_case):
    client, _ = receipt_case
    warehouses = ['重试仓', '二仓', '三仓', '四仓']
    with w.app.app_context():
        engine = w.db.engine
        mid = w.Material.query.one().id
        uid = w.User.query.one().id
        for num,name in enumerate(warehouses[1:]):
            w.db.session.add(w.Warehouse(name=name, code=f'M{num}', status='active'))
        for n in range(1, 104):
            doc = w.ProductionRequisition(req_no=f'QA{n:03d}', status='pending', date=date(2026,1,1),
                warehouse=warehouses[(n-1)%4] if n != 2 else '', picker='尾页测试' if n==1 else '经办',
                operator_id=uid, production_order=f'WO{n:03d}')
            doc.items.append(w.ProductionRequisitionItem(material_id=mid, quantity=n))
            w.db.session.add(doc)
        w.db.session.commit()
    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement.lower())

    event.listen(engine, 'before_cursor_execute', capture)
    try:
        endpoint = '/mobile/api/requisition/tasks'
        for query, expected in [({}, list(range(103, 0, -1))), ({'q': '尾页测试'}, [1]),
                                ({'q': 'rEtRy', 'warehouse': '二仓'}, list(range(102, 2, -4))),
                                ({'q': 'Wo002'}, [2]), ({'q': 'qa001 wo001'}, [1])]:
            queries.clear()
            result = client.get(endpoint, query_string=query)
            assert result.status_code == 200
            data = result.json['data']
            rows = data['pending_requisitions']
            assert [r['req_no'] for r in rows] == [f'QA{n:03d}' for n in expected]
            assert [r['total_quantity'] for r in rows] == expected
            assert all(r['revision'] for r in rows)
            assert data['work_orders'] == []
            assert not any('production_requisition.work_order_id is not null' in sql for sql in queries)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)

    with w.app.app_context():
        wh = w.Warehouse.query.filter_by(code='RETRY').one()
        for n in range(103):
            wo = w.WorkOrder(work_order_no=f'TARGET{n:03}', material_id=mid, issue_warehouse_id=wh.id,
                             receipt_warehouse_id=wh.id, planned_quantity=5, completed_quantity=0,
                             planned_start_date=date(2026, 1, 1), status='released', source_type='manual',
                             operator_id=uid)
            w.db.session.add(wo)
            if n == 0:
                w.db.session.flush()
                w.db.session.add(w.WorkOrderMaterial(work_order_id=wo.id, material_id=mid,
                                                     per_unit_qty=2, planned_qty=10, issued_qty=0, returned_qty=0))
                for n_req in (2, 8):
                    w.ProductionRequisition.query.filter_by(req_no=f'QA{n_req:03}').one().work_order_id = wo.id
        w.db.session.commit()
    data = client.get(endpoint, query_string={'warehouse': 'RETRY'}).json['data']
    assert [row['work_order_no'] for row in data['work_orders']] == [f'TARGET{n:03}' for n in range(102, -1, -1)]
    single = client.get(endpoint, query_string={'q': 'target000', 'warehouse': '重试仓'}).json['data']
    assert single['pending_requisitions'] == []
    assert single['work_orders'] == [data['work_orders'][-1]]
    row = single['work_orders'][0]
    assert row['pending_req_count'] == 2 and set(row['pending_req_nos']) == {'QA002', 'QA008'}
    assert row['has_bom_lines'] and row['remaining_line_count'] == 0
    assert client.get(endpoint, query_string={'warehouse': '二仓'}).json['data']['work_orders'] == []
