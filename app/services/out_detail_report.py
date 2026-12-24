"""领料及其他出库明细的联表筛选、往来单位、行映射、SQL 分页与报表构建。"""
from sqlalchemy import case, func
from sqlalchemy.orm import joinedload

from db import db
from models import Department, Material, OutOrder, OutOrderItem, Unit, User
from services.document_filters import _apply_header_or_item_contract_filters
from services.ledger_references import _report_detail_url
from services.report_columns import _out_detail_columns
from services.report_detail_summary import _detail_unit_summary, summarize_detail_by_business_type
from services.report_filters import _document_warehouse_scope, _material_filter_clause, _safe_float
from services.report_paging import _report_check_row_limit, _sql_order_by

REPORT_ROW_LIMIT = 50000


# BUG-2026-09-22-013：出库报表默认口径要**排除**的业务类型。
# 采用排除式（而非「只放行领料类型」的放行式）是刻意的安全性取舍：
# 放行式在遇到 business_type 脏值（如实测存在的英文 'requisition'、
# 或未来新增但未同步登记的类型）时会**静默漏数**——用户的领料数据凭空
# 消失，比「采购退货混进来」更严重且更难发现。排除式只挡确定非领料的
# 类型，未知值一律保留，宁可多算不漏数。
OUT_NON_REQUISITION_BUSINESS_TYPES = (
    '采购退货出库',  # 退货给供应商，不是领用
    '其他出库',      # 非领料用途
    '销售出库',      # 归销售侧 /sales/outflow_report
)


def _out_detail_row(item):
    """出库明细行映射（_collect_out_detail_rows 与 SQL 分页 builder 共用，防止两份映射漂移）。"""
    order = item.out_order
    material = item.material
    if material is None:
        return None
    from services.sales_fulfillment import sales_delivery_identity
    delivery = sales_delivery_identity(item, order)
    department_name = order.department.name if order.department else ''
    customer_text = (order.customer or '') if order.business_type in OUT_NON_REQUISITION_BUSINESS_TYPES else (
        department_name or order.customer or '')
    return {
        'date': order.date.isoformat() if order.date else '',
        'order_no': order.order_no or '',
        'order_url': _report_detail_url('out_order_detail', order.id),
        # BUG-2026-09-22-013：补业务类型列。此前出库明细报表没有类型维度，
        # 用户无法分辨某行是领料、其他出库还是采购退货，也无法核对筛选是否生效。
        # 空类型按领料口径展示（与 out_order_list「空类型按领料计」一致）。
        'business_type': order.business_type or '领料单',
        'contract_no': delivery['contract_no'],
        'project_name': delivery['project_name'],
        'customer': customer_text,
        'picker': order.picker or '',
        'warehouse': order.warehouse or '',
        'location': order.location or '',
        'material_code': material.code or '',
        'material_name': material.name or '',
        'spec': material.spec or '',
        'unit': material.unit.name if material.unit else '',
        'quantity': _safe_float(item.quantity),
        'price': _safe_float(item.price),
        'amount': _safe_float(item.amount),
        'status': order.status or '',
        'operator': order.operator.username if order.operator else '',
        'purpose': order.purpose or '',
        'remark': order.remark or '',
        'item_remark': item.remark or '',
    }


def _out_detail_party_expression(*, legacy_search=False):
    # 历史“客户/领用单位”搜索允许在双方名称都为空时匹配用途。显示与排序只取实际名称。
    fallback = func.coalesce(OutOrder.purpose, '') if legacy_search else ''
    return case((OutOrder.business_type.in_(OUT_NON_REQUISITION_BUSINESS_TYPES),
                 func.coalesce(OutOrder.customer, '')),
                else_=func.coalesce(func.nullif(Department.name, ''), func.nullif(OutOrder.customer, ''), fallback))


