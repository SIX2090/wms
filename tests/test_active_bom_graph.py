"""Keep route-specific projections of the active BOM graph compatible."""
import pytest

import app as w
from tests.test_web_document_idempotency import receipt_case


@pytest.mark.parametrize("child_count", [1, 2, 3])
def test_load_active_bom_graph(receipt_case, child_count):
    from routes import work_order, mrp

    with w.app.app_context():
        component = w.Material.query.one()
        unit = w.Unit(code="AG", name="套")
        component.unit = unit
        parent = w.BOM(bom_no="ROOT", product_code=" ROOT ", product_name="整机", version="A")
        w.db.session.add_all([unit, parent])
        w.db.session.flush()
        children = [w.BOM(bom_no=f"S{i}", product_code=component.code, product_name="部件",
                          version=str(i), parent_bom_id=parent.id) for i in range(child_count)]
        stopped = w.BOM(bom_no="OFF", product_code=component.code, product_name="停用部件",
                        status="inactive", parent_bom_id=parent.id)
        w.db.session.add_all([*children, stopped])
        w.db.session.add(w.BOMItem(bom_id=parent.id, material_id=component.id, unit_id=unit.id,
                                   quantity=2.75, scrap_rate=0.05))
        w.db.session.commit()
        work, choices = work_order._load_active_bom_nodes()
        plan, defaults = mrp._load_active_bom_nodes()
        expected = children[0].id if child_count == 1 else None
        assert set(plan) == set(work) == {parent.id, *(c.id for c in children)}
        assert choices[component.code] == dict(
            id=expected, bom_no="S0" if expected else None,
            options=[dict(id=c.id, bom_no=c.bom_no, version=c.version) for c in children])
        assert defaults == {"ROOT": parent.id, component.code: expected}
        assert plan[parent.id] == dict(work[parent.id], version="A")
        assert set(work[parent.id]) == {"id", "bom_no", "product_code", "items"}
        assert work[parent.id]["items"] == [dict(
            material_id=component.id, material_code=component.code, material_name=component.name,
            spec=component.spec or "", unit_id=unit.id, unit="套", quantity=2.75, scrap_rate=0.05,
            child_bom_id=expected)]
        assert not w.db.session.new and not w.db.session.dirty
