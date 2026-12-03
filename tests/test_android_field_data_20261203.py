"""Android 现场审计：隔离业务事务与原生界面数据契约。"""
from datetime import date, datetime

import pytest

from tests.test_android_audit_batch2_20261203 import _ctx, _seed_stock


def material(w, ids, status="active"):
    row = w.Material(code="00073", name="现场轴承", spec="6205", stock=0,
                     unit_id=ids["unit_id"], status=status)
    w.db.session.add(row)
    w.db.session.flush()
    return row


def test_material_lookup_keeps_leading_zero_and_exposes_active_status():
    with _ctx() as (w, client, ids):
        row = material(w, ids, "inactive")
        w.db.session.commit()
        headers = ids["login_token"]("b2_wh")
        data = client.get("/api/material/info?code=00073&warehouse=WHB", headers=headers).get_json()["data"]
        assert (data["code"], data["status"]) == (row.code, "inactive")
        missing = client.get("/api/material/info?code=73&warehouse=WHB", headers=headers)
        assert (missing.status_code, missing.get_json()["msg"]) == (400, "物料不存在")


@pytest.mark.parametrize("endpoint", ["/api/mobile/stock/query", "/api/opening_stock", "/api/mobile/alert/list",
                                      "/api/mobile/report/daily_detail?type=purchase_in", "/api/mobile/dashboard"])
def test_stock_reads_require_explicit_warehouse_even_with_default(endpoint):
    with _ctx() as (w, client, ids):
        headers = ids["login_token"]("b2_wh")
        missing = client.get(endpoint, headers=headers)
        assert (missing.status_code, missing.get_json()["msg"]) == (400, "请选择仓库")
        separator = "&" if "?" in endpoint else "?"
        explicit = client.get(endpoint + separator + "warehouse_code=WHB", headers=headers)
        assert explicit.status_code == 200, explicit.get_json()


@pytest.mark.parametrize(("business", "party_type", "text"), [
    ("采购退货出库", "供应商", "甲供应商"), ("销售出库", "客户", "客户乙"), ("领料单", "部门", "一车间"),
])
def test_party_type_and_old_department_contract(business, party_type, text):
    with _ctx() as (w, client, ids):
        order = w.OutOrder(order_no="TEST-OUT", date=date.today(), warehouse="B仓",
                           business_type=business, customer=text)
        if business == "采购退货出库":
            order.supplier = w.Supplier(name=text, code="TEST-SUP")
        w.db.session.add(order)
        w.db.session.commit()
        payload = w._out_order_detail_payload(order)
        assert (payload["party_type"], payload["party_name"]) == (party_type, text)
        assert payload["department"] == (text if party_type == "部门" else "")


@pytest.mark.parametrize("login", ["b2_pur", "b2_wh"])
def test_recognized_draft_access(login):
    from flask import g
    with _ctx() as (w, client, ids):
        mat = material(w, ids)
        supplier = w.Supplier(name="甲供应商", code="TEST-SUP")
        w.db.session.add(supplier)
        w.set_system_setting("ai_feature_global_enabled", "1")
        w.set_system_setting("ai_feature_rollout_mode", "admin_only")
        w.db.session.commit()
        headers = ids["login_token"](login)
        body = {"warehouse_code": "WHB", "supplier_name": supplier.name, "business_type": "采购入库",
                "lines": [{"material_code": mat.code, "quantity": 3}]}
        headers = {**headers, "X-Idempotency-Key": "recognized-draft-confirm"}
        blocked = client.post("/api/mobile/inbound_draft", headers=headers, json=body)
        assert blocked.status_code == 403
        assert w.InOrder.query.count() == w.StockTransaction.query.count() == 0
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()
        g.pop("_system_setting_cache", None)
        saved = client.post("/api/mobile/inbound_draft", headers=headers, json=body)
        assert saved.status_code == 200, saved.get_json()
        assert (w.InOrder.query.one().status, w.StockTransaction.query.count()) == ("pending", 0)
        w.set_system_setting("ai_feature_rollout_mode", "admin_only")
        w.db.session.commit()
        g.pop("_system_setting_cache", None)
        replay = client.post("/api/mobile/inbound_draft", headers=headers, json=body)
        assert replay.status_code == 403
        assert w.InOrder.query.count() == 1 and w.StockTransaction.query.count() == 0


