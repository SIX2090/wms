"""AI-C09 分离物料别名、候选匹配和识别行核对"""
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
from ai.documents.ocr_fields import _ai_item_value, _ai_ocr_number
from ai.documents.vision_parsing import _ai_material_alias_key
from datetime import datetime
from db import db
from flask import url_for
from flask_login import current_user
from models import Material, PurchaseOrderItem
from models.ai import AIMaterialAlias
from services.document_line_values import _clean_int
from services.material_lookup import (
    _material_dedupe_expr, _material_dedupe_key, find_material_by_name_spec_brand, material_selectable_filter,
)
from sqlalchemy.orm import joinedload
from utils import format_quantity, normalize_stock_quantity
from utils import parse_float_value, round_to_2_decimals


def _ai_learn_material_alias(alias, material_id, source='confirm'):
    alias = (alias or '').strip()
    material_id = _clean_int(material_id)
    alias_key = _ai_material_alias_key(alias)
    if not alias_key or not material_id:
        return None
    material = db.session.get(Material, material_id)
    if not material:
        return None
    normalized_material_terms = {
        _ai_material_alias_key(material.code),
        _ai_material_alias_key(material.name),
    }
    if material.spec:
        normalized_material_terms.add(_ai_material_alias_key(material.spec))
    if alias_key in normalized_material_terms:
        return None
    # 无请求上下文（后台任务 / CLI / 测试）时 current_user 会解析成 None，
    # 直接 .is_authenticated 会 AttributeError —— 别名写不进去。合并物料就要
    # 调本函数，故在这里兜住，别让登录态缺失连累业务写入。
    try:
        _created_by = current_user.id if current_user.is_authenticated else None
    except Exception:  # noqa: BLE001
        _created_by = None
    row = AIMaterialAlias.query.filter_by(alias_key=alias_key).first()
    if not row:
        row = AIMaterialAlias(
            alias=alias[:100],
            alias_key=alias_key,
            material_id=material.id,
            source=source,
            use_count=1,
            created_by=_created_by,
        )
        db.session.add(row)
    else:
        row.alias = alias[:100]
        row.material_id = material.id
        row.source = source or row.source
        row.use_count = (row.use_count or 0) + 1
        row.updated_at = datetime.now()
    return row


def _ai_material_match_one(code='', name='', spec='', barcode=''):
    """Match extracted item to a Material record.

    Priority order:
    1. Exact material code match (case-insensitive)
    2. Exact name + spec match
    3. Learned alias match (for supplier nicknames, old part numbers, barcodes)
    4. Single fuzzy candidate (only when exactly one result)
    """
    code = (code or '').strip()
    name = (name or '').strip()
    spec = (spec or '').strip()
    barcode = (barcode or '').strip()

    # Priority 1: exact code match (guard against model/spec colliding with another material's code)
    if code:
        material = Material.query.options(joinedload(Material.unit)).filter(db.func.lower(Material.code) == code.lower()).first()
        if material:
            if name:
                name_spec_match = find_material_by_name_spec_brand(name, spec, active_only=True)
                if name_spec_match and name_spec_match.id != material.id:
                    return None, 'multiple'
                if spec and code.lower() == spec.lower():
                    norm_target = name.replace(' ', '').lower()
                    norm_mat_name = (material.name or '').replace(' ', '').lower()
                    if norm_target and norm_target not in norm_mat_name and norm_mat_name not in norm_target:
                        return None, 'multiple'
            return material, 'exact_code'

    # Priority 2: exact name + spec match
    # 2026-09-25：改用唯一判重实现（去空格 + 不分大小写 + 带品牌），与手工建档
    # 同一口径。原先这里自己手写了一份「区分大小写、且 spec 为空时退化成只比
    # 名称」的判据，导致 AI 匹配到的物料与建档时判重认定的物料不是同一件。
    if name:
        # 识别结果缺规格与档案规格为空含义不同，先排除同名多规格。
        if not spec:
            same_name = db.session.query(Material.id).filter(
                _material_dedupe_expr(Material.name) == _material_dedupe_key(name),
                material_selectable_filter(),
            ).limit(2).all()
            if len(same_name) > 1:
                return None, 'multiple'
        material = find_material_by_name_spec_brand(name, spec, active_only=True)
        if material:
            return material, 'exact_name'

    # Priority 3: learned alias match (covers supplier nicknames, barcodes stored as aliases)
    alias_candidates = [name, spec, barcode, ' '.join(part for part in (name, spec) if part)]
    if code and code not in alias_candidates:
        alias_candidates.insert(0, code)
    for alias in alias_candidates:
        alias_key = _ai_material_alias_key(alias)
        if not alias_key:
            continue
        learned = AIMaterialAlias.query.options(joinedload(AIMaterialAlias.material).joinedload(Material.unit)).filter_by(alias_key=alias_key, disabled=False).first()
        if learned and learned.material:
            if spec and _material_dedupe_key(spec) != _material_dedupe_key(learned.material.spec):
                return None, 'spec_conflict'
            learned.use_count = (learned.use_count or 0) + 1
            learned.updated_at = datetime.now()
            db.session.flush()
            return learned.material, 'learned_alias'

    # Priority 4: single fuzzy candidate
    keywords = list(dict.fromkeys(part for part in (code, name, spec, barcode) if part))
    if keywords:
        filters = []
        for keyword in keywords:
            like = f'%{keyword}%'
            filters.append(db.or_(
                Material.code.ilike(like),
                Material.name.ilike(like),
                Material.spec.ilike(like),
            ))
        matches = Material.query.options(joinedload(Material.unit)).filter(*filters).limit(3).all()
        if len(matches) == 1:
            return matches[0], 'single_fuzzy'
        if matches:
            return None, 'multiple'
    return None, 'none'


