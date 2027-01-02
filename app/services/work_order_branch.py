"""普通工单的冻结分支、半成品承接及执行计划。调用方持有工单写锁并提交。"""
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import case
from sqlalchemy.orm import selectinload

from db import db
from models import ProductionRequisition, ProductionRequisitionItem, Warehouse, WorkOrder, WorkOrderMaterial
from services.work_order_service import _plan_quantity


def _freeze_release(wo, project, prefer_stock):
    """返回 BOM 校验错误，承接或库存状态冲突抛 ValueError，由调用方回滚。"""
    from services.active_bom import load_active_bom_graph
    from services.work_order_service import build_work_order_material_snapshot

    assigned = _source(wo)
    if prefer_stock and (assigned or project):
        raise ValueError('工程总表与已承接的子单须按原计划核料，不能再次分配半成品')
    if assigned and (not wo.bom or wo.bom.status != 'active' or not wo.materials):
        raise ValueError('子工单的 BOM 已停用或承接用料不完整，请先核对原单')
    snapshot_rows = []
    if wo.bom_id and not assigned:
        if not wo.bom or wo.bom.status != 'active':
            return '所选 BOM 已停用，请先更换有效 BOM 后下达'
        bom_nodes, _ = load_active_bom_graph(for_work_order=True, include_source=not project)
        available = _available_parts(wo) if prefer_stock else None
        snap = build_work_order_material_snapshot(wo.bom_id, bom_nodes, wo.planned_quantity,
                                                  freeze=not project)
        if available and not (snap['cycle_detected'] or snap['max_depth_reached'] or snap.get('ambiguous_codes')):
            snap = build_work_order_material_snapshot(wo.bom_id, bom_nodes, wo.planned_quantity,
                                                      freeze=True, available=available)
        if snap.get('ambiguous_codes'):
            return '子件有多份启用 BOM，请先明确对应关系：' + '、'.join(snap['ambiguous_codes'])
        if snap['max_depth_reached']:
            return 'BOM 展开超过层级限制，不能按不完整清单下达工单'
        if snap['cycle_detected']:
            return '所选 BOM 存在循环依赖，禁止下达工单'
        snapshot_rows = snap['lines']
        if not project:
            wo.bom_snapshot = dict(branches=snap['branches'], prefer_stock=prefer_stock)
    if not assigned:
        wo.materials.clear()
    for row in snapshot_rows:
        if not row.get('material_id'):
            continue
        wo.materials.append(WorkOrderMaterial(
            material_id=row['material_id'],
            unit_id=row.get('unit_id'),
            per_unit_qty=row['per_unit_qty'],
            scrap_rate=row['scrap_rate'],
            planned_qty=row['planned_qty'],
            issued_qty=0.0,
            returned_qty=0.0,
        ))
    return None


def _child_lines(candidates, items):
    """合并本次下推的相同半成品，按母单剩余份额校验。"""
    from models import Material
    from services.device_quantities import check_device_quantity
    from utils import round_to_2_decimals

    cand_map = {c['material_id']: c for c in candidates}
    if not cand_map:
        raise ValueError('母工单当前 BOM 一阶子件中不包含含子 BOM 的半成品')

    to_create = []
    if items:
        merged = {}
        bom_override = {}
        for row in items:
            if row.material_id not in cand_map:
                raise ValueError('所选物料不属于当前母工单半成品候选列表')
            check_device_quantity(db.session.get(Material, row.material_id), row.quantity)
            qty = round_to_2_decimals(row.quantity)
            if qty <= 0:
                raise ValueError('子工单数量四舍五入到两位后必须大于零')
            merged[row.material_id] = round_to_2_decimals(merged.get(row.material_id, 0.0) + qty)
            if row.bom_id is not None:
                bom_override[row.material_id] = row.bom_id
        for mid, qty in merged.items():
            cand = cand_map[mid]
            if qty > cand['pushable_qty'] + 1e-6:
                raise ValueError(
                    f"半成品 {cand['material_code']} 下推数量({qty:g})超过剩余可建子工单量({cand['pushable_qty']:g})",
                )
            to_create.append((mid, qty, bom_override.get(mid, cand['child_bom_id'])))
    else:
        for cand in candidates:
            if cand['pushable_qty'] > 1e-6:
                to_create.append((cand['material_id'], cand['pushable_qty'], cand['child_bom_id']))
        if not to_create:
            raise ValueError('母工单半成品已全部生成子工单，无剩余可下推数量')
    return cand_map, to_create


