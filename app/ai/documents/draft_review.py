"""AI-C10 分离当前单据定位与草稿只读检查"""
import re
from ai.reply_cards import _ai_json_response
from core.settings import allow_negative_stock, location_management_enabled, purchase_in_order_requires_order
from flask import url_for
from models import AdjustmentOrder, InOrder, InventoryCheck, OutOrder, TransferOrder
from services.purchase_line_checks import is_purchase_in_order
from services.stock_primitives import get_warehouse_stock_quantities
from services.warehouse_validation import validate_inventory_warehouse
from utils import normalize_stock_quantity, round_to_2_decimals


def _ai_context_order_from_url(page_url):
    patterns = [
        ('in_order', InOrder, r'/in_order/(\d+)', 'in_order_detail'),
        ('out_order', OutOrder, r'/out_order/(\d+)', 'out_order_detail'),
        ('transfer', TransferOrder, r'/transfer/(\d+)', 'transfer_detail'),
        ('adjustment', AdjustmentOrder, r'/adjustment/(\d+)', 'adjustment_detail'),
        ('check', InventoryCheck, r'/check/(\d+)', 'check_detail'),
    ]
    for module_key, model, pattern, endpoint in patterns:
        match = re.search(pattern, page_url or '')
        if match:
            order = model.query.get(int(match.group(1)))
            if order and (module_key != 'adjustment' or order.status != 'deleted'):
                return module_key, order, endpoint
    return None, None, None


def _ai_check_draft(module_key, order):
    issues = []
    cards = []
    if not order:
        return '请先打开一张草稿单据，再让我检查。', cards
    status = getattr(order, 'status', '')
    if status != 'pending':
        issues.append(f'当前状态不是草稿，而是 {status}。')
    items = list(getattr(order, 'items', []) or [])
    if not items:
        issues.append('没有明细行，不能提交。')
    warehouse = None
    if module_key in ('out_order', 'check', 'adjustment'):
        warehouse, warehouse_error = validate_inventory_warehouse(getattr(order, 'warehouse', None))
        if not warehouse:
            fallback_msg = {
                'out_order': '出库单未指定有效仓库',
                'check': '盘点单未指定有效仓库',
                'adjustment': '调整单未指定有效仓库',
            }[module_key]
            issues.append(warehouse_error or fallback_msg)
    elif module_key == 'transfer':
        warehouse, warehouse_error = validate_inventory_warehouse(
            getattr(order, 'from_warehouse', None) or getattr(order, 'from_location', None),
        )
        if not warehouse:
            issues.append(warehouse_error or '调拨单未指定有效调出仓库')
    warehouse_stock = get_warehouse_stock_quantities(warehouse) if warehouse else {}
    use_location = location_management_enabled()
    seen = set()
    loss_totals = {}
    loss_materials = {}
    uncounted_count = 0
    for item in items:
        material = getattr(item, 'material', None)
        code = material.code if material else str(getattr(item, 'material_id', ''))
        if module_key == 'check':
            if not getattr(item, 'has_actual_count', False):
                uncounted_count += 1
            else:
                actual = round_to_2_decimals(getattr(item, 'actual_stock', 0) or 0)
                if actual < 0:
                    issues.append(f'{code} 实盘数量不能为负数。')
            area = (getattr(item, 'area', None) or '').strip()
            if use_location and not area:
                issues.append(f'{code} 缺少库位/区域（库位管理已启用）。')
            if use_location and material:
                dup_key = (material.id, area)
                if dup_key in seen:
                    issues.append(f'{code}（库位 {area}）在明细中重复出现，请合并。')
                seen.add(dup_key)
            continue
        if module_key == 'adjustment':
            raw_qty = getattr(item, 'quantity', 0) or 0
            abs_qty = round_to_2_decimals(abs(raw_qty))
            if abs_qty <= 0:
                issues.append(f'{code} 调整数量必须大于 0。')
            loc = (getattr(item, 'location', None) or '').strip()
            if use_location and not loc:
                issues.append(f'{code} 缺少库位（库位管理已启用）。')
            if getattr(order, 'adjustment_type', '') == 'loss' and material and abs_qty > 0:
                loss_totals[material.id] = round_to_2_decimals(loss_totals.get(material.id, 0) + abs_qty)
                loss_materials[material.id] = material
            continue
        qty = round_to_2_decimals(getattr(item, 'quantity', 0) or 0)
        if qty <= 0:
            issues.append(f'{code} 数量必须大于 0。')
        if material and material.id in seen:
            issues.append(f'{code} 在明细中重复出现，请合并。')
        if material:
            seen.add(material.id)
        if module_key in ('out_order', 'transfer') and material and qty > warehouse_stock.get(material.id, 0) and not allow_negative_stock():
            current_stock = normalize_stock_quantity(warehouse_stock.get(material.id, 0))
            issues.append(f'{code} 待出 {qty}，仓库库存仅 {current_stock}，库存不足。')
    if module_key == 'check' and uncounted_count > 0:
        issues.append(f'尚有 {uncounted_count} 条明细未录入实盘，请确认是否漏盘。')
    if module_key == 'adjustment' and loss_totals and not allow_negative_stock():
        for mat_id, total_loss in loss_totals.items():
            current_stock = normalize_stock_quantity(warehouse_stock.get(mat_id, 0))
            if total_loss > current_stock:
                mat = loss_materials[mat_id]
                issues.append(f'{mat.code} 累计盘亏 {total_loss}，仓库库存仅 {current_stock}，库存不足。')
    if module_key == 'in_order':
        if is_purchase_in_order(order) and purchase_in_order_requires_order() and not getattr(order, 'source_purchase_order_id', None):
            issues.append('采购入库要求关联采购订单，当前草稿没有来源采购订单。')
    if module_key == 'transfer':
        if not getattr(order, 'from_location', '') or not getattr(order, 'to_location', ''):
            issues.append('调出/调入仓库不能为空。')
        if getattr(order, 'from_location', '') == getattr(order, 'to_location', ''):
            issues.append('调出仓库和调入仓库不能相同。')
    order_no = getattr(order, 'order_no', '') or getattr(order, 'transfer_no', '') or getattr(order, 'adjustment_no', '') or getattr(order, 'check_no', '')
    if issues:
        reply = f'草稿 {order_no} 检查发现 {len(issues)} 个问题，先处理后再提交：\n' + '\n'.join(f'- {issue}' for issue in issues[:8])
    else:
        reply = f'草稿 {order_no} 检查通过：物料、数量和状态没有发现明显阻塞项。提交前仍建议人工核对仓库、业务类型和备注。'
    for issue in issues[:8]:
        cards.append({'title': '提交前检查', 'meta': issue})
    return reply, cards