def _filtered_out_detail_query(filters):
    """出库明细带全部筛选条件（不含排序/分页）的 query。

    BUG-2026-09-07-004：从 _collect_out_detail_rows 提取；客户/部门关键词筛选
    由 Python 循环下沉为 SQL 条件（部门名/客户文本/用途任一 ilike 命中，
    与原 Python 三字段 contains 语义等价），供内存全量路径与 SQL 分页路径
    共用同一 WHERE 口径。

    BUG-2026-09-22-013：补业务类型隔离。此前本查询**完全没有 business_type
    条件**，导致所有出库单混在同一份「领料/出库明细」里——采购退货出库
    （退货给供应商，不是领用）混进领料报表，虚增领料数量与金额，成本归集、
    领料对账、部门领用统计全部失真；且 `_build_report_filters` 的业务类型
    白名单原先只放行入库类型，`business_type=采购退货出库` 会被静默重置为空，
    用户**连筛都筛不掉**。
    口径与出库单列表页（`out_order_list`）保持一致：默认只报领料类，显式传
    business_type 时按该类型过滤。
    领料类 = '领料单' + 历史脏数据 'Android扫码出库'（BUG-2026-09-10-002 已确认
    手机原生端历史上写死该类型，每日报表口径已将其计入领料）+ 类型为空
    （PC 领料单列表 `out_order_list` 亦按「空类型按领料计」处理，口径对齐）。
    """
    query = OutOrderItem.query.join(OutOrder).join(Material, OutOrderItem.material_id == Material.id)\
        .outerjoin(Department, OutOrder.department_id == Department.id)\
        .outerjoin(User, OutOrder.operator_id == User.id)\
        .outerjoin(Unit, Material.unit_id == Unit.id)
    # BUG-2026-09-22-013：业务类型隔离（默认领料口径，显式传值时按值过滤）
    out_business_type = (filters.get('business_type') or '').strip()
    if out_business_type and out_business_type not in ('all', 'requisition'):
        query = query.filter(OutOrder.business_type == out_business_type)
    elif out_business_type != 'all':
        # 默认按「排除已知非领料类型」而非「只放行领料类型」实现。
        # 白名单式（只 OR 出 '领料单'/'Android扫码出库'/NULL）在其他域出现
        # business_type 脏值时会**静默漏数**——实测 `verify_bug_2026_08_02_018`
        # 里就存在 `business_type='requisition'`（英文值，非系统标准中文类型）的
        # 出库单，白名单会把它挡掉；生产库若有同类历史脏值，用户的领料数据会
        # 凭空消失，比「采购退货混进来」更严重。
        # 黑名单式只排除**确定不属于领料口径**的类型：采购退货出库（退货给
        # 供应商）、其他出库、销售出库（归销售侧报表）。未知/空/历史脏值一律
        # 保留，宁可多算也不漏数；用户仍可用显式 business_type 精确筛选。
        query = query.filter(db.or_(
            OutOrder.business_type.is_(None),
            OutOrder.business_type.notin_(OUT_NON_REQUISITION_BUSINESS_TYPES),
        ))
    # BUG-2026-08-02-014：出库明细按仓库过滤；兼容历史数据仓库名/编号不统一
    # （与入库明细 BUG-2026-08-18-004 同一修复：手机端手工录入存仓库编号，
    # 网页端存仓库名，只匹配名称会导致出库单据在报表里查不出来）
    # R6 收口（2026-09-25）：改走唯一判据 document_warehouse_filter，
    # 消除报表链路三种互斥仓库判据并存（见 services/warehouse_scope.py）。
    warehouse_clause = _document_warehouse_scope(OutOrder, filters)
    if warehouse_clause is not None:
        query = query.filter(warehouse_clause)
    if filters['start_date']:
        query = query.filter(OutOrder.date >= filters['start_date'])
    if filters['end_date']:
        query = query.filter(OutOrder.date <= filters['end_date'])
    if filters['status']:
        query = query.filter(OutOrder.status == filters['status'])
    # 客户/部门筛选：部门名、单据上的客户文本、用途任一命中即保留。
    # 此前只匹配部门名（无部门时回退用途），完全不查 OutOrder.customer，
    # 导致按客户名称筛选永远无结果。
    if filters.get('department_id'):
        query = query.filter(OutOrder.department_id == filters['department_id'])
    picker_keyword = (filters.get('picker') or '').strip()
    if picker_keyword:
        query = query.filter(OutOrder.picker.icontains(picker_keyword, autoescape=True))
    customer_keyword = (filters.get('customer') or '').strip()
    if customer_keyword:
        query = query.filter(_out_detail_party_expression(legacy_search=True).icontains(customer_keyword, autoescape=True))
    if filters.get('material_id'):
        query = query.filter(OutOrderItem.material_id == filters['material_id'])
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        query = query.filter(material_clause)
    return _apply_header_or_item_contract_filters(
        query, OutOrder, OutOrderItem, 'out_order_id',
        contract_no_filter=filters.get('contract_no'),
        project_name_filter=filters.get('project_name'), item_level=True)


_OUT_DETAIL_SORT_MAP = {
    'date': OutOrder.date,
    'order_no': OutOrder.order_no,
    # BUG-2026-09-22-013：业务类型列可排序，与 _IN_DETAIL_SORT_MAP 对齐（空值归一化为领料单）
    'business_type': func.coalesce(func.nullif(OutOrder.business_type, ''), '领料单'),
    'contract_no': func.coalesce(func.nullif(OutOrderItem.contract_no, ''), OutOrder.contract_no, ''),
    'project_name': func.coalesce(func.nullif(OutOrderItem.project_name, ''), OutOrder.project_name, ''),
    'customer': _out_detail_party_expression(),
    'picker': OutOrder.picker,
    'warehouse': OutOrder.warehouse,
    'location': OutOrder.location,
    'material_code': Material.code,
    'material_name': Material.name,
    'spec': Material.spec,
    'unit': Unit.name,
    'quantity': OutOrderItem.quantity,
    'price': OutOrderItem.price,
    'amount': OutOrderItem.amount,
    'status': OutOrder.status,
    'operator': User.username,
    'purpose': OutOrder.purpose,
    'remark': OutOrder.remark,
    'item_remark': OutOrderItem.remark,
}