def _available_parts(wo):
    from services.stock_primitives import get_committed_quantities, get_warehouse_stock_quantities

    warehouse = db.session.get(Warehouse, wo.issue_warehouse_id, with_for_update=True, populate_existing=True)
    if not warehouse or warehouse.status != 'active':
        raise ValueError('发料仓已停用，请重新选择')
    stock = get_warehouse_stock_quantities(warehouse)
    held = get_committed_quantities(warehouse.id)
    planned = _pending_work_quantities(warehouse.id, exclude_id=wo.id)
    return {mid: max(0, round(qty - held.get(mid, 0) - planned.get(mid, 0), 4)) for mid, qty in stock.items()}


def _pending_work_quantities(warehouse_id, *, exclude_id=None):
    """同仓未领的工单计划。普通草稿无执行行，承接草稿仍属于母单需求。"""
    wm = WorkOrderMaterial
    net = case((wm.issued_qty > wm.returned_qty, wm.issued_qty - wm.returned_qty), else_=0)
    planned = db.session.query(wm.material_id, db.func.sum(wm.planned_qty - net)).join(WorkOrder).filter(
        WorkOrder.id != (exclude_id or 0), WorkOrder.issue_warehouse_id == warehouse_id,
        WorkOrder.status.in_(('draft', 'released', 'in_progress')), wm.planned_qty > net,
    ).group_by(wm.material_id)
    return {mid: round(qty, 4) for mid, qty in planned}


def _source(wo):
    return (wo.bom_snapshot or {}).get('source')


def _uses_stock(lines):
    return any(Decimal(row.get('stock', '0')) or _uses_stock(row.get('children', ())) for row in lines)


def _candidates(parent):
    """只读冻结的直接子件。手工挂母单和未记来源的历史单不占承接量。"""
    if not parent.bom_snapshot:
        return []
    taken = defaultdict(Decimal)
    for child in parent.child_work_orders:
        origin = _source(child)
        if not origin:
            continue
        if (not origin.get('bom_item_id') or origin.get('parent_id') != parent.id
                or origin.get('parent_no') != parent.work_order_no or origin.get('quantity') != child.planned_quantity
                or origin.get('material_id') != child.material_id or origin.get('bom_id') != child.bom_id):
            raise ValueError('子工单来源与母单的冻结用料不一致，请核对原单')
        qty = child.completed_quantity if child.status == 'closed' else child.planned_quantity
        taken[origin['bom_item_id']] += Decimal(str(qty or 0))
    result = []
    seen = set()
    seen_keys = set()
    for row in parent.bom_snapshot.get('branches', ()):
        if 'children' not in row:
            continue
        mid, key = row.get('material_id'), row.get('bom_item_id')
        if not key or key in seen_keys or not mid or mid in seen:
            raise ValueError('同一半成品的冻结来源行不唯一，请核对 BOM 后再下推')
        seen.add(mid)
        seen_keys.add(key)
        qty = Decimal(row['quantity'])
        stock = Decimal(row['stock'])
        made = taken.pop(key, Decimal(0))
        left = qty - stock - made
        if left < 0:
            raise ValueError('本次承接超过母工单尚需生产的半成品数量，请先核对子单')
        result.append(dict(**row, required_qty=float(qty), stock_qty=float(stock), already_child_qty=float(made),
                           pushable_qty=_plan_quantity(left)))
    if taken:
        raise ValueError('子工单对应的冻结用料行不存在，请核对原单')
    return result


