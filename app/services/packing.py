"""只有采购链适用。行 quantity 永远是库存单位，packing 保存成交时的两套数量。"""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from db import db
from models import Material, MaterialPack, Unit, StockTransaction, PurchaseOrderItem, InOrderItem, OutOrderItem
from models.brand_barcode import MaterialBarcodeBinding
from models.master_data import ManufacturerBarcode
from services.device_quantities import check_device_quantity


def _number(value, *, positive=False, digits=2):
    try:
        num = Decimal(str(value))
        if (num.is_finite() and 0 <= num < 10**12 and (num or not positive)
                and num == num.quantize(Decimal(1).scaleb(-digits))):
            return num
    except (InvalidOperation, ValueError):
        pass
    raise ValueError(f'请核对数量、单价或比例，最多 {digits} 位小数，数量和比例须大于零')


def _unit_locked(mat, uid):
    if not mat.unit_id or mat.unit_id == uid:
        return False
    from models import (BOMItem, ProductionRequisitionItem, WorkOrderMaterial, SubcontractIssueItem,
                        SubcontractItem, SalesOrderItem, PurchaseRequestItem, WorkAlternative)
    from models.documents import ProjectBOMItem
    if WorkAlternative.query.filter(db.or_(WorkAlternative.original_id == mat.id,
                                            WorkAlternative.actual_id == mat.id)).first():
        return True
    from models import LocationInventory
    return any(cls.query.filter_by(material_id=mat.id).first() for cls in (
        BOMItem, ProjectBOMItem, SubcontractItem, SalesOrderItem, PurchaseRequestItem,
        MaterialPack, StockTransaction, PurchaseOrderItem, InOrderItem, OutOrderItem,
        ProductionRequisitionItem, WorkOrderMaterial, SubcontractIssueItem, LocationInventory))


def _pack_info(mat, pack):
    unit = db.session.get(Unit, pack.unit_id)
    if not unit or not mat.unit or mat.unit_id != pack.base_id:
        raise ValueError('基本单位或包装已变化，请核对物料档案')
    return dict(id=pack.id, unit_id=unit.id, unit=unit.name, base=mat.unit.name, material=mat.id,
                base_id=mat.unit_id, ratio=pack.ratio, purpose=pack.purpose, barcode=pack.barcode or '',
                label=f'1 {unit.name} = {pack.ratio} {mat.unit.name}')


def _packs(mat):
    return [_pack_info(mat, p) for p in MaterialPack.query.filter_by(
        material_id=mat.id, enabled=True).order_by(MaterialPack.id)]


def _configure(mat, cmd, user):
    if not mat.unit_id or mat.status != 'active':
        raise ValueError('请先保存有效物料及基本单位')
    unit = db.session.get(Unit, cmd.unit) if cmd.unit else None
    if not unit or unit.id == mat.unit_id or cmd.purpose not in ('both', 'purchase', 'receipt'):
        raise ValueError('请选择不同于基本单位的包装单位和适用业务')
    old = MaterialPack.query.filter_by(material_id=mat.id, unit_id=unit.id, enabled=True).first()
    if old:
        if cmd.rule != old.id:
            raise ValueError('包装已存在，如要调整请从原行修改')
        old.enabled, old.barcode = False, None
        db.session.flush()
        if cmd.action == 'disable':
            return
    elif cmd.rule or cmd.action == 'disable':
        raise ValueError('包装已变化，请刷新')
    ratio = _number(cmd.ratio, positive=True, digits=6)
    check_device_quantity(mat, float(ratio))
    code = cmd.barcode.strip().upper()
    if code:
        if (not re.fullmatch(r'[0-9A-Z._-]{1,64}', code) or
                Material.query.filter(db.func.upper(Material.code) == code).first() or
                MaterialPack.query.filter_by(barcode=code).first() or
                MaterialBarcodeBinding.query.filter(db.or_(MaterialBarcodeBinding.barcode.in_([code, code.zfill(14)]),
                                                          MaterialBarcodeBinding.raw_barcode == code)).first() or
                db.session.get(ManufacturerBarcode, code.zfill(14))):
            raise ValueError('包装条码格式不明或已有绑定，请核对')
    db.session.add(MaterialPack(material_id=mat.id, unit_id=unit.id, base_id=mat.unit_id,
                                ratio=format(ratio.normalize(), 'f'), purpose=cmd.purpose,
                                barcode=code or None, operator_id=user.id))


def _pack_note(item, remark=''):
    info = getattr(item, 'packing', None)
    return (f"{remark} · 原行 {info['quantity']:g} {info['unit']}（{info['label']}）".strip(' ·')
            if info else remark)


