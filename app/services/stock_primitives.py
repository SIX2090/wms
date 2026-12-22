# -*- coding: utf-8 -*-
"""库存读写原语、仓库解析与仓库级库存聚合底座（零 app / 零 routes 依赖）。

本模块收口原分散在 app/app.py 的三账底层原语与分仓库存查询函数，供
app/services/warehouse_stock_service.py、app/services/warehouse_material_scope.py
及各业务路由统一复用，消除服务层对 app.py 的反向导入。

架构与业务约束（详见 INVENTORY_TRUTH.md 与 AGENTS.md R2）：
  - 本模块严禁导入 app 或 routes，仅依赖 db、models、core.settings、
    services.warehouse_identity、utils 与 SQLAlchemy/标准库；
  - 所有写入原语均在调用方事务内执行原子 SQL / add / flush / SAVEPOINT，
    不擅自调用 db.session.commit() 或外层 rollback()；
  - 新业务代码仍应经 services/warehouse_stock_service.py 的三账入口
    （apply_stock_delta / apply_transfer_pair / apply_opening_balance）写账，
    不得绕过入口手工双写。
"""
from __future__ import annotations

from datetime import datetime

from flask import current_app, g, has_request_context
from flask_login import current_user
from sqlalchemy import case, func, select, update as sa_update

from core.settings import (
    allow_negative_location_stock,
    allow_negative_stock,
    get_system_setting_bool,
    inventory_alert_enabled,
    location_management_enabled,
)
from db import db
from models import (
    AdjustmentOrder,
    AfterSaleOutOrder,
    InOrder,
    InventoryCheck,
    LocationInventory,
    Material,
    OpeningStock,
    OutOrder,
    ProductionRequisition,
    SalesOrder,
    SalesOrderItem,
    StockTransaction,
    SubcontractIssue,
    SubcontractOrder,
    SubcontractReceive,
    TransferOrder,
    Warehouse,
)
from services.warehouse_identity import (
    WarehouseIdentityError,
    bin_warehouse_condition,
    legacy_warehouse_location_owners,
    resolve_warehouse_text,
    warehouse_aliases,
    warehouse_id_or_legacy_text,
)
from utils import (
    STOCK_COMPARE_EPSILON,
    is_stock_sufficient,
    normalize_stock_quantity,
)


class ReportFilterError(ValueError):
    """可直接显示给操作员的报表查询条件错误。"""


def get_active_warehouses():
    """Return selectable warehouses from warehouse master data."""
    return Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc(), Warehouse.id.asc()).all()


def _alert_status_for(stock, min_stock, reorder_point):
    """纯数值版两级预警判定，返回 low / danger / normal / disabled。"""
    if not inventory_alert_enabled():
        return 'disabled'
    stock = stock or 0
    min_stock = min_stock or 0
    safety_stock = max(reorder_point or 0, min_stock)
    if min_stock <= 0 and safety_stock <= 0:
        return 'disabled'
    if stock <= min_stock:
        return 'low'
    if stock <= safety_stock:
        return 'danger'
    return 'normal'


def resolve_request_warehouse(params, *, allow_default=True, include_inactive=False):
    """解析请求中的仓库参数，返回 (warehouse, error)。"""
    def _text(value):
        return str(value).strip() if value is not None else ''

    warehouse = None
    raw_id = _text(params.get('warehouse_id'))
    raw_code = _text(params.get('warehouse_code'))
    raw_name = _text(params.get('warehouse'))

    if raw_id:
        try:
            warehouse_id = int(raw_id)
            if not 0 < warehouse_id <= 2**63 - 1 or (not allow_default and not raw_id.isdecimal()):
                return None, '仓库参数无效，请重新选择仓库'
            warehouse = db.session.get(Warehouse, warehouse_id)
        except (TypeError, ValueError):
            warehouse = None
        if not warehouse:
            return None, f'仓库不存在（ID: {raw_id}）'
    elif raw_code:
        warehouse = Warehouse.query.filter_by(code=raw_code).first()
        if not warehouse:
            return None, f'仓库不存在（编码: {raw_code}）'
    elif raw_name:
        try:
            warehouse = resolve_warehouse_text(raw_name, strict=True)
        except WarehouseIdentityError as exc:
            return None, str(exc)
        if not warehouse:
            return None, f'仓库不存在：{raw_name}'

    if warehouse:
        if not include_inactive and (warehouse.status or 'active') != 'active':
            return None, f'仓库 [{warehouse.name}] 已停用'
        return warehouse, None
    if not allow_default:
        return None, '请选择仓库'
    default_wh = (
        Warehouse.query.filter_by(status='active', is_default=True).first()
        if get_system_setting_bool('prefer_default_warehouse', True)
        else None
    )
    if default_wh:
        return default_wh, None
    return None, '请选择仓库'


def _stock_location_from_warehouse(warehouse):
    """把仓库表示解析为流水 location 字符串（关库位管理模式下按仓库聚合）。

    BUG-2026-08-16-006：get_warehouse_stock_quantities 关库位管理分支按
    StockTransaction.location IN (仓库名/编码) 聚合，而 add_stock /
    deduct_stock_atomic 写流水时不填 location（NULL 不入列），导致多仓库
    +关库位管理时仓库级库存恒为 0。调用方传入 warehouse 后，这里把
    仓库名/编码提取出来作为流水 location 写入。
    """
    if warehouse is None:
        return None
    if isinstance(warehouse, Warehouse):
        return (warehouse.name or '').strip() or (warehouse.code or '').strip() or None
    txt = str(warehouse).strip()
    return txt or None


def resolve_inventory_warehouse_id(warehouse):
    """把多种仓库表示解析为 LocationInventory.warehouse_id 用的整数 ID。

    INV-AUDIT-002 / INV-AUDIT-001 修复：库存写入口必须把 warehouse_id
    写入 location_inventory，避免不同仓库的同名库位被旧 (material_id,
    location) 唯一约束合并。

    接受：
      - None / 空字符串：返回 None（历史兼容模式，仅匹配 warehouse_id IS NULL 的行）
      - Warehouse 实例：返回 warehouse.id
      - int：直接返回（不查表，由调用方保证有效）
      - str（仓库名或编码）：按 name / code 查 Warehouse，找不到返回 None
    """
    if warehouse is None:
        return None
    if isinstance(warehouse, Warehouse):
        return warehouse.id
    if isinstance(warehouse, int):
        return warehouse
    if isinstance(warehouse, str):
        text = warehouse.strip()
        if not text:
            return None
        wh = resolve_warehouse_text(text, strict=True)
        return wh.id if wh else None
    # 未知类型：尝试取 .id 属性，否则放弃
    return getattr(warehouse, 'id', None)


