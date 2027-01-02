# -*- coding: utf-8 -*-
"""全品牌智能扫码识别只读服务。

按六级优先级执行识别：
1. WMS 已绑定的原厂条码（多品牌 binding + 原有施耐德 manufacturer_barcode）
2. WMS 本地多品牌产品条码目录（brand_product_catalog + 原有 schneider_gtin.json.gz）
3. 厂家官方结构化码 / 规则解析（西门子 1P+31P DataMatrix、官网 Digital Link 等）
4. 经验证的云端条码查询接口（管理员配置后启用，只传条码绝不泄露内部数据）
5. OCR / AI 产品标签识别（结果交由人工核对后复查）
6. 人工选择品牌与订货号 / 完整型号核对查重
"""
from __future__ import annotations

import re
from collections import defaultdict
from functools import partial
from types import SimpleNamespace

from db import db
from models import (
    ManufacturerBarcode, Material, MaterialBarcodeBinding,
    MaterialCategory, Unit,
)
from services.barcode_parser import parse_barcode_payload
from services.brand_catalog_service import (
    lookup_cloud_barcode_api, lookup_external_mitsubishi_catalog, lookup_local_catalog, lookup_package_label,
)
from services.brand_registry import (
    _brand_table_ready, brand_all_alias_keys, ensure_default_brands, get_brand_by_code, resolve_brand,
)
from services.brand_rules import (
    PARAM_LABELS, extract_brand_identity, normalize_brand_token, normalize_mitsubishi_model_key,
)
from services.material_merge_guard import detect_material_merge_critical_conflicts
from services.material_copy import preview_next_material_code
from services.scan_identity import (
    _candidates, _catalog, _extract_reference, _gtin, _ids, _reference,
    find_brand_material_ids,
)
from services.schneider_barcode import _normalized, cvs_model, normalize_gtin
from services.stock_primitives import get_warehouse_stock_quantities

# 品牌专属分类优先映射（严格对齐现有 WMS 物料分类编码与名称）
BRAND_DEFAULT_CATEGORY_CODES: dict[str, tuple[str, str]] = {
    'mitsubishi': ('101', '三菱电器'),
    'schneider': ('102', '施耐德电器'),
    'abb': ('111', 'ABB电器'),
    'omron': ('112', '欧姆龙电器'),
    'siemens': ('115', '西门子电器'),
    'delixi': ('120', '德力西电器'),
    'chint': ('121', '正泰电器'),
    'shihlin': ('128', '士林电器'),
}


def _find_brand_exclusive_category(brand_code: str, brand_name: str):
    """优先查找品牌专属分类（按标准分类编码优先，其次按「品牌+电器」精确名称）。"""
    bcode = (brand_code or '').strip().lower()
    if bcode == 'baosheng':
        for name in ('宝胜电线', '宝胜电缆', '宝胜电线电缆'):
            hit = MaterialCategory.query.filter_by(name=name).first()
            if hit:
                return hit
        return None
    if bcode in BRAND_DEFAULT_CATEGORY_CODES:
        cat_code, cat_name = BRAND_DEFAULT_CATEGORY_CODES[bcode]
        hit = MaterialCategory.query.filter_by(code=cat_code).first()
        if hit:
            return hit
        hit = MaterialCategory.query.filter_by(name=cat_name).first()
        if hit:
            return hit
    if brand_name:
        short_name = brand_name.replace('电机', '').replace('电气', '').strip()
        for cname in (f'{brand_name}电器', f'{short_name}电器'):
            hit = MaterialCategory.query.filter_by(name=cname).first()
            if hit:
                return hit
    return None


