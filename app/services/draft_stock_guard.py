"""Refuse to discard ledger history that still contributes to stock."""
from collections import defaultdict
from decimal import Decimal


class DraftStockConflict(ValueError):
    """Manual reconciliation is required before this draft can be deleted."""


def validate_draft_movements(movements, *, use_locations, legacy_owners):
    balances = defaultdict(Decimal)
    for row in movements:
        location = (row['location'] or '').strip()
        warehouse_id = row['warehouse_id'] or legacy_owners.get(location)
        if not warehouse_id or not row['material_id']:
            raise DraftStockConflict('草稿流水的物料或仓库归属不明，请核对后再删除')
        key = (row['material_id'], warehouse_id, location if use_locations else '')
        quantity = Decimal(str(row['quantity']))
        if not quantity.is_finite():
            raise DraftStockConflict('草稿库存流水数量异常，请核对后再删除')
        balances[key] += quantity
    if any(net != 0 for net in balances.values()):
        raise DraftStockConflict('草稿库存流水未按物料、仓库及适用库位冲平，请核对后再删除')
