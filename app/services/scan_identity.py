# -*- coding: utf-8 -*-
"""全品牌身份键及历史档案查重，统一用于所有 ORM 写入和扫码建档。

兼容保留原有施耐德全部函数签名、目录加载与 ManufacturerReference/ManufacturerBarcode 绑定关系，
同时扩展支持 BrandMaster 配置的全部工业品牌（零硬编码扩展）。
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from flask import current_app, has_app_context
from sqlalchemy import event, func, inspect
from sqlalchemy.orm import Session

from db import db
from models import (
    ManufacturerBarcode, ManufacturerReference, Material,
    MaterialBarcodeBinding, MaterialBrandIdentity,
)
from services.barcode_parser import parse_barcode_payload
from services.brand_registry import (
    _brand_table_ready, brand_all_alias_keys, resolve_brand,
)
from services.brand_rules import (
    extract_brand_identity, is_valid_order_code, material_matches_brand_identity,
)
from services.schneider_barcode import (
    _normalized, _read_catalog, cvs_model, matches_schneider_spec, normalize_gtin,
)

_BRANDS = ('施耐德', '施耐德电气', 'schneider', 'schneider electric')
_REFERENCE = re.compile(r'[A-Z0-9][A-Z0-9._/+~-]{1,98}[A-Z0-9]')


def _brand(value):
    return _normalized(value).lower() in _BRANDS


def _reference(value):
    value = _normalized(value)
    if cvs_model(value) or normalize_gtin(value) or re.fullmatch(r'TC[0-9]{4,}[A-Z]{2,}', value):
        return ''
    return value if _REFERENCE.fullmatch(value) and re.search('[0-9]', value) else ''


def _gtin(raw):
    value = (raw or '').strip()
    if value.startswith('https://'):
        try:
            url = urlsplit(value)
        except ValueError:
            return None
        if url.hostname not in ('id.gs1.org', 'se.com', 'www.se.com', 'go2se.com'):
            return None
        match = re.fullmatch(r'/01/([0-9]{14})(?:/.*)?', url.path)
        return normalize_gtin(match[1]) if match else None
    parsed = parse_barcode_payload(value)
    if parsed.gtin14:
        return parsed.gtin14
    match = re.fullmatch(r'(?:(?:\]C1|\]d2|\]Q3)?01|\(01\))([0-9]{14})(?:\x1d?\(?(?:10|17|21|11|30|37)\)?.*)?', value)
    return normalize_gtin(match[1] if match else value)


@lru_cache(maxsize=1)
def _indexed_catalog(path, stamp, size):
    entries = _read_catalog(path, stamp, size)
    by_ref = {}
    for key, row in entries.items():
        if row is None:
            continue
        if not isinstance(row, list) or len(row) != 3 or not all(isinstance(x, str) for x in row):
            raise ValueError('目录条目格式无效')
        ref = _normalized(row[0])
        if ref:
            by_ref.setdefault(ref, []).append(key)
    return entries, by_ref


def _catalog():
    import zlib
    if not has_app_context():
        return {}, {}
    path = Path(current_app.instance_path) / 'schneider_gtin.json.gz'
    try:
        stat = path.stat()
        return _indexed_catalog(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, EOFError, ValueError, zlib.error):
        return {}, {}


def _extract_reference(spec):
    value = _normalized(spec)
    if not value:
        return ''
    if cvs_model(value):
        return ''
    if _reference(value):
        return value
    tokens = set(re.split(r'[\s()]+', value))
    known = tokens.intersection(_catalog()[1])
    if len(known) == 1:
        return known.pop()
    marked = re.findall(r'(?:订货号[:：]?\s*|\()([A-Z0-9._/+~-]+)(?=\)|\s|$)', value)
    if len(marked) == 1 and _reference(marked[0]):
        return _reference(marked[0])
    candidates = [t for t in tokens if _reference(t) and re.fullmatch(r'[A-Z]{1,5}[0-9][A-Z0-9.-]{4,}', t)]
    return candidates[0] if len(candidates) == 1 else ''


def _reference_key(brand, spec):
    return _extract_reference(spec) if _brand(brand) else ''


def _candidates(session):
    return session.query(Material.id, Material.spec, ManufacturerReference.reference).outerjoin(
        ManufacturerReference, Material.id == ManufacturerReference.material_id
    ).filter(func.lower(func.trim(Material.brand)).in_(_BRANDS))


def _ids(ref, session=None):
    return [mid for mid, spec, explicit in _candidates(session if session is not None else db.session)
            if (explicit == ref if explicit else matches_schneider_spec(spec, ref))]


def find_brand_material_ids(brand, identity_type: str, normalized_value: str, session=None) -> list[int]:
    """按标准品牌 + 唯一标识查找全部匹配物料 ID（含启用及已停用，严格不跨品牌）。"""
    sess = session if session is not None else db.session
    if brand is None or not normalized_value:
        return []
    if brand.code == 'schneider' and identity_type == 'order_code':
        found = set(_ids(normalized_value, sess))
    else:
        found = set()

    # 1. 优先查多品牌身份表（若表已创建）
    if _brand_table_ready(sess) and getattr(brand, 'id', None):
        rows = sess.query(MaterialBrandIdentity.material_id).filter_by(
            brand_id=brand.id, normalized_value=normalized_value
        ).all()
        found.update(mid for (mid,) in rows)

    # 2. 扫描同品牌（含可配置别名及歧义别名）的存量物料，严格按品牌规则精确匹配
    alias_keys = brand_all_alias_keys(brand)
    known_schneider = set(_catalog()[1].keys()) if brand.code == 'schneider' else None
    brand_rows = sess.query(Material.id, Material.brand, Material.spec, Material.name)
    if brand.code != 'baosheng':
        brand_rows = brand_rows.filter(Material.brand.isnot(None))
    for mid, raw_brand, spec, name in brand_rows:
        # 旧档仅在品牌留空、名称恰为品牌别名时才按宝胜查重，不能覆盖其他明确品牌。
        if brand.code == 'baosheng' and not (raw_brand or '').strip():
            raw_brand = name
        if not (raw_brand or '').strip() or _normalized(raw_brand).lower() not in alias_keys:
            continue
        if material_matches_brand_identity(spec or '', name or '', brand, identity_type, normalized_value, known_schneider):
            found.add(mid)
    return sorted(found)


_STRICT_CROSS_NAME_BRANDS = frozenset({'schneider', 'mitsubishi', 'chint', 'delixi', 'siemens', 'baosheng'})


def _guard_non_schneider_item(session, item, deleted_set, pending_multi):
    """非施耐德全品牌统一防重与解绑保护。"""
    has_tables = _brand_table_ready(session)
    existing_identities = (
        session.query(MaterialBrandIdentity).filter_by(material_id=item.id).all()
        if (has_tables and item.id) else []
    )
    brand, match_kind = resolve_brand(item.brand, session=session)
    if not brand and not (item.brand or '').strip() and item.name in ('宝胜电线', '宝胜电缆'):
        brand, match_kind = resolve_brand('baosheng', session=session)
    if item in deleted_set:
        if has_tables and item.id and session.query(MaterialBarcodeBinding).filter_by(material_id=item.id).first():
            raise ValueError('该物料已绑定原厂条码，请先核对并解除绑定')
        for ident in existing_identities:
            session.delete(ident)
        return

    if not brand or brand.code == 'schneider':
        if existing_identities and (not brand or brand.code != 'schneider'):
            if has_tables and item.id and session.query(MaterialBarcodeBinding).filter_by(material_id=item.id).first():
                raise ValueError('该物料已绑定原厂条码，请先核对并解除绑定')
        return

    explicit_val = getattr(item, '_enrollment_identity', None)
    if explicit_val and item in session.new:
        id_type, norm_val, raw_val = explicit_val
    else:
        ev = extract_brand_identity(brand, spec=item.spec or '', name=item.name or '')
        if not ev.complete or not ev.normalized_value:
            if brand.code == 'baosheng' and any(i.brand_id == brand.id for i in existing_identities):
                raise ValueError(ev.reason)
            return
        id_type, norm_val, raw_val = ev.identity_type, ev.normalized_value, ev.identity_value

    # 历史老档仅改名称/价格等未改识别键时不拦截
    if item.id and not existing_identities:
        old = session.query(Material.brand, Material.spec, Material.name).filter_by(id=item.id).first()
        if old:
            old_brand, _ = resolve_brand(old[0], session=session)
            if old_brand and old_brand.code == brand.code:
                old_ev = extract_brand_identity(old_brand, spec=old[1] or '', name=old[2] or '')
                if old_ev.complete and old_ev.normalized_value == norm_val:
                    return

    # 已绑定条码的物料改品牌/改型号导致不再匹配原标识时拦截
    if existing_identities:
        matched_old = any(
            ident.brand_id == getattr(brand, 'id', None) and ident.normalized_value == norm_val
            for ident in existing_identities
        )
        if not matched_old and has_tables and item.id:
            if session.query(MaterialBarcodeBinding).filter_by(material_id=item.id).first():
                raise ValueError('该物料已绑定原厂条码，请先核对并解除绑定')

    # 已验证重点品牌强制跨名称查重；其他扩展品牌在已登记原厂身份(MaterialBrandIdentity)时同样强制跨名称查重
    has_registered_ident = bool(
        has_tables and getattr(brand, 'id', None)
        and session.query(MaterialBrandIdentity.id).filter_by(
            brand_id=brand.id, normalized_value=norm_val
        ).filter(MaterialBrandIdentity.material_id != (item.id or -1)).first()
    )
    if not has_registered_ident and brand.code not in _STRICT_CROSS_NAME_BRANDS and not explicit_val:
        return

    dedupe_key = (brand.code, norm_val)
    if dedupe_key in pending_multi or has_registered_ident or any(
        mid != item.id for mid in find_brand_material_ids(brand, id_type, norm_val, session=session)
    ):
        raise ValueError(f'{brand.name} 标识 {norm_val} 已存在，请勿重复建档')
    pending_multi[dedupe_key] = item
    # 扫码建档后更正无绑定的线色等参数，旧身份不能继续命中该档案。
    if brand.code == 'baosheng':
        for ident in existing_identities:
            if ident.brand_id == brand.id and ident.identity_type == 'full_model' and ident.normalized_value != norm_val:
                ident.normalized_value = norm_val
                ident.full_model = ident.identity_value = item.spec or raw_val


def _guard_changes(session, changed, deleted):
    # 不触碰仅库存、名称、状态变化的历史重号，新增/改号在本事务争用同一个主键。
    pending = {}
    pending_multi = {}
    deleted_set = set(deleted)
    for item in deleted + changed:
        record = session.query(ManufacturerReference).filter_by(material_id=item.id).first() if item.id else None
        if not record and not _brand(item.brand):
            # 部分单据和 AI 自动建档不传品牌，遇到已知同号先要求核对，不擅自指定品牌。
            if not item.id and not _normalized(item.brand):
                candidate = _extract_reference(item.spec)
                if candidate and (candidate in pending or _ids(candidate, session)):
                    raise ValueError(f'订货号 {candidate} 已有施耐德档案，请核对品牌并选择已有物料')
            _guard_non_schneider_item(session, item, deleted_set, pending_multi)
            continue
        ref = getattr(item, '_enrollment_reference', '') if item in session.new else ''
        if item not in deleted_set and not ref:
            ref = _reference_key(item.brand, item.spec)
        if record:
            if item not in deleted_set and _brand(item.brand) and (
                    ref == record.reference or matches_schneider_spec(item.spec, record.reference)):
                continue
            if session.query(ManufacturerBarcode).filter_by(reference=record.reference).first():
                raise ValueError('该物料已绑定原厂条码，请先核对并解除绑定')
            if _brand_table_ready(session) and item.id and session.query(MaterialBarcodeBinding).filter_by(material_id=item.id).first():
                raise ValueError('该物料已绑定原厂条码，请先核对并解除绑定')
            if not ref:
                session.delete(record)
                continue
        if not ref:
            continue
        if item.id and not record:
            old = session.query(Material.brand, Material.spec).filter_by(id=item.id).first()
            if old and _reference_key(*old) == ref:
                continue
        if ref in pending or any(mid != item.id for mid in _ids(ref, session)):
            raise ValueError(f'施耐德订货号 {ref} 已存在，请勿重复建档')
        pending[ref] = item
        if record:
            record.reference = ref
            record.source = '型号栏'
        else:
            session.add(ManufacturerReference(material=item, reference=ref, source='型号栏'))


@event.listens_for(Session, 'before_flush')
def _protect_material_references(session, flush_context, instances):
    changed = [m for m in session.new if isinstance(m, Material)]
    changed.extend(m for m in session.dirty if isinstance(m, Material) and
                   any(inspect(m).attrs[k].history.has_changes() for k in ('brand', 'spec', 'name')))
    deleted = [m for m in session.deleted if isinstance(m, Material)]
    if changed or deleted:
        _guard_changes(session, changed, deleted)
