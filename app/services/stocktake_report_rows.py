"""盘点报表的单据与独立扫码行、关联调整查询、显示状态及 SQL 分页报表构建。"""
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from db import db
from models import (
    AdjustmentOrder, InventoryCheck, InventoryCheckItem, InventoryCheckScan,
    InventoryCheckScanItem, Material, Unit, User,
)
from services.ledger_references import _report_detail_url
from services.report_columns import _check_columns
from services.report_filters import (
    _document_warehouse_scope, _hide_report_prices, _material_filter_clause,
    _paginate_rows, _safe_float, _sort_rows,
)
from services.report_paging import _report_check_row_limit, _sql_order_by
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals

REPORT_ROW_LIMIT = 50000

_CHECK_SORT_MAP = {
    'date': InventoryCheck.date,
    'check_no': InventoryCheck.check_no,
    'material_code': Material.code,
    'material_name': Material.name,
    'spec': Material.spec,
    'unit': Unit.name,
    'system_stock': InventoryCheckItem.system_stock,
    'actual_stock': InventoryCheckItem.actual_stock,
    'difference': InventoryCheckItem.difference,
    'status': InventoryCheck.status,
    'operator': User.username,
    'reason': InventoryCheckItem.reason,
}


def _adjustment_status_label(adj, difference):
    if adj is not None:
        if adj.status == 'completed':
            return '已过账'
        if adj.status == 'pending':
            return '草稿待过账'
        if adj.status == 'cancelled':
            return '已撤回'
        return adj.status or ''
    if difference is not None and abs(_safe_float(difference)) > STOCK_COMPARE_EPSILON:
        return '未生成调整'
    return '无需调整'


def _check_adjustment_lookup(pc_ids, scan_ids):
    """批量加载盘点单与独立扫码单关联的最新有效调整单，避免 N+1。"""
    clauses = []
    if pc_ids:
        clauses.append(db.and_(AdjustmentOrder.source_type == 'check', AdjustmentOrder.source_id.in_(pc_ids)))
    if scan_ids:
        clauses.append(db.and_(AdjustmentOrder.source_type == 'check_scan', AdjustmentOrder.source_id.in_(scan_ids)))
    if not clauses:
        return {}
    orders = (
        AdjustmentOrder.query
        .filter(db.or_(*clauses))
        .order_by(AdjustmentOrder.id.desc())
        .all()
    )
    mapping = {}
    for adj in orders:
        key = (adj.source_type, adj.source_id)
        prev = mapping.get(key)
        # 若同源存在已撤回单与有效单，优先保留未撤回的最新调整单
        if prev is None or (prev.status == 'cancelled' and adj.status != 'cancelled'):
            mapping[key] = adj
    return mapping


def _check_row(item, book, difference, adj=None):
    """盘点明细行映射（_collect_check_rows 与 SQL 分页 builder 共用，防两份映射漂移）。"""
    check_order = item.inventory_check
    material = item.material
    if material is None:
        return None
    diff_amt = None
    if difference is not None:
        diff_amt = round(_safe_float(difference) * _safe_float(getattr(material, 'price', 0)), 2)
    return {
        'date': check_order.date.isoformat() if check_order.date else '',
        'source_type': 'check',
        'source_label': '电脑盘点',
        'check_no': check_order.check_no or '',
        'order_url': _report_detail_url('check_detail', check_order.id),
        'material_code': material.code or '',
        'material_name': material.name or '',
        'spec': material.spec or '',
        'unit': material.unit.name if material.unit else '',
        'area': item.area or '',
        'system_stock': book,
        'actual_stock': _safe_float(item.actual_stock) if item.has_actual_count else None,
        'difference': difference,
        'diff_amount': diff_amt,
        'adjustment_no': adj.adjustment_no if adj is not None else '',
        'adjustment_url': _report_detail_url('adjustment_detail', adj.id) if adj is not None else '',
        'adjustment_status': _adjustment_status_label(adj, difference),
        'status': check_order.status or '',
        'operator': check_order.operator.username if check_order.operator else '',
        'reason': item.reason or '',
    }


