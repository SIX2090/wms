"""AI-R07-F02 未匹配的物料仅生成可编辑建议，建档仍由人工确认。"""
from datetime import date
import re

from models import Material, MaterialCategory, Unit


def _ai_suggest_material_code(offset=0):
    """Return a short operator-editable code for an OCR-unmatched material."""
    # AI_TASK: AI-R08-F02 — 未匹配物料人工确认建档时的可编辑 AI 编号建议
    # AI_TASK: AI-R07-F02 — 无分类时的通用流水号兜底
    prefix = f'AI{date.today():%y%m%d}'
    existing = Material.query.filter(Material.code.like(f'{prefix}%')).with_entities(Material.code).all()
    highest = 0
    for (code,) in existing:
        match = re.fullmatch(rf'{re.escape(prefix)}(\d+)', code or '')
        if match:
            highest = max(highest, int(match.group(1)))
    return f'{prefix}{highest + 1 + max(0, int(offset or 0)):03d}'


def _ai_load_category_infos():
    """Load material categories for AI-R07-F02 coding suggestions."""
    from ai.documents.material_category_coding import CategoryInfo
    rows = MaterialCategory.query.order_by(MaterialCategory.code.asc(), MaterialCategory.id.asc()).all()
    return [
        CategoryInfo(id=int(c.id), code=str(c.code or ''), name=str(c.name or ''))
        for c in rows
    ]


def _ai_prepare_new_material_suggestions(payload):
    """Fill unmatched rows with category + code suggestions (AI-R07-F02).

    # AI_TASK: AI-R07-F02
    """
    from ai.documents.material_category_coding import suggest_category_and_code

    offset = 0
    units = Unit.query.order_by(Unit.code.asc(), Unit.id.asc()).all()
    unit_by_name = {
        str(value or '').strip().lower(): unit.id
        for unit in units
        for value in (unit.name, unit.code)
        if value
    }
    categories = _ai_load_category_infos()
    existing_codes = [c for (c,) in Material.query.with_entities(Material.code).all() if c]
    reserved = set()
    for row in (payload or {}).get('rows') or []:
        if row.get('material_id'):
            continue
        fallback = _ai_suggest_material_code(offset)
        suggestion = suggest_category_and_code(
            name=row.get('name') or row.get('raw') or row.get('code') or '',
            spec=row.get('spec') or '',
            raw_text=row.get('raw_text') or row.get('raw') or '',
            categories=categories,
            existing_codes=list(existing_codes) + list(reserved),
            offset=0,
            fallback_code=fallback,
        )
        code = suggestion.suggested_code
        n = 0
        base_codes = list(existing_codes) + list(reserved)
        occupied = {str(x).upper() for x in base_codes if x}
        while code.upper() in occupied and n < 50:
            n += 1
            suggestion = suggest_category_and_code(
                name=row.get('name') or row.get('raw') or row.get('code') or '',
                spec=row.get('spec') or '',
                raw_text=row.get('raw_text') or row.get('raw') or '',
                categories=categories,
                existing_codes=base_codes,
                offset=n,
                fallback_code=fallback,
            )
            code = suggestion.suggested_code
        reserved.add(code)
        row.setdefault('suggested_material_code', code)
        row.setdefault('suggested_material_name', row.get('name') or row.get('raw') or row.get('code') or '')
        row.setdefault('suggested_material_spec', row.get('spec') or '')
        row.setdefault('suggested_unit_id', unit_by_name.get(str(row.get('unit') or '').strip().lower()))
        row.setdefault('suggested_category_id', suggestion.category_id)
        row.setdefault('suggested_category_code', suggestion.category_code)
        row.setdefault('suggested_category_name', suggestion.category_name)
        row.setdefault('suggested_category_reason', suggestion.reason)
        row.setdefault('suggested_category_confidence', suggestion.confidence)
        row.setdefault('suggested_category_candidates', list(suggestion.candidates))
        offset += 1
    return units
