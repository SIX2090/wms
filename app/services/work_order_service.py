# -*- coding: utf-8 -*-
"""生产工单管理（MO）核心纯函数服务（A9 零耦合，严禁导入 Flask / SQLAlchemy）。"""
from __future__ import annotations

from collections import OrderedDict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

WORK_ORDER_STATUS_LABELS = {
    'draft': '草稿',
    'released': '已下达',
    'in_progress': '生产中',
    'completed': '已完工',
    'closed': '已结案',
}

WORK_ORDER_SOURCE_LABELS = {
    'manual': '手工建单',
    'sales_order': '销售订单下推',
    'mrp': '轻MRP计划',
    'parent_wo': '母工单子件',
}

_QTY_EPS = 1e-6


def _num(value, default=0.0):
    if value is None or value == '':
        return float(default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _round(value, digits=4):
    val = round(float(value), digits)
    return 0.0 if abs(val) < 1e-9 else val


def _plan_quantity(value):
    return float(Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def work_order_status_label(status):
    """返回工单中文状态名称。"""
    key = (status or '').strip()
    return WORK_ORDER_STATUS_LABELS.get(key, key or '-')


def infer_material_supply_type(supply_type, has_active_bom):
    """推导物料供应属性：显式设置优先，未设置时有启用 BOM 为自制，否则为外购。"""
    explicit = (supply_type or '').strip().lower()
    if explicit in ('purchase', 'manufacture', 'subcontract'):
        return explicit
    return 'manufacture' if bool(has_active_bom) else 'purchase'


def validate_work_order_draft_input(
    material_status,
    planned_quantity,
    issue_wh_active,
    receipt_wh_active,
    *,
    planned_start_date=None,
    planned_end_date=None,
):
    """校验新建或修改生产工单草稿的基础合规性（不依赖数据库会话）。"""
    if (material_status or 'active').strip() != 'active':
        return False, '停用物料不允许新建或修改生产工单'
    qty = _num(planned_quantity)
    if qty <= 0:
        return False, '计划生产数量必须大于 0'
    if not issue_wh_active:
        return False, '请先选择有效且启用的发料仓库'
    if not receipt_wh_active:
        return False, '请先选择有效且启用的入库仓库'
    if planned_start_date is not None and planned_end_date is not None:
        if planned_end_date < planned_start_date:
            return False, '计划完工日期不能早于计划开工日期'
    return True, ''


def can_transition_work_order(
    current_status,
    action,
    *,
    has_linked_docs=False,
    completed_qty=0.0,
    planned_qty=0.0,
    close_reason='',
):
    """校验工单状态流转规则并返回 (ok, next_status, msg)。"""
    status = (current_status or '').strip()
    act = (action or '').strip().lower()
    comp = _num(completed_qty)
    plan = _num(planned_qty)
    reason = (close_reason or '').strip()

    if act == 'release':
        if status != 'draft':
            return False, status, '仅草稿状态的工单允许下达'
        return True, 'released', ''

    if act == 'unrelease':
        if status != 'released':
            return False, status, '仅已下达状态允许撤回为草稿'
        if has_linked_docs:
            return False, status, '已关联工单领料或完工入库单，不能反下达'
        return True, 'draft', ''

    if act == 'close':
        if status not in ('released', 'in_progress', 'completed'):
            return False, status, '仅已下达、生产中或已完工工单允许结案'
        if comp + _QTY_EPS < plan and not reason:
            return False, status, '未完成全部计划数量提前结案时，必须填写结案原因'
        return True, 'closed', ''

    if act == 'reopen':
        if status != 'closed':
            return False, status, '仅已结案工单允许反结案'
        if plan > 0 and comp + _QTY_EPS >= plan:
            return True, 'completed', ''
        if has_linked_docs or comp > _QTY_EPS:
            return True, 'in_progress', ''
        return True, 'released', ''

    if act == 'delete':
        if status != 'draft':
            return False, status, '仅草稿状态的生产工单允许删除'
        if has_linked_docs:
            return False, status, '该工单已存在关联单据，禁止删除'
        return True, 'deleted', ''

    return False, status, f'不支持的工单操作: {action}'


def build_work_order_material_snapshot(bom_id, bom_nodes, planned_quantity, *, max_depth=8, retain_factor=False,
                                       freeze=False, available=None):
    """按多级 BOM 展开并计算工单计划用料快照（支持损耗率、环路检测与最大深度拦截）。"""
    plan_qty = Decimal(str(_num(planned_quantity)))
    if plan_qty <= 0 or not bom_id or bom_id not in (bom_nodes or {}):
        return {
            'lines': [],
            'cycle_detected': False,
            'max_depth_reached': False,
        }

    code_to_bom = {}
    for bid, node in (bom_nodes or {}).items():
        code = (node.get('product_code') or '').strip()
        if code:
            code_to_bom[code] = None if code in code_to_bom else bid

    items = OrderedDict()
    ambiguous = set()
    cycle_detected = False
    max_depth_reached = False

    remaining = {mid: Decimal(str(qty)) for mid, qty in (available or {}).items()}
    branches = []

    def _walk(curr_bom_id, per_set_multiplier, depth, stack, rows):
        nonlocal cycle_detected, max_depth_reached
        node = bom_nodes.get(curr_bom_id)
        if not node:
            return
        for raw_item in (node.get('items') or ()):
            qty = _num(raw_item.get('quantity'))
            if qty <= 0:
                continue
            scrap = max(0.0, _num(raw_item.get('scrap_rate')))
            eff_per_parent = Decimal(str(qty)) * (1 + Decimal(str(scrap)))
            need_per_unit = eff_per_parent * per_set_multiplier

            child_id = raw_item.get('child_bom_id')
            mat_code = (raw_item.get('material_code') or '').strip()
            if child_id is None and mat_code:
                if mat_code in code_to_bom and code_to_bom[mat_code] is None:
                    ambiguous.add(mat_code)
                    continue
                candidate = code_to_bom.get(mat_code)
                if candidate is not None and candidate != curr_bom_id:
                    child_id = candidate

            has_sub = child_id is not None and child_id in bom_nodes
            if has_sub and child_id in stack:
                cycle_detected = True
                has_sub = False
            elif has_sub and depth >= max_depth:
                max_depth_reached = True
                has_sub = False

            mid = raw_item.get('material_id')
            if freeze:
                item = dict(bom_item_id=raw_item.get('bom_item_id'), material_id=mid, unit_id=raw_item.get('unit_id'),
                            scrap_rate=scrap, quantity=str(need_per_unit * plan_qty))
                rows.append(item)
            if has_sub:
                required = need_per_unit * plan_qty
                stock = min(required, max(Decimal(0), remaining.get(mid, Decimal(0))))
                remaining[mid] = remaining.get(mid, Decimal(0)) - stock
                children = []
                if freeze:
                    item.update(child_bom_id=child_id, child_bom_no=bom_nodes[child_id]['bom_no'],
                                material_code=mat_code, material_name=raw_item.get('material_name'),
                                stock=str(stock), children=children)
                if stock < required:
                    _walk(child_id, (required - stock) / plan_qty if stock else need_per_unit,
                          depth + 1, stack | {child_id}, children)
                if not stock:
                    continue
                need_per_unit = stock / plan_qty
            key = mid if mid is not None else f'code:{mat_code}'
            entry = items.get(key)
            if entry is None:
                items[key] = {
                    'material_id': mid,
                    'material_code': mat_code,
                    'material_name': (raw_item.get('material_name') or '').strip(),
                    'spec': (raw_item.get('spec') or '').strip(),
                    'unit_id': raw_item.get('unit_id'),
                    'unit': (raw_item.get('unit') or '').strip(),
                    'per_unit_qty': need_per_unit,
                    'scrap_rate': scrap,
                    'planned_qty': need_per_unit * plan_qty,
                }
            else:
                entry['per_unit_qty'] += need_per_unit
                entry['planned_qty'] += need_per_unit * plan_qty
                if scrap > entry['scrap_rate']:
                    entry['scrap_rate'] = scrap

    _walk(bom_id, Decimal(1), 1, {bom_id}, branches)

    lines = []
    for row in items.values():
        lines.append({
            **row,
            # 委外核销保留原换算系数。工单按物料汇总后分别舍入单套和计划用量。
            'per_unit_qty': _round(row['per_unit_qty'], 6) if retain_factor else _plan_quantity(row['per_unit_qty']),
            'scrap_rate': _round(row['scrap_rate'], 4),
            'planned_qty': _plan_quantity(row['planned_qty']),
            'issued_qty': 0.0,
            'returned_qty': 0.0,
        })
    return {
        'lines': [] if ambiguous else lines,
        'branches': branches,
        'ambiguous_codes': sorted(ambiguous),
        'cycle_detected': cycle_detected,
        'max_depth_reached': max_depth_reached,
    }


def compute_work_order_progress(
    planned_quantity,
    completed_quantity,
    material_lines,
    *,
    planned_end_date=None,
    today=None,
    status='draft',
):
    """计算工单完工进度、发料齐套度、超领告警及逾期标记。"""
    planned = max(0.0, _num(planned_quantity))
    completed = max(0.0, _num(completed_quantity))
    remaining = max(0.0, planned - completed)
    completion_rate = round(min(100.0, (completed / planned) * 100.0), 1) if planned > 0 else 0.0

    ref_today = today or date.today()
    cur_status = (status or '').strip()
    is_overdue = bool(
        planned_end_date is not None
        and cur_status not in ('completed', 'closed')
        and planned_end_date < ref_today
    )

    line_views = []
    total_planned_mat = 0.0
    total_capped_net = 0.0
    over_issue_count = 0
    for row in (material_lines or ()):
        req_qty = max(0.0, _num(row.get('planned_qty')))
        issued = max(0.0, _num(row.get('issued_qty')))
        returned = max(0.0, _num(row.get('returned_qty')))
        net_issued = max(0.0, issued - returned)
        rem_issue = max(0.0, req_qty - net_issued)
        over_issued = max(0.0, net_issued - req_qty)
        if over_issued > _QTY_EPS:
            over_issue_count += 1
        total_planned_mat += req_qty
        total_capped_net += min(req_qty, net_issued)
        line_views.append({
            **row,
            'planned_qty': _round(req_qty, 4),
            'issued_qty': _round(issued, 4),
            'returned_qty': _round(returned, 4),
            'net_issued_qty': _round(net_issued, 4),
            'remaining_to_issue': _round(rem_issue, 4),
            'over_issued_qty': _round(over_issued, 4),
        })

    if total_planned_mat > _QTY_EPS:
        issue_rate = round(min(100.0, (total_capped_net / total_planned_mat) * 100.0), 1)
    else:
        issue_rate = 0.0

    planned_lines = [line for line in line_views if line['planned_qty'] > _QTY_EPS]
    missing = sum(line['remaining_to_issue'] > _QTY_EPS for line in planned_lines)
    kit_rate = round(100 * (len(planned_lines) - missing) / len(planned_lines), 1) if planned_lines else None
    if len({line.get('unit_id', line.get('unit')) for line in planned_lines}) > 1:
        issue_rate = kit_rate

    return {
        'planned_quantity': _round(planned, 4),
        'completed_quantity': _round(completed, 4),
        'remaining_quantity': _round(remaining, 4),
        'completion_rate': completion_rate,
        'material_issue_rate': issue_rate,
        'kit_rate': kit_rate, 'missing_count': missing, 'planned_count': len(planned_lines),
        'over_issue_count': over_issue_count,
        'is_overdue': is_overdue,
        'lines': line_views,
    }


def sales_work_reservations(items, work_orders):
    """按销售行汇总，已发优先对应本行完工，不能把一次发货分别抵掉多张工单。"""
    shipped = {item.id: max(0, _num(item.shipped_quantity)) for item in items}
    assigned, finished = {}, {}
    for job in work_orders:
        key = job.source_sales_order_item_id
        if key not in shipped:
            continue
        done = max(0, _num(job.completed_quantity))
        effective = done if job.status == 'closed' else max(done, _num(job.planned_quantity))
        assigned[key] = assigned.get(key, 0) + effective
        finished[key] = finished.get(key, 0) + done
    return {key: _round(qty - min(shipped[key], finished[key]), 4) for key, qty in assigned.items()}


def compute_sales_order_pushable_wo_lines(order_items, existing_wo_qty_by_item, active_bom_by_code):
    """计算销售订单各明细行的剩余可下推生产工单余量及默认匹配启用 BOM。"""
    existing_map = existing_wo_qty_by_item or {}
    bom_map = active_bom_by_code or {}
    results = []
    for item in (order_items or ()):
        item_id = item.get('id')
        qty = max(0.0, _num(item.get('quantity')))
        shipped = max(0.0, _num(item.get('shipped_quantity')))
        unshipped = max(0.0, qty - shipped)
        already_wo = max(0.0, _num(existing_map.get(item_id)))
        pushable = max(0.0, unshipped - already_wo)
        code = (item.get('material_code') or '').strip()
        bom_info = bom_map.get(code)
        results.append({
            'sales_order_item_id': item_id,
            'material_id': item.get('material_id'),
            'material_code': code,
            'material_name': (item.get('material_name') or '').strip(),
            'spec': (item.get('spec') or '').strip(),
            'unit': (item.get('unit') or '').strip(),
            'order_quantity': _round(qty, 4),
            'unshipped_quantity': _round(unshipped, 4),
            'already_wo_quantity': _round(already_wo, 4),
            'pushable_quantity': _round(pushable, 4),
            'default_bom_id': bom_info.get('id') if isinstance(bom_info, dict) else bom_info,
            'default_bom_no': bom_info.get('bom_no') if isinstance(bom_info, dict) else None,
        })
    return results


def compute_work_order_pushable_issue_lines(material_lines, pending_req_qty_by_mat=None, *, supplement=False):
    """计算工单各子件的本次可领数量（扣除净已领与待处理领料草稿占用）。"""
    pending_map = pending_req_qty_by_mat or {}
    results = []
    for row in (material_lines or ()):
        mid = row.get('material_id')
        planned = max(0.0, _num(row.get('planned_qty')))
        issued = max(0.0, _num(row.get('issued_qty')))
        returned = max(0.0, _num(row.get('returned_qty')))
        net_issued = max(0.0, issued - returned)
        pending = max(0.0, _num(pending_map.get(mid)))
        remaining = max(0.0, planned - net_issued - pending)
        if not supplement and remaining <= _QTY_EPS:
            continue
        results.append({
            **row,
            'planned_qty': _round(planned, 4),
            'issued_qty': _round(issued, 4),
            'returned_qty': _round(returned, 4),
            'net_issued_qty': _round(net_issued, 4),
            'pending_req_qty': _round(pending, 4),
            'remaining_to_issue': _round(remaining, 4),
            'over_issue_threshold': _round(remaining, 4),
        })
    return results


def validate_work_order_issue_request(
    requested_items,
    material_map,
    pending_req_qty_by_mat=None,
    *,
    requisition_kind='standard',
    over_issue_reason='',
):
    """校验工单下推领料/补料行并判断是否触发超领：返回 (ok, is_over_issue, msg)。"""
    items = list(requested_items or ())
    if not items:
        return False, False, '请至少选择一项要领用的物料'

    pending_map = pending_req_qty_by_mat or {}
    plan_map = material_map or {}
    kind = (requisition_kind or 'standard').strip().lower()
    reason = (over_issue_reason or '').strip()

    req_by_mat = {}
    for row in items:
        mid = row.get('material_id')
        qty = _num(row.get('quantity'))
        if not mid or qty <= 0:
            return False, False, '领料数量必须大于 0'
        req_by_mat[mid] = req_by_mat.get(mid, 0.0) + qty

    is_over_issue = kind == 'supplement'
    for mid, req_qty in req_by_mat.items():
        line = plan_map.get(mid)
        if line is None:
            is_over_issue = True
            continue
        planned = max(0.0, _num(line.get('planned_qty')))
        issued = max(0.0, _num(line.get('issued_qty')))
        returned = max(0.0, _num(line.get('returned_qty')))
        net_issued = max(0.0, issued - returned)
        pending = max(0.0, _num(pending_map.get(mid)))
        if net_issued + pending + req_qty > planned + _QTY_EPS:
            is_over_issue = True

    if is_over_issue and not reason:
        return False, True, '超领/补料必须填写超领原因'
    return True, is_over_issue, ''


def compute_work_order_pushable_return_lines(material_lines, pending_return_qty_by_mat=None):
    """计算工单各子件的剩余可退数量（累计已领 − 累计已退 − 待处理退料草稿）。"""
    pending_map = pending_return_qty_by_mat or {}
    results = []
    for row in (material_lines or ()):
        mid = row.get('material_id')
        issued = max(0.0, _num(row.get('issued_qty')))
        returned = max(0.0, _num(row.get('returned_qty')))
        pending = max(0.0, _num(pending_map.get(mid)))
        returnable = max(0.0, issued - returned - pending)
        if returnable <= _QTY_EPS:
            continue
        results.append({
            **row,
            'issued_qty': _round(issued, 4),
            'returned_qty': _round(returned, 4),
            'pending_return_qty': _round(pending, 4),
            'returnable_qty': _round(returnable, 4),
        })
    return results


def recompute_work_order_state(
    current_status,
    planned_quantity,
    completed_quantity,
    total_net_issued_qty,
    has_completed_docs,
):
    """根据实绩聚合重算工单生命周期状态（draft/closed 维持原态）。"""
    status = (current_status or '').strip()
    if status in ('draft', 'closed'):
        return status
    planned = max(0.0, _num(planned_quantity))
    completed = max(0.0, _num(completed_quantity))
    net_issued = max(0.0, _num(total_net_issued_qty))

    if planned > _QTY_EPS and completed + _QTY_EPS >= planned:
        return 'completed'
    if has_completed_docs or completed > _QTY_EPS or net_issued > _QTY_EPS:
        return 'in_progress'
    return 'released'


def compute_subcontract_bom_issue_plan(
    product_lines,
    bom_nodes,
    issued_by_mat=None,
    pending_issued_by_mat=None,
    *,
    active_material_ids=None,
    max_depth=8,
):
    """按委外成品清单与启用 BOM 展开多级原料计划，扣除已发与待发草稿，返回带料明细。"""
    nodes = bom_nodes or {}
    issued_map = issued_by_mat or {}
    pending_map = pending_issued_by_mat or {}
    code_to_bom = {}
    for bid, node in nodes.items():
        code = (node.get('product_code') or '').strip()
        if code:
            code_to_bom[code] = None if code in code_to_bom else bid

    grouped = OrderedDict()
    missing_bom_products = []
    ambiguous_codes = set()
    cycle_detected = False
    max_depth_reached = False

    for prod in (product_lines or ()):
        qty = max(0.0, _num(prod.get('quantity')))
        if qty <= _QTY_EPS:
            continue
        pcode = (prod.get('material_code') or '').strip()
        pname = (prod.get('material_name') or '').strip()
        bom_id = prod.get('bom_id')
        if bom_id is None and pcode:
            bom_id = code_to_bom.get(pcode)
        if not bom_id or bom_id not in nodes:
            if pcode or pname:
                missing_bom_products.append(f'{pcode} {pname}'.strip())
            continue

        snap = build_work_order_material_snapshot(bom_id, nodes, qty, max_depth=max_depth, retain_factor=True)
        ambiguous_codes.update(snap.get('ambiguous_codes', ()))
        if snap['cycle_detected']:
            cycle_detected = True
        if snap['max_depth_reached']:
            max_depth_reached = True
        if not snap['lines']:
            if pcode or pname:
                missing_bom_products.append(f'{pcode} {pname}'.strip())
            continue

        for line in snap['lines']:
            mid = line.get('material_id')
            if mid is None:
                continue
            # 与委外首发冻结的单位系数一致，跨成品合并同料后才舍入。
            need = Decimal(str(line['per_unit_qty'])) * Decimal(str(qty))
            entry = grouped.get(mid)
            if entry is None:
                grouped[mid] = {
                    'material_id': mid,
                    'material_code': line.get('material_code') or '',
                    'material_name': line.get('material_name') or '',
                    'spec': line.get('spec') or '',
                    'unit_id': line.get('unit_id'),
                    'unit': line.get('unit') or '',
                    'planned_qty': need,
                }
            else:
                entry['planned_qty'] += need

    items = []
    for mid, entry in grouped.items():
        planned = _plan_quantity(entry['planned_qty'])
        issued = _round(max(0.0, _num(issued_map.get(mid))), 4)
        pending = _round(max(0.0, _num(pending_map.get(mid))), 4)
        remaining = _round(max(0.0, planned - issued - pending), 4)
        is_inactive = active_material_ids is not None and (mid not in active_material_ids)
        suggest = 0.0 if is_inactive else remaining
        items.append({
            **entry,
            'planned_qty': planned,
            'issued_qty': issued,
            'pending_issued_qty': pending,
            'remaining_qty': remaining,
            'suggest_qty': suggest,
            'is_inactive': is_inactive,
        })

    return {
        'items': items,
        'missing_bom_products': missing_bom_products,
        'ambiguous_codes': sorted(ambiguous_codes),
        'cycle_detected': cycle_detected,
        'max_depth_reached': max_depth_reached,
    }


def collect_child_work_order_candidates(
    bom_id,
    bom_nodes,
    planned_quantity,
    existing_child_qty_by_mat=None,
):
    """读取母工单直接一阶 BOM 中存在子阶 BOM 的半成品候选清单。"""
    plan_qty = _num(planned_quantity)
    nodes = bom_nodes or {}
    if plan_qty <= _QTY_EPS or not bom_id or bom_id not in nodes:
        return []

    existing_map = existing_child_qty_by_mat or {}
    code_to_bom = {}
    for bid, node in nodes.items():
        code = (node.get('product_code') or '').strip()
        if code:
            code_to_bom[code] = None if code in code_to_bom else bid

    grouped = OrderedDict()
    parent_node = nodes[bom_id]
    for raw_item in (parent_node.get('items') or ()):
        per_qty = _num(raw_item.get('quantity'))
        mid = raw_item.get('material_id')
        if not mid or per_qty <= _QTY_EPS:
            continue
        mat_code = (raw_item.get('material_code') or '').strip()
        child_bom_id = raw_item.get('child_bom_id')
        if child_bom_id is None and mat_code:
            cand = code_to_bom.get(mat_code)
            if cand is not None and cand != bom_id:
                child_bom_id = cand
        if child_bom_id is None or child_bom_id == bom_id or child_bom_id not in nodes:
            continue

        scrap = max(0.0, _num(raw_item.get('scrap_rate')))
        req_qty = plan_qty * per_qty * (1.0 + scrap)
        entry = grouped.get(mid)
        if entry is None:
            child_node = nodes[child_bom_id]
            grouped[mid] = {
                'material_id': mid,
                'material_code': mat_code,
                'material_name': (raw_item.get('material_name') or '').strip(),
                'spec': (raw_item.get('spec') or '').strip(),
                'unit': (raw_item.get('unit') or '').strip(),
                'child_bom_id': child_bom_id,
                'child_bom_no': (child_node.get('bom_no') or '').strip(),
                'required_qty': req_qty,
            }
        else:
            entry['required_qty'] += req_qty

    results = []
    for mid, entry in grouped.items():
        req_qty = _plan_quantity(_round(entry['required_qty'], 8))
        already = _round(max(0.0, _num(existing_map.get(mid))), 4)
        pushable = _round(max(0.0, req_qty - already), 4)
        results.append({
            **entry,
            'required_qty': req_qty,
            'already_child_qty': already,
            'pushable_qty': pushable,
        })
    return results
