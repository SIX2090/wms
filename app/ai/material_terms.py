"""库存问句的关键词、物料候选和规格边界匹配。"""
import re


def _ai_guess_keyword(message):
    text = (message or '').strip()
    for word in ('库存', '物料', '查询', '查一下', '查', '现在', '还有多少', '多少', '低库存', '负库存', '异常'):
        text = text.replace(word, ' ')
    tokens = re.findall(r'[\w\-\u4e00-\u9fff]+', text)
    stop_words = {'帮我', '一下', '今天', '本月', '哪些', '有没有', '还有', '当前'}
    tokens = [token for token in tokens if token not in stop_words]
    return tokens[0] if tokens else ''


def _ai_extract_material_candidates(message):
    text = (message or '').strip()
    candidates = []
    seen = set()

    # 0. FIX-2026-10-10：先剥掉查询/量词类词汇，防止"库存""多少"等进入
    # 候选词后污染逐词回退查询（"6*10"单独触发纯规格搜索 → 绝缘子顶上）
    text = re.sub(
        r'(库存|存量|存货|还剩多少|还有多少|有多少|多少件|多少个|多少支|多少条|多少卷|'
        r'多少米|多少盒|多少箱|多少包|多少吨|多少公斤|还多吗|够不够|还够吗|够用|剩下|'
        r'查一下|查询|查查|帮我|请问|吗|呢|吧|用|能|可以|有没有|有)',
        '', text)

    # 1. 提取英文/数字/规格符号 token（如 6×10、ABC-123）
    for token in re.findall(r'[A-Za-z0-9][A-Za-z0-9_\-./*×x*]{1,}', text):
        # 尝试将 × 替换为 * 以匹配数据库中的 spec
        if '×' in token:
            alt_token = token.replace('×', '*')
            if alt_token not in seen:
                seen.add(alt_token)
                candidates.append(alt_token)
        normalized = token.strip('.,;:!?，。；：！？、')
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        candidates.append(normalized)

    # 2. 提取中文物料名称 token（如 铜排、螺丝、钢板）
    # 中文连续 2-4 个字作为一个候选词
    for token in re.findall(r'[\u4e00-\u9fff]{2,4}', text):
        if token not in seen:
            seen.add(token)
            candidates.append(token)

    return candidates


def _ai_spec_matches(material_spec, query_spec):
    """规格边界安全匹配（Python 端）：'6*10' 不匹配 'SM76*10'/'16*100'/'6*10内卡'。
    规则：把双方 ×/x/X 归一化为 * 后，query 在 material_spec 中出现处，
    前一个字符不能是字母数字（防 'SM76*10'），后一个字符不能是数字
    （防 '16*100'）也不能是中文（FIX-2026-10-10-F3，防 '6*10内卡2-3mm'
    密封条顶替铜排；mm2 等 ASCII 单位后缀仍放行）。
    完全相等恒为 True。
    """
    import re as _re
    q = (query_spec or '').replace('×', '*').replace('x', '*').replace('X', '*').strip()
    s = (material_spec or '').replace('×', '*').replace('x', '*').replace('X', '*').strip()
    if not q or not s:
        return False
    if q == s:
        return True
    for m in _re.finditer(_re.escape(q), s):
        start, end = m.start(), m.end()
        prev_ok = start == 0 or not (s[start-1].isalnum())
        if end >= len(s):
            next_ok = True
        else:
            nxt = s[end]
            # FIX-2026-10-10-F3：后字符为中文则不放行
            next_ok = (not nxt.isdigit()) and not ('\u4e00' <= nxt <= '\u9fff')
        if prev_ok and next_ok:
            return True
    return False
