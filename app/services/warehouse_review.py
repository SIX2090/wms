"""历史库存流水逐笔核对。仅读取已有归属线索，不参与过账或补录。"""
from sqlalchemy import and_, func, or_, select

from db import db
from models import InOrder, Material, OutOrder, StockTransaction, Unit, Warehouse
from services.report_catalog import REFERENCE_TYPE_LABELS, TRANSACTION_TYPE_LABELS
from services.stock_primitives import _ledger_source_warehouse_map
from services.warehouse_identity import legacy_warehouse_location_owners


def _warehouse_review_notice():
    """普通页面只检查空仓库编号和是否存在归属线索，不逐张加载历史单据。"""
    from services.warehouse_stock_service import count_null_warehouse_transactions

    count = count_null_warehouse_transactions()
    missing = False
    if count:
        txn = StockTransaction
        possible = db.session.scalar(select(txn.id).where(
            txn.warehouse_id.is_(None),
            or_(func.trim(txn.location) != '', and_(txn.reference_id.isnot(None), txn.reference_type != '')),
        ).limit(1))
        missing = possible is None and Warehouse.query.count() > 1
    return dict(null_warehouse_txn_count=count, all_missing_warehouse_clues=missing)


def _review_owner(txn, warehouses, names, source, location_id):
    """返回可证实的仓库、待核标志及依据。保留流水有 ID 时的原归属。"""
    label = (txn.location or '').strip()
    source_id = names.get(source)
    if txn.warehouse_id is not None:
        if txn.warehouse_id not in warehouses:
            return None, True, '原仓库档案不存在'
        if any(wid and wid != txn.warehouse_id for wid in (source_id, location_id)):
            return txn.warehouse_id, True, '仓库编号与名称或位置冲突'
        return txn.warehouse_id, False, '流水仓库编号'
    if len(warehouses) == 1:
        return next(iter(warehouses)), False, '单仓口径'
    if label and location_id not in warehouses:
        return None, True, '原位置不能唯一归仓'
    if source and not source_id:
        return None, True, '来源单据仓名不明或重名'
    if source_id and location_id and source_id != location_id:
        return None, True, '来源单据与原位置冲突'
    if source_id:
        return source_id, False, '来源单据'
    if location_id:
        return location_id, False, '原位置'
    return None, True, '无可核实的仓库或来源'


def stock_transaction_warehouse_review(*, before=None, pending=False):
    """先判断再分页，按流水 ID 倒序翻页，不以首批扫描数量代替待核全集。"""
    txn = StockTransaction
    warehouses = {w.id: w for w in Warehouse.query.all()}
    names = {}
    for warehouse in warehouses.values():
        for value in (warehouse.code, warehouse.name):
            value = (value or '').strip()
            if value and names.setdefault(value, warehouse.id) != warehouse.id:
                names[value] = None

    owners = legacy_warehouse_location_owners().subquery()
    location = func.trim(txn.location)
    title = func.trim(func.coalesce(InOrder.warehouse, OutOrder.warehouse))
    number = func.coalesce(InOrder.order_no, OutOrder.order_no)
    different = and_(title != '', title != Warehouse.name, title != Warehouse.code)
    statement = (select(txn, Material.code, Material.name, Unit.name, title, number, owners.c.warehouse_id)
                 .select_from(txn)
                 .outerjoin(Material, Material.id == txn.material_id)
                 .outerjoin(Unit, Unit.id == Material.unit_id)
                 .outerjoin(Warehouse, Warehouse.id == txn.warehouse_id)
                 .outerjoin(InOrder, and_(txn.reference_type == 'in_order', txn.reference_id == InOrder.id))
                 .outerjoin(OutOrder, and_(txn.reference_type == 'out_order', txn.reference_id == OutOrder.id))
                 .outerjoin(owners, owners.c.value == location)
                 .where(or_(Warehouse.id.is_(None), different, and_(
                     location != '', or_(owners.c.warehouse_id.is_(None), owners.c.warehouse_id != txn.warehouse_id))))
                 .order_by(txn.id.desc()))
    if before is not None:
        statement = statement.where(txn.id < before)
    rows = []
    results = db.session.execute(statement.execution_options(yield_per=200))
    try:
        for batch in results.partitions():
            sources = _ledger_source_warehouse_map([r[0] for r in batch], include_located=True)
            for movement, code, name, unit, original, order_no, location_id in batch:
                source = original or sources.get(movement.id, '')
                wid, review, reason = _review_owner(movement, warehouses, names, source, location_id)
                if pending and not review:
                    continue
                if len(rows) == 50:
                    return rows, rows[-1]['id']
                kind = movement.reference_type
                ref = REFERENCE_TYPE_LABELS.get(kind, kind or '无')
                rows.append(dict(
                    id=movement.id, date=movement.created_at, material_id=movement.material_id,
                    code=code, name=name, quantity=movement.quantity, unit=unit,
                    original_id=movement.warehouse_id, location=movement.location,
                    operation=TRANSACTION_TYPE_LABELS.get(movement.transaction_type, movement.transaction_type),
                    reference=ref, number=order_no or movement.reference_id, source=source,
                    warehouse_id=wid, warehouse=warehouses[wid].name if wid else '',
                    pending=review, reason=reason,
                ))
    finally:
        results.close()
    return rows, None
