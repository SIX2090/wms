# -*- coding: utf-8 -*-
# 库存三账写入唯一入口（P2-3 收敛，2026-09-20）。
#
# INVENTORY_TRUTH.md §2.1：统一写总账、流水和库位账，避免分裂。
# 库位键沿用 location or warehouse。所有事务由调用方统一提交或回滚。
from __future__ import annotations

from services.inventory_reconciliation_precision import LEDGER_EPS, LEDGER_QUANTITY_DECIMALS

# CHECK 无法跨表，逐笔触发 SUM 代价过高。测试默认开启三账运行时断言，
# 生产默认关闭，全库恒等式另由 scripts/verify_inventory_identity.py 核对。


def _recorded_quantity_matches(actual, expected, *operands):
    """历史原量回冲仅容许二进制浮点表示误差。"""
    import math

    values = (actual, expected, *operands)
    if not all(math.isfinite(value) for value in values):
        return False
    tolerance = min(1e-9, 8 * max(math.ulp(value) for value in values))
    return abs(actual - expected) <= tolerance


def _reverse_recorded_adjustment_stock(adjustment):
    """已锁调整单的历史逐行原量回冲；普通两位交回既有业务。"""
    from decimal import Decimal, localcontext
    import math
    from sqlalchemy import update
    from core.settings import (allow_negative_location_stock,
                               allow_negative_stock,
                               location_management_enabled)
    from db import db
    from models import (AdjustmentOrder, LocationInventory, Material,
                        StockTransaction, Warehouse)
    from services.stock_primitives import (add_stock_transaction,
                                           resolve_inventory_warehouse_id)
    from utils import normalize_stock_quantity

    if type(adjustment) is not AdjustmentOrder:
        return False, '该单据不支持历史调整原量回冲'
    connection = db.session.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    db.session.refresh(adjustment, with_for_update=True)
    if adjustment.status != 'completed':
        return False, '调整单状态已变化，不能重复反提交'
    db.session.expire(adjustment, ['items'])
    items = list(adjustment.items)
    rows = (StockTransaction.query.filter_by(reference_type='adjustment', reference_id=adjustment.id)
            .order_by(StockTransaction.id).populate_existing().with_for_update().all())
    try:
        quantities = [float(item.quantity) for item in items] + [float(row.quantity) for row in rows]
    except (TypeError, ValueError, OverflowError):
        return False, '历史调整数量无效，无法安全回冲'
    if not all(math.isfinite(value) for value in quantities):
        return False, '历史调整数量无效，无法安全回冲'
    if all(_recorded_quantity_matches(value, normalize_stock_quantity(value)) for value in quantities):
        return None

    def net(values):
        with localcontext() as context:
            context.prec = 1000
            return float(sum((Decimal(str(value)) for value in values), Decimal(0)))

    phases = {'adjustment_in': ('in', 1), 'adjustment_out': ('out', -1),
              'revert_adjustment_in': ('in', -1), 'revert_adjustment_out': ('out', 1)}
    for row in rows:
        if row.transaction_type not in phases or float(row.quantity) * phases[row.transaction_type][1] < 0:
            return False, '历史调整流水阶段或方向无法证明，不能安全回冲'
    last_reverse = max((row.id for row in rows if row.transaction_type.startswith('revert_')), default=0)
    closed = {}
    for row in rows:
        if row.id <= last_reverse:
            if row.quantity and (row.warehouse_id is None or db.session.get(Warehouse, row.warehouse_id) is None):
                return False, '已闭合调整周期的原仓归属缺失，不能安全回冲'
            key = (row.material_id, row.warehouse_id, phases[row.transaction_type][0])
            closed.setdefault(key, []).append(float(row.quantity))
    if any(not _recorded_quantity_matches(net(values), 0, *values) for values in closed.values()):
        return False, '此前调整周期未准确回冲，不能与当前周期混抵'
    location_on = location_management_enabled()
    if location_on and any(value != 0 for values in closed.values() for value in values):
        return False, '闭合历史调整流水缺少逐库位原始来源，不能安全回冲'
    active = [row for row in rows if row.id > last_reverse and float(row.quantity) != 0]
    current = [item for item in items if float(item.quantity) != 0]
    if not current or not active:
        return False, '当前调整明细与原流水缺失，无法证明逐行回冲数量'
    warehouse_ids = {row.warehouse_id for row in active}
    if len(warehouse_ids) != 1 or None in warehouse_ids:
        return False, '历史调整原仓归属缺失或冲突，不能安全回冲'
    warehouse = db.session.get(Warehouse, next(iter(warehouse_ids)))
    if warehouse is None:
        return False, '历史调整原仓记录不存在，不能安全回冲'
    header_id = resolve_inventory_warehouse_id(adjustment.warehouse)
    if header_id is not None and header_id != warehouse.id:
        return False, '调整单头仓库与原流水归属冲突，不能安全回冲'
    grouped_items, grouped_rows = {}, {}
    for item in current:
        if item.material_id is None:
            return False, '历史调整明细缺少物料，不能安全回冲'
        grouped_items.setdefault(item.material_id, []).append(item)
    for row in active:
        grouped_rows.setdefault(row.material_id, []).append(row)
    if set(grouped_items) != set(grouped_rows):
        return False, '调整明细与原流水物料不一致，不能安全回冲'

    matches, material_state, warehouse_state, location_state = {}, {}, {}, {}
    ledger_inputs, other_positions = {}, {}
    use_original_path = header_id == warehouse.id
    for material_id in sorted(grouped_items):
        original = grouped_rows[material_id]
        lines = grouped_items[material_id]
        directions = {1 if float(item.quantity) > 0 else -1 for item in lines}
        if len(directions) != 1:
            # A net zero does not prove the original sequence or per-bin gross.
            return False, '历史同料混合方向缺少逐行原始来源，不能按净额回冲'
        direction = next(iter(directions))
        expected_phase = 'adjustment_in' if direction > 0 else 'adjustment_out'
        if any(row.transaction_type != expected_phase for row in original):
            return False, '历史调整流水与明细方向不一致，不能安全回冲'
        positions = {(item.location or '').strip() for item in lines}
        if location_on and '' in positions:
            return False, '历史调整原库位缺失，不能安全回冲'
        if location_on and len(positions) != 1:
            return False, '历史同料多库位缺少逐行流水归属，不能猜测分配回冲'

        def match_values(expected):
            available = list(original)
            paired = []
            for value in expected:
                found = next((row for row in available
                              if _recorded_quantity_matches(float(row.quantity), value)), None)
                if found is None:
                    return None
                available.remove(found)
                paired.append(found)
            return paired if not available else None

        raw_match = match_values([float(item.quantity) for item in lines])
        normalized_match = None
        if all(_recorded_quantity_matches(float(row.quantity), normalize_stock_quantity(float(row.quantity))) for row in original):
            normalized_match = match_values([normalize_stock_quantity(float(item.quantity)) for item in lines])
        if raw_match is None and normalized_match is None:
            return False, '历史调整数量与原流水无法逐行对应，不能用合计猜测回冲'
        use_original_path = use_original_path and normalized_match is not None
        chosen = raw_match if raw_match is not None else normalized_match
        matches.update((item.id, row) for item, row in zip(lines, chosen))
        material = (Material.query.filter_by(id=material_id).populate_existing().with_for_update().one_or_none())
        if material is None:
            return False, '历史调整物料不存在，不能安全回冲'
        ledger = (StockTransaction.query.filter_by(material_id=material_id)
                  .order_by(StockTransaction.id).populate_existing().with_for_update().all())
        try:
            before = float(material.stock)
            ledger_values = [float(row.quantity) for row in ledger]
        except (TypeError, ValueError, OverflowError):
            return False, '物料账面或流水数量无效，不能安全回冲'
        if not _recorded_quantity_matches(before, math.fsum(ledger_values), *ledger_values):
            return False, '物料总账与流水不一致，不能安全回冲'
        material_state[material_id] = (material, before)
        wh_values = [float(row.quantity) for row in ledger if row.warehouse_id == warehouse.id]
        available = math.fsum(wh_values)
        warehouse_state[material_id] = available
        ledger_inputs[material_id] = (ledger_values, wh_values)
        if location_on:
            locations = (LocationInventory.query.filter_by(material_id=material_id, warehouse_id=warehouse.id)
                         .order_by(LocationInventory.id).populate_existing().with_for_update().all())
            try:
                values = [float(row.quantity) for row in locations]
            except (TypeError, ValueError, OverflowError):
                return False, '历史调整库位数量无效，不能安全回冲'
            if not _recorded_quantity_matches(math.fsum(values), available, *values, *wh_values):
                return False, '历史调整原仓库位账与流水不一致，不能安全回冲'
            candidates = [row for row in locations if row.location == next(iter(positions))]
            if len(candidates) != 1:
                return False, '历史调整原库位记录缺失或重复，不能安全回冲'
            location_state[material_id] = (candidates[0], float(candidates[0].quantity))
            other_positions[material_id] = [float(row.quantity) for row in locations if row.id != candidates[0].id]

    plans = []
    planned_deltas = {}
    for item in current:
        source = matches[item.id]
        delta = -float(source.quantity)
        material, before = material_state[item.material_id]
        available = warehouse_state[item.material_id]
        after_wh = available + delta
        if (delta < 0 and after_wh < 0 and not _recorded_quantity_matches(after_wh, 0, available, delta)
                and not allow_negative_stock()):
            return False, '历史调整原仓库存不足，不能安全反提交'
        after = before + delta
        if (after == before or not _recorded_quantity_matches(after-before, delta, before, after)):
            return False, '历史调整原量超出总账Float可逆精度，不能安全回冲'
        if (delta < 0 and after < 0 and not _recorded_quantity_matches(after, 0, before, delta)
                and not allow_negative_stock()):
            return False, '全局库存不足，不能安全反提交历史调整'
        position, position_before, position_delta = None, None, None
        if location_on:
            position, position_before = location_state[item.material_id]
            position_after = position_before + delta
            if (position_after == position_before or
                    not _recorded_quantity_matches(position_after-position_before, delta, position_before, position_after)):
                return False, '历史调整原量超出库位Float可逆精度，不能安全回冲'
            if (delta < 0 and position_after < 0
                    and not _recorded_quantity_matches(position_after, 0, position_before, delta)
                    and not allow_negative_location_stock()):
                return False, '历史调整原库位库存不足，不能安全反提交'
            location_state[item.material_id] = (position, position_after)
            position_delta = delta
        plans.append((item, material, before, delta, position, position_before, position_delta,
                      'revert_adjustment_in' if source.transaction_type == 'adjustment_in' else 'revert_adjustment_out'))
        planned_deltas.setdefault(item.material_id, []).append(delta)
        material_state[item.material_id] = (material, after)
        warehouse_state[item.material_id] = after_wh
    for material_id, (_material, final_stock) in material_state.items():
        deltas = planned_deltas[material_id]
        all_values, wh_values = ledger_inputs[material_id]
        final_values = [*all_values, *deltas]
        if not _recorded_quantity_matches(final_stock, math.fsum(final_values), *final_values):
            return False, '逐行回冲累计超出总账Float可逆精度，不能安全回冲'
        if location_on:
            final_positions = [*other_positions[material_id], location_state[material_id][1]]
            final_wh_values = [*wh_values, *deltas]
            if not _recorded_quantity_matches(math.fsum(final_positions), math.fsum(final_wh_values),
                                              *final_positions, *final_wh_values):
                return False, '逐行回冲累计超出库位Float可逆精度，不能安全回冲'
    if use_original_path:
        return None
    # Plans retain the original line sequence and each signed gross movement.
    # No data is written until every line and every intermediate balance passes.
    for item, material, before, delta, position, position_before, position_delta, stage in plans:
        result = db.session.execute(update(Material).where(Material.id == material.id,
            Material.stock == before).values(stock=Material.stock + delta))
        if result.rowcount != 1:
            return False, '物料库存已变化，请回滚并刷新后重试'
        if position is not None:
            result = db.session.execute(update(LocationInventory).where(LocationInventory.id == position.id,
                LocationInventory.quantity == position_before).values(quantity=LocationInventory.quantity + position_delta))
            if result.rowcount != 1:
                return False, '库位库存已变化，请回滚并刷新后重试'
            db.session.expire(position, ['quantity'])
        add_stock_transaction(material, delta, stage, reference_type='adjustment', reference_id=adjustment.id, line=item,
                              warehouse=warehouse, location=warehouse.name, remark='历史调整逐行原量反提交')
        db.session.expire(material, ['stock'])
    db.session.flush()
    return True, ''