def _warehouse_location_filter_values(warehouse_id, warehouse_name, warehouse_code):
    """已选仓库下，仅用有唯一归属的旧名称、编码和库位匹配无外键流水。"""
    try:
        wid = int(warehouse_id)
    except (TypeError, ValueError):
        wid = None
    if wid:
        owners = legacy_warehouse_location_owners().subquery()
        values = db.session.execute(select(owners.c.value).where(owners.c.warehouse_id == wid)).scalars()
        return list(values)
    return list(dict.fromkeys(value.strip() for value in (warehouse_name, warehouse_code) if value and value.strip()))


def _ledger_source_warehouse_getters():
    """reference_type -> (model, getter(doc, txn)->仓库名)。

    BUG-2026-08-27-003：多仓库下历史空 location 流水无法按仓库过滤，其真实仓库可从
    来源单据（入库单/出库单/期初/调拨等）的 warehouse 字段推断。
    """
    def _wh(doc, txn):
        return (getattr(doc, 'warehouse', '') or '').strip()

    def _opening_wh(doc, txn):
        w = getattr(doc, 'warehouse', None)
        return ((w.name if w else '') or '').strip()

    def _transfer_wh(doc, txn):
        # 调拨出（数量为负）归 from_warehouse，调拨入（数量为正）归 to_warehouse
        quantity = txn.quantity or 0
        remark = (getattr(txn, 'remark', '') or '').strip()
        if remark.startswith('反提交调拨') or remark == '历史原数量反提交调拨':
            quantity = -quantity
        elif not ((quantity < 0 and remark.startswith('调拨到')) or (quantity > 0 and remark.startswith('来自'))):
            return ''
        return ((doc.from_warehouse or '') if quantity < 0 else (doc.to_warehouse or '')).strip()

    return {
        'in_order': (InOrder, _wh),
        'out_order': (OutOrder, _wh),
        'after_sale_out_order': (AfterSaleOutOrder, _wh),
        'requisition': (ProductionRequisition, _wh),
        'sales': (SalesOrder, _wh),
        'adjustment': (AdjustmentOrder, _wh),
        'check': (InventoryCheck, _wh),
        'subcontract': (SubcontractOrder, _wh),
        'subcontract_issue': (SubcontractIssue, _wh),
        'subcontract_receive': (SubcontractReceive, _wh),
        'opening_stock': (OpeningStock, _opening_wh),
        'transfer': (TransferOrder, _transfer_wh),
    }


def _ledger_source_warehouse_map(transactions, *, verify_transfer_scope=None, end_date=None, include_located=False):
    """按来源单据解析旧流水仓库名，默认只查空位置，返回 {txn_id: 仓库名}（BUG-2026-08-27-003）。"""
    result = {}
    by_type = {}
    for t in transactions:
        if getattr(t, 'warehouse_id', None) is not None or (not include_located and (t.location or '').strip()):
            continue
        if (t.reference_type == 'opening_stock' and t.reference_id == t.material_id
                and getattr(t, 'remark', None) == '新增物料初始库存'):
            continue
        if not t.reference_type or not t.reference_id:
            if (verify_transfer_scope is not None and not (t.location or '').strip() and t.reference_type == 'transfer'
                    and (not end_date or (t.created_at or datetime.min).date() <= end_date)):
                raise ReportFilterError(f'调拨流水 {t.id} 缺少来源单据，仓库归属待核')
            continue
        by_type.setdefault(t.reference_type, []).append(t)
    if not by_type:
        return result
    getters = _ledger_source_warehouse_getters()
    for ref_type, txns in by_type.items():
        entry = getters.get(ref_type)
        if not entry:
            continue
        model, getter = entry
        ids = list({t.reference_id for t in txns})
        docs = model.query.filter(model.id.in_(ids)).all()
        doc_map = {d.id: d for d in docs}
        # 对无方向备注的旧单，只有已完成且仅有一对等量反向流水才能确定原调拨方向。
        simple_transfers = set()
        if ref_type == 'transfer':
            unmarked = {t.reference_id for t in txns if not (getattr(t, 'remark', '') or '').strip()
                        and t.reference_id in doc_map and doc_map[t.reference_id].status == 'completed'}
            if unmarked:
                transaction = StockTransaction
                pairs = db.session.query(transaction.reference_id, transaction.material_id).filter(
                    transaction.reference_type == 'transfer', transaction.reference_id.in_(unmarked)
                ).group_by(transaction.reference_id, transaction.material_id).having(
                    func.count(transaction.id) == 2, func.min(transaction.quantity) < 0,
                    func.min(transaction.quantity) == -func.max(transaction.quantity)).all()
                simple_transfers.update(tuple(pair) for pair in pairs)
        for t in txns:
            doc = doc_map.get(t.reference_id)
            if doc is None:
                if (verify_transfer_scope is not None and not (t.location or '').strip() and ref_type == 'transfer'
                        and (not end_date or (t.created_at or datetime.min).date() <= end_date)):
                    raise ReportFilterError(f'调拨流水 {t.id} 的来源单据不存在，仓库归属待核')
                continue
            if ref_type == 'opening_stock' and getattr(doc, 'material_id', None) != t.material_id:
                continue
            wh = getter(doc, t)
            if ref_type == 'transfer' and not wh:
                if (t.reference_id, t.material_id) in simple_transfers and not (t.remark or '').strip():
                    wh = doc.from_warehouse if t.quantity < 0 else doc.to_warehouse
                elif (verify_transfer_scope is not None and not (t.location or '').strip()
                      and verify_transfer_scope.intersection((doc.from_warehouse, doc.to_warehouse))
                      and (not end_date or (doc.date or (t.created_at or datetime.min).date()) <= end_date)):
                    raise ReportFilterError(f'调拨单 {doc.transfer_no} 的历史流水归属待核，无法计算该仓结存')
            if wh:
                result[t.id] = wh
    return result


