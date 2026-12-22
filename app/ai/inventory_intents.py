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


def _ai_parse_flow_time_range(message):
    """从消息解析时间范围，返回 (start_dt, end_dt, label)。默认最近 7 天。"""
    import re as _re
    from datetime import datetime as _dt, timedelta as _td
    now = _dt.now()
    # 今天
    if '今天' in message:
        return now.replace(hour=0, minute=0, second=0, microsecond=0), now, '今天'
    if '昨天' in message:
        start = (now - _td(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + _td(days=1), '昨天'
    if '本周' in message or '这周' in message:
        start = (now - _td(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        return start, now, '本周'
    if '上周' in message:
        start = (now - _td(days=now.weekday() + 7)).replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + _td(days=7), '上周'
    if '本月' in message or '这个月' in message or '这月' in message:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return start, now, '本月'
    if '上月' in message or '上个月' in message:
        start = (now.replace(day=1) - _td(days=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return start, now.replace(day=1, hour=0, minute=0, second=0, microsecond=0), '上月'
    # 最近 N 天
    m = _re.search(r'最近(\d+)', message)
    if m:
        days = max(1, min(int(m.group(1)[:5]), 366))
        return (now - _td(days=days-1)).replace(hour=0, minute=0, second=0, microsecond=0), now, f'最近{days}天'
    return (now - _td(days=6)).replace(hour=0, minute=0, second=0, microsecond=0), now, '最近7天'
