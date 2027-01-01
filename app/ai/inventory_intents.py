"""WMS-AI-THINK-001-ROUTING 区分库存余额、流水区间、账实差异和深度分析。"""


def _ai_is_stage4_deep_analysis_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '可用天数', '预计可用', '还能用几天', '库存覆盖', '库存覆盖天数',
        '滞销', '呆滞', '慢动销', '长期未出库',
        '缺料', '缺货', '短缺', '补货缺口',
        '供应商履约', '供应商交付', '供应商到货', '采购履约',
        '盘点差异', '盘盈盘亏', '差异分析',
        '深度分析', '分析深度',
        'stage4', 'deep analysis', 'supply_days', 'days_of_supply', 'slow_moving',
        'shortage', 'supplier_performance', 'stocktake_variance',
    ))


def _ai_is_inventory_discrepancy_question(message):
    compact = (message or '').replace(' ', '')
    return any(word in compact for word in (
        '账物不一致', '帐物不一致', '账实不符', '帐实不符', '账实不一致', '帐实不一致',
        '系统库存和实物不一致', '系统数和实物不一致', '库存和实物不一致', '库存与实物不一致',
        '盘点差异', '盘盈盘亏', '库存不准怎么办', '库存不对怎么办',
    ))


def _ai_is_stock_query_question(message):
    """判断是否是查库存问题（如"查一下6×10的铜排的库存"）。"""
    text = (message or '').strip().lower()
    if not text:
        return False
    # 查库存关键词（FIX-2026-10-10：扩充口语化问法）
    stock_keywords = [
        '库存', '存量', '还剩多少', '还有多少', '有多少', '数量',
        '多少件', '多少个', '多少支', '多少条', '多少卷', '多少米',
        '多少盒', '多少箱', '多少包', '多少吨', '多少公斤',
        '存货', '还多吗', '够不够', '还够吗', '剩下',
    ]
    has_stock_keyword = any(kw in text for kw in stock_keywords)
    # "有铜排吗"/"有没有铜排"：物料名 + 吗/有没有，也视为查库存
    if not has_stock_keyword and ('吗' in text or '有没有' in text):
        has_stock_keyword = text.startswith(('有', '还有')) or '有没有' in text
    # 排除盘点/调整/差异类问题（这些走其他工具）
    # FIX-2026-10-10-F2：排除流水类问题（进了多少/出库多少等，走流水查询工具）
    exclude_keywords = ['盘点', '调整', '差异', '不一致', '对不上', '账物',
                        '流水', '入库', '出库', '进了', '入了', '出了', '领了', '用了']
    has_exclude = any(kw in text for kw in exclude_keywords)
    return has_stock_keyword and not has_exclude


def _ai_is_flow_query_question(message):
    """判断是否是出入库流水查询问题（如"上周进了多少铜排""这月指示灯用了多少"）。"""
    text = (message or '').strip().lower()
    if not text:
        return False
    flow_action = ['流水', '入库', '出库', '进了', '入了', '出了', '领了', '用了', '发了', '退了', '收到']
    question_mark = ['多少', '几笔', '明细', '记录', '流水']
    has_action = any(kw in text for kw in flow_action)
    has_question = any(kw in text for kw in question_mark)
    # "最近的出入库记录"/"铜排流水" 这类无"多少"也算
    return has_action and has_question or '流水' in text


def _ai_parse_flow_time_range(message, *, strict=False):
    """本机业务时间，与单据 date.today 和流水 datetime.now 同源。返回左闭右开区间。"""
    # AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
    import re
    from datetime import datetime, timedelta
    from ai.read_scope import _COMPLETED, _DAY_SEPARATOR, _DOCUMENT_DATE, _QUERY_PERIOD
    from ai.quantity_reasoning import _spoken_number

    now = datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    one_day = timedelta(days=1)
    if strict and '流水' in message and (_DOCUMENT_DATE.search(message) or _COMPLETED.search(message)):
        raise ValueError('这里的流水按流水创建时间统计。请到库存台账核对业务发生日期，流水创建时间不能替代完成时间。')
    periods = set(_QUERY_PERIOD.findall(message))
    if len(periods) > 1:
        raise ValueError('检测到多个时间段，请按日期分别查询。')
    text = periods.pop() if periods else '最近7天'
    if strict and re.match(r'\s*(?:至(?!少)|到\s*\d|[~～—－]|-\s*\d{4}[-/.])', message.partition(text)[2]):
        raise ValueError('日期区间不完整，请明确起止日期。')
    aliases = {'今日': '今天', '昨日': '昨天', '明日': '明天', '这周': '本周',
               '这个月': '本月', '这月': '本月', '上个月': '上月'}
    label = aliases.get(text, text)
    if label in ('本周', '上周'):
        monday = today - timedelta(days=today.weekday())
        return (monday, now, label) if label == '本周' else (monday - timedelta(days=7), monday, label)
    if label in ('本月', '上月'):
        first = today.replace(day=1)
        return (first, now, label) if label == '本月' else ((first - one_day).replace(day=1), first, label)
    if label in ('今年', '去年'):
        first = today.replace(month=1, day=1)
        return (first, now, label) if label == '今年' else (first.replace(year=first.year - 1), first, label)
    if label.startswith(('最近', '近')):
        token = label.removeprefix('最').removeprefix('近').removesuffix('天').strip()
        value = _spoken_number(token) if len(token) <= 12 and not re.search(r'[-.]', token) else ''
        # 原底层 API 会把天数夹在 1～366；用户查询入口严格校验，不静默改期。
        if not value.isdecimal() or (strict and not 1 <= int(value) <= 366):
            raise ValueError('请指定 1 到 366 之间的整数天数。')
        days = max(1, min(int(value), 366))
        return today - timedelta(days=days - 1), now, f'最近{days}天'

    offsets = {'前天': -2, '昨天': -1, '今天': 0, '明天': 1, '后天': 2}

    def day(word, reference):
        word = aliases.get(word, word)
        if word in offsets:
            return today + timedelta(days=offsets[word])
        if len(set(re.findall(r'[-/.]', word))) > 1:
            raise ValueError('日期分隔符不一致')
        parts = [int(n) for n in re.findall(r'\d+', word)]
        if len(parts) == 1:
            return reference.replace(day=parts[0])
        if len(parts) == 2:
            return datetime(reference.year, *parts)
        return datetime(*parts)

    dates = re.split(_DAY_SEPARATOR, label, maxsplit=1)
    try:
        start = day(dates[0], today)
        last = day(dates[1], start) if len(dates) == 2 else start
        end = now if label == '今天' else last + one_day
    except (ValueError, OverflowError):
        raise ValueError('日期无效，请核对年、月、日。') from None
    if last < start:
        raise ValueError('开始日期晚于结束日期，请核对日期区间。')
    if label not in offsets:
        label = start.date().isoformat()
        if len(dates) == 2:
            label += '至' + last.date().isoformat()
    return start, end, label
