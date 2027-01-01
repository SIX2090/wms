"""Read-only assistant adapters. AI_FIX_TASK: WMS-AI-THINK-001-FIX-REPORTS"""
from datetime import date
import re

from flask import current_app, url_for
from ai.read_answers import can_query

from ai.read_scope import (_attributes, _canonical_spec, _mark_live_read, _movement_materials,
                             _named_materials, _number, _warehouse, is_purchase_arrival_query)
from models import Material, SalesOrder, WorkOrder
from services.inventory_analysis_report import INVENTORY_ANALYSIS_IDLE_DAYS_DEFAULT
from services.report_catalog import REPORT_DEFINITIONS, REPORT_TYPE_ORDER
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from services.stock_primitives import get_active_warehouses
from ai.legacy import report_prices_visible
from services.report_access import _can_view_report, _REPORT_CENTER_CONSOLIDATED_HIDDEN


_IDLE = re.compile(r'呆料|呆滞|死库存|慢动销|滞销|库存积压|积压(?:库存|物料|材料)|长期未出库|(?:天|个月)(?:没(?:有)?|未|无)(?:发生)?出库')
# AI_FIX_TASK: WMS-AI-THINK-001-FIX-FILTER
_FOLLOW = re.compile(r'^(?:.{1,20}仓(?:库)?[A-Za-z0-9]*呢[？?。]?$|只看|其中|那|换成|超过|改成|改为|按仓|分仓|导出|全仓|只查)')
_ACTION = re.compile(r'生成|开单(?!日期)|创建|登记|新增|制单|修改|通知|删除|下推|草稿|如何|怎么')
_DAYS = re.compile(r'(超过|大于|至少|满)?\s*(\d+)\s*天')


def _local_read(message):
    if _ACTION.search(message):
        return False
    return bool(_IDLE.search(message) or is_purchase_arrival_query(message)
                or (re.search(r'\d\s*[*×xX乘]\s*\d', message) and re.search('库存|有多少|剩多少', message))
                or re.search(r'待到货|还没到货|预计到货|哪些报表|报表目录|打开.*报表|(?:查询|查看|查).*(?:SO|WO)\d{5,}', message, re.I))


def _idle_turns(message, history):
    if _ACTION.search(message):
        return []
    # AI_FIX_TASK: WMS-AI-THINK-001-FIX-CONTEXT
    direct = [message] if _IDLE.search(message) else []
    if direct and not _FOLLOW.match(message):
        return direct
    if re.search('入库|到货|出库|领料|采购|待收|销售|工单|发货|流水|库存查询|库存多少|库存有多少',message):
        return direct
    if not _FOLLOW.match(message) or not isinstance(history, list):
        return direct
    turns = [message]
    for turn in reversed(history[-20:]):
        if not isinstance(turn, dict) or turn.get('role') != 'user':
            continue
        text = turn.get('content')
        if not isinstance(text, str) or _ACTION.search(text):
            break
        turns.insert(0, text)
        if _IDLE.search(text):
            direct = turns.copy()
            if not _FOLLOW.match(text):
                return turns
        if not _FOLLOW.match(text):
            break
    return direct