def _ai_match_extracted_items(items_raw, purchase_order_id=None):
    """Match extracted document items to materials.

    Args:
        items_raw: List of extracted item dicts from OCR/vision
        purchase_order_id: Optional purchase order ID for over-purchase blocking

    Returns:
        (matched, unmatched) tuple
    """
    matched = []
    unmatched = []
    seen_materials = set()

    # Pre-load purchase order remaining quantities if needed
    po_remaining = {}
    if purchase_order_id:
        po_items = PurchaseOrderItem.query.filter_by(purchase_order_id=purchase_order_id).all()
        for po_item in po_items:
            remaining = po_item.quantity - (po_item.received_quantity or 0)
            po_remaining[po_item.material_id] = max(0, remaining)

    for item in items_raw or []:
        if not isinstance(item, dict):
            continue
        code = str(_ai_item_value(item, 'code') or '').strip()
        name = str(_ai_item_value(item, 'name') or '').strip()
        spec = str(_ai_item_value(item, 'spec') or '').strip()
        barcode = str(_ai_item_value(item, 'barcode') or '').strip()
        raw_text = str(_ai_item_value(item, 'raw_text') or '').strip()
        quantity = _ai_ocr_number(_ai_item_value(item, 'quantity'), 0)
        if not code and not name and not barcode:
            continue
        material, match_type = _ai_material_match_one(code, name, spec, barcode)
        raw_label = raw_text or ' '.join(part for part in (code, name, spec, barcode) if part)
        if material and quantity > 0:
            from services.device_quantities import device_line_error
            from services.document_ocr_numbers import exact_ocr_quantity
            raw = exact_ocr_quantity(item.get('raw_quantity') or _ai_item_value(item, 'quantity'))
            error = device_line_error(material, raw if raw is not None else quantity,
                                      len(matched) + len(unmatched) + 1, document='识别明细')
            if error:
                unmatched.append(dict(title=raw_label, meta=error, quantity=str(raw), item=item,
                                      spec=spec, material=material, match_type=match_type))
                continue
            # Over-purchase blocking: check against purchase order remaining quantity
            if purchase_order_id and material.id in po_remaining:
                remaining = po_remaining[material.id]
                if quantity > remaining:
                    unmatched.append({
                        'title': raw_label or code or name,
                        'meta': f'超采购数量（识别{quantity}，剩余{remaining}），需要人工确认',
                        'quantity': quantity,
                        'item': item,
                        'spec': spec,
                        'material': material,
                        'match_type': match_type,
                    })
                    continue

            if material.id in seen_materials:
                unmatched.append({
                    'title': raw_label or code or name,
                    'meta': f'重复物料，需要人工合并数量：{quantity}',
                    'quantity': quantity,
                    'item': item,
                    'spec': spec,
                })
                continue
            matched.append({
                'material': material,
                'quantity': quantity,
                'match_type': match_type,
                'raw': raw_label or code or name,
                'item': item,
                'spec': spec,
            })
            seen_materials.add(material.id)
        else:
            reason = {
                'multiple': '匹配到多个物料，请手工选择',
                'spec_conflict': '别名对应的物料规格不符，请核对后选择',
            }.get(match_type, '未找到物料档案') if quantity > 0 else '数量无效'
            unmatched.append({
                'title': raw_label or code or name,
                'meta': f'{reason}，识别数量：{quantity or "-"}',
                'quantity': quantity,
                'item': item,
                'spec': spec,
            })
    return matched, unmatched


