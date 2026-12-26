"""AI-C10 业务草稿仓库与调拨文本匹配，保留启用状态边界"""
import re
from models import Warehouse
from services.warehouse_identity import WarehouseIdentityError


def _ai_match_warehouse(text):
    """把文本里提到的仓库名/编码匹配为 active 仓库；匹配不到返回 None。"""
    text = (text or '').strip()
    if not text:
        return None
    warehouses = Warehouse.query.all()
    upper = text.upper()
    exact = [wh for wh in warehouses if text == (wh.name or '') or
             (wh.code and upper == wh.code.upper())]
    if len(exact) > 1:
        raise WarehouseIdentityError('仓库名称与编码存在跨仓重名或歧义，请明确仓库后重试')
    if exact:
        return exact[0] if (exact[0].status or 'active') == 'active' else None
    matches = []
    for wh in warehouses:
        if (wh.status or 'active') != 'active':
            continue
        lengths = [len(alias) for alias in (wh.name, wh.code)
                   if alias and alias.upper() in upper]
        if lengths:
            matches.append((max(lengths), wh))
    if not matches:
        return None
    longest = max(length for length, _ in matches)
    specific = [wh for length, wh in matches if length == longest]
    if len(specific) > 1:
        raise WarehouseIdentityError('仓库名称与编码存在歧义，请明确一个仓库后重试')
    return specific[0]


def _ai_extract_transfer_locations(message):
    """从自然语言中提取调拨的源仓库和目标仓库。
    支持的表达式：
        从A仓库转到B仓库 / 从A到B / A调拨到B / 把A仓库的...转到B仓库
    """
    text = (message or '').strip()
    # 统一分隔符，便于正则匹配
    text_norm = re.sub(r'[，,；;、\n]+', ' ', text)
    patterns = [
        # 从X[仓库](转到|调到|到|->)Y[仓库]
        r'从\s*([\u4e00-\u9fffA-Za-z0-9]{1,20})\s*仓库?\s*(?:转到|调拨到|调到|移到|到|->|→)\s*([\u4e00-\u9fffA-Za-z0-9]{1,20})\s*仓库?',
        # X[仓库](转到|调拨到|调到)Y[仓库]
        r'([\u4e00-\u9fffA-Za-z0-9]{1,20})\s*仓库?\s*(?:转到|调拨到|调到|移到|->|→)\s*([\u4e00-\u9fffA-Za-z0-9]{1,20})\s*仓库?',
    ]
    for pattern in patterns:
        m = re.search(pattern, text_norm)
        if m:
            from_loc = m.group(1).strip()
            to_loc = m.group(2).strip()
            # 排除误匹配的关键词
            skip_words = {'生成', '创建', '新增', '调拨', '转移', '物料', '数量'}
            if from_loc in skip_words or to_loc in skip_words:
                continue
            if from_loc and to_loc and from_loc != to_loc:
                return from_loc, to_loc
    return None, None


def _ai_default_warehouse():
    """默认仓：优先 is_default，其次"系统中只有一个 active 仓"时兜底。"""
    active = Warehouse.query.filter_by(status='active').all()
    for wh in active:
        if wh.is_default:
            return wh
    return active[0] if len(active) == 1 else None


def _ai_resolve_draft_warehouse(message='', explicit=None):
    """AI 建单统一仓库解析（AGENTS §二 / 审计 P1）。

    顺序：显式文本 > 指令中出现的仓库名/编码 > 默认仓 > 单仓兜底。
    解析不到返回 None，由调用方拒绝建单（不再生成"无仓库"的不可完成草稿）。
    """
    return _ai_match_warehouse(explicit) or _ai_match_warehouse(message) or _ai_default_warehouse()


def _ai_warehouse_error():
    return '无法确定仓库：请在系统设置里配置默认仓库，或在指令中写明仓库（如：项目仓）。'