def _recommend_defaults(brand_name: str, product_name: str = '', model: str = '',
                        category_hint: str = '', unit_hint: str = '', brand_code: str = '') -> dict:
    """复用现有分类与单位基础资料做推荐，严禁随意新增分类或单位。

    严格执行品牌专属分类优先原则（101三菱电器/102施耐德电器/111ABB电器/112欧姆龙电器/
    115西门子电器/120德力西电器/121正泰电器/128士林电器）：不得因识别出断路器、接触器、
    PLC、变频器就优先归入 105/104/113/109 等通用分类。
    """
    result = {}
    blob = f'{product_name} {model}'.upper()

    # 1. 第一优先：品牌专属分类（仅在无对应品牌专属分类时才回退通用分类）
    category = _find_brand_exclusive_category(brand_code, brand_name)

    # 2. 第二优先：显式目录分类提示（仅在未命中品牌专属分类时使用）
    if not category and category_hint:
        category = MaterialCategory.query.filter(MaterialCategory.name == category_hint).first()

    # 同品牌、同系列的启用档案只有一个一致分类时才采用。
    series = re.match(r'^[A-Z]+\d+[A-Z0-9-]*', (model or '').upper())
    if not category and brand_name and series:
        prefix = series.group()
        # 只读取分类和规格，不按相似度选择任何具体物料。
        rows = Material.query.filter_by(brand=brand_name, status='active').with_entities(
            Material.category_id, Material.spec,
        )
        prior = set()
        for category_id, spec in rows:
            token = normalize_brand_token(spec).partition(' ')[0]
            if category_id and token == prefix:
                prior.add(category_id)
                if len(prior) > 1:
                    break
        if len(prior) == 1:
            category = db.session.get(MaterialCategory, prior.pop())

    # 通用功能分类兜底
    if not category:
        cat_candidates = []
        if brand_code == 'baosheng':
            cat_candidates.extend(['电线电缆', '电线', '电线/电缆', '线缆'])
        elif any(k in blob for k in ('FX5U', 'FX3U', '6ES7', 'CJ1W', 'CJ2M', 'PLC', 'CPU')):
            cat_candidates.extend(['PLC', '控制器', '温控器/控制器'])
        elif any(k in blob for k in ('ACS', 'FR-', 'ATV', '变频器')):
            cat_candidates.append('变频器')
        elif any(k in blob for k in ('LRS-', 'NDR-', 'SDR-', '电源')):
            cat_candidates.append('电源')
        elif any(k in blob for k in ('断路器', 'CVS', 'NSX', 'NXB', 'NXM', 'DZ47', 'NDB', 'NDM', 'S20')):
            cat_candidates.extend(['塑壳断路器', '断路器/熔断器/浪涌', '断路器'])
        elif any(k in blob for k in ('接触器', '继电器', 'LC1D', 'CJX2', 'LRD', '3RT', 'H3CR', 'MK2')):
            cat_candidates.append('继电器/接触器')
        for cname in cat_candidates:
            category = MaterialCategory.query.filter(MaterialCategory.name == cname).first()
            if category:
                break
        if not category and brand_code != 'baosheng':
            for cname in cat_candidates[:4]:
                category = MaterialCategory.query.filter(MaterialCategory.name.like(f'%{cname}%')).first()
                if category:
                    break

    unit_candidates = []
    if unit_hint:
        unit_candidates.append(unit_hint)
    if brand_code == 'baosheng':
        unit_candidates.extend(['米', 'm', 'M'])
    elif any(k in blob for k in ('PLC', 'FX5U', '6ES7', '变频器', '控制器', '伺服', '电源', 'MR-J', 'HG-', 'HK-', 'GOT')):
        unit_candidates.extend(['台', '个', '只'])
    else:
        unit_candidates.extend(['个', '只', '台', '件'])
    unit = None
    for uname in unit_candidates:
        unit = Unit.query.filter(Unit.name == uname).first()
        if unit:
            break
    if category:
        result['category_id'] = category.id
        result['category_code'] = category.code or ''
        result['category_name'] = category.name
    if unit:
        result['unit_id'] = unit.id
        result['unit_name'] = unit.name
    return result


