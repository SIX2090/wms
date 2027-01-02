"""AI-C11 按供应商列出采购订单跟进信息，不发送外部消息。"""
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from ai.workbench_intents import _ai_is_supplier_followup_question
import re
from datetime import date, timedelta
from flask import url_for
from models import Material, PurchaseOrder, PurchaseOrderItem, Supplier
from sqlalchemy.orm import joinedload
from services.purchase_monitor import pending_purchase_lines, purchase_order_status_label
from ai.legacy import report_prices_visible as _ai_report_prices_visible
from ai.purchase_workbench_queries import _ai_top_supplier_by_recent_purchase
from ai.workbench_intents import _ai_is_supplier_profile_question


# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
def _supplier_scope(message):
    """区分没有指定供应商、指定但未找到、命中多个候选。"""
    text = re.sub(r'\s+', '', message or '').casefold()
    matches = []
    for supplier in Supplier.query.all():
        code = (supplier.code or '').strip().casefold()
        name = re.sub(r'\s+', '', supplier.name or '').casefold()
        if (code and re.search(r'(?<![a-z0-9_.-])' + re.escape(code) + r'(?![a-z0-9_.-])', text)
                or name and name in text):
            matches.append(supplier)
    if matches:
        return (matches[0], False) if len(matches) == 1 else (None, True)
    # 通用跟进可以覆盖全部，显式供应商名称或编码不允许扩大范围。
    subject = re.sub(r'^(?:请|帮我|给|为|查一下|查询|查|看看|向|写|生成|查看|分析|显示)+', '', text)
    subject = re.sub(r'(?:供应商|供方)(?:采购)?(?:画像|评估|分析|表现|风险|档案)', '', subject)
    subject = re.sub(r'(?:供应商|供方)?(?:采购)?(?:催交|催货|到货催促|跟进)(?:话术|通知|消息)?', '', subject)
    subject = subject.strip('，。！？?的:：')
    unspecified = not subject or re.fullmatch(
        r'(?:把|这几天|近几天|要|采购|分开|分别|全部|所有|哪些|按|的|写|生成|发货|提醒|催|供应商|逾期|消息|通知|话术)+',
        subject)
    return None, not unspecified


def _ai_supplier_from_message(message):
    return _supplier_scope(message)[0]


def _ai_purchase_followup_orders(supplier=None):
    """按行确认日期和有效待收量筛选，不能先截取其他供应商的前 N 张。"""
    base, segments = pending_purchase_lines()
    due = segments.due
    if supplier is not None:
        base = base.filter(PurchaseOrder.supplier_id == supplier.id)
    groups = {}
    rows = (base.filter(due <= date.today() + timedelta(days=3))
            .options(joinedload(PurchaseOrder.supplier),
                     joinedload(PurchaseOrderItem.material).joinedload(Material.unit))
            .order_by(due, PurchaseOrder.id, PurchaseOrderItem.id))
    for item, order, remaining, expected, _ in rows:
        groups.setdefault(order, []).append((item, remaining, expected))
    return groups


def _ai_supplier_followup_response(message, context=None, force=False):
    if not force and not _ai_is_supplier_followup_question(message):
        return None
    if not _ai_capability_allowed('purchase_insights'):
        return _ai_permission_denied_response('purchase_insights')

    from ai.read_queries import _number
    supplier, unresolved = _supplier_scope(message)
    if unresolved:
        return _ai_json_response('请核对并指定一个供应商全名或编码，未生成催交话术。')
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

    supplier, unresolved = _supplier_scope(message)
    if unresolved:
        return _ai_json_response('请核对并指定一个供应商全名或编码，未选定供应商。')
    supplier = supplier or _ai_top_supplier_by_recent_purchase()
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