def _child_plan(parent, row, qty, bom_id):
    """取母单冻结分支的一部分，禁止用实时 BOM 反算或抵消同料其他来源。"""
    if bom_id != row['child_bom_id']:
        raise ValueError('子单 BOM 须与母单下达时的冻结版本一致')
    make = Decimal(row['quantity']) - Decimal(row['stock'])
    if not row['children'] or make <= 0 or Decimal(str(qty)) > make:
        raise ValueError('该半成品没有可承接的冻结用料，请核对母单')
    factor = Decimal(str(qty)) / make

    def _split(lines):
        result = []
        for line in lines:
            piece = dict(line, quantity=str(Decimal(line['quantity']) * factor))
            if 'children' in line:
                piece.update(stock=str(Decimal(line['stock']) * factor), children=_split(line['children']))
            result.append(piece)
        return result

    return dict(root=parent.bom_snapshot.get('root') or [parent.id, parent.work_order_no],
                source=dict(parent_id=parent.id, parent_no=parent.work_order_no, bom_item_id=row['bom_item_id'],
                            material_id=row['material_id'], quantity=qty, bom_id=bom_id),
                branches=_split(row['children']))


def _plan_lines(work, candidates):
    """从原始冻结树派生本工单应领用量。只有直接分出的份额改领半成品。"""
    shares = {row['bom_item_id']: Decimal(str(row['already_child_qty'])) for row in candidates}
    grouped = {}

    def _expand(rows, ratio, top=False):
        for item in rows:
            mid = item['material_id']
            amount = Decimal(item['quantity'])
            if 'children' in item:
                stock = Decimal(item['stock'])
                share = shares.get(item['bom_item_id'], 0) if top else 0
                make = amount - stock
                if make > share:
                    _expand(item['children'], ratio * (make - share) / make)
                amount = stock + share
            if amount:
                line = grouped.setdefault(mid, dict(material_id=mid, unit_id=item['unit_id'],
                                                    scrap_rate=0, planned_qty=Decimal(0)))
                line['planned_qty'] += amount * ratio
                line['scrap_rate'] = max(line['scrap_rate'], item['scrap_rate'])

    _expand(work.bom_snapshot['branches'], Decimal(1), top=True)
    for line in grouped.values():
        if not candidates:
            offset = work.bom_snapshot.get('rounding', {}).get(str(line['material_id']), 0)
            line['planned_qty'] += Decimal(str(offset))
        line['per_unit_qty'] = _plan_quantity(line['planned_qty'] / Decimal(str(work.planned_quantity)))
        line['planned_qty'] = _plan_quantity(line['planned_qty'])
    return grouped


def _balance_rounding(work, candidates, rows, new_ids):
    """同一分支先由母单未转出的量接尾差，全部转出时仅由该分支最后的新子单接尾差。"""
    from models import Material
    from services.device_quantities import check_device_quantity

    expected = defaultdict(float)
    for mid, line in _plan_lines(work, ()).items():
        expected[mid] = line['planned_qty']
    left = {row['bom_item_id']: row['pushable_qty'] for row in candidates}
    for row in candidates:
        expected[row['material_id']] += row['already_child_qty']
    owners = defaultdict(dict)
    for child in work.child_work_orders:
        source = _source(child)
        if not source:
            continue
        portion = (Decimal(str(child.completed_quantity or 0)) / Decimal(str(child.planned_quantity))
                   if child.status == 'closed' else Decimal(1))
        key = source['bom_item_id']
        for mid, line in _plan_lines(child, ()).items():
            expected[mid] -= _plan_quantity(Decimal(str(line['planned_qty'])) * portion)
            if left[key]:
                owners[mid][key] = work
            elif child.id in new_ids:
                owners[mid][key] = child

    for mid, qty in expected.items():
        delta = _plan_quantity(qty - rows.get(mid, {}).get('planned_qty', 0))
        if not delta:
            continue
        error = '按两位小数拆分会改变冻结用料总量，请调整承接数量或整批承接'
        if abs(delta) > .01 or len(owners[mid]) != 1:
            raise ValueError(error)
        owner = next(iter(owners[mid].values()))
        material = db.session.get(Material, mid)
        if owner is work:
            if mid not in rows or qty <= 0:
                raise ValueError(error)
            qty = _plan_quantity(qty)
            check_device_quantity(material, qty)
            per_unit = Decimal(str(qty)) / Decimal(str(work.planned_quantity))
            rows[mid].update(planned_qty=qty, per_unit_qty=_plan_quantity(per_unit))
        else:
            line = next((line for line in owner.materials if line.material_id == mid), None)
            if not line or line.planned_qty + delta <= 0:
                raise ValueError(error)
            line.planned_qty = _plan_quantity(line.planned_qty + delta)
            check_device_quantity(material, line.planned_qty)
            line.per_unit_qty = _plan_quantity(Decimal(str(line.planned_qty)) / Decimal(str(owner.planned_quantity)))
            offsets = dict(owner.bom_snapshot.get('rounding', {}))
            offsets[str(mid)] = delta
            owner.bom_snapshot = dict(owner.bom_snapshot, rounding=offsets)


