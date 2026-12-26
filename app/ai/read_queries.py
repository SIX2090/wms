"""Deterministic read-only answers for existing assistant queries.

AI_TASK: AI-C01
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

from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
import re

from flask import current_app, url_for
from ai.read_answers import can_query, read_answers

from models import Employee, InOrder, InOrderItem, Material, OutOrder, OutOrderItem, PurchaseOrder, PurchaseOrderItem, StockTransaction, Supplier
from ai.help_intents import _ai_is_page_navigation_question
from ai.inventory_intents import _ai_parse_flow_time_range
from ai.material_lookup import _ai_find_materials_from_message
from ai.order_lookup import _ai_find_orders
from ai.reply_cards import _ai_json_response, _ai_material_payload, _ai_permission_denied_response
from services.purchase_monitor import build_purchase_order_execution
from services.report_filters import _document_warehouse_scope, _warehouse_scoped_txn_condition
from services.report_request import REPORT_BUSINESS_TYPE_WHITELIST
from services.stock_primitives import _filter_txn_list_by_warehouse_scope, get_active_warehouses, get_default_warehouse, get_warehouse_stock_quantities
from services.warehouse_identity import WarehouseIdentityError, resolve_warehouse_text
from sqlalchemy.orm import joinedload
from utils import normalize_stock_quantity
from db import db
from ai.legacy import report_prices_visible


def _number(value):
    return format(Decimal(str(value or 0)).normalize(), 'f')


def material_label_parts(token):
    match = re.fullmatch(r'([A-Za-z]*\d[A-Za-z0-9*./×_-]*)([\u4e00-\u9fff].+)', token or '')
    return {'name':match[2], 'spec':match[1]} if match else {'name':'', 'spec':''}


def parse_material_segments(text):
    """Require a quantity delimiter or a unit, never split digits inside a code."""
    unit = r'(?:个|只|套|件|箱|包|PCS|pcs|kg|KG|米|支|条|根|台|卷)'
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


def _explicit_materials(text):
    tokens = re.findall(r'[A-Za-z0-9][A-Za-z0-9_.-]*', text or '')[:40]
    if not tokens:
        return []
    return Material.query.filter(db.func.lower(Material.code).in_([t.lower() for t in tokens])).all()


def _materials(text, warehouse=None):
    selected = _movement_materials(text, warehouse)
    if selected is not None:
        return selected
    if warehouse:
        # 仓名可能包含完整品名（例如铜排仓）。模糊查物料前也要排除仓名。
        for alias in (warehouse.name, warehouse.code):
            if alias:
                text = text.replace(alias, '')
    found = _ai_find_materials_from_message(text, limit=8)
    precise = [m for m in found if m.spec and m.spec in text]
    return precise or found or None


def _warehouse(text):
    """Explicit unknown/ambiguous warehouses must never fall back to default."""
    if re.search(r'所有仓库|各仓库|每个仓库|全部仓库', text):
        return None, None
    hits = []
    for warehouse in get_active_warehouses():
        aliases = [alias for alias in (warehouse.name, warehouse.code)
                   if alias and len(alias) >= 2 and alias in text]
        if aliases:
            for alias in aliases:
                try:
                    resolve_warehouse_text(alias, strict=True)
                except WarehouseIdentityError as exc:
                    return None, str(exc)
            hits.append(warehouse)
    if len(hits) > 1:
        # A shorter warehouse name may be contained in the longer one.
        hits = [wh for wh in hits if not any(wh.name != other.name and wh.name in other.name for other in hits)]
    if len(hits) == 1:
        return hits[0], None
    if hits:
        return None, '请明确要查询的一个仓库，不能把多个仓库的数量合并判断。'
    generic = re.sub(r'^(?:请|帮我|查询|查一下|查|看看|在|默认|当前|那)*仓库(?=库存|物料|中|里|内|有|的|？|\?|$)', '', text)
    if re.search(r'仓|库房', generic):
        return None, '没有找到仓库，请明确有效的仓库名称或编码。'
    return None, None


def _quantity(text, unit):
    units = sorted({unit, '套', '个', '件', '米', '根', '条', '箱', '包', '公斤', '千克', 'kg', '克', 'g', '吨', '台', '只', '把', '支', '片', '张', '卷', '块'} - {''}, key=len, reverse=True)
    pattern = r'(?<![A-Za-z0-9_.])(-?\d+(?:\.\d+)?)\s*(' + '|'.join(map(re.escape, units)) + r')'
    values = re.findall(pattern, text)
    if not values:
        values = [(m, unit) for m in re.findall(r'数量\s*(?:改成|改为|换成|为|是|[:：])?\s*(-?\d+(?:\.\d+)?)(?![\d.])', text)]
    if not values:
        return None, None
    if len(values) != 1:
        return None, '请明确本次需求数量，只能对一个物料的一种数量计算缺口。'
    raw, stated_unit = values[0]
    try:
        value = Decimal(raw)
        if not value.is_finite() or value <= 0:
            return None, '请明确大于0的本次需求数量。'
    except InvalidOperation:
        return None, '请明确有效的本次需求数量。'
    if not unit or stated_unit != unit:
        return None, f'请明确按档案单位「{unit or "未配置"}」填写需求数量；不同单位不能直接比较。'
    return value, None


# 口语问有无时仍须查账。排除流程、到货、建议等非结存问题。
_WAREHOUSE_AVAILABILITY = re.compile(
    r'(?!.*(?:什么|哪些|流程|建议|如何|怎么|入库|出库|到货|呆料|呆滞|单据|订单|领料|流水|报表|多少|草稿|盘点|权限|价格))'
    r'(?:仓库|[\w-]{1,20}仓(?:库)?[A-Za-z0-9]*)(?:里|中|内)?(?:现在|还)?有(?:没有)?'
    r'[^，,。！？?]{1,60}[？?]?'
)


def _query_turn(text, previous=None):
    """Resolve bounded stock-only context; an unrelated topic clears the state."""
    compact = re.sub(r'\s+', '', text or '')
    if len(compact) > 2000 and re.search('库存|存量', compact):
        return {'error': '查询内容过长，请按物料编码分次查询。'}
    followup = bool(re.match(r'^(那|那么|数量|改成|改为|换成|单位|它的|这个物料|两个仓)', compact)
                    or (previous and re.fullmatch(r'.{1,20}仓(?:库)?[A-Za-z0-9]*呢[?？]?', compact)))
    stock = bool(re.search(r'库存|存量|有多少|还剩多少|够不够|够用|缺多少|差多少|还差|能领|查实.*对不对', compact))
    if (re.search(r'报表|金额|价值|来源|入库|出库|草稿|开单|生成|创建|登记|新增', compact)
            or ('流水' in compact and not re.search('对不上|不对|差异',compact))):
        return None
    if not stock and not followup and not _WAREHOUSE_AVAILABILITY.fullmatch(compact):
        return None
    state = dict(previous or {}) if followup else {}
    state.pop('error', None)
    if state.pop('combine_two', False):
        state.pop('all_warehouses', None)
    combine_two = bool(re.search(r'两个仓.*(?:加起来|合计|总共)', compact))
    compact = compact.replace('全仓库', '全部仓库').replace('全仓', '全部仓库')
    if '默认仓' in compact:
        warehouse = get_default_warehouse()
        error = None if warehouse else '没有可用的默认仓库，请明确仓库。'
    else:
        warehouse, error = (None, None) if combine_two else _warehouse(compact)
    if error:
        state.pop('warehouse', None)
        state['warehouse_error'] = error
    if warehouse or re.search(r'所有仓库|各仓库|每个仓库|全部仓库', compact):
        state.pop('warehouse_error', None)
    if state.get('warehouse_error'):
        state['error'] = state['warehouse_error']
    if warehouse:
        state['warehouse'] = warehouse
        compared = list(state.get('comparison_warehouses') or [])
        if warehouse not in compared:
            compared.append(warehouse)
        state['comparison_warehouses'] = compared
        state.pop('all_warehouses', None)
    if re.search(r'所有仓库|各仓库|每个仓库|全部仓库', compact):
        state['all_warehouses'] = True
    if combine_two:
        if len(state.get('comparison_warehouses') or []) != 2:
            state['error'] = '请明确要相加的两个仓库名称，当前上下文不足。'
        state['all_warehouses'] = True
        state['combine_two'] = True
    only_scope = warehouse and any(
        alias and re.fullmatch(r'(?:那|那么)?' + re.escape(alias) + r'呢[?？]?', compact)
        for alias in (warehouse.name, warehouse.code))
    materials = None if only_scope else _materials(text, warehouse)
    if materials == []:
        return {'error': '找不到匹配的物料，请核对编码、规格和品牌。'}
    if materials:
        old = state.get('materials')
        if old and materials != old:
            if warehouse:
                state['comparison_warehouses'] = [warehouse]
            else:
                state.pop('comparison_warehouses', None)
            same_unit = len(old) == len(materials) == 1 and old[0].unit and old[0].unit == materials[0].unit
            if not (same_unit and re.search(r'同样数量|同样需求|数量不变|还是这么多', compact)):
                state.pop('quantity', None)
                state.pop('demand', None)
        state['materials'] = materials
    elif followup:
        subject = compact
        if warehouse:
            for alias in (warehouse.name, warehouse.code):
                if alias:
                    subject = subject.replace(alias, '')
        if re.search(r'[A-Za-z][A-Za-z._-]*\d|(?:物料|编码)[：:]?[A-Za-z0-9]', subject):
            return {'error': '未找到指定物料，请核对物料编码。'}
    if state.get('error'):
        return state
    if not state.get('materials'):
        if followup or re.search(r'够不够|缺多少|差多少|能领', compact):
            return {'error': '请明确物料编码、仓库和需求数量；当前没有可延续的库存查询对象。'}
        return None
    if len(state['materials']) == 1:
        material = state['materials'][0]
        unit = material.unit.name if material.unit else ''
        quantity, quantity_error = _quantity(compact, unit)
        if quantity_error:
            state.pop('quantity', None)
            state['error'] = quantity_error
        if quantity is not None:
            state['quantity'] = quantity
    state['demand'] = state.get('demand', False) or bool(re.search(r'够不够|够用|缺多少|差多少|还差|能领|数量.*(?:改|换)', compact))
    state['unit_question'] = '单位' in compact
    return state


def _mark_live_read():
    from flask import g, has_request_context
    if has_request_context():
        g.ai_reply_source = 'realtime'


def _stock_response(message, history):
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
                card = _ai_material_payload(material)
                card.update(title=title + '（全部启用仓库）', stock=normalize_stock_quantity(float(total)),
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
        card = _ai_material_payload(material)
        card.update(title=_material_title(material), stock=normalize_stock_quantity(stock.get(material.id, 0)), warehouse=warehouse.name)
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
        quantity = state.get('quantity')
        if quantity is None:
            reply += '请明确本次需求数量，安全库存不能代替本次需求判断。'
        else:
            shortage = max(quantity - current, Decimal(0))
            reply += f'本次需求 {_number(quantity)}{unit}，缺口 {_number(shortage)}{unit}，' + ('库存不足。' if shortage > 0 else '数量足够。')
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

    if not re.search('采购(?:订单|单)|待到货|还没到货|未到货|应到货|预计.*到货|待收货', message) or not re.search(
            '待入库|待收|未收|待到|未到货|还没到|应到|预计.*到|逾期|延期|未填交期|没填交期', message):
        return None
    if re.search('退货|销售|客户|发货|通知|出库|委外|领料', message):
        return None
    if re.search(r'PO[A-Za-z0-9_-]*\d|新增|下推|创建|生成|修改|删除|如何|怎么', message, re.I):
        return None
    if not can_query('purchase_insights'):
        return _ai_permission_denied_response('purchase_insights')
    order, item = PurchaseOrder, PurchaseOrderItem
    today = date.today()
    base, due = pending_purchase_lines()
    filters = []
    date_filter = None
    scope = '全部交期'
    if re.search('未填交期|没填交期', message):
        date_filter = due.is_(None)
        scope = '未填预计交期'
    elif re.search('逾期|延期', message):
        date_filter = due < today
        scope = '已逾期（预计交期早于今天）'
    elif re.search('明天|明日', message):
        date_filter = due == today + timedelta(days=1)
        scope = '预计明天到货'
    elif _QUERY_PERIOD.search(message):
        start, end, period = _movement_period(message)
        if period == '本周':
            end = start + timedelta(days=6)
        elif period == '本月':
            from calendar import monthrange
            end = start.replace(day=monthrange(start.year, start.month)[1])
        date_filter = due.between(start, end)
        scope = f'预计{period}到货'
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
    if not numbers or not re.search(r'查|订购|已收|欠|未收|待收|待入库|待到货|进度|还差|还.*没.*入库|入库多少', message):
        return None
    if not can_query('purchase_insights'):
        return _ai_permission_denied_response('purchase_insights')
    if len(set(numbers)) != 1:
        return _ai_json_response('请明确一张采购订单编号。')
    order = PurchaseOrder.query.filter(db.func.lower(PurchaseOrder.order_no) == numbers[0].lower()).first()
    if not order:
        return _ai_json_response(f'没有找到采购订单 {numbers[0]}。')
    execution = build_purchase_order_execution(order)
    lines = [f'采购订单 {order.order_no}，以下数量按全部明细及已完成的关联入库统计：']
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
    return _ai_json_response('\n'.join(lines), cards, [{'label':'打开采购订单','url':url_for('purchase_order_detail',id=order.id)}])


def _manual_inbound_rules(message):
    if not (re.search(r'采购订单|采购单|\bPO\b', message, re.I) and re.search(r'没有|无需|无采购|不关联|未关联|必须|必填', message)
            and re.search(r'入库', message) and re.search(r'吗|能否|能不能|是否|规则|解释|可以', message)):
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


_QUERY_PERIOD = re.compile(r'今天|今日|昨天|昨日|本周|这周|本月|这个月|这月|上周|上个月|上月|最近\d+天')


def is_purchase_arrival_query(message):
    '''口语询问已到材料。采购进度、通知、退货和其他单据不能混作实际收货。'''
    text = re.sub(r'\s+', '', message or '')
    if not _QUERY_PERIOD.search(text) or re.search(
            r'预计|计划|应该|应到|待到|未到|没到|未收|没收|还差|通知|订单|客户|退货|发货|出库|领料|领了|'
            r'其他入库|其它入库|产品入库|成品入库|完工入库|草稿|待完成|未完成|生成|创建|新增|开单|如何|为什么|怎么', text):
        return False
    if re.search(r'有(?:没有)?到(?!期)|(?:到货|到了|收到|来货|到料)(?:了)?(?:没|吗|嘛|没有|[?？]|$)', text):
        return not re.search(r'到期|如何|报表|流水|查到|找到|看到|听到|几天到', text)
    if not re.search(r'哪些|哪几|什么|多少|明细|清单|汇总|啥', text):
        return False
    if re.search(r'到货|收货|来料|到料|来货|货到了', text):
        return True
    return bool(re.search(r'材料|物料|货物|原料|配件|什么货|哪些货', text)
                and re.search(r'(?<![查找看听])到了|收到', text))


def _movement_period(message):
    from datetime import date, timedelta
    today = date.today()
    if re.search('昨日|昨天', message):
        day = today - timedelta(days=1)
        return day, day, '昨天'
    if re.search('本周|这周|本月|这个月|这月|上周|上月|上个月|最近[0-9]+天', message):
        start, end, label = _ai_parse_flow_time_range(message)
        return start.date(), (end - timedelta(microseconds=1)).date(), label
    return today, today, '今天'


def _movement_types(message, inbound):
    kinds = ('采购入库', '其他入库', '产品入库', '销售退货入库') if inbound else (
        '领料单', '销售出库', '其他出库', '采购退货出库')
    text = re.sub(r'\s+', '', message).replace('其它', '其他')
    if not inbound:
        text = re.sub('领料(?:单|出库)?|领用(?:出库)?|领了|生产出库|用了', '领料单', text)
        text = re.sub('采购退货(?!出库)', '采购退货出库', text)
    text = re.sub('成品入库|完工入库', '产品入库', text)
    text = re.sub('采购(?:的|今天|今日)?(?:入库|收货|到货)', '采购入库', text)
    excluded = {kind for kind in kinds if re.search(
        r'(?:不含|不是|不算|不包括|不要|排除|除去|除了?)' + kind + '|' + kind + r'(?:除外|不算|不要|排除|以外)', text)}
    included = {kind for kind in kinds if kind in text} - excluded
    if inbound and not included and not excluded and is_purchase_arrival_query(message):
        included.add('采购入库')
    return included, excluded, kinds


def _movement_materials(message, warehouse):
    """只在明确提到物料时限定范围，不把未知编码当成全部物料。"""
    text = message
    if warehouse:
        for alias in (warehouse.code, warehouse.name):
            if alias:
                text = text.replace(alias, '')
    exact = _explicit_materials(text)
    # 已识别的编码也不能覆盖用户同时指定的其他编码、规格或品牌。
    remaining = text
    for mat in sorted(exact, key=lambda m: len(m.code), reverse=True):
        remaining = re.sub(r'(?<![a-z0-9_.-])' + re.escape(mat.code) + r'(?![a-z0-9_.-])',
                           '', remaining, flags=re.I)
    named = _named_materials(remaining)
    if named is not None:
        if exact:
            return exact if all(m in named for m in exact) else []
        return named
    if re.search(r'[a-zA-Z][a-zA-Z_.-]*\d|(?<![\d.])\d{5,}(?![\d.套个件米张天])', remaining):
        return []
    if exact:
        attrs, _ = _attributes(_canonical_spec(remaining))
        if attrs and not all(attrs <= _attributes(_canonical_spec(' '.join(
                [m.name or '', m.spec or '', m.brand or ''])))[0] for m in exact):
            return []
        return exact
    return None


def _canonical_spec(text):
    import unicodedata
    value = unicodedata.normalize('NFKC', text).casefold()
    value = re.sub(r'(?<=\d)\s*(?:平方毫米|平方|mm\s*2)', 'mm2', value)
    return re.sub(r'(?<=\d)\s*[×x乘*]\s*(?=\d)', '*', value)


def _attributes(value):
    # 先保留截面，再解析长宽；1*10mm2 中的 10 不能被当作 1*1。
    fields = set()
    for pattern in (r'(?<![\d.])\d+(?:\.\d+)?\s*(?:mm2|kv|kw|ma|a|v|w)(?![a-z0-9])',
                    r'(?<![\d.])\d+(?:\.\d+)?(?:\*\d+(?:\.\d+)?)+(?![\d.])',
                    r'黄绿色|黄绿双色|[红黑白蓝黄绿灰橙紫棕]色'):
        fields.update(re.sub(r'\s+','',m[0]) for m in re.finditer(pattern, value))
        value = re.sub(pattern,' ',value)
    return fields, value


def _arrival_subject(text):
    value = _QUERY_PERIOD.sub('', text).strip(' ，,。?!？')
    match = re.fullmatch(r'(?:有(?:没有)?到(?:货|了)?|收到)(.*?)(?:了?吗|没|没有)?|(.+?)(?:到货|到了)(?:了?吗|没|没有)?', value)
    if not match:
        return ''
    term = (match[1] or match[2] or '').strip(' 的')
    if re.search('哪些|哪几|多少|供应商|什么|材料|物料|预计|待到|还没|采购|有没有|明细|几张|应到|仓库|查|未到|哪家|啥',term):
        return ''
    return term


def _named_materials(text, *, category=''):
    # 全称优先；只出现通用名称时同时检索带品牌前缀的物料。
    matches = [n for n, in db.session.query(Material.name).distinct()
               if n and len(n) > 1 and n in text]
    if not matches:
        # 仅从明确的问句中提取缺少独立档案的品类，不把普通对话当物料。
        term = category or _arrival_subject(text)
        if not term:
            return None
        matches = [term]
    name = max(matches, key=len)
    if any(other not in name for other in matches):
        return []
    items = Material.query.filter(Material.name.contains(name, autoescape=True)).order_by(Material.code).all()
    if not items:
        return []
    term = _arrival_subject(text)
    if term and name in term:
        residual = _canonical_spec(term.replace(name, ''))
        if residual and not any(residual in _canonical_spec((m.name or '') + (m.brand or '') + (m.spec or '')) for m in items):
            residual = _attributes(residual)[1].strip('的 ')
            if residual and not any(residual in (m.name or '') or residual in (m.brand or '') for m in items):
                return []
    attrs, _ = _attributes(_canonical_spec(text))
    if attrs:
        items = [m for m in items if attrs <= _attributes(_canonical_spec(
            ' '.join([m.name or '',m.spec or '',m.brand or ''])))[0]]
    if not items:
        return []
    # 数字规格必须完整匹配，避免 6204 命中 62040 或含多个规格时任选一个。
    normalized = text.casefold()
    if attrs:
        normalized = _attributes(_canonical_spec(text))[1]
    suffixes = re.findall(re.escape(name.casefold()) + r'[\s：:]*([0-9]{3,})(?!\d)', normalized)
    specs = {str(m.spec).casefold() for m in items if m.spec}
    if suffixes and any(not any(spec.startswith(value) and spec in normalized for spec in specs)
                        for value in suffixes):
        return []
    codes = re.findall(r'[a-z][a-z_.-]*\d[a-z0-9_.-]*', normalized)
    if re.search(r'(?<![\d.])\d{5,}(?![\d.套个件米张天])', normalized) and not any(
            str(m.spec or '').casefold() in normalized and re.search(r'\d{5,}',str(m.spec or '')) for m in items):
        return []
    if codes:
        items = [m for m in items if all(
            re.search(r'(?<![a-z0-9])'+re.escape(c)+r'(?![a-z0-9])', ' '.join(
                str(v or '').casefold() for v in (m.name,m.spec,m.brand))) for c in codes)]
    for attr in ('spec', 'brand'):
        values = {getattr(m, attr).casefold() for m in items if getattr(m, attr)}
        hits = {v for v in values if re.search((r'(?<!\d)' if v[0].isdigit() else '') + re.escape(v)
                                                + (r'(?!\d)' if v[-1].isdigit() else ''), normalized)}
        if hits:
            selected = {v for v in hits if not any(v != other and v in other for other in hits)}
            items = [m for m in items if (getattr(m, attr) or '').casefold() in selected]
    return items


def _material_title(material):
    return ' '.join(str(s) for s in (material.code, material.name, material.spec, material.brand) if s)


def _named_requisition_picker(message, warehouse):
    # Do not silently answer a named picker question with a warehouse total.
    compact = re.sub(r'\s+', '', message)
    if warehouse:
        compact = compact.replace(warehouse.name, '').replace(warehouse.code or '', '')
    compact = re.sub(r'^(?:请问|麻烦|请查询|查询|查看)+', '', compact).strip('，,：:')
    day = r'(?:今天|今日|昨天|昨日|本周|上周|本月|上月)'
    verb = r'(?:领了|领用|领走|领料|领取)'
    name_chars = r'[\u4e00-\u9fff·]{2,8}'
    match = (re.search(r'(?:领料人|领用人)(?:为|是|叫|：|:)\s*(' + name_chars + r')(?=[，,。?？]|$|' + day + ')', compact)
             or re.match(r'^(' + name_chars + r')' + day + verb, compact)
             or re.match(r'^' + day + r'(' + name_chars + r')' + verb, compact))
    if not match:
        return None
    candidate = match[1]
    if candidate in {'实际','完成','所有','已经','已经完成','一共','总共','多少','哪些人','是谁','有哪些人','我们','他们'}:
        return None
    return candidate


def _movement_response(message, inbound, *, supplier_name=None, limit=None):
    if limit is None:
        limit = 12 if inbound else 200
    if not can_query('warehouse_insights'):
        if inbound and can_query('purchase_insights'):
            return _ai_json_response('当前岗位可查采购订单和待到货进度。入库明细需要仓库查询权限。',
                                       actions=[{'label': '采购订单', 'url': url_for('purchase_order_list')}])
        return _ai_permission_denied_response('warehouse_insights')
    warehouse, error = _warehouse(message)
    if error:
        return _ai_json_response(error)
    included, excluded, kinds = _movement_types(message, inbound)
    if len(included) > 1 or len(excluded) == len(kinds):
        return _ai_json_response('请指定一种入库类型分别查询。' if inbound else '请指定一种出库类型分别查询。')
    kind = next(iter(included), None)
    label = kind or ('入库' if inbound else '出库')
    start, end, period = _movement_period(message)
    pending = bool(re.search(r'未完成|待完成|没完成|待处理|草稿', message)) and not re.search(
        r'(?:不含|排除|不要|不算)(?:未完成|草稿)|(?:未完成|草稿)(?:单据)?(?:不算|不要算|排除)', message)
    status = 'pending' if pending else 'completed'
    scope = f'仓库「{warehouse.name}」' if warehouse else '全部仓库'
    params = dict(date_start=start.isoformat(), date_end=end.isoformat(), status=status)
    order, item, link, detail = ((InOrder, InOrderItem, InOrderItem.in_order_id, 'in_order_detail')
                                  if inbound else (OutOrder, OutOrderItem, OutOrderItem.out_order_id, 'out_order_detail'))
    filters = [order.date.between(start, end), order.status == status]
    if not inbound and kind == '领料单':
        filters.append(order.requisition_filter())
        picker = _named_requisition_picker(message, warehouse)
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
    list_suppliers = inbound and re.search('哪些供应商|哪几家|供应商名单|按供应商|供应商有哪些', message)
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
    materials = _movement_materials(message, warehouse)
    if materials is not None:
        broad = (inbound and len(materials) > 1 and is_purchase_arrival_query(message)
                 and not re.search(r'和|以及|各自|、|分别', message))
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
    if total and (rank or is_purchase_arrival_query(message) or re.search('多少|合计|汇总|最多|排名|排行|总量', message)):
        summed = fn.round(fn.sum(item.quantity), 4)
        groups = (q.with_entities(Material, summed)
                  .group_by(Material.id).order_by(summed.desc(), Material.code).all())
        quantities, ranking = {}, {}
        for mat, qty in groups:
            unit = mat.unit.name if mat.unit else f'（{mat.code}单位未填）'
            quantities[unit] = quantities.get(unit, Decimal(0)) + Decimal(str(qty or 0))
            ranking.setdefault(unit, []).append((mat, qty))
        reply += '数量合计：' + '、'.join(f'{_number(q)}{u}' for u, q in quantities.items()) + '。'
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
                    reply += f'\n{"并列" if tied else ""}第{place}名 {_material_title(mat)} {_number(qty)}{unit}'
            reply += '。'
    if list_suppliers:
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
    if materials and len(materials) > 1:
        # 单据列表只支持单编码，不能跳转到悄悄丢失物料筛选的列表。
        actions = []
    return _ai_json_response(reply, cards, actions)


def today_received_response(message, *, supplier_name=None, limit=12):
    return _movement_response(message, True, supplier_name=supplier_name, limit=limit)


def _period_query(message, intent_payload=None):
    if re.search(r'流水|变动|生成|新增|创建|制作|如何|怎么|为什么|操作步骤|单号|PO\d', message, re.I):
        return None
    periods = set(_QUERY_PERIOD.findall(message))
    # 预计交期也要检查多日期，不能只取命中的第一个日期。
    tomorrow = bool(re.search('明天|明日', message))
    if len(periods) + tomorrow > 1 and (re.search('入库|出库|领料|采购单|采购订单|到货|待收货', message)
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
    if not periods or not re.search(
            r'哪些|什么|多少|几张|列出|查询|查看|明细|清单|汇总|最多|排名|排行|前\d+名|导出|金额|几家|有什么|哪几|啥', message):
        return None
    received = bool(re.search(r'入库|到货|收货|送了', message))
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
    # 明确索取操作规程时展示授权知识库原文及出处，不能用于回答实时数量。
    # API 故障由入口直接返回，不能在此接管。
    if (not intent_payload and re.search(r'SOP|知识库', message, re.I)
            and not re.search(r'多少|余额|明细|结存|几种|几条|实际数量', message)):
        source = read_answers().knowledge(message, context)
        if source is not None:
            return source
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
            if is_purchase_arrival_query(message):
                return _period_query(message, intent_payload)
            turns = _idle_turns(message, history)
            if turns and (len(turns) > 1 or re.search('多少|哪些|几种|几条|明细|查询|统计', message)):
                return _idle_response(turns)
        if re.search('库存|存量|还剩多少|有多少', message):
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
    if message.strip() == '最近未完成的生产领料单和委外加工进度':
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
    if re.search(r'有哪些物料|所有物料', message) and not re.search(r'低库存|预警|异常|缺货', message):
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
            card = _ai_material_payload(material)
            card.update(stock=normalize_stock_quantity(quantities.get(material.id,0)), warehouse=warehouse.name)
            cards.append(card)
        return _ai_json_response(f'仓库「{warehouse.name}」按物料档案列出前{len(cards)}条，共{total}条；无此仓库存记录显示0，不同单位不合计。', cards,
                                  [{'label':'完整库存列表','url':url_for('stock_query',warehouse_id=warehouse.id)}])
    response = _purchase_progress(message)
    if response is not None:
        return response
    numbers = re.findall(r'(?i)(?<![A-Za-z0-9])(?:PO|IN|OUT|SO|PR|ADJ|CK|SUB|REQ)\d{5,}', message)
    if numbers and re.search(r'查|查询|查看|单号|单据', message):
        capability = 'purchase_insights' if numbers[0].upper().startswith(('PO','PR')) else ('sales_insights' if numbers[0].upper().startswith('SO') else 'warehouse_insights')
        if not can_query(capability):
            return _ai_permission_denied_response(capability)
        if len(set(numbers)) != 1:
            return _ai_json_response('请明确一个单据编号。')
        cards = _ai_find_orders(numbers[0])
        return _ai_json_response(f'找到 {len(cards)} 张相关单据。' if cards else f'没有找到单据 {numbers[0]}，请核对单号；不会猜测单据数据。', cards)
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
        if warehouse:
            quantities = get_warehouse_stock_quantities(warehouse)
            materials = Material.query.filter(Material.id.in_(list(quantities))).all()
            amount = sum((Decimal(str(quantities[m.id])) * Decimal(str(m.price or 0)) for m in materials), Decimal(0))
            return _ai_json_response(f'仓库「{warehouse.name}」库存金额 {_number(amount)}元，按该仓全部物料库存 × 档案单价计算。')
        response = read_answers().intent(message, {'intent':'analysis_stock_value','params':{}}, context)
        body = response.get_json()
        return _ai_json_response('全系统口径。' + body['reply'], body.get('cards'), body.get('actions'))
    if re.search(r'缺料.*(?:原因|一定|步骤)|库存.*(?:错了|为什么|怎么办)', message):
        if not can_query('knowledge_base'):
            return _ai_permission_denied_response('knowledge_base')
        return _ai_json_response('缺料不一定是账错。请依次核查：\n1. 实际可用数量不足：按物料编码、规格和领用仓库核对本次需求及实物。\n2. 单据仍是草稿：检查入库单是否pending；待确认草稿不增加库存，电脑端手工整单保存即完成入库。\n3. 仓库或物料选错：对照库存查询和流水，检查是否入到其他仓库或相似规格。\n先核对实物，保存盘点草稿不改库存，电脑端完成盘点时差异自动过账。')
    # A narrow arithmetic form is safe offline; never evaluate user expressions.
    stocktake = re.search(r'账面\s*(\d+(?:\.\d+)?)\s*(套|个|件|米).*实盘\s*(\d+(?:\.\d+)?)\s*\2', message)
    if stocktake and re.search(r'怎么|如何|处理', message):
        difference = Decimal(stocktake[3]) - Decimal(stocktake[1])
        return _ai_json_response(f'按你提供的数量，实盘减账面差异 {_number(difference)}{stocktake[2]}。先核对物料、仓库和实盘数，再录入盘点单；保存盘点草稿不改库存，电脑端完成盘点时差异自动过账。历史单据请核对关联调整单状态，AI 不直接修改库存。')
    packages = re.search(r'(\d+(?:\.\d+)?)\s*个零件.*每箱\s*(\d+(?:\.\d+)?)\s*个.*已发\s*(\d+(?:\.\d+)?)\s*箱', message)
    if packages and re.search(r'算|剩多少', message):
        remaining = Decimal(packages[1]) - Decimal(packages[2]) * Decimal(packages[3])
        return _ai_json_response(f'按你提供的数量计算，还剩 {_number(remaining)}个；没有查询或修改业务单据。')
    receipt = re.search(r'订\s*(\d+(?:\.\d+)?)\s*(套|个|件|米).*已到\s*(\d+(?:\.\d+)?)\s*\2.*其中\s*(\d+(?:\.\d+)?)\s*\2退', message)
    if receipt and re.search(r'净收|还欠', message):
        net = Decimal(receipt[3]) - Decimal(receipt[4])
        remaining = max(Decimal(receipt[1]) - net, Decimal(0))
        return _ai_json_response(f'按你提供的数量计算，净收到 {_number(net)}{receipt[2]}，还欠 {_number(remaining)}{receipt[2]}；不是系统单据查询结果，也没有修改单据。')
    per = re.search(r'每件(?:要|需|需要)?\s*(\d+(?:\.\d+)?)\s*米', message)
    count = re.search(r'(?:做|生产)\s*(\d+(?:\.\d+)?)\s*件', message)
    loss = re.search(r'(\d+(?:\.\d+)?)\s*%\s*损耗', message)
    if per and count and loss and re.search(r'多少|计算', message):
        if not can_query('knowledge_base'):
            return _ai_permission_denied_response('knowledge_base')
        total = Decimal(per[1]) * Decimal(count[1]) * (1 + Decimal(loss[1])/100)
        return _ai_json_response(f'共需 {_number(total)}米（每件{per[1]}米 × {count[1]}件，另加{loss[1]}%损耗）。这里只计算，不创建单据。')
    stock = _stock_response(message, history)
    if stock is None and not intent_payload:
        # 离线报表查询保留原有权限、实时数据来源和统计范围。
        return read_answers().analysis(message, context)
    return stock
