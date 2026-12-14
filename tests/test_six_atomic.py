"""Manual full-form post, failure injection and HTTP retry. No stock writes in fixtures."""
import pytest
import app as w
from tests.test_project_equipment_http import engineering_case, receipt_case, _post
from tests.test_flow_chain_20261214 import _masters, _balances


@pytest.mark.parametrize('fault', ['stock', 'audit', None])
def test_same_transaction(engineering_case, monkeypatch, fault):
    client, keys = engineering_case
    supplier, second = _masters(keys)
    wh, mid = keys[2:]
    payload = dict(save_and_complete=True, business_type='采购入库', supplier_id=supplier, warehouse_id=wh,
                   items=[dict(code='RETRY',quantity=10,price=1)])
    if fault:
        from services import warehouse_stock_service, document_stock_audit
        target, name = ((warehouse_stock_service,'apply_stock_delta') if fault == 'stock' else
                        (document_stock_audit,'stage_stock_document_snapshot'))
        original = getattr(target, name)
        reached = []
        def fail(*args, **kwargs):
            original(*args, **kwargs)
            reached.append(True)
            raise RuntimeError('injected failure')
        with monkeypatch.context() as patch:
            patch.setattr(target, name, fail)
            response = client.post('/in_order/add',json=payload,headers={'X-Idempotency-Key':'manual-receipt'})
            assert reached and response.status_code >= 400
        with w.app.app_context():
            assert w.InOrder.query.count() == w.StockTransaction.query.count() == 0
            assert w.db.session.get(w.Material,mid).stock == 0
    for _ in range(2):
        saved = _post(client,'/in_order/add',payload,'manual-receipt')
        assert saved.get('completed') is True, saved
        assert _balances(mid) == {wh:10}
    for url, data, expected in [
        ('/out_order/add',dict(warehouse_id=wh,business_type='领料单',items=[dict(code='RETRY',quantity=3,price=1)]),7),
        ('/requisition/save_table',dict(header=dict(warehouse_id=wh),items=[dict(code='RETRY',quantity=2)]),5),
        ('/transfer/save_table',dict(header=dict(from_warehouse='重试仓',to_warehouse='乙仓'),
                                     items=[dict(code='RETRY',quantity=1)]),4)]:
        for _ in range(2):
            saved = _post(client,url,dict(data,save_and_complete=True),f'manual-{expected}')
            assert saved.get('completed') is True, saved
            assert _balances(mid)[wh] == expected
    assert _balances(mid)[second] == 1
