"""入库明细的联表筛选和行映射。汇总与明细共用筛选条件。"""
from db import db
from models import Customer, InOrder, InOrderItem, Material, Supplier, Unit, User
from services.document_filters import _apply_header_or_item_contract_filters
from services.ledger_references import _report_detail_url
from services.report_filters import (
    _document_warehouse_scope, _material_filter_clause, _safe_float, _supplier_filter_clause,
)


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
