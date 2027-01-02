# -*- coding: utf-8 -*-
"""服务端在同一事务复查全品牌身份、建档或绑定、记录审计和幂等结果。"""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError, OperationalError

from core.audit import log_operation
from db import db
from models import (
    BrandBarcodeConflict, BrandCatalogImportLog, EnrollmentReceipt,
    ManufacturerBarcode, ManufacturerReference, Material,
    MaterialBarcodeBinding, MaterialBrandIdentity, MaterialCategory,
    Supplier, Unit,
)
from services.barcode_parser import parse_barcode_payload
from services.brand_registry import (
    _brand_table_ready, ensure_default_brands, get_brand_by_code, resolve_brand,
)
from services.brand_rules import extract_brand_identity, normalize_brand_token
from services.enrollment_lookup import _identify, _inspect, _identity_conflict
from services.material_merge_guard import detect_material_merge_critical_conflicts
from services.material_copy import generate_material_copy_code
from services.scan_identity import _catalog, _gtin, _ids, _reference
from services.schneider_barcode import _normalized
from services.warehouse_validation import validate_inventory_warehouse


class Enrollment(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: str = Field(pattern=r'^[A-Za-z0-9_-]{8,64}$')
    action: Literal['create', 'bind', 'unbind', 'batch', 'report_pending']
    code: str = Field('', max_length=512)
    reference: str = Field('', max_length=160)
    brand: str = Field('', max_length=80)
    model: str = Field('', max_length=160)
    warehouse: str = Field('', max_length=100)
    material_id: int | None = Field(None, gt=0)
    name: str = Field('', max_length=100)
    spec: str = Field('', max_length=100)
    category_id: int | None = Field(None, gt=0)
    unit_id: int | None = Field(None, gt=0)
    supplier_id: int | None = Field(None, gt=0)
    storage_location: str = Field('', max_length=100)
    remark: str = Field('', max_length=500)
    quantity: int | None = Field(None, gt=0, le=1000000, strict=True)
    package_type: str = Field('', max_length=32)
    reviewed: bool = False
    source: Literal['人工', 'OCR', 'AI', '条码', '目录'] = '人工'
    selections: list[tuple[int, str, str]] = Field(default_factory=list, max_length=200)


def _sync_multi_brand_identity(mid: int, brand, identity_type: str, norm_val: str,
                               order_code: str, full_model: str, source: str, actor_id: int):
    if not _brand_table_ready() or not getattr(brand, 'id', None):
        return None
    ident = MaterialBrandIdentity.query.filter_by(
        brand_id=brand.id, identity_type=identity_type, normalized_value=norm_val
    ).first()
    if ident and ident.material_id != mid:
        raise ValueError(f'{brand.name} 标识 {norm_val} 已被其他物料占用')
    if not ident:
        ident = MaterialBrandIdentity(
            material_id=mid,
            brand_id=brand.id,
            identity_type=identity_type,
            identity_value=order_code or full_model or norm_val,
            normalized_value=norm_val,
            order_code=order_code[:100],
            full_model=full_model[:160],
            recognition_source=source[:32],
            confirm_status='confirmed',
            created_by=actor_id,
        )
        db.session.add(ident)
        db.session.flush()
    return ident


def _bind(mid, info, actor_id, quantity=None, raw_code='', package_override=''):
    ref, key = info.get('reference', ''), info.get('code', '')
    if not key or info.get('bound'):
        raise ValueError('条码为空或已绑定，请重新查询')
    original = db.session.get(Material, mid)
    recognized = SimpleNamespace(code='条码', brand=info.get('brand_name'),
                                 name=info.get('product_name', ''), spec=info.get('model') or ref)
    if not original or detect_material_merge_critical_conflicts(original, recognized):
        raise ValueError('条码与原档品牌或型号不一致，请核对产品')
    if key.isdigit():
        aliases = [key[i:] for i in range(3) if key.startswith('0' * i)]
    else:
        aliases = [key]
    if Material.query.filter(Material.code.in_(aliases)).first():
        raise ValueError('条码与内部物料编码冲突，请核对')

    bcode = info.get('brand_code') or 'schneider'
    brand = get_brand_by_code(bcode)
    id_type = info.get('identity_type') or ('order_code' if bcode == 'schneider' else 'full_model')
    pkg = package_override or info.get('package') or '单品'
    btype = info.get('barcode_type') or ('GTIN-14' if key.isdigit() else 'VendorCustom')

    # 1. 施耐德兼容维护原表 ManufacturerReference + ManufacturerBarcode
    if bcode == 'schneider' and id_type == 'order_code':
        record = db.session.get(ManufacturerReference, ref)
        if record and record.material_id != mid:
            raise ValueError('订货号已存在')
        if not record:
            record = ManufacturerReference(material_id=mid, reference=ref, source=info.get('source', '人工')[:20], created_by=actor_id)
            db.session.add(record)
            db.session.flush()
        if key.isdigit() and len(key) == 14:
            if db.session.get(ManufacturerBarcode, key):
                raise ValueError('该条码已绑定，请重新查询')
            db.session.add(ManufacturerBarcode(
                gtin=key, reference=ref, source=info.get('source', '人工')[:20],
                package=pkg[:24], quantity=quantity, created_by=actor_id,
            ))

    # 2. 多品牌通用表 MaterialBrandIdentity + MaterialBarcodeBinding
    if _brand_table_ready() and brand and getattr(brand, 'id', None):
        if MaterialBarcodeBinding.query.filter_by(barcode=key).first():
            raise ValueError('该条码已绑定其他物料，禁止重复绑定')
        ident = _sync_multi_brand_identity(
            mid, brand, id_type, ref,
            info.get('order_code') or (ref if id_type == 'order_code' else ''),
            info.get('model') or ref,
            info.get('source', '条码'), actor_id,
        )
        db.session.add(MaterialBarcodeBinding(
            barcode=key,
            raw_barcode=key if key.startswith('MITSUBISHI:GC:') else (raw_code or key)[:512],
            barcode_type=btype[:32],
            brand_id=brand.id,
            material_id=mid,
            identity_id=ident.id if ident else None,
            order_code=(info.get('order_code') or (ref if id_type == 'order_code' else ''))[:100],
            full_model=(info.get('model') or ref)[:160],
            package_type=pkg[:32],
            package_qty=quantity,
            catalog_source=(info.get('catalog_source') or info.get('source') or '人工')[:64],
            recognition_source=(info.get('source') or '条码')[:32],
            confirm_status='confirmed',
            created_by=actor_id,
        ))
        db.session.add(BrandCatalogImportLog(
            brand_id=brand.id, action='bind_barcode', source_name=f'{brand.name} · {ref}',
            total_rows=1, inserted_rows=1,
            report_json=json.dumps({'material_id': mid, 'barcode': key, 'package': pkg}, ensure_ascii=False),
            actor_id=actor_id,
        ))

    log_operation('绑定原厂条码', f'{brand.name if brand else ""} {ref} · {key}', 'material', mid, commit=False)


def _batch(cmd, actor_id):
    if not cmd.selections or len(set(cmd.selections)) != len(cmd.selections):
        raise ValueError('请选择未重复的条码')
    for mid, ref, code in cmd.selections:
        info = _identify(code)
        item = db.session.get(Material, mid)
        if (not item or item.status != 'active' or info.get('reference') != ref
                or _ids(ref) != [mid] or code not in _catalog()[1].get(ref, [])):
            raise ValueError('历史档案或目录已变化，请重新核对')
        _bind(mid, info, actor_id, raw_code=code)
    return dict(message=f'已绑定 {len(cmd.selections)} 个原厂条码')


def _create(cmd, info, actor_id):
    category = db.session.get(MaterialCategory, cmd.category_id) if cmd.category_id else None
    if not category or not category.code or not cmd.name or not cmd.unit_id or not db.session.get(Unit, cmd.unit_id):
        raise ValueError('请填写物料名称并选择有效分类和单位')
    if cmd.supplier_id and not db.session.get(Supplier, cmd.supplier_id):
        raise ValueError('供应商不存在')

    bcode = info.get('brand_code') or 'schneider'
    brand = get_brand_by_code(bcode)
    brand_name = brand.name if brand else (info.get('brand_name') or '施耐德')
    ref = info['reference']
    id_type = info.get('identity_type') or ('order_code' if bcode == 'schneider' else 'full_model')

    code = generate_material_copy_code(SimpleNamespace(category=category))
    if len(code) > 50:
        raise ValueError('生成编码超长，请核对分类编码')

    # 规格栏保持兼容：施耐德保留原订货号写法，其他品牌优先保留完整型号/规格
    if bcode == 'schneider':
        spec = cmd.spec or ref
        if _normalized(spec) != ref:
            spec = f'{ref} ({spec})'
    else:
        spec = cmd.spec or cmd.model or info.get('model') or ref
    if len(spec) > 100:
        raise ValueError('订货号和规格合计超过 100 字符')

    # 严格保证初始库存为 0，绝不自动入库或增加库存
    item = Material(
        code=code, name=cmd.name, spec=spec, brand=brand_name,
        category_id=category.id, unit_id=cmd.unit_id, supplier_id=cmd.supplier_id,
        storage_location=cmd.storage_location, remark=cmd.remark, stock=0,
    )
    if bcode == 'schneider':
        item._enrollment_reference = ref
    else:
        item._enrollment_identity = (id_type, ref, info.get('order_code') or info.get('model') or ref)

    db.session.add(item)
    db.session.flush()

    if bcode == 'schneider' and id_type == 'order_code':
        record = db.session.get(ManufacturerReference, ref)
        if not record:
            record = ManufacturerReference(reference=ref, material_id=item.id)
            db.session.add(record)
        if record.material_id != item.id:
            raise ValueError('订货号已有物料')
        record.created_by = actor_id
        record.source = (info['source'] if info.get('code') else cmd.source)[:20]
        db.session.flush()

    if _brand_table_ready() and brand and getattr(brand, 'id', None):
        _sync_multi_brand_identity(
            item.id, brand, id_type, ref,
            info.get('order_code') or (ref if id_type == 'order_code' else ''),
            info.get('model') or spec,
            (info['source'] if info.get('code') else cmd.source),
            actor_id,
        )

    log_operation('扫码新增物料', f'{code} · {brand_name} · {ref}', 'material', item.id, commit=False)
    return item


def _unbind(cmd, actor_id):
    parsed = parse_barcode_payload(cmd.code)
    key = parsed.gtin14 or parsed.barcode_key or _gtin(cmd.code)
    if not key:
        raise ValueError('条码无效，无法解除绑定')
    removed = False

    if _brand_table_ready():
        mb = MaterialBarcodeBinding.query.filter_by(barcode=key).first()
        if mb:
            if cmd.material_id and mb.material_id != cmd.material_id:
                raise ValueError('绑定关系已变化')
            bid = mb.brand_id
            mid = mb.material_id
            db.session.delete(mb)
            db.session.add(BrandCatalogImportLog(
                brand_id=bid, action='unbind_barcode', source_name=key,
                total_rows=1, updated_rows=1,
                report_json=json.dumps({'material_id': mid, 'barcode': key}, ensure_ascii=False),
                actor_id=actor_id,
            ))
            removed = True

    legacy_key = _gtin(cmd.code)
    if legacy_key:
        link = db.session.get(ManufacturerBarcode, legacy_key)
        if link:
            ref = _reference(cmd.reference) or link.reference
            record = db.session.get(ManufacturerReference, ref)
            if link.reference != ref or not record or (cmd.material_id and record.material_id != cmd.material_id):
                raise ValueError('绑定关系已变化')
            db.session.delete(link)
            removed = True

    if not removed:
        raise ValueError('绑定关系已变化或不存在')
    log_operation('解绑原厂条码', f'{cmd.reference or ""} · {key}', 'material', cmd.material_id, commit=False)
    return dict(message='已解除此条码绑定')


def _report_pending(cmd, actor_id):
    """把资料不完整或暂无法识别的扫码登记到电脑端「待确认物料」集中处理。"""
    if not _brand_table_ready():
        raise ValueError('待确认队列尚未初始化')
    brand, _ = resolve_brand(cmd.brand) if cmd.brand else (None, 'none')
    db.session.add(BrandBarcodeConflict(
        conflict_type='incomplete_spec',
        brand_id=getattr(brand, 'id', None),
        barcode=(cmd.code or '')[:128],
        order_code=(cmd.reference or '')[:100],
        full_model=(cmd.model or cmd.spec or '')[:160],
        payload_json=json.dumps(dict(
            brand_input=cmd.brand, name=cmd.name, remark=cmd.remark, source=cmd.source,
        ), ensure_ascii=False),
        created_by=actor_id,
    ))
    log_operation('登记待确认物料', f'{cmd.brand} · {cmd.code or cmd.model or cmd.reference}', 'brand_barcode', None, commit=False)
    return dict(message='已提交到电脑端「待确认物料」队列，请后续补充核对')


def _execute(cmd, actor_id):
    ensure_default_brands(commit=False)
    if cmd.action == 'batch':
        return _batch(cmd, actor_id)
    if cmd.warehouse:  # 兼容旧版请求，拒绝无效参数，不参与物料判定。
        warehouse, error = validate_inventory_warehouse(cmd.warehouse)
        if error or not warehouse:
            raise ValueError(error or '仓库无效')
    if cmd.action == 'unbind':
        return _unbind(cmd, actor_id)
    if cmd.action == 'report_pending':
        return _report_pending(cmd, actor_id)

    info = _inspect(cmd.code, cmd.reference, brand=cmd.brand, model=cmd.model)
    if info.get('state') in ('unknown', 'incomplete', 'conflict'):
        raise ValueError(info.get('message') or '产品资料不完整或未识别，暂不能保存')
    conflict = _identity_conflict(info, brand=cmd.brand, model=cmd.model,
                                  reference=cmd.reference, spec=cmd.spec, name=cmd.name)
    if conflict:
        raise ValueError(conflict)

    if cmd.action == 'create':
        if info['state'] != 'new' and not (info['state'] == 'review' and cmd.reviewed):
            raise ValueError(info['message'])
        item = _create(cmd, info, actor_id)
    else:
        if info['state'] != 'existing' or info['items'][0]['id'] != cmd.material_id:
            raise ValueError('只能为唯一匹配的启用物料绑定')
        if info.get('candidate_only') and not cmd.reviewed:
            raise ValueError('当前条码/G/C 尚未经最终实物验证，请人工核对确认后再绑定')
        item = db.session.get(Material, cmd.material_id)

    # 未验证的候选条码/G/C 建档时不自动写入正式绑定库，必须经单独人工核对确认
    should_bind = (cmd.action == 'bind') or (bool(info.get('code')) and not info.get('candidate_only'))
    if should_bind:
        _bind(item.id, info, actor_id, cmd.quantity, raw_code=cmd.code, package_override=cmd.package_type)

    return dict(
        message='已新增物料' if cmd.action == 'create' else '已绑定原厂条码',
        id=item.id,
        code=item.code,
        brand=info.get('brand_name', ''),
        reference=info['reference'],
    )


def _save(cmd, actor_id):
    digest = hashlib.sha256(cmd.model_dump_json().encode()).hexdigest()
    key = (actor_id, cmd.request_id)
    previous = db.session.get(EnrollmentReceipt, key)
    if previous:
        if digest != previous.digest:
            raise ValueError('请求标识已用于其他内容，请重新查询')
        return json.loads(previous.response)
    try:
        data = _execute(cmd, actor_id)
        db.session.add(EnrollmentReceipt(
            actor_id=actor_id, request_id=cmd.request_id, digest=digest,
            response=json.dumps(data, ensure_ascii=False),
        ))
        db.session.commit()
    except (IntegrityError, OperationalError) as exc:
        db.session.rollback()
        previous = db.session.get(EnrollmentReceipt, key)
        if previous and previous.digest == digest:
            return json.loads(previous.response)
        raise ValueError('并发更新或编码冲突，请重新查询后核对') from exc
    if cmd.action == 'create':
        from services.options_cache import invalidate_options_pool
        invalidate_options_pool('material')
    return data
