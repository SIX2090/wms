"""服务端在同一事务复查身份、建档或绑定、记录审计和幂等结果。"""
import hashlib
import json
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError, OperationalError

from db import db
from models import (Material, MaterialCategory, Unit, Supplier, EnrollmentReceipt,
                    ManufacturerBarcode, ManufacturerReference)
from services.material_copy import generate_material_copy_code
from services.enrollment_lookup import _inspect, _identify
from services.scan_identity import _reference, _gtin, _ids, _catalog
from services.schneider_barcode import _normalized
from services.warehouse_validation import validate_inventory_warehouse
from core.audit import log_operation


class Enrollment(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: str = Field(pattern=r'^[A-Za-z0-9_-]{8,64}$')
    action: Literal['create', 'bind', 'unbind', 'batch']
    code: str = Field('', max_length=512)
    reference: str = Field('', max_length=100)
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
    reviewed: bool = False
    source: Literal['人工', 'OCR'] = '人工'
    selections: list[tuple[int, str, str]] = Field(default_factory=list, max_length=200)


def _bind(mid, info, actor_id, quantity=None):
    ref, key = info['reference'], info['code']
    if not key or info['bound']:
        raise ValueError('条码为空或已绑定，请重新查询')
    aliases = [key[i:] for i in range(3) if key.startswith('0' * i)]
    if Material.query.filter(Material.code.in_(aliases)).first():
        raise ValueError('条码与内部物料编码冲突，请核对')
    record = db.session.get(ManufacturerReference, ref)
    if record and record.material_id != mid:
        raise ValueError('订货号已存在')
    if not record:
        record = ManufacturerReference(material_id=mid, reference=ref, source=info['source'], created_by=actor_id)
        db.session.add(record)
        db.session.flush()
    db.session.add(ManufacturerBarcode(gtin=key, reference=ref, source=info['source'],
                                        package=info['package'], quantity=quantity, created_by=actor_id))
    log_operation('绑定原厂条码', f'{ref} · {key}', 'material', mid, commit=False)


def _batch(cmd, actor_id):
    if not cmd.selections or len(set(cmd.selections)) != len(cmd.selections):
        raise ValueError('请选择未重复的条码')
    for mid, ref, code in cmd.selections:
        info = _identify(code)
        item = db.session.get(Material, mid)
        if (not item or item.status != 'active' or info.get('reference') != ref
                or _ids(ref) != [mid] or code not in _catalog()[1].get(ref, [])):
            raise ValueError('历史档案或目录已变化，请重新核对')
        _bind(mid, info, actor_id)
    return dict(message=f'已绑定 {len(cmd.selections)} 个原厂条码')


def _create(cmd, info, actor_id):
    category = db.session.get(MaterialCategory, cmd.category_id) if cmd.category_id else None
    if not category or not category.code or not cmd.name or not cmd.unit_id or not db.session.get(Unit, cmd.unit_id):
        raise ValueError('请填写物料名称并选择有效分类和单位')
    if cmd.supplier_id and not db.session.get(Supplier, cmd.supplier_id):
        raise ValueError('供应商不存在')
    ref = info['reference']
    code = generate_material_copy_code(SimpleNamespace(category=category))
    if len(code) > 50:
        raise ValueError('生成编码超长，请核对分类编码')
    # 旧界面仍从型号栏读取订货号。额外技术描述保留在型号栏，独立身份表负责判重。
    spec = cmd.spec or ref
    if _normalized(spec) != ref:
        spec = f'{ref} ({spec})'
    if len(spec) > 100:
        raise ValueError('订货号和规格合计超过 100 字符')
    item = Material(code=code, name=cmd.name, spec=spec, brand='施耐德',
                    category_id=category.id, unit_id=cmd.unit_id, supplier_id=cmd.supplier_id,
                    storage_location=cmd.storage_location, remark=cmd.remark)
    item._enrollment_reference = ref
    db.session.add(item)
    db.session.flush()
    record = db.session.get(ManufacturerReference, ref)
    if not record:
        record = ManufacturerReference(reference=ref, material_id=item.id)
        db.session.add(record)
    if record.material_id != item.id:
        raise ValueError('订货号已有物料')
    record.created_by = actor_id
    record.source = info['source'] if info['code'] else cmd.source
    db.session.flush()
    log_operation('扫码新增物料', f'{code} · {ref}', 'material', item.id, commit=False)
    return item


def _execute(cmd, actor_id):
    if cmd.action == 'batch':
        return _batch(cmd, actor_id)
    ref = _reference(cmd.reference)
    if not ref:
        raise ValueError('请核对完整订货号')
    if cmd.action == 'unbind':
        key = _gtin(cmd.code)
        link = db.session.get(ManufacturerBarcode, key) if key else None
        record = db.session.get(ManufacturerReference, ref)
        if not link or link.reference != ref or not record or record.material_id != cmd.material_id:
            raise ValueError('绑定关系已变化')
        db.session.delete(link)
        log_operation('解绑原厂条码', f'{ref} · {key}', 'material', cmd.material_id, commit=False)
        return dict(message='已解除此条码绑定')
    warehouse, error = validate_inventory_warehouse(cmd.warehouse)
    if not cmd.warehouse or error or not warehouse:
        raise ValueError(error or '请选择仓库')
    info = _inspect(warehouse, cmd.code, ref)
    if info.get('reference') != ref:
        raise ValueError('条码与订货号不一致，请重新查询')
    if cmd.action == 'create':
        if info['state'] != 'new' and not (info['state'] == 'review' and cmd.reviewed):
            raise ValueError(info['message'])
        item = _create(cmd, info, actor_id)
    else:
        if info['state'] != 'existing' or info['items'][0]['id'] != cmd.material_id:
            raise ValueError('只能为唯一匹配的启用物料绑定')
        item = db.session.get(Material, cmd.material_id)
    if info['code'] or cmd.action == 'bind':
        _bind(item.id, info, actor_id, cmd.quantity)
    return dict(message='已新增物料' if cmd.action == 'create' else '已绑定原厂条码',
                id=item.id, code=item.code, reference=ref)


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
        db.session.add(EnrollmentReceipt(actor_id=actor_id, request_id=cmd.request_id, digest=digest,
                                         response=json.dumps(data, ensure_ascii=False)))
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
