"""AI-R07 物料治理的编码、名称和有效别名查询。"""
import logging

from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from db import db
from models import Material
from models.ai import AIMaterialAlias


# AI_TASK: AI-R07
# 物料治理 ORM adapter：把 Material/AIMaterialAlias ORM 对象转成 MaterialInfo
# 纯数据结构，注入到 match_material_governance 供纯逻辑层调用。
def _ai_material_to_info(material):
    """Material ORM 对象转 MaterialInfo（含别名键列表）。"""
    from ai.documents.material_governance import MaterialInfo as _MG_MaterialInfo
    if material is None:
        return None
    aliases = tuple(
        a.alias_key for a in (material.ai_aliases or []) if not a.disabled
    )
    unit_code = material.unit.code if material.unit else ''
    return _MG_MaterialInfo(
        material_id=int(material.id),
        code=str(material.code or ''),
        name=str(material.name or ''),
        spec=str(material.spec or ''),
        unit_code=str(unit_code or ''),
        aliases=aliases,
    )


def _ai_mg_query_materials_by_codes(codes):
    """物料治理注入回调：按编码列表查物料。"""
    if not codes:
        return []
    try:
        # 归一化后去重，大小写不敏感查询
        unique_codes = list({c.strip() for c in codes if c and c.strip()})
        if not unique_codes:
            return []
        # 用 OR 条件查多个编码
        or_filters = [db.func.lower(Material.code) == c.lower() for c in unique_codes]
        materials = Material.query.options(joinedload(Material.unit)).filter(or_(*or_filters)).limit(20).all()
        return [m for m in (_ai_material_to_info(mat) for mat in materials) if m]
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'按编码查询物料异常: {exc}')
        return []


def _ai_mg_query_materials_by_name(name, limit=3):
    """物料治理注入回调：按名称模糊查物料（limit 上限 3）。"""
    if not name:
        return []
    try:
        like = f'%{name}%'
        materials = Material.query.options(joinedload(Material.unit)).filter(
            or_(Material.name.ilike(like), Material.spec.ilike(like))
        ).limit(min(int(limit), 20)).all()
        return [m for m in (_ai_material_to_info(mat) for mat in materials) if m]
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'按名称查询物料异常: {exc}')
        return []


def _ai_mg_query_aliases(alias_keys):
    """物料治理注入回调：按别名键列表查物料（一物多码）。"""
    if not alias_keys:
        return []
    try:
        unique_keys = list({k.strip() for k in alias_keys if k and k.strip()})
        if not unique_keys:
            return []
        # 通过别名关联物料，过滤已禁用别名
        rows = AIMaterialAlias.query.options(
            joinedload(AIMaterialAlias.material).joinedload(Material.unit),
        ).filter(
            AIMaterialAlias.alias_key.in_(unique_keys),
            AIMaterialAlias.disabled == False,  # noqa: E712
        ).limit(20).all()
        seen_ids = set()
        result = []
        for r in rows:
            if r.material and r.material.id not in seen_ids:
                seen_ids.add(r.material.id)
                info = _ai_material_to_info(r.material)
                if info:
                    result.append(info)
        return result
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'按别名查询物料异常: {exc}')
        return []
