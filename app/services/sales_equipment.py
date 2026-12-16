"""Per-device sales identities and immutable outbound display values."""
from collections import Counter
import unicodedata

from db import db
from models.documents import DocumentPushLine, InOrder, InOrderItem, OutOrderItem, WorkOrder
from models.documents import SalesEquipment


def sales_equipment_scope(line):
    order = line.sales_order
    contract_id = line.contract_id or order.contract_id
    return f'contract:{contract_id}' if contract_id else f'sales:{order.id}'


def sales_equipment_box_key(box_no):
    value = unicodedata.normalize('NFC', (box_no or '').strip()).casefold()
    return value or None


def _receipt_identity(line, item_id):
    from services.stock_primitives import _acquire_order_write_lock, resolve_inventory_warehouse_id

    parent_id = db.session.query(InOrderItem.in_order_id).filter_by(id=item_id).scalar()
    if parent_id is None:
        raise ValueError('完工箱号与来源销售行不匹配')
    _, locked = _acquire_order_write_lock(InOrder, parent_id, 'completed')
    if not locked:
        raise ValueError('完工入库单已变化，请刷新后重新选择箱号')
    record = db.session.query(InOrderItem, InOrder, WorkOrder).select_from(InOrderItem).join(
        InOrder, InOrder.id == InOrderItem.in_order_id,
    ).join(WorkOrder, WorkOrder.id == InOrder.source_work_order_id).filter(
        InOrderItem.id == item_id,
        InOrderItem.material_id == line.material_id,
        InOrder.business_type == '产品入库',
        InOrder.status == 'completed',
        WorkOrder.source_sales_order_item_id == line.id,
    ).first()
    if (not record
            or record[1].customer_id not in (None, line.sales_order.customer_id)
            or record[2].source_sales_order_id not in (None, line.sales_order_id)):
        raise ValueError('完工箱号与来源销售行不匹配')
    receipt, inbound, _ = record
    receipt_warehouse = resolve_inventory_warehouse_id(inbound.warehouse)
    sales_warehouse = line.sales_order.warehouse_id or resolve_inventory_warehouse_id(line.sales_order.warehouse)
    if not receipt_warehouse or receipt_warehouse != sales_warehouse:
        raise ValueError('完工仓与实际发货仓不同，请先核实库存和调拨')
    if receipt.quantity < 1:
        raise ValueError('完工明细不足一台，请核对原入库数量')
    return receipt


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
        source = _receipt_identity(line, record.receipt_item_id) if record.receipt_item_id else None
        if source and (source.box_no or '').strip():
            source_box = source.box_no.strip()
            if box_no and box_no != source_box:
                raise ValueError('录入箱号与已核对的完工箱号不一致')
            box_no = source_box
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
        if device and device.receipt_item_id:
            if source and device.receipt_item_id != source.id:
                raise ValueError('设备已绑定其他完工明细，请先核对原登记')
            source = source or _receipt_identity(line, device.receipt_item_id)
            if (source.box_no or '').strip() and box_no != source.box_no.strip():
                raise ValueError('箱号须与原完工明细一致')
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
        if source:
            if not box_no:
                raise ValueError('合并入库的设备请逐台登记箱体编号')
            reserved = SalesEquipment.query.filter_by(receipt_item_id=source.id)
            if device.id:
                reserved = reserved.filter(SalesEquipment.id != device.id)
            if reserved.count() + 1 > source.quantity:
                raise ValueError('完工入库行可分配数量不足，请核对已登记设备及入库来源')
        if source and for_shipment:
            claimed = DocumentPushLine.query.filter_by(
                source_document_type='product_in_order', source_document_id=source.in_order_id,
                source_item_id=source.id, target_document_type='sales_out', status='active',
            )
            if draft_id is not None:
                claimed = claimed.filter(DocumentPushLine.target_document_id != draft_id)
            allocated = sum(link.pushed_quantity for link in claimed)
            current = sum(other.receipt_item_id == source.id for _, other in selected)
            if allocated + current + 1 > source.quantity:
                raise ValueError(f'完工入库数量已被其他出库单占用，请核对箱号 {box_no}')
        device.receipt_item_id = source.id if source else None
        device.box_no = box_no
        device.box_key = key
        device.name = (record.name or device.name or line.material.name).strip()
        device.spec = (record.spec or device.spec or line.material.spec or '').strip()
        db.session.add(device)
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
    source_links = {link.target_item_id: link.source_item_id for link in DocumentPushLine.query.filter_by(
        target_document_type='sales_out', target_document_id=getattr(outbound, 'id', None),
        source_document_type='product_in_order', status='active',
    ).all()}
    for item in outbound.items:
        device = devices.get(item.sales_equipment_id)
        if not device or item.quantity != 1 or device.sales_order_item_id != item.source_sales_order_item_id:
            return '逐台销售出库的每行须对应一台原销售明细设备'
        if not item.box_no or item.box_no != device.box_no:
            return '箱号与已登记设备不一致，请到逐台出库草稿核对'
        if device.receipt_item_id:
            receipt = db.session.get(InOrderItem, device.receipt_item_id)
            if not receipt or receipt.in_order.status != 'completed':
                return '来源完工入库已变化，请核对原单'
            used = db.session.query(db.func.sum(DocumentPushLine.pushed_quantity)).filter_by(
                source_document_type='product_in_order', source_item_id=receipt.id,
                target_document_type='sales_out', status='active').scalar() or 0
            if used > receipt.quantity:
                return '来源完工入库行数量不足，请核对出库草稿'
        if device.receipt_item_id != source_links.get(getattr(item, 'id', None)):
            return '逐台出库与来源完工明细不一致，请重新核对草稿'
    return ''