def _import_base(material, name, warnings):
    if not name:
        return True
    unit = Unit.query.filter_by(name=name).first() or Unit.query.filter_by(code=name).first()
    if material and material.unit_id:
        return bool(unit and unit.id == material.unit_id)
    if not unit:
        unit = Unit(code=name, name=name)
        db.session.add(unit)
        db.session.flush()
        warnings.append(f'自动创建单位：{name}')
    if material:
        material.unit_id = unit.id
    return True


def _print_stock_rows(target_code, order, items, fields):
    from print_display import _project
    from services.purchase_monitor import build_purchase_order_execution
    execution = build_purchase_order_execution(order) if target_code == 'purchase_order' else None
    rows = []
    for item in items or ():
        overrides = {}
        if execution is not None:
            overrides['received_quantity'] = execution.get(item.id, {}).get('completed_quantity', 0)
        if getattr(item, 'packing', None) and 'remark' in fields:
            overrides['remark'] = _pack_note(item, getattr(item, 'remark', '') or '')
        rows.append(_project(item, fields, overrides) if overrides else item)
    return rows


def _raw_pack(row):
    return row.get('pack_id') not in ('', None) or bool(row.get('pack_barcode'))


def _snapshot(mat, row, purpose, source=None, *, prices=True):
    if not _raw_pack(row):
        if row.get('packing') or row.get('pack_ratio') or row.get('business_unit'):
            raise ValueError('包装来源不明，请从有效包装清单选择')
        return None
    if purpose not in ('receipt', 'purchase', 'return'):
        raise ValueError('该业务仅支持基本单位')
    key = int(row.get('pack_id') or 0)
    barcode = str(row.get('pack_barcode') or '').strip().upper()
    if source is not None or purpose == 'return':
        info = getattr(source, 'packing', None)
        if not info or info['id'] != key or info['material'] != mat.id or info['base_id'] != mat.unit_id:
            raise ValueError('请按原单行的包装办理')
        price = info['price']
    else:
        pack = db.session.get(MaterialPack, key)
        if (not pack or not pack.enabled or pack.material_id != mat.id
                or pack.purpose not in ('both', purpose)):
            raise ValueError('包装已停用、与物料不符或不适用于当前业务，请重新选择')
        info = _pack_info(mat, pack)
        price = row.get('price') if prices else None
        if price in (None, ''):
            price = (Decimal(str(mat.price or 0)) * Decimal(info['ratio'])).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP)
    if barcode and barcode != info['barcode']:
        raise ValueError('扫描的包装与选择不符')
    if str(row.get('pack_ratio', info['ratio'])) != info['ratio']:
        raise ValueError('包装比例不符')
    qty = _number(row.get('quantity'), positive=True)
    base = _number(qty * Decimal(info['ratio']), positive=True)
    check_device_quantity(mat, float(base))
    price = _number(price)
    amount = (qty * price).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return dict(info, quantity=float(qty), base_quantity=float(base), price=float(price), amount=float(amount),
                source_line=source.id if source else None)


def _fields(snapshot, price, amount):
    if snapshot:
        price = float(Decimal(str(snapshot['price'])) / Decimal(snapshot['ratio']))
        amount = snapshot['amount']
    return dict(packing=snapshot, price=price, amount=amount)


def _child(item, quantity, price, amount):
    info = item.packing
    if not info:
        return _fields(None, price, amount)
    qty = Decimal(str(quantity)) / Decimal(info['ratio'])
    if qty != qty.quantize(Decimal('0.01')):
        # 来源单分拆到基本量，保留原价分母。累计分摊到最后一行时金额回到整行金额。
        before = Decimal(str(item.received_quantity or 0))
        after = before + Decimal(str(quantity))
        rate = Decimal(str(info['price'])) / Decimal(info['ratio'])
        amount = ((after * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                  - (before * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
        snapshot = dict(info, source_line=item.id, quantity=quantity, unit=info['base'],
                        base_quantity=quantity, split_base=True, amount=float(amount))
        return _fields(snapshot, price, amount)
    snapshot = _snapshot(item.material, dict(pack_id=info['id'], quantity=qty), 'receipt', item)
    return _fields(snapshot, price, amount)


def _prepare_push(item, row):
    if _raw_pack(row):
        row['quantity'] = _snapshot(item.material, row, 'receipt', item)['base_quantity']


def _prepare_stock(mat, row, purpose, prices):
    source_id = row.get('source_in_order_item_id' if purpose == 'return' else 'source_purchase_order_item_id')
    kind = InOrderItem if purpose == 'return' else PurchaseOrderItem
    source = db.session.get(kind, int(source_id)) if source_id and _raw_pack(row) else None
    info = _snapshot(mat, row, purpose, source, prices=prices)
    if info:
        row.update(quantity=info['base_quantity'], price=_fields(info, 0, 0)['price'])
    return info