def _filter_txn_list_by_warehouse_scope(transactions, loc_names, warehouse_id=None, *, verify_transfer_scope=None, end_date=None):
    """按仓库口径过滤流水列表（台账/月报/库存汇总共用）。

    判定优先级（C-2026-08-27 治本）：
    1. warehouse_id 精确命中所选仓库 → 直接保留（含空 location 的新数据/已回填行）；
    2. 旧位置与来源单据须相容，有冲突时不计入该仓；
    3. 空 location 且 warehouse_id IS NULL → 仅当来源单据仓库属所选仓库时保留
       （BUG-2026-08-27-003/004，历史遗留无法回填的行）。
    loc_names 为空且 warehouse_id 为 None 表示不过滤（单仓库或未选仓库）。
    """
    if not loc_names and warehouse_id is None:
        return transactions
    sources = _ledger_source_warehouse_map(transactions, verify_transfer_scope=verify_transfer_scope,
                                           end_date=end_date, include_located=True)
    aliases = set(loc_names)
    if sources and warehouse_id is not None:
        warehouse = db.session.get(Warehouse, warehouse_id)
        aliases = set(warehouse_aliases(warehouse)) if warehouse else set()
    return [
        t for t in transactions
        if (warehouse_id is not None and t.warehouse_id == warehouse_id)
        or (t.warehouse_id is None and
            (sources[t.id] in aliases if t.id in sources else bool((t.location or '').strip())))
    ]


def _material_stock_unattributed(material_id):
    """物料库存是否全部为无法归属到具体仓库的历史遗留数据。

    用于反提交/完成单明细删除的库存校验兜底（BUG-2026-08-18-002）：
    - 关库位管理：StockTransaction.location 全为空（NULL/''），流水无法按仓库聚合；
    - 开库位管理：LocationInventory.warehouse_id 全为 NULL，无法按仓库聚合。

    此时 get_warehouse_stock_quantities 对该物料仓库级查不到，但 Material.stock
    实际有库存，反提交会误报“库存不足”导致单据卡在 completed、无法删除。
    返回 True 时调用方回退全局 Material.stock 口径；存在任何可归属流水时返回
    False，保持仓库级严格校验，避免 A 仓掩护 B 仓（BUG-2026-08-16-009）。
    """
    if location_management_enabled():
        attributed = db.session.query(LocationInventory.id).filter(
            LocationInventory.material_id == material_id,
            LocationInventory.warehouse_id.isnot(None),
        ).first()
    else:
        # C-2026-08-27：归属判定以 warehouse_id 为精确标志（B 治本），但保留
        # location 非空作为字符串线索——未回填的非空 location 行（如跨仓同名库位
        # 歧义保留 NULL 的行）仍算可归属，维持 BUG-2026-08-18-002 仓库级严格校验，
        # 不回退全局口径（防 A 仓掩护 B 仓）。
        attributed = db.session.query(StockTransaction.id).filter(
            StockTransaction.material_id == material_id,
            db.or_(
                StockTransaction.warehouse_id.isnot(None),
                db.and_(
                    StockTransaction.location.isnot(None),
                    StockTransaction.location != '',
                ),
            ),
        ).first()
    return attributed is None


def _wh_stock_guards(material_id, warehouse, qty):
    """F2.9（审计 §1.2，TOCTOU 高危）：把仓库级库存校验下推为可放进
    ``deduct_stock_atomic`` 条件 UPDATE 的 WHERE 子句的相关子查询，使
    「仓库级校验 + 扣减」成为**同一条原子 SQL**。

    返回 SQLAlchemy 条件列表（0 或 1 个元素），调用方以
    ``db.and_(..., *_wh_stock_guards(material_id, warehouse, qty))`` 展开。
    仅在 SQL 口径与 get_warehouse_stock_quantities() 完全等价时才下推。
    """
    if not warehouse or location_management_enabled() or allow_negative_stock():
        return []
    warehouse_id = resolve_inventory_warehouse_id(warehouse)
    if not warehouse_id:
        return []
    warehouse_obj = db.session.get(Warehouse, warehouse_id)
    if not warehouse_obj:
        return []
    # 单仓系统：仓库级 == 全局总账（get_warehouse_stock_quantities 的单仓短路），
    # 无需下推；先判可省去后续几次查询。
    if Warehouse.query.count() == 1:
        return []
    if _material_stock_unattributed(material_id):
        return []
    # 「缺少仓库外键且带来源单据」的历史行由 _filter_txn_list_by_warehouse_scope
    # 在 Python 侧按来源单据归属补入，SQL 聚合无法表达 → 口径不等价，跳过下推。
    _src = db.session.query(StockTransaction.id).filter(
        StockTransaction.material_id == material_id,
        StockTransaction.warehouse_id.is_(None),
        StockTransaction.reference_type.isnot(None),
        StockTransaction.reference_type != '',
        StockTransaction.reference_id.isnot(None),
    ).first()
    if _src is not None:
        return []
    loc_names = _warehouse_location_filter_values(
        warehouse_obj.id, (warehouse_obj.name or '').strip(),
        (warehouse_obj.code or '').strip())
    agg = (db.session.query(func.coalesce(func.sum(StockTransaction.quantity), 0))
           .filter(
               StockTransaction.material_id == material_id,
               db.or_(
                   StockTransaction.warehouse_id == warehouse_obj.id,
                   db.and_(StockTransaction.warehouse_id.is_(None),
                           func.trim(StockTransaction.location).in_(loc_names)),
               ),
           )
           .scalar_subquery())
    return [agg - qty >= -STOCK_COMPARE_EPSILON]