@pytest.mark.parametrize(("login", "role", "writer"), [
    ("b2_admin", "admin", True), ("b2_wh", "warehouse", True), ("b2_pur", "purchase", False),
    ("b2_production", "production", False), ("b2_finance", "finance", False), ("b2_viewer", "viewer", False),
])
def test_material_archive_capabilities(login, role, writer, tmp_path, monkeypatch, record_property):
    import json
    from io import BytesIO
    from PIL import Image
    from werkzeug.security import generate_password_hash

    with _ctx() as (w, client, ids):
        monkeypatch.setitem(w.app.config, 'UPLOAD_FOLDER', str(tmp_path))
        if not w.User.query.filter_by(username=login).first():
            w.db.session.add(w.User(username=login, role=role, status='normal',
                password_hash=generate_password_hash('TestPass123!'), must_change_password=False))
        mat = material(w, ids)
        existing = w.MaterialImage(material_id=mat.id, image='material_images/archive-test.png')
        w.db.session.add(existing)
        w.db.session.commit()
        image_id = existing.id
        header = ids["login_token"](login)
        profile = client.get("/api/mobile/profile", headers=header).get_json()["data"]
        assert profile['role'] == role
        caps = profile['capabilities']
        assert (caps["material_image_write"], caps["material_label_print"]) == (writer, writer)
        images = f'/mobile/api/material_archive/{mat.id}/images'
        assert client.get(images, headers=header).status_code == 200
        png = BytesIO()
        Image.new('RGB', (4, 4), 'white').save(png, format='PNG')
        png.seek(0)
        upload = client.post(images, data={'image': (png, 'synthetic.png')}, headers=header)
        remove = client.delete(f'/mobile/api/material_archive/images/{image_id}', headers=header)
        print_request = dict(headers={**header, 'X-Idempotency-Key': 'test-archive-' + role},
                             json={'job_type': 'material_archive', 'target_id': mat.id, 'copies': 1})
        runtime = w.app.extensions['wms_runtime_status']
        monkeypatch.setitem(runtime, 'paused', True)
        paused = client.post('/print_queue/jobs', **print_request)
        assert paused.status_code == 503 and w.PrintJob.query.count() == 0
        # Exercise an enabled synthetic queue. No workstation or print agent is registered.
        monkeypatch.setitem(runtime, 'paused', False)
        print_job = client.post('/print_queue/jobs', **print_request)
        record_property('archive_access', json.dumps(dict(role=role, material_id=mat.id, before_images=[image_id],
            after_images=[r.id for r in w.MaterialImage.query.filter_by(material_id=mat.id).all()],
            print_jobs=[r.id for r in w.PrintJob.query.filter_by(target_id=mat.id, job_type='material_archive').all()],
            stock_transactions=w.StockTransaction.query.count(), http=[upload.status_code, remove.status_code, print_job.status_code],
            print_response=print_job.get_json(silent=True), paused_queue_http=paused.status_code),
            ensure_ascii=False))
        assert (upload.status_code, remove.status_code, print_job.status_code) == ((200, 200, 200) if writer else (403, 403, 403)), print_job.get_data(as_text=True)
        assert (w.db.session.get(w.MaterialImage, image_id) is None) == writer
        assert w.MaterialImage.query.filter_by(material_id=mat.id).count() == 1
        assert w.PrintJob.query.filter_by(target_id=mat.id, job_type='material_archive').count() == int(writer)


@pytest.mark.parametrize("token_exists", [False, True])
def test_delete_unused_disabled_account_revokes_token(token_exists):
    with _ctx() as (w, client, ids):
        user = w.db.session.get(w.User, ids["wh_user_id"])
        if token_exists:
            ids["login_token"]("b2_wh")
            assert w.ApiToken.query.filter_by(user_id=user.id).count() == 1
        user.status = "disabled"
        w.db.session.commit()
        ids["login_web"](ids["admin_user_id"])
        response = client.post("/user/delete", json={"ids": [user.id]})
        assert response.status_code == 200, response.get_json()
        assert w.User.query.filter_by(username="b2_wh").count() == 0
        assert w.ApiToken.query.filter_by(user_id=ids["wh_user_id"]).count() == 0


@pytest.mark.parametrize("note", ["", "夜班领用"])
def test_native_issue_keeps_remark_independent_from_source(note):
    with _ctx() as (w, client, ids):
        mat = material(w, ids)
        wh = w.db.session.get(w.Warehouse, ids["wb_id"])
        _seed_stock(w, mat, 3, wh)
        w.db.session.commit()
        header = ids["login_token"]("b2_wh")
        body = {"warehouse_code": "WHB", "lines": [{"material_code": mat.code, "quantity": 2}]}
        if note:
            body["remark"] = note
        response = client.post("/api/outbound", headers={**header, "X-Idempotency-Key": "issue-check"}, json=body)
        assert response.status_code == 200, response.get_json()
        order = w.OutOrder.query.one()
        assert (order.remark or "", order.purpose, order.warehouse) == (note, "Android原生端提交", wh.name)
        assert w.get_warehouse_stock_quantities(wh)[mat.id] == 1
        assert [(r.warehouse_id, r.quantity) for r in w.StockTransaction.query.order_by(w.StockTransaction.id)] == [(wh.id, 3), (wh.id, -2)]


