"""Regression tests for document types and the subcontract write lock."""
import pytest

import app as wms
from tests.test_sales_audit_003_004_concurrency_and_atomic import _make_client, _reset_db, _seed_base


def test_unknown_outbound_business_type_is_rejected():
    with wms.app.app_context():
        _reset_db()
        seed = _seed_base()
        warehouse = seed["wh"].name
        material_id = seed["mat"].id
    response = _make_client().post("/out_order/add", json={
        "warehouse": warehouse, "business_type": "销售出库单",
        "items": [{"material_id": material_id, "quantity": 1}],
    })
    assert response.status_code == 400 and response.json["msg"] == "出库业务类型无效，请重新选择"
    with wms.app.app_context():
        assert wms.OutOrder.query.count() == 0


@pytest.mark.parametrize("action,initial,concurrent", [
    ("complete", "processing", "completed"),
    ("revert", "completed", "processing"),
])
def test_subcontract_transition_rejects_concurrent_status_change(monkeypatch, action, initial, concurrent):
    with wms.app.app_context():
        _reset_db()
        _seed_base()
        order = wms.SubcontractOrder(order_no="SUB-STALE", status=initial)
        wms.db.session.add(order)
        wms.db.session.flush()
        order_id = order.id
        wms.db.session.add(wms.SubcontractProgress(subcontract_order_id=order_id, process_type="auto_receipt_close"))
        wms.db.session.commit()
    from routes import subcontract
    lock = subcontract._acquire_order_write_lock

    def interleave(model, record_id, expected):
        assert model is wms.SubcontractOrder and record_id == order_id
        wms.db.session.get(model, record_id).status = concurrent
        wms.db.session.commit()
        return lock(model, record_id, expected)

    monkeypatch.setattr(subcontract, "_acquire_order_write_lock", interleave)
    response = _make_client().post(f"/subcontract/{order_id}/{action}")
    assert response.status_code == 409 and response.json["status"] == "error"
    with wms.app.app_context():
        assert wms.db.session.get(wms.SubcontractOrder, order_id).status == concurrent
        assert wms.SubcontractProgress.query.filter_by(subcontract_order_id=order_id).count() == 1


def test_mobile_csrf_exemptions_only_cover_the_existing_dual_auth_write_endpoints():
    exempt = wms.csrf._exempt_views
    for path in wms.app.url_map.iter_rules():
        if not path.rule.startswith("/mobile/api/"):
            continue
        view = wms.app.view_functions[path.endpoint]
        identifier = f"{view.__module__}.{view.__name__}"
        assert (identifier in exempt) == bool(path.methods & {"POST", "DELETE"})