def _warehouse_ledger_quantities(warehouse, since_dt=None, *, names=None, include_empty=True, material_ids=None,
                                 transaction_types=None, by_source=False):
    """按物料汇总本仓流水；by_source 另按来源类型和单号分组，用于核对冲回。"""
    if names is None:
        names = _warehouse_location_filter_values(warehouse.id, warehouse.name, warehouse.code)
    txn = StockTransaction
    scoped = txn.query
    if transaction_types is not None:
        scoped = scoped.filter(txn.transaction_type.in_(transaction_types))
    if material_ids is not None:
        if not material_ids:
            return {}
        scoped = scoped.filter(txn.material_id.in_(material_ids))
    if not include_empty:
        scoped = scoped.filter(bin_warehouse_condition(txn, warehouse.id, names, bins=LocationInventory))
    if since_dt is not None:
        scoped = scoped.filter(txn.created_at >= since_dt)
    has_source = db.and_(txn.reference_type.isnot(None), txn.reference_type != '',
                         txn.reference_id.isnot(None))
    located = func.trim(txn.location).in_(names)
    direct = scoped.filter(db.or_(txn.warehouse_id == warehouse.id, db.and_(
        txn.warehouse_id.is_(None), located, ~has_source)))
    keys = (txn.material_id, txn.reference_type, txn.reference_id) if by_source else (txn.material_id,)
    rows = direct.with_entities(*keys, func.sum(txn.quantity)).group_by(*keys)
    totals = {(tuple(row[:-1]) if by_source else row[0]): float(row[-1] or 0) for row in rows}
    candidates = db.or_(located, func.trim(func.coalesce(txn.location, '')) == '') if include_empty else located
    legacy = scoped.filter(txn.warehouse_id.is_(None), has_source, candidates)
    for row in _filter_txn_list_by_warehouse_scope(legacy.all(), names, warehouse.id):
        key = (row.material_id, row.reference_type, row.reference_id) if by_source else row.material_id
        totals[key] = totals.get(key, 0.0) + float(row.quantity or 0)
    return totals


def get_warehouse_stock_quantities(warehouse):
    """按仓库汇总物料库存 {material_id: quantity}，绝不回退全局 Material.stock。

    INV-AUDIT-001 / INV-AUDIT-002 修复：优先按 warehouse_id 汇总，
    兼容旧数据（warehouse_id 为 NULL 但 location == 仓库名的历史行）。
    - 库位管理开启：汇总 LocationInventory
        * 优先 warehouse_id == warehouse.id
        * 兼容 OR location == 仓库名/编码 AND warehouse_id IS NULL
    - 库位管理关闭：按 StockTransaction.location == 仓库名/编码 的流水净额汇总。
    - 仓库无任何记录时返回空 dict（调用方对缺失物料按 0 处理）。
    """
    if not warehouse:
        return {}
    aliases = warehouse_aliases(warehouse)
    warehouse_key = (warehouse.name or '').strip() if (warehouse.name or '').strip() in aliases else ''
    warehouse_code = (warehouse.code or '').strip() if (warehouse.code or '').strip() in aliases else ''
    if not warehouse_key and not warehouse_code and warehouse.id is None:
        return {}

    if location_management_enabled():
        # 优先按 warehouse_id 精确汇总；OR 兼容旧数据：warehouse_id 为 NULL
        # 且 location 字符串等于仓库名或编码的历史行。
        condition = bin_warehouse_condition(LocationInventory, warehouse.id, aliases)
        rows = db.session.query(
            LocationInventory.material_id,
            func.coalesce(func.sum(LocationInventory.quantity), 0)
        ).filter(condition).group_by(LocationInventory.material_id).all()
    else:
        # 库位管理关闭时仍用流水 location 字符串（仓库名/编码）汇总
        # BUG-2026-08-17-00X fallback：系统仅一个仓库时，所有库存必然属于该
        # 仓库，直接以全局 Material.stock 为准，避免历史 NULL-location 流水
        # 无法按 location 聚合导致"有库存查不出来"。
        if Warehouse.query.count() == 1:
            # stock-truth:reason=单仓系统全局总账==唯一仓库库存（BUG-2026-08-17-00X 登记的兼容兜底，避免历史 NULL-location 流水漏算），非多仓掩护场景
            return {m.id: float(m.stock or 0) for m in Material.query.all()}
        # BUG-2026-08-18-003：历史数据 location 可能写的是仓库编号（如 WH001）
        # 而不是仓库名，需要同时匹配编号和名称。
        # BUG-2026-08-27-004：与台账/月报同口径——库位名流水经 _warehouse_location_filter_values
        # 纳入匹配；空 location 历史流水按来源单据仓库归属补入，否则多仓库下月报期末
        # 与库存查询均漏掉历史流水（台账有数、月报/库存查询无数）。
        return _warehouse_ledger_quantities(warehouse)

    return {material_id: float(quantity or 0) for material_id, quantity in rows}


def get_warehouse_stock_quantities_for_materials(warehouse, material_ids=None):
    """按仓库及指定物料集合汇总库存 {material_id: quantity}，绝不回退全局 Material.stock。

    单据详情页仅需当前明细涉及的物料库存，传入 material_ids 避免扫描整仓物料；
    material_ids 为 None 时等价于 get_warehouse_stock_quantities(warehouse)。
    """
    if not warehouse:
        return {}
    if material_ids is None:
        return get_warehouse_stock_quantities(warehouse)
    scoped_ids = sorted({int(mid) for mid in material_ids if mid is not None})
    if not scoped_ids:
        return {}
    aliases = warehouse_aliases(warehouse)
    warehouse_key = (warehouse.name or '').strip() if (warehouse.name or '').strip() in aliases else ''
    warehouse_code = (warehouse.code or '').strip() if (warehouse.code or '').strip() in aliases else ''
    if not warehouse_key and not warehouse_code and warehouse.id is None:
        return {}

    if location_management_enabled():
        condition = bin_warehouse_condition(LocationInventory, warehouse.id, aliases)
        rows = db.session.query(
            LocationInventory.material_id,
            func.coalesce(func.sum(LocationInventory.quantity), 0),
        ).filter(
            condition,
            LocationInventory.material_id.in_(scoped_ids),
        ).group_by(LocationInventory.material_id).all()
        return {material_id: float(quantity or 0) for material_id, quantity in rows}

    if Warehouse.query.count() == 1:
        # stock-truth:reason=单仓系统全局总账==唯一仓库库存（与 get_warehouse_stock_quantities 保持同一单仓兜底口径）
        return {
            m.id: float(m.stock or 0)
            for m in Material.query.filter(Material.id.in_(scoped_ids)).all()
        }
    return _warehouse_ledger_quantities(warehouse, material_ids=scoped_ids)


def get_all_warehouses_stock_quantities(material_ids=None):
    """库存查询页「全部仓库」选项专用聚合函数（逐仓汇总，不回退全局 Material.stock）。"""
    result = {}
    for wh in get_active_warehouses():
        wh_map = (
            get_warehouse_stock_quantities_for_materials(wh, material_ids)
            if material_ids is not None else get_warehouse_stock_quantities(wh)
        )
        for mid, qty in wh_map.items():
            result[mid] = result.get(mid, 0.0) + qty
    return result