def _ai_unit_review(row, unit):
    """AI_TASK: AI-R07-F01-FIX-DELIVERY-UNIT-20261227-001 只展示识别的包装算式，不能代替经办人确认。"""
    from services.document_ocr_numbers import packaged_ocr_quantity

    source = str(row.get('unit') or '').strip()
    target = unit.name.strip() if unit and unit.name else ''
    # 与建档建议一致，仅认当前计量单位的名称或编码，不猜测别名或换算比例。
    code = (getattr(unit, 'code', None) or '').strip() if target else ''
    different = bool(source and source.casefold() not in (target.casefold(), code.casefold()))
    expression = ''
    if source == '箱' and target == '件':
        boxes, size = row.get('box_count'), row.get('pcs_per_box')
        product = packaged_ocr_quantity(boxes, size)
        if product:
            expression = f'{boxes} 箱 × {size} 件/箱 = {format_quantity(product)} 件'
    return {'different': different, 'source': source, 'target': target, 'expression': expression}


def _ai_match_cards(matched, unmatched):
    cards = []
    for row in matched:
        material = row['material']
        review = _ai_unit_review(row.get('item') or {}, material.unit)
        unit_name = review['target']
        quantity = f'数量：{row["quantity"]}{unit_name}'
        if review['different']:
            original = review['expression'] or f'{row["quantity"]}{review["source"]}'
            quantity = f'识别：{original}，库存单位：{unit_name or "未设"}，请人工核对换算数量'
        cards.append({
            'title': f'已匹配 {material.code} {material.name}',
            'meta': f'{quantity}，全系统库存：{normalize_stock_quantity(material.stock or 0)}{unit_name}（尚未按单据仓库筛选）',
            'url': url_for('material_list', search=material.code or material.name or ''),
        })
    for row in unmatched:
        cards.append({'title': f'未匹配 {row.get("title") or "-"}', 'meta': row.get('meta') or '需要人工补录物料'})
    return cards


def _ai_draft_message_from_matches(matched):
    parts = []
    for row in matched:
        material = row['material']
        qty = row['quantity']
        qty_text = str(int(qty)) if float(qty).is_integer() else str(qty)
        parts.append(f'{material.code or material.name} {qty_text}')
    return ' '.join(parts)


def _ai_confirmation_key_items(matched):
    return sorted(
        ((int(row['material'].id), round(float(row['quantity'] or 0), 6)) for row in matched),
        key=lambda entry: (entry[0], entry[1]),
    )


def _ai_confirmation_material_candidates(payload, limit=300):
    payload = payload or {}
    rows = payload.get('rows') or []
    material_ids = {
        _clean_int(row.get('material_id'))
        for row in rows
        if isinstance(row, dict) and _clean_int(row.get('material_id'))
    }
    candidates = []
    seen = set()
    if material_ids:
        for material in Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(material_ids)).all():
            candidates.append(material)
            seen.add(material.id)

    keywords = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in ('code', 'name', 'spec', 'raw_text', 'raw'):
            value = str(row.get(key) or '').strip()
            if value and value not in keywords:
                keywords.append(value)
    for keyword in keywords[:20]:
        if len(candidates) >= limit:
            break
        like = f'%{keyword[:80]}%'
        matches = (
            Material.query.options(joinedload(Material.unit))
            .filter(db.or_(Material.code.ilike(like), Material.name.ilike(like), Material.spec.ilike(like)))
            .order_by(Material.code.asc())
            .limit(20)
            .all()
        )
        for material in matches:
            if material.id in seen:
                continue
            candidates.append(material)
            seen.add(material.id)
            if len(candidates) >= limit:
                break

    if len(candidates) < min(limit, 50):
        for material in Material.query.options(joinedload(Material.unit)).order_by(Material.code.asc()).limit(50).all():
            if material.id in seen:
                continue
            candidates.append(material)
            seen.add(material.id)
            if len(candidates) >= limit:
                break
    return candidates


def _confirmed_material_rows(rows):
    matched = []
    from services.device_quantities import device_line_error
    for index, row in enumerate(rows or [], 1):
        material_id = _clean_int(row.get('material_id'))
        if not material_id:
            return None, f'第 {index} 行请选择物料或取消勾选。'
        material = Material.query.options(joinedload(Material.unit)).get(material_id)
        if not material:
            return None, f'第 {index} 行物料不存在，请重新选择。'
        if getattr(material, 'status', None) == 'inactive':
            return None, f'物料已停用，无法生成草稿：{material.code} {material.name}'
        error = device_line_error(material, row.get('quantity'), index, document='识别草稿')
        if error:
            return None, error
        quantity = round_to_2_decimals(parse_float_value(row.get('quantity'), 0))
        if quantity <= 0:
            return None, f'第 {index} 行数量必须大于零，请核对或取消勾选。'
        matched.append({'material': material, 'quantity': quantity, 'raw': material.code or material.name})
    if not matched:
        return None, '没有可生成草稿的有效物料行'
    for row, match in zip(rows, matched):
        _ai_learn_material_alias(row.get('raw') or '', match['material'].id, source='ai_confirm')
    return matched, None
