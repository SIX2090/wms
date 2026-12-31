"""扫码识别只读服务。目录规格仅用于提示人工核对，不作为身份。"""
import re
from collections import defaultdict

from db import db
from models import Material, MaterialCategory, Unit, ManufacturerBarcode
from services.scan_identity import (_catalog, _gtin, _ids, _reference, _candidates,
                                    _extract_reference)
from services.schneider_barcode import cvs_model, _normalized, normalize_gtin
from services.stock_primitives import get_warehouse_stock_quantities


def _identify(code='', reference=''):
    key = _gtin(code)
    ref = _reference(reference)
    if code and not key:
        return dict(state='unknown', message='请扫描商品码，批次、序列号和防伪码不能建档')
    bound = db.session.get(ManufacturerBarcode, key) if key else None
    if bound:
        return dict(reference=bound.reference, code=key, package=bound.package, quantity=bound.quantity,
                    bound=True, source='已绑定', model='')
    catalog, reverse = _catalog()
    if key:
        entry = catalog.get(key)
        if not entry:
            reason = '目录存在冲突' if key in catalog else '目录未收录' if catalog else '条码目录不可用'
            return dict(state='unknown', message=reason + '，请拍摄标签或手工核对订货号')
        ref, model, package = entry
        return dict(reference=_normalized(ref), code=key, model=model, package=package,
                    bound=False, source='目录')
    if not ref:
        return dict(state='unknown', message='请输入完整原厂订货号')
    keys = reverse.get(ref, [])
    model = next((catalog[k][1] for k in keys if catalog[k][1]), '')
    return dict(reference=ref, code='', model=model, package='', bound=False,
                source='目录' if keys else '人工')


def _items(ids, warehouse):
    if not ids:
        return []
    stocks = get_warehouse_stock_quantities(warehouse)
    rows = Material.query.filter(Material.id.in_(ids)).order_by(Material.code).all()
    return [dict(id=m.id, code=m.code, name=m.name, spec=m.spec or '', brand=m.brand,
                 unit=m.unit.name if m.unit else '', stock=stocks.get(m.id, 0),
                 active=m.status == 'active') for m in rows]


def _inspect(warehouse, code='', reference=''):
    result = _identify(code, reference)
    if result.get('state') == 'unknown':
        return result
    ref = result['reference']
    ids = _ids(ref)
    result['items'] = _items(ids, warehouse)
    if len(ids) > 1:
        return dict(result, state='duplicate', message='同一订货号已有多条物料档案，请勿重复建档')
    if ids:
        if not result['items'][0]['active']:
            return dict(result, state='inactive', message='物料已停用，请勿重复建档')
        return dict(result, state='existing', message='该物料已建档')
    if result['bound']:
        return dict(result, state='unknown', message='条码绑定异常，请核对原档案')
    sig = cvs_model(result['model'])
    possible = [mid for mid, spec, explicit in _candidates(db.session)
                if sig and not explicit and cvs_model(spec) == sig]
    if possible:
        result['items'] = _items(possible, warehouse)
    if sig:
        result['name'] = '塑壳断路器'
        category = MaterialCategory.query.filter(MaterialCategory.name.in_(['塑壳断路器', '断路器'])).order_by(
            MaterialCategory.name.desc()).first()
        unit = Unit.query.filter(Unit.name.in_(['个', '只', '台'])).order_by(Unit.id).first()
        result.update(category_id=category.id if category else None, unit_id=unit.id if unit else None)
    return dict(result, state='review' if possible else 'new',
                message='发现相似旧档，请先核对' if possible else '未找到同订货号，请核对后建档')


def _history():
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
    rows = []
    for mid, ref in entries:
        material = materials[mid]
        codes = reverse.get(ref, [])
        state = ('duplicate' if len(refs[ref]) > 1 else 'unknown' if not ref else
                 'unique' if codes and material.status == 'active' else 'review')
        rows.append(dict(id=mid, code=material.code, name=material.name, spec=material.spec or '',
                         reference=ref, state=state, codes=codes,
                         pending=[c for c in codes if c not in existing]))
    return rows


def resolve_schneider_barcode(code):
    """调用方先查内部编码。返回 (物料或 None, 提示)，空提示表示普通关键词。"""
    if not re.fullmatch(r'[0-9]{12,14}', code or ''):
        return None, ''
    key = normalize_gtin(code)
    if not key:
        return None, '商品条码校验失败，请重扫外盒商品码'
    info = _identify(key)
    if not info.get('reference'):
        return None, info['message']
    reference = info['reference']
    note = f"施耐德订货号 {reference}（{info['package']}）"
    if info['model']:
        note += ' · 目录规格 ' + info['model']
    ids = _ids(reference)
    if len(ids) > 1:
        return None, note + '，同一订货号已有多条物料档案，请勿重复建档'
    if not ids:
        return None, note + '，旧档未匹配到该订货号，请核对后再建档'
    item = Material.query.filter_by(id=ids[0]).first()
    if item.status != 'active':
        return None, note + '，对应物料已停用，请勿重复建档'
    return item, note