def get_warehouse_txn_delta_map(warehouse, since_dt):
    """某时刻之后、归属于该仓库的流水净增量 {material_id: quantity}。

    归属规则与 get_warehouse_stock_quantities 逐条一致（R6 防口径分叉）。
    """
    if not warehouse or since_dt is None:
        return {}
    if not location_management_enabled() and Warehouse.query.count() == 1:
        # 单仓：一切流水都属于这个仓（与 get_warehouse_stock_quantities 单仓回退同源）
        rows = (db.session.query(StockTransaction.material_id,
                                 func.coalesce(func.sum(StockTransaction.quantity), 0))
                .filter(StockTransaction.created_at >= since_dt)
                .group_by(StockTransaction.material_id).all())
        return {material_id: float(quantity or 0) for material_id, quantity in rows}

    if location_management_enabled():
        # 库位模式沿用只认仓名/编码的旧流水范围，并与来源单据交叉核对。
        return _warehouse_ledger_quantities(warehouse, since_dt, names=warehouse_aliases(warehouse), include_empty=False)

    return _warehouse_ledger_quantities(warehouse, since_dt)


def get_committed_quantities(warehouse_id, exclude_sales_order_id=None):
    """返回 {material_id: 已承诺未发数量}——销售占用账（派生值，不落库）。

    STOCK-TRUTH / P1-6（D1 决策：审批通过后占用）：
    - 口径 = status='confirmed'（已审批确认）且 shipment_status != 'shipped'
      的销售订单，行级 max(0, quantity - shipped_quantity) 之和，按订单仓库过滤。
    - 草稿（draft）不占用；派生值不落库；可用量 = get_warehouse_stock_quantities(wh) - 本函数。
    """
    from services.sales_report_analytics import sales_quantity
    warehouse = db.session.get(Warehouse, warehouse_id) if warehouse_id else None
    if warehouse is None:
        return {}
    remaining = SalesOrderItem.quantity - func.coalesce(SalesOrderItem.shipped_quantity, 0)
    rows = (
        db.session.query(
            SalesOrderItem.material_id,
            func.coalesce(func.sum(case((remaining > 0, remaining), else_=0)), 0),
        )
        .join(SalesOrder, SalesOrderItem.sales_order_id == SalesOrder.id)
        .filter(
            SalesOrder.status == 'confirmed',
            SalesOrder.shipment_status.notin_(['shipped', 'closed']),
            warehouse_id_or_legacy_text(SalesOrder, warehouse),
        )
    )
    if exclude_sales_order_id:
        if isinstance(exclude_sales_order_id, (list, tuple, set)):
            rows = rows.filter(SalesOrder.id.notin_(list(exclude_sales_order_id)))
        else:
            rows = rows.filter(SalesOrder.id != exclude_sales_order_id)
    committed = {}
    for material_id, total in rows.group_by(SalesOrderItem.material_id).all():
        quantity = sales_quantity(float(total or 0))
        if quantity > STOCK_COMPARE_EPSILON:
            committed[material_id] = quantity
    return committed


def deduct_stock_atomic(material_id, quantity, transaction_type=None, reference_type=None, reference_id=None, remark=None, warehouse=None, *, operator_id=None, location=None, _sales_source=False):
    """原子扣减库存：用条件 UPDATE 保证并发安全。
    返回 (是否成功, 错误信息, material 对象)。
    仅容忍 STOCK_COMPARE_EPSILON 内的浮点尾差；条件 UPDATE 仍原子校验，并发冲突下 rowcount==0，
    调用方应 rollback 并返回业务失败。
    不改动 material 实例的 Python 属性；扣减完后由上层按需 refresh/读回。
    """
    qty = quantity if _sales_source else normalize_stock_quantity(quantity or 0)
    if qty <= 0:
        return False, '扣减数量必须大于 0', None
    warehouse_id = resolve_inventory_warehouse_id(warehouse)
    mat = Material.query.get(material_id)
    if not mat:
        return False, '物料不存在', None

    if warehouse and not location_management_enabled() and not allow_negative_stock():
        warehouse_obj = db.session.get(Warehouse, warehouse_id) if warehouse_id else None
        if not warehouse_obj:
            return False, '请选择有效仓库', mat
        db.session.execute(
            sa_update(Material).where(Material.id == material_id).values(stock=Material.stock)
        )
        db.session.expire(mat, ['stock'])
        _per_mat_fn = globals().get('get_warehouse_stock_quantities_for_materials')
        available = (
            _per_mat_fn(warehouse_obj, [material_id])
            if callable(_per_mat_fn)
            else get_warehouse_stock_quantities(warehouse_obj)
        ).get(material_id, 0)
        # BUG-2026-09-19-001（R6 同根因收口）：兜底判据与
        # complete_after_sale_out_order / 反提交链路对齐——只要该物料库存全部
        # 无法归属仓库（warehouse_id/location 全空的历史遗留流水），仓库级必然查
        # 不到，回退全局口径，避免"有库存却拒绝出库/反提交"（BUG-2026-08-18-002
        # 同类）。存在任何可归属流水时 _material_stock_unattributed 返回 False，
        # 保持仓库级严格校验，A 仓无法掩护 B 仓（BUG-2026-08-16-009）。
        legacy_unattributed = _material_stock_unattributed(material_id)
        enough = (available + STOCK_COMPARE_EPSILON >= qty if _sales_source else is_stock_sufficient(available, qty))
        if not enough and not legacy_unattributed:
            return False, f'物料 {mat.code} 在仓库 {warehouse_obj.name} 库存不足，当前库存：{available:.2f}', mat

    condition = Material.id == material_id
    if not allow_negative_stock():
        condition = db.and_(condition, Material.stock - qty >= -STOCK_COMPARE_EPSILON, *_wh_stock_guards(material_id, warehouse, qty))
    rowcount = db.session.execute(
        sa_update(Material)
        .where(condition)
        .values(stock=case((func.abs(Material.stock - qty) <= STOCK_COMPARE_EPSILON, 0.0), else_=Material.stock - qty))
    ).rowcount

    if not rowcount:
        current = normalize_stock_quantity(mat.stock or 0)
        return False, f'物料 {mat.code} 库存不足或并发冲突，当前库存：{current:.2f}', mat

    # 让 ORM 实例和 DB 状态一致，避免 session 里旧 stock 污染后续逻辑
    db.session.expire(mat, ['stock'])

    if transaction_type:
        db.session.add(StockTransaction(
            material_id=material_id,
            transaction_type=transaction_type,
            quantity=-qty,
            location=location or _stock_location_from_warehouse(warehouse),
            # B-2026-08-27：写入端统一落 warehouse_id（外键精确匹配），
            # 历史行由 backfill_stock_txn_warehouse_id() 幂等回填。
            warehouse_id=warehouse_id,
            reference_type=reference_type or '',
            reference_id=reference_id or 0,
            operator_id=operator_id if operator_id is not None else (current_user.id if getattr(current_user, 'is_authenticated', False) else None),
            remark=remark or ''
        ))
    return True, '', mat