def _reverse_recorded_order_stock(order):
    """已锁完成单据的历史数量分支；普通两位返回None，交原业务路径。"""
    from decimal import Decimal, localcontext
    import math
    from sqlalchemy import update

    from core.settings import (allow_negative_location_stock,
                               allow_negative_stock,
                               location_management_enabled)
    from db import db
    from models import (AfterSaleOutOrder, InOrder, LocationInventory, Material,
                        OutOrder, ProductionRequisition, StockTransaction,
                        SubcontractIssue, SubcontractReceive, Warehouse)
    from services.stock_primitives import (_stock_location_from_warehouse,
                                           add_stock_transaction,
                                           resolve_inventory_warehouse_id)
    from utils import normalize_stock_quantity

    # Bind each real document class to its own proven producer/reversal stages.
    # A shared sign never authorizes another domain's transaction type.
    kinds = {
        InOrder: ('in_order', 1, {'in', 'add_in_item', 'adjust_in_item', 'delete_in_item'}, 'revert_in'),
        OutOrder: ('out_order', -1, {'out'}, 'revert_out'),
        ProductionRequisition: ('requisition', -1, {'requisition'}, 'revert_requisition'),
        AfterSaleOutOrder: ('after_sale_out_order', -1, {'after_sale_out'}, 'revert_after_sale_out'),
        SubcontractIssue: ('subcontract_issue', -1, {'subcontract_issue'}, 'revert_subcontract_issue'),
        SubcontractReceive: ('subcontract_receive', 1, {'subcontract_receive'}, 'revert_subcontract_receive'),
    }
    if type(order) not in kinds:
        return False, '该单据不支持历史数量逆向'
    source_type, sign, original_types, transaction_type = kinds[type(order)]
    connection = db.session.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    db.session.refresh(order, with_for_update=True)
    if order.status != 'completed':
        return False, '单据状态已变化，不能重复反提交'
    db.session.expire(order, ['items'])
    items = list(order.items)
    rows = (StockTransaction.query.filter_by(reference_type=source_type, reference_id=order.id)
            .populate_existing().with_for_update().all())
    try:
        raw = [float(item.quantity) for item in items] + [float(row.quantity) for row in rows]
    except (TypeError, ValueError, OverflowError):
        return False, '单据或原流水数量无效，无法安全回冲'
    if not all(math.isfinite(value) for value in raw):
        return False, '单据或原流水数量无效，无法安全回冲'
    if all(_recorded_quantity_matches(value, normalize_stock_quantity(value)) for value in raw):
        return None

    def _net(values):
        with localcontext() as context:
            context.prec = 1000
            return float(sum((Decimal(str(value)) for value in values), Decimal(0)))

    if any(row.transaction_type not in original_types | {transaction_type} for row in rows):
        return False, '历史单据流水阶段无法证明，无法安全回冲，请先人工核对'
    last_reversal = max((row.id for row in rows if row.transaction_type==transaction_type),default=0)
    closed = {}
    for row in rows:
        if row.id<=last_reversal:
            closed.setdefault((row.material_id,row.warehouse_id),[]).append(float(row.quantity))
    if any(not _recorded_quantity_matches(_net(values),0,*values) for values in closed.values()):
        return False, '此前完成周期未准确回退，不能与当前周期相抵，请先人工核对'
    rows = [row for row in rows if row.id>last_reversal]

    expected = {}
    normalized_expected = {}
    for item in items:
        if item.material_id is None or float(item.quantity) < 0:
            return False, '历史单据明细缺失物料或数量方向无效，无法安全回冲'
        expected.setdefault(item.material_id, []).append(sign * float(item.quantity))
        normalized_expected.setdefault(item.material_id, []).append(
            sign * normalize_stock_quantity(float(item.quantity)))
    grouped = {}
    for row in rows:
        grouped.setdefault(row.material_id, []).append(row)
    plans = []
    location_on = location_management_enabled()
    header_warehouse_id = resolve_inventory_warehouse_id(order.warehouse)
    normalized_compatible = all(_recorded_quantity_matches(float(row.quantity),
                                normalize_stock_quantity(float(row.quantity))) for row in rows)
    use_original_path = normalized_compatible
    for material_id in set(expected) | set(grouped):
        original = grouped.get(material_id, [])
        quantities = [float(row.quantity) for row in original]
        total = _net(quantities)
        matches_original = _recorded_quantity_matches(total, _net(expected.get(material_id, [])), *quantities)
        matches_normalized = (normalized_compatible and _recorded_quantity_matches(total,
                              _net(normalized_expected.get(material_id, [])), *quantities))
        use_original_path = use_original_path and matches_normalized
        if not matches_original and not matches_normalized:
            return False, '历史单据数量与已落流水净额不一致，无法安全回冲，请先人工核对'
        by_warehouse = {}
        for row in original:
            by_warehouse.setdefault(row.warehouse_id, []).append(row)
        active = [(warehouse_id, source, _net([float(row.quantity) for row in source]))
                  for warehouse_id, source in by_warehouse.items()]
        if location_on and any(_recorded_quantity_matches(group[2],0) for group in active):
            # 仓合计净零不证明各物理库位净零。原流水缺少行级物理键，
            # 不能跳过这种历史来源后让草稿删除抹去其最后可核对证据。
            return False, '历史净零仓的逐库位来源无法证明，不能安全回冲，请先人工核对'
        active = [group for group in active if not _recorded_quantity_matches(group[2], 0)]
        if not active:
            continue
        if len(active) != 1 or active[0][0] is None:
            return False, '历史单据原仓归属缺失或冲突，无法安全回冲，请先人工核对'
        warehouse_id, source, quantity = active[0]
        warehouse = db.session.get(Warehouse,warehouse_id)
        if warehouse is None:
            return False, '历史单据原仓记录不存在，无法安全回冲'
        if header_warehouse_id is not None and header_warehouse_id != warehouse_id:
            return False, '历史单据头仓库与原流水归属不一致，无法安全回冲，请先人工核对'
        if header_warehouse_id != warehouse_id:
            # 仓改名/头文本失效时只能走原FK能力，不能返回按旧文本选仓的路径。
            use_original_path = False
        material = (Material.query.filter_by(id=material_id).populate_existing()
                    .with_for_update().one_or_none())
        if material is None:
            return False, '历史单据物料不存在，无法安全回冲'
        ledger = (StockTransaction.query.filter_by(material_id=material_id)
                  .populate_existing().with_for_update().all())
        before = float(material.stock)
        ledger_values = [float(row.quantity) for row in ledger]
        if not _recorded_quantity_matches(before, math.fsum(ledger_values), *ledger_values):
            return False, '物料总账与流水账不一致，无法安全回冲，请先人工核对'
        warehouse_values = [float(row.quantity) for row in ledger if row.warehouse_id==warehouse_id]
        available = math.fsum(warehouse_values)
        after_warehouse = available - quantity
        if (quantity > 0 and after_warehouse < 0 and not _recorded_quantity_matches(after_warehouse, 0, available, quantity)
                and not allow_negative_stock()):
            return False, '历史单据原仓库存不足，无法安全反提交'
        delta = -quantity
        after = before + delta
        if (delta != 0 and after == before) or not _recorded_quantity_matches(after-before, delta, before, after):
            return False, '历史原数量超出总账Float可逆精度，无法安全回冲'
        if (delta < 0 and after < 0 and not _recorded_quantity_matches(after,0,before,delta)
                and not allow_negative_stock()):
            # 先保留上面的原仓约束，再保留deduct_stock_atomic的额外全局门槛。
            # 其他仓既存负数不能令本次扣减穿过总账零界，不据此调整其他仓。
            return False, '全局库存不足，无法安全反提交；请核对各仓及未归属库存'
        location_changes = []
        if location_on:
            locations = (LocationInventory.query.filter_by(material_id=material_id,warehouse_id=warehouse_id)
                         .populate_existing().with_for_update().all())
            values = [float(row.quantity) for row in locations]
            if not _recorded_quantity_matches(math.fsum(values),available,*values,*warehouse_values):
                return False, '历史原仓库位账与流水不一致，无法安全回冲，请先人工核对'
            explicit = (order.location or '').strip()
            by_location = {}
            for row in source:
                position = explicit or (row.location or '').strip()
                if not position:
                    return False, '历史单据原库位缺失，无法安全回冲'
                by_location.setdefault(position, []).append(float(row.quantity))
            for position, original_values in by_location.items():
                position_delta = -_net(original_values)
                if _recorded_quantity_matches(position_delta,0):
                    continue
                candidates = [row for row in locations if row.location==position]
                if len(candidates)!=1:
                    return False, '历史单据原库位记录缺失或重复，无法安全回冲'
                location = candidates[0]
                current = float(location.quantity)
                after_location = current + position_delta
                if ((position_delta != 0 and after_location == current)
                        or not _recorded_quantity_matches(after_location-current,position_delta,current,after_location)):
                    return False, '历史原数量超出库位Float可逆精度，无法安全回冲'
                if (position_delta<0 and after_location<0 and not _recorded_quantity_matches(after_location,0,current,position_delta)
                        and not allow_negative_location_stock()):
                    return False, '历史单据原库位库存不足，无法安全回冲'
                location_changes.append((location,current,position_delta))
            legacy_position = (order.location or '').strip() or (
                _stock_location_from_warehouse(order.warehouse) or '').strip()
            if any(location.location != legacy_position for location,_current,_delta in location_changes):
                # 仓编码/改名时旧入口的默认位可能与原流水保存的占位键不同。
                use_original_path = False
        # 原量反提只沿用已核实且与全部原流水一致的单一库位。历史仓名占位仍走原口径。
        movement_location = warehouse.name
        if len(location_changes) == 1:
            position = location_changes[0][0].location
            if all((row.location or '').strip() == position for row in source):
                movement_location = position
        plans.append((material,before,delta,warehouse,location_changes,movement_location))
    if location_on and any(value != 0 for values in closed.values() for value in values):
        # 普通入/出库流水的location保存仓名，不是带语义标记的原bin。
        # 闭合记录净零、当前单头或当前库位唯一都不证明旧的逐位净零。
        # 只允许逐条数量确为零的无物理增量记录；其余缺结构来源须核对。
        return False, '闭合历史流水缺少逐库位原始来源，不能安全回冲，请先人工核对'
    if use_original_path:
        # 历史明细高精度不等于库存实际高精度。只有已证明当时逐行规范
        # 落账且原仓/库位/数量均匹配，才交还既有逐行规范回退语义。
        return None
    # 全单先完成来源、位置和数量核验，任何拒绝都不能留下半张单的增量。
    for material,before,delta,warehouse,location_changes,movement_location in plans:
        result=db.session.execute(update(Material).where(Material.id==material.id,
            Material.stock==before).values(stock=Material.stock+delta))
        if result.rowcount!=1:
            return False, '物料库存已变化，请回滚并刷新后重试'
        for location,current,position_delta in location_changes:
            result=db.session.execute(update(LocationInventory).where(LocationInventory.id==location.id,
                LocationInventory.quantity==current).values(quantity=LocationInventory.quantity+position_delta))
            if result.rowcount!=1:
                return False, '库位库存已变化，请回滚并刷新后重试'
            db.session.expire(location,['quantity'])
        add_stock_transaction(material,delta,transaction_type,reference_type=source_type, line=order,
            reference_id=order.id,warehouse=warehouse,location=movement_location,remark='历史原数量反提交')
        db.session.expire(material,['stock'])
    db.session.flush()
    return True, ''


