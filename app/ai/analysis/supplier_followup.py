"""AI-C11 按供应商列出采购订单跟进信息，不发送外部消息。"""
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from ai.workbench_intents import _ai_is_supplier_followup_question
from datetime import date, timedelta
from flask import url_for
from models import PurchaseOrder, PurchaseOrderItem, Supplier
from services.purchase_monitor import purchase_order_status_label
from ai.legacy import report_prices_visible as _ai_report_prices_visible
from ai.purchase_workbench_queries import _ai_top_supplier_by_recent_purchase
from ai.workbench_intents import _ai_is_supplier_profile_question


def _ai_supplier_from_message(message):
    text = (message or '').strip()
    if not text:
        return None
    suppliers = Supplier.query.order_by(Supplier.code.asc(), Supplier.name.asc()).all()
    compact = text.replace(' ', '').lower()
    exact_hits = []
    fuzzy_hits = []
    for supplier in suppliers:
        code = (supplier.code or '').strip()
        name = (supplier.name or '').strip()
        code_key = code.replace(' ', '').lower()
        name_key = name.replace(' ', '').lower()
        if code and (text == code or compact == code_key):
            exact_hits.append(supplier)
        elif name and (text == name or compact == name_key):
            exact_hits.append(supplier)
        elif code_key and code_key in compact:
            fuzzy_hits.append((len(code_key), supplier))
        elif name_key and name_key in compact:
            fuzzy_hits.append((len(name_key), supplier))
    if exact_hits:
        return exact_hits[0]
    if fuzzy_hits:
        fuzzy_hits.sort(key=lambda row: row[0], reverse=True)
        return fuzzy_hits[0][1]
    return None


def _ai_purchase_followup_orders(supplier=None):
    """按行确认日期和有效待收量筛选，不能先截取其他供应商的前 N 张。"""
    from ai.read_queries import pending_purchase_lines
    base, due = pending_purchase_lines()
    if supplier is not None:
        base = base.filter(PurchaseOrder.supplier_id == supplier.id)
    groups = {}
    for item, order, remaining in (base.filter(due <= date.today() + timedelta(days=3))
                                   .order_by(due, PurchaseOrder.id, PurchaseOrderItem.id)):
        groups.setdefault(order, []).append((item, remaining, item.confirmed_receipt_date or order.expected_date))
    return groups


def _ai_supplier_followup_response(message, context=None, force=False):
    if not force and not _ai_is_supplier_followup_question(message):
        return None
    if not _ai_capability_allowed('purchase_insights'):
        return _ai_permission_denied_response('purchase_insights')

    from ai.read_queries import _number
    supplier = _ai_supplier_from_message(message)
    orders = _ai_purchase_followup_orders(supplier)

    if not orders:
        actions = [{'label': '采购工作台', 'url': '#', 'prompt': '采购工作台'}]
        if supplier:
            actions.append({'label': '供应商画像', 'url': '#', 'prompt': f'供应商采购画像 {supplier.name}'})
        return _ai_json_response(
            '当前没有找到需要催交的逾期或 3 天内到货采购订单。',
            [],
            actions,
        )

    today_value = date.today()
    grouped = {}
    for order in orders:
        key = order.supplier_id or 0
        grouped.setdefault(key, {
            'supplier': order.supplier,
            'orders': [],
        })['orders'].append(order)

    cards = []
    message_blocks = []
    for group in grouped.values():
        supplier_obj = group['supplier']
        supplier_name = supplier_obj.name if supplier_obj else '未指定供应商'
        contact = supplier_obj.contact if supplier_obj else ''
        phone = supplier_obj.phone if supplier_obj else ''
        group_orders = group['orders']
        overdue_count = 0
        line_texts = []
        for order in group_orders:
            due = orders[order][0][2]
            if due < today_value:
                overdue_count += 1
            item_summaries = []
            for item, remain_qty, line_due in orders[order]:
                material = item.material
                unit_name = material.unit.name if material and material.unit else ''
                label = f'{material.code} {material.name} {material.spec or ""}' if material else str(item.material_id)
                item_summaries.append(f'{label} {_number(remain_qty)}{unit_name}（预计 {line_due}）')
            line_texts.append(f'- {order.order_no}：未到货：{"；".join(item_summaries)}')
            cards.append({
                'title': f'催交 {order.order_no}',
                'meta': f'供应商 {supplier_name}；最早预计到货 {due}；状态 {purchase_order_status_label(order.status)}',
                'url': url_for('purchase_order_detail', id=order.id),
            })

        greeting_name = contact or supplier_name
        block = [
            f'**{supplier_name} 催交通知草稿**',
            f'{greeting_name}您好，以下采购订单请协助确认发货/到货进度：',
            *line_texts,
            '请回复每张订单的预计发货时间、预计到货时间；如有缺料、延期或数量差异，请同步原因和可替代方案。谢谢。',
        ]
        if phone:
            block.append(f'联系人电话：{phone}')
        if overdue_count:
            block.append(f'跟进重点：其中 {overdue_count} 张已逾期，请优先确认。')
        message_blocks.append('\n'.join(block))

    reply = (
        f'已按供应商生成 {len(message_blocks)} 段催交话术，覆盖 {len(orders)} 张逾期或 3 天内到货采购订单。'
        '\n\n'
        + '\n\n---\n\n'.join(message_blocks)
        + '\n\n以上只是话术草稿，系统没有自动发送消息，也没有修改采购订单。'
    )
    return _ai_json_response(
        reply,
        cards,
        [
            {'label': '采购工作台', 'url': '#', 'prompt': '采购工作台'},
            {'label': '采购订单', 'url': url_for('purchase_order_list')},
            {'label': '供应商画像', 'url': '#', 'prompt': '供应商采购画像'},
        ],
    )


def _ai_supplier_profile_response(message, context=None, force=False):
    if not force and not _ai_is_supplier_profile_question(message):
        return None
    if not _ai_capability_allowed('purchase_insights'):
        return _ai_permission_denied_response('purchase_insights')

    supplier = _ai_supplier_from_message(message) or _ai_top_supplier_by_recent_purchase()
    if not supplier:
        return _ai_json_response(
            '还没有找到可分析的供应商。你可以输入“供应商画像 供应商名称”，或先在供应商档案、采购订单、采购入库中维护数据。',
            [],
            [
                {'label': '供应商档案', 'url': url_for('supplier_list')},
                {'label': '采购订单', 'url': url_for('purchase_order_list')},
            ],
        )

    from ai.analysis.supplier_profile import build_supplier_profile
    return _ai_json_response(*build_supplier_profile(supplier, prices_visible=_ai_report_prices_visible))
