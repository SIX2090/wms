"""报表查询与采购实收共用的仓库、物料及供应商条件。"""
from sqlalchemy import select

from db import db
from models import Material, Supplier, Warehouse
from services.stock_primitives import ReportFilterError
from services.warehouse_identity import warehouse_aliases


def _keyword_tokens(keyword):
    return [token for token in str(keyword or '').split() if token]


def _material_filter_clause(keyword):
    clauses = []
    for token in _keyword_tokens(keyword):
        clauses.append(db.or_(
            Material.code.icontains(token, autoescape=True),
            Material.name.icontains(token, autoescape=True),
            Material.spec.icontains(token, autoescape=True),
        ))
    return db.and_(*clauses) if clauses else None


def _supplier_filter_clause(keyword):
    clauses = []
    for token in _keyword_tokens(keyword):
        clauses.append(db.or_(
            Supplier.code.icontains(token, autoescape=True),
            Supplier.name.icontains(token, autoescape=True),
        ))
    return db.and_(*clauses) if clauses else None


def _document_warehouse_scope(model, filters):
    """单据表仓库过滤的唯一入口（R6 收口，2026-09-25）。

    此前报表链路有 7 处手写 `match_any = [X.warehouse == filters['warehouse']]`
    重复片段，是「仓库」根因（台账 198 次，第一大来源）反复复发的温床：
    修一处漏一处。现统一委托 services.warehouse_scope.document_warehouse_filter。

    返回 SQLAlchemy 条件；无条件时返回 None，调用方须跳过过滤
    （不得改成 filter(True) 之类的等价写法，以免语义漂移）。
    """
    from services.warehouse_scope import document_warehouse_filter
    if filters.get('warehouse_id'):
        warehouse = db.session.execute(
            select(Warehouse.id, Warehouse.name, Warehouse.code)
            .where(Warehouse.id == filters['warehouse_id'])).one_or_none()
        if warehouse is None:
            return db.false()
        aliases = warehouse_aliases(warehouse)
        if set(aliases) != {v.strip() for v in (warehouse.name, warehouse.code) if v and v.strip()}:
            raise ReportFilterError('仓库名称与其他仓库编码重名，历史单据归属待核，请先核对仓库档案')
        return model.warehouse.in_(aliases)
    return document_warehouse_filter(
        model, filters.get('warehouse'), filters.get('warehouse_code'))
