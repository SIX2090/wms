"""盘点报表的单据与独立扫码行、关联调整查询和显示状态。"""
from sqlalchemy.orm import joinedload

from db import db
from models import (
    AdjustmentOrder, InventoryCheck, InventoryCheckItem, InventoryCheckScan,
    InventoryCheckScanItem, Material, Unit, User,
)
from services.ledger_references import _report_detail_url
from services.report_filters import _document_warehouse_scope, _material_filter_clause, _safe_float
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals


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
