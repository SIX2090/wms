"""Deletion may discard only offsetting entries in each stock account."""
import pytest

from services.draft_stock_guard import DraftStockConflict, validate_draft_movements


def movement(qty, wh=1, material=1, location="A"):
    return dict(quantity=qty, warehouse_id=wh, material_id=material, location=location)


def test_validate_draft_movements():
    validate_draft_movements([movement(0.1, None), movement(0.2), movement(-0.3)],
                             use_locations=True, legacy_owners={"A": 1})
    other_bin = movement(-1, location="B")
    validate_draft_movements([movement(1), other_bin], use_locations=False, legacy_owners={})
    for other in (other_bin, movement(-1, wh=2), movement(-1, material=2), movement(-1, wh=None),
                  movement(-0.999), movement(float("nan"))):
        with pytest.raises(DraftStockConflict):
            validate_draft_movements([movement(1), other], use_locations=True, legacy_owners={})
