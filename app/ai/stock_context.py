"""AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
只从当前用户的库存问题恢复限定条件。库存、采购到货和权限由应答时重新核实。
"""
import re
from decimal import Decimal, InvalidOperation

from ai.material_lookup import _ai_find_materials_from_message
from ai.quantity_reasoning import normalize_quantities
from ai.read_scope import _movement_materials, _warehouse
from models import Material
from services.stock_primitives import get_default_warehouse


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


def _quantity(text, unit):
    units = sorted({unit, '套', '个', '件', '米', '根', '条', '箱', '包', '公斤', '千克', 'kg', '克', 'g', '吨', '台', '只', '把', '支', '片', '张', '卷', '块'} - {''}, key=len, reverse=True)
    pattern = r'(?<![A-Za-z0-9_.])(-?\d+(?:\.\d+)?)\s*(' + '|'.join(map(re.escape, units)) + r')'
    if re.search(r'(?<![A-Za-z0-9_.])\d+(?:\.\d+)?\s*(?:至|到|或|还是|[～~—-])\s*\d+(?:\.\d+)?\s*(?:'
                 + '|'.join(map(re.escape, units)) + ')', text):
        return None, '请明确一个需求数量，不能用区间端点代替。'
    text = re.sub(r'(?<![\d,.])\d{1,3}(?:,\d{3})+(?![\d,])', lambda m: m[0].replace(',', ''), text)
    if re.search(r'\d[,，]\d', text):
        return None, '请明确数量中的分隔符，避免把多个数量混为一个。'
    values = re.findall(pattern, text)
    if not values:
        values = [(m, unit) for m in re.findall(r'数量\s*(?:改成|改为|换成|为|是|[:：])?\s*(-?\d+(?:\.\d+)?)(?![\d.])', text)]
    if not values:
        return None, None
    if len(values) != 1:
        return None, '请明确本次需求数量。检测到多组数量，请选择其中一组，或说明是否需要合计。'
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
    if previous and re.fullmatch(r'(?:刚才)?(?:不是这个(?:仓库|物料)|说错了[，,]?重新计算)[。？！?!]*', compact):
        return {'error': '请明确需要更正的物料、仓库或数量，确认后再按最新数据计算。'}
    # 简短的领用数量是当前查询的需求条件，不能据此创建单据或执行领用。
    requested = bool(previous and previous.get('materials') and re.fullmatch(
        r'(?:我)?(?:要领|需领|要用|需要)\d+(?:\.\d+)?[a-zA-Z\u4e00-\u9fff]{1,3}[。？！?!]*',
        normalize_quantities(compact)))
    correction = previous and re.fullmatch(r'不是.+?[，,](?:是|改成|换成)(.+?)[。？！?!]*', compact)
    if correction:
        text = compact = correction[1]
    prior_scope = re.search(r'(?:按|用|沿用)(?:刚才|上次)(?:的|那个)?仓库?', compact)
    compare_prior = re.search(r'(?:刚才|上次).*两个仓.*(?:合计|总共|加起来)', compact)
    if prior_scope:
        if not previous or not previous.get('warehouse') or previous.get('all_warehouses'):
            return {'error': '请明确要沿用的仓库。'}
        text = re.sub(prior_scope[0], '', text, count=1)
        compact = compact.replace(prior_scope[0], '', 1)
    followup = bool(prior_scope or compare_prior or correction or requested or re.match(r'^(那|那么|把?数量|改成|改为|换成|换到|单位|它的|这个物料|两个仓|还是要)', compact)
                    or (previous and re.match(r'^(?:如果|假如)?(?:我)?(?:要领|需领|要用|需要)\S+?(?:够|缺|差)', compact))
                    or (previous and re.match(r'^(算上|扣除|考虑|不算|不扣|不考虑).*在途', compact))
                    or (previous and re.fullmatch(r'.{1,20}仓(?:库)?[A-Za-z0-9]*呢[?？]?', compact)))
    demand_query = bool(re.search(r'(?:要用|需要|要领|需领).*(?:缺口|够不够|还差)', compact))
    stock = demand_query or bool(re.search(r'库存|存量|有多少|还剩多少|还多吗|还够吗|够不够|够用|缺多少|差多少|还差|能领|查实.*对不对', compact))
    trace = re.search(r'库存.*(?:对不上|差异|为什么是)', compact)
    if '从未入库' in compact and '库存' in compact:
        text = text.replace('从未入库', '')
    if (re.search(r'报表|金额|价值|来源|开单|生成|创建|登记|新增', compact)
            or (not trace and re.search(r'入库|出库|草稿', compact.replace('从未入库', '')))
            or ('流水' in compact and not re.search('对不上|不对|差异',compact))):
        return None
    if not stock and not followup and not _WAREHOUSE_AVAILABILITY.fullmatch(compact):
        return None
    state = dict(previous or {}) if followup else {}
    if prior_scope:
        state = {'warehouse': previous['warehouse']}
    state.pop('error', None)
    if state.pop('combine_two', False):
        state.pop('all_warehouses', None)
    combine_two = bool(re.search(r'两个仓.*(?:加起来|合计|总共|一共)', compact))
    compact = compact.replace('全仓库', '全部仓库').replace('全仓', '全部仓库')
    excluded = r'(?:不要|不查|不看|不是|排除)(?:默认仓库?|全(?:部|所有)?仓库?)[，,]?'
    if re.search(excluded, compact):
        text = compact = re.sub(excluded, '', compact)
        if not _warehouse(compact)[0]:
            return {'error': '请明确要查询的仓库，不使用已排除的仓库。'}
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
        alias and re.fullmatch(r'(?:那|那么|换成|换到|改成|改为)?' + re.escape(alias)
                               + r'(?:呢|还?够(?:用|不够)?吗?)?[?？。]?', compact)
        for alias in (warehouse.name, warehouse.code))
    if prior_scope and warehouse and warehouse != previous['warehouse']:
        return {'error': '本轮仓库与上一轮不同，请确认要查询的仓库。'}
    materials = None if only_scope else _materials(text, warehouse)
    spec = re.fullmatch(r'(?:那|只要|换成|改成|规格|是)*(\d{3,})(?:的)?(?:呢)?[？?。]?', compact)
    if followup and spec and state.get('materials'):
        names = {m.name for m in state['materials']}
        if len(names) != 1:
            return {'error': '请明确物料编码和规格。'}
        materials = Material.query.filter_by(name=next(iter(names)), spec=spec[1], status='active').all()
        if len(materials) != 1:
            return {'error': '请明确物料编码和规格。'}
    if materials == []:
        return {'error': '找不到匹配的物料，请核对编码、规格和品牌。'}
    if materials:
        if (not followup and warehouse and previous and not previous.get('error')
                and previous.get('materials') == materials and not previous.get('all_warehouses')):
            # 连续独立查同一物料只保留对比仓，不继承上轮的需求、交期或在途。
            compared = list(previous.get('comparison_warehouses') or [])
            if warehouse not in compared:
                compared.append(warehouse)
            state['comparison_warehouses'] = compared
        old = state.get('materials')
        if old and materials != old:
            if warehouse:
                state['comparison_warehouses'] = [warehouse]
            else:
                state.pop('comparison_warehouses', None)
            same_unit = len(old) == len(materials) == 1 and old[0].unit and old[0].unit == materials[0].unit
            if not same_unit and re.search('沿用|数量不变|同样数量|同样需求', compact):
                return {'error': '请核对新物料的单位和需求数量，不能直接沿用原数量。'}
            if not (same_unit and (correction or re.search(r'同样数量|同样需求|数量不变|还是这么多|沿用(?:之前|刚才|原来)的?(?:数量|米数|件数|套数)', compact))):
                state.pop('quantity', None)
                state.pop('demand', None)
                state.pop('supply_terms', None)
                state.pop('required_dates', None)
        state['materials'] = materials
    elif followup and not only_scope:
        subject = compact
        if warehouse:
            for alias in (warehouse.name, warehouse.code):
                if alias:
                    subject = subject.replace(alias, '')
        if re.search(r'[A-Za-z][A-Za-z._-]*\d|(?:物料|编码)[：:]?[A-Za-z0-9]', subject):
            return {'error': '未找到指定物料，请核对物料编码。'}
        # 追问仅能在没有新主体时继承旧物料，不能把未命中当成没有指定。
        noun = re.sub(r'^(?:那么|那|换成|改成|只要|如果|假如)', '', normalize_quantities(subject))
        noun = re.sub(r'(?:要领|需领|要用|需要)\d+(?:\.\d+)?[^，,]*$', '', noun)
        noun = re.sub(r'(?:的)?(?:库存|存量|还剩多少|有多少|多少|呢|吗|[？?。])+$', '', noun)
        if (re.fullmatch(r'[\u4e00-\u9fff]{2,32}', noun) and not combine_two
                and not re.search(r'仓|单位|数量|需求|在途|请购|这个|同样|它的|足够|够不够|缺口|缺多少|还差|合计|还有|总共|刚才|不对|为什么', noun)):
            return {'error': '未找到指定物料，请核对物料编码、名称或规格。'}
    if state.get('error'):
        return state
    if not state.get('materials'):
        if followup or re.search(r'够不够|缺多少|差多少|能领', compact):
            return {'error': '请明确物料编码、仓库和需求数量；当前没有可延续的库存查询对象。'}
        return None
    if len(state['materials']) == 1:
        material = state['materials'][0]
        unit = material.unit.name if material.unit else ''
        # 仓库数不是物料的需求数量。合计始终先显示各仓，不能继承领用量。
        if combine_two:
            state.pop('quantity', None)
            state.pop('demand', None)
        # 保留料号和数量之间的空格。把它们拼接会丢掉第一笔需求，或误把负数当作范围。
        quantity, quantity_error = _quantity(normalize_quantities(text.replace('两个仓', '仓')), unit)
        if quantity is None and not (materials or warehouse) and re.match(r'^(?:数量|需求量|改为|改成|换成)', compact):
            state.pop('quantity', None)
        if quantity_error:
            state.pop('quantity', None)
            state['error'] = quantity_error
        if quantity is not None:
            state['quantity'] = quantity
    changed_quantity = bool(followup and state.get('quantity') is not None
                            and re.match(r'^(?:改为|改成|换成)-?\d', normalize_quantities(compact)))
    state['demand'] = demand_query or changed_quantity or requested or state.get('demand', False) or bool(re.search(r'够不够|够用|缺多少|差多少|还差|能领|数量.*(?:改|换)', compact))
    dates = re.findall(r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)', compact)
    if dates:
        state['required_dates'] = dates
    if re.search('在途|采购净缺口|未转订单的请购', compact):
        state['supply_terms'] = not re.search(r'(?:不|别|无需)(?:要)?(?:扣|减|计|算|考虑|含)', compact)
    state['unit_question'] = '单位' in compact
    return state