def _filtered_check_query(filters):
    """盘点明细带全部筛选条件（不含排序/分页）的 query（BUG-2026-09-07-011）。"""
    query = InventoryCheckItem.query.join(InventoryCheck).join(Material, InventoryCheckItem.material_id == Material.id)\
        .outerjoin(User, InventoryCheck.operator_id == User.id)\
        .outerjoin(Unit, Material.unit_id == Unit.id)
    # BUG-2026-08-02-014：盘点报表按仓库过滤；名称/编号任一匹配（与入库明细同口径）
    # R6 收口（2026-09-25）：改走唯一判据 document_warehouse_filter，
    # 消除报表链路三种互斥仓库判据并存（见 services/warehouse_scope.py）。
    warehouse_clause = _document_warehouse_scope(InventoryCheck, filters)
    if warehouse_clause is not None:
        query = query.filter(warehouse_clause)
    if filters['start_date']:
        query = query.filter(InventoryCheck.date >= filters['start_date'])
    if filters['end_date']:
        query = query.filter(InventoryCheck.date <= filters['end_date'])
    if filters['status']:
        query = query.filter(InventoryCheck.status == filters['status'])
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        query = query.filter(material_clause)
    return query


def _independent_check_scan_rows(filters):
    """查询未挂钩电脑盘点批次的独立手机扫码盘点行（排除 void 作废单），附关联调整单。"""
    query = (
        InventoryCheckScanItem.query
        .join(InventoryCheckScan, InventoryCheckScanItem.check_scan_id == InventoryCheckScan.id)
        .join(Material, InventoryCheckScanItem.material_id == Material.id)
        .outerjoin(User, InventoryCheckScan.operator_id == User.id)
        .outerjoin(Unit, Material.unit_id == Unit.id)
        .filter(InventoryCheckScan.check_id.is_(None), InventoryCheckScan.status != 'void')
    )
    wh_clause = _document_warehouse_scope(InventoryCheckScan, filters)
    if wh_clause is not None:
        query = query.filter(wh_clause)
    if filters.get('start_date'):
        query = query.filter(InventoryCheckScan.date >= filters['start_date'])
    if filters.get('end_date'):
        query = query.filter(InventoryCheckScan.date <= filters['end_date'])
    if filters.get('status'):
        query = query.filter(InventoryCheckScan.status == filters['status'])
    mat_clause = _material_filter_clause(filters.get('material_code'))
    if mat_clause is not None:
        query = query.filter(mat_clause)
    items = query.options(
        joinedload(InventoryCheckScanItem.check_scan).joinedload(InventoryCheckScan.operator),
        joinedload(InventoryCheckScanItem.material).joinedload(Material.unit),
    ).order_by(InventoryCheckScan.date.desc(), InventoryCheckScan.check_no.desc(), InventoryCheckScanItem.id.desc()).all()
    if not items:
        return []
    scan_ids = sorted({it.check_scan_id for it in items if it.check_scan_id})
    adj_map = _check_adjustment_lookup([], scan_ids)
    rows = []
    for item in items:
        scan = item.check_scan
        mat = item.material
        if scan is None or mat is None:
            continue
        adj = adj_map.get(('check_scan', scan.id))
        book = round_to_2_decimals(_safe_float(item.system_stock))
        actual = round_to_2_decimals(_safe_float(item.actual_stock))
        diff = round_to_2_decimals(_safe_float(item.difference))
        rows.append({
            'date': scan.date.isoformat() if scan.date else '',
            'source_type': 'check_scan',
            'source_label': '手机扫码盘点',
            'check_no': scan.check_no or '',
            'order_url': '',
            'material_code': mat.code or '',
            'material_name': mat.name or '',
            'spec': mat.spec or '',
            'unit': mat.unit.name if mat.unit else '',
            'area': item.area or '',
            'system_stock': book,
            'actual_stock': actual,
            'difference': diff,
            'diff_amount': round(diff * _safe_float(getattr(mat, 'price', 0)), 2),
            'adjustment_no': adj.adjustment_no if adj is not None else '',
            'adjustment_url': _report_detail_url('adjustment_detail', adj.id) if adj is not None else '',
            'adjustment_status': _adjustment_status_label(adj, diff),
            'status': scan.status or '',
            'operator': scan.operator.username if scan.operator else '',
            'reason': scan.remark or '手机独立扫码盘点',
        })
    return rows