def _reverse_recorded_opening_stock(line):
    """仅供既有期初逆向入口使用；已落原数量不再量化，失败由调用方回滚。"""
    from decimal import Decimal, localcontext
    import math
    from sqlalchemy import update

    from core.settings import (allow_negative_location_stock,
                               location_management_enabled)
    from db import db
    from models import LocationInventory, Material, StockTransaction, Warehouse
    from services.stock_primitives import _opening_stock_line_transaction_ids

    # 分类本身取得 SQLite 短写锁或刷新调用方已有事务，不能跨事务复用证明。
    transaction_ids, error = _opening_stock_line_transaction_ids(line)
    if error:
        return False, error
    rows = (StockTransaction.query.filter(StockTransaction.id.in_(transaction_ids))
            .populate_existing().with_for_update().all()) if transaction_ids else []
    if len(rows) != len(transaction_ids) or any(
            row.reference_type != 'opening_stock' or row.reference_id != line.id
            or row.material_id != line.material_id for row in rows):
        return False, '期初流水来源已变化，无法安全回冲，请刷新核对后重试'
    try:
        quantity = float(line.quantity)
        recorded = [float(row.quantity) for row in rows]
        if not all(math.isfinite(value) for value in (quantity, *recorded)):
            raise ValueError('nonfinite')
        with localcontext() as context:
            context.prec = 1000
            net = float(sum((Decimal(str(value)) for value in recorded), Decimal(0)))
    except (TypeError, ValueError, OverflowError):
        return False, '期初数量或流水包含无效数值，无法安全回冲'
    if not _recorded_quantity_matches(net, quantity, *recorded):
        return False, '期初数量与已落流水净额不一致，无法安全回冲，请先人工核对'
    if not rows and quantity == 0:
        return True, ''
    warehouse_id = line.warehouse_id
    location_on = location_management_enabled()
    if ((warehouse_id is None and location_on)
            or (warehouse_id is not None and db.session.get(Warehouse, warehouse_id) is None)
            or any(row.warehouse_id != warehouse_id for row in rows)):
        return False, '期初原仓库归属缺失或冲突，无法安全回冲，请先人工核对'
    material = (Material.query.filter_by(id=line.material_id)
                .populate_existing().with_for_update().one_or_none())
    if material is None:
        return False, '期初物料不存在，无法安全回冲'
    all_rows = (StockTransaction.query.filter_by(material_id=material.id)
                .populate_existing().with_for_update().all())
    try:
        before = float(material.stock)
        ledger_values = [float(row.quantity) for row in all_rows]
        ledger_total = math.fsum(ledger_values)
    except (TypeError, ValueError, OverflowError):
        return False, '库存账包含无效数值，无法安全回冲'
    if not _recorded_quantity_matches(before, ledger_total, *ledger_values):
        return False, '物料总账与流水账不一致，无法安全回冲，请先人工核对'
    changes = []
    if location_on:
        # 显式库位是不可改的期初行字段；空库位只接受原流水保存的占位键。
        # 不按现在的仓库名称、默认仓库或其他库位余额推测历史物理位置。
        positions = {}
        explicit_location = (line.location or '').strip()
        for row in rows:
            location = explicit_location or (row.location or '').strip()
            if not location:
                return False, '期初原库位缺失，无法安全回冲，请先人工核对'
            positions.setdefault(location, []).append(float(row.quantity))
        locations = (LocationInventory.query.filter_by(material_id=material.id, warehouse_id=warehouse_id)
                     .populate_existing().with_for_update().all())
        try:
            location_values = [float(row.quantity) for row in locations]
            warehouse_total = math.fsum(location_values)
            transaction_total = math.fsum(float(row.quantity) for row in all_rows
                                          if row.warehouse_id == warehouse_id)
        except (TypeError, ValueError, OverflowError):
            return False, '库位账包含无效数值，无法安全回冲'
        if not _recorded_quantity_matches(warehouse_total, transaction_total,
                                          *location_values, *ledger_values):
            return False, '期初库位账与总账或原仓流水不一致，无法安全回冲，请先人工核对'
        for location, values in positions.items():
            matches = [row for row in locations if row.warehouse_id == warehouse_id
                       and row.location == location]
            if len(matches) != 1:
                return False, '期初原库位记录缺失或重复，无法安全回冲，请先人工核对'
            current = float(matches[0].quantity)
            with localcontext() as context:
                context.prec = 1000
                delta = -float(sum((Decimal(str(value)) for value in values), Decimal(0)))
            after = current + delta
            if ((delta != 0 and after == current)
                    or not _recorded_quantity_matches(after - current, delta, current, after)):
                return False, '期初原数量超出当前库位 Float 可逆精度，无法安全回冲'
            if (delta < 0 and after < 0 and not _recorded_quantity_matches(after, 0, current, delta)
                    and not allow_negative_location_stock()):
                return False, '期初原库位库存不足，无法安全回冲'
            changes.append((matches[0], current, delta))
    after = before - net
    if ((net != 0 and after == before)
            or not _recorded_quantity_matches(before - after, net, before, after)):
        return False, '期初原数量超出当前总账 Float 可逆精度，无法安全回冲'
    result = db.session.execute(update(Material).where(
        Material.id == material.id, Material.stock == before).values(stock=Material.stock - net))
    if result.rowcount != 1:
        return False, '物料库存已变化，请刷新核对后重试'
    for location, current, delta in changes:
        result = db.session.execute(update(LocationInventory).where(
            LocationInventory.id == location.id, LocationInventory.quantity == current
        ).values(quantity=LocationInventory.quantity + delta))
        if result.rowcount != 1:
            return False, '库位库存已变化，请刷新核对后重试'
        db.session.expire(location, ['quantity'])
    if rows:
        from services.stock_trace import _delete_opening_movements
        count = _delete_opening_movements(transaction_ids)
        if count != len(transaction_ids):
            return False, '期初流水已变化，请回滚后重新核对'
    db.session.expire(material, ['stock'])
    return True, ''


