"""入库明细的联表筛选、行映射、SQL 分页与报表构建。汇总与明细共用筛选条件。"""
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from db import db
from models import Customer, InOrder, InOrderItem, Material, Supplier, Unit, User
from services.document_filters import _apply_header_or_item_contract_filters
from services.ledger_references import _report_detail_url
from services.report_columns import _in_detail_columns
from services.report_detail_summary import _detail_unit_summary, summarize_detail_by_business_type
from services.report_filters import (
    _document_warehouse_scope, _material_filter_clause, _safe_float, _supplier_filter_clause,
)
from services.report_paging import _report_check_row_limit, _sql_order_by

REPORT_ROW_LIMIT = 50000

_IN_DETAIL_SORT_MAP = {
    'date': InOrder.date,
    'order_no': InOrder.order_no,
    'business_type': func.coalesce(func.nullif(InOrder.business_type, ''), '采购入库'),
    'contract_no': func.coalesce(InOrderItem.contract_no, InOrder.contract_no, ''),
    'project_name': func.coalesce(InOrderItem.project_name, InOrder.project_name, ''),
    'supplier': Supplier.name,
    'customer': Customer.name,
    'warehouse': InOrder.warehouse,
    'location': InOrder.location,
    'is_customer_supplied': InOrderItem.is_customer_supplied,
    'material_code': Material.code,
    'material_name': Material.name,
    'spec': Material.spec,
    'batch_no': InOrderItem.batch_no,
    'expiry_date': InOrderItem.expiry_date,
    'unit': Unit.name,
    'quantity': InOrderItem.quantity,
    'price': InOrderItem.price,
    'amount': InOrderItem.amount,
    'status': InOrder.status,
    'operator': User.username,
    'remark': InOrder.remark,
    'item_remark': InOrderItem.remark,
}


def _in_detail_row(item):
    """入库明细行映射（_collect_in_detail_rows 与 SQL 分页 builder 共用，防止两份映射漂移）。"""
    order = item.in_order
    material = item.material
    if material is None:
        return None
    return {
        'date': order.date.isoformat() if order.date else '',
        'order_no': order.order_no or '',
        'order_url': _report_detail_url('in_order_detail', order.id),
        'business_type': order.business_type or '采购入库',
        'contract_no': item.contract_no if item.contract_no is not None else (order.contract_no or ''),
        'project_name': item.project_name if item.project_name is not None else (order.project_name or ''),
        'supplier': order.supplier.name if order.supplier else '',
        'customer': order.customer.name if order.customer else '',
        'warehouse': order.warehouse or '',
        'location': order.location or '',
        'is_customer_supplied': '是' if item.is_customer_supplied else '否',
        'material_code': material.code or '',
        'material_name': material.name or '',
        'spec': material.spec or '',
        'batch_no': item.batch_no or '',
        'expiry_date': item.expiry_date.isoformat() if item.expiry_date else '',
        'unit': material.unit.name if material.unit else '',
        'quantity': _safe_float(item.quantity),
        'price': _safe_float(item.price),
        'amount': _safe_float(item.amount),
        'status': order.status or '',
        'operator': order.operator.username if order.operator else '',
        'remark': order.remark or '',
        'item_remark': item.remark or '',
    }


def _filtered_in_detail_query(filters):
    """入库明细带全部筛选条件（不含排序/分页）的 query。

    BUG-2026-09-07-004：从 _collect_in_detail_rows 提取，供内存全量路径与
    SQL 分页路径共用同一 WHERE 口径。Supplier/Customer/operator/User/Unit
    统一 outerjoin（supplier 关键词筛选原为 INNER JOIN——加关键词过滤后
    不匹配的行同样被排除，outerjoin+filter 语义等价，且支撑排序映射）。
    """
    query = InOrderItem.query.join(InOrder).join(Material, InOrderItem.material_id == Material.id)\
        .outerjoin(Supplier, InOrder.supplier_id == Supplier.id)\
        .outerjoin(Customer, InOrder.customer_id == Customer.id)\
        .outerjoin(User, InOrder.operator_id == User.id)\
        .outerjoin(Unit, Material.unit_id == Unit.id)
    # BUG-2026-08-18-004：此前硬编码只查"采购入库"，手机端"产品入库"、
    # 网页端"其他入库"在入库明细报表里永远查不出来。改为可选筛选，
    # business_type 为空表示全部入库类型。
    business_type = (filters.get('business_type') or '').strip()
    if business_type == '采购入库':
        query = query.filter(db.or_(InOrder.business_type.is_(None), InOrder.business_type.in_(('', business_type))))
    elif business_type:
        query = query.filter(InOrder.business_type == business_type)
    # BUG-2026-08-02-014：入库明细按仓库过滤；兼容历史数据仓库名/编号不统一
    # R6 收口（2026-09-25）：改走唯一判据 document_warehouse_filter，
    # 消除报表链路三种互斥仓库判据并存（见 services/warehouse_scope.py）。
    warehouse_clause = _document_warehouse_scope(InOrder, filters)
    if warehouse_clause is not None:
        query = query.filter(warehouse_clause)
    if filters['start_date']:
        query = query.filter(InOrder.date >= filters['start_date'])
    if filters['end_date']:
        query = query.filter(InOrder.date <= filters['end_date'])
    if filters['supplier_id']:
        query = query.filter(InOrder.supplier_id == filters['supplier_id'])
    supplier_clause = _supplier_filter_clause(filters.get('supplier'))
    if supplier_clause is not None:
        query = query.filter(supplier_clause)
    customer = (filters.get('customer') or '').strip()
    if filters.get('customer_id'):
        query = query.filter(InOrder.customer_id == filters['customer_id'])
    if customer:
        query = query.filter(db.or_(Customer.name.icontains(customer, autoescape=True),
                                    Customer.code.icontains(customer, autoescape=True)))
    if filters['status']:
        query = query.filter(InOrder.status == filters['status'])
    if filters.get('material_id'):
        query = query.filter(InOrderItem.material_id == filters['material_id'])
    if filters.get('batch_no'):
        query = query.filter(InOrderItem.batch_no == filters['batch_no'])
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        query = query.filter(material_clause)
    return _apply_header_or_item_contract_filters(
        query, InOrder, InOrderItem, 'in_order_id',
        contract_no_filter=filters.get('contract_no'),
        project_name_filter=filters.get('project_name'), item_level=True)


