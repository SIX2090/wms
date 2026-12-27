"""库存经营分析和 AI 呆滞物料的共用查询。库存与出库日期按调用方选择的范围读取。"""
from datetime import date

from sqlalchemy import func
from sqlalchemy.orm import selectinload

from db import db
from models import Material, StockTransaction, Warehouse
from services.report_columns import _inventory_analysis_columns
from services.report_filters import (
    _hide_report_prices, _material_filter_clause, _safe_float, _sort_rows, _supplier_filter_clause,
)
from services.report_quantity_units import _apply_mixed_unit_summary
from services.stock_predicates import _outbound_txn_condition
from services.stock_primitives import get_all_warehouses_stock_quantities, get_warehouse_stock_quantities
from utils import (
    STOCK_COMPARE_EPSILON, inventory_alert_status_label, round_money_product, round_to_2_decimals,
)


# ============ 库存经营分析（BUG-2026-09-07-021，阶段 1 补标） ============
# AI-CI-GREEN-005-F01：本段所有阈值比较都走最低库存列，对外叫法必须与之保持一致；
# 其它阈值列各有自己的对外名称，混用会造成"报表写 A、实际比 B"（完整对照表见
# models/master_data.py 的「库存阈值命名约定」）。
#
# 口径（先定义后实现，后续写入《报表指标口径字典》）：
# - 库存状态：min_stock>0 且 stock<=0 → 缺货；min_stock>0 且 stock<=min_stock →
#   按实际数量标注等于或低于最低库存；未设最低库存（min_stock<=0）不预警；
# - 建议补货量：预警时补至最高库存（未设最高则补至最低库存），正常为 0；
# - ABC 分类：筛选后物料按库存金额（stock×当前价）降序，累计占比（不含自身）
#   <70% → A、<90% → B、其余 C；金额合计为 0 时全部归 C；
# - 呆滞：有库存（stock>0）且距最后出库（指定仓时按仓，汇总时跨仓）
#   ≥ stock_idle_days 天（系统设置，默认 90）；从未出库的
#   物料按建档日期起算（建档≠入库，保守近似）。
INVENTORY_ANALYSIS_ABC_A_RATIO = 0.70
INVENTORY_ANALYSIS_ABC_B_RATIO = 0.90
INVENTORY_ANALYSIS_IDLE_DAYS_DEFAULT = 90


def _inventory_stock_status(stock, min_stock):
    """经营分析只比最低库存，缺货单列，其余预警复用库存预警页文案。"""
    if min_stock > 0 and stock <= 0:
        return '缺货'
    if min_stock > 0 and stock <= min_stock:
        return inventory_alert_status_label('low', stock, min_stock, None)
    return '正常'


def _inventory_suggest_qty(stock, min_stock, max_stock):
    """建议补货量：预警时补至最高库存（未设最高则补至最低库存）。"""
    if min_stock <= 0 or stock > min_stock:
        return 0.0
    target = max_stock if max_stock > min_stock else min_stock
    return round_to_2_decimals(max(target - stock, 0.0))


def _abc_classes(value_by_material):
    """按库存金额降序累计占比分类：累计(不含自身)<70% → A，<90% → B，其余 C。

    仅对正金额物料计入总资金占用与累计占比，非正金额（0 或负库存）直接归 C，
    避免负库存拉低总金额分母导致其余物料 ABC 分类失真；同金额按物料 id 升序保证确定性。
    """
    positive_items = [(mid, value) for mid, value in value_by_material.items() if value > 0]
    total = sum(value for _mid, value in positive_items)
    if total <= 0:
        return {mid: 'C' for mid in value_by_material}
    result = {mid: 'C' for mid, value in value_by_material.items() if value <= 0}
    cum = 0.0
    for mid, value in sorted(positive_items, key=lambda kv: (-kv[1], kv[0])):
        ratio = cum / total
        result[mid] = ('A' if ratio < INVENTORY_ANALYSIS_ABC_A_RATIO
                       else ('B' if ratio < INVENTORY_ANALYSIS_ABC_B_RATIO else 'C'))
        cum += value
    return result