def _identify_by_barcode(raw_code: str) -> dict:
    """按优先级 1→2→3→4 解析扫描条码。"""
    parsed = parse_barcode_payload(raw_code)
    if parsed.brand_code == 'baosheng' and parsed.classification == 'serial_only':
        return dict(state='incomplete', brand_code='baosheng', brand_name='宝胜', code='',
                    classification=parsed.classification, barcode_type='QR', message=parsed.message)
    if not parsed.usable_for_enrollment:
        return dict(
            state='unknown',
            classification=parsed.classification,
            barcode_type=parsed.barcode_type,
            code=raw_code,
            message=parsed.message or '请扫描商品码，批次、序列号和防伪码不能建档',
        )

    barcode_key = parsed.gtin14 or parsed.barcode_key

    # 优先级 1a：多品牌已绑定条码表
    if _brand_table_ready():
        bound_mb = MaterialBarcodeBinding.query.filter_by(barcode=barcode_key).first()
        if bound_mb:
            brand = bound_mb.brand
            return dict(
                brand_id=brand.id if brand else bound_mb.brand_id,
                brand_code=brand.code if brand else '',
                brand_name=brand.name if brand else (bound_mb.material.brand if bound_mb.material else ''),
                reference=bound_mb.order_code or (bound_mb.identity.normalized_value if bound_mb.identity else ''),
                order_code=bound_mb.order_code or '',
                model=bound_mb.full_model or '',
                code=barcode_key,
                barcode_type=bound_mb.barcode_type,
                package=bound_mb.package_type or '单品',
                quantity=bound_mb.package_qty,
                bound=True,
                bound_material_id=bound_mb.material_id,
                source='已绑定',
                catalog_source=bound_mb.catalog_source or '已绑定',
                priority_level=1,
            )

    # 优先级 1b：兼容原有施耐德已绑定表 ManufacturerBarcode
    if parsed.gtin14:
        legacy_bound = db.session.get(ManufacturerBarcode, parsed.gtin14)
        if legacy_bound:
            schneider = get_brand_by_code('schneider')
            return dict(
                brand_id=getattr(schneider, 'id', None),
                brand_code='schneider',
                brand_name='施耐德',
                reference=legacy_bound.reference,
                order_code=legacy_bound.reference,
                model='',
                code=parsed.gtin14,
                barcode_type=parsed.barcode_type,
                package=legacy_bound.package,
                quantity=legacy_bound.quantity,
                bound=True,
                source='已绑定',
                catalog_source='已有施耐德绑定',
                priority_level=1,
            )

    # 优先级 2a：WMS 本地多品牌产品目录（brand_product_catalog）
    if _brand_table_ready():
        cat_hit = lookup_local_catalog(barcode_key=barcode_key)
        if cat_hit:
            if cat_hit.get('conflict'):
                return dict(state='unknown', code=barcode_key, barcode_type=parsed.barcode_type,
                            message=cat_hit['message'])
            extra_meta = {}
            if parsed.extra.get('gc_code'):
                extra_meta.update(
                    gc_code=parsed.extra['gc_code'],
                    serial_number=parsed.serial,
                    production_date=parsed.production_date,
                    factory_code=parsed.extra.get('factory_code', ''),
                    allow_raw_binding=False,
                )
            return dict(cat_hit, bound=False, priority_level=2, **extra_meta)

    # 优先级 2b：兼容原有施耐德目录 schneider_gtin.json.gz（68,178 条完整保留）
    catalog, _ = _catalog()
    if parsed.gtin14 and parsed.gtin14 in catalog:
        entry = catalog.get(parsed.gtin14)
        if not entry:
            return dict(state='unknown', code=parsed.gtin14, barcode_type=parsed.barcode_type,
                        message='目录存在冲突，请拍摄标签或手工核对订货号')
        ref, model, package = entry
        schneider = get_brand_by_code('schneider')
        return dict(
            brand_id=getattr(schneider, 'id', None),
            brand_code='schneider',
            brand_name='施耐德',
            reference=_normalized(ref),
            order_code=_normalized(ref),
            model=model,
            code=parsed.gtin14,
            barcode_type=parsed.barcode_type,
            package=package,
            bound=False,
            source='目录',
            catalog_source='施耐德官方目录',
            priority_level=2,
        )

    # 优先级 2c：只读查询独立三菱产品编码数据库（按 G/C 或 GTIN，绝不越级自动绑定未验证候选）
    mits_gc = parsed.extra.get('gc_code', '')
    if mits_gc or parsed.gtin14:
        mits_hit = lookup_external_mitsubishi_catalog(
            gc_code=mits_gc,
            barcode=raw_code.strip() if parsed.gtin14 else '',
        )
        if mits_hit:
            if mits_hit.get('conflict'):
                return dict(state='unknown', code=barcode_key, barcode_type=parsed.barcode_type,
                            gc_code=mits_gc, serial_number=parsed.serial,
                            message=mits_hit['message'])
            return dict(
                mits_hit,
                bound=False,
                priority_level=2,
                gc_code=mits_gc or mits_hit.get('gc_code', ''),
                serial_number=parsed.serial,
                production_date=parsed.production_date,
                factory_code=parsed.extra.get('factory_code', ''),
                allow_raw_binding=False,
            )

    # 优先级 3：厂家官方结构化条码/二维码（如西门子 1P+31P DataMatrix、官网链接、结构化键值码）
    if parsed.classification == 'vendor_structured' and (parsed.order_code or parsed.model):
        brand = get_brand_by_code(parsed.brand_code) if parsed.brand_code else None
        if not brand and parsed.extra.get('brand_raw'):
            brand, _ = resolve_brand(parsed.extra.get('brand_raw'))
        if brand:
            return dict(
                brand_id=getattr(brand, 'id', None),
                brand_code=brand.code,
                brand_name=brand.name,
                reference=normalize_brand_token(parsed.order_code or parsed.model, case_sensitive=bool(brand.case_sensitive)),
                order_code=normalize_brand_token(parsed.order_code, case_sensitive=bool(brand.case_sensitive)),
                model=normalize_brand_token(parsed.model, case_sensitive=bool(brand.case_sensitive)),
                code=parsed.barcode_key,
                barcode_type=parsed.barcode_type,
                package=parsed.package_type or '单品',
                quantity=parsed.package_qty,
                bound=False,
                source='原厂结构码',
                catalog_source='厂家标准条码解析',
                priority_level=3,
            )

    # 优先级 4：经验证的授权云端条码查询接口（仅传 GTIN，绝不上传任何内部数据）
    if parsed.gtin14:
        cloud_hit = lookup_cloud_barcode_api(parsed.gtin14)
        if cloud_hit:
            return dict(cloud_hit, bound=False, barcode_type=parsed.barcode_type, priority_level=4)

    # 仅有效 GTIN 或已剥离序列号的三菱 G/C 可以匹配实物候选。
    if mits_gc or parsed.gtin14:
        sample = lookup_package_label(barcode_key)
        if sample:
            if mits_gc:
                sample.update(gc_code=mits_gc, serial_number=parsed.serial, allow_raw_binding=False,
                              production_date=parsed.production_date, factory_code=parsed.extra.get('factory_code', ''))
            return dict(sample, barcode_type=parsed.barcode_type, package=parsed.package_type)

    # 三菱二维码已成功提取 G/C 并剥离 S/N，但目录暂未收录该 G/C
    if mits_gc:
        mits = get_brand_by_code('mitsubishi')
        return dict(
            state='unknown',
            brand_id=getattr(mits, 'id', None),
            brand_code='mitsubishi',
            brand_name='三菱电机',
            gc_code=mits_gc,
            serial_number=parsed.serial,
            production_date=parsed.production_date,
            factory_code=parsed.extra.get('factory_code', ''),
            code=barcode_key,
            raw_code=raw_code,
            barcode_type='QR_GC',
            package='单品',
            classification='vendor_structured',
            allow_raw_binding=False,
            auto_bind=False,
            message=f'已识别三菱包装二维码 G/C={mits_gc}（已自动剥离序列号 {parsed.serial or "-"}），目录暂未收录该 G/C，请拍摄完整产品标签或手工输入完整型号核对',
        )

    # 未命中：绝不猜测品牌或型号，提示拍摄标签或手工补充
    has_catalog = bool(catalog) or (_brand_table_ready() and db.session.query(
        db.metadata.tables['brand_product_catalog'].c.id
    ).first() is not None)
    reason = '目录未收录' if has_catalog else '条码目录不可用'
    return dict(
        state='unknown',
        code=barcode_key,
        raw_code=raw_code,
        barcode_type=parsed.barcode_type,
        package=parsed.package_type or '单品',
        classification=parsed.classification,
        message=f'{reason}，请拍摄产品标签或选择品牌手工核对型号/订货号',
    )


