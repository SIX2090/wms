# -*- coding: utf-8 -*-
"""手机端工单领料纯函数核心服务（零 Flask/SQLAlchemy 依赖，便于独立单测与多端复用）。"""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP
import re

_QTY_EPS = 1e-6
_REQ_NO_RE = re.compile(r'^REQ[A-Z0-9_-]{3,}$', re.IGNORECASE)
_WO_NO_RE = re.compile(r'^WO[A-Z0-9_-]{3,}$', re.IGNORECASE)


def _safe_qty(value, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return round(num, 4)


def parse_mobile_requisition_scan_code(raw_code: str | None) -> dict:
    """识别手机扫码输入类型：REQ 领料单 / WO 工单 / 普通物料编码或条码。"""
    if raw_code is None:
        return {'kind': 'empty', 'value': ''}
    cleaned = str(raw_code).replace('\r', '').replace('\n', '').strip()
    if not cleaned:
        return {'kind': 'empty', 'value': ''}
    upper = cleaned.upper()
    if _REQ_NO_RE.match(upper):
        return {'kind': 'requisition', 'value': upper}
    if _WO_NO_RE.match(upper):
        return {'kind': 'work_order', 'value': upper}
    return {'kind': 'material', 'value': cleaned}


def apply_mobile_scan_verify_hit(
    lines: list[dict] | None,
    matched_material_id: int | None,
    step: float = 1.0,
) -> dict:
    """在当前领料单明细上执行扫码核料累加（宽松辅助口径，不修改原列表）。"""
    copied_lines = [dict(row) for row in (lines or [])]
    step_val = _safe_qty(step, default=0.0)
    try:
        mid = int(matched_material_id) if matched_material_id is not None else 0
    except (TypeError, ValueError):
        mid = 0

    def _summarize(updated_lines):
        unscanned = 0
        completed = 0
        for row in updated_lines:
            target = max(0.0, _safe_qty(row.get('quantity'), 0.0))
            scanned = max(0.0, _safe_qty(row.get('scanned_qty'), 0.0))
            if target > _QTY_EPS and scanned <= _QTY_EPS:
                unscanned += 1
            if target > _QTY_EPS and scanned + _QTY_EPS >= target:
                completed += 1
        return unscanned, completed

    if step_val <= _QTY_EPS:
        unscanned, completed = _summarize(copied_lines)
        return {
            'matched': False,
            'in_order': False,
            'material_id': mid,
            'hit_item_id': None,
            'over_planned': False,
            'unscanned_count': unscanned,
            'completed_count': completed,
            'lines': copied_lines,
            'message': '单次核料增量必须大于 0',
        }

    if mid <= 0:
        unscanned, completed = _summarize(copied_lines)
        return {
            'matched': False,
            'in_order': False,
            'material_id': mid,
            'hit_item_id': None,
            'over_planned': False,
            'unscanned_count': unscanned,
            'completed_count': completed,
            'lines': copied_lines,
            'message': '未指定有效的物料标识',
        }

    matched_indices = []
    for idx, row in enumerate(copied_lines):
        try:
            row_mid = int(row.get('material_id') or 0)
        except (TypeError, ValueError):
            row_mid = 0
        if row_mid == mid:
            matched_indices.append(idx)

    if not matched_indices:
        unscanned, completed = _summarize(copied_lines)
        return {
            'matched': False,
            'in_order': False,
            'material_id': mid,
            'hit_item_id': None,
            'over_planned': False,
            'unscanned_count': unscanned,
            'completed_count': completed,
            'lines': copied_lines,
            'message': '该物料不在当前领料单明细中，请核对是否错拿或先补充单据明细',
        }

    target_idx = matched_indices[0]
    for idx in matched_indices:
        row = copied_lines[idx]
        target = max(0.0, _safe_qty(row.get('quantity'), 0.0))
        scanned = max(0.0, _safe_qty(row.get('scanned_qty'), 0.0))
        if scanned + _QTY_EPS < target:
            target_idx = idx
            break

    hit_row = copied_lines[target_idx]
    prev_scanned = max(0.0, _safe_qty(hit_row.get('scanned_qty'), 0.0))
    new_scanned = round(prev_scanned + step_val, 4)
    hit_row['scanned_qty'] = new_scanned
    target_qty = max(0.0, _safe_qty(hit_row.get('quantity'), 0.0))
    over_planned = new_scanned > target_qty + _QTY_EPS

    unscanned, completed = _summarize(copied_lines)
    return {
        'matched': True,
        'in_order': True,
        'material_id': mid,
        'hit_item_id': hit_row.get('id'),
        'hit_index': target_idx,
        'new_scanned_qty': new_scanned,
        'target_qty': target_qty,
        'over_planned': over_planned,
        'unscanned_count': unscanned,
        'completed_count': completed,
        'lines': copied_lines,
        'message': '已核料累加' + ('（当前已超出本行数量）' if over_planned else ''),
    }


def validate_mobile_requisition_overrides(
    items_payload: list[dict] | None,
    existing_item_map: dict[int, dict] | None,
    *,
    unconfirmed_unscanned_count: int = 0,
    confirm_unscanned: bool = False,
) -> tuple[bool, dict, str]:
    """校验手机端工单领料过账提交的实发微调与未全扫二次确认门槛。"""
    item_map = existing_item_map or {}
    if not item_map:
        return False, {}, '领料单没有任何明细，不能过账'

    try:
        unscanned = int(unconfirmed_unscanned_count or 0)
    except (TypeError, ValueError):
        unscanned = 0
    if unscanned > 0 and not confirm_unscanned:
        return (
            False,
            {'requires_confirm': True, 'unscanned_count': unscanned},
            f'仍有 {unscanned} 项物料未扫码核对，请确认实发无误后再次提交过账',
        )

    updates: dict[int, float] = {}
    changed = False
    seen_ids: set[int] = set()
    for row in (items_payload or []):
        if not isinstance(row, dict):
            return False, {}, '明细覆盖参数格式无效'
        raw_item_id = row.get('item_id')
        try:
            item_id = int(raw_item_id)
        except (TypeError, ValueError):
            return False, {}, '明细行 ID 无效'
        if item_id in seen_ids:
            return False, {}, f'明细行 #{item_id} 存在重复提交'
        seen_ids.add(item_id)
        if item_id not in item_map:
            return False, {}, f'明细行 #{item_id} 不属于当前领料单'

        raw_qty = row.get('quantity')
        if raw_qty is None or isinstance(raw_qty, bool):
            return False, {}, f'明细行 #{item_id} 实发数量不能为空'
        try:
            parsed_qty = float(raw_qty)
        except (TypeError, ValueError):
            return False, {}, f'明细行 #{item_id} 实发数量格式无效'
        if not math.isfinite(parsed_qty) or parsed_qty <= _QTY_EPS:
            return False, {}, f'明细行 #{item_id} 实发数量必须大于 0'

        if parsed_qty > 10**12:
            return False, {}, f'明细行 #{item_id} 实发数量过大'
        orig_qty = float(item_map[item_id].get('quantity') or 0)
        if parsed_qty == orig_qty:
            updates[item_id] = orig_qty
            continue
        rounded_qty = float(Decimal(str(parsed_qty)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
        if rounded_qty <= 0:
            return False, {}, f'明细行 #{item_id} 实发数量保留两位小数后必须大于 0'

        updates[item_id] = rounded_qty
        if abs(rounded_qty - orig_qty) > _QTY_EPS:
            changed = True

    return True, {'updates': updates, 'changed': changed}, ''
