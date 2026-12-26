"""WMS-AI-THINK-001 模型请求参数及实时业务上下文，不调用模型。"""
from db import db
from models import Material, MaterialCategory
from services.stock_primitives import get_active_warehouses


def _ai_override_value(overrides, key):
    if isinstance(overrides, dict) and key in overrides:
        return str(overrides.get(key) or '').strip()
    return None


def _ai_business_context_text():
    """BUG-2026-10-07-007：动态拼接基础资料上下文，让 AI 熟悉仓库/分类/编码规则。
    数据实时查询，不缓存，保证基础资料变更后 AI 立即感知。
    """
    try:
        # 仓库列表
        warehouses = get_active_warehouses()
        wh_lines = []
        for wh in warehouses:
            default_mark = '（默认）' if getattr(wh, 'is_default', False) else ''
            wh_lines.append(f'{wh.name}({wh.code}){default_mark}')
        wh_text = '、'.join(wh_lines) if wh_lines else '无'

        # 物料分类 + 编码前缀规则
        categories = MaterialCategory.query.order_by(MaterialCategory.code.asc()).all()
        cat_lines = []
        counts = dict(db.session.query(Material.category_id, db.func.count(Material.id))
                      .group_by(Material.category_id).all())
        for cat in categories:
            cnt = counts.get(cat.id, 0)
            if cnt > 0:
                cat_lines.append(f'{cat.code}={cat.name}({cnt}个)')
        cat_text = '；'.join(cat_lines) if cat_lines else '无'

        # 物料总数
        total_materials = Material.query.count()

        return (
            f'\n\n# 基础资料（实时）\n'
            f'仓库：{wh_text}\n'
            f'物料分类（编码前缀=分类名）：{cat_text}\n'
            f'物料总数：{total_materials} 个\n'
            f'编码规则：物料编码前 3 位对应分类编码（如 202xxx=接线端子/线耳，212xxx/LPYxxx=铜排）。'
            f'LPY 开头的编码是铜排专用。'
        )
    except Exception:
        # 数据库异常时不阻塞 AI 调用
        return ''


def _ai_chat_effort(message):
    """只为复杂业务分析增加推理预算，普通查询保持低延迟。"""
    text = (message or '').lower()
    return 'high' if any(term in text for term in ('bom', 'mrp', '分析', '异常', '缺料', '物料需求')) else 'low'
