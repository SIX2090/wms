"""只读问答中的数量和题面算术。AI_FIX_TASK: AI-C01-FIX-QUANTITY-20270101"""
import re
from decimal import Decimal

from ai.read_scope import _number


_DIGITS = '零〇一二两三四五六七八九'
_TRANSLATE = str.maketrans(_DIGITS + '点', '001223456789.')
_NUMERALS = _DIGITS + '十百千万'
_SPOKEN = rf'(?:半|[{_NUMERALS}0-9]{{1,20}}?(?:[点.][{_DIGITS}0-9]{{1,6}})?)'
# 量词限定的数词，保留编码、日期和乘号两侧的规格。先试「千克」再试「克」。
_QUANTITY = re.compile(
    rf'(?<![A-Za-z0-9_.×*乘\-{_NUMERALS}点第])(?<![{_NUMERALS}0-9][到至或])({_SPOKEN})'
    r'(?=\s*(?:公斤|千克|kg|KG|个(?!月|小时|季度|星期|工作日|礼拜)|件(?!套)|套|米|根|条|箱|包|克|吨|台|只|把|支|片|张|卷|块|%|％))'
)
_BARE_CHANGE = re.compile(rf'(数量\s*(?:改成|改为|换成|为|是|[:：])?\s*)({_SPOKEN})(?=(?:呢|吗)?[？?。]?$)')


def _integer(text):
    """按万、千、百、十、个累加。跳位要有零，如“一百二”不猜 102 或 120。"""
    if text.isdigit():
        return int(text)
    if '万' in text:
        high, low = text.split('万', 1)
        if not high or '万' in low or low == '0':
            return None
        upper = _integer(high)
        lower = _integer(low.removeprefix('0')) if low else 0
        if not upper or lower is None or lower >= 10000 or (low and lower < 1000 and not low.startswith('0')):
            return None
        return upper * 10000 + lower

    total = 0
    last = None
    skipped = False
    for term in re.findall(r'[1-9]?[千百十]|[0-9]', text):
        if term == '0':
            if not last or skipped:
                return None
            skipped = True
            continue
        scale = {'千': 1000, '百': 100, '十': 10}.get(term[-1], 1)
        if not term[0].isdigit() and (term != '十' or last):
            return None
        if last and (scale >= last or (scale * 10 < last) != skipped):
            return None
        total += (int(term[0]) if term[0].isdigit() else 1) * scale
        last = scale
        skipped = False
    return None if skipped else total


def _spoken_number(token):
    if token == '半':
        return '0.5'
    integer, point, fraction = token.translate(_TRANSLATE).partition('.')
    if len(integer) > 1 and integer.isdigit() and not token.isascii():
        return token  # 二三套可能是两套或三套
    value = _integer(integer)
    return token if value is None else str(value) + point + fraction


def normalize_quantities(text):
    """只处理查询副本，不修改传给模型、草稿或会话历史的原文。"""
    def replace(match):
        token = match[1]
        if token.isascii() or (token == '零' and text[match.end():].startswith('件')):
            return token
        return _spoken_number(token)

    value = _QUANTITY.sub(replace, text)
    value = re.sub(r'(?<![a-zA-Z0-9_.])(\d+)(箱|公斤|千克|米)半(?![\d半])', r'\1.5\2', value)
    return _BARE_CHANGE.sub(lambda m: m[1] + _spoken_number(m[2]), value)


_ASK = '请核对数量和单位，逐项说明各批次、增减条件或包装换算关系。条件不完整或相互矛盾，暂不计算。'
_QTY = r'\d{1,9}(?:\.\d{1,4})?'
_LENGTH_TERM = re.compile(
    rf'每件(?:产品)?(?:需要|要|需|用)?(?P<per>{_QTY})米(?:材料)?'
    r'|(?:先|再|又|另)?(?:做|生产)(?P<count>\d{1,9})件'
    r'|(?:另加|另留|再加|增加|加)?(?P<loss>\d{1,3}(?:\.\d{1,2})?)%损耗'
    rf'|(?:再加|另加|另留|另备|再备|另外准备|备用)(?P<reserve>{_QTY})米(?:备用)?'
    rf'|(?:已有|现有|手头有|(?:目前)?库存还?有)(?P<available>{_QTY})米'
)


def _length_reply(text):
    match = re.fullmatch(
        r'(.+?)(?:请?计算|算一下)?(?:一共|总共)?(共需|需要采购|需要|还要买|还需买|还需采购|还要采购|要买|需|要)?多少米?', text)
    if not match:
        return _ASK
    terms = match[1]
    count = reserve = 0
    per = loss = available = None
    while terms:
        term = _LENGTH_TERM.match(terms)
        if not term:
            return _ASK
        value = Decimal(term[term.lastgroup])
        if term.lastgroup == 'per' and per is None:
            per = value
        elif term.lastgroup == 'count':
            count += value
        elif term.lastgroup == 'reserve':
            reserve += value
        elif term.lastgroup == 'loss' and loss is None:
            loss = value
        elif term.lastgroup == 'available' and available is None:
            available = value
        else:
            return _ASK
        terms = terms[term.end():]
    if not per or not count or (re.search('买|采购', match[2] or '') and available is None):
        return _ASK
    base = per * count
    waste = base * (loss or Decimal(0)) / 100
    total = base + waste + reserve
    parts = [f'按你提供的数量，每件{_number(per)}米 × {_number(count)}件，基础需求{_number(base)}米']
    if loss is not None:
        parts.append(f'另加{_number(loss)}%损耗{_number(waste)}米')
    if reserve:
        parts.append(f'另加{_number(reserve)}米备用')
    parts.append(f'共需 {_number(total)}米')
    if available is not None:
        parts.extend([f'已有{_number(available)}米', f'还需采购 {_number(max(0, total - available))}米'])
    return '，'.join(parts) + '。这里只计算，不查询库存或创建单据。'


