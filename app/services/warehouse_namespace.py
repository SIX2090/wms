"""Write-side namespace invariants for warehouse records in the caller transaction."""
from sqlalchemy import select


class WarehouseIdentityError(ValueError):
    """An alias cannot safely identify exactly one warehouse."""


def lock_warehouse_namespace(session):
    """Serialize namespace checks with writes, including when the catalog is empty."""
    # SQLite SELECT/FOR UPDATE cannot reserve an empty namespace. This no-op
    # write acquires its existing transaction's writer lock, without committing
    # or rolling back any caller-owned changes.
    session.connection().exec_driver_sql('UPDATE warehouse SET id = id WHERE 0')


def validate_warehouse_namespace(session, warehouses, *, warehouse_model):
    """Check committed and pending aliases while holding the same write transaction."""
    lock_warehouse_namespace(session)
    rows = session.connection().execute(select(warehouse_model.id, warehouse_model.code, warehouse_model.name)).all()
    for warehouse in warehouses:
        aliases = {value for value in (warehouse.code, warehouse.name) if value}
        if any(row.id != warehouse.id and aliases.intersection((row.code, row.name)) for row in rows):
            raise WarehouseIdentityError('仓库名称与编码存在跨仓重名，请使用不同的仓库名称和编码')
        if any(other is not warehouse and aliases.intersection((other.code, other.name))
               for other in warehouses):
            raise WarehouseIdentityError('本批仓库名称与编码存在跨仓重名，请核对后重新导入')