def add_stock(material, quantity, transaction_type=None, reference_type=None, reference_id=None, remark=None, warehouse=None, *, operator_id=None, location=None, _sales_source=False):
    """增加库存，返回(是否成功, 错误信息)。

    BUG-2026-08-16-006：新增 warehouse 参数，写流水时把仓库名写入
    StockTransaction.location，使关库位管理模式下 get_warehouse_stock_quantities
    能按仓库聚合（否则 NULL 不入列，仓库级库存恒为 0）。

    P0-BUGFIX: 补 qty>0 校验，与 deduct_stock_atomic 对称。
    原实现无下限校验，负数/NaN 会静默扣减或污染 Material.stock。
    """
    if not material:
        return False, '物料不存在'
    qty = quantity if _sales_source else normalize_stock_quantity(quantity or 0)
    if qty <= 0:
        return False, '入库数量必须大于 0'
    warehouse_id = resolve_inventory_warehouse_id(warehouse)
    rowcount = db.session.execute(
        sa_update(Material)
        .where(Material.id == material.id)
        .values(stock=Material.stock + qty)
    ).rowcount
    if not rowcount:
        return False, '物料不存在'
    db.session.expire(material, ['stock'])
    if transaction_type:
        transaction = StockTransaction(
            material_id=material.id,
            transaction_type=transaction_type,
            quantity=qty,
            location=location or _stock_location_from_warehouse(warehouse),
            # B-2026-08-27：写入端统一落 warehouse_id（外键精确匹配）。
            warehouse_id=warehouse_id,
            reference_type=reference_type or '',
            reference_id=reference_id or 0,
            operator_id=operator_id if operator_id is not None else (current_user.id if getattr(current_user, 'is_authenticated', False) else None),
            remark=remark or ''
        )
        db.session.add(transaction)
    return True, ''


def update_location_inventory(material, location, quantity_delta, warehouse=None, *, _sales_source=False):
    """Update per-location inventory without changing total material stock.

    正负 delta 都通过原子条件 UPDATE 修改库位库存，避免 read-modify-write
    并发丢失更新。新增库位记录仍由本函数在原子 UPDATE 失败后补建。

    INV-AUDIT-002 修复：新增 warehouse 参数。传入时会把 warehouse_id
    写入 location_inventory，并按 (material_id, warehouse_id, location)
    精确匹配；不传时保持旧行为（仅按 material_id + location 匹配
    warehouse_id IS NULL 的历史行）。新代码必须显式传入仓库。
    """
    location = (location or '').strip()
    if not material or not quantity_delta:
        return True, ''
    if not location:
        # WMS-AUDIT-2026-08-28 (1): 启用库位管理时必须显式失败；
        # 未启用时保持旧行为（本就不写库位账）。
        if location_management_enabled():
            code = getattr(material, 'code', None) or str(material.id)
            return False, f'物料 {code} 未指定库位，无法更新库位库存'
        return True, ''

    warehouse_id = resolve_inventory_warehouse_id(warehouse)

    if quantity_delta < 0:
        # 校验库位库存记录存在性时也要带 warehouse_id 维度，
        # 否则不同仓库的同名库位会互相误判。
        query = LocationInventory.query.filter_by(
            material_id=material.id,
            location=location,
        )
        if warehouse_id is not None:
            query = query.filter_by(warehouse_id=warehouse_id)
        else:
            query = query.filter(LocationInventory.warehouse_id.is_(None))
        inventory = query.first()
        if not inventory and not allow_negative_location_stock():
            # BUG-2026-08-04-002 修复：无库位记录且不允许负库存时返回失败。
            code = material.code if material else str(material.id)
            return False, f'物料 {code} 在 {location} 无库位库存记录'
        return deduct_location_inventory_atomic(
            material.id,
            location,
            abs(quantity_delta),
            material_code_hint=material.code,
            warehouse_id=warehouse_id,
            **({'_sales_source': True} if _sales_source else {}),
        )

    return add_location_inventory_atomic(
        material.id,
        location,
        quantity_delta,
        material_code_hint=material.code,
        warehouse_id=warehouse_id,
        **({'_sales_source': True} if _sales_source else {}),
    )


def add_location_inventory_atomic(material_id, location, quantity, material_code_hint=None, warehouse_id=None, *, _sales_source=False):
    """原子增加库位库存：用条件 UPDATE 避免并发丢失更新。

    若库位记录不存在，先用 INSERT 建立基线再 UPDATE；
    若已存在，直接执行原子增量 UPDATE。
    返回 (是否成功, 错误信息)。
    """
    location = (location or '').strip()
    qty = quantity if _sales_source else normalize_stock_quantity(quantity or 0)
    if not location:
        return True, ''
    if qty == 0:
        return True, ''
    if qty < 0:
        return False, 'add_location_inventory_atomic 仅支持非负增量'

    # 规范化 warehouse_id：None / 0 / 负数 视作未提供
    if warehouse_id is not None:
        try:
            wid = int(warehouse_id)
        except (TypeError, ValueError):
            wid = None
        if wid is not None and wid <= 0:
            wid = None
    else:
        wid = None

    filter_clauses = [
        LocationInventory.material_id == material_id,
        LocationInventory.location == location,
    ]
    if wid is not None:
        filter_clauses.append(LocationInventory.warehouse_id == wid)
    else:
        filter_clauses.append(LocationInventory.warehouse_id.is_(None))

    existing = LocationInventory.query.filter(*filter_clauses).first()
    if not existing:
        # BUG-2026-08-04-001 修复：使用 SAVEPOINT（begin_nested），
        # 冲突时只回滚保存点，不影响外层事务；随后重查记录走原子 UPDATE。
        try:
            nested = db.session.begin_nested()
            db.session.add(LocationInventory(
                material_id=material_id,
                warehouse_id=wid,
                location=location,
                quantity=qty,
                updated_at=datetime.now(),
            ))
            db.session.flush()
            return True, ''
        except Exception as e:
            nested.rollback()
            try:
                current_app.logger.warning(
                    'add_location_inventory_atomic 建账冲突，转 UPDATE: %s', e
                )
            except Exception:
                import logging
                logging.getLogger(__name__).warning(
                    'add_location_inventory_atomic 建账冲突，转 UPDATE: %s', e
                )
            # 保存点已回滚，外层事务仍可继续；重查确认并发对手已建账
            existing = LocationInventory.query.filter(*filter_clauses).first()
            if not existing:
                # 对手事务建的行不可见或非唯一冲突异常，安全失败
                code = material_code_hint or str(material_id)
                return False, f'物料 {code} 在 {location} 库位建账失败: {e}'

    rowcount = db.session.execute(
        sa_update(LocationInventory)
        .where(db.and_(*filter_clauses))
        .values(
            quantity=LocationInventory.quantity + qty,
            updated_at=datetime.now(),
        )
    ).rowcount
    if not rowcount:
        code = material_code_hint or str(material_id)
        return False, f'物料 {code} 在 {location} 库位库存更新失败或并发冲突'
    return True, ''


