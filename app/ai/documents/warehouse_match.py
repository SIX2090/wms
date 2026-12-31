"""AI-C10 业务草稿仓库与调拨文本匹配，保留启用状态边界"""
# AI_FIX_TASK: AI-C10-FIX-TRANSFER-20261230-001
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
    """保留完整仓名，支持“从甲仓转到乙仓”、编码及调出/调入双栏。"""
    text = (message or '').strip()
    # 双栏按完整单元格读取，括号、空格等也可能是主档名称的一部分。
    sources = re.findall(r'调出仓(?:库)?[ \t]*[:：]([^\t\r\n]*)', text)
    targets = re.findall(r'调入仓(?:库)?[ \t]*[:：]([^\t\r\n]*)', text)
    if sources or targets:
        if len(sources) == len(targets) == 1:
            return sources[0].strip(), targets[0].strip()
        return None, None

    # 仓、仓库可能就是名称的一部分，不能在拆句时去掉。
    field = r'[\w.-]{1,80}'
    direction = r'(?:调拨到|转到|调到|移到|->|→|到)'
    pattern = r'(' + field + r'?)\s*' + direction + r'\s*(' + field + r')(?=$|[\s，,；;、。])'
    pairs = re.findall(r'(?:从\s*|(?<![\w.-]))' + pattern, text)
    if len(pairs) != 1:
        return None, None
    return pairs[0]


def _ai_match_transfer_warehouse(text, warehouses):
    """调拨两端均须唯一命中，禁用单仓默认值和包含关系匹配。"""
    matches = [w for w in warehouses if w.name == text or (w.code or '').upper() == text.upper()]
    if not matches:
        # 只兼容 WH01仓 / WH01仓库 形式的完整编码。中文名称查不到不得截短后猜仓。
        code = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9_.-]*)\s*仓库?', text)
        if code:
            matches = [w for w in warehouses if (w.code or '').upper() == code[1].upper()]
    if len(matches) > 1:
        raise WarehouseIdentityError('仓库名称与编码存在歧义，请改用唯一仓库编码。')
    if not matches or matches[0].status != 'active':
        raise WarehouseIdentityError(f'未识别到已启用的仓库“{text}”，请核对完整名称或编码。')
    return matches[0]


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