def three_ledger_guard_enabled() -> bool:
    """三账运行时校验开关。

    取值优先级：环境变量 WMS_THREE_LEDGER_ASSERT > 运行环境推断。
      - 1/true/yes/on/strict → 开
      - 0/false/no/off       → 关（生产默认走这条）
      - 未设置：pytest 或 Flask TESTING 下开，生产关
    """
    import os

    env = (os.environ.get('WMS_THREE_LEDGER_ASSERT') or '').strip().lower()
    if env in ('1', 'true', 'yes', 'on', 'strict'):
        return True
    if env in ('0', 'false', 'no', 'off'):
        return False
    if os.environ.get('PYTEST_CURRENT_TEST'):
        return True
    try:
        from flask import current_app
        return bool(current_app.config.get('TESTING'))
    except Exception:
        return False


def three_ledger_guard_strict() -> bool:
    """是否把恒等式不成立视为致命错误（抛 AssertionError）。

    只有显式 WMS_THREE_LEDGER_ASSERT=strict 才抛。默认即便开启也只告警——
    存量脏数据未知，不能让一条对不上账的历史行把正常业务写挂。
    """
    import os

    return (os.environ.get('WMS_THREE_LEDGER_ASSERT') or '').strip().lower() == 'strict'


def verify_material_three_ledgers(material) -> tuple[bool, dict]:
    """校验单个物料的三账恒等式：① == Σ③；开启库位管理时还要求 ① == Σ②。

    返回 (是否成立, 明细 dict)。明细含 one/two/three/location_on，便于告警
    与测试定位是哪一层的账先歪了。

    注意：读的是**当前 session/库里的真实值**，不是 ORM 实例的缓存值
    （入口内部 expire 过 Material.stock，直接读实例会拿到旧值）。
    """
    from math import fsum
    from core.settings import location_management_enabled
    from db import db
    from models import LocationInventory, Material
    from services.stock_deduction import _read_material_and_movements

    mid = getattr(material, 'id', material)
    mat = db.session.get(Material, mid)
    location_on = location_management_enabled()
    one, three = _read_material_and_movements(mat, mid, location_on)
    two = None
    if location_on:
        two = fsum(r.quantity or 0 for r in LocationInventory.query.filter_by(material_id=mid).all())
    ok = abs(one - three) <= LEDGER_EPS
    if location_on and two is not None:
        ok = ok and abs(one - two) <= LEDGER_EPS
    return ok, {'one': one, 'two': two, 'three': three, 'location_on': location_on}


def find_location_ledger_mismatches(tolerance=LEDGER_EPS, limit=20):
    """开启库位管理前的防爆前置校验（F2.10 ①，审计报告 §1.3）。

    「库位管理」是**高危开关**：开启后 `get_warehouse_stock_quantities` 由按流水
    `location` 聚合切换为按 `LocationInventory` 聚合。若库位账（②）与流水账（③）
    不一致（典型：历史库位账为空），开启后库存查询/报表/手机端会大面积显示 0、
    出库被拒、存量单据调整/调拨完成失败。故由 0→1 前必须先跑本判据。

    判据与 `scripts/verify_inventory_identity.py` 的**硬失败维度**对齐（只读）：
      - 仓级 ②≠③：逐 (material_id, warehouse_id) 比对库位账净额与流水净额；
        `warehouse_id IS NULL` 的历史行**不猜归属**、跳过（与脚本 UNATTRIBUTED 桶一致）；
      - 物料级 ①≠Σ②：仅对**存在库位账行**的物料判——库位账整体为空是"关库位管理"
        的预期状态，与脚本 `find_mismatches`（`location_rows > 0` 才判）同口径。

    返回不一致清单（每条 dict，最多 limit 条）；空列表表示可以安全开启。
    只读，不写任何账。
    """
    import sqlalchemy as sa

    from db import db
    from models import LocationInventory, Material, StockTransaction

    loc_rows = (db.session.query(
                    LocationInventory.material_id,
                    LocationInventory.warehouse_id,
                    sa.func.sum(LocationInventory.quantity))
                .group_by(LocationInventory.material_id,
                          LocationInventory.warehouse_id).all())
    txn_rows = (db.session.query(
                    StockTransaction.material_id,
                    StockTransaction.warehouse_id,
                    sa.func.sum(StockTransaction.quantity))
                .group_by(StockTransaction.material_id,
                          StockTransaction.warehouse_id).all())
    codes = dict(db.session.query(Material.id, Material.code).all())
    ledger = {mid: float(stock or 0)
              for mid, stock in db.session.query(Material.id, Material.stock).all()}

    loc_by_key = {(mid, wid): float(qty or 0) for mid, wid, qty in loc_rows}
    txn_by_key = {(mid, wid): float(qty or 0) for mid, wid, qty in txn_rows}

    findings = []
    # 仓级 ②≠③：遍历两边的并集（仅出现在流水侧、库位账缺行的仓也必须判出来）
    for key in sorted(set(loc_by_key) | set(txn_by_key), key=lambda k: (str(k[0]), str(k[1]))):
        mid, wid = key
        if wid is None:
            continue  # 未归属历史行不猜归属
        loc_q = loc_by_key.get(key, 0.0)
        txn_q = txn_by_key.get(key, 0.0)
        if abs(loc_q - txn_q) > tolerance:
            findings.append({
                "dimension": "wh_location_vs_txn", "material_id": mid,
                "code": codes.get(mid, ""), "warehouse_id": wid,
                "location": round(loc_q, LEDGER_QUANTITY_DECIMALS),
                "txn": round(txn_q, LEDGER_QUANTITY_DECIMALS),
                "delta": round(loc_q - txn_q, LEDGER_QUANTITY_DECIMALS)})
    # 物料级 ①≠Σ②：仅对存在库位账行的物料判
    loc_total_by_mid = {}
    for (mid, _wid), q in loc_by_key.items():
        loc_total_by_mid[mid] = loc_total_by_mid.get(mid, 0.0) + q
    for mid, loc_total in loc_total_by_mid.items():
        one = ledger.get(mid, 0.0)
        if abs(one - loc_total) > tolerance:
            findings.append({
                "dimension": "ledger_vs_location", "material_id": mid,
                "code": codes.get(mid, ""), "warehouse_id": None,
                "location": round(loc_total, LEDGER_QUANTITY_DECIMALS),
                "txn": round(one, LEDGER_QUANTITY_DECIMALS),
                "delta": round(one - loc_total, LEDGER_QUANTITY_DECIMALS)})
    return findings[:limit]


def guard_three_ledgers(material) -> bool:
    """入口内调用的三账守卫：开了才校验，默认只告警、不阻断。

    - 未开启：直接返回 True（生产零成本，只有一次环境变量读取）。
    - 开启且恒等式不成立：logger.error 记明细；strict 模式下抛 AssertionError
      （供专项测试证明"这套校验真能抓到分叉"）。
    """
    if not three_ledger_guard_enabled():
        return True
    ok, detail = verify_material_three_ledgers(material)
    if ok:
        return True
    mid = getattr(material, 'id', material)
    msg = (f'三账恒等式不成立 material_id={mid}：'
           f"①={detail['one']} ②={detail['two']} ③Σ={detail['three']} "
           f"(location_on={detail['location_on']})")
    try:
        from flask import current_app
        current_app.logger.error(msg)
    except Exception:
        pass
    if three_ledger_guard_strict():
        raise AssertionError(msg)
    return False


def prepare_in_order_revert_stock(order):
    """核验入库单常规反提交的原仓库归属与仓级可用库存（只读，绝不改写已过账流水）。

    规则（BUG-2026-12-22-017）：
    - 仅取本单最后一次 revert_in 之后的有效过账周期流水（in/add_in_item/adjust_in_item/delete_in_item）；
    - 若有效过账周期涉及多个不同 warehouse_id，或单据头显式仓库与唯一有效流水仓库 ID 冲突，拒绝自动动账；
    - 若有效过账周期有唯一 warehouse_id，直接沿用该现行 Warehouse（兼容仓库改名）；
    - 若有效过账周期缺 warehouse_id，回退单据头严格解析的仓库；仅本单缺归属时
      get_warehouse_stock_quantities 已通过来源单据自动归入本仓，无需原地修改流水；
    - 禁止因存在无关历史未归属流水而放宽预检；仅全系统纯未归属（_material_stock_unattributed，
      BUG-2026-08-18-002）或老数据无有效仓库（BUG-2026-08-17-002）保留既定兜底。

    返回：(ok, error_msg, revert_warehouse)。
    """
    from core.settings import allow_negative_stock
    from db import db
    from models import StockTransaction, Warehouse
    from services.stock_primitives import (
        _material_stock_unattributed, get_warehouse_stock_quantities,
    )
    from services.warehouse_identity import resolve_warehouse_text
    from utils import is_stock_sufficient, normalize_stock_quantity

    rows = (
        StockTransaction.query
        .filter_by(reference_type='in_order', reference_id=order.id)
        .order_by(StockTransaction.id)
        .all()
    )
    last_revert_idx = -1
    for idx, row in enumerate(rows):
        if row.transaction_type == 'revert_in':
            last_revert_idx = idx
    active_rows = [
        row for row in rows[last_revert_idx + 1:]
        if row.transaction_type in ('in', 'add_in_item', 'adjust_in_item', 'delete_in_item')
    ]
    active_wh_ids = {row.warehouse_id for row in active_rows if row.warehouse_id is not None}

    wh_key = (order.warehouse or '').strip()
    header_wh = resolve_warehouse_text(wh_key, strict=True) if wh_key else None

    if len(active_wh_ids) > 1:
        return False, '该入库单有效过账周期涉及多个仓库归属，请先人工核对', None
    if len(active_wh_ids) == 1:
        recorded_wh = db.session.get(Warehouse, next(iter(active_wh_ids)))
        if recorded_wh is None:
            return False, '该入库单有效过账周期的原仓库记录缺失，请先人工核对', None
        if header_wh is not None and header_wh.id != recorded_wh.id:
            return False, '该入库单单据仓库与有效过账流水仓库不一致（且单据仓库存不足以安全回冲），请先人工核对', None
        wh_obj = recorded_wh
    else:
        wh_obj = header_wh

    if allow_negative_stock():
        return True, '', wh_obj

    warehouse_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj is not None else {}
    # BUG-2026-10-17-013-F01：同单多行同物料按物料合计校验。
    required_by_material = {}
    material_by_id = {}
    for item in order.items:
        required_by_material[item.material_id] = (
            required_by_material.get(item.material_id, 0)
            + normalize_stock_quantity(item.quantity or 0)
        )
        material_by_id[item.material_id] = item.material

    for material_id, quantity in required_by_material.items():
        if quantity <= 0:
            continue
        material = material_by_id.get(material_id)
        if wh_obj is not None:
            current_stock = warehouse_stock.get(material_id, 0)
            if not is_stock_sufficient(current_stock, quantity) and _material_stock_unattributed(material_id):
                # stock-truth:reason=仓库级聚合查不到且库存全部为历史未归属流水时回退全局总账（BUG-2026-08-18-002 登记的兼容兜底）
                current_stock = material.stock if material else 0
        else:
            # stock-truth:reason=老数据无仓库或仓库解析失败时回退全局总账（BUG-2026-08-17-002 登记的兼容兜底，与 deduct_stock 口径一致）
            current_stock = material.stock if material else 0
        if not is_stock_sufficient(current_stock, quantity):
            return False, f'物料 {material.code if material else "-"} 库存不足，不能反提交', wh_obj

    return True, '', wh_obj