def deduct_location_inventory_atomic(material_id, location, quantity, material_code_hint=None, warehouse_id=None, *, _sales_source=False):
    """原子扣减库位库存：用条件 UPDATE 避免库位级 TOCTOU。
    不处理"不存在库位记录"的新增加库——那只发生在入库/调入方向。
    返回 (是否成功, 错误信息)。
    """
    location = (location or '').strip()
    qty = quantity if _sales_source else normalize_stock_quantity(quantity or 0)
    if not location or qty <= 0:
        return True, ''  # 没有库位或零数量时保持旧行为：不改库位账

    if warehouse_id is not None:
        try:
            wid = int(warehouse_id)
        except (TypeError, ValueError):
            wid = None
        if wid is not None and wid <= 0:
            wid = None
    else:
        wid = None

    condition = db.and_(
        LocationInventory.material_id == material_id,
        LocationInventory.location == location,
    )
    if wid is not None:
        condition = db.and_(condition, LocationInventory.warehouse_id == wid)
    else:
        condition = db.and_(condition, LocationInventory.warehouse_id.is_(None))
    if not allow_negative_location_stock():
        condition = db.and_(condition, LocationInventory.quantity - qty >= -STOCK_COMPARE_EPSILON)
    rowcount = db.session.execute(
        sa_update(LocationInventory)
        .where(condition)
        .values(
            quantity=case((func.abs(LocationInventory.quantity - qty) <= STOCK_COMPARE_EPSILON, 0.0), else_=LocationInventory.quantity - qty),
            updated_at=datetime.now(),
        )
    ).rowcount
    if not rowcount:
        if allow_negative_location_stock():
            inventory = LocationInventory.query.filter(condition).first()
            if not inventory:
                db.session.add(LocationInventory(
                    material_id=material_id,
                    warehouse_id=wid,
                    location=location,
                    quantity=-qty,
                    updated_at=datetime.now(),
                ))
                return True, ''
        code = material_code_hint or str(material_id)
        return False, f'物料 {code} 在 {location} 库存不足或并发冲突'
    return True, ''


def add_stock_transaction(material, quantity, transaction_type, reference_type=None, reference_id=None,
                          location=None, remark=None, warehouse=None, *, operator_id=None):
    """Record a stock movement without changing total material stock."""
    if not material or not transaction_type:
        return

    db.session.add(StockTransaction(
        material_id=material.id,
        transaction_type=transaction_type,
        quantity=quantity,
        location=(location or '').strip() or None,
        # B-2026-08-27：写入端统一落 warehouse_id（外键精确匹配）。
        # 调拨场景由调用方传 from/to 仓库；历史行由启动幂等回填补齐。
        warehouse_id=resolve_inventory_warehouse_id(warehouse),
        reference_type=reference_type or '',
        reference_id=reference_id or 0,
        operator_id=operator_id if operator_id is not None else (current_user.id if getattr(current_user, 'is_authenticated', False) else None),
        remark=remark or ''
    ))


def _opening_stock_line_transaction_ids(line):
    """Select proven line IDs under the caller transaction; ambiguous legacy rows stay intact."""
    fields = ('doc_id', 'material_id', 'warehouse_id', 'location', 'quantity', 'remark', 'updated_at')
    previous = tuple(getattr(line, field, None) for field in fields)
    connection = db.session.connection()
    if connection.dialect.name == 'sqlite':
        # Existing order/edit helpers roll back before locking and cannot be
        # reused inside a multi-line reversal. Keep every caller-owned write.
        driver = connection.connection.driver_connection
        if not driver.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
    db.session.refresh(line, with_for_update=True)
    if tuple(getattr(line, field, None) for field in fields) != previous:
        return [], '期初明细已发生变化，请刷新核对后重试；本次未删除'
    rows = StockTransaction.query.filter_by(
        reference_type='opening_stock', reference_id=line.id,
        material_id=line.material_id,
    ).populate_existing().with_for_update().all()
    if line.id == line.material_id and any(
            getattr(row, 'remark', None) == '新增物料初始库存' for row in rows):
        # A free-form remark, matching amount/actor/time or a best-effort audit
        # is not a structural link to an individual transaction.
        return [], '期初流水与历史物料初始库存来源可能重叠，无法安全区分，请先人工核对；本次未删除'
    return [row.id for row in rows], ''


def is_warehouse_active(warehouse_name):
    """BUG-F02-04 修复：判断名称/编码对应的仓库是否处于启用状态。
    返回 (active: bool, message: str)
    - 名称/编码为空时返回 (True, '') 视作不启用库位管理时的宽松模式
    - 找不到对应仓库返回 (False, '仓库 {name} 不存在，请先在仓库主数据中维护')
    - 状态非 active 返回 (False, '仓库 {name} 已停用，禁止新单据')
    """
    if not warehouse_name:
        return True, ''
    try:
        wh = resolve_warehouse_text(warehouse_name, strict=True)
    except WarehouseIdentityError as exc:
        return False, str(exc)
    if not wh:
        return False, f'仓库 {warehouse_name} 不存在，请先在仓库主数据中维护'
    if (wh.status or 'active') != 'active':
        return False, f'仓库 {warehouse_name} 已停用，禁止新单据（停用仓库的历史库存保留，可在查询/报表中查看）'
    return True, ''


