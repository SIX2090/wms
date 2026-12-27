"""AI-R07-F01-FIX-DELIVERY-UNIT-20261227-001 原包装数量和档案基本单位不得直接拼接。"""
import re
from urllib.parse import urlsplit

import pytest

from tests.test_ai_notice_replay import arrival, w
from tests.test_ai_text_query_regressions import ask
from services.warehouse_stock_service import apply_stock_delta


@pytest.fixture
def delivery(arrival):
    with w.app.app_context():
        assert w.db.engine.url.database == ":memory:"
        user = w.db.session.get(w.User, arrival[2])
        w.set_system_setting('ai_feature_rollout_mode', 'role')
        wh = w.Warehouse.query.filter_by(code="WH-SYN").one()
        supplier = w.Supplier.query.one()
        supplier.name = "合成供应商"
        unit = w.Unit(name="件", code="PCS")
        w.db.session.add(unit)
        w.db.session.flush()
        mat = w.Material(code="WX101", name="合成滚针轴承", unit_id=unit.id,
                         supplier_id=supplier.id, stock=0, price=4)
        w.db.session.add(mat)
        w.db.session.flush()
        with w.app.test_request_context("/"):
            ok, error = apply_stock_delta(mat, 12, transaction_type="in", reference_type="qa_query", warehouse=wh)
            assert ok, error
        w.db.session.commit()
        client = w.app.test_client()
        with client.session_transaction() as state:
            state["_user_id"] = user.get_id()
            state["_fresh"] = True
        ids = user.id, mat.id, unit.id
    return client, *ids


def _notice(delivery, unit, stream=False):
    client, _, material_id, _ = delivery
    body = ask([client], "明天发合成供应商 WX101 合成滚针轴承 10 " + unit, stream)
    urls = [urlsplit(a["url"]).path for a in body.get("actions", []) if "/ai/document_confirm/" in a.get("url", "")]
    assert len(urls) == 1, body
    url = urls[0]
    with client.session_transaction() as session:
        pending = session["_ai_document_confirmations"][url.rsplit("/", 1)[-1]]
        assert len(pending["rows"]) == 1, pending["rows"]
        assert pending["rows"][0]["unit"] == unit, pending["rows"]
        assert pending["document_type"] == "in_order"
    form = {"row_count": "1", "use_row_0": "1", "material_id_0": str(material_id), "quantity_0": "10",
            "inbound_business_type": "purchase_in", "header_supplier": "合成供应商"}
    return url, body, form, pending["document_job_id"]


def _check(delivery, amount=None):
    _, actor, mid, _ = delivery
    with w.app.app_context():
        assert w.db.session.get(w.Material, mid).stock == 12
        assert w.StockTransaction.query.count() == 1 and w.StockTransaction.query.one().quantity == 12
        assert w.PurchaseRequest.query.count() == w.OutOrder.query.count() == 0
        count = int(amount is not None)
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == count
        assert w.AIDraftIdempotency.query.filter_by(status="completed", user_id=actor).count() == count
        if count:
            order = w.InOrder.query.one()
            assert (order.status, order.business_type, order.operator_id) == ("pending", "采购入库", actor)
            assert (order.items[0].material_id, order.items[0].quantity) == (mid, amount)


@pytest.mark.parametrize("stream", [False, True])
def test_unknown_box_size_does_not_offer_quantity_in_pieces(delivery, stream):
    url, body, _, _ = _notice(delivery, "箱", stream)
    cards = str(body["cards"])
    assert "箱" in cards and "件" in cards and "核对" in cards, cards
    assert not re.search(r"数量[：:]?\s*10(?:\.0+)?件", cards)
    page = delivery[0].get(url)
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert "箱" in text and "件" in text and "换算" in text
    assert re.search(r'name="quantity_0"[^>]*value=""', text)
    _check(delivery)


@pytest.mark.parametrize("reopen", [False, True])
def test_mismatched_unit_requires_explicit_quantity_review_before_one_draft(delivery, reopen):
    client, _, mid, unit_id = delivery
    url, _, form, job = _notice(delivery, "箱")
    if reopen:
        assert job
        opened = client.post(f"/ai/document_jobs/{job}/confirm")
        assert opened.status_code == 302 and "/ai/document_confirm/" in opened.location
        url = opened.location
    rejected = client.post(url, data=form)
    assert rejected.status_code == 400 and "单位" in rejected.get_data(as_text=True), rejected.location
    _check(delivery)
    # 现场另从装箱单核实每箱 12 件，手工确认 10 箱对应 120 件。
    corrected = dict(form, quantity_0="120", unit_review_0=f"{mid}:{unit_id}")
    confirmed = client.post(url, data=corrected)
    assert confirmed.status_code == 302 and confirmed.location.startswith("/in_order/"), confirmed.get_data(as_text=True)[:160]
    replay = client.post(url, data=corrected)
    assert replay.status_code == 302 and replay.location == confirmed.location
    _check(delivery, 120)


def test_same_piece_unit_keeps_original_quantity_and_workflow(delivery):
    url, _, form, _ = _notice(delivery, "件")
    client = delivery[0]
    text = client.get(url).get_data(as_text=True)
    assert re.search(r'name="quantity_0"[^>]*value="10(?:\.0+)?"', text)
    assert client.post(url, data=form).status_code == 302
    _check(delivery, 10)