def _identify(code='', reference='', brand='', model=''):
    """兼容原有 _identify(code, reference) 与新增全品牌查询参数。"""
    if code:
        barcode_result = _identify_by_barcode(code)
        if barcode_result.get('brand_code') == 'baosheng' and barcode_result.get('classification') == 'serial_only':
            if brand:
                selected, _ = resolve_brand(brand)
                if not selected or selected.code != 'baosheng':
                    return dict(state='conflict', message='宝胜卷码与品牌不一致，请核对合格证')
            if model:
                return _identify(brand='baosheng', model=model)
            return barcode_result
        # 如果用户同时手工补充了品牌和订货号/型号（如未知条码后的补充查重），合并条码并进入品牌规则
        if barcode_result.get('state') == 'unknown' and (brand or reference or model) and barcode_result.get('classification') in ('product_gtin', 'outer_gtin', 'vendor_structured'):
            gc = barcode_result.get('gc_code')
            manual = _identify('', reference=reference, brand=brand or ('mitsubishi' if gc else ''), model=model)
            if manual.get('state') != 'unknown':
                if gc:
                    if manual.get('brand_code') != 'mitsubishi':
                        return dict(state='conflict', message='条码与品牌不一致，请重新核对')
                    manual.update(candidate_only=True, gc_code=gc, auto_bind=False)
                manual['code'] = barcode_result.get('code') or ''
                manual['barcode_type'] = barcode_result.get('barcode_type') or 'GTIN-14'
                manual['package'] = barcode_result.get('package') or '单品'
                return manual
        return barcode_result

    # 人工/OCR 输入路径：兼容旧调用仅传 reference（默认按施耐德处理，保持老接口 100% 兼容）
    resolved_brand, match_kind = resolve_brand(brand) if brand else (get_brand_by_code('schneider'), 'exact')
    if brand and not resolved_brand:
        return dict(state='unknown', message=f'未识别品牌“{brand}”，请先选择标准品牌或在电脑端维护品牌别名')

    if resolved_brand.code == 'schneider' and not model:
        ref = _reference(reference)
        if not ref:
            return dict(state='unknown', message='请输入完整原厂订货号')
        catalog, reverse = _catalog()
        keys = reverse.get(ref, [])
        cat_model = next((catalog[k][1] for k in keys if catalog[k][1]), '')
        return dict(
            brand_id=getattr(resolved_brand, 'id', None),
            brand_code='schneider',
            brand_name='施耐德',
            reference=ref,
            order_code=ref,
            code='',
            model=cat_model,
            package='',
            bound=False,
            source='目录' if keys else '人工',
            catalog_source='施耐德官方目录' if keys else '人工',
            priority_level=2 if keys else 6,
        )

    # 全品牌查本地目录补充信息（三菱同时支持只读查询独立三菱产品库）
    if resolved_brand.code == 'baosheng':
        reference = ''
    local_hit = lookup_local_catalog(brand=resolved_brand, order_code=reference, model=model) if _brand_table_ready() else None
    if local_hit is None and resolved_brand.code == 'mitsubishi':
        local_hit = lookup_external_mitsubishi_catalog(
            model=model or reference,
            material_number=reference if (reference and reference.isdigit()) else '',
        )
    effective_oc = reference or (local_hit.get('order_code', '') if local_hit else '')
    effective_model = model or (local_hit.get('model', '') if local_hit else '')
    ev = extract_brand_identity(
        resolved_brand, order_code=effective_oc, spec=effective_model,
        known_schneider_refs=set(_catalog()[1].keys()) if resolved_brand.code == 'schneider' else None,
    )
    if not ev.complete:
        if ev.missing_params:
            return dict(
                state='incomplete',
                brand_id=getattr(resolved_brand, 'id', None),
                brand_code=resolved_brand.code,
                brand_name=resolved_brand.name,
                series=ev.series,
                model=effective_model,
                order_code=effective_oc,
                missing_params=ev.missing_params,
                missing_labels=[PARAM_LABELS.get(k, k) for k in ev.missing_params],
                extracted_params=ev.extracted_params,
                message=ev.reason,
            )
        return dict(state='unknown', brand_code=resolved_brand.code, brand_name=resolved_brand.name,
                    message=ev.reason or '请输入完整原厂订货号或产品型号')

    return dict(
        brand_id=getattr(resolved_brand, 'id', None),
        brand_code=resolved_brand.code,
        brand_name=resolved_brand.name,
        identity_type=ev.identity_type,
        reference=ev.normalized_value,
        order_code=ev.order_code,
        model=ev.full_model or effective_model,
        series=ev.series,
        product_name=(local_hit.get('product_name', '') if local_hit else '') or (
            '宝胜电线' if resolved_brand.code == 'baosheng' else ''),
        category_hint=(local_hit.get('category_hint', '') if local_hit else ''),
        unit_hint=(local_hit.get('unit_hint', '') if local_hit else ''),
        code='',
        package='',
        bound=False,
        ambiguous_brand=(match_kind == 'ambiguous'),
        source='本地目录' if local_hit else '人工',
        catalog_source=(local_hit.get('catalog_source', '本地目录') if local_hit else '人工'),
        priority_level=2 if local_hit else 6,
    )


