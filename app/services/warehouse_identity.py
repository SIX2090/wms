"""Warehouse names and codes share one namespace; IDs remain authoritative."""
from sqlalchemy import select


from services.warehouse_namespace import WarehouseIdentityError, lock_warehouse_namespace


def resolve_warehouse_text(value, *, strict=False):
    """Resolve text only when unique, before applying any active-state filter."""
    from models.master_data import Warehouse
    from db import db
    text = str(value or '').strip()
    if not text:
        return None
    matches = Warehouse.query.filter(
        db.or_(Warehouse.name == text, Warehouse.code == text)).limit(2).all()
    if len(matches) > 1:
        if strict:
            raise WarehouseIdentityError('仓库名称与编码存在跨仓重名或歧义，请按明确仓库ID操作并人工核对档案')
        return None
    return matches[0] if matches else None


def warehouse_aliases(warehouse):
    """Legacy text may supplement an ID only when no other master record owns it."""
    from models.master_data import Warehouse
    aliases = list(dict.fromkeys(value.strip() for value in (warehouse.name, warehouse.code) if value))
    if not aliases:
        return []
    from db import db
    rows = db.session.query(Warehouse.id, Warehouse.name, Warehouse.code).filter(
        db.or_(Warehouse.name.in_(aliases), Warehouse.code.in_(aliases))).all()
    return [alias for alias in aliases if not any(
        row.id != warehouse.id and alias in (row.name, row.code) for row in rows)]


def _stock_lookup_aliases(warehouse, bins_enabled):
    """关闭库位且仓库 ID 已知时，分仓流水按唯一归属处理历史位置，无需预查别名。"""
    if not bins_enabled and warehouse.id is not None:
        return ()
    return warehouse_aliases(warehouse)


def bin_warehouse_condition(inventory, warehouse_id, aliases, *, bins=None):
    """A legacy bin row cannot borrow a conflicting assignment for the same material."""
    from sqlalchemy import and_, exists, func, or_, select
    from sqlalchemy.orm import aliased
    other = aliased(bins if bins is not None else inventory)
    conflict = exists(select(other.id).where(
        other.material_id == inventory.material_id,
        func.trim(other.location) == func.trim(inventory.location),
        other.warehouse_id != warehouse_id,
    ).correlate(inventory))
    return or_(inventory.warehouse_id == warehouse_id, and_(
        inventory.warehouse_id.is_(None), func.trim(inventory.location).in_(aliases), ~conflict))


def warehouse_id_or_legacy_text(model, warehouse):
    """Prefer the document's warehouse ID. Accept only unique historical aliases."""
    from db import db
    from sqlalchemy import false, func
    if warehouse is None:
        return false()
    return db.or_(model.warehouse_id == warehouse.id, db.and_(
        model.warehouse_id.is_(None), func.trim(model.warehouse).in_(warehouse_aliases(warehouse))))


def _keyed_warehouse_deduction(material_id, warehouse_id, quantity, *, epsilon):
    """锁内核对。仅多仓且该物料每笔流水均有仓库 ID 时，省去名称和来源回查。"""
    from sqlalchemy import func
    from db import db
    from models import StockTransaction, Warehouse

    txn = StockTransaction
    scope = txn.material_id == material_id
    all_keyed = ~select(txn.id).where(scope, txn.warehouse_id.is_(None)).exists()
    balance = select(func.coalesce(func.sum(txn.quantity), 0)).where(
        scope, txn.warehouse_id == warehouse_id).scalar_subquery()
    # 空账、单仓和带历史空键的流水全部交回原有分仓判据。
    current = db.session.execute(select(balance).where(
        select(Warehouse.id).limit(1).offset(1).exists(),
        select(txn.id).where(scope).exists(), all_keyed)).scalar_one_or_none()
    if current is None:
        return None
    # 条件 UPDATE 仍复查分仓余额。出现未归属流水时拒绝本次扣减。
    return float(current), [all_keyed, balance - quantity >= -epsilon]


def legacy_warehouse_location_owners():
    """Select unambiguous owners of historical text stored in stock_transaction.location."""
    from sqlalchemy import func, union_all
    from models.inventory import LocationInventory
    from models.master_data import Warehouse

    claims = union_all(
        select(func.trim(Warehouse.name).label('value'), Warehouse.id.label('warehouse_id')),
        select(func.trim(Warehouse.code), Warehouse.id),
        select(func.trim(LocationInventory.location), LocationInventory.warehouse_id)
        .where(LocationInventory.warehouse_id.is_not(None)).distinct(),
    ).subquery()
    return (select(claims.c.value, func.min(claims.c.warehouse_id).label('warehouse_id'))
            .where(claims.c.value != '').group_by(claims.c.value)
            .having(func.min(claims.c.warehouse_id) == func.max(claims.c.warehouse_id)))


def _find_or_create_warehouse(name):
    from db import db
    from models.master_data import Warehouse
    name = (name or '').strip()
    if not name:
        return None
    warehouse = resolve_warehouse_text(name, strict=True)
    if not warehouse:
        seq = Warehouse.query.count() + 1
        code = f'WH{seq:03d}'
        while resolve_warehouse_text(code, strict=True):
            seq += 1
            code = f'WH{seq:03d}'
        warehouse = Warehouse(code=code, name=name, status='active')
        db.session.add(warehouse)
        db.session.flush()
    return warehouse