def _last_outbound_dates(material_ids, warehouse=None):
    """per 物料最后出库日期 {material_id: date}（分片分组聚合，支持按仓库限定并避免 SQLite 参数上限，PC-P1-07）。"""
    ids = list(dict.fromkeys(material_ids or ()))
    if not ids:
        return {}
    wh_cond = None
    if warehouse is not None:
        aliases = [v for v in ((warehouse.name or '').strip(), (warehouse.code or '').strip()) if v]
        wh_parts = [StockTransaction.warehouse_id == warehouse.id]
        if aliases:
            wh_parts.append(db.and_(
                StockTransaction.warehouse_id.is_(None),
                StockTransaction.location.in_(aliases),
            ))
        wh_cond = db.or_(*wh_parts)
    result = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        q = (db.session.query(
                StockTransaction.material_id,
                func.max(StockTransaction.created_at))
             .filter(
                 StockTransaction.material_id.in_(chunk),
                 StockTransaction.created_at.isnot(None),
                 _outbound_txn_condition(),
             ))
        if wh_cond is not None:
            q = q.filter(wh_cond)
        for mid, dt in q.group_by(StockTransaction.material_id).all():
            if dt is not None:
                d = dt.date()
                prev = result.get(mid)
                if prev is None or d > prev:
                    result[mid] = d
    return result


