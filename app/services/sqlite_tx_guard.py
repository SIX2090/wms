# -*- coding: utf-8 -*-
"""SQLite 写事务重入保护与 MRP 下推多单预锁辅助（避免循环内二次加锁触发 rollback）。"""
from __future__ import annotations

from flask import g, has_request_context


def ensure_sqlite_write_lock(db) -> None:
    """在 SQLite 上按需开启 BEGIN IMMEDIATE；当前事务已持写锁时直接重入，不执行 rollback。"""
    dialect = getattr(getattr(db, 'engine', None), 'dialect', None)
    if dialect is None or dialect.name != 'sqlite':
        return
    session = db.session()
    native_state = session.info.get('native_request')
    native_owns_tx = bool(native_state and native_state.get('atomic'))
    tx = session.get_transaction()
    already_locked = (
        tx is not None
        and session.info.get('_sqlite_write_lock_tx') is tx
        and bool(session.in_transaction())
    )
    if (
        already_locked
        or native_owns_tx
        or (has_request_context() and (getattr(g, 'web_document_receipt', None) or getattr(g, 'document_edit_guard', False)))
    ):
        return
    # 首次进入该服务时，外层可能已经通过 BEGIN IMMEDIATE 或实际写入持锁。
    # 先核对同一个驱动连接，不能通过回滚会话来探测是否需要开启事务。
    conn = session.connection()
    driver = getattr(conn.connection, 'driver_connection', conn.connection)
    if not getattr(driver, 'in_transaction', False):
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        # 纯读预检可能缓存了锁前数据。保留尚未刷新的上层业务变更。
        if not (session.new or session.dirty or session.deleted):
            session.expire_all()
    session.info['_sqlite_write_lock_tx'] = session.get_transaction()


def warehouse_matches_target(raw_name: str | None, target_wh) -> bool:
    """按仓库名称或编码匹配历史单据仓库字段。"""
    if target_wh is None:
        return True
    sc_wh = (raw_name or '').strip()
    aliases = {(target_wh.name or '').strip(), (target_wh.code or '').strip()}
    aliases.discard('')
    return sc_wh in aliases


def prepare_and_lock_mrp_wo_plans(
    normalized,
    items_map,
    default_bom_by_code,
    *,
    allocate_fn,
    lock_sales_fn,
):
    """先展开全部工单下推计划并按升序预锁来源销售订单，杜绝 flush 后二次加锁或死锁。"""
    planned_batches = []
    sales_ids = set()
    for row in normalized:
        mrp_it = items_map[row['item_id']]
        mat = mrp_it.material
        plans = allocate_fn(
            mrp_it.source_breakdown_json,
            float(mrp_it.pushed_qty or 0),
            float(row['quantity']),
            default_bom_by_code.get((mat.code or '').strip()),
            by_sales_line=True,
        )
        for (_, sales_id, sales_line_id), _qty in plans:
            if sales_line_id and sales_id:
                sales_ids.add(sales_id)
        planned_batches.append((row, mrp_it, mat, plans))

    locked_sales = {}
    for sales_id in sorted(sales_ids):
        sale, locked = lock_sales_fn(sales_id)
        if not locked or sale.shipment_status in ('shipped', 'closed'):
            raise ValueError('来源销售订单已变化，请重新核对')
        locked_sales[sales_id] = sale
    return planned_batches, locked_sales
