"""施耐德身份键及历史档案查重，统一用于所有 ORM 写入和扫码。"""
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from flask import current_app, has_app_context
from sqlalchemy import event, func, inspect
from sqlalchemy.orm import Session

from db import db
from models import Material, ManufacturerReference, ManufacturerBarcode
from services.schneider_barcode import _normalized, _read_catalog, normalize_gtin, matches_schneider_spec, cvs_model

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
    # GS1 AI 01 固定十四位，仅保留商品身份，不存储批次和序列号。
    if value.startswith('https://'):
        try:
            url = urlsplit(value)
        except ValueError:
            return None
        if url.hostname not in ('id.gs1.org', 'se.com', 'www.se.com', 'go2se.com'):
            return None
        match = re.fullmatch(r'/01/([0-9]{14})(?:/.*)?', url.path)
        return normalize_gtin(match[1]) if match else None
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
    # 不从多段技术规格猜测订货号。未知目录只接受明确标记或括号内的独立值。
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


def _guard_changes(session, changed, deleted):
    # 不触碰仅库存、名称、状态变化的历史重号，新增/改号在本事务争用同一个主键。
    pending = {}
    for item in deleted + changed:
        record = session.query(ManufacturerReference).filter_by(material_id=item.id).first() if item.id else None
        if not record and not _brand(item.brand):
            # 部分单据和 AI 自动建档不传品牌，遇到已知同号先要求核对，不擅自指定品牌。
            if not item.id and not _normalized(item.brand):
                candidate = _extract_reference(item.spec)
                if candidate and (candidate in pending or _ids(candidate, session)):
                    raise ValueError(f'订货号 {candidate} 已有施耐德档案，请核对品牌并选择已有物料')
            continue
        ref = getattr(item, '_enrollment_reference', '') if item in session.new else ''
        if item not in deleted and not ref:
            ref = _reference_key(item.brand, item.spec)
        if record:
            if item not in deleted and _brand(item.brand) and (
                    ref == record.reference or matches_schneider_spec(item.spec, record.reference)):
                continue
            if session.query(ManufacturerBarcode).filter_by(reference=record.reference).first():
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
                   any(inspect(m).attrs[k].history.has_changes() for k in ('brand', 'spec')))
    deleted = [m for m in session.deleted if isinstance(m, Material)]
    if changed or deleted:
        _guard_changes(session, changed, deleted)
