"""Read net daily demand from the forecast's existing stock movement types."""

from sqlalchemy import and_, case, func, or_, select, union_all

from models import StockTransaction


def demand_forecast_history(history_start, warehouse=None):
    kind = StockTransaction.transaction_type
    outbound = kind.in_(('out', 'adjustment_out'))
    day = func.date(StockTransaction.created_at)
    linked_document = func.coalesce(and_(StockTransaction.reference_id > 0, or_(
        and_(StockTransaction.reference_type == 'out_order', kind.in_(('out', 'revert_out'))),
        and_(StockTransaction.reference_type == 'adjustment', kind.in_(('adjustment_out', 'revert_adjustment_out'))),
    )), False)
    quantity = func.abs(StockTransaction.quantity)
    net = case((outbound, quantity), else_=-quantity)
    in_window = StockTransaction.created_at >= history_start
    wh_cond = None
    if warehouse is not None:
        wh_id = getattr(warehouse, 'id', None)
        wh_tokens = [tok for tok in {getattr(warehouse, 'name', None), getattr(warehouse, 'code', None)} if tok]
        clauses = []
        if wh_id is not None:
            clauses.append(StockTransaction.warehouse_id == wh_id)
        if wh_tokens:
            clauses.append(and_(StockTransaction.warehouse_id.is_(None), StockTransaction.location.in_(wh_tokens)))
        wh_cond = or_(*clauses) if clauses else None

    # Include earlier postings for recent documents so an old debit and its
    # recent revert cannot cancel a legitimate re-completion inside the window.
    recent_where = [in_window, outbound, linked_document]
    if wh_cond is not None:
        recent_where.append(wh_cond)
    recent_documents = (
        select(StockTransaction.material_id, StockTransaction.reference_type, StockTransaction.reference_id)
        .where(*recent_where)
        .distinct()
        .cte('forecast_recent_document')
    )
    documented_where = [linked_document]
    if wh_cond is not None:
        documented_where.append(wh_cond)
    documented = (
        select(
            StockTransaction.material_id,
            func.max(case((outbound, day))).label('day'),
            func.sum(net).label('quantity'),
        )
        .join(recent_documents, and_(
            StockTransaction.material_id == recent_documents.c.material_id,
            StockTransaction.reference_type == recent_documents.c.reference_type,
            StockTransaction.reference_id == recent_documents.c.reference_id,
        ))
        .where(*documented_where)
        .group_by(StockTransaction.material_id, StockTransaction.reference_type, StockTransaction.reference_id)
    )
    # Keep historical debits, but never use an unlinked revert to subtract
    # demand from another document, warehouse, or movement of the same item.
    unlinked_where = [in_window, outbound, ~linked_document]
    if wh_cond is not None:
        unlinked_where.append(wh_cond)
    unlinked = (
        select(StockTransaction.material_id, day.label('day'), func.sum(quantity).label('quantity'))
        .where(*unlinked_where)
        .group_by(StockTransaction.material_id, day)
    )
    source = union_all(documented, unlinked).cte('forecast_outbound_source')
    return (
        select(source.c.material_id, source.c.day, func.sum(source.c.quantity).label('quantity'))
        .where(source.c.quantity > 0)
        .group_by(source.c.material_id, source.c.day)
        .cte('forecast_daily_demand')
    )