def apply_stock_delta(material, delta, *, transaction_type, reference_type=None, line=None,
                      reference_id=None, remark='', warehouse=None, location=None, operator_id=None):
    """库存三账（①总账 + ③流水 + ②库位账）写入唯一入口。

    参数：
        material: Material 对象（add/deduct 均从它取 id 与实例）。
        delta: 有符号数量；>0 入库（add_stock），<0 出库（deduct_stock_atomic），
            ==0 不写任何账、直接成功（与存量调用点 quantity==0 跳过的口径一致）。
        transaction_type: 流水类型（必传；原样写入 StockTransaction）。
        warehouse: 仓库（str 或 Warehouse 对象，原样透传底层原语）。
        location: 行级库位；缺省时库位键回退 warehouse（既有定式逐字沿用）。
    返回：(是否成功, 错误信息)。失败时调用方负责 db.session.rollback()。
    """
    from core.settings import location_management_enabled
    from services.stock_primitives import (_stock_location_from_warehouse,
                                           add_stock, deduct_stock_atomic,
                                           update_location_inventory)

    # 普通出入库使用字符串，不依赖人工维护模块。
    if not isinstance(transaction_type, str):
        from services.stock_maintenance import StockMaintenance, _merge_stock_facts
        if any(v is not None for v in (warehouse, location, operator_id, reference_type)) or remark:
            return False, '库存维护不能混用收发参数'
        from db import db
        from models import LocationInventory, Material, OpeningStock, StockTransaction
        if transaction_type is StockMaintenance.RESET:
            if material is not None or delta != 0 or reference_id is not None:
                return False, '清空参数不符'
            if any(model.query.first() is not None for model in (OpeningStock, LocationInventory, StockTransaction)):
                return False, '期初、库位或库存流水尚未清空'
            return True, Material.query.update({Material.stock: 0}, synchronize_session='fetch')
        source = db.session.get(Material, reference_id) if transaction_type is StockMaintenance.MERGE and reference_id else None
        if (not source or not material
                or source.id == material.id or delta != float(source.stock or 0)):
            return False, '合并来源或余量不符'
        moved = _merge_stock_facts(material, source)
        material.stock = float(material.stock or 0) + delta
        return True, moved
    if not material:
        return False, '物料不存在'
    delta = delta or 0
    # 仅核对过的原单行可按历史量过账。沿用底层精确增量选项，不开放请求开关。
    # 不接受请求传递精度开关。历史冲回仍按已落流水净额处理。
    quantity_options = {}
    if reference_id and (transaction_type, reference_type) in (('out', 'out_order'), ('in', 'in_order')):
        from utils import normalize_stock_quantity
        if abs(delta) != normalize_stock_quantity(abs(delta)):
            from db import db
            from models import InOrder, OutOrder
            from services.sales_report_analytics import sales_quantity
            outbound = reference_type == 'out_order'
            order = db.session.get(OutOrder if outbound else InOrder, reference_id)
            if order and not outbound and order.business_type == '采购入库' and delta > 0:
                matches = [row for row in order.items if row.material_id == material.id and row.quantity == delta]
                if matches and any(row.source_purchase_order_item_id for row in matches):
                    for row in matches:
                        source = row.source_purchase_order_item
                        if (not source or source.material_id != material.id or source.quantity != source.received_quantity
                                or sales_quantity(delta) != delta or delta > source.quantity
                                or source.quantity == normalize_stock_quantity(source.quantity)
                                or round(source.quantity - delta, 4) != normalize_stock_quantity(source.quantity - delta)):
                            return False, '采购历史余量与来源不符，请先核对原单'
                    quantity_options['_sales_source'] = True
            if order and order.business_type == ('销售出库' if outbound else '销售退货入库'):
                matches = [row for row in order.items if row.material_id == material.id and row.quantity == abs(delta)]
                if outbound:
                    sourced = [row for row in matches if row.source_sales_order_item_id or order.source_sales_order_id]
                else:
                    from services.sales_returns import sales_return_links
                    linked = {link.target_item_id for link in sales_return_links(order)}
                    sourced = [row for row in matches if row.id in linked]
                if (sourced or not outbound) and (not matches or len(sourced) != len(matches)):
                    return False, '销售明细来源不完整，请从原单重新下推'
                if sourced:
                    if sales_quantity(delta) != delta or (delta < 0) != outbound:
                        return False, '销售来源数量方向错误或超过四位小数'
                    quantity_options['_sales_source'] = True
    if reference_id and transaction_type == reference_type == 'requisition' and delta < 0:
        from utils import normalize_stock_quantity
        if abs(delta) != normalize_stock_quantity(abs(delta)):
            from db import db
            from models import ProductionRequisition
            original = db.session.get(ProductionRequisition, reference_id)
            if (not original or delta != round(delta, 4) or not any(
                    row.material_id == material.id and row.quantity == -delta for row in original.items)):
                return False, '领料数量与原单不符，请重新核对'
            quantity_options['_sales_source'] = True
    movement_options = {'operator_id': operator_id, 'line': line}
    movement_options.update(quantity_options)
    locations_enabled = location_management_enabled()
    if locations_enabled and (location or '').strip():
        movement_options['location'] = location.strip()
    if delta > 0:
        ok, err = add_stock(
            material, delta,
            transaction_type=transaction_type,
            reference_type=reference_type,
            reference_id=reference_id,
            remark=remark,
            warehouse=warehouse,
            **movement_options,
        )
        if not ok:
            return False, err or '库存增加失败'
    elif delta < 0:
        ok, err, _mat = deduct_stock_atomic(
            material.id, abs(delta),
            transaction_type=transaction_type,
            reference_type=reference_type,
            reference_id=reference_id,
            remark=remark,
            warehouse=warehouse,
            **movement_options,
        )
        if not ok:
            return False, err
    else:
        return True, ''

    # ②库位账同步：仅在开启库位管理时写；delta 同号（入正出负），
    # update_location_inventory 内部按正负自动分发 add/deduct 原语。
    if locations_enabled:
        loc_key = (location or '').strip() or (_stock_location_from_warehouse(warehouse) or '')
        if loc_key:
            loc_ok, loc_err = update_location_inventory(
                material, loc_key, delta, warehouse=warehouse, **quantity_options)
            if not loc_ok:
                return False, loc_err or '库位库存更新失败'
    # P2b：写入后立刻校验三账恒等式（开关默认生产关 / 测试开，只告警不阻断）。
    # 只挂在入/出库入口：调拨（①不动、③双向净 0）与建账（①由调用方在入口外改）
    # 的恒等式都依赖入口之外的动作，在入口内校验会产生**误报窗口**
    # （调用方还没改①就先调入口），故不挂。这两条路径由
    # tests/test_p1_7_* 的判据与 scripts/verify_inventory_identity.py 守着。
    guard_three_ledgers(material)
    return True, ''


def _transfer_quantity_net(quantities):
    """调拨历史数量仅做十进制求和，不逐行或按总和量化。"""
    from decimal import Decimal, localcontext

    with localcontext() as context:
        context.prec = 1000
        return float(sum((Decimal(str(value)) for value in quantities), Decimal(0)))