def _items(ids, warehouse):
    if not ids:
        return []
    stocks = get_warehouse_stock_quantities(warehouse)
    rows = Material.query.filter(Material.id.in_(ids)).order_by(Material.code).all()
    return [dict(id=m.id, code=m.code, name=m.name, spec=m.spec or '', brand=m.brand or '',
                 unit=m.unit.name if m.unit else '', stock=stocks.get(m.id, 0),
                 active=m.status == 'active') for m in rows]


def _identity_conflict(info, *, brand='', model='', reference='', name='', spec=''):
    """目录身份、提交资料与旧档的明确冲突不能由人工勾选放行。"""
    expected = get_brand_by_code(info.get('brand_code') or 'schneider')
    if not expected:
        return '无法核实品牌，请重新查询'
    if brand:
        supplied, _ = resolve_brand(brand)
        if not supplied or supplied.code != expected.code:
            return '条码与品牌不一致，请核对产品'
    ref = info.get('reference') or ''
    case = bool(expected.case_sensitive)
    if reference and normalize_brand_token(reference, case_sensitive=case) not in (ref, info.get('order_code')):
        return '条码与订货号不一致，请核对产品'
    full = info.get('model') or (ref if info.get('identity_type') == 'full_model' else '')
    if expected.code == 'baosheng':
        for value in (model, spec or full):
            if value and extract_brand_identity(expected, spec=value, name=name).normalized_value != ref:
                return '宝胜电线规格不一致，请核对型号、电压、截面和颜色'
        return ''
    key = (normalize_mitsubishi_model_key if expected.code == 'mitsubishi'
           else partial(normalize_brand_token, case_sensitive=case))
    for value in (model, spec):
        if not value:
            continue
        if expected.code == 'schneider' and key(value) == key(ref):
            continue
        if expected.code == 'schneider' and key(value) in _catalog()[1] and key(value) != key(full):
            return '规格中的订货号与条码不一致，请核对产品'
        if full and key(value) != key(full):
            return '条码与产品型号不一致，请核对后重新扫码'
    if not full and model and spec and key(model) != key(spec):
        return '型号与规格不一致，请重新核对'
    recognized = SimpleNamespace(code='识别', brand=expected.name, name='', spec=full)
    supplied = SimpleNamespace(code='填写', brand=expected.name, name=name, spec=spec or model)
    if detect_material_merge_critical_conflicts(recognized, supplied):
        return '产品关键参数不一致，请核对型号'
    return ''


