"""委外发料追加明细，保留单据版本、分仓余量和设备原值校验。"""
import pytest

import app as w
from tests.test_document_edit_conflicts import revision
from tests.test_document_edit_route_coverage import subcontract_case


@pytest.mark.parametrize("prefix", ["/subcontract_issue", "/subcontract/issue"])
@pytest.mark.parametrize("device", [False, True])
def test_add_subcontract_issue_item(subcontract_case, prefix, device):
    client, ids = subcontract_case
    with w.app.app_context():
        material = w.db.session.get(w.Material, ids["material"])
        if device:
            material.unit.name = "台"
        issue = w.SubcontractIssue(
            issue_no="ISSUE-1", subcontract_order_id=ids["order"],
            warehouse=w.db.session.get(w.Warehouse, ids["b"]).name, location="L-1", status="pending",
        )
        w.db.session.add(issue)
        w.db.session.commit()
        issue_id = issue.id
        before = [(t.id, t.warehouse_id, t.quantity) for t in w.StockTransaction.query.all()]

    def post(quantity, token):
        return client.post(f"{prefix}/{issue_id}/item/add",
                           data={"material_code": "SIGN-M", "quantity": quantity},
                           headers={"X-WMS-Document-Revision": token})

    detail = f"/subcontract_issue/{issue_id}"
    token = revision(client, detail)
    if device:
        blocked = post("1.001", token)
        assert blocked.status_code == 400 and "整台" in blocked.json["msg"], blocked.json
        with w.app.app_context():
            assert not w.db.session.get(w.SubcontractIssue, issue_id).items
    valid = "2" if device else "1.25"
    saved = post(valid, token)
    assert saved.status_code == 200 and saved.json["status"] == "success", saved.json
    assert post(valid, token).status_code == 409
    # 乙仓有 5，甲仓的 20 不可以用来补足乙仓。必须计入已加入的同料数量。
    rejected = post("4", revision(client, detail))
    assert rejected.status_code == 400 and "库存不足" in rejected.json["msg"], rejected.json
    with w.app.app_context():
        doc = w.db.session.get(w.SubcontractIssue, issue_id)
        assert doc.status == "pending" and len(doc.items) == 1
        assert (doc.items[0].material_id, doc.items[0].quantity) == (ids["material"], float(valid))
        assert w.db.session.get(w.Material, ids["material"]).stock == 25
        assert sorted((x.warehouse_id, x.quantity) for x in w.LocationInventory.query.all()) == [
            (ids["a"], 20), (ids["b"], 5)]
        assert [(t.id, t.warehouse_id, t.quantity) for t in w.StockTransaction.query.all()] == before