def _set_plan(work, candidates=(), *, new_ids=()):
    """只在显式承接、释放或恢复承接时调整执行计划，冻结树、已领和已退均不改写。"""
    if not any(row['already_child_qty'] for row in candidates):
        candidates = ()
    rows = _plan_lines(work, candidates)
    if candidates:
        _balance_rounding(work, candidates, rows, new_ids)
    pending = {}
    if work.id:
        item = ProductionRequisitionItem
        pending = dict(db.session.query(item.material_id, db.func.sum(item.quantity))
                       .join(ProductionRequisition).filter(ProductionRequisition.work_order_id == work.id,
                                                          ProductionRequisition.status == 'pending')
                       .group_by(item.material_id).all())
        from services.alternative_basis import _adjust
        _adjust([work.id], pending=pending)
    for line in list(work.materials):
        row = rows.pop(line.material_id, None)
        qty = row['planned_qty'] if row else 0
        if qty < line.planned_qty and (line.issued_qty - line.returned_qty
                                      + pending.get(line.material_id, 0) > qty + 1e-6):
            raise ValueError('母工单已有领料或待办领料超过调整后计划，请先核对原单')
        if not row and not line.issued_qty and not line.returned_qty:
            work.materials.remove(line)
        else:
            line.planned_qty = qty
            line.per_unit_qty = row['per_unit_qty'] if row else 0
            line.scrap_rate = row['scrap_rate'] if row else 0
    for row in rows.values():
        work.materials.append(WorkOrderMaterial(**row))


def _reassign_parent(child, *, deleting=False):
    """子单结案按实际完工保留承接；反结案或删稿在同一事务复核母单余量。"""
    if not _source(child) or (not deleting and child.completed_quantity == child.planned_quantity):
        return
    from services.stock_primitives import _acquire_order_write_lock

    if child.status == 'closed':
        portion = Decimal(str(child.completed_quantity or 0)) / Decimal(str(child.planned_quantity))
        for line in child.materials:
            allowed = _plan_quantity(Decimal(str(line.planned_qty)) * portion)
            if line.issued_qty - line.returned_qty > allowed + 1e-6:
                raise ValueError('子单净领超过实际完工份额，请先核对未完工用料并办理退料，避免母单重复领料')
    db.session.flush()
    parent, locked = _acquire_order_write_lock(
        WorkOrder, child.parent_work_order_id, ('released', 'in_progress'),
        [selectinload(WorkOrder.materials), selectinload(WorkOrder.child_work_orders)])
    if not locked or not parent.bom_snapshot:
        raise ValueError('母工单已完工、结案或冻结来源不完整，请先核对母工单')
    if deleting:
        db.session.delete(child)
        db.session.flush()
        db.session.expire(parent, ['child_work_orders'])
    _set_plan(parent, _candidates(parent))