def _inspect(warehouse, code='', reference='', brand='', model=''):
    """扫码/手工查询全品牌统一入口，返回完整场景状态（new/existing/duplicate/inactive/incomplete/review/unknown）。"""
    ensure_default_brands(commit=False)
    result = _identify(code, reference, brand=brand, model=model)
    if result.get('state') in ('unknown', 'incomplete', 'conflict'):
        return result
    if code and (brand or model or reference):
        conflict = _identity_conflict(result, brand=brand, model=model, reference=reference)
        if conflict:
            return dict(result, state='conflict', message=conflict)

    bcode = result.get('brand_code') or 'schneider'
    brand_obj = get_brand_by_code(bcode)
    ref = result.get('reference') or ''
    id_type = result.get('identity_type') or ('order_code' if bcode == 'schneider' else 'full_model')

    # 对本地目录命中的低压电器也校验参数完整性
    if brand_obj and (bcode in ('mitsubishi', 'baosheng') or brand_obj.match_strategy == 'model_with_params'):
        ev = extract_brand_identity(brand_obj, order_code=result.get('order_code', ''), spec=result.get('model') or ref)
        if not ev.complete and ev.missing_params:
            return dict(
                result, state='incomplete', series=ev.series,
                missing_params=ev.missing_params,
                missing_labels=[PARAM_LABELS.get(k, k) for k in ev.missing_params],
                extracted_params=ev.extracted_params,
                message=ev.reason,
            )
        if ev.complete and bcode != 'mitsubishi' and (bcode == 'baosheng' or not result.get('order_code')):
            ref = ev.normalized_value
            id_type = ev.identity_type
            result['reference'] = ref
            result['identity_type'] = id_type

    if result.get('bound_material_id'):
        ids = [result['bound_material_id']]
    elif bcode == 'schneider' and id_type == 'order_code':
        ids = _ids(ref)
    else:
        ids = find_brand_material_ids(brand_obj, id_type, ref)

    result['items'] = _items(ids, warehouse)
    if len(ids) > 1:
        return dict(result, state='duplicate', message=f'同一{result.get("brand_name", "")}产品标识已有多条物料档案，请勿重复建档')
    if ids:
        if not result['items'][0]['active']:
            return dict(result, state='inactive', message='物料已停用，请勿重复建档')
        existing_msg = '该物料已建档'
        if result.get('candidate_only'):
            existing_msg = f'命中疑似已有物料（当前条码/G/C 属待确认候选，请先人工核对原档 {result["items"][0]["code"]} 后再决定是否关联）'
        elif result.get('ambiguous_brand') or (bcode == 'mitsubishi' and result['items'][0].get('brand') == '三菱'):
            existing_msg = f'命中历史档案（原档品牌为“{result["items"][0].get("brand") or ""}”），请优先人工核对已有物料 {result["items"][0]["code"]}'
        return dict(result, state='existing', message=existing_msg)
    if result.get('bound'):
        return dict(result, state='unknown', message='条码绑定异常，请核对原档案')

    # 对照尚未登记完整标识的历史档案。
    possible = []
    if bcode == 'baosheng' and brand_obj:
        # 品牌缺失或旧档规格不全时只提示复核，绝不自动认作同物料。
        aliases = brand_all_alias_keys(brand_obj)
        for mid, old_brand, spec, name in Material.query.with_entities(
                Material.id, Material.brand, Material.spec, Material.name):
            if (old_brand or '').strip():
                if _normalized(old_brand).lower() not in aliases:
                    continue
            elif '宝胜' not in (name or ''):
                continue
            old = extract_brand_identity(brand_obj, spec=spec, name=name)
            # 早期有只写“1*1.5mm² 红色”的档案，单有线色不足以推荐。
            known = old.extracted_params
            if ('section' in known or old.series) and all(ev.extracted_params.get(k) == v for k, v in known.items()):
                possible.append(mid)
        if possible:
            result['items'] = _items(possible, warehouse)
    if bcode == 'schneider':
        sig = cvs_model(result.get('model', ''))
        possible = [mid for mid, spec, explicit in _candidates(db.session)
                    if sig and not explicit and cvs_model(spec) == sig]
        if possible:
            result['items'] = _items(possible, warehouse)
        if sig:
            result['name'] = '塑壳断路器'
            category = _find_brand_exclusive_category('schneider', '施耐德') or MaterialCategory.query.filter(
                MaterialCategory.name.in_(['塑壳断路器', '断路器'])
            ).order_by(MaterialCategory.name.desc()).first()
            unit = Unit.query.filter(Unit.name.in_(['个', '只', '台'])).order_by(Unit.id).first()
            result.update(category_id=category.id if category else None, unit_id=unit.id if unit else None)

    if not result.get('name') and result.get('product_name'):
        result['name'] = result['product_name']

    # 自动推荐分类与计量单位（严格品牌专属分类优先，绝不新建基础资料）
    if not result.get('category_id') or not result.get('unit_id'):
        rec = _recommend_defaults(
            result.get('brand_name', ''), result.get('name', ''),
            result.get('model') or ref, result.get('category_hint', ''), result.get('unit_hint', ''),
            brand_code=bcode,
        )
        result.setdefault('category_id', rec.get('category_id'))
        result.setdefault('unit_id', rec.get('unit_id'))
        result.setdefault('category_code', rec.get('category_code', ''))
        result.setdefault('category_name', rec.get('category_name', ''))
        result.setdefault('unit_name', rec.get('unit_name', ''))

    # 基于选定分类计算预计编码（正式保存时由服务端事务重算生成唯一编码）
    if result.get('category_id'):
        cat_obj = db.session.get(MaterialCategory, result['category_id'])
        if cat_obj and cat_obj.code:
            result['category_code'] = cat_obj.code
            result['category_name'] = cat_obj.name
            result['predicted_code'] = preview_next_material_code(cat_obj)

    if result.get('ambiguous_brand'):
        return dict(result, state='review', message='品牌简称存在歧义（如“三菱”），请确认具体标准品牌后建档')
    if result.get('candidate_only'):
        return dict(
            result,
            state='review',
            auto_bind=False,
            message=f'候选条码/G/C（{result.get("barcode_trust_grade") or "待核实"}级）未经最终验证，请人工核对型号后再建档',
        )
    return dict(
        result,
        state='review' if possible else 'new',
        message='发现相似旧档，请先核对' if possible else '未发现相同物料，请核对后建档',
    )


