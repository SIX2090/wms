"""Per-device sales identities and immutable outbound display values."""
from collections import Counter
import unicodedata

from db import db
from models.documents import InOrder, InOrderItem, OutOrderItem, WorkOrder
from models.sales_equipment import SalesEquipment


def sales_equipment_scope(line):
    order = line.sales_order
    contract_id = line.contract_id or order.contract_id
    return f'contract:{contract_id}' if contract_id else f'sales:{order.id}'


def sales_equipment_box_key(box_no):
    value = unicodedata.normalize('NFC', (box_no or '').strip()).casefold()
    return value or None


def _receipt_identity(line, item_id):
    record = db.session.query(InOrderItem, InOrder, WorkOrder).join(InOrder).join(
        WorkOrder, WorkOrder.id == InOrder.source_work_order_id,
    ).filter(
        InOrderItem.id == item_id,
        InOrderItem.material_id == line.material_id,
        InOrder.business_type == '产品入库',
        InOrder.status == 'completed',
        WorkOrder.source_sales_order_item_id == line.id,
    ).first()
    if (not record or not (record[0].box_no or '').strip()
            or record[1].customer_id not in (None, line.sales_order.customer_id)
            or record[2].source_sales_order_id not in (None, line.sales_order_id)):
        raise ValueError('完工箱号与来源销售行不匹配')
    if record[1].warehouse != line.sales_order.warehouse:
        raise ValueError('完工仓与实际发货仓不同，请先核实库存和调拨')
    return record[0].box_no


def save_sales_equipment(order, submitted, *, for_shipment=False, draft_id=None):
    """Stage prepared devices or bind a selected shipment to the exact device."""
    lines = {item.id: item for item in order.items}
    counts = Counter(dict(db.session.query(
        SalesEquipment.sales_order_item_id, db.func.count(SalesEquipment.id),
    ).filter(SalesEquipment.sales_order_item_id.in_(lines)).group_by(SalesEquipment.sales_order_item_id).all()))
    seen = set()
    selected = []
    for record in submitted:
        line = lines.get(record.line_id)
        if not line or not line.material:
            raise ValueError('设备必须关联本销售订单的真实明细行')
        scope = sales_equipment_scope(line)
        box_no = (record.box_no or '').strip()
        if record.receipt_item_id:
            source = _receipt_identity(line, record.receipt_item_id)
            if box_no and box_no != source:
                raise ValueError('录入箱号与已核对的完工箱号不一致')
            box_no = source
        device = db.session.get(SalesEquipment, record.id) if record.id else None
        if record.id and (not device or device.sales_order_item_id != line.id):
            raise ValueError('设备不属于此销售明细')
        if not box_no and device:
            box_no = device.box_no
        key = sales_equipment_box_key(box_no)
        if for_shipment and not key:
            raise ValueError(f'销售行 {line.id} 请填写箱体编号')
        if key and (scope, key) in seen:
            raise ValueError(f'本批箱号 {box_no} 重复')
        if key:
            seen.add((scope, key))
        if key:
            known = SalesEquipment.query.filter_by(scope_key=scope, box_key=key).first()
            if known and (known.sales_order_item_id != line.id or (device and known.id != device.id)):
                raise ValueError(f'箱号 {box_no} 已归属其他设备')
            device = device or known
        if device:
            if device.scope_key != scope:
                raise ValueError('设备的合同工程归属已变化，请重新核对')
            existing = OutOrderItem.query.filter_by(sales_equipment_id=device.id).first()
            if existing and existing.out_order_id != draft_id:
                raise ValueError(f'箱号 {box_no or device.box_no} 已绑定销售出库，请检查原单据')
        else:
            counts[line.id] += 1
            if counts[line.id] > line.quantity:
                raise ValueError(f'销售行 {line.id} 逐台设备数量超过订购数量')
            device = SalesEquipment(sales_order_item_id=line.id, scope_key=scope)
            db.session.add(device)
        device.box_no = box_no
        device.box_key = key
        device.name = (record.name or device.name or line.material.name).strip()
        device.spec = (record.spec or device.spec or line.material.spec or '').strip()
        db.session.flush()
        if any(device.id == current.id for _, current in selected):
            raise ValueError('同一设备不能重复选择')
        selected.append((line, device))
    return selected


def shipment_device_counts(selections):
    return dict(Counter(line.id for line, _device in selections))


def stamp_device_on_outbound(item, device):
    item.sales_equipment_id = device.id
    item.box_no = device.box_no
    item.equipment_name = device.name
    item.equipment_spec = device.spec


def validate_equipment_outbound(outbound):
    ids = [getattr(item, 'sales_equipment_id', None) for item in outbound.items]
    if not any(ids):
        return ''
    devices = {device.id: device for device in SalesEquipment.query.filter(SalesEquipment.id.in_(ids)).all()}
    for item in outbound.items:
        device = devices.get(item.sales_equipment_id)
        if not device or item.quantity != 1 or device.sales_order_item_id != item.source_sales_order_item_id:
            return '逐台销售出库的每行须对应一台原销售明细设备'
        if not item.box_no or item.box_no != device.box_no:
            return '箱号与已登记设备不一致，请到逐台出库草稿核对'
    return ''
