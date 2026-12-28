"""WMS-AI-THINK-001-FIX-REPORTS 只读问答共用的仓库、物料规格及到货范围。"""
import re
from decimal import Decimal

from db import db
from models import Material
from services.stock_primitives import get_active_warehouses
from services.warehouse_identity import WarehouseIdentityError, resolve_warehouse_text


def _number(value):
    return format(Decimal(str(value or 0)).normalize(), 'f')


def _explicit_materials(text):
    tokens = re.findall(r'[A-Za-z0-9][A-Za-z0-9_.-]*', text or '')[:40]
    if not tokens:
        return []
    return Material.query.filter(db.func.lower(Material.code).in_([t.lower() for t in tokens])).all()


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


def _mark_live_read():
    from flask import g, has_request_context
    if has_request_context():
        g.ai_reply_source = 'realtime'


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


# AI_FIX_TASK: AI-C01-FIX-LATENCY-20261228-001
def _is_issue_quantity(message):
    """只认明确的领料数量问句，避免把发货通知、销售、询价或操作咨询当成生产实发。"""
    return (_QUERY_PERIOD.search(message) is not None
            and re.search(r'(?:发了|(?:生产)?领料出库了?)\s*多少(?!钱)', message) is not None
            and not re.search(r'供应商|送货|销售|客户|退货|订单|其他出库|发货|通知|计划|预计|草稿|未完成|'
                              r'领料人|领用人|怎么|如何|为什么|生成|创建|新增|操作|金额|单价|入库', message))


def _issue_materials(message, warehouse):
    text = message.strip(' ，,。？！?!')
    if warehouse:
        for alias in (warehouse.name, warehouse.code):
            if alias and alias in text:
                text = text.replace(alias, '', 1)
                break
    text = _QUERY_PERIOD.sub('', text)
    text = re.sub(r'^(?:请问|请|帮我|查一下|查询|查看|统计|全部仓库|所有仓库)+', '', text)
    subject = re.sub(r'(?:一共|总共|共)?(?:发了|(?:生产)?领料出库了?)\s*多少', '', text).strip(' ，,')
    if not subject:
        return None
    # 品名要精确匹配。即使所有同名规格都无领料，也不能改查名称中含该词的其他物料。
    code = re.sub(r'^(?:物料编码|编码|料号)\s*[:：]?\s*', '', subject)
    if not code:
        return []
    if code != subject or re.fullmatch(r'[A-Za-z0-9_.-]+', code):
        by_code = Material.query.filter(db.func.lower(Material.code) == code.lower()).limit(2).all()
        if by_code or code != subject:
            return by_code if len(by_code) == 1 else []
    exact = Material.query.filter(Material.name == subject).order_by(Material.code).all()
    if exact:
        return exact
    # 明确指定规格时比较完整规格，保留原有的乘号规范化。
    parts = re.fullmatch(r'(.+?)\s*(\d+(?:\.\d+)?(?:\*\d+(?:\.\d+)?)+)', _canonical_spec(subject))
    if not parts:
        return []
    return [m for m in Material.query.filter(db.func.lower(Material.name) == parts[1]).order_by(Material.code)
            if _canonical_spec(m.spec or '') == parts[2]]


def _movement_materials(message, warehouse):
    """只在明确提到物料时限定范围，不把未知编码当成全部物料。"""
    text = message
    if warehouse:
        for alias in (warehouse.code, warehouse.name):
            if alias:
                text = text.replace(alias, '')
    exact = _explicit_materials(text)
    # 明示编码必须逐个唯一命中，不得用同时出现的品名或问句里的词取代它。
    codes = re.findall(
        r'(?:物料编码|物料编号|物料代码|料号|(?<!仓库)(?<!供应商)(?<!客户)(?<!合同)(?<!项目)编码)'
        r'\s*(?:是|为|[:：=])?\s*([A-Za-z0-9][A-Za-z0-9_.-]*)', message)
    if any(sum(m.code.casefold() == code.casefold() for m in exact) != 1 for code in codes):
        return []
    # 已识别的编码也不能覆盖用户同时指定的其他编码、规格或品牌。
    remaining = text
    for mat in sorted(exact, key=lambda m: len(m.code), reverse=True):
        remaining = re.sub(r'(?<![a-z0-9_.-])' + re.escape(mat.code) + r'(?![a-z0-9_.-])',
                           '', remaining, flags=re.I)
    if codes:
        remaining = re.sub(r'库存(?:还)?(?:有|剩)?多少[？?。!！ ]*$', '', remaining)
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
