"""A reused SQLite row id must not reuse the deleted document's history."""

from datetime import datetime, timedelta
from inspect import signature

import pytest
from flask_login import login_user

import app as w
from tests.test_menu_document_regressions import menu_documents, soup  # noqa: F401


def test_log_operation(menu_documents):
    _, ids = menu_documents
    occurred_at = datetime(2026, 12, 1, 10, 0)
    with w.app.test_request_context('/in_order'):
        login_user(w.db.session.get(w.User, ids['users']['warehouse']))
        w.log_operation('删除合成草稿', 'AUD-OLD', 'in_order', 100, occurred_at=occurred_at)
        record = w.OperationLog.query.filter_by(target_type='in_order', target_id=100).one()
        assert record.created_at == occurred_at


@pytest.mark.parametrize('kind,model,business', [
    ('in_order', w.InOrder, '其他入库'), ('out_order', w.OutOrder, '其他出库'),
])
@pytest.mark.parametrize('batch', [False, True])
def test_get_recent_operation_logs(menu_documents, monkeypatch, kind, model, business, batch):
    clients, ids = menu_documents
    client = clients('warehouse')
    with w.app.app_context():
        warehouse = w.db.session.get(w.Warehouse, ids['warehouses'][1])
        order = model(order_no='AUD-OLD-PREVIOUS', warehouse=warehouse.name, business_type=business, status='pending')
        w.db.session.add(order)
        w.db.session.flush()
        reused_id = order.id
        warehouse_name = warehouse.name
        w.db.session.add(w.OperationLog(user_id=ids['users']['warehouse'], operation_type='保存旧单',
                                         operation_content='AUD-OLD-PREVIOUS', target_type=kind, target_id=reused_id))
        w.db.session.commit()

    real_log_operation = w.log_operation

    def log_after_new_document(operation_type, content, target_type=None, target_id=None, **options):
        if '删除' in operation_type and 'AUD-OLD-PREVIOUS' in content:
            replacement = model(order_no='AUD-NEW-CURRENT', warehouse=warehouse_name, business_type=business,
                                status='pending', created_at=datetime.now() + timedelta(seconds=1))
            w.db.session.add(replacement)
            w.db.session.flush()
            assert replacement.id == reused_id
            w.db.session.add(w.OperationLog(user_id=ids['users']['warehouse'], operation_type='当前单保存',
                                             operation_content='AUD-NEW-CURRENT', target_type=kind, target_id=reused_id,
                                             created_at=replacement.created_at))
            w.db.session.commit()
            # Simulate a later write to the operation-log table, after the id was reused.
            if 'occurred_at' in signature(real_log_operation).parameters:
                options.setdefault('occurred_at', replacement.created_at + timedelta(seconds=1))
        return real_log_operation(operation_type, content, target_type, target_id, **options)

    from routes import in_order, out_order
    monkeypatch.setattr(in_order if kind == 'in_order' else out_order, 'log_operation', log_after_new_document)
    response = (client.post(f'/{kind}/batch_delete', json={'ids': [reused_id]}) if batch
                else client.post(f'/{kind}/{reused_id}/delete'))
    assert response.status_code == 200 and response.json['status'] == 'success'
    text = soup(client.get(f'/{kind}/{reused_id}')).get_text()
    assert '当前单保存' in text and 'AUD-OLD-PREVIOUS' not in text
    with w.app.app_context():
        all_logs = w.OperationLog.query.filter_by(target_type=kind, target_id=reused_id).all()
        assert len(all_logs) == 3
        assert sum('AUD-OLD-PREVIOUS' in row.operation_content for row in all_logs) == 2
        assert w.StockTransaction.query.count() == 0