def _recorded_transfer_phases(rows, location_on):
    """仅凭逐对流水、显式仓位和方向交换核验历史阶段；不猜操作边界。"""
    from db import db
    from models import Warehouse
    from utils import normalize_stock_quantity

    if len(rows) % 2 or not rows:
        return None, '历史调拨双腿流水不完整，无法安全回冲'
    # 调拨完成和反提交的类型相同。仅按显式仓FK、原库位及逐对异号腿
    # 识别交替方向，不能把某种transaction_type当作last_reversal。
    phases = []
    for offset in range(0, len(rows), 2):
        outgoing, incoming = rows[offset:offset + 2]
        quantity = -float(outgoing.quantity)
        if ((outgoing.transaction_type, incoming.transaction_type) not in (
                ('transfer_out', 'transfer_in'),
                ('revert_transfer_in', 'revert_transfer_out'),
            )
                or outgoing.material_id != incoming.material_id or quantity <= 0
                or not _recorded_quantity_matches(quantity, float(incoming.quantity))):
            return None, '历史调拨逐对流水不一致，无法安全回冲'
        warehouses = (outgoing.warehouse_id, incoming.warehouse_id)
        positions = ((outgoing.location or '').strip(), (incoming.location or '').strip())
        keys = tuple((warehouse_id, position if location_on else '')
                     for warehouse_id, position in zip(warehouses, positions))
        if (None in warehouses or keys[0] == keys[1]
                or (location_on and not all(positions))
                or any(db.session.get(Warehouse, warehouse_id) is None for warehouse_id in warehouses)):
            return None, '历史调拨原仓或原库位方向无法证明，请先人工核对'
        if not phases or phases[-1][0] != keys:
            phases.append((keys, []))
        phases[-1][1].extend((outgoing, incoming))
    for index in range(0, len(phases) - len(phases) % 2, 2):
        if phases[index + 1][0] != tuple(reversed(phases[index][0])):
            return None, '此前调拨周期的原仓库位不能证明互逆，请先人工核对'
        closed = {}
        for row in phases[index][1] + phases[index + 1][1]:
            key = (row.material_id, row.warehouse_id,
                   (row.location or '').strip() if location_on else '')
            closed.setdefault(key, []).append(float(row.quantity))
        if any(not _recorded_quantity_matches(_transfer_quantity_net(group), 0, *group) for group in closed.values()):
            return None, '此前调拨完成周期未准确回退，不能与当前周期相抵，请先人工核对'
        if location_on:
            # 原流水净零仍可能是“两行1.005”被“一行2.01”合并冲回；
            # 位原语逐行规范后留下0.01，不能将该闭合周期当作物理零增量。
            for group in closed.values():
                normalized = [normalize_stock_quantity(value) for value in group]
                if not _recorded_quantity_matches(_transfer_quantity_net(normalized), 0, *normalized):
                    return None, '此前调拨逐腿规范数量未闭合，原库位落账需人工核对'
    return phases, ''


def _check_recorded_transfer_completion(transfer):
    """历史高精度旧周期不能与新完成混合成不可证明的方向。"""
    import math
    from core.settings import location_management_enabled
    from models import StockTransaction
    from services.stock_primitives import resolve_inventory_warehouse_id
    from utils import normalize_stock_quantity

    rows = (StockTransaction.query.filter_by(reference_type='transfer', reference_id=transfer.id)
            .populate_existing().with_for_update().order_by(StockTransaction.id).all())
    try:
        values = [float(row.quantity) for row in rows]
    except (TypeError, ValueError, OverflowError):
        return False, '历史调拨流水数量无效，无法安全重新完成'
    if not all(math.isfinite(value) for value in values):
        return False, '历史调拨流水数量无效，无法安全重新完成'
    if all(_recorded_quantity_matches(value, normalize_stock_quantity(value)) for value in values):
        return True, ''
    location_on = location_management_enabled()
    phases, error = _recorded_transfer_phases(rows, location_on)
    if phases is None:
        return False, error
    keys = ((resolve_inventory_warehouse_id(transfer.from_warehouse),
             (transfer.from_location or '').strip() if location_on else ''),
            (resolve_inventory_warehouse_id(transfer.to_warehouse),
             (transfer.to_location or '').strip() if location_on else ''))
    if (len(phases) % 2 or (phases[-1][0] == keys
            and any(normalize_stock_quantity(item.quantity) > 0 for item in transfer.items))):
        return False, '高精度历史调拨周期未闭合或本次方向与上次反提交无法区分，请先人工核对再完成'
    return True, ''


def _reverse_recorded_transfer_stock(transfer):
    """已锁调拨单的历史精度回冲；普通两位继续走既有路径。"""
    import math
    from sqlalchemy import update
    from core.settings import (allow_negative_location_stock,
                               location_management_enabled)
    from db import db
    from models import (LocationInventory, Material, StockTransaction,
                        TransferOrder, Warehouse)
    from services.stock_primitives import (add_stock_transaction,
                                           resolve_inventory_warehouse_id)
    from utils import normalize_stock_quantity

    if type(transfer) is not TransferOrder:
        return False, '该单据不支持调拨历史数量逆向'
    connection = db.session.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    db.session.refresh(transfer, with_for_update=True)
    if transfer.status != 'completed':
        return False, '调拨状态已变化，不能重复反提交'
    db.session.expire(transfer, ['items'])
    items = list(transfer.items)
    rows = (StockTransaction.query.filter_by(reference_type='transfer', reference_id=transfer.id)
            .populate_existing().with_for_update().order_by(StockTransaction.id).all())
    try:
        values = [float(item.quantity) for item in items] + [float(row.quantity) for row in rows]
    except (TypeError, ValueError, OverflowError):
        return False, '调拨明细或流水数量无效，无法安全回冲'
    if not all(math.isfinite(value) for value in values):
        return False, '调拨明细或流水数量无效，无法安全回冲'
    if all(_recorded_quantity_matches(value, normalize_stock_quantity(value)) for value in values):
        return None
    if not rows and items and all(normalize_stock_quantity(item.quantity) == 0 for item in items):
        # 新完成逐行规范为零时不写任何库存腿；反提交同样是无增量操作。
        return None

    from_id = resolve_inventory_warehouse_id(transfer.from_warehouse)
    to_id = resolve_inventory_warehouse_id(transfer.to_warehouse)
    if from_id is None or to_id is None:
        return False, '历史调拨原仓归属无法证明，请先人工核对'
    location_on = location_management_enabled()
    source_bin = (transfer.from_location or '').strip()
    target_bin = (transfer.to_location or '').strip()
    if from_id == to_id and (not location_on or not source_bin or source_bin == target_bin):
        return False, '历史调拨方向无法证明，请先人工核对'
    phases, error = _recorded_transfer_phases(rows, location_on)
    if phases is None:
        return False, error
    if len(phases) % 2 == 0 and all(normalize_stock_quantity(item.quantity) == 0 for item in items):
        return None
    current_keys = ((from_id, source_bin if location_on else ''),
                    (to_id, target_bin if location_on else ''))
    if len(phases) % 2 != 1 or phases[-1][0] != current_keys:
        return False, '历史调拨当前完成周期无法证明，请先人工核对'
    active = phases[-1][1]
    expected, normalized, actual = {}, {}, {}
    for item in items:
        if item.material_id is None or float(item.quantity) < 0:
            return False, '历史调拨明细缺失物料或数量方向无效'
        expected.setdefault(item.material_id, []).append(float(item.quantity))
        normalized.setdefault(item.material_id, []).append(normalize_stock_quantity(float(item.quantity)))
    for row in active:
        if row.transaction_type in ('transfer_out', 'revert_transfer_in'):
            actual.setdefault(row.material_id, []).append(-float(row.quantity))
        if location_on:
            position = source_bin if row.transaction_type in ('transfer_out', 'revert_transfer_in') else target_bin
            if not position or (row.location or '').strip() != position:
                return False, '历史调拨当前原库位与单据不一致，请先人工核对'
    normalized_path = True
    for material_id in set(expected) | set(actual):
        total = _transfer_quantity_net(actual.get(material_id, []))
        original_match = _recorded_quantity_matches(total, _transfer_quantity_net(expected.get(material_id, [])))
        normalized_current = all(_recorded_quantity_matches(float(row.quantity), normalize_stock_quantity(
            float(row.quantity))) for row in active if row.material_id == material_id)
        normalized_match = (normalized_current and _recorded_quantity_matches(
            total, _transfer_quantity_net(normalized.get(material_id, []))))
        if not original_match and not normalized_match:
            return False, '历史调拨明细与当前已落数量不一致，请先人工核对'
        normalized_path = normalized_path and normalized_match
    if location_on and any(not _recorded_quantity_matches(float(row.quantity),
            normalize_stock_quantity(float(row.quantity))) for row in active):
        # 两个旧raw调拨可在同仓不同bin中抵消规范误差，使仓级总量相等；
        # 仓合计、当前位存在或唯一都不能证明某个位当时按raw落账。
        # 旧流水没有逐bin原量落账凭据，须在任何DML前保守拒绝。
        return False, '历史调拨原库位缺少逐库位原数量落账证明，请先人工核对'
    plans = []
    materials = {}
    for material_id in actual:
        material = (Material.query.filter_by(id=material_id).populate_existing()
                    .with_for_update().one_or_none())
        if material is None:
            return False, '历史调拨物料不存在，无法安全回冲'
        materials[material_id] = material
        ledger = (StockTransaction.query.filter_by(material_id=material_id)
                  .populate_existing().with_for_update().all())
        ledger_values = [float(row.quantity) for row in ledger]
        if not _recorded_quantity_matches(float(material.stock), _transfer_quantity_net(ledger_values), *ledger_values):
            return False, '物料总账与流水不一致，无法安全回冲'
        by_warehouse = {}
        for row in active:
            if row.material_id == material_id:
                by_warehouse.setdefault(row.warehouse_id, []).append(row)
        for warehouse_id, original in by_warehouse.items():
            warehouse = db.session.get(Warehouse, warehouse_id)
            if warehouse is None:
                return False, '历史调拨原仓记录不存在，无法安全回冲'
            warehouse_values = [float(row.quantity) for row in ledger if row.warehouse_id == warehouse_id]
            available = _transfer_quantity_net(warehouse_values)
            delta = -_transfer_quantity_net([float(row.quantity) for row in original])
            if (not location_on and delta < 0 and available + delta < 0
                    and not _recorded_quantity_matches(available + delta, 0, available, delta)):
                return False, '调入仓库库存不足，无法安全反提交调拨单'
            changes = []
            if location_on:
                positions = (LocationInventory.query.filter_by(material_id=material_id, warehouse_id=warehouse_id)
                             .populate_existing().with_for_update().all())
                position_values = [float(row.quantity) for row in positions]
                if not _recorded_quantity_matches(_transfer_quantity_net(position_values), available, *position_values, *warehouse_values):
                    return False, '历史调拨原仓库位账与流水不一致，无法安全回冲'
                by_position = {}
                for row in original:
                    by_position.setdefault((row.location or '').strip(), []).append(float(row.quantity))
                for position, quantities in by_position.items():
                    candidates = [row for row in positions if row.location == position]
                    if len(candidates) != 1:
                        return False, '历史调拨原库位记录缺失或重复，无法安全回冲'
                    location = candidates[0]
                    before = float(location.quantity)
                    position_delta = -_transfer_quantity_net(quantities)
                    after = before + position_delta
                    if ((position_delta != 0 and after == before)
                            or not _recorded_quantity_matches(after - before, position_delta, before, after)):
                        return False, '历史调拨数量超出库位Float可逆精度，无法安全回冲'
                    if (position_delta < 0 and after < 0 and not _recorded_quantity_matches(after, 0, before, position_delta)
                            and not allow_negative_location_stock()):
                        return False, '历史调拨原库位库存不足，无法安全回冲'
                    changes.append((location, before, position_delta))
            plans.append((material, warehouse, original, changes))
    if normalized_path:
        return None
    # 全单两仓/两腿先证明，再执行；任一SQL失败交由调用方整单回滚。
    for material, warehouse, original, changes in plans:
        for location, before, delta in changes:
            result = db.session.execute(update(LocationInventory).where(
                LocationInventory.id == location.id, LocationInventory.quantity == before
            ).values(quantity=LocationInventory.quantity + delta))
            if result.rowcount != 1:
                return False, '调拨原库位库存已变化，请回滚并刷新后重试'
            db.session.expire(location, ['quantity'])
    for offset in range(0, len(active), 2):
        outgoing, incoming = active[offset:offset + 2]
        for row in (incoming, outgoing):
            quantity = -float(row.quantity)
            add_stock_transaction(materials[row.material_id], quantity,
                'transfer_out' if quantity < 0 else 'transfer_in',
                reference_type='transfer', reference_id=transfer.id, line=row,
                warehouse=db.session.get(Warehouse, row.warehouse_id),
                location=row.location, remark='历史原数量反提交调拨')
    db.session.flush()
    return True, ''