def _idle_response(turns):
    if not can_query('warehouse_insights') or not _can_view_report('inventory_analysis'):
        return _ai_permission_denied_response('warehouse_insights')
    days = current_app.extensions['wms_ai_setting_int']('stock_idle_days', INVENTORY_ANALYSIS_IDLE_DAYS_DEFAULT)
    warehouse, materials = None, None
    per_warehouse = False
    for text in turns:
        if re.search('没动|未动|无变动|没领|未领|未消耗|无消耗|未入库|没有入库', text):
            return _ai_json_response('呆滞料报表按最后出库计算。只看领用、净消耗或全部库存变动时口径不同，请明确要核对的流水类型。')
        periods = _DAYS.findall(text)
        if len(periods) > 1 or (periods and len(periods[0][1]) > 4):
            return _ai_json_response('请指定一个有效的呆滞天数。')
        if periods:
            op, raw = periods[0]
            days = int(raw) + int(op in ('超过','大于'))
        if not 1 <= days <= 9999 or re.search('个月|半年|一年|不足|少于|小于|以内',text):
            return _ai_json_response('请用天数指定一个正数下限，呆滞按最后出库日期计算。')
        if re.search('全仓|全部仓库|所有仓库|分仓|各仓库|每个仓库', text):
            warehouse = None
            per_warehouse = bool(re.search('分仓|各仓库|每个仓库', text))
        subject = re.sub(r'全仓|分仓|按仓|全部仓库|所有仓库|各仓库|每个仓库|^仓库(?=现在|目前|里|内|中|有|多少)', '', text)
        wh, error = _warehouse(subject)
        if error:
            return _ai_json_response(error)
        if wh:
            warehouse = wh
        subset = _movement_materials(_DAYS.sub('', subject), wh)
        if subset is None and re.search('呆料|呆滞', subject):
            # 去掉时间和提问措辞后，再按档案中的品类、颜色及规格筛选。
            short = _DAYS.sub('', subject).replace('是不是', '')
            if wh:
                short = short.replace(wh.name, '').replace(wh.code or '', '')
            short = re.sub(r'(?:没有|没|无|未)(?:发生)?出库|呆料|呆滞(?:物料|料|库存)?', '', short)
            filler = (r'请问|查询|查一下|查看|只查|只看|其中|现在|目前|多少种?|几种|什么|哪些|'
                      r'分析|统计|明细|清单|报表|汇总|列出|导出|总数|换成|改成|改为|'
                      r'是否为|属于|当前|仓库|全部|一共|总共|库存|物料|材料|库里|[有的是还里内中吗呢？?。，,\s]')
            short = re.sub(r'^(?:' + filler + r')+', '', short)
            short = re.sub(r'(?:' + filler + r')+$', '', short)
            if short:
                attrs, name = _attributes(_canonical_spec(short))
                term = name.strip(' 的')
                if term or attrs:
                    subset = _named_materials(short, category=term) if term else []
        if subset == []:
            return _ai_json_response('未找到指定物料，请核对编码、名称和规格。')
        if subset:
            materials = subset
        elif len(turns) > 1 and text != turns[0] and not (wh or periods or re.search('全仓|分仓|各仓|导出',text)):
            return _ai_json_response('未识别追问中的物料或仓库，请提供物料编码或仓库名。')
    reply = _idle_summary(days, warehouse=warehouse, materials=materials, per_warehouse=per_warehouse)
    actions = [{'label': '分仓呆滞料分析报表（系统默认天数）',
                'url': '/report/view/inventory_analysis' + (f'?warehouse_id={warehouse.id}' if warehouse else '')}]
    if '导出' in turns[-1]:
        reply += '\n请在报表中核对仓库、物料和呆滞标记后导出。自定义天数不会自动带入。'
    _mark_live_read()
    return _ai_json_response(reply, actions=actions)


def _idle_summary(days, *, warehouse=None, materials=None, per_warehouse=False, limit=12):
    prices = report_prices_visible()
    ids = [m.id for m in materials] if materials else None

    def rows(wh):
        filters = {'include_prices': prices, 'warehouse_id': wh.id if wh else None}
        return current_app.extensions['wms_ai_inventory_page'](
            filters, idle_only=True, idle_threshold=days, material_ids=ids, aggregate=wh is None)[1]

    lines = []
    if warehouse:
        data = rows(warehouse)
        scope = warehouse.name
    else:
        by_code = {}
        for wh in get_active_warehouses():
            local = rows(wh)
            lines.append(f'{wh.name} {len(local)} 种')
            for row in local:
                by_code.setdefault(row['code'], []).append((wh.name, row))
        scope = '各仓库分别判断后按编码去重' if per_warehouse else '全仓合并判断'
        data = [entries[0][1] for entries in by_code.values()] if per_warehouse else rows(None)
        lines = ['分仓判断（各仓库分别计算）' + '，'.join(lines) + f'，去重 {len(by_code)} 种。']
    if materials:
        scope += f'，限定 {len(ids)} 个匹配编码'
    lines.insert(0, f'{scope}，有库存且至少{days}天未出库的呆滞料共 {len(data)} 种。')
    basis = '只看本仓出库。' if warehouse else '分仓只看本仓出库，全仓看各仓最后一次出库。'
    lines.append(f'截至{date.today()}，从未出库按建档日计算。{basis}')
    if not data:
        return '\n'.join(lines)
    if per_warehouse and not warehouse:
        lines.append('按仓明细请打开呆滞料分析报表。')
        return '\n'.join(lines)
    if len(data) > limit:
        lines.append(f'以下仅列前 {limit} 种。')
    lines += ['| 物料编码、名称及规格 | 库存 | 最后出库 | 呆滞天数 |' + (' 当前参考价估值 |' if prices else ''),
              '|---|---:|---|---:|' + ('---:|' if prices else '')]
    for r in sorted(data, key=lambda r:(-r['idle_days'],r['code']))[:limit]:
        label = ' '.join([r['code'], r['name'], r['spec']]).replace('|','／').replace('\n',' ')
        lines.append(f"| {label} | {_number(r['stock'])}{r['unit']} | {r['last_out_date'] or '无出库记录'} | {r['idle_days']} |"
                     + (f" {r['stock_value']:,.2f} |" if prices else ''))
    return '\n'.join(lines)