@pytest.mark.parametrize("endpoint", ["in_out_detail", "stock_ledger"])
def test_native_stock_reports_separate_warehouse_from_historical_location(endpoint):
    with _ctx() as (w, client, ids):
        mat = material(w, ids)
        wh = w.db.session.get(w.Warehouse, ids["wb_id"])
        w.db.session.add(w.StockTransaction(material_id=mat.id, transaction_type="in", quantity=3,
                                            warehouse_id=wh.id, location=wh.name, created_at=datetime(2026, 11, 15)))
        w.db.session.commit()
        header = ids["login_token"]("b2_wh")
        url = f"/api/mobile/report/{endpoint}?warehouse_code=WHB&material_code=00073&start_date=2026-11-01&end_date=2026-11-30"
        data = client.get(url, headers=header).get_json()["data"]
        assert data["location_management_enabled"] is False
        assert data["warehouse"]["name"] == wh.name
        assert data["items"] and not data["items"][0]["location"]

def test_enabled_location_ledger_keeps_confirmed_bin():
    from services.warehouse_stock_service import apply_stock_delta
    with _ctx() as (w, client, ids):
        wh = w.db.session.get(w.Warehouse, ids['wb_id'])
        mat = material(w, ids)
        w.set_system_setting('location_management_enabled', '1')
        w.db.session.commit()
        with w.app.test_request_context('/'):
            assert apply_stock_delta(mat, 6, transaction_type='in', warehouse=wh, location='B-07')[0]
            assert apply_stock_delta(mat, -2, transaction_type='out', warehouse=wh, location='B-07')[0]
            w.db.session.commit()
        assert [(t.warehouse_id, t.location, t.quantity) for t in w.StockTransaction.query.order_by(w.StockTransaction.id)] == [(wh.id, 'B-07', 6), (wh.id, 'B-07', -2)]
        assert w.LocationInventory.query.filter_by(material_id=mat.id, warehouse_id=wh.id, location='B-07').one().quantity == 4


def test_inactive_material_is_only_historical_in_selected_batch_and_warehouse():
    with _ctx() as (w, client, ids):
        mat = material(w, ids, 'inactive')
        batch = w.InventoryCheck(check_no='COUNT-ONLY-B', warehouse='B仓', status='pending')
        w.db.session.add(batch)
        w.db.session.flush()
        w.db.session.add(w.InventoryCheckItem(inventory_check_id=batch.id, material_id=mat.id, system_stock=3, actual_stock=3, difference=0))
        w.db.session.commit()
        header = ids['login_token']('b2_wh')
        for wh, expected in [('WHB', True), ('WHA', False)]:
            response = client.get('/api/material/info', query_string={'code': mat.code, 'warehouse': wh, 'check_id': batch.id}, headers=header)
            assert response.get_json()['data']['existing_check_line'] is expected


def test_inactive_material_can_register_and_correct_actual_opening_balance(record_property):
    import json
    with _ctx() as (w, client, ids):
        mat = material(w, ids, "inactive")
        w.db.session.commit()
        a = w.db.session.get(w.Warehouse, ids["wa_id"])
        b = w.db.session.get(w.Warehouse, ids["wb_id"])
        actor = ids["login_token"]("b2_wh")

        def snapshot():
            w.db.session.expire_all()
            return {
                "A": w.get_warehouse_stock_quantities(a).get(mat.id, 0),
                "B": w.get_warehouse_stock_quantities(b).get(mat.id, 0),
                "rows": [(line.id, line.warehouse_id, line.material_id, line.quantity) for line in w.OpeningStock.query.all()],
                "movements": [(row.id, row.warehouse_id, row.quantity) for row in w.StockTransaction.query.order_by(w.StockTransaction.id)],
            }

        before = snapshot()
        create = {"warehouse_code": "WHB", "date": date.today().isoformat(),
                  "lines": [{"material_code": mat.code, "quantity": 4, "price": 0}]}
        saved = client.post("/api/opening_stock", json=create, headers={**actor, "X-Idempotency-Key": "inactive-opening"})
        assert saved.status_code == 200, saved.json
        after = snapshot()
        assert (before["A"], before["B"], before["rows"], before["movements"]) == (0, 0, [], [])
        assert (after["A"], after["B"]) == (0, 4)
        listed = client.get("/api/opening_stock?warehouse_code=WHB", headers=actor).json["data"]["items"]
        line, = listed
        assert line["material_code"] == mat.code and line["quantity"] == 4
        edit = {"revision": line["revision"], "quantity": 3}
        corrected = client.post(f"/api/opening_stock/{line['id']}", json=edit,
                                headers={**actor, "X-Idempotency-Key": "inactive-opening-edit"})
        assert corrected.status_code == 200, corrected.json
        end = snapshot()
        assert (end["A"], end["B"]) == (0, 3)
        assert len(end["rows"]) == 1 and end["rows"][0][1:] == (b.id, mat.id, 3)
        assert sum(qty for _, wh, qty in end["movements"] if wh == b.id) == 3
        record_property("opening_evidence", json.dumps({"create": create, "edit": edit,
            "create_status": saved.json, "edit_status": corrected.json, "states": [before, after, end]}, ensure_ascii=False))