def _collect_in_detail_rows(filters, *, row_limit=None):
    # BUG-2026-08-02-014：AGENTS.md 报表仓库必填，无仓库不返回数据
    if not filters.get('warehouse_id') and not filters.get('warehouse'):
        return []
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    query = _filtered_in_detail_query(filters).options(
        joinedload(InOrderItem.in_order).joinedload(InOrder.supplier),
        joinedload(InOrderItem.in_order).joinedload(InOrder.customer),
        joinedload(InOrderItem.in_order).joinedload(InOrder.operator),
        joinedload(InOrderItem.material).joinedload(Material.unit),
    ).order_by(
        InOrder.date.desc(),
        InOrder.order_no.desc(),
        InOrderItem.id.desc(),
    )
    items = _report_check_row_limit(query, limit, '入库明细').all()
    rows = []
    for item in items:
        row = _in_detail_row(item)
        if row is not None:
            rows.append(row)
    return rows


def _sql_paged_in_detail_report(filters, *, row_limit=None):
    """入库明细 SQL 分页 builder：返回 (columns, rows, summary, total)。"""
    columns = _in_detail_columns()
    # AGENTS.md 报表仓库必填，无仓库不返回数据
    if not filters.get('warehouse_id') and not filters.get('warehouse'):
        return columns, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    base = _filtered_in_detail_query(filters)
    if filters.get('_skip_summary') and filters.get('_known_total') is not None:
        total = int(filters['_known_total'])
        summary = {'count': total, 'quantity': 0, 'amount': 0}
    else:
        summary = _detail_unit_summary(base, InOrderItem)
        bt_rows = base.with_entities(
            InOrder.business_type,
            Unit.name,
            func.count(InOrderItem.id),
            func.sum(InOrderItem.quantity),
            func.sum(InOrderItem.amount),
        ).group_by(InOrder.business_type, Unit.id, Unit.name).all()
        summary.update(summarize_detail_by_business_type(bt_rows))
        total = summary['count']
    query = _sql_order_by(
        base,
        _IN_DETAIL_SORT_MAP,
        filters.get('sort_field'),
        filters.get('sort_order'),
        (InOrder.date.desc(), InOrder.order_no.desc(), InOrderItem.id.desc()),
        InOrderItem.id,
    ).options(
        joinedload(InOrderItem.in_order).joinedload(InOrder.supplier),
        joinedload(InOrderItem.in_order).joinedload(InOrder.customer),
        joinedload(InOrderItem.in_order).joinedload(InOrder.operator),
        joinedload(InOrderItem.material).joinedload(Material.unit),
    )
    if filters.get('export') == 'excel':
        items = _report_check_row_limit(query, limit, '入库明细导出').all()
    else:
        page = max(int(filters.get('page') or 1), 1)
        page_size = max(int(filters.get('page_size') or 20), 1)
        offset = (page - 1) * page_size
        items = query.offset(offset).limit(page_size).all() if offset < total else []
    rows = []
    for item in items:
        row = _in_detail_row(item)
        if row is not None:
            rows.append(row)
    if not filters.get('include_prices', True):
        from services.report_print_preview import visible_report_data

        columns, rows = visible_report_data(columns, rows, include_prices=False)
        summary.pop('amount', None)
        summary.pop('net_amount', None)
        for bt_row in summary.get('by_business_type') or ():
            bt_row.pop('amount', None)
    return columns, rows, summary, total


def _build_in_detail_report(filters, *, row_limit=None):
    columns, rows, summary, _ = _sql_paged_in_detail_report(
        dict(filters, export='excel'), row_limit=row_limit
    )
    return columns, rows, summary
