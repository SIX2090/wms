# -*- coding: utf-8 -*-
# 单据表仓库过滤的唯一判据（R6 收口，2026-09-25）。
#
# 背景：报表链路此前存在三种互斥的仓库判据——
#   A. 单据表裸字符串匹配（InOrder.warehouse == filters['warehouse']）
#   B. warehouse_id 外键 + 仓库级聚合（get_warehouse_stock_quantities）
#   C. warehouse_id 优先 + location 字符串兜底（_warehouse_scoped_txn_condition）
# A 最脆弱：单据表 warehouse 为 String(100)，改名即失配、混存即漏查、
# 且全程静默。台账「仓库」根因出现 198 次，为第一大来源。
#
# 本模块把「单据表（InOrder/OutOrder/InventoryCheck/SubcontractOrder/
# ProductionRequisition 等）」的仓库过滤收口到唯一函数，杜绝「修一处漏一处」。
#
# 已完成入出库按本次有效过账仓核对，保留没有仓库 ID 的旧单名和编码匹配。
# 其他单据及无仓库档案的文本查询保留原规则。只读判断，不回填原单或流水。
#
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明（lint 折叠行号偏移问题，
# 见 routes/adjustment.py 与 services/warehouse_stock_service.py 同注）。

from __future__ import annotations


def document_warehouse_filter(model, warehouse_name=None, warehouse_code=None):
    """单据表仓库过滤的唯一判据，返回 SQLAlchemy 条件或 None。

    参数：
        model: 单据模型类（需具备 `warehouse` 字符串列）。
        warehouse_name: 仓库名（filters['warehouse']）。
        warehouse_code: 仓库编码（filters['warehouse_code']）。

    返回：
        SQLAlchemy 布尔条件（`or_`）；两参数均为空时返回 None，调用方应
        跳过过滤（不得退化为「匹配全部」以外的语义）。

    兼容说明：单据 warehouse 字段历史上混存仓库名与仓库编码——
    手机端手工录入存编码、网页端存名称，故两者任一匹配（BUG-2026-08-02-014 /
    BUG-2026-08-18-004 既有口径）。名称与编码相同时不重复追加条件。
    """
    from db import db

    name = (warehouse_name or '').strip() if isinstance(warehouse_name, str) else (warehouse_name or '')
    code = (warehouse_code or '').strip() if isinstance(warehouse_code, str) else (warehouse_code or '')

    match_any = []
    if name:
        match_any.append(model.warehouse == name)
    if code and code != name:
        match_any.append(model.warehouse == code)
    if not match_any:
        return None
    return db.or_(*match_any)


def _posted_order_warehouse_clause(model, warehouse_id, aliases, *, require_header=False):
    """同单最后一次反提交后的有效流水必须一致。批量写入不扩大原筛选范围。"""
    from sqlalchemy import and_, case, func, or_, select
    from models import StockTransaction as txn, Warehouse

    kind = model.__tablename__
    if kind == 'in_order':
        posted, reversal = ('in', 'add_in_item', 'adjust_in_item', 'delete_in_item'), 'revert_in'
    elif kind == 'out_order':
        posted, reversal = ('out',), 'revert_out'
    else:
        raise ValueError('仅支持入库单和出库单')

    # 按来源类型和单号做关联子查询，不把流水直接联到明细行上，以免放大汇总。
    source = and_(txn.reference_type == kind, txn.reference_id == model.id)
    last = (select(func.coalesce(func.max(txn.id), 0))
            .where(source, txn.transaction_type == reversal).correlate(model).scalar_subquery())
    title = func.trim(model.warehouse)
    by_header = title.in_(aliases)
    other_owner = select(Warehouse.id).where(
        Warehouse.id != warehouse_id, or_(Warehouse.name == title, Warehouse.code == title),
    ).correlate(model).exists()
    matches = and_(func.min(txn.warehouse_id) == warehouse_id,
                   func.max(txn.warehouse_id) == warehouse_id)
    current = (select(case((func.count(txn.warehouse_id) == 0, by_header), else_=matches))
               .where(source, txn.id > last, txn.transaction_type.in_(posted))
               .correlate(model).scalar_subquery())
    # 明确属于别仓的单据先排除。避免为每张无关单据加载整个过账周期。
    verified = case((other_owner, False), else_=current)
    clause = case((model.status == 'completed', verified), else_=by_header)
    return and_(model.warehouse.in_(aliases), clause) if require_header else clause


def _warehouse_document_match_clause(column, warehouse=None,
                                     warehouse_name=None, warehouse_code=None, *, require_header=False):
    """有仓库档案的入出库单同时核实过账仓，其他单据使用有效名称和编码。"""
    from db import db
    from services.warehouse_identity import warehouse_aliases

    values = []
    if warehouse is not None:
        for v in warehouse_aliases(warehouse):
            v = (v or '').strip()
            if v and v not in values:
                values.append(v)
        model = getattr(column, 'class_', None)
        if getattr(model, '__tablename__', None) in ('in_order', 'out_order') and warehouse.id is not None:
            return _posted_order_warehouse_clause(model, warehouse.id, values, require_header=require_header)
    for v in (warehouse_name, warehouse_code):
        v = (v or '').strip()
        if v and v not in values:
            values.append(v)
    if not values:
        return db.false()
    return db.or_(*[column == v for v in values])