def assert_warehouse_active(warehouse_name, allow_empty=True):
    """BUG-F02-04 修复：若仓库被停用/不存在，返回 (False, message)；
    返回 (True, '') 表示可继续。allow_empty=True 时空值视为通过。"""
    if not warehouse_name and allow_empty:
        return True, ''
    ok, msg = is_warehouse_active(warehouse_name)
    return ok, msg


def prefer_default_warehouse():
    """录单时是否优先自动带出默认仓库。"""
    return get_system_setting_bool('prefer_default_warehouse', True)


def get_default_warehouse():
    """返回当前启用的默认仓库；未设置或不启用自动带出时返回 None。"""
    if not prefer_default_warehouse():
        return None
    return Warehouse.query.filter_by(status='active', is_default=True).first()


def _acquire_order_write_lock(model_cls, record_id, expected_status, eager_load=None):
    """获取单据写锁并重新读取状态，避免多 worker 并发重复处理同一张单据。

    SQLite 用 BEGIN IMMEDIATE 串行化写事务；其它数据库用 SELECT ... FOR UPDATE 行锁。
    必须在已通过外层 status 检查后调用，本函数再次确认 status 未被并发请求修改。

    expected_status 可为单个字符串或字符串序列（如 ('pending', 'completed')），
    用于允许在多种状态间执行（例如 delete_in_order）。

    eager_load 可为单个 LoaderOption 或 LoaderOption 列表，用于预加载关联
    （如 selectinload(InOrder.items).selectinload(InOrderItem.material)），
    消除循环内 N+1 查询。

    返回 (order, ok)：
    - ok=True：调用方继续在已加锁的事务中执行库存操作。
    - ok=False：单据已被删除、状态已被修改或锁获取失败；session 已 rollback，调用方应直接返回错误。
    """
    if isinstance(expected_status, (list, tuple, set)):
        expected_set = set(expected_status)
    else:
        expected_set = {expected_status}
    # 统一 eager_load 为列表，支持单个选项或列表
    if eager_load is None:
        eager_loads = []
    elif isinstance(eager_load, (list, tuple)):
        eager_loads = list(eager_load)
    else:
        eager_loads = [eager_load]
    try:
        if db.engine.dialect.name == 'sqlite':
            # Only skip BEGIN IMMEDIATE when the active session already owns a write transaction.
            native_state = db.session().info.get('native_request')
            native_owns_tx = bool(native_state and native_state.get('atomic'))
            if not (native_owns_tx or (has_request_context() and (getattr(g, 'web_document_receipt', None) or getattr(g, 'document_edit_guard', False)))):
                db.session.rollback()
                db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            order = (db.session.get(model_cls, record_id, options=eager_loads, populate_existing=True)
                     if eager_loads else db.session.get(model_cls, record_id, populate_existing=True))
        else:
            query = model_cls.query.with_for_update()
            if eager_loads:
                query = query.options(*eager_loads)
            order = query.get(record_id)
        if not order:
            db.session.rollback()
            return None, False
        if order.status not in expected_set:
            db.session.rollback()
            return order, False
        return order, True
    except Exception:
        db.session.rollback()
        return None, False


__all__ = [
    'ReportFilterError',
    'get_active_warehouses',
    'is_warehouse_active',
    'assert_warehouse_active',
    'prefer_default_warehouse',
    'get_default_warehouse',
    '_acquire_order_write_lock',
    '_alert_status_for',
    'resolve_request_warehouse',
    '_stock_location_from_warehouse',
    'resolve_inventory_warehouse_id',
    '_warehouse_location_filter_values',
    '_ledger_source_warehouse_getters',
    '_ledger_source_warehouse_map',
    '_filter_txn_list_by_warehouse_scope',
    '_material_stock_unattributed',
    '_wh_stock_guards',
    '_warehouse_ledger_quantities',
    'get_warehouse_stock_quantities',
    'get_warehouse_stock_quantities_for_materials',
    'get_all_warehouses_stock_quantities',
    'get_warehouse_txn_delta_map',
    'get_committed_quantities',
    'deduct_stock_atomic',
    'add_stock',
    'update_location_inventory',
    'add_location_inventory_atomic',
    'deduct_location_inventory_atomic',
    'add_stock_transaction',
    '_opening_stock_line_transaction_ids',
]


def resolve_active_sales_warehouse(value=None, warehouse_id=None):
    """Resolve a sales warehouse from its ID, name, or code.

    New sales documents must resolve to an active master record. The legacy
    warehouse name is still written for compatibility with existing stock
    documents and reports.
    """
    if warehouse_id:
        try:
            warehouse = db.session.get(Warehouse, int(warehouse_id))
        except (TypeError, ValueError):
            warehouse = None
        if warehouse and warehouse.status == 'active':
            return warehouse
        return None
    normalized = (value or '').strip()
    if not normalized:
        return None
    warehouse = resolve_warehouse_text(normalized)
    return warehouse if warehouse and warehouse.status == 'active' else None


def _material_alert_status_values(material, stock=None):
    """返回 (stock, min_stock, safety_stock, alert_status)。

    AI-CI-GREEN-005-F04：`stock` 可由调用方显式传入（用于**仓库级**数量判定，
    见 A11：`get_warehouse_stock_quantities()`）。不传时回退物料主档的全局
    `material.stock`，供 AI 报告/基础资料等全局视角使用。

    alert_status：disabled / low / danger / normal（见上方两级口径说明）。
    """
    if not inventory_alert_enabled():
        return material.stock or 0, 0, 0, 'disabled'
    min_stock = material.min_stock or 0
    safety_stock = max(material.reorder_point or 0, min_stock)
    if stock is None:
        # 调用方没有仓库上下文（AI 报表/基础资料等全局视角）时才回退总账；凡有仓库
        # 上下文者一律显式传 stock=get_warehouse_stock_quantities(...).get(id, 0)。
        stock = material.stock or 0  # stock-truth:reason=全局视角回退总账，非业务校验
    alert_status = _alert_status_for(stock, min_stock, material.reorder_point)
    return stock, min_stock, safety_stock, alert_status
