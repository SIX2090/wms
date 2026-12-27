"""Supplier selection for edits of a pending subcontract. The route owns the transaction."""
from db import db
from models import Supplier


def resolve_subcontract_supplier(raw):
    """Return (replacement ID, error). An omitted or empty selection keeps the current supplier."""
    if raw is None or raw == '':
        return None, None
    invalid = '所选供应商无效，请重新选择'
    value = str(raw).strip()
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        return None, invalid
    supplier_id = int(value)
    if not 0 < supplier_id <= 2**63 - 1 or db.session.get(Supplier, supplier_id) is None:
        return None, invalid
    return supplier_id, None