def _order_response(message):
    numbers = re.findall(r'(?<![A-Z0-9_.-])(?:SO|WO|IN|OU|PO|PR|CK)\d{5,}[A-Z0-9_.-]*', message.upper())
    if not numbers or not numbers[0].startswith(('WO','SO')) or _ACTION.search(re.sub(r'开单(?=日|时间|是在)', '', message)):
        return None
    if len(set(numbers)) != 1:
        return _ai_json_response('请指定一个单据编号。')
    no = numbers[0]
    sales = no.startswith('SO')
    cap = 'sales_insights' if sales else 'warehouse_insights'
    if not can_query(cap):
        return _ai_permission_denied_response(cap)
    if sales:
        doc = SalesOrder.query.filter_by(order_no=no).first()
        title, endpoint = '销售订单','sales_order_detail'
    else:
        doc = WorkOrder.query.filter_by(work_order_no=no).first()
        title, endpoint = '工单','work_order_detail'
    if doc is None:
        return _ai_json_response(f'未找到{title} {no}，请核对单号。')
    cards = []
    if sales:
        reply = f'{title} {no}，开单日期 {doc.date}，交期 {doc.delivery_date or "未填"}，状态 {doc.status}，共 {len(doc.items)} 行。'
        for line in doc.items[:20]:
            mat = line.material
            from decimal import Decimal, ROUND_HALF_UP
            shipped = line.shipped_quantity or 0
            due = max(Decimal(0), Decimal(str(line.quantity)) - Decimal(str(shipped)))
            due = due.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
            unit = mat.unit.name if mat.unit else ''
            cards.append({'title':f'{mat.code} {mat.name} {mat.spec or ""}',
                          'meta':f'合同 {line.contract_no or "未填"}，订购 {_number(line.quantity)}{unit}，已发 {_number(shipped)}{unit}，欠交 {_number(due)}{unit}'
                                 + (f'，行交期 {line.delivery_date}' if line.delivery_date else '')})
        if re.search('退货|关联.*出库',message):
            reply += '当前只列订单记录，请在原单核对关联出库及退货。'
    else:
        from services.work_order_sync import work_order_net_materials
        mat = doc.material
        unit = mat.unit.name if mat.unit else ''
        done = doc.completed_quantity or 0
        reply = (f'工单 {no}，{mat.code} {mat.name} {mat.spec or ""}，状态 {doc.status}，计划 {_number(doc.planned_quantity)}{unit}，'
                 f'已完工 {_number(done)}{unit}，计划与完工差额 {_number(doc.planned_quantity-done)}{unit}。')
        net = work_order_net_materials(doc.id)
        reply += f'净领料（已扣退料）共 {len(net)} 个编码。'
        items = Material.query.filter(Material.id.in_(net.keys())).order_by(Material.code).limit(20) if net else ()
        for item in items:
            cards.append({'title': f'{item.code} {item.name} {item.spec or ""}',
                          'meta':f'净领 {_number(net[item.id])}{item.unit.name if item.unit else ""}'})
        if re.search('齐套|缺料|委外|退料|缺口|待入库|合同|BOM',message,re.I):
            reply += '当前只核对工单和净领料，其他情况请在原单核对，不能据此判断齐套。'
    _mark_live_read()
    if len(cards)==20:
        reply += '明细最多显示前20项。'
    return _ai_json_response(reply, cards, [{'label':title,'url':url_for(endpoint,id=doc.id)}])