def _ai_draft_check_response(message, context=None):
    compact = (message or '').replace(' ', '')
    if not any(word in compact for word in ('检查当前草稿', '检查草稿', '提交前检查', '能不能提交', '检查单据')):
        return None
    module_key, order, endpoint = _ai_context_order_from_url((context or {}).get('page_url') or '')
    reply, cards = _ai_check_draft(module_key, order)
    actions = [{'label': '打开单据', 'url': url_for(endpoint, id=order.id)}] if order and endpoint else []
    return _ai_json_response(reply, cards, actions)


def _ai_handle_draft_check_request(payload):
    payload = payload or {}
    context = {'page_url': (payload.get('page_url') or '').strip()}
    return _ai_draft_check_response('检查当前草稿', context)


def _adjustment_kind(message, adjustment_type_override):
    text = (message or '')
    if adjustment_type_override in ('loss', 'surplus'):
        adjustment_type = adjustment_type_override
        type_label = '盘盈' if adjustment_type == 'surplus' else '盘亏/报废'
    else:
        loss_keywords = ('报废', '损坏', '盘亏', '损耗', '丢失', '少了', '坏')
        surplus_keywords = ('盘盈', '多出', '溢余', '多了')
        if any(k in text for k in loss_keywords):
            adjustment_type = 'loss'
            type_label = '盘亏/报废'
        elif any(k in text for k in surplus_keywords):
            adjustment_type = 'surplus'
            type_label = '盘盈'
        else:
            # 默认按盘亏处理（调整单最常见场景是处理差异/报废）
            adjustment_type = 'loss'
            type_label = '盘亏（默认）'
    return adjustment_type, type_label


def _draft_intent_response(intent, draft, error):
    if error:
        return _ai_json_response(error)
    if intent == 'create_out_order_draft':
        reply = f'已生成领料单草稿 {draft["order_no"]}，请打开检查后再提交。'
    elif intent == 'create_in_order_draft':
        reply = f'已生成入库单草稿 {draft["order_no"]}，请打开检查后再提交。'
    elif intent == 'create_transfer_draft':
        reply = f'已生成调拨单草稿 {draft["order_no"]}（{draft["from_location"]} → {draft["to_location"]}），请打开检查后再提交。'
    elif intent == 'create_check_draft':
        reply = f'已生成盘点单草稿 {draft["order_no"]}，系统库存已自动填入，请盘点后录入实际数量。'
    elif intent == 'create_adjustment_draft':
        reply = f'已生成调整单草稿 {draft["order_no"]}（{draft["adjustment_type"]}），请打开检查后再提交。'
    else:
        raise ValueError(intent)
    return _ai_json_response(reply, draft['items'], [{'label': '打开草稿', 'url': draft['url']}])