def _history():
    """保持兼容原有 /mobile/api/enroll/history 的施耐德历史清单结构。"""
    catalog, reverse = _catalog()
    entries = []
    refs = defaultdict(list)
    for mid, spec, explicit in _candidates(db.session):
        ref = explicit or _extract_reference(spec)
        entries.append((mid, ref))
        if ref:
            refs[ref].append(mid)
    materials = {m.id: m for m in Material.query.filter(Material.id.in_([mid for mid, _ in entries]))}
    existing = {b.gtin for b in ManufacturerBarcode.query.all()}
    if _brand_table_ready():
        existing |= {b.barcode for b in MaterialBarcodeBinding.query.all()}
    rows = []
    for mid, ref in entries:
        material = materials[mid]
        codes = reverse.get(ref, [])
        state = ('duplicate' if len(refs[ref]) > 1 else 'unknown' if not ref else
                 'unique' if codes and material.status == 'active' else 'review')
        rows.append(dict(id=mid, code=material.code, name=material.name, spec=material.spec or '',
                         brand=material.brand or '施耐德', reference=ref, state=state, codes=codes,
                         pending=[c for c in codes if c not in existing]))
    return rows


def resolve_brand_barcode(code: str):
    """全品牌外盒条码查库存解析。调用方先查内部编码。返回 (Material | None, 提示)。"""
    raw = str(code or '').strip()
    if not raw:
        return None, ''
    # 标准商品码（8/12/13/14 位纯数字）或已知结构化条码
    if re.fullmatch(r'[0-9]{8}|[0-9]{12,14}', raw):
        if not normalize_gtin(raw) and len(raw) >= 12:
            return None, '商品条码校验失败，请重扫外盒商品码'
    parsed = parse_barcode_payload(raw)
    if not parsed.usable_for_enrollment:
        if re.fullmatch(r'[0-9]{12,14}', raw):
            return None, '商品条码校验失败，请重扫外盒商品码'
        return None, ''

    info = _identify_by_barcode(raw)
    if info.get('state') == 'unknown':
        return None, info.get('message', '')

    brand_name = info.get('brand_name') or '原厂'
    reference = info.get('reference') or ''
    pkg = info.get('package') or '商品码'
    note = f'{brand_name}订货号 {reference}（{pkg}）' if info.get('order_code') or info.get('brand_code') == 'schneider' else f'{brand_name}型号 {reference}（{pkg}）'
    if info.get('model') and info.get('model') != reference:
        note += ' · 目录规格 ' + info['model']

    if info.get('bound_material_id'):
        ids = [info['bound_material_id']]
    elif info.get('brand_code') == 'schneider':
        ids = _ids(reference)
    else:
        bobj = get_brand_by_code(info.get('brand_code', ''))
        ids = find_brand_material_ids(bobj, info.get('identity_type') or 'full_model', reference)

    if len(ids) > 1:
        return None, note + '，同一订货号已有多条物料档案，请勿重复建档'
    if not ids:
        return None, note + '，旧档未匹配到该订货号，请核对后再建档'
    item = db.session.get(Material, ids[0])
    if not item or item.status != 'active':
        return None, note + '，对应物料已停用，请勿重复建档'
    return item, note


def resolve_schneider_barcode(code):
    """兼容原有函数名，无缝委托给全品牌条码解析。"""
    if not re.fullmatch(r'[0-9]{12,14}', code or ''):
        # 也支持已绑定的其他码制（如 EAN-8、西门子 DataMatrix）
        if not (code and (code.startswith('1P') or '(01)' in code or ']C1' in code or ']d2' in code or re.fullmatch(r'[0-9]{8}', code))):
            return None, ''
    return resolve_brand_barcode(code)