def apply_transfer_pair(material, quantity, *, from_warehouse=None, to_warehouse=None,
                        from_location=None, to_location=None,
                        reference_type='transfer', reference_id=None, line=None,
                        out_remark='', in_remark='',
                        out_transaction_type='transfer_out',
                        in_transaction_type='transfer_in'):
    """调拨专用库存入口：写**双向流水** + **库位账**，①总账**不动**。

    为什么单列一个入口而不复用 apply_stock_delta
    ---------------------------------------------
    调拨是物料在公司内部搬家，物料没离开公司，①总账必须保持原值。
    而 apply_stock_delta 走 add_stock / deduct_stock_atomic，**必然改 ①**，
    还会给调拨凭空引入一次「仓库级库存不足」校验
    （deduct_stock_atomic 内的 get_warehouse_stock_quantities 分支）——
    那正是审计 1.1 里反复复发的「读全局账」错误方向。
    判据见 tests/test_p1_7_three_ledgers_business_paths.py T1~T3：
    调拨后 ① 必须不变、Σ③ 净增 0。

    反提交也用本函数：**把 from / to 对调**即可，无需额外开关。
        complete: from=A, to=B  → out(-q)@A, in(+q)@B；库位 A:-q, B:+q
        revert:   from=B, to=A  → out(-q)@B, in(+q)@A；库位 B:-q, A:+q

    库位账两条腿刻意不对称（沿用存量定式）：
      - 调出腿用 deduct_location_inventory_atomic：原子扣，防超发/重复反提交；
      - 调入腿用 update_location_inventory：自动建账，不会为负，无需原子性。

    参数：
        quantity: 调拨数量（>0）。quantity<=0 时不写库位账也不写流水，
            直接返回成功（避免出现 0 数量噪声流水）。
    返回：(是否成功, 错误信息)。失败时调用方负责 db.session.rollback()。
    """
    from core.settings import location_management_enabled
    from services.stock_primitives import (_stock_location_from_warehouse,
                                           add_stock_transaction,
                                           deduct_location_inventory_atomic,
                                           resolve_inventory_warehouse_id,
                                           update_location_inventory)
    from utils import normalize_stock_quantity

    if not material:
        return False, '物料不存在'
    qty = normalize_stock_quantity(quantity or 0)
    if qty <= 0:
        return True, ''

    use_location = location_management_enabled()
    if use_location:
        # 调出腿：原子扣库位（防超发）。库位键口径与存量定式一致：
        # 行级库位为空时回退仓库（_stock_location_from_warehouse）。
        out_loc = (from_location or '').strip() or (_stock_location_from_warehouse(from_warehouse) or '')
        if out_loc:
            ok, err = deduct_location_inventory_atomic(
                material.id, out_loc, qty,
                material_code_hint=getattr(material, 'code', None),
                warehouse_id=resolve_inventory_warehouse_id(from_warehouse),
            )
            if not ok:
                return False, err or '调出库位库存扣减失败'
        # 调入腿：自动建账，非破坏性
        in_loc = (to_location or '').strip() or (_stock_location_from_warehouse(to_warehouse) or '')
        if in_loc:
            ok_in, err_in = update_location_inventory(
                material, in_loc, qty, warehouse=to_warehouse)
            if not ok_in:
                return False, err_in or '调入库位库存更新失败'

    # ③流水账：一对异号流水，净增 0；①总账完全不动
    add_stock_transaction(
        material, -qty, out_transaction_type or 'transfer_out',
        reference_type=reference_type,
        reference_id=reference_id, line=line,
        location=from_location,
        warehouse=from_warehouse,
        remark=out_remark or '',
    )
    add_stock_transaction(
        material, qty, in_transaction_type or 'transfer_in',
        reference_type=reference_type,
        reference_id=reference_id, line=line,
        location=to_location,
        warehouse=to_warehouse,
        remark=in_remark or '',
    )
    return True, ''


def apply_opening_balance(material, quantity, *, warehouse=None, location=None, line=None,
                          txn_location=None, reference_type='opening_stock',
                          reference_id=None, remark='', sync_location=True, operator_id=None):
    """建账专用库存入口：只写 ③流水 + ②库位账，**①总账不动**。

    建账总账已由物料构造或期初差额更新，再走普通收发会重复入账。
    调拨则保持总账不变并成对写入流水和库位。

    参数：
        quantity: 有符号数量；>0 建账、<0 调减（期初改单的差额可为负）；
            ==0 不写任何账、直接成功（与 material.py `initial_stock > 0` 口径一致）。
        location: ②库位账的库位键；缺省时回退 warehouse（既有定式逐字沿用）。
        txn_location: ③流水的 location，**缺省时回退 warehouse 名**。
            必须与 location 分开：期初建账的旧实现里流水 location 恒记仓库名，
            而库位账记的是明细行库位（两处本就不一致，P1-7③ 判据已钉死），
            共用一个参数会把流水的落库值改掉。
        sync_location: 是否同步 ②库位账，默认 True。期初单据在 warehouse 为
            None 时原本就不写库位账（app.py 旧条件 `and warehouse`），故由调用方
            显式传 False 保持该口径。
    返回：(是否成功, 错误信息)。失败时调用方负责 db.session.rollback()。
    """
    from core.settings import location_management_enabled
    from services.stock_primitives import (_stock_location_from_warehouse,
                                           add_stock_transaction,
                                           update_location_inventory)

    if not material:
        return False, '物料不存在'
    qty = quantity or 0
    if qty == 0:
        return True, ''

    # ③流水：location 默认回退仓库名（与期初旧实现「流水恒记仓库名」同口径），
    # 与 ② 的库位键 location 互不干扰。
    # 注意 add_stock_transaction 只把 warehouse 解析成 warehouse_id，**不会**
    # 顺带填 location，所以这里必须自己用 _stock_location_from_warehouse 回退。
    add_stock_transaction(
        material, qty, 'opening',
        reference_type=reference_type,
        reference_id=reference_id, line=line,
        location=(txn_location or _stock_location_from_warehouse(warehouse) or None),
        warehouse=warehouse,
        remark=remark or '',
        operator_id=operator_id,
    )

    # ②库位账同步：仅在开启库位管理时写；qty 同号（正加负减），
    # update_location_inventory 内部按正负自动分发 add/deduct 原语。
    if sync_location and location_management_enabled():
        loc_key = (location or '').strip() or (_stock_location_from_warehouse(warehouse) or '')
        if loc_key:
            loc_ok, loc_err = update_location_inventory(
                material, loc_key, qty, warehouse=warehouse)
            if not loc_ok:
                return False, loc_err or '库位库存更新失败'
    return True, ''


def _transfer_ledger_differences(aliases):
    """逐单、物料、仓库比较净调拨。反提交双方抵消，缺仓的旧单只标为待核。"""
    from sqlalchemy import func, literal, select, union_all
    from models.documents import TransferOrder, TransferOrderItem
    from models.inventory import StockTransaction

    # 用实际减应有。不能只检查已有流水，否则整对漏记也会通过。
    legs = [select(StockTransaction.reference_id.label('doc'), StockTransaction.material_id.label('mid'),
                   StockTransaction.warehouse_id.label('wid'), StockTransaction.quantity.label('delta'))
            .where(StockTransaction.reference_type == 'transfer')]
    for field, sign in ((TransferOrder.from_warehouse, 1), (TransferOrder.to_warehouse, -1)):
        legs.append(select(TransferOrder.id, TransferOrderItem.material_id, aliases.c.warehouse_id,
                           sign * TransferOrderItem.quantity)
                    .select_from(TransferOrder)
                    .join(TransferOrderItem, TransferOrderItem.transfer_order_id == TransferOrder.id)
                    .outerjoin(aliases, aliases.c.alias == func.trim(field))
                    .where(TransferOrder.status == 'completed'))
    legs = union_all(*legs).cte()
    by_warehouse = (select(legs.c.doc, legs.c.mid, legs.c.wid, func.sum(legs.c.delta).label('delta'),
                           func.count(legs.c.wid).over(partition_by=(legs.c.doc, legs.c.mid)).label('assigned'),
                           func.count().over(partition_by=(legs.c.doc, legs.c.mid)).label('total'))
                    .group_by(legs.c.doc, legs.c.mid, legs.c.wid).cte())
    d = by_warehouse.c
    return (select(d.mid, literal('transfer'), d.wid, d.delta, d.doc, TransferOrder.transfer_no, literal(None))
            .select_from(by_warehouse).outerjoin(TransferOrder, TransferOrder.id == d.doc)
            .where(d.wid.is_(None) | ((d.assigned == d.total) & (func.abs(d.delta) > LEDGER_EPS))))