def _sql_paged_check_report(filters, *, row_limit=None):
    """盘点明细 SQL 分页 builder（BUG-2026-09-07-011 / 子批 3 闭环增强）：返回 (columns, rows, summary, total)。"""
    from services.operations_reports import summarize_stocktake_rows
    from services.report_quantity_units import format_quantities
    from services.stocktake import stocktake_report_totals

    include_prices = bool(filters.get('include_prices', True))
    columns = _check_columns()
    # AGENTS.md 报表仓库必填，无仓库不返回数据
    if not filters.get('warehouse_id') and not filters.get('warehouse'):
        cols_out, _ = _hide_report_prices(columns, [], include_prices)
        return cols_out, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0

    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    scan_rows = _independent_check_scan_rows(filters)
    base = _filtered_check_query(filters)
    pc_total = base.count()
    total = pc_total + len(scan_rows)
    if total == 0:
        cols_out, _ = _hide_report_prices(columns, [], include_prices)
        return cols_out, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0

    if not scan_rows:
        per_material = stocktake_report_totals(base).subquery()
        groups = (
            db.session.query(
                Unit.name,
                func.sum(per_material.c.actual),
                func.sum(func.abs(per_material.c.net)),
                func.count(per_material.c.first_id) - func.count(per_material.c.net),
            )
            .select_from(per_material)
            .join(Material, Material.id == per_material.c.material_id)
            .outerjoin(Unit, Unit.id == Material.unit_id)
            .group_by(Unit.name)
            .all()
        )
        counted = {unit or '未设单位': _safe_float(actual) for unit, actual, _, _ in groups}
        variances = {unit or '未设单位': _safe_float(net) for unit, _, net, _ in groups if net is not None}
        pending = sum(row[3] for row in groups)
        summary = {
            'count': total,
            'quantity': next(iter(counted.values()), 0) if len(counted) <= 1 else None,
            'amount': next(iter(variances.values()), None if pending else 0) if len(variances) <= 1 else None,
        }
        if counted:
            summary['quantity_text'] = format_quantities(counted)
        if variances:
            summary['amount_text'] = format_quantities(variances)
        if pending:
            summary['uncounted_groups'] = pending
        base_q = base.outerjoin(per_material, InventoryCheckItem.id == per_material.c.first_id).add_columns(
            per_material.c.book, per_material.c.net
        )

        # 全集轻量化摘要（零 N+1）算盈亏闭环与参考金额（仅经报表过滤器或含独立扫码时注入，兼容历史单函数精简断言）
        all_pc_meta = base_q.with_entities(
            InventoryCheckItem.inventory_check_id,
            per_material.c.net,
            Material.price,
            Unit.name,
        ).all()
        all_pc_ids = sorted({row[0] for row in all_pc_meta if row[0]})
        all_adj_map = _check_adjustment_lookup(all_pc_ids, [])
        if filters.get('include_stocktake_closure'):
            summary_rows = [
                {
                    'source_type': 'check',
                    'unit': u_name or '',
                    'difference': d_val,
                    'diff_amount': round(_safe_float(d_val) * _safe_float(m_price), 2) if d_val is not None else None,
                    'adjustment_status': _adjustment_status_label(all_adj_map.get(('check', cid)), d_val),
                }
                for cid, d_val, m_price, u_name in all_pc_meta
            ]
            summary.update(summarize_stocktake_rows(summary_rows, include_prices))

        sort_map = dict(
            _CHECK_SORT_MAP,
            area=InventoryCheckItem.area,
            system_stock=per_material.c.book,
            difference=per_material.c.net,
        )
        query = _sql_order_by(
            base_q,
            sort_map,
            filters.get('sort_field'),
            filters.get('sort_order'),
            (InventoryCheck.date.desc(), InventoryCheck.check_no.desc(), InventoryCheckItem.id.desc()),
            InventoryCheckItem.id,
        ).options(
            joinedload(InventoryCheckItem.inventory_check).joinedload(InventoryCheck.operator),
            joinedload(InventoryCheckItem.material).joinedload(Material.unit),
        )
        if filters.get('export') == 'excel':
            items = _report_check_row_limit(query, limit, '盘点明细导出').all()
        else:
            page = max(int(filters.get('page') or 1), 1)
            page_size = max(int(filters.get('page_size') or 20), 1)
            items = query.offset((page - 1) * page_size).limit(page_size).all()
        page_pc_ids = sorted({it.inventory_check_id for it, _, _ in items if it.inventory_check_id})
        page_adj_map = all_adj_map if page_pc_ids == all_pc_ids else _check_adjustment_lookup(page_pc_ids, [])
        rows = []
        for item, book, difference in items:
            row = _check_row(item, book, difference, adj=page_adj_map.get(('check', item.inventory_check_id)))
            if row is not None:
                rows.append(row)
        cols_out, rows = _hide_report_prices(columns, rows, include_prices)
        return cols_out, rows, summary, total

    # 存在独立手机扫码盘点单时：统一归并电脑盘点与独立扫码盘点，完整汇总并一致排序分页
    per_material = stocktake_report_totals(base).subquery()
    pc_items = (
        base.outerjoin(per_material, InventoryCheckItem.id == per_material.c.first_id)
        .add_columns(per_material.c.book, per_material.c.net)
        .options(
            joinedload(InventoryCheckItem.inventory_check).joinedload(InventoryCheck.operator),
            joinedload(InventoryCheckItem.material).joinedload(Material.unit),
        )
        .all()
    )
    pc_ids = sorted({it.inventory_check_id for it, _, _ in pc_items if it.inventory_check_id})
    pc_adj_map = _check_adjustment_lookup(pc_ids, [])
    all_rows = []
    for item, book, difference in pc_items:
        row = _check_row(item, book, difference, adj=pc_adj_map.get(('check', item.inventory_check_id)))
        if row is not None:
            all_rows.append(row)
    all_rows.extend(scan_rows)

    counted = {}
    variances = {}
    pending = 0
    for r in all_rows:
        u_key = (r.get('unit') or '').strip() or '未设单位'
        if r.get('actual_stock') is not None:
            counted[u_key] = counted.get(u_key, 0.0) + _safe_float(r['actual_stock'])
        if r.get('difference') is not None:
            variances[u_key] = variances.get(u_key, 0.0) + abs(_safe_float(r['difference']))
        elif r.get('source_type') == 'check' and r.get('system_stock') is not None:
            pending += 1
    summary = {
        'count': len(all_rows),
        'quantity': next(iter(counted.values()), 0) if len(counted) <= 1 else None,
        'amount': next(iter(variances.values()), None if pending else 0) if len(variances) <= 1 else None,
    }
    if counted:
        summary['quantity_text'] = format_quantities(counted)
    if variances:
        summary['amount_text'] = format_quantities(variances)
    if pending:
        summary['uncounted_groups'] = pending
    summary.update(summarize_stocktake_rows(all_rows, include_prices))

    sort_field = (filters.get('sort_field') or '').strip()
    if sort_field:
        all_rows = _sort_rows(all_rows, sort_field, filters.get('sort_order'))
    else:
        all_rows.sort(key=lambda r: (r['date'], r['check_no']), reverse=True)
    if filters.get('export') == 'excel':
        paged = all_rows[:limit]
    else:
        page = max(int(filters.get('page') or 1), 1)
        page_size = max(int(filters.get('page_size') or 20), 1)
        paged = _paginate_rows(all_rows, page, page_size)
    cols_out, paged = _hide_report_prices(columns, paged, include_prices)
    return cols_out, paged, summary, len(all_rows)


def _collect_check_rows(filters, *, row_limit=None):
    return _sql_paged_check_report(dict(filters, export='excel', sort_field=''), row_limit=row_limit)[1]


def _build_check_report(filters, *, row_limit=None):
    columns, rows, summary, _ = _sql_paged_check_report(dict(filters, export='excel'), row_limit=row_limit)
    return columns, rows, summary
