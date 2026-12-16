"""Shared rules for warehouse counts and the adjustments they generate."""

import re

from db import db
from models.documents import AdjustmentOrder, AdjustmentOrderItem, InventoryCheck, InventoryCheckItem
from models.inventory import StockTransaction
from sqlalchemy.orm import aliased

_NATURAL_PART = re.compile(r'(\d+)')


def _natural_tokens(text):
    tokens = []
    for part in _NATURAL_PART.split((text or '').strip()):
        if not part:
            continue
        if part.isdigit():
            tokens.append((0, int(part), ''))
        else:
            tokens.append((1, 0, part.lower()))
    return tuple(tokens)


def stocktake_item_display_location(item):
    """Return explicit row area first, falling back to Material.storage_location."""
    area = (getattr(item, 'area', None) or '').strip()
    if area:
        return area
    material = getattr(item, 'material', None)
    return (getattr(material, 'storage_location', None) or '').strip()


def stocktake_location_sort_key(item):
    """Sort stocktake lines by display location (natural ascending, blank last), then code and id."""
    location = stocktake_item_display_location(item)
    material = getattr(item, 'material', None)
    code = (getattr(material, 'code', None) or '').strip().lower()
    raw_id = getattr(item, 'id', None)
    item_id = raw_id if isinstance(raw_id, int) else 0
    return (0 if location else 1, _natural_tokens(location), code, item_id)


def sort_stocktake_items_for_print(items, sort_by='location'):
    """Order stocktake lines for printing/exporting without mutating persisted rows."""
    rows = list(items or [])
    if (sort_by or '').strip().lower() == 'original':
        return rows
    return sorted(rows, key=stocktake_location_sort_key)


STOCKTAKE_SOURCES = ('check', 'check_scan')


def stocktake_adjustment_history(order_id):
    """Keep both sides of a posted and reversed adjustment in the ledger."""
    return StockTransaction.query.filter_by(reference_type='adjustment', reference_id=order_id).first() is not None


def grouped_stocktake_counts(check):
    """Return each material's first book balance and the rows actually counted."""
    grouped = {}
    for row in sorted(check.items, key=lambda item: item.id):
        if row.material_id:
            first, counted = grouped.setdefault(row.material_id, (row, []))
            if row.has_actual_count:
                counted.append(row)
    return grouped


def stocktake_quantities(first, counted):
    from utils import normalize_stock_quantity, round_to_2_decimals

    book = normalize_stock_quantity(first.system_stock)
    total = round_to_2_decimals(sum(normalize_stock_quantity(row.actual_stock) for row in counted))
    return book, total, round_to_2_decimals(total - book)


def stocktake_display_values(items):
    """Present the first frozen book and the net count once per material."""
    groups = {}
    for item in sorted(items, key=lambda row: row.id):
        groups.setdefault(item.material_id, []).append(item)
    result = {}
    for rows in groups.values():
        first = rows[0]
        counted = [item for item in rows if item.has_actual_count]
        book, actual, difference = stocktake_quantities(first, counted)
        complete = len(counted) == len(rows)
        for item in rows:
            result[item.id] = {
                'system_stock': book if item is first else None,
                'actual_stock': item.actual_stock if item.has_actual_count else None,
                'count_total': actual if item is first and complete else None,
                'difference': difference if item is first and complete else None,
            }
    return result


def stocktake_report_totals(base):
    """SQL quantities for all matching rows, before paging."""
    item = InventoryCheckItem
    first = aliased(item)
    has_actual = db.or_(item.counted_by.is_not(None), item.counted_at.is_not(None),
                        item.actual_stock != item.system_stock,
                        InventoryCheck.status == 'completed')
    per_material = base.with_entities(
        db.func.min(item.id).label('first_id'),
        db.func.sum(db.case((has_actual, db.func.round(item.actual_stock, 2)), else_=0)).label('actual'),
        db.func.min(db.case((has_actual, 1), else_=0)).label('counted'),
    ).group_by(item.inventory_check_id, item.material_id).subquery()
    book = db.func.round(first.system_stock, 2)
    actual = per_material.c.actual
    net = db.case((per_material.c.counted == 1, db.func.round(actual - book, 2)))
    return db.session.query(first.id.label('first_id'), first.material_id.label('material_id'), book.label('book'),
                            actual.label('actual'), net.label('net')).select_from(
        per_material).join(first, first.id == per_material.c.first_id)


