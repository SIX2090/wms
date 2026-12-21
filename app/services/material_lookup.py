# -*- coding: utf-8 -*-
"""物料判重归一化、选择过滤与按名称+规格+品牌唯一查找（零 app / 零 routes 依赖）。"""
from __future__ import annotations

from sqlalchemy import func

from db import db
from models import Material


def _material_dedupe_key(value):
    """物料判重键的归一化：去首尾与内部空白 + 转小写。

    2026-09-25 业务口径：名称+规格+品牌在去空格后与不分大小写后都不得
    与其他物料同时重复；不做 NFKC 以兼容存量全角规格字符。
    """
    text = str(value or '').strip()
    for ch in (' ', '\t', '\u3000'):
        text = text.replace(ch, '')
    return text.lower()


def _material_dedupe_expr(column):
    """与 _material_dedupe_key 等价的 SQL 表达式（WHERE 侧比较存量行）。"""
    expr = func.trim(func.coalesce(column, ''))
    expr = func.replace(expr, ' ', '')
    expr = func.replace(expr, '\t', '')
    expr = func.replace(expr, '\u3000', '')
    return func.lower(expr)


def material_selectable_filter(include_inactive=False):
    """物料「可被选择」的过滤条件：默认排除已停用物料。

    NULL / 空串按启用处理以兼容历史存量行。
    """
    if include_inactive:
        return None
    return db.or_(
        Material.status == 'active',
        Material.status.is_(None),
        Material.status == '',
    )


def find_material_by_name_spec_brand(name, spec=None, brand=None, exclude_id=None,
                                     active_only=False):
    """物料判重的唯一实现：名称 + 规格 + 品牌，去空格 + 不分大小写三者同时相同。"""
    query = Material.query.filter(
        _material_dedupe_expr(Material.name) == _material_dedupe_key(name),
        _material_dedupe_expr(Material.spec) == _material_dedupe_key(spec),
        _material_dedupe_expr(Material.brand) == _material_dedupe_key(brand),
    )
    if exclude_id:
        query = query.filter(Material.id != exclude_id)
    if active_only:
        _sf = material_selectable_filter(False)
        if _sf is not None:
            query = query.filter(_sf)
    return query.order_by(Material.id.asc()).first()


__all__ = [
    '_material_dedupe_key',
    '_material_dedupe_expr',
    'material_selectable_filter',
    'find_material_by_name_spec_brand',
]
