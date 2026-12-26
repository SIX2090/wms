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


# 「一物两码」的数据库级硬保证：在 material 上建**表达式唯一索引**，判重键与
# 应用层 find_material_by_name_spec_brand() 同源（去空格 + 不分大小写 + 品牌）。
# 必须与 _material_dedupe_expr() 生成的 SQL 逐字一致 —— 否则应用层认为重复的
# 两条在数据库层却不算重复，判据又分叉了（这个根因本期已修 5 处，别再造第 6 处）。
MATERIAL_DEDUPE_KEY_SQL = (
    "lower(replace(replace(replace(trim(coalesce({col},'')), ' ', ''), '\t', ''), '\u3000', ''))"
)

MATERIAL_DEDUPE_UNIQUE_INDEX_DDL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_material_dedupe_key ON material ("
    + MATERIAL_DEDUPE_KEY_SQL.format(col='name') + ", "
    + MATERIAL_DEDUPE_KEY_SQL.format(col='spec') + ", "
    + MATERIAL_DEDUPE_KEY_SQL.format(col='brand') + ")"
)

MATERIAL_DEDUPE_CONFLICT_SQL = (
    "SELECT {kn} AS k_name, {ks} AS k_spec, {kb} AS k_brand, "
    "COUNT(*) AS cnt, GROUP_CONCAT(code, ',') AS codes, "
    "GROUP_CONCAT(id, ',') AS ids "
    "FROM material WHERE {kn} <> '' "
    "GROUP BY {kn}, {ks}, {kb} HAVING COUNT(*) > 1 LIMIT {limit}"
).format(kn=MATERIAL_DEDUPE_KEY_SQL.format(col='name'),
         ks=MATERIAL_DEDUPE_KEY_SQL.format(col='spec'),
         kb=MATERIAL_DEDUPE_KEY_SQL.format(col='brand'),
         limit='{limit}')


def find_material_dedupe_conflicts(limit=50):
    """列出存量库里仍然「一物多码」的分组（只读）。

    唯一索引建不建得成就看这个：有冲突就建不上，必须先合并。
    """
    rows = db.session.execute(
        db.text(MATERIAL_DEDUPE_CONFLICT_SQL.format(limit=int(limit)))
    ).fetchall()
    out = []
    for r in rows:
        rec = r._mapping if hasattr(r, '_mapping') else r
        out.append({
            'name': rec['k_name'], 'spec': rec['k_spec'], 'brand': rec['k_brand'],
            'count': rec['cnt'],
            'codes': [c for c in (rec['codes'] or '').split(',') if c],
            'ids': [int(x) for x in (rec['ids'] or '').split(',') if x],
        })
    return out


__all__ = [
    'MATERIAL_DEDUPE_KEY_SQL',
    'MATERIAL_DEDUPE_UNIQUE_INDEX_DDL',
    'MATERIAL_DEDUPE_CONFLICT_SQL',
    'find_material_dedupe_conflicts',

    '_material_dedupe_key',
    '_material_dedupe_expr',
    'material_selectable_filter',
    'find_material_by_name_spec_brand',
]
