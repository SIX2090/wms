# -*- coding: utf-8 -*-
"""轻 MRP（LRP）批次物料需求计划核心纯函数引擎（A9 零耦合，严禁导入 Flask / SQLAlchemy）。"""
from __future__ import annotations

import json
from decimal import Decimal, ROUND_HALF_UP
from collections import OrderedDict
from datetime import date, datetime, timedelta

from services.purchase_followup import allocate_purchase_supply
from services.work_order_service import infer_material_supply_type

MRP_SCOPE_LABELS = {
    'sales_order': '按销售订单',
    'work_order': '按生产工单',
    'mixed': '全量在手需求',
    'manual': '手工试算',
}

MRP_STATUS_LABELS = {
    'computed': '已算料',
    'partial_pushed': '部分下推',
    'pushed': '已全部下推',
}

MRP_SUPPLY_TYPE_LABELS = {
    'purchase': '外购',
    'manufacture': '自制',
    'subcontract': '委外',
}

MRP_PUSH_DOC_LABELS = {
    'purchase_request': '采购申请',
    'work_order': '生产工单',
    'subcontract_order': '委外订单',
}

_EXPECTED_SUPPLY_BY_DOC = {
    'purchase_request': 'purchase',
    'work_order': 'manufacture',
    'subcontract_order': 'subcontract',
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


def _code_to_bom_map(bom_nodes):
    mapping = {}
    for bid, node in (bom_nodes or {}).items():
        code = (node.get('product_code') or '').strip()
        if code:
            if node.get('selected') or code not in mapping:
                mapping[code] = bid
            elif not (bom_nodes.get(mapping[code]) or {}).get('selected'):
                mapping[code] = None
    return mapping


def _resolve_bom_id(material_id, explicit_bom_id, bom_nodes, material_profiles, code_to_bom):
    if explicit_bom_id is not None and explicit_bom_id in (bom_nodes or {}):
        return explicit_bom_id
    prof = (material_profiles or {}).get(material_id) or {}
    code = (prof.get('code') or '').strip()
    if code in code_to_bom and code_to_bom[code] is None:
        raise ValueError(f'物料 {code} 有多份启用 BOM，请在算料前选择版本')
    default_bid = prof.get('default_bom_id')
    if default_bid is not None and default_bid in (bom_nodes or {}):
        return default_bid
    if code and code in code_to_bom:
        return code_to_bom[code]
    return None


def compute_mrp_low_level_codes(demands, bom_nodes, *, material_profiles=None, max_depth=8):
    """计算全部参与物料的低层码（同一物料在产品树中出现的最大深度）并检测 BOM 环路。"""
    nodes = bom_nodes or {}
    profiles = material_profiles or {}
    code_to_bom = _code_to_bom_map(nodes)
    level_map = {}
    cycle_warning = False

    def _walk(mid, bid, depth, bom_stack, mat_stack, allow_explode=True):
        nonlocal cycle_warning
        if mid is None:
            return
        if depth > level_map.get(mid, -1):
            level_map[mid] = depth
        if not allow_explode or not bid or bid not in nodes:
            return
        if bid in bom_stack:
            cycle_warning = True
            return
        if depth >= max_depth:
            cycle_warning = True
            return

        next_bom_stack = bom_stack | {bid}
        next_mat_stack = mat_stack | {mid}
        for raw_item in (nodes[bid].get('items') or ()):
            qty = _num(raw_item.get('quantity'))
            if qty <= 0:
                continue
            cmid = raw_item.get('material_id')
            if cmid is None:
                continue
            cprof = profiles.get(cmid) or {}
            if (cprof.get('status') or 'active') != 'active':
                continue
            c_bid = raw_item.get('child_bom_id')
            mcode = (raw_item.get('material_code') or cprof.get('code') or '').strip()
            if c_bid is None and mcode:
                if mcode in code_to_bom and code_to_bom[mcode] is None:
                    raise ValueError(f'子件 {mcode} 有多份启用 BOM，请在算料前选择版本')
                c_bid = code_to_bom.get(mcode)
            if c_bid is None:
                c_bid = cprof.get('default_bom_id')
            if c_bid == bid or cmid in next_mat_stack or (c_bid is not None and c_bid in next_bom_stack):
                cycle_warning = True
                continue
            _walk(cmid, c_bid, depth + 1, next_bom_stack, next_mat_stack, allow_explode=True)

    for dem in (demands or ()):
        mid = dem.get('material_id')
        qty = _num(dem.get('quantity'))
        if not mid or qty <= _QTY_EPS:
            continue
        prof = profiles.get(mid) or {}
        if (prof.get('status') or 'active') != 'active':
            continue
        allow_explode = bool(dem.get('explode_bom', True))
        bid = _resolve_bom_id(mid, dem.get('bom_id'), nodes, profiles, code_to_bom) if allow_explode else None
        _walk(mid, bid, 0, set(), set(), allow_explode=allow_explode)

    return level_map, cycle_warning


def run_mrp_calculation(
    demands,
    bom_nodes,
    material_profiles,
    stock_map,
    in_transit_map=None,
    allocation_map=None,
    *,
    include_in_transit=True,
    include_safety_stock=False,
    include_allocations=True,
    today=None,
    max_depth=8,
    confirmed_purchase_plans=None,
    unconfirmed_purchase_plans=None,
):
    """按鼎捷易飞 LRP 逐阶低层码净需求递推口径执行轻 MRP 算料。"""
    nodes = bom_nodes or {}
    profiles = material_profiles or {}
    stocks = stock_map or {}
    transits = in_transit_map or {}
    allocs = allocation_map or {}
    ref_today = today or date.today()
    plans_by_material = {}
    for plan in confirmed_purchase_plans or ():
        plans_by_material.setdefault(plan['material_id'], []).append(plan)
    code_to_bom = _code_to_bom_map(nodes)

    level_map, cycle_warning = compute_mrp_low_level_codes(
        demands,
        nodes,
        material_profiles=profiles,
        max_depth=max_depth,
    )

    buckets = {}
    skipped_inactive = []

    def _add_gross(mid, qty, req_date, source_entry, *, explicit_bom_id=None, allow_explode=True):
        prof = profiles.get(mid) or {}
        if (prof.get('status') or 'active') != 'active':
            code = prof.get('code') or str(mid)
            if code not in skipped_inactive:
                skipped_inactive.append(code)
            return
        b = buckets.get(mid)
        if b is None:
            b = {
                'material_id': mid,
                'gross': 0.0,
                'earliest_date': req_date,
                'sources': [],
            }
            buckets[mid] = b
        else:
            if req_date is not None and (b['earliest_date'] is None or req_date < b['earliest_date']):
                b['earliest_date'] = req_date
        b['gross'] += qty
        bom_id = _resolve_bom_id(mid, explicit_bom_id, nodes, profiles, code_to_bom) if allow_explode else None
        b['sources'].append({**source_entry, 'bom_id': bom_id})

    for dem in (demands or ()):
        mid = dem.get('material_id')
        qty = _num(dem.get('quantity'))
        if not mid or qty <= _QTY_EPS:
            continue
        req_date = dem.get('required_date')
        allow_explode = bool(dem.get('explode_bom', True))
        src_entry = {
            'source_type': dem.get('source_type') or 'manual',
            'source_id': dem.get('source_id'),
            'sales_line_id': dem.get('sales_line_id'),
            'contract_no': dem.get('contract_no') or '',
            'project_name': dem.get('project_name') or '',
            'source_no': dem.get('source_no') or '',
            'qty': _round(qty, 4),
            'required_date': req_date.isoformat() if req_date is not None else None,
        }
        if dem.get('assigned_qty'):
            src_entry['assigned_qty'] = min(qty, dem['assigned_qty'])
        if dem.get('work_root'):
            src_entry['work_root'] = dem['work_root']
        _add_gross(
            mid,
            qty,
            req_date,
            src_entry,
            explicit_bom_id=dem.get('bom_id'),
            allow_explode=allow_explode,
        )

    max_level = max(level_map.values(), default=0)
    result_items = []

    for lvl in range(max_level + 1):
        level_mids = [
            mid for mid, b in buckets.items()
            if level_map.get(mid, 0) == lvl and b['gross'] > _QTY_EPS
        ]
        level_mids.sort(key=lambda m: ((profiles.get(m) or {}).get('code') or '', m))

        for mid in level_mids:
            b = buckets[mid]
            prof = profiles.get(mid) or {}
            gross = _round(b['gross'], 4)
            on_hand_raw = _round(_num(stocks.get(mid, 0.0)), 4)
            allocated = _round(max(0.0, _num(allocs.get(mid, 0.0))), 4) if include_allocations else 0.0
            in_transit = _round(max(0.0, _num(transits.get(mid, 0.0))), 4) if include_in_transit else 0.0
            safety = _round(max(0.0, _num(prof.get('safety_stock', 0.0))), 4) if include_safety_stock else 0.0

            dated_demands = [
                {'id': index, 'material_id': mid, 'quantity': source['qty'],
                 'work_order_id': source.get('source_id') if source.get('source_type') == 'work_order' else None,
                 'required_date': date.fromisoformat(source['required_date']) if source['required_date'] else None}
                for index, source in enumerate(b['sources'])
            ]
            available = on_hand_raw + in_transit - allocated - safety
            eligible_plans = plans_by_material.get(mid, ()) if include_in_transit else ()
            assigned = allocate_purchase_supply(dated_demands, {mid: available}, eligible_plans, today=ref_today)
            in_transit = _round(in_transit + sum(row['arrival_quantity'] for row in assigned), 4)
            net_req = _round(max(0.0, gross + allocated + safety - on_hand_raw - in_transit), 4)
            # 其他订单占用只能减少本行可用量，不能把其他订单缺口变成本行的加产量。
            if all(src.get('sales_line_id') for src in b['sources']):
                net_req = min(net_req, gross)
            assigned_shortage = sum(row['shortage'] for row in assigned)
            # Preserve deficits from allocation, safety stock and negative balance.
            # Attribute the balance once, to the first dated requirement.
            deficit = _round(net_req - assigned_shortage, 4)
            if assigned and deficit > 0:
                assigned[0]['shortage'] = _round(assigned[0]['shortage'] + deficit, 4)

            work_quantities = {}
            work_sources = {}
            work_terms = {}
            # One snapshot per material. Only actual allocations below reduce the shortage.
            if include_in_transit and (eligible_plans or (unconfirmed_purchase_plans or {}).get(mid)):
                first = b['sources'][0]
                first['unconfirmed'] = [
                    dict(row, planned_date=row['planned_date'].isoformat() if row.get('planned_date') else None)
                    for row in (unconfirmed_purchase_plans or {}).get(mid, ())
                ]
                first['late'] = [
                    dict(row, receipt_date=row['receipt_date'].isoformat(), overdue=row['receipt_date'] < ref_today)
                    for row in eligible_plans if row['receipt_date'] < ref_today
                    or (b['earliest_date'] and row['receipt_date'] > b['earliest_date'])
                ]
            for assignment in assigned:
                source = b['sources'][assignment['id']]
                source['net_qty'] = assignment['shortage']
                if eligible_plans:
                    source['arrivals'] = [dict(row, receipt_date=row['receipt_date'].isoformat())
                                          for row in assignment['arrivals']]
                bom_id = source['bom_id']
                if bom_id is None or source['net_qty'] <= _QTY_EPS:
                    continue
                key = bom_id, assignment['required_date']
                work_terms.setdefault(key, set()).add((source.get('contract_no'), source.get('project_name')))
                refs = source.get('source_nos') or [source.get('source_no')]
                work_sources.setdefault(key, set()).update(ref for ref in refs if ref)
                work_quantities[key] = _round(work_quantities.get(key, 0) + source['net_qty'], 4)
            bom_ids = {source['bom_id'] for source in b['sources'] if source['bom_id'] is not None}
            resolved_bom_id = next(iter(bom_ids)) if len(bom_ids) == 1 else None
            supply_type = infer_material_supply_type(prof.get('supply_type'), bool(bom_ids))
            assigned_shortage = 0
            for source in b['sources']:
                if source.get('assigned_qty'):
                    arrived = sum(plan['quantity'] for plan in source.get('arrivals', ()) if plan.get('target_work_id'))
                    outstanding = max(0.0, _round(source['assigned_qty'] - arrived, 4))
                    source['assigned_shortage'] = min(outstanding, source['net_qty'])
                    assigned_shortage += source['assigned_shortage']
            suggested_qty = _round(max(0.0, net_req - assigned_shortage), 4)

            req_date = b['earliest_date']
            lead_days = max(0, int(_num(prof.get('lead_time_days', 0))))
            sug_order_date = (req_date - timedelta(days=lead_days)) if req_date is not None else None
            is_urgent = bool(
                net_req > _QTY_EPS and sug_order_date is not None and sug_order_date < ref_today
            )

            remark_parts = []
            if assigned_shortage:
                remark_parts.append(f'缺口中 {assigned_shortage:g} 已由子工单承接，不重复下推')
            if on_hand_raw < -_QTY_EPS:
                remark_parts.append(f'含负库存缺口({abs(on_hand_raw):g})')
            if is_urgent:
                remark_parts.append('建议下单日已早于今日，需加急')

            result_items.append({
                'material_id': mid,
                'material_code': prof.get('code') or '',
                'material_name': prof.get('name') or '',
                'spec': prof.get('spec') or '',
                'unit_id': prof.get('unit_id'),
                'unit': prof.get('unit') or '',
                'price': _round(max(0.0, _num(prof.get('price', 0.0))), 4),
                'bom_level': lvl,
                'bom_id': resolved_bom_id,
                'supply_type': supply_type,
                'supply_type_label': MRP_SUPPLY_TYPE_LABELS.get(supply_type, supply_type),
                'lead_time_days': lead_days,
                'gross_requirement': gross,
                'on_hand_qty': on_hand_raw,
                'allocated_qty': allocated,
                'in_transit_qty': in_transit,
                'safety_stock_qty': safety,
                'net_requirement': net_req,
                'suggested_qty': suggested_qty,
                'required_date': req_date,
                'suggested_order_date': sug_order_date,
                'is_urgent': is_urgent,
                'source_breakdown': b['sources'],
                'remark': '；'.join(remark_parts),
            })

            # Each net requirement retains its own recipe and date. Stock and
            # purchase promises are allocated once before any recipe is expanded.
            if supply_type not in ('manufacture', 'subcontract') or lvl >= max_depth:
                continue
            for (parent_bom_id, parent_date), parent_net in work_quantities.items():
                contracts = work_terms[parent_bom_id, parent_date]
                number, project = next(iter(contracts)) if len(contracts) == 1 else (None, None)
                child_req_date = parent_date - timedelta(days=lead_days) if parent_date is not None else None
                for raw_item in (nodes[parent_bom_id].get('items') or ()):
                    cmid = raw_item.get('material_id')
                    per_qty = _num(raw_item.get('quantity'))
                    if not cmid or per_qty <= 0:
                        continue
                    target_lvl = level_map.get(cmid, lvl + 1)
                    if cmid == mid or target_lvl <= lvl:
                        cycle_warning = True
                        continue
                    scrap = max(0.0, _num(raw_item.get('scrap_rate')))
                    effective_qty = per_qty * (1.0 + scrap)
                    child_gross = _round(parent_net * effective_qty, 4)
                    if child_gross <= _QTY_EPS:
                        continue
                    _add_gross(
                        cmid,
                        child_gross,
                        child_req_date,
                        {
                            'source_type': 'bom_explosion',
                            'contract_no': number, 'project_name': project,
                            'source_nos': sorted(work_sources[parent_bom_id, parent_date]),
                            'parent_material_id': mid,
                            'parent_bom_id': parent_bom_id,
                            'parent_code': prof.get('code') or '',
                            'parent_name': prof.get('name') or '',
                            'parent_net_qty': parent_net,
                            'per_unit_qty': _round(effective_qty, 6),
                            'qty': child_gross,
                            'required_date': child_req_date.isoformat() if child_req_date is not None else None,
                        },
                        explicit_bom_id=raw_item.get('child_bom_id'),
                    )

    shortage_items = [it for it in result_items if it['net_requirement'] > _QTY_EPS]
    summary = {
        'total_material_count': len(result_items),
        'shortage_count': len(shortage_items),
        'purchase_shortage_count': sum(1 for it in shortage_items if it['supply_type'] == 'purchase'),
        'manufacture_shortage_count': sum(1 for it in shortage_items if it['supply_type'] == 'manufacture'),
        'subcontract_shortage_count': sum(1 for it in shortage_items if it['supply_type'] == 'subcontract'),
        'urgent_count': sum(1 for it in shortage_items if it['is_urgent']),
        'skipped_inactive': skipped_inactive,
    }
    return {
        'items': result_items,
        'summary': summary,
        'cycle_warning': cycle_warning,
    }


def allocate_mrp_work_order_push(source_json, already_pushed, quantity, default_bom_id, *, by_sales_line=False):
    """Apply partial pushes to the saved net requirements in their dated order."""
    try:
        sources = json.loads(source_json or '[]')
    except (TypeError, ValueError):
        sources = []
    if not isinstance(sources, list) or not any('net_qty' in row for row in sources if isinstance(row, dict)):
        if by_sales_line:
            raise ValueError('旧算料批次缺少来源分配，请重新算料后下推')
        return [(default_bom_id, quantity)]
    sorted_sources = sorted(
        (row for row in sources if isinstance(row, dict) and _num(row.get('net_qty')) > _QTY_EPS),
        key=lambda row: row.get('required_date') or date.max.isoformat(),
    )
    by_bom = {}
    for source in sorted_sources:
        available = _num(source.get('net_qty'))
        consumed = min(already_pushed, available)
        already_pushed = _round(already_pushed - consumed, 4)
        to_push = _round(min(quantity, available - consumed), 4)
        if to_push > _QTY_EPS:
            bom_id = source.get('bom_id') or default_bom_id
            key = bom_id
            if by_sales_line:
                sales = source.get('source_type') == 'sales_order'
                if sales and (not source.get('sales_line_id') or not source.get('source_id')):
                    raise ValueError('旧批次缺少来源销售行，请重新算料后下推')
                key = (bom_id, source.get('source_id') if sales else None,
                       source.get('sales_line_id') if sales else None)
            by_bom[key] = _round(by_bom.get(key, 0) + to_push, 4)
            quantity = _round(quantity - to_push, 4)
        if quantity <= _QTY_EPS:
            break
    if quantity > _QTY_EPS:
        raise ValueError('此算料明细的 BOM 余量不足，请重新算料后下推')
    return list(by_bom.items())


def validate_mrp_push_items(
    mrp_items_by_id,
    requested_rows,
    target_doc_type,
    *,
    allow_cross_type=False,
):
    """校验从轻 MRP 结果行下推草稿单据的合规性与剩余可下推余量。"""
    doc_type = (target_doc_type or '').strip()
    if doc_type not in _EXPECTED_SUPPLY_BY_DOC:
        return False, [], f'不支持的目标单据类型: {target_doc_type}'
    if not requested_rows:
        return False, [], '请至少勾选一条需要下推的缺料明细'

    expected_supply = _EXPECTED_SUPPLY_BY_DOC[doc_type]
    merged = OrderedDict()

    for idx, row in enumerate(requested_rows, start=1):
        item_id = row.get('item_id')
        raw_qty = _num(row.get('quantity'))
        if not item_id or item_id not in (mrp_items_by_id or {}):
            return False, [], f'第 {idx} 行 MRP 明细不存在或不属于当前算料批次'
        item = mrp_items_by_id[item_id]
        if not 0 < raw_qty <= 10**12:
            return False, [], f'第 {idx} 行下推数量必须大于 0 且在有效范围内'
        if item.get('whole_unit') and not raw_qty.is_integer():
            return False, [], f'第 {idx} 行设备数量必须整台'
        qty = float(Decimal(str(raw_qty)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
        remaining = _round(_num(item.get('suggested_qty')) - _num(item.get('pushed_qty')), 4)
        if raw_qty == remaining:
            qty = remaining  # 仅原建议的精确未推余量可以一次结清。
        if qty <= _QTY_EPS:
            return False, [], f'第 {idx} 行下推数量必须大于 0'

        mat_code = item.get('material_code') or str(item.get('material_id') or item_id)
        if (item.get('material_status') or 'active') != 'active':
            return False, [], f'物料 {mat_code} 已停用，禁止下推生成单据'

        supply = (item.get('supply_type') or 'purchase').strip()
        if not allow_cross_type and supply != expected_supply:
            supply_cn = MRP_SUPPLY_TYPE_LABELS.get(supply, supply)
            doc_cn = MRP_PUSH_DOC_LABELS.get(doc_type, doc_type)
            return False, [], f'物料 {mat_code} 供应属性为「{supply_cn}」，不能下推到「{doc_cn}」'

        merged[item_id] = _round(merged.get(item_id, 0.0) + qty, 4)

    normalized = []
    for item_id, qty in merged.items():
        item = mrp_items_by_id[item_id]
        mat_code = item.get('material_code') or str(item_id)
        suggested = max(0.0, _num(item.get('suggested_qty')))
        pushed = max(0.0, _num(item.get('pushed_qty')))
        remaining = _round(max(0.0, suggested - pushed), 4)
        if remaining <= _QTY_EPS:
            return False, [], f'物料 {mat_code} 已无剩余可下推数量'
        if qty > remaining + _QTY_EPS:
            return False, [], f'物料 {mat_code} 下推数量 {qty:g} 超过剩余可下推数量 {remaining:g}'
        normalized.append({
            'item_id': item_id,
            'material_id': item.get('material_id'),
            'material_code': mat_code,
            'quantity': qty,
            'required_date': item.get('required_date'),
            'suggested_order_date': item.get('suggested_order_date'),
        })

    return True, normalized, ''


def compute_mrp_run_status(items):
    """根据 MRP 明细行下推累计量计算算料批次状态：computed / partial_pushed / pushed。"""
    rows = list(items or ())
    need_rows = [row for row in rows if _num(row.get('suggested_qty')) > _QTY_EPS]
    pushed_any = any(_num(row.get('pushed_qty')) > _QTY_EPS for row in rows)
    if not pushed_any:
        return 'computed'
    if need_rows and all(
        _num(row.get('pushed_qty')) + _QTY_EPS >= _num(row.get('suggested_qty'))
        for row in need_rows
    ):
        return 'pushed'
    return 'partial_pushed'


def _parse_source_meta_dict(source_ids_meta):
    if isinstance(source_ids_meta, dict):
        return dict(source_ids_meta)
    if isinstance(source_ids_meta, str) and source_ids_meta.strip():
        try:
            parsed = json.loads(source_ids_meta)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {}
    return {}


def extract_mrp_item_push_history(
    source_ids_meta,
    item_id,
    *,
    fallback_doc_type=None,
    fallback_doc_id=None,
    fallback_doc_no=None,
    fallback_qty=0.0,
):
    """提取单条 MRP 明细的多次下推历史，并向后兼容旧单条字段。"""
    meta = _parse_source_meta_dict(source_ids_meta)
    raw_history = meta.get('push_history')
    entries = []
    if isinstance(raw_history, dict):
        row_list = raw_history.get(str(item_id))
        if isinstance(row_list, list):
            for rec in row_list:
                if not isinstance(rec, dict):
                    continue
                doc_id = rec.get('doc_id')
                doc_no = (rec.get('doc_no') or '').strip()
                if not doc_id and not doc_no:
                    continue
                entries.append({
                    'doc_type': (rec.get('doc_type') or '').strip(),
                    'doc_id': doc_id,
                    'doc_no': doc_no,
                    'qty': _round(_num(rec.get('qty')), 4),
                    'supply_type': (rec.get('supply_type') or '').strip(),
                    'pushed_at': (rec.get('pushed_at') or '').strip(),
                })
    if not entries and (fallback_doc_id or fallback_doc_no):
        entries.append({
            'doc_type': (fallback_doc_type or '').strip(),
            'doc_id': fallback_doc_id,
            'doc_no': (fallback_doc_no or '').strip(),
            'qty': _round(max(0.0, _num(fallback_qty)), 4),
            'supply_type': _EXPECTED_SUPPLY_BY_DOC.get((fallback_doc_type or '').strip(), ''),
            'pushed_at': '',
        })
    return entries


def append_mrp_push_history(
    source_ids_meta,
    item_id,
    *,
    doc_type,
    doc_id,
    doc_no,
    qty,
    supply_type='',
    pushed_at=None,
):
    """向 MRP 元数据追加单次下推单据记录，保留全历史追溯不覆盖前序单号。"""
    meta = _parse_source_meta_dict(source_ids_meta)
    raw_history = meta.get('push_history')
    history_map = dict(raw_history) if isinstance(raw_history, dict) else {}
    key = str(item_id)
    prev = history_map.get(key)
    item_history = list(prev) if isinstance(prev, list) else []
    stamp = (pushed_at or '').strip() if isinstance(pushed_at, str) else ''
    if not stamp:
        stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    item_history.append({
        'doc_type': (doc_type or '').strip(),
        'doc_id': int(doc_id) if doc_id is not None else None,
        'doc_no': (doc_no or '').strip(),
        'qty': _round(max(0.0, _num(qty)), 4),
        'supply_type': (supply_type or '').strip(),
        'pushed_at': stamp,
    })
    history_map[key] = item_history
    meta['push_history'] = history_map
    return meta


def can_override_mrp_item_supply_type(current_supply_type, new_supply_type, remaining_pushable):
    """校验轻 MRP 行临时调整供应属性（外购/自制/委外）是否允许。"""
    cur = (current_supply_type or '').strip().lower()
    nxt = (new_supply_type or '').strip().lower()
    if nxt not in MRP_SUPPLY_TYPE_LABELS:
        return False, '不支持的供应属性类型'
    if _num(remaining_pushable) <= _QTY_EPS:
        return False, '该物料已无剩余可下推数量，不能调整供应属性'
    if cur == nxt:
        return False, '供应属性未发生变化'
    return True, ''