def _report_directory(message):
    from flask_login import current_user
    from ai.legacy import business_access
    if not business_access():
        return _ai_json_response('当前账号未开放助手查询权限。')
    role = current_user.role
    roles = getattr(current_app.view_functions['report_view'], '_required_roles', ())
    if role != 'admin' and role not in roles:
        return _ai_json_response('当前账号没有查看报表的权限。')
    # AI_FIX_TASK: WMS-AI-THINK-001-FIX-CATALOG
    # 先识别完整标题，再查权限，避免把无权访问的“采购入库明细表”改成“入库明细表”。
    definitions = REPORT_DEFINITIONS
    matches = {key: d['title'] for key, d in definitions.items() if d['title'] in message}
    aliases = {key: title.replace('往来', '') for key, spec in definitions.items()
               if '往来对账单' in (title := spec['title'])}
    for key, alias in aliases.items():
        if alias in message:
            matches[key] = definitions[key]['title']
    specific = [key for key, title in matches.items()
                if not any(title != other and title in other for other in matches.values())]
    if len(specific) > 1:
        return _ai_json_response('请指定一张要打开的报表。')
    actions = []
    # 子视图可按完整名称打开，目录只列正式报表中心的卡片。
    for key in specific or REPORT_TYPE_ORDER:
        if key in _REPORT_CENTER_CONSOLIDATED_HIDDEN or not _can_view_report(key):
            continue
        if key == 'purchase_price_analysis' and not report_prices_visible():
            continue
        title = definitions[key]['title']
        if aliases.get(key) and aliases[key] in message:
            title += f'（{aliases[key]}）'
        actions.append(dict(label=title, url=url_for('report_view', report_type=key)))
    if specific:
        if not actions:
            return _ai_json_response('当前报表不在可见入口中，请核对报表中心和访问权限。')
        return _ai_json_response(f"请在《{actions[0]['label']}》核对筛选条件后查询。", actions=actions)
    if re.search('哪些报表|报表目录|所有报表|全部报表|报表有哪些', message):
        return _ai_json_response(f'当前角色可见的报表入口共 {len(actions)} 个。', actions=actions)
    return None


# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
def _kit_response(message):
    """只读普通 BOM 齐套试算。工单、项目及委外不能用当前普通 BOM 替代。"""
    if (not re.search(r'BOM|物料清单', message, re.I)
            or not re.search('缺|生产|齐套|选版|可产|能做|能做出', message)
            or re.search(r'工单|委外|合同|项目|总表|WO\d|生成|开单|删除|新增|如何|怎么|步骤', message, re.I)):
        return None
    if not can_query('warehouse_insights'):
        return _ai_permission_denied_response('warehouse_insights')
    from ai.quantity_reasoning import normalize_quantities
    from models import BOM, BOMItem
    from sqlalchemy.orm import selectinload
    from services.production_reconciliation import calculate_bom_kitting

    link = [{'label': '查看产品 BOM', 'url': url_for('bom_list')}]
    warehouse, error = _warehouse(message)
    if error:
        return _ai_json_response(error)
    tokens = re.findall(r'[a-z0-9][a-z0-9_.-]*', message, re.I)
    options = BOM.query.filter(BOM.status == 'active', BOM.product_code.in_(tokens)).all()
    versions = re.findall(r'(?:版本|选版)\s*[:：]?\s*([a-z0-9_.-]+)', message, re.I)
    if len(versions) > 1 or len({b.product_code for b in options}) > 1:
        return _ai_json_response('请明确一个产品和一份 BOM 版本。', actions=link)
    if versions:
        options = [b for b in options if b.version.casefold() == versions[0].casefold()]
    if len(options) > 1:
        return _ai_json_response('该产品有多份启用 BOM，请明确选择版本再试算。', actions=link)
    quantities = re.findall(r'(?<![a-zA-Z0-9_.-])(\d+(?:\.\d+)?)\s*(?:套|件|台|个)', normalize_quantities(message))
    if not warehouse or len(options) != 1 or len(quantities) != 1:
        return _ai_json_response('请核对启用的产品 BOM、产品编码、版本、计划生产数量和领料仓，缺少条件无法试算。', actions=link)
    if not 0 < float(quantities[0]) <= 100000 or re.search('在途|未到|另加|额外|备用|损耗|不扣', message):
        return _ai_json_response('请在 BOM 齐套页核对套数和附加条件，当前只支持按原用量和仓库可用库存试算。', actions=link)
    active = BOM.query.filter_by(status='active').options(
        selectinload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
        selectinload(BOM.items).joinedload(BOMItem.unit)).all()
    try:
        plan = calculate_bom_kitting(options[0], warehouse, quantities[0], active_boms=active)
    except ValueError as exc:
        return _ai_json_response(f'无法试算，请核对 BOM。{exc}', actions=link)
    _mark_live_read()
    lines = [f'{warehouse.name}，产品 {plan["product_code"]}，BOM {plan["bom_no"]} 版本 {plan["version"]}。'
             f'计划生产 {quantities[0]} 套，已扣销售占用，最多可产 {plan["max_producible_sets"]} 套，缺料 {plan["shortage_count"]} 种。']
    for row in sorted(plan['items'], key=lambda row: row['kitted'])[:20]:
        u = row['unit']
        lines.append(f'{row["material_code"]} {row["material_name"]} {row["spec"]}，需 {_number(row["required_qty"])}{u}，'
                     f'可用 {_number(row["available_stock"])}{u}，缺 {_number(row["shortage_qty"])}{u}。')
    if plan['total_material_count'] > 20:
        lines.append('仅预览前20种，缺料优先。请打开 BOM 核对完整明细。')
    return _ai_json_response('\n'.join(lines), actions=link)


def business_read_response(message, history):
    kit = _kit_response(message)
    if kit is not None:
        return kit
    if (re.search('打开|入口|在哪|哪些报表|报表目录|所有报表|全部报表|报表有哪些', message)
            and ('报表' in message or '对账单' in message or any(d['title'] in message for d in REPORT_DEFINITIONS.values()))):
        directory = _report_directory(message)
        if directory is not None:
            return directory
    turns = _idle_turns(message, history)
    if turns:
        return _idle_response(turns)
    if not _ACTION.search(message.replace('怎么样', '')) and re.search('消耗趋势|消耗分析|消耗多少',message):
        message = re.sub(r'全仓(?:库)?', '全部仓库', message)
        if not can_query('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')
        wh,error = _warehouse(message)
        if error:
            return _ai_json_response(error)
        matches = _movement_materials(message, wh)
        if not matches or len(matches) != 1:
            return _ai_json_response('请指定一个物料编码再查询净消耗。')
        from ai.inventory_intents import _ai_parse_flow_time_range
        from ai.read_scope import _QUERY_PERIOD
        term = re.search(r'(\d{1,4})天',message)
        days = int(term[1]) if term else 30
        options = {}
        if _QUERY_PERIOD.search(message):
            if len(_QUERY_PERIOD.findall(message)) != 1:
                return _ai_json_response('请指定一个消耗统计期间。')
            try:
                start, end, label = _ai_parse_flow_time_range(message, strict=True)
            except ValueError as exc:
                return _ai_json_response(str(exc))
            if label.startswith('最近'):
                days = int(label[2:-1])
            elif start.date() > date.today() or end.date() > date.today():
                return _ai_json_response('尚未发生的消耗不能计入实际用量，请核对日期。')
            else:
                options['period'] = (start, end, label)
        return _ai_json_response(current_app.extensions['wms_ai_consumption'](
            matches[0].code, days=days, warehouse=wh.name if wh else None, **options))
    return _order_response(message)
