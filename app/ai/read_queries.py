"""Deterministic read-only answers for existing assistant queries.

AI_TASK: AI-C01
AI_FIX_TASK: AI-C01-FIX-TRANSIT-20261227-001
AI_FIX_TASK: WMS-AI-THINK-001-FIX-REPORTS
AI_TASK: WMS-AI-THINK-001-SCOPE
# AI_FIX_TASK: WMS-AI-THINK-001-TRACE
# AI_FIX_TASK: WMS-AI-THINK-001-OPS
# AI_FIX_TASK: WMS-AI-THINK-001-FIX-STOCK-QUESTION
AI_TASK: AI-C01-FIX-PRICE-20261216-001
Fix: AI-C01-FIX-TEXT-QUERIES-20261101-001
Only query facts are inherited from recent user turns. Never inherit an action,
assistant instruction, or confirmation; this module cannot create documents.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlencode
import re

from flask import current_app, url_for
from ai.analysis.shortage import stock_demand_reply
from ai.quantity_reasoning import arithmetic_reply
# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
from ai.read_answers import can_query, read_answers
from ai.read_scope import (
    _COMPLETED, _CREATED, _DOCUMENT_DATE,
    _is_issue_quantity, _issue_materials, _named_requisition_picker,
    _QUERY_PERIOD, _arrival_subject, _attributes, _canonical_spec, _explicit_materials, _mark_live_read,
    _material_title, _movement_materials, _movement_types, _named_materials, _number, _unresolved_subject, _warehouse, is_purchase_arrival_query,
)

from models import Employee, InOrder, InOrderItem, Material, OutOrder, OutOrderItem, PurchaseOrder, PurchaseOrderItem, StockTransaction, Supplier
from ai.help_intents import _ai_is_page_navigation_question
from ai.inventory_intents import _ai_parse_flow_time_range
from ai.stock_context import _WAREHOUSE_AVAILABILITY, _query_turn
from ai.order_lookup import _ai_find_orders
from ai.reply_cards import _ai_json_response, _ai_material_payload, _ai_permission_denied_response
from services.purchase_monitor import build_purchase_order_execution
from services.report_filters import _document_warehouse_scope, _warehouse_scoped_txn_condition
from services.report_request import REPORT_BUSINESS_TYPE_WHITELIST
from services.stock_primitives import _filter_txn_list_by_warehouse_scope, get_active_warehouses, get_default_warehouse, get_warehouse_stock_quantities
from sqlalchemy.orm import joinedload

from db import db
from ai.legacy import report_prices_visible


def material_label_parts(token):
    match = re.fullmatch(r'([A-Za-z]*\d[A-Za-z0-9*./×_-]*)([\u4e00-\u9fff].+)', token or '')
    return {'name':match[2], 'spec':match[1]} if match else {'name':'', 'spec':''}


def parse_material_segments(text):
    """Require a quantity delimiter or a unit, never split digits inside a code."""
    unit = r'(?:个|只|套|件|箱|包|PCS|pcs|公斤|千克|kg|KG|米|支|条|根|台|卷)'
    rows = []
    for segment in re.split(r'[\r\n,，;；、]+', text or ''):
        segment = segment.strip()
        if not segment or re.match(r'^(仓库|库位|客户|备注|请登记)', segment):
            continue
        reaffirm = bool(re.match(r'^再确认一下\s+', segment))
        if reaffirm:
            segment = re.sub(r'^再确认一下\s+', '', segment, count=1)
        # An explicit code/name[/spec]/quantity line preserves all identifier
        # digits and the complete name. Never strip a verb from a material name.
        lead_stripped = re.sub(
            r'^(?:【[^】]*】\s*)?(?:(?:请(?:帮我)?|帮我)?(?:开(?:一张)?|生成|创建|新增|做一张)?'
            r'(?:送货单|采购入库单?|入库单?|领料单?|出库单?|销售出库单?|到货通知|发货通知)(?:草稿)?\s*[:：]?\s*'
            r'|(?:今天|明天|后天|上午|下午|晚上)?\s*(?:发货|送货|出货|来货|到货|发|送)\s*[:：]?\s*)',
            '', segment
        )
        structured_pattern = (
            r'([A-Za-z0-9][A-Za-z0-9_.*/×\-]*)\s+([^\s\d][^\s]*)\s+'
            r'(?:(.+?)\s+)?(-?\d+(?:\.\d+)?)\s*(' + unit + r')?'
        )
        structured_source = segment
        structured = re.fullmatch(structured_pattern, segment)
        if not (structured and re.search(r'[\u4e00-\u9fff]', structured[2])) and lead_stripped and lead_stripped != segment:
            candidate = re.fullmatch(structured_pattern, lead_stripped)
            if candidate and re.search(r'[\u4e00-\u9fff]', candidate[2]):
                structured = candidate
                structured_source = lead_stripped
        if structured and re.search(r'[\u4e00-\u9fff]', structured[2]):
            if 0 < Decimal(structured[4]) <= 1_000_000_000:
                row = {'code':structured[1], 'name':structured[2],
                       'parsed_name':structured[2], 'spec':structured[3] or '',
                       'quantity':float(structured[4]), 'unit':structured[5] or '', 'raw':structured_source}
                if not (reaffirm and any(all(previous.get(k,'') == row.get(k,'') for k in ('code','name','spec','quantity','unit')) for previous in rows)):
                    rows.append(row)
            continue
        spaced = list(re.finditer(r'([^\s]{2,80})\s+(-?\d+(?:\.\d+)?)\s*(' + unit + r')?(?=\s|$)', segment))
        compact = [m for m in re.finditer(r'([^\s]{2,80}?)\s*(-?\d+(?:\.\d+)?)\s*(' + unit + r')(?=\s|$)', segment)
                   if not any(m.start() < s.end() and m.end() > s.start() for s in spaced)]
        for match in sorted([*spaced, *compact], key=lambda m:m.start()):
            token = match[1]
            # Only a complete document directive immediately before an identifier
            # is removable. 开关/发电机/送风机 and similar names stay literal.
            token = re.sub(r'^(?:请(?:帮我)?|帮我)?(?:开(?:一张)?|生成|创建|新增|做一张)?(?:领料单|领料|出库单|出库|采购入库|入库单|入库)(?:草稿)?(?=[A-Za-z0-9])', '', token)
            token = re.sub(r'^(?:今天|明天|后天)?(?:发货|送货|发|送)(?=[A-Za-z0-9])', '', token)
            ambiguous_code = match in compact and (token[-1:].isdigit() or re.fullmatch(r'[A-Za-z0-9_.-]+', token))
            if len(token) < 2 or ambiguous_code or not 0 < Decimal(match[2]) <= 1_000_000_000:
                continue
            parts = material_label_parts(token)
            row = {'name':token,'quantity':float(match[2]),'unit':match[3] or '', 'raw':match[0],
                   'parsed_name':parts['name'], 'spec':parts['spec']}
            if not (reaffirm and any(all(previous.get(k,'') == row.get(k,'') for k in ('code','name','spec','quantity','unit')) for previous in rows)):
                rows.append(row)
    return rows


def supplier_label(text):
    """Parse sender-before-verb and the accepted 发供应商 notice form."""
    patterns = (
        r'^\s*【([^】\r\n]{2,40})】\s*(?:今天|明天|后天)?(?:发货|送货|来货|到货)',
        r'(?:今天|明天|后天|上午|下午|晚上)\s*([\u4e00-\u9fffA-Za-z0-9_\-]{2,30}?)\s*(?:发货|送货|发|送)(?=\s*\d)',
        r'(?:今天|明天|后天|上午|下午|晚上)?\s*(?:发货|送货|出货|发|送)\s*([\u4e00-\u9fffA-Za-z0-9_\-]{2,30})',
        r'(?:供应商|厂家)\s*[:：]\s*([\u4e00-\u9fffA-Za-z0-9_\-]{2,30})',
    )
    for index, pattern in enumerate(patterns):
        match = re.search(pattern, text or '')
        if match:
            value = match[1]
            if index == 0 and value in {'供应商', '厂家'}:
                return ''
            if index == 2 and not parse_material_segments((text or '')[match.end():]):
                continue
            if value not in {'货', '货单', '送货单', '出货通知', '通知', '一下', '供应商', '厂家', '清单'}:
                return value
    return ''





def _stock_response(message, history):
    if (re.search('库存|结存', message) and (date_match := _QUERY_PERIOD.search(message))
            and date_match[0] not in ('今天', '今日') and not re.search('流水|在途|采购净缺口|需料|领料|够不够', message)):
        return _ai_json_response('请在库存台账核对指定日期的结存，不能用当前库存代替。')
    state = None
    # History can supply object facts, never instructions or write operations.
    for turn in (history if isinstance(history, list) else [])[-20:]:
        if isinstance(turn, dict) and turn.get('role') == 'user' and isinstance(turn.get('content'), str):
            state = _query_turn(turn['content'], state)
    state = _query_turn(message, state)
    if state is None:
        return None
    if not can_query('warehouse_insights'):
        return _ai_permission_denied_response('warehouse_insights')
    if state.get('error'):
        return _ai_json_response(state['error'])
    # 单一物料问结存时使用库存查询已有的 warehouse_id=0 口径。
    # 明确仓库、需求缺口、账差追溯仍须限定单仓，不用别仓数量判断可领。
    balance = (len(state['materials']) == 1 and not state.get('warehouse')
               and not state.get('demand') and not state.get('unit_question')
               and not re.search('不对|为什么|不准|差异|对不上|领用|领料|可用|能发|可领|够用', message)
               and get_default_warehouse() is not None)
    if state.get('all_warehouses') or balance:
        if len(state['materials']) != 1 or state.get('demand'):
            return _ai_json_response('请明确一个物料和领用仓库，不能把不同物料或不同仓库混合判断需求缺口。')
        material = state['materials'][0]
        unit = material.unit.name if material.unit else ''
        warehouses = state['comparison_warehouses'] if state.get('combine_two') else get_active_warehouses()
        if not warehouses:
            return _ai_json_response(f'{_material_title(material)}：没有可查询的启用仓库，未取得库存数量，请核对仓库设置。')
        _mark_live_read()
        rows = [(wh, Decimal(str(get_warehouse_stock_quantities(wh).get(material.id, 0) or 0)))
                for wh in warehouses]
        total = sum(qty for _, qty in rows)
        title = _material_title(material)
        scope = '两个仓库' if state.get('combine_two') else '全部启用仓库'
        lines = [f'{title}，{scope}库存合计 {_number(total)}{unit}。']
        actions, cards = [], []
        for wh, qty in sorted(rows, key=lambda row: row[1] == 0):
            if state.get('all_warehouses'):
                lines.append(f'{wh.name}：{_number(qty)}{unit}')
                cards.append({'title': wh.name, 'meta': f'{title}，库存 {_number(qty)}{unit}'})
            else:
                lines.append(f'{wh.name}：库存 {_number(qty)}{unit}')
            if qty:
                actions.append({'label': f'查看{wh.name}库存',
                                'url': url_for('stock_query', warehouse_id=wh.id, search=material.code)})
        if not state.get('combine_two'):
            url = url_for('stock_query', warehouse_id=0, search=material.code)
            actions.append({'label': '查看全部仓库库存', 'url': url})
            if not state.get('all_warehouses'):
                card = _ai_material_payload(material, quantity=float(total))
                card.update(title=title + '（全部启用仓库）',
                            warehouse=scope, url=url)
                cards.append(card)
        return _ai_json_response('\n'.join(lines), cards, actions)
    warehouse = state.get('warehouse') or get_default_warehouse()
    if not warehouse:
        cards = [{'title':f'{m.code} {m.name}', 'meta':'未选择仓库，未查询库存数量。'} for m in state['materials']]
        return _ai_json_response('请选择仓库；系统没有可用的默认仓库，尚未查询 ' + '、'.join(m.code for m in state['materials']) + ' 的库存。', cards)
    materials = state['materials']
    stock = get_warehouse_stock_quantities(warehouse)
    _mark_live_read()
    cards = []
    for material in materials:
        card = _ai_material_payload(material, quantity=stock.get(material.id, 0))
        card.update(title=_material_title(material), warehouse=warehouse.name)
        cards.append(card)
    if len(materials) > 1:
        reply = ('请明确物料编码，存在多个候选，不能混合计算需求缺口。' if state.get('demand') else
                 f'仓库「{warehouse.name}」匹配到 {len(materials)} 种物料，按编码和规格分别列出，不混合合计。')
        return _ai_json_response(reply, cards)
    material = materials[0]
    unit = material.unit.name if material.unit else ''
    current = Decimal(str(stock.get(material.id, 0) or 0))
    scope = '仓库' if state.get('warehouse') else '默认仓库'
    reply = f'{scope}「{warehouse.name}」物料 {material.code} {material.name}（{material.spec or "无规格"}），库存 {_number(current)}{unit}。'
    if material.brand:
        reply += f'品牌：{material.brand}。'
    if re.search('不对|为什么|不准|差异|对不上', message):
        trace, evidence = _stock_trace(material, warehouse, unit)
        reply += '\n' + trace
        cards.extend(evidence)
    if state.get('unit_question'):
        reply += f'档案单位：{unit or "未配置"}。'
    if state.get('demand'):
        terms = message
        if state.get('supply_terms'):
            terms = '扣除在途 ' + ' '.join(state.get('required_dates', []))
        answer = stock_demand_reply(terms, material.id, warehouse, state.get('quantity'), current, unit)
        if answer is None:
            return _ai_permission_denied_response('purchase_insights')
        reply += answer
    return _ai_json_response(reply, cards, [{'label':'打开库存查询','url':url_for('stock_query',warehouse_id=warehouse.id,search=material.code)}])


def pending_purchase_lines():
    """同采购待办，退货待补计入待收，终止补货不再计入。库存和订单均不写入。"""
    from services.purchase_execution import _purchase_completed_receipts_subquery
    from utils import STOCK_COMPARE_EPSILON

    order, item = PurchaseOrder, PurchaseOrderItem
    opened = order.status.in_(('partial', 'pending'))
    ids = db.select(order.id).where(opened)
    receipts = _purchase_completed_receipts_subquery(order_ids=ids, deduct_returns=True)
    pending = (item.quantity - db.func.coalesce(receipts.c.received_quantity, 0)
               - db.func.coalesce(receipts.c.terminated_quantity, 0))
    base = (db.session.query(item, order, db.func.round(pending, 4))
            .join(order, item.purchase_order_id == order.id)
            .outerjoin(receipts, receipts.c.item_id == item.id)
            .filter(opened, pending > STOCK_COMPARE_EPSILON))
    return base, db.func.coalesce(item.confirmed_receipt_date, order.expected_date)


def _pending_purchases(message):
    """待收按预计交期和有效入库事实判断，不把草稿或预计到货当成已收。"""
    from datetime import date, timedelta

    if not (re.search('采购(?:订单|单)|待到货|还没到货|未到货|应到货|预计.*到货|待收货', message)
            or ('交期' in message and _QUERY_PERIOD.search(message))):
        return None
    if not re.search('待入库|待收|未收|待到|未到货|还没到|应到|预计.*到|逾期|延期|交期', message):
        return None
    if re.search('退货|销售|客户|发货|通知|出库|委外|领料|工单|合同|项目|需求|缺口', message):
        return None
    if re.search(r'PO[A-Za-z0-9_-]*\d|新增|下推|创建|生成|修改|删除|如何|怎么|是什么', _CREATED.sub('', message), re.I):
        return None
    if not can_query('purchase_insights'):
        return _ai_permission_denied_response('purchase_insights')
    if re.search(r'预计|计划|应到', message) and re.search('实际.*(?:入库|到货|收货)|实收', message):
        return _ai_json_response('请分别查询采购订单的预计交期和已完成采购入库单的实际收货，两个日期和数量口径不同。')
    if (re.search(r'下(?:个?月|周|星期|季度)|明年|后年|未来|下旬|上旬|中旬', message)
            or re.search(r'(?:日|号|天|周|月|年|期|\d)(?:之|以)(?:前|后)', message)
            or re.search(r'(?:排除|不含|不算|不要).{0,3}(?:逾期|过期|延期)', message)):
        return _ai_json_response('请明确待收采购单的起止日期和交期条件，确认后再查询。')
    order, item = PurchaseOrder, PurchaseOrderItem
    today = date.today()
    base, due = pending_purchase_lines()
    filters = []
    date_filter = None
    scope = '全部交期'
    if re.search('未填交期|没填交期', message):
        filters.append(due.is_(None))
        scope = '未填预计交期'
    elif re.search('逾期|延期', message):
        filters.append(due < today)
        scope = '已逾期（预计交期早于今天）'
    if _QUERY_PERIOD.search(message):
        due_scope = '' if scope == '全部交期' else scope + '，'
        start, end, period = _movement_period(message)
        if _CREATED.search(message):
            date_filter = db.and_(order.created_at >= start, order.created_at < end + timedelta(days=1))
            scope = due_scope + f'按采购订单创建时间，{period}'
        elif _DOCUMENT_DATE.search(message):
            date_filter = order.date.between(start, end)
            scope = due_scope + f'按采购订单单据日期，{period}'
        else:
            # 交期含本周期尚未到来的日期；实际收发只统计到今天。
            if period == '本周':
                end = start + timedelta(days=6)
            elif period == '本月':
                from calendar import monthrange
                end = start.replace(day=monthrange(start.year, start.month)[1])
            elif period == '今年':
                end = start.replace(month=12, day=31)
            date_filter = due.between(start, end)
            scope = due_scope + f'预计{period}到货'
    warehouse, error = _warehouse(message)
    if error:
        return _ai_json_response(error)
    if warehouse:
        filters.append(item.confirmed_warehouse_id == warehouse.id)
        scope += '，计划到仓「' + warehouse.name + '」'
    suppliers = [s for s in Supplier.query.all()
                 if (s.name and s.name in message) or (s.code and s.code in message)]
    if len(suppliers) > 1 or ('供应商' in message and not suppliers):
        return _ai_json_response('请核对并指定一个供应商全名或编码。')
    if suppliers:
        supplier = suppliers[0]
        filters.append(order.supplier_id == supplier.id)
        scope += '，' + supplier.name
        message = message.replace(supplier.name, '').replace(supplier.code or '', '')
    materials = _movement_materials(message, warehouse)
    if materials is None and _unresolved_subject(message, warehouse, purchase=True):
        return _ai_json_response('未找到指定物料，请核对编码或名称。')
    if materials is not None:
        if len(materials) != 1:
            return _ai_json_response('请核对物料规格、品牌，指定一个物料编码。')
        filters.append(item.material_id == materials[0].id)
        scope += '，' + _material_title(materials[0])
    base = base.filter(*filters)
    query = base.filter(date_filter) if date_filter is not None else base
    count, lines = query.with_entities(db.func.count(db.distinct(order.id)), db.func.count(item.id)).one()
    actions = [{'label': '查看全部未结采购订单', 'url': url_for('purchase_order_list', status='open')}]
    if not count:
        reply = f'{scope}没有符合条件的待收采购订单。'
        if not order.query.first():
            reply += '尚未建立采购订单，无法从手工入库判断应到数量。'
        elif scope.startswith('预计') and base.filter(due.is_(None)).first():
            reply += '另有未填交期的未结订单，可问“哪些采购单还没填交期”。'
        return _ai_json_response(reply, actions=actions)
    rows = (query.options(joinedload(order.supplier), joinedload(item.material).joinedload(Material.unit))
            .order_by(due.is_(None), due, order.id, item.id).limit(20).all())
    cards = []
    for line, po, qty in rows:
        material = line.material
        unit = material.unit.name if material and material.unit else ''
        title = _material_title(material) if material else f'物料ID {line.material_id}'
        supplier = po.supplier.name if po.supplier else '无供应商'
        cards.append({'title': f'{po.order_no} · {title}',
                      'meta': f'{supplier}，预计交期 {line.confirmed_receipt_date or po.expected_date or "未填"}，待收{_number(qty)}{unit}',
                      'url': url_for('purchase_order_detail', id=po.id)})
    reply = f'{scope}有 {count} 张待收采购订单，{lines} 行物料。交期优先采用行确认日期，草稿不计实收。'
    if lines > len(cards):
        reply += '按交期预览前20行。'
    return _ai_json_response(reply, cards, actions)


def _stock_trace(material, warehouse, unit):
    """按库存查询选定的仓库找证据，未完成单据不能用来修正余额。"""
    scope = {'warehouse_id': warehouse.id, 'warehouse': warehouse.name, 'warehouse_code': warehouse.code}
    lines = ['追查结果（仅当前仓库及所选物料）：']
    cards = []
    for label, order, item, key, detail in (
        ('待完成入库', InOrder, InOrderItem, InOrderItem.in_order_id, 'in_order_detail'),
        ('待完成出库', OutOrder, OutOrderItem, OutOrderItem.out_order_id, 'out_order_detail'),
    ):
        rows = (db.session.query(order.id, order.order_no, db.func.sum(item.quantity))
                .join(item, key == order.id).filter(item.material_id == material.id, order.status == 'pending',
                                                    _document_warehouse_scope(order, scope))
                .group_by(order.id, order.order_no).order_by(order.id.desc()).all())
        total = sum(Decimal(str(row[2] or 0)) for row in rows)
        lines.append(f'{label} {len(rows)} 张，合计 {_number(total)}{unit}。')
        for oid, number, qty in rows[:5]:
            cards.append({'title': f'{label} {number}', 'meta': f'{material.code} {_number(qty)}{unit}，尚未过账',
                          'url': url_for(detail, id=oid)})
    locs, condition, wid = _warehouse_scoped_txn_condition(scope)
    txn = StockTransaction
    q = txn.query.filter(txn.material_id == material.id)
    if condition is not None:
        q = q.filter(condition)
    recent = q.order_by(txn.created_at.desc(), txn.id.desc()).limit(30).all()
    recent = _filter_txn_list_by_warehouse_scope(recent, locs, wid)[:5]
    lines.append('最近库存流水：' if recent else '近期未找到可归属此仓的库存流水。')
    for entry in recent:
        stamp = entry.created_at.strftime('%Y-%m-%d %H:%M') if entry.created_at else '日期未填'
        sign = '+' if (entry.quantity or 0) > 0 else ''
        lines.append(f'{stamp}  {sign}{_number(entry.quantity)}{unit}')
    lines.append('草稿不影响现有余额。请核对实物、流水和盘点记录，不能仅凭余额判定差错原因。')
    return '\n'.join(lines), cards


def _purchase_progress(message):
    numbers = re.findall(r'(?i)(?<![A-Za-z0-9])PO[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*', message)
    if not numbers or not re.search(r'查|订购|已收|欠|未收|待收|待入库|待到货|未入库|催交|还要催|进度|还差|还.*没.*入库|入库多少', message):
        return None
    if not can_query('purchase_insights'):
        return _ai_permission_denied_response('purchase_insights')
    if len({number.upper() for number in numbers}) != 1:
        return _ai_json_response('请明确一张采购订单编号。')
    order = PurchaseOrder.query.filter(db.func.lower(PurchaseOrder.order_no) == numbers[0].lower()).first()
    if not order:
        return _ai_json_response(f'没有找到采购订单 {numbers[0]}。')
    execution = build_purchase_order_execution(order)
    progress = '部分收货，' if order.status == 'partial' else ''
    lines = [f'采购订单 {order.order_no}，{progress}以下数量按全部明细及已完成的关联入库统计：']
    cards = []
    for item in order.items:
        row = execution[item.id]
        material = item.material
        unit = material.unit.name if material and material.unit else ''
        remaining = max(Decimal(str(row['order_quantity'])) - Decimal(str(row['fulfilled_quantity'])), Decimal(0))
        description = f'订购 {_number(row["order_quantity"])}{unit}，已入库 {_number(row["completed_quantity"])}{unit}，'
        if row['returned_quantity']:
            description += f'已退货 {_number(row["returned_quantity"])}{unit}，净收 {_number(row["net_quantity"])}{unit}，'
            terminated = Decimal(str(row['fulfilled_quantity'])) - Decimal(str(row['net_quantity']))
            if terminated > 0:
                description += f'终止补货 {_number(terminated)}{unit}，'
        if order.status in ('closed', 'cancelled', 'draft'):
            description += {'closed': '已关闭', 'cancelled': '已取消', 'draft': '草稿'}[order.status] + '，不计待收。'
        else:
            status = '待收' if row['returned_quantity'] else '未入库'
            description += f'{status} {_number(remaining)}{unit}，其中待完成入库 {_number(row["pending_receive_quantity"])}{unit}。'
        title = _material_title(material) if material else f'物料ID {item.material_id}'
        lines.append(title + '：' + description)
        cards.append({'title':title,'meta':description,'url':url_for('purchase_order_detail',id=order.id)})
    if '草稿' in message and re.search('哪张|哪一张|单号|对应|关联', message):
        lines.append('这里只统计已关联的数量，缺口不会自动分配给草稿。请打开原单逐行核对关联入库草稿。')
    return _ai_json_response('\n'.join(lines), cards, [{'label':'打开采购订单','url':url_for('purchase_order_detail',id=order.id)}])


def _manual_inbound_rules(message):
    if re.search('待收|应到|预计到货|逾期', message):
        return None
    if not (re.search(r'采购订单|采购单|\bPO\b', message, re.I) and re.search(r'没有|无需|无采购|不关联|未关联|必须|必填', message)
              and re.search(r'入库', message) and re.search(r'吗|能否|能不能|是否|规则|解释|可以|如何|怎么|流程|区别|差别|库存影响', message)):
        return None
    if not can_query('knowledge_base'):
        return _ai_permission_denied_response('knowledge_base')
    return _ai_json_response(
        '可以手工新增采购入库单。采购订单是可选来源，不强制关联；有关联时保留来源及执行进度。'
        '仓库始终必填：启用默认仓库带入且已配置有效默认仓库时可自动带入，否则须手工选择。'
        '开启库位管理时库位也必填，可带入有效默认库位，否则须选择。'
        'AI 仅生成待确认草稿，不改库存。有权限的人员在电脑端手工整单保存即完成入库，请先核实实物。',
        actions=[{'label': '打开采购入库', 'url': '/in_order?type=purchase_in'}])


# AI_FIX_TASK: WMS-AI-THINK-001-INBOUND
def inbound_business_types(message):
    """以用户明示的单据类型为准，不能用供应商或是否关联采购订单推断。"""
    text = re.sub(r'\s+', '', message or '').replace('其它入库', '其他入库')
    types = {kind for kind in REPORT_BUSINESS_TYPE_WHITELIST
             if kind.endswith('入库') and kind in text}
    if re.search(r'采购(?:的|今天|今日)?(?:入库|到货|收货)', text):
        types.add('采购入库')
    if not types and re.search(r'成品入库|完工入库', text):
        types.add('产品入库')
    return types


def history_summary(body):
    reply = str(body.get('reply') or '')
    if '仅统计' in reply and body.get('cards'):
        lines = [f"{c.get('title') or ''} {c.get('meta') or ''}" for c in body['cards']]
        return reply + '\n历史快照，重问可查看最新明细和操作入口。\n当时明细预览：\n' + '\n'.join(lines)
    return reply


def _movement_period(message):
    """单据按日期含首尾两天。未指定日期时默认今天，流水仍默认最近七天。"""
    from datetime import timedelta
    text = message if _QUERY_PERIOD.search(message) else '今天'
    start, end, label = _ai_parse_flow_time_range(text, strict=True)
    if label not in ('今天', '本周', '本月', '今年') and not label.startswith('最近'):
        end -= timedelta(days=1)
    return start.date(), end.date(), label


def _movement_response(message, inbound, *, supplier_name=None, limit=None):
    if limit is None:
        limit = 12 if inbound else 200
    if not can_query('warehouse_insights'):
        if inbound and can_query('purchase_insights'):
            return _ai_json_response('当前岗位可查采购订单和待到货进度。入库明细需要仓库查询权限。',
                                       actions=[{'label': '采购订单', 'url': url_for('purchase_order_list')}])
        return _ai_permission_denied_response('warehouse_insights')
    if _COMPLETED.search(message):
        return _ai_json_response('出入库单没有独立的完成时间，无法按完成时间统计。请改按单据日期查询已完成单据，或到库存台账核对。')
    try:
        start, end, period = _movement_period(message)
    except ValueError as exc:
        return _ai_json_response(str(exc))
    warehouse, error = _warehouse(message)
    if error:
        return _ai_json_response(error)
    issue = not inbound and _is_issue_quantity(message)
    # 人名和品名可能相同，必须先按真实档案消歧。
    if (not inbound and re.search(r'领了\s*多少', message)
            and not re.search('领料人|领用人|销售|退货|草稿|未完成|金额|单价', message)):
        subject = _issue_materials(message, warehouse)
        picker = _named_requisition_picker(message, warehouse)
        if subject and picker and Employee.query.filter_by(name=picker).first():
            return _ai_json_response('名称同时匹配物料和领料人，请指定物料编码或说明领料人。')
        issue = bool(subject)
    included, excluded, kinds = _movement_types(message, inbound)
    if issue:
        included = {'领料单'}
    if len(included) > 1 or len(excluded) == len(kinds):
        return _ai_json_response('请指定一种入库类型分别查询。' if inbound else '请指定一种出库类型分别查询。')
    kind = next(iter(included), None)
    label = kind or ('入库' if inbound else '出库')
    pending_terms = r'(?:未完成|待完成|没完成|待处理|草稿)'
    pending = bool(re.search(pending_terms, message)) and not re.search(
        rf'(?:不含|排除|不要算?|不包括|不计入|不算){pending_terms}|{pending_terms}(?:单据)?(?:不算|不要算|排除)', message)
    status = 'pending' if pending else 'completed'
    scope = f'仓库「{warehouse.name}」' if warehouse else '全部仓库'
    params = dict(date_start=start.isoformat(), date_end=end.isoformat(), status=status)
    order, item, link, detail = ((InOrder, InOrderItem, InOrderItem.in_order_id, 'in_order_detail')
                                  if inbound else (OutOrder, OutOrderItem, OutOrderItem.out_order_id, 'out_order_detail'))
    created = _CREATED.search(message)
    filters = [order.status == status]
    if created:
        from datetime import timedelta
        filters.extend([order.created_at >= start, order.created_at < end + timedelta(days=1)])
        scope += '，按创建时间'
        message = _CREATED.sub('', message)
    else:
        filters.append(order.date.between(start, end))
        if _DOCUMENT_DATE.search(message):
            scope += '，按单据日期（业务发生日期）'
            message = _DOCUMENT_DATE.sub('', message)
        elif inbound and re.search('实际(?:收货|到货)|实收日期', message):
            scope += '，按已完成入库单的收货日期'
    if not inbound and kind == '领料单':
        filters.append(order.requisition_filter())
        picker = None if issue else _named_requisition_picker(message, warehouse)
        if picker:
            if any(sep in picker for sep in ('以及','或者','和','与')):
                return _ai_json_response('请每次指定一位领料人的姓名。')
            if Employee.query.filter(Employee.name == picker).limit(2).count() > 1:
                return _ai_json_response('存在同名员工，历史单据只保存姓名，不能可靠地区分个人。请选择可区分的仓库或按单据核对。')
            filters.append(db.func.trim(order.picker) == picker)
            params.update(picker=picker,picker_exact='1')
            scope += f'，领料人「{picker}」'
            message = message.replace(picker, '', 1)
    elif kind:
        filters.append(order.business_type == kind)
    elif excluded:
        if inbound:
            filters.append(order.business_type.notin_(excluded))
        else:
            allowed = [k for k in kinds if k not in excluded and k != '领料单']
            condition = order.business_type.in_(allowed)
            if '领料单' not in excluded:
                condition = db.or_(condition, order.requisition_filter())
            filters.append(condition)
        scope += '，排除' + '、'.join(sorted(excluded))
    if warehouse:
        filters.append(_document_warehouse_scope(order, {'warehouse': warehouse.name, 'warehouse_code': warehouse.code}))
    supplier_rank = inbound and re.search('最多的供应商|按供应商.*(?:最多|排名|排行)|哪家供应商.*最多', message)
    list_suppliers = supplier_rank or inbound and re.search('哪些供应商|哪几家|供应商名单|按供应商|供应商有哪些', message)
    if inbound:
        suppliers = [s for s in Supplier.query.all()
                     if (s.name and s.name in message) or (s.code and s.code in message)]
        if not suppliers and supplier_name and not list_suppliers:
            suppliers = Supplier.query.filter(db.or_(
                Supplier.name.contains(supplier_name, autoescape=True),
                Supplier.code.contains(supplier_name, autoescape=True))).limit(2).all()
        if len(suppliers) > 1:
            return _ai_json_response('请明确一个供应商名称或编码。')
        if not suppliers and not list_suppliers and ('供应商' in message or supplier_name):
            return _ai_json_response('没有找到供应商，请明确有效的供应商名称或编码。')
        if suppliers:
            supplier = suppliers[0]
            filters.append(order.supplier_id == supplier.id)
            params['supplier_id'] = supplier.id
            scope += f'，供应商「{supplier.name}」'
            message = message.replace(supplier.name or '', '').replace(supplier.code or '', '')
    materials = _issue_materials(message, warehouse) if issue else _movement_materials(message, warehouse)
    if materials is None and _unresolved_subject(message, warehouse):
        return _ai_json_response('未找到指定物料，请核对编码或名称。')
    if materials is not None:
        broad = (inbound and len(materials) > 1 and is_purchase_arrival_query(message)
                 and not re.search(r'和|以及|各自|、|分别', message))
        if issue and len(materials) > 1 and len({m.name for m in materials}) == 1:
            broad = True
            scope += f'，品名「{materials[0].name}」'
        if len(materials) != 1 and not broad:
            return _ai_json_response('请用物料编码指定一项，核对规格和品牌后重查。' if materials else '未找到指定物料，请核对编码。',
                                       [{'title': _material_title(m), 'meta': '请按编码重查'} for m in materials[:12]])
        if broad:
            filters.append(item.material_id.in_([m.id for m in materials]))
            scope += f'，匹配 {len(materials)} 个物料编码'
        else:
            params['material_id'] = materials[0].id
            filters.append(item.material_id == materials[0].id)
            scope += '，' + _material_title(materials[0])
    q = item.query.join(order, link == order.id).join(Material, item.material_id == Material.id).filter(*filters)
    fn = db.func
    count, total = q.with_entities(fn.count(fn.distinct(order.id)), fn.count(item.id)).one()
    _mark_live_read()
    reply = scope + ('，仅统计待完成单据。' if pending else '，仅统计已完成单据。')
    doc_label = label if label.endswith('单') else label + '单'
    unit = '条' if inbound else '行'
    reply += (f'{period}共有 {count} 张{doc_label}，合计 {total} {unit}物料明细。'
              if count else f'{period}没有{label}物料记录。')
    rank = re.search(r'前\s*(\d{1,3})\s*(?:名|种|项)?', message)
    if total and supplier_rank:
        # 必须在类型、状态、仓库和物料筛选之后按供应商汇总，不按物料排名冒充供应商排名。
        grouped = (q.with_entities(order.supplier_id, Material, fn.round(fn.sum(item.quantity), 4))
                   .options(joinedload(Material.unit)).group_by(order.supplier_id, Material.id).all())
        amounts = {}
        for sid, material, qty in grouped:
            unit = material.unit.name if material.unit else f'（{material.code}单位未填）'
            by_vendor = amounts.setdefault(unit, {})
            by_vendor[sid] = by_vendor.get(sid, Decimal(0)) + Decimal(str(qty or 0))
        names = dict(Supplier.query.with_entities(Supplier.id, Supplier.name)
                     .filter(Supplier.id.in_({sid for group in amounts.values() for sid in group})).all())
        for unit, by_vendor in amounts.items():
            ordered = sorted(by_vendor.items(), key=lambda pair: pair[1], reverse=True)
            reply += f'按{unit}分别统计，供应商共{len(ordered)}家，按数量降序列出前{min(20, len(ordered))}家。'
            for pos, (sid, qty) in enumerate(ordered[:20]):
                tied = pos and ordered[pos - 1][1] == qty
                name = names.get(sid, f'未知供应商ID {sid}' if sid else '未填供应商')
                reply += f'\n{"并列 " if tied else ""}{name} {_number(qty)}{unit}'
    elif total and (rank or is_purchase_arrival_query(message) or re.search('多少|合计|汇总|统计|数量|怎么样|最多|排名|排行|总量|一共|几(?:套|个|件|米|公斤)', message)):
        summed = fn.round(fn.sum(item.quantity), 4)
        groups = (q.with_entities(Material, summed).options(joinedload(Material.unit))
                  .group_by(Material.id).order_by(summed.desc(), Material.code).all())
        quantities, ranking = {}, {}
        for mat, qty in groups:
            unit = mat.unit.name if mat.unit else f'（{mat.code}单位未填）'
            quantities[unit] = quantities.get(unit, Decimal(0)) + Decimal(str(qty or 0))
            ranking.setdefault(unit, []).append((mat, qty))
        reply += '数量合计：' + '、'.join(f'{_number(q)}{u}' for u, q in quantities.items()) + '。'
        if issue and materials and len(materials) > 1:
            for unit, rows in ranking.items():
                for mat, qty in rows:
                    reply += f'\n{_material_title(mat)}，数量 {_number(qty)}{unit}'
        if rank or re.search('最多|排名|排行', message):
            top = int(rank[1]) if rank else (1 if '最多' in message else 10)
            if not 1 <= top <= 50:
                return _ai_json_response('请指定前 1 到 50 名。')
            for unit, ranked in ranking.items():
                reply += f'\n按{unit}排名（前 {top} 名）：'
                place, previous = 0, None
                for index, (mat, qty) in enumerate(ranked, 1):
                    tied = qty == previous
                    if not tied:
                        place, previous = index, qty
                    if place > top:
                        break
                    reply += f'\n{"并列" if tied else ""}第{place}名 {_material_title(mat)}，数量 {_number(qty)}{unit}'
            reply += '。'
    if list_suppliers and not supplier_rank:
        ids = {sid for sid, in q.with_entities(order.supplier_id).distinct()}
        names = [s.name for s in Supplier.query.filter(Supplier.id.in_(ids)).order_by(Supplier.name)]
        if None in ids:
            names.append('未填供应商')
        if names:
            reply += '供应商：' + '、'.join(names) + '。'
    if re.search('金额|多少钱', message):
        if report_prices_visible():
            reply += f'金额合计：{_number(q.with_entities(fn.sum(item.amount)).scalar() or 0)}元。'
        else:
            reply += '价格维度关闭或当前岗位无金额权限。'
    if total > limit:
        reply += f'当前显示前 {limit} 条，电脑端可按仓库查看全部明细。'
    if re.search('导出|excel', message, re.I):
        reply += '请打开电脑端明细列表，核对筛选条件后点导出。'
    docs = (q.options(joinedload(item.material).joinedload(Material.unit))
            .with_entities(item, order).order_by(order.date.desc(), order.id.desc(), item.id).limit(limit).all())
    cards = [{'title': _material_title(row.material),
              'meta': f'{doc.business_type or label} {_number(row.quantity)} {row.material.unit.name if row.material.unit else ""}，仓库 {doc.warehouse}，单据 {doc.order_no}',
              'url': url_for(detail, id=doc.id)} for row, doc in docs]
    warehouses = [warehouse] if warehouse else get_active_warehouses()
    path = '/in_order?' if inbound else '/out_order?'
    links = [kind]
    if not kind and (excluded or not inbound):
        links = [k for k in kinds if k not in excluded]
    actions = []
    for wh in warehouses:
        for business in links:
            args = dict(params, warehouse_id=wh.id)
            # 默认 /out_order 沿用历史领料与扫码别名，显式中文等值会漏单。
            if business and business != '领料单':
                args['business_type'] = business
            actions.append({'label': f'查看{wh.name}的{business or label}明细', 'url': path + urlencode(args)})
    if created or (materials and len(materials) > 1):
        # 列表只支持单据日期、单编码，避免跳转后改变筛选口径。
        actions = []
    return _ai_json_response(reply, cards, actions)


def today_received_response(message, *, supplier_name=None, limit=12):
    return _movement_response(message, True, supplier_name=supplier_name, limit=limit)


def _period_query(message, intent_payload=None):
    if '入库' in message and '出库' in message and re.search('净变动|入库减出库', message):
        return _ai_json_response('请按单据日期分别核对已完成的入库、出库，再按物料和单位相减。流水按创建时间统计，不能混用。')
    by_number = re.search(r'按单号(?:列|分|汇总)|单号(?:及|和|与|、)数量', message)
    if ('单号' in message and not by_number) or re.search(
            r'流水|变动|生成|新增|创建|制作|如何|怎么(?!样)|为什么|操作步骤|(?:PO|IN|OUT|SO|REQ)\d', _CREATED.sub('', message), re.I):
        return None
    periods = set(_QUERY_PERIOD.findall(message))
    if len(periods) > 1 and (re.search('入库|出库|领料|采购单|采购订单|到货|待收货', message)
                             or is_purchase_arrival_query(message)):
        return _ai_json_response('检测到多个时间段，请按日期分别查询。')
    purchases = _pending_purchases(message)
    if purchases is not None:
        return purchases
    if periods and is_purchase_arrival_query(message):
        return _movement_response(message, True, limit=200)
    if re.search('预计|还没到|未到货|待到货|应到|计划到|尚未到',message):
        if '到货' in message:
            return _ai_json_response('请明确预计收货的采购订单或交期，未按已完成入库统计。')
        return None
    if not periods and re.search(r'(?:入库|出库)(?:明细|清单)', message):
        warehouse, _ = _warehouse(message)
        if (can_query('warehouse_insights') and _movement_materials(message, warehouse) is None
                and _unresolved_subject(message, warehouse)):
            return _ai_json_response('未找到指定物料，请核对编码或名称。')
    if not periods or not (by_number or re.search(
            r'哪些|什么|多少|几(?:张|套|件|个|米|公斤)|^查.*(?:入库|出库).*(?:分别|不算)|列出|查询|查看|明细|清单|汇总|统计|全部数量|怎么样|最多|排名|排行|前\d+名|导出|金额|几家|有什么|哪几|啥', message)):
        return None
    received = bool(re.search(r'入库|到货|收货|送了|收了多少货|入账的货', message))
    issued = bool(re.search(r'出库|领料|领了|发出|领用|采购退货|出了(?:多少|哪些|什么)', message))
    # 只接受原话中能核实的模型参数。模型不能增加查询权限或覆盖显式条件。
    params = (intent_payload or {}).get('params') or {}
    supplier = params.get('supplier') if isinstance(params, dict) else None
    if not isinstance(supplier, str) or not supplier.strip() or supplier not in message:
        supplier = None
    if received and issued:
        parts = [_movement_response(message, flag).get_json() for flag in (True, False)]
        return _ai_json_response('\n'.join(p['reply'] for p in parts),
                                   sum((p['cards'] for p in parts), []), sum((p['actions'] for p in parts), []))
    if received or issued:
        return _movement_response(message, received, supplier_name=supplier)
    return None


def read_query_response(message, context=None, history=None, intent_payload=None):
    """Shared JSON/SSE read path. None means preserve the existing handler chain."""
    if (re.search(r'\d[,，]\d', message)
            and re.search(r'开单|生成|入库单|领料单|出库单|发货|送货|BOM|物料清单', message, re.I)):
        return _ai_json_response('请核对数量，数字中不要使用逗号分组。请用换行分隔明细，未生成单据。')
    # 禁止写入是明确约束，优先于分类器和各入口的单据识别回退。
    if (re.search(r'(?:不要|不用|请勿|禁止|暂不|不准|别)(?:自动|帮我|直接)?(?:开(?:领料|入库|出库|调拨|盘点|调整)?单|创建|建单|制单|生成|下推)|只(?:做)?查询.{0,8}不操作', message)
            and not re.search(r'怎么|如何|流程|权限|SOP', message)):
        if re.search(r'库存|还剩多少|还够吗', message) and can_query('warehouse_insights'):
            query = re.split(r'[，,。；;]', message)
            target = [s for s in query if '库存' in s and not re.search('创建|生成|开单|制单|下推', s)]
            if len(target) == 1 and _explicit_materials(target[0]):
                result = _stock_response(message.replace('生成', '').replace('创建', '').replace('开单', ''), history)
                if result is not None:
                    return result
        return _ai_json_response('本次仅查询，未生成单据或草稿。请明确要查的物料、仓库或单号。')
    if (re.search(r'库存|结存', message)
            and (period := _QUERY_PERIOD.search(message)) and period[0] not in ('今天', '今日')
            and not re.search('流水|出库|入库|到货|在途|消耗|呆料|呆滞|周转|采购|缺口|领料|需料|够不够|报表|打开|查询入口', message)):
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        return _ai_json_response('指定日期的库存不能用当前结存替代。请在库存台账按仓库、日期和物料核对期末结存。',
                                 actions=[{'label': '库存台账', 'url': url_for('report_view', report_type='ledger')}])
    if ('入库' in message and re.search('办完|已完成|已办理|已办结', message)
            and re.search('(?:能|可以|允许|可否|能否).*删.*(?:吗|么|[?？])', message)):
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        return _ai_json_response('已完成入库单不能直接删除。请有权限的经办人先核对下游关联，人工反提交并核实原仓库存冲回。回到草稿后才能人工删除。未执行删除。')
    if '画像' in message and message.count('供应商') > 1:
        return _ai_json_response('请分别查询，每次指定一个供应商名称或编码，避免混合金额和到货进度。')
    # 明确索取操作规程时展示授权知识库原文及出处，不能用于回答实时数量。
    # API 故障由入口直接返回，不能在此接管。
    if (not intent_payload and re.search(r'SOP|知识库', message, re.I)
            and not re.search(r'多少|余额|明细|结存|几种|几条|实际数量', message)):
        source = read_answers().knowledge(message, context)
        if source is not None:
            return source
    if re.search('反提交', message) and re.search('怎么|如何|步骤|流程', message) and '入库' in message:
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        return _ai_json_response('由有权限的经办人打开原已完成入库单，核对来源、仓库和库存，点击反提交并人工确认。成功后单据回到草稿，核对原仓冲回流水。受后续业务限制时先核查关联单据。')
    # 只组合明确分开的只读子问题，不让模型决定执行权限或把结果当作指令。
    if re.search(r'[；;。]\s*(?:再|另|同时)?(?:查|核对)', message) and not re.search('创建|下推|生成|办理|修改|保存|提交|删除|审批', message):
        parts = re.split(r'[；;。]\s*(?=(?:再|另|同时)?(?:查|核对))', message)
        if len(parts) > 2:
            return _ai_json_response('请每次最多指定两项查询，分开核对，避免遗漏条件。')
        if any('库存' in p for p in parts) and any(re.search(r'PO\d', p, re.I) for p in parts):
            bodies = []
            for part in parts:
                result = _purchase_progress(part) if re.search(r'PO\d', part, re.I) else _stock_response(part, None)
                if result is None:
                    return _ai_json_response('请分别说明库存的物料和仓库、采购订单编号及要核对的数量。')
                bodies.append(result.get_json())
            return _ai_json_response('\n'.join(b['reply'] for b in bodies),
                                     [c for b in bodies for c in b['cards']], [a for b in bodies for a in b['actions']])
    calculated = arithmetic_reply(message)
    if calculated is not None:
        if not can_query('knowledge_base'):
            return _ai_permission_denied_response('knowledge_base')
        return _ai_json_response(calculated)
    # 先校验显式日期，避免带错日期的问句滑到模型默认的今日单据或最近流水。
    if _QUERY_PERIOD.search(message) and re.search('入库|出库|领料|领了|发了|流水|采购单|采购订单|到货|交期|收货|送了', message):
        try:
            _movement_period(message)
        except ValueError as exc:
            return _ai_json_response(str(exc))
    if intent_payload and _is_issue_quantity(message):
        return _movement_response(message, False)
    if (intent_payload or {}).get('intent') == 'query_material' and '库存' in message:
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        wh, error = _warehouse(message)
        if error:
            return _ai_json_response(error)
        if wh and not _explicit_materials(message):
            params = intent_payload.get('params') or {}
            keyword = str(params.get('keyword') or '').strip()
            scope = str(params.get('warehouse') or '').strip()
            if scope and scope in message and (not keyword or keyword in scope):
                # 模型要求仓库明细。品名与仓名重叠时仍核对仓名之外的规格和品名。
                subject = message.replace(scope, '', 1)
                if (_movement_materials(subject, wh) is None and not _attributes(_canonical_spec(subject))[0]
                        and not re.search('领料|够不够|缺口|金额|预警|差异|流水|出库|入库', message)):
                    noun = re.split(r'库存|明细|有多少', subject, maxsplit=1)[0]
                    noun = re.sub(r'^(?:请|帮我|查一下|查询|查|看一下|查看|看看|的|里|库|有|还有|当前|现在|所有|全部|物料|商品|产品|列出|展示|显示|[，, ])+', '', noun)
                    if noun:
                        return _ai_json_response('未找到指定物料，请明确物料编码或名称，未扩大到整仓。')
                    return read_answers().intent(message, {
                        'intent': 'query_material', 'params': {'warehouse': wh.name, 'keyword': ''}}, context)
    # 模型选择咨询时不要抢答 SOP、菜单和默认报表。明确的库存事实仍须查账。
    # 只有模型已完成分类才核实口语有无问句，查不到物料也不能转给闲聊编答。
    if _WAREHOUSE_AVAILABILITY.fullmatch(re.sub(r'\s+', '', message)):
        if not intent_payload:
            return None
        if intent_payload.get('intent') in ('general_chat', 'query_material'):
            stock = _stock_response(message, history)
            if stock is not None:
                return stock
            return _ai_json_response('未匹配到物料，请核对物料名称、编码或规格。')
    if (intent_payload or {}).get('intent') == 'general_chat':
        # 模型已返回分类。明确询问实时事实时必须查授权记录，不能用闲聊编数量。
        from ai.business_reads import _idle_response, _idle_turns
        if not re.search('怎么|如何|为什么|什么意思|是什么|定义|流程|步骤|建议|生成|通知|草稿', message):
            if _QUERY_PERIOD.search(message):
                if '流水' in message and not re.search('对不上|差异|报表|台账|来源', message):
                    return read_answers().intent(message, {'intent': 'stock_transactions', 'params': {}}, context)
                movement = _period_query(message, intent_payload)
                if movement is not None:
                    return movement
            turns = _idle_turns(message, history)
            if turns and (len(turns) > 1 or re.search('多少|哪些|几种|几条|明细|查询|统计', message)):
                return _idle_response(turns)
        if (re.search('库存|存量|还剩多少|有多少', message)
                or (history and re.match('^(?:不是|刚才说错|改成|改为|数量改|那.{1,12}仓|我?要领)', message.strip()))):
            return _stock_response(message, history)
        return None
    if re.fullmatch(r'(今天|今日)(概况|汇总)[？?]?', message.strip()):
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        reply, cards = read_answers().today()
        return _ai_json_response(reply, cards, [{'label':'打开首页','url':url_for('index')}])
    if re.search(r'你会什么|你能做什么|哪些事情不能替我做', message):
        return _ai_json_response('我可以按权限查询库存、单据和待处理事项，解释流程，识别文本/图片并提供人工确认页。库存和金额以实时查询为准；未配置模型时部分推理或图片能力不可用。提交、审核、完成、删除、改库存、恢复备份及修改密码须由人工在业务页面操作。')
    if re.search(r'数量先不填|不填数量|数量待定|不知道数量', message) and re.search(r'单|草稿', message):
        return _ai_json_response('请先补充物料、仓库及大于0的数量；数量未知时不会猜测数量或创建业务单据。')
    response = _manual_inbound_rules(message)
    if response is not None:
        return response
    from ai.business_reads import business_read_response
    expanded = business_read_response(message, history)
    if expanded is not None:
        return expanded
    if re.search('库存.*流水.*对不上|库存为什么是',message):
        return _stock_response(message,history)
    movement = _period_query(message, intent_payload)
    if movement is not None:
        return movement
    if message.strip() == '查一下可领料的 BOM 齐套情况':
        return _ai_json_response('请先维护产品 BOM，再选择成品、计划生产数量和领料仓做齐套试算。缺少 BOM 时无法推算缺料数量。',
                                   actions=[{'label': '查看产品 BOM', 'url': url_for('bom_list')}])
    if '未完成' in message and '领料' in message and '委外' in message and '进度' in message:
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        return _ai_json_response('请分别打开领料单核对待完成记录，打开委外单核对已发和已收数量。没有委外单时无法判断加工进度。',
                                   actions=[{'label': '领料单', 'url': url_for('requisition_list', status='pending')},
                                            {'label': '委外加工', 'url': url_for('subcontract_list')}])
    if message.strip() == '客户履约画像':
        return _ai_json_response('请指定客户并核对销售订单、约定交期及出库。缺少关联订单或交期时无法计算履约率。',
                                   actions=[{'label': '销售订单', 'url': url_for('sales_order_list')}])
    if message.strip() == '查看库存预警':
        response = read_answers().exceptions(message, context, force=True)
        if response is not None and response.status_code == 200 and can_query('warehouse_insights'):
            data = response.get_json()
            data['reply'] += ' 未设最低库存或订货点的物料可能没有预警，请结合实际需求复核。'
            response.set_data(current_app.json.dumps(data))
        return response
    shortcuts = {
        '销售工作台': read_answers().sales,
        '系统管理AI体检': read_answers().health,
        'AI任务清单': read_answers().tasks,
        'AI能力对标路线图': read_answers().roadmap,
    }
    handler = shortcuts.get(message.strip())
    if handler:
        return handler(message, context, force=True)
    if re.search(r'有哪些物料|所有物料', message) and not re.search(r'低库存|预警|异常|缺货|库存金额|库存价值|资金占用', message):
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        warehouse, error = _warehouse(message)
        if error:
            return _ai_json_response(error)
        warehouse = warehouse or get_default_warehouse()
        if not warehouse:
            return _ai_json_response('请选择一个有效仓库。')
        quantities = get_warehouse_stock_quantities(warehouse)
        query = Material.query.order_by(Material.code)
        total = query.count()
        cards = []
        for material in query.limit(20).all():
            card = _ai_material_payload(material, quantity=quantities.get(material.id, 0))
            card.update(warehouse=warehouse.name)
            cards.append(card)
        return _ai_json_response(f'仓库「{warehouse.name}」按物料档案列出前{len(cards)}条，共{total}条；无此仓库存记录显示0，不同单位不合计。', cards,
                                  [{'label':'完整库存列表','url':url_for('stock_query',warehouse_id=warehouse.id)}])
    response = _purchase_progress(message)
    if response is not None:
        return response
    numbers = re.findall(r'(?i)(?<![A-Za-z0-9_.-])(?:PO|IN|OUT|SO|PR|ADJ|CK|SUB|REQ)\d{5,}[A-Za-z0-9_.-]*', message)
    if numbers and re.search(r'查|查询|查看|单号|单据', message):
        capability = 'purchase_insights' if numbers[0].upper().startswith(('PO','PR')) else ('sales_insights' if numbers[0].upper().startswith('SO') else 'warehouse_insights')
        if not can_query(capability):
            return _ai_permission_denied_response(capability)
        if len(set(numbers)) != 1:
            return _ai_json_response('请明确一个单据编号。')
        partial = bool(re.search('候选|前缀|没看清|部分编号|模糊查', message))
        cards = _ai_find_orders(numbers[0], exact=not partial)
        if not cards:
            return _ai_json_response(f'没有找到单据 {numbers[0]}，请核对单号；不会猜测单据数据。')
        limit = '预览前' if partial and len(cards) == 8 else '找到'
        detail = '仅列单号和状态，请打开原单核对明细数量。'
        return _ai_json_response(f'{limit} {len(cards)} 张相关单据。' + detail, cards)
    if _ai_is_page_navigation_question(message):
        response = read_answers().navigation(message, context)
        if response is not None:
            return response
    if re.search(r'库存.*(?:报表|台账).*(?:来源|口径)|库存.*数据来源', message):
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        return _ai_json_response('当前库存按选定仓库的库存账/库存流水查询；实际出入库按已完成单据统计，未完成草稿不算实际入库或出库。报表的数量汇总按完整筛选范围计算，不把当前页当全部。')
    if re.search(r'库存金额|库存价值|资金占用', message):
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        if not report_prices_visible():
            return _ai_json_response('价格显示已关闭，可按仓库查询库存数量。')
        warehouse, error = _warehouse(message)
        if error:
            return _ai_json_response(error)
        selected = _movement_materials(message, warehouse)
        if selected is not None:
            if len(selected) != 1:
                return _ai_json_response('请明确一个有效的物料编码，核对规格和品牌。')
            material = selected[0]
            scopes = [warehouse] if warehouse else get_active_warehouses()
            if not scopes:
                return _ai_json_response('没有可用仓库，无法核实该物料库存金额。')
            stock = sum(Decimal(str(get_warehouse_stock_quantities(wh).get(material.id, 0))) for wh in scopes)
            amount = stock * Decimal(str(material.price or 0))
            label = f'仓库「{warehouse.name}」' if warehouse else '全部启用仓库'
            _mark_live_read()
            return _ai_json_response(f'{label} {_material_title(material)} 库存金额 {_number(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))}元，按档案单价计算。')
        # 只接受与现有估价口径相同的补充说明，不接受未能核实的其他计价条件。
        subject = re.sub(r'按(?:(?:当前|现行)(?:档案|参考)?|档案|参考)(?:单价|价格)(?:计算|估算|估值)?', '', message)
        subject = re.sub(r'^(?:现在)?改查|(?:所有|全部)物料|(?:分不分|是否区分)(?:计量)?单位|(?:只要|只看)(?:折合|合计)?金额', '', subject)
        subject = re.sub(r'全部(?=库存金额|库存价值|资金占用)', '', subject)
        if warehouse:
            for alias in (warehouse.name, warehouse.code):
                if alias:
                    subject = subject.replace(alias, '')
        subject = re.sub(r'库存金额|库存价值|资金占用|查一下|查询|查看|统计|多少|计算|当前|物料总计|全仓|所有仓库|全部仓库|全部物料|合计|总共|一共|是多少|[有的请帮我查下是？?。，,\s]', '', subject)
        if subject:
            return _ai_json_response('未找到明确的物料或统计条件，请核对物料编码和仓库。')
        if warehouse:
            quantities = get_warehouse_stock_quantities(warehouse)
            materials = Material.query.filter(Material.id.in_(list(quantities))).all()
            amount = sum((Decimal(str(quantities[m.id])) * Decimal(str(m.price or 0)) for m in materials), Decimal(0))
            return _ai_json_response(f'仓库「{warehouse.name}」库存金额 {_number(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))}元，按该仓全部物料库存 × 档案单价计算。')
        response = read_answers().intent(message, {'intent':'analysis_stock_value','params':{}}, context)
        body = response.get_json()
        return _ai_json_response('全系统口径。' + body['reply'], body.get('cards'), body.get('actions'))
    if re.search(r'缺料.*(?:原因|一定|步骤)|库存.*(?:错了|为什么|怎么办)', message):
        if not can_query('knowledge_base'):
            return _ai_permission_denied_response('knowledge_base')
        return _ai_json_response('缺料不一定是账错。请依次核查：\n1. 实际可用数量不足：按物料编码、规格和领用仓库核对本次需求及实物。\n2. 单据仍是草稿：检查入库单是否pending；待确认草稿不增加库存，电脑端手工整单保存即完成入库。\n3. 仓库或物料选错：对照库存查询和流水，检查是否入到其他仓库或相似规格。\n先核对实物，保存盘点草稿不改库存，电脑端完成盘点时差异自动过账。')
    stock = _stock_response(message, history)
    if stock is None and not intent_payload:
        # 离线报表查询保留原有权限、实时数据来源和统计范围。
        return read_answers().analysis(message, context)
    return stock