def _collect_out_detail_rows(filters, *, row_limit=None):
    # BUG-2026-08-02-014：AGENTS.md 报表仓库必填，无仓库不返回数据（显式全部仓库除外）
    if not filters.get('all_warehouses') and not filters.get('warehouse_id') and not filters.get('warehouse'):
        return []
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    query = _filtered_out_detail_query(filters).options(
        joinedload(OutOrderItem.out_order).joinedload(OutOrder.department),
        joinedload(OutOrderItem.out_order).joinedload(OutOrder.operator),
        joinedload(OutOrderItem.material).joinedload(Material.unit),
    ).order_by(
        OutOrder.date.desc(),
        OutOrder.order_no.desc(),
        OutOrderItem.id.desc(),
    )
    items = _report_check_row_limit(query, limit, '出库明细').all()
    rows = []
    for item in items:
        row = _out_detail_row(item)
        if row is not None:
            rows.append(row)
    return rows


def _sql_paged_out_detail_report(filters, report_type='out_detail', *, row_limit=None):
    """出库明细 SQL 分页 builder：返回 (columns, rows, summary, total)。"""
    if report_type == 'requisition_detail':
        filters = dict(filters, business_type='')
    elif report_type == 'other_out_detail':
        filters = dict(filters, business_type='其他出库')
    columns = _out_detail_columns(report_type)
    include_prices = filters.get('include_prices', True)
    # AGENTS.md 报表仓库必填，无仓库不返回数据（显式全部仓库除外）
    if not filters.get('all_warehouses') and not filters.get('warehouse_id') and not filters.get('warehouse'):
        empty_summary = {'count': 0, 'quantity': 0, 'amount': 0}
        if not include_prices:
            from services.report_print_preview import visible_report_data

            columns, _ = visible_report_data(columns, [], include_prices=False)
            empty_summary.pop('amount', None)
        return columns, [], empty_summary, 0
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    base = _filtered_out_detail_query(filters)
    if filters.get('_skip_summary') and filters.get('_known_total') is not None:
        total = int(filters['_known_total'])
        summary = {'count': total, 'quantity': 0, 'amount': 0}
    else:
        summary = _detail_unit_summary(base, OutOrderItem)
        bt_rows = base.with_entities(
            OutOrder.business_type,
            Unit.name,
            func.count(OutOrderItem.id),
            func.sum(OutOrderItem.quantity),
            func.sum(OutOrderItem.amount),
        ).group_by(OutOrder.business_type, Unit.id, Unit.name).all()
        summary.update(summarize_detail_by_business_type(bt_rows))
        total = summary['count']
    query = _sql_order_by(
        base,
        _OUT_DETAIL_SORT_MAP,
        filters.get('sort_field'),
        filters.get('sort_order'),
        (OutOrder.date.desc(), OutOrder.order_no.desc(), OutOrderItem.id.desc()),
        OutOrderItem.id,
    ).options(
        joinedload(OutOrderItem.out_order).joinedload(OutOrder.department),
        joinedload(OutOrderItem.out_order).joinedload(OutOrder.operator),
        joinedload(OutOrderItem.material).joinedload(Material.unit),
    )
    if filters.get('export') == 'excel':
        items = _report_check_row_limit(query, limit, '出库明细导出').all()
    else:
        page = max(int(filters.get('page') or 1), 1)
        page_size = max(int(filters.get('page_size') or 20), 1)
        offset = (page - 1) * page_size
        items = query.offset(offset).limit(page_size).all() if offset < total else []
    rows = []
    for item in items:
        row = _out_detail_row(item)
        if row is not None:
            rows.append(row)
    if not include_prices:
        from services.report_print_preview import visible_report_data

        columns, rows = visible_report_data(columns, rows, include_prices=False)
        summary.pop('amount', None)
        summary.pop('net_amount', None)
        for bt_row in summary.get('by_business_type') or ():
            bt_row.pop('amount', None)
    return columns, rows, summary, total


def _build_out_detail_report(filters, report_type='out_detail', *, row_limit=None):
    columns, rows, summary, _ = _sql_paged_out_detail_report(
        dict(filters, export='excel'), report_type=report_type, row_limit=row_limit
    )
    return columns, rows, summary


def _build_requisition_detail_report(filters, *, row_limit=None):
    return _build_out_detail_report(filters, report_type='requisition_detail', row_limit=row_limit)


def _build_other_out_detail_report(filters, *, row_limit=None):
    return _build_out_detail_report(filters, report_type='other_out_detail', row_limit=row_limit)


def _sql_paged_requisition_detail_report(filters, *, row_limit=None):
    return _sql_paged_out_detail_report(filters, report_type='requisition_detail', row_limit=row_limit)


def _sql_paged_other_out_detail_report(filters, *, row_limit=None):
    return _sql_paged_out_detail_report(filters, report_type='other_out_detail', row_limit=row_limit)