def overlapping_stocktake_adjustment(check, material_ids, warehouse, *, posting=False, exclude_order=None):
    """Find a competing draft or a posting made after this count began."""
    from services.warehouse_scope import _warehouse_document_match_clause

    query = (AdjustmentOrder.query.join(AdjustmentOrderItem)
             .filter(AdjustmentOrder.source_type.in_(STOCKTAKE_SOURCES),
                     AdjustmentOrderItem.material_id.in_(material_ids),
                     _warehouse_document_match_clause(AdjustmentOrder.warehouse, warehouse)))
    if exclude_order is not None:
        query = query.filter(AdjustmentOrder.id != exclude_order)
    if check is not None:
        query = query.filter(db.or_(AdjustmentOrder.source_type != 'check',
                                    AdjustmentOrder.source_id != check.id,
                                    AdjustmentOrder.source_id.is_(None)))
    started_at = (check.frozen_at or check.created_at) if check is not None else None
    if started_at:
        recent = db.and_(AdjustmentOrder.status == 'completed', db.exists().where(
            StockTransaction.reference_type == 'adjustment',
            StockTransaction.reference_id == AdjustmentOrder.id,
            StockTransaction.transaction_type.in_(('adjustment_in', 'adjustment_out')),
            StockTransaction.created_at >= started_at))
    else:
        recent = db.false()
    # If legacy duplicates already exist, either may be reviewed first. The next
    # posting is blocked by that first posting's ledger entry.
    condition = recent if posting else db.or_(recent, AdjustmentOrder.status == 'pending')
    return query.filter(condition).order_by(AdjustmentOrder.id).first()


def validate_stocktake_adjustment(order, warehouse):
    """Verify that a pending adjustment still matches its completed source."""
    from models import InventoryCheckScan
    from services.stock_primitives import resolve_inventory_warehouse_id

    if order.source_type == 'check_scan':
        scan = db.session.get(InventoryCheckScan, order.source_id) if order.source_id else None
        if scan is None or scan.status == 'void':
            return '来源扫码盘点单不存在或已作废，无法完成该调整单'
        if scan.warehouse and resolve_inventory_warehouse_id(scan.warehouse) != warehouse.id:
            return '调整单与来源扫码盘点单的仓库不一致，无法完成该调整单'
        return None
    if order.source_type != 'check':
        return None
    check = db.session.get(InventoryCheck, order.source_id)
    if (check is None or check.status != 'completed'
            or resolve_inventory_warehouse_id(check.warehouse) != warehouse.id):
        return '调整单与来源盘点单的状态或仓库不一致，请从来源盘点单重新生成'
    expected = {}
    for material_id, (first, counted) in grouped_stocktake_counts(check).items():
        _, _, delta = stocktake_quantities(first, counted)
        if counted and delta and (delta > 0) == (order.adjustment_type == 'surplus'):
            expected[material_id] = (delta, (counted[0].area or '').strip())
    actual = {row.material_id: (row.quantity, (row.location or '').strip()) for row in order.items}
    if order.adjustment_type not in ('surplus', 'loss') or actual != expected or len(actual) != len(order.items):
        return '调整数量或库位与来源盘点单不一致，请从来源盘点单重新生成'
    conflict = overlapping_stocktake_adjustment(check, actual, warehouse, posting=True, exclude_order=order.id)
    if conflict:
        return f'同仓物料在本次盘点开始后已由调整单 {conflict.adjustment_no} 过账，请重新盘点'
    return None