def _package_reply(text):
    match = re.fullmatch(
        r'(?:共计|共有|共|有)?(\d{1,9})(个|件|套)(?:零件)?每箱(?:装)?(\d{1,9})\2'
        r'((?:已发|发了).+?)(?:算算|计算|算一下)?还?剩下?多少\2?', text)
    if not match or not int(match[3]):
        return _ASK
    total, unit, size, shipments = int(match[1]), match[2], int(match[3]), match[4]
    boxes = loose = 0
    while shipments:
        term = re.match(rf'(?:已发|另发|又发|再发|发了|和|及)(\d{{1,9}})(箱|{unit}(?:散件)?)', shipments)
        if not term:
            return _ASK
        if term[2] == '箱':
            boxes += int(term[1])
        else:
            loose += int(term[1])
        shipments = shipments[term.end():]
    remaining = total - boxes * size - loose
    if remaining < 0:
        return _ASK
    return (f'按你提供的数量计算，{total}{unit}减去{boxes}箱 × 每箱{size}{unit}和散件{loose}{unit}，'
            f'还剩 {remaining}{unit}。没有查询或修改业务单据。')


def arithmetic_reply(message):
    """只接受能完整核对全部条件的题面算术，不执行表达式，也不推断系统数据。"""
    if not re.search('多少|怎么算|怎么处理|如何|计算', message) or re.search('生成|创建|开单|办理|查询订单|PO[0-9]', message, re.I):
        return None
    text = normalize_quantities(message).replace('％', '%')
    text = re.sub(rf'百分之({_SPOKEN})(?=损耗)', lambda m: _spoken_number(m[1]) + '%', text)
    # 分隔符隔开的两个数字不能合成一个数。
    text = re.sub(r'(?<=\d)[，、,；;\s]+(?=\d)', '|', text)
    text = re.sub(r'[，、,；;\s]', '', text).strip('？?。')
    text = re.sub(r'^(?:只算题|请问|(?:请)?(?:帮我?)?(?:计算|算一下|算算))[:：]?', '', text)
    if '每件' in text and '米' in text:
        return _length_reply(text)
    if '每箱' in text and re.match(r'^(?:共|有)?[\d.]+箱', text):
        pack = re.fullmatch(rf'(?:共|有)?({_QTY})箱每箱(?:装)?(\d{{1,9}})(件|个|套)(?:另加(\d{{1,9}})\3)?(?:一共|合计|总共|共)?多少\3?', text)
        if not pack or not int(pack[2]):
            return _ASK
        qty = Decimal(pack[1]) * int(pack[2]) + int(pack[4] or 0)
        if qty != qty.to_integral_value():
            return _ASK
        return f'按题面箱规，{pack[1]}箱 × 每箱{pack[2]}{pack[3]}，另加{pack[4] or 0}{pack[3]}，合计 {_number(qty)}{pack[3]}。'
    if '每箱' in text and '发' in text and '剩' in text:
        return _package_reply(text)
    if '账面' in text and '实盘' in text:
        count = re.fullmatch(rf'账面({_QTY})(套|个|件|米)实盘({_QTY})\2'
                             r'(?:(?:(?:这个|该)?差异)?(?:应该|应|要)?(?:怎么|如何)处理|差异是?多少)', text)
        if not count:
            return _ASK
        difference = Decimal(count[3]) - Decimal(count[1])
        return (f'按你提供的数量，实盘减账面差异 {_number(difference)}{count[2]}。先核对物料、仓库和实盘数，'
                '再录入盘点单。保存盘点草稿不改库存，电脑端完成盘点时差异自动过账。'
                '历史单据请核对关联调整单状态，AI 不直接修改库存。')
    if re.search(r'分(?:两|2)批(?:到货|收到)', text) and re.search('净收|还欠|还差', text):
        receipt = re.fullmatch(
            rf'(?:只按题面算)?(?:采购|订购)({_QTY})(套|个|件|米)分(?:两|2)批(?:到货|收到)'
            rf'({_QTY})\2(?:和|与|及)({_QTY})\2退回({_QTY})\2净收到?多少(?:还差|还欠)多少', text)
        if not receipt:
            return _ASK
        ordered, first, second, returned = (Decimal(receipt[i]) for i in (1, 3, 4, 5))
        if returned > first + second:
            return _ASK
        net = first + second - returned
        missing = max(ordered - net, Decimal(0))
        return (f'按题面计算，净收到 {_number(first)} + {_number(second)} − {_number(returned)}'
                f' = {_number(net)}{receipt[2]}，还差 {_number(missing)}{receipt[2]}。没有修改单据。')
    if '订' in text and '已到' in text and re.search('净收|还欠', text):
        receipt = re.fullmatch(
            rf'(?:[A-Za-z][A-Za-z0-9_.-]*)?订购?({_QTY})(套|个|件|米)已到({_QTY})\2其中({_QTY})\2退(?:回)?(?:供应商)?'
            r'(?:净收到?(?:多少)?(?:与|和)?还欠(?:各|分别)?多少|净收到?多少|还欠多少)', text)
        if not receipt or Decimal(receipt[4]) > Decimal(receipt[3]):
            return _ASK
        net = Decimal(receipt[3]) - Decimal(receipt[4])
        remaining = max(Decimal(receipt[1]) - net, Decimal(0))
        return (f'按你提供的数量计算，净收到 {_number(net)}{receipt[2]}，还欠 {_number(remaining)}{receipt[2]}。'
                '这里只计算，没有查询或修改业务单据。')
    return None
