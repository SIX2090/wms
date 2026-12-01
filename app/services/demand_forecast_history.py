"""Read net daily demand from the forecast's existing stock movement types."""

from sqlalchemy import and_, case, func, or_, select, union_all

from models import StockTransaction


def demand_forecast_history(history_start):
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

    # Include earlier postings for recent documents so an old debit and its
    # recent revert cannot cancel a legitimate re-completion inside the window.
    recent_documents = (
        select(StockTransaction.material_id, StockTransaction.reference_type, StockTransaction.reference_id)
        .where(in_window, outbound, linked_document)
        .distinct()
        .cte('forecast_recent_document')
    )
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
        .where(linked_document)
        .group_by(StockTransaction.material_id, StockTransaction.reference_type, StockTransaction.reference_id)
    )
    # Keep historical debits, but never use an unlinked revert to subtract
    # demand from another document, warehouse, or movement of the same item.
    unlinked = (
        select(StockTransaction.material_id, day.label('day'), func.sum(quantity).label('quantity'))
        .where(in_window, outbound, ~linked_document)
        .group_by(StockTransaction.material_id, day)
    )
    source = union_all(documented, unlinked).cte('forecast_outbound_source')
    return (
        select(source.c.material_id, source.c.day, func.sum(source.c.quantity).label('quantity'))
        .where(source.c.quantity > 0)
        .group_by(source.c.material_id, source.c.day)
        .cte('forecast_daily_demand')
    )