def _warehouse_source_ledger_differences():
    """Locate warehouse differences and legacy attribution that needs review."""
    from sqlalchemy import String, case, cast, func, literal, or_, select, union_all
    from models.documents import (AdjustmentOrder, AfterSaleOutOrder, InOrder, OutOrder,
                                 ProductionRequisition, SubcontractIssue, SubcontractReceive)
    from models.inventory import StockTransaction
    from models.master_data import Warehouse
    from services.warehouse_identity import legacy_warehouse_location_owners
    from utils import STOCK_COMPARE_EPSILON

    # Name and code share a namespace. A historical conflict is insufficient evidence.
    alias_rows = union_all(select(Warehouse.name.label('alias'), Warehouse.id),
                           select(Warehouse.code, Warehouse.id)).subquery()
    aliases = (select(alias_rows.c.alias, func.min(alias_rows.c.id).label('warehouse_id'))
               .where(alias_rows.c.alias != '').group_by(alias_rows.c.alias)
               .having(func.min(alias_rows.c.id) == func.max(alias_rows.c.id)).cte())
    sources = {
        'in_order': (InOrder, InOrder.order_no),
        'out_order': (OutOrder, OutOrder.order_no),
        'adjustment': (AdjustmentOrder, AdjustmentOrder.adjustment_no),
        'after_sale_out_order': (AfterSaleOutOrder, AfterSaleOutOrder.order_no),
        'requisition': (ProductionRequisition, ProductionRequisition.req_no),
        'subcontract_issue': (SubcontractIssue, SubcontractIssue.issue_no),
        'subcontract_receive': (SubcontractReceive, SubcontractReceive.receive_no),
    }
    legacy_location = case((StockTransaction.warehouse_id.is_(None), StockTransaction.location))
    movements = (select(StockTransaction.material_id, StockTransaction.reference_type,
                        StockTransaction.reference_id, StockTransaction.warehouse_id,
                        legacy_location.label('legacy_location'),
                        func.sum(StockTransaction.quantity).label('quantity'))
                 .where(StockTransaction.reference_type.in_(sources),
                        or_(StockTransaction.warehouse_id.is_not(None),
                            func.trim(StockTransaction.location) != ''))
                 .group_by(StockTransaction.material_id, StockTransaction.reference_type,
                           StockTransaction.reference_id, StockTransaction.warehouse_id, legacy_location)
                 .having(func.abs(func.sum(StockTransaction.quantity)) > STOCK_COMPARE_EPSILON).cte())
    owners = legacy_warehouse_location_owners().cte()
    checks = [_transfer_ledger_differences(aliases)]
    for kind, (model, number) in sources.items():
        source = (movements.join(model, model.id == movements.c.reference_id)
                  .join(aliases, aliases.c.alias == func.trim(model.warehouse)))
        checks.append(
            select(movements.c.material_id, literal(kind), movements.c.warehouse_id, movements.c.quantity,
                   movements.c.reference_id, cast(aliases.c.warehouse_id, String), literal(None))
            .select_from(source)
            .where(movements.c.reference_type == kind, movements.c.warehouse_id != aliases.c.warehouse_id)
        )
        checks.append(
            select(movements.c.material_id, literal(kind), owners.c.warehouse_id, movements.c.quantity,
                   number, cast(aliases.c.warehouse_id, String), movements.c.legacy_location)
            .select_from(source.outerjoin(owners, owners.c.value == movements.c.legacy_location))
            .where(movements.c.reference_type == kind, movements.c.legacy_location.is_not(None),
                   or_(owners.c.warehouse_id.is_(None), owners.c.warehouse_id != aliases.c.warehouse_id))
        )
    return checks


def inventory_reconciliation_summary():
    """一次只读查询核对同一快照，汇总全部差异，列出前十个定位线索。"""
    from itertools import groupby
    from math import fsum
    from operator import itemgetter
    from sqlalchemy import func, literal, select, union_all
    from core.settings import location_management_enabled
    from db import db
    from models import LocationInventory, Material, StockTransaction

    use_bins = location_management_enabled()
    totals = select(Material.id, literal('stock'), literal(None), Material.stock, literal(0), Material.code,
                    literal(None))
    movements = select(StockTransaction.material_id, literal('txn'), StockTransaction.warehouse_id,
                       func.sum(StockTransaction.quantity), func.count(), literal(None), literal(None)).group_by(
                           StockTransaction.material_id, StockTransaction.warehouse_id)
    parts = [totals, movements, *_warehouse_source_ledger_differences()]
    if use_bins:
        parts.append(select(LocationInventory.material_id, literal('bin'), LocationInventory.warehouse_id,
                            func.sum(LocationInventory.quantity), func.count(), literal(None), literal(None)).group_by(
                                LocationInventory.material_id, LocationInventory.warehouse_id))
    data = union_all(*parts).subquery()
    rows = db.session.execute(select(data).order_by(data.c.id))
    global_diff = bin_diff = warehouse_diff = source_diff = unassigned = 0
    legacy_unknown = legacy_conflicts = transfer_unknown = 0
    examples = []
    prec = LEDGER_QUANTITY_DECIMALS
    for mid, group in groupby(rows, key=itemgetter(0)):
        code, stock, ledger, bins, source_examples = str(mid), 0, {}, {}, []
        for _, kind, wid, quantity, count, material_code, old_location in group:
            if kind == 'stock':
                code, stock = material_code or str(mid), quantity or 0
            elif kind == 'txn':
                ledger[wid] = quantity or 0
                if wid is None:
                    unassigned += count
            elif kind == 'bin':
                bins[wid] = quantity or 0
            elif kind == 'transfer':
                label = material_code or f'ID {count}'
                if wid is None:
                    transfer_unknown += 1
                    note = '调拨仓库归属待核'
                else:
                    source_diff += 1
                    note = f'仓库ID {wid} 调拨流水与单据差额 {quantity:g}'
                if len(examples) + len(source_examples) < 10:
                    source_examples.append(f'调拨单 {label} {note}')
            elif old_location is not None:
                if wid is None:
                    legacy_unknown += 1
                    match = '旧位置无法唯一归仓'
                else:
                    legacy_conflicts += 1
                    match = f'旧位置匹配仓库ID {wid}'
                if len(examples) + len(source_examples) < 10:
                    source_examples.append(
                        f'单据 {count} 旧位置「{old_location}」净额 {quantity:g} / {match} / 单据仓库ID {material_code}')
            else:
                source_diff += 1
                if len(examples) + len(source_examples) < 10:
                    source_examples.append(f'{kind} #{count} 流水仓库ID {wid} 净额 {quantity:g} / 单据仓库ID {material_code}')
        examples.extend(f'{code} {value}' for value in source_examples)
        txn_total = fsum(ledger.values())
        if abs(stock - txn_total) > LEDGER_EPS:
            global_diff += 1
            if len(examples) < 10:
                examples.append(f'{code} 总账 {stock:.{prec}f} / 流水 {txn_total:.{prec}f}')
        if use_bins:
            bin_total = fsum(bins.values())
            if abs(stock - bin_total) > LEDGER_EPS:
                bin_diff += 1
                if len(examples) < 10:
                    examples.append(f'{code} 总账 {stock:.{prec}f} / 库位 {bin_total:.{prec}f}')
            for wid in sorted((ledger.keys() | bins.keys()) - {None}):
                txn_qty, bin_qty = ledger.get(wid, 0), bins.get(wid, 0)
                if abs(txn_qty - bin_qty) > LEDGER_EPS:
                    warehouse_diff += 1
                    if len(examples) < 10:
                        examples.append(f'{code} 仓库ID {wid} 流水 {txn_qty:.{prec}f} / 库位 {bin_qty:.{prec}f}')
    if global_diff or bin_diff or warehouse_diff or source_diff:
        status = '发现差异，调拨仓库归属待核' if transfer_unknown else '发现差异'
    elif unassigned or transfer_unknown:
        status = '数量相符，仓库归属待核'
    else:
        status = '数量相符'
    scope = f'总账与库位差异 {bin_diff}，仓库分布差异 {warehouse_diff}' if use_bins else '库位核对关闭'
    summary = (f'总账与流水差异 {global_diff}，{scope}。流水与来源单据仓库不一致 {source_diff} 组。'
               f'仓库外键为空的流水 {unassigned} 条。')
    if transfer_unknown:
        summary += f' 调拨仓库归属待核 {transfer_unknown} 组。'
    if legacy_unknown or legacy_conflicts:
        summary += (f' 旧位置无法唯一归仓 {legacy_unknown} 组，'
                    f'旧位置与来源单据仓库冲突 {legacy_conflicts} 组。')
    if examples:
        summary += ' 差异示例：' + '；'.join(examples)
    return '全仓账簿核对 · ' + status, summary


def count_null_warehouse_transactions() -> int:
    """只读统计 warehouse_id 为空的历史流水条数；保留 NULL，不猜测归属、不写库。"""
    from db import db
    from models import StockTransaction

    return int(
        db.session.query(db.func.count(StockTransaction.id))
        .filter(StockTransaction.warehouse_id.is_(None))
        .scalar()
        or 0
    )
