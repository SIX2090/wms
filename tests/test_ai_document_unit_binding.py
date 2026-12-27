"""AI-R07-F01-FIX-DELIVERY-UNIT-20261227-001 确认数量不能套用到别的物料或单位。"""
import pytest

from tests.test_ai_delivery_unit_review import _check, _notice, arrival, delivery, w


@pytest.mark.parametrize("case", ["错物料", "错单位", "零数", "非数字", "空白", "换档", "改单位"])
def test_delivery_unit_review_binds_to_selected_material_and_real_unit(delivery, case):
    client, _, mid, uid = delivery
    url, _, form, _ = _notice(delivery, "箱")
    form.update(quantity_0="120", unit_review_0=f"{mid}:{uid}")
    if case == "错物料":
        form["unit_review_0"] = f"{mid + 1}:{uid}"
    elif case == "错单位":
        form["unit_review_0"] = f"{mid}:{uid + 1}"
    elif case in ("换档", "改单位"):
        with w.app.app_context():
            if case == "换档":
                other = w.Material(code="WX102", name="替代轴承", unit_id=uid, stock=0)
                w.db.session.add(other)
                w.db.session.flush()
                form["material_id_0"] = str(other.id)
            else:
                pair = w.Unit(code="PAIR", name="对")
                w.db.session.add(pair)
                w.db.session.flush()
                w.db.session.get(w.Material, mid).unit_id = pair.id
            w.db.session.commit()
    else:
        form["quantity_0"] = {"零数": "0", "非数字": "NaN", "空白": ""}[case]
    rejected = client.post(url, data=form)
    assert rejected.status_code == 400 and "单位" in rejected.get_data(as_text=True)
    _check(delivery)


def test_confirming_mixed_units_never_drops_other_selected_lines(delivery):
    client, _, mid, uid = delivery
    url, _, form, _ = _notice(delivery, "箱")
    with client.session_transaction() as session:
        pending = session["_ai_document_confirmations"][url.rsplit("/", 1)[-1]]
        pending["rows"].append(dict(pending["rows"][0], unit="件", quantity=5))
        session.modified = True
    form.update(row_count="2", quantity_0="", use_row_1="1", material_id_1=str(mid), quantity_1="5")
    assert client.post(url, data=form).status_code == 400
    _check(delivery)
    form.pop("use_row_0")
    assert client.post(url, data=form).status_code == 302
    _check(delivery, 5)


def test_mismatch_for_a_new_material_precedes_master_creation(delivery):
    client, _, _, uid = delivery
    url, _, form, _ = _notice(delivery, "箱")
    form.update(material_id_0="", create_material_0="1", new_material_code_0="WX103",
                new_material_name_0="合成送货新品", new_material_unit_id_0=str(uid))
    assert client.post(url, data=form).status_code == 400
    with w.app.app_context():
        assert not w.Material.query.filter_by(code="WX103").first()
    _check(delivery)


def test_explicit_carton_size_is_reference_only_and_not_multiplied_twice(delivery):
    client, _, mid, uid = delivery
    url, _, form, _ = _notice(delivery, "箱")
    with client.session_transaction() as session:
        pending = session["_ai_document_confirmations"][url.rsplit("/", 1)[-1]]
        pending["rows"][0].update(box_count=10, pcs_per_box=12, quantity=120)
        session.modified = True
    text = client.get(url).get_data(as_text=True)
    assert "10 箱 × 12 件/箱 = 120 件" in text and "1440" not in text
    assert client.post(url, data=form).status_code == 400
    _check(delivery)
    form.update(quantity_0="120", unit_review_0=f"{mid}:{uid}")
    assert client.post(url, data=form).status_code == 302
    _check(delivery, 120)

def test_ai_unit_review():
    from types import SimpleNamespace
    from ai.documents.matching import _ai_unit_review

    unit = SimpleNamespace(name="件")
    for boxes, size, expected in ((10, 12, "120"), (101, 12345, "1246845"), (12345, 1.25, "15431.25")):
        result = _ai_unit_review({"unit": "箱", "box_count": boxes, "pcs_per_box": size}, unit)
        assert result["different"]
        assert result["expression"] == f"{boxes} 箱 × {size} 件/箱 = {expected} 件"


def test_manual_conversion_rejection_displays_which_row_to_correct(delivery):
    client, _, _, _ = delivery
    url, _, form, _ = _notice(delivery, "箱")
    response = client.post(url, data=form)
    assert response.status_code == 400
    assert "第 1 行单位不同，请核对包装换算" in response.get_data(as_text=True)
    _check(delivery)