def _inventory_analysis_page(filters, *, get_system_setting_int, idle_only=False,
                             idle_threshold=None, material_ids=None, aggregate=False):
    """库存经营分析 builder：物料维度宽表（库存状态 + ABC + 呆滞）。

    行集 = 筛选后物料，行数可控（与库存报表 BUG-2026-09-07-015 同判定，
    不适合 SQL 下沉），Python 全量构建后按 page/page_size 切片——协议与
    SQL_PAGED_REPORT_BUILDERS 兼容（BUG-2026-09-07-020 分批导出/打印按批
    循环调用）。每次调用独立重算预计算层（库存映射/ABC/最后出库），
    不在 g 缓存库存映射（盘点等路由先写流水再读，缓存会返回脏数据）。
    """
    include_prices = filters.get('include_prices', True)
    columns = _inventory_analysis_columns()
    if not aggregate and not filters.get('warehouse_id') and not filters.get('warehouse'):
        summary = {'count': 0, 'quantity': 0.0}
        if include_prices:
            summary['amount'] = 0.0
        columns, rows = _hide_report_prices(columns, [], include_prices)
        return columns, rows, summary, 0
    warehouse = None
    if filters.get('warehouse_id'):
        warehouse = Warehouse.query.get(filters['warehouse_id'])
    warehouse_stock_map = (get_all_warehouses_stock_quantities() if aggregate else
                           get_warehouse_stock_quantities(warehouse) if warehouse else {})

    query = Material.query.options(
        selectinload(Material.category),
        selectinload(Material.unit),
        selectinload(Material.supplier),
    )
    if material_ids is not None:
        query = query.filter(Material.id.in_(material_ids))
    if filters.get('supplier_id'):
        query = query.filter(Material.supplier_id == filters['supplier_id'])
    supplier_clause = _supplier_filter_clause(filters.get('supplier'))
    if supplier_clause is not None:
        query = query.join(Material.supplier).filter(supplier_clause)
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        query = query.filter(material_clause)

    materials = query.order_by(Material.code.asc(), Material.id.asc()).all()

    stock_by_material = {}
    value_by_material = {}
    quantities = {}
    kept = []
    for material in materials:
        stock = _safe_float(warehouse_stock_map.get(material.id) or 0)
        # BUG-2026-08-18-00X：hide_zero 过滤零库存行（与库存报表口径一致）
        if filters.get('hide_zero') and abs(stock) < STOCK_COMPARE_EPSILON:
            continue
        kept.append(material)
        stock_by_material[material.id] = stock
        value_by_material[material.id] = stock * _safe_float(material.price)
        unit = (material.unit.name if material.unit else None) or '未设单位'
        quantities[unit] = quantities.get(unit, 0.0) + stock

    total = len(kept)
    abc_map = _abc_classes(value_by_material)
    today_value = date.today()
    if idle_threshold is None:
        idle_threshold = get_system_setting_int('stock_idle_days', INVENTORY_ANALYSIS_IDLE_DAYS_DEFAULT)
    last_out_map = _last_outbound_dates(stock_by_material.keys(), warehouse=warehouse)

    def _to_row(material):
        stock = stock_by_material[material.id]
        value = value_by_material[material.id]
        if idle_only and include_prices:
            # AI 呆滞明细沿用逐行金额四舍五入，正式报表与 ABC 分级仍按原值计算。
            qty, price = stock, _safe_float(material.price)
            value = round_money_product(qty, price)
        min_stock = _safe_float(material.min_stock)
        max_stock = _safe_float(material.max_stock)
        last_out = last_out_map.get(material.id)
        if last_out is not None:
            idle_days = (today_value - last_out).days
        elif getattr(material, 'created_at', None):
            idle_days = (today_value - material.created_at.date()).days
        else:
            idle_days = 0
        return {
            'code': material.code or '',
            'name': material.name or '',
            'spec': material.spec or '',
            'category': material.category.name if material.category else '',
            'unit': material.unit.name if material.unit else '',
            'supplier': material.supplier.name if material.supplier else '',
            'stock': stock,
            'price': _safe_float(material.price),
            'stock_value': value,
            'min_stock': min_stock,
            'stock_status': _inventory_stock_status(stock, min_stock),
            'suggest_qty': _inventory_suggest_qty(stock, min_stock, max_stock),
            'abc_class': abc_map.get(material.id, 'C'),
            'last_out_date': last_out.isoformat() if last_out else '',
            'idle_days': idle_days,
            'idle_flag': '呆滞' if (stock > 0 and idle_days >= idle_threshold) else '',
        }

    # AI_FIX_TASK: WMS-AI-THINK-001-FIX-REPORTS。全量筛选后再由调用方限制预览。
    if idle_only:
        rows = [row for row in map(_to_row, kept) if row['idle_flag']]
        columns, rows = _hide_report_prices(columns, rows, include_prices)
        return columns, rows, {'count': len(rows)}, len(rows)

    page = max(int(filters.get('page') or 1), 1)
    page_size = max(int(filters.get('page_size') or 20), 1)
    start = (page - 1) * page_size
    sort_field = (filters.get('sort_field') or '').strip()
    if sort_field:
        # 表头排序：行集物料级可控，全量行排序后切片（与其他报表排序回退一致）
        all_rows = [_to_row(m) for m in kept]
        all_rows = _sort_rows(all_rows, sort_field, filters.get('sort_order'))
        rows = all_rows[start:start + page_size]
    else:
        rows = [_to_row(m) for m in kept[start:start + page_size]]
    summary = _apply_mixed_unit_summary({
        'count': total,
        'quantity': next(iter(quantities.values()), 0.0) if len(quantities) <= 1 else None,
        'unit_totals': [{'unit': unit, 'quantity': qty} for unit, qty in sorted(quantities.items())],
    }, quantities)
    if include_prices:
        summary['amount'] = _safe_float(sum(value_by_material.values()))
    columns, rows = _hide_report_prices(columns, rows, include_prices)
    return columns, rows, summary, total


def _bind_analysis_builder(_sql_paged_inventory_analysis_report):
    def _build_inventory_analysis_report(filters):
        """REPORT_BUILDERS 门禁包装（3 元组协议）：分页/导出/打印实际均走
        _sql_paged_inventory_analysis_report（SQL_PAGED 分支优先），本函数
        仅保证 payload 门禁与协议表登记完整，不做内存全量路径。"""
        columns, rows, summary, _total = \
            _sql_paged_inventory_analysis_report(filters)
        return columns, rows, summary

    return _build_inventory_analysis_report
