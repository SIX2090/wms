"""Sales device preparation and selected cabinet dispatch."""
from collections import defaultdict
from uuid import uuid4

from flask import jsonify, render_template, request, url_for
from flask_login import current_user, login_required
from pydantic import BaseModel, Field, PositiveInt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from db import db
from models.documents import DocumentPushLine, InOrder, InOrderItem, OutOrder, OutOrderItem, SalesOrder, WorkOrder
from models.documents import SalesEquipment
from services.document_stock_audit import stage_order_audit
from services.sales_equipment import save_sales_equipment, shipment_device_counts, stamp_device_on_outbound
from services.document_result_links import _related_marker
from services.incoming_links import _outbound_open_url
from services.web_document_idempotency import stage_document_response, web_document_command_idempotent

from services.document_detail import (
    _release_document_push_lines, find_pending_sales_outbound_by_source_line,
)
from services.document_line_values import resolve_item_contract
from services.sales_dispatch import build_sales_outbound_draft, sales_outbound_remaining_check
from services.stock_primitives import _acquire_order_write_lock
from services.warehouse_validation import validate_sales_warehouse
from utils import recalculate_order_total, round_money_product


class EquipmentInput(BaseModel):
    line_id: PositiveInt
    id: PositiveInt | None = None
    receipt_item_id: PositiveInt | None = None
    box_no: str = Field(default='', max_length=100)
    name: str = Field(default='', max_length=100)
    spec: str = Field(default='', max_length=100)


class EquipmentListInput(BaseModel):
    devices: list[EquipmentInput] = Field(min_length=1)


class EquipmentRemoveInput(BaseModel):
    id: PositiveInt


def _error(message, status=400, **additional):
    return jsonify(status='error', msg=message, **additional), status


def _device_data(device):
    return dict(id=device.id, line_id=device.sales_order_item_id, name=device.name,
                spec=device.spec, box_no=device.box_no, receipt_item_id=device.receipt_item_id)


def _apply_devices_to_draft(outbound, selected):

    _release_document_push_lines('sales_out', outbound.id, '更新逐台出库草稿')
    request_id = uuid4().hex
    for row in list(outbound.items):
        db.session.delete(row)
    db.session.flush()
    for line, device in selected:
        contract_id, contract_no, project_name = resolve_item_contract(line.sales_order, source_purchase_order_item=line)
        row = OutOrderItem(
            out_order_id=outbound.id, material_id=line.material_id, source_sales_order_item_id=line.id,
            quantity=1, price=line.price, amount=round_money_product(1, line.price or 0),
            contract_id=contract_id, contract_no=contract_no, project_name=project_name,
        )
        stamp_device_on_outbound(row, device)
        db.session.add(row)
        if device.receipt_item_id:
            receipt = db.session.get(InOrderItem, device.receipt_item_id)
            db.session.flush()
            db.session.add(DocumentPushLine(
                source_document_type='product_in_order', source_document_id=receipt.in_order_id,
                source_document_no=receipt.in_order.order_no, source_item_id=receipt.id,
                target_document_type='sales_out', target_document_id=outbound.id,
                target_document_no=outbound.order_no, target_item_id=row.id, pushed_quantity=1,
                request_id=f'{request_id}-{device.id}', created_by=current_user.id,
            ))
    db.session.flush()
    db.session.expire(outbound, ['items'])
    recalculate_order_total(outbound)


# no-test:reason=操作由销售设备批量登记及逐台出库 HTTP 回归覆盖
def register_sales_equipment_routes(app):
    from utils import require_role

    @app.route('/sales/<int:id>/equipment')
    @require_role('warehouse', 'sales')
    @login_required
    def sales_equipment_page(id):

        order = SalesOrder.query.get_or_404(id)
        lines = {line.id: dict(id=line.id, code=line.material.code if line.material else '',
                               name=line.material.name if line.material else '', quantity=line.quantity,
                               shipped=line.shipped_quantity or 0) for line in order.items}
        prepared = SalesEquipment.query.filter(SalesEquipment.sales_order_item_id.in_(lines)).order_by(
            SalesEquipment.id,
        ).all()
        dispatch_rows = {row.sales_equipment_id: row for row in OutOrderItem.query.options(joinedload(OutOrderItem.out_order)).filter(
            OutOrderItem.sales_equipment_id.in_([device.id for device in prepared]),
        ).all()}
        receipts = db.session.query(InOrderItem, WorkOrder.source_sales_order_item_id, InOrder.order_no).join(
            InOrder, InOrderItem.in_order_id == InOrder.id,
        ).join(WorkOrder, InOrder.source_work_order_id == WorkOrder.id).filter(
            WorkOrder.source_sales_order_item_id.in_(lines), InOrder.status == 'completed',
            InOrder.business_type == '产品入库', InOrder.warehouse == order.warehouse,
            InOrderItem.material_id == WorkOrder.material_id, InOrderItem.quantity >= 1,
            db.or_(InOrder.customer_id.is_(None), InOrder.customer_id == order.customer_id),
        ).order_by(InOrder.id.desc(), InOrderItem.id).all()
        draft = find_pending_sales_outbound_by_source_line(order)
        from collections import Counter
        registered = Counter(device.receipt_item_id for device in prepared)
        preferred_receipt = request.args.get('from_product_receipt', type=int)
        return render_template('sales_equipment.html', related_marker=_related_marker, order=order, lines=list(lines.values()),
                               draft=draft, prepared=[dict(
                                   **_device_data(device),
                                   used=device.id in dispatch_rows and (not draft or dispatch_rows[device.id].out_order_id != draft.id),
                                   in_draft=bool(draft and device.id in dispatch_rows and dispatch_rows[device.id].out_order_id == draft.id),
                                   shipped=bool(device.id in dispatch_rows and dispatch_rows[device.id].out_order.status == 'completed'),
                                   outbound_id=dispatch_rows[device.id].out_order_id if device.id in dispatch_rows else None,
                               ) for device in prepared], receipts=[dict(
                                   id=item.id, line_id=line_id, box_no=item.box_no or '', order_no=number,
                                   remaining=item.quantity - registered[item.id],
                                   preferred=item.in_order_id == preferred_receipt,
                               ) for item, line_id, number in receipts
                                  if ((not (item.box_no or '').strip() and registered[item.id] < item.quantity)
                                      or ((item.box_no or '').strip() and not any(
                                          device.receipt_item_id == item.id and device.id in dispatch_rows
                                          for device in prepared)))])

    @app.route('/sales/<int:id>/equipment/save', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    @web_document_command_idempotent
    def save_sales_equipment_list(id):
        from pydantic import ValidationError

        try:
            payload = EquipmentListInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError as error:
            return _error(str(error))
        order, locked = _acquire_order_write_lock(SalesOrder, id, ('draft', 'confirmed'))
        if not locked or order.shipment_status in ('closed', 'shipped'):
            return _error('销售订单当前不可登记设备', 409)
        try:
            rows = save_sales_equipment(order, payload.devices)
            stage_order_audit('save_sales_equipment', order, new={'devices': [device.id for _, device in rows]})
            result = dict(status='success', msg=f'已登记 {len(rows)} 台设备')
            stage_document_response(result)
            db.session.commit()
        except ValueError as error:
            db.session.rollback()
            return _error(str(error), 409)
        except IntegrityError:
            db.session.rollback()
            return _error('箱体编号已登记，请刷新核对', 409)
        return jsonify(result)

    @app.route('/sales/<int:id>/equipment/draft', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    @web_document_command_idempotent
    def create_sales_equipment_draft(id):
        from pydantic import ValidationError
        from services.sales_dispatch import _sales_push_shortages

        try:
            payload = EquipmentListInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError as error:
            return _error(str(error))
        order, locked = _acquire_order_write_lock(SalesOrder, id, 'confirmed')
        if not locked or order.shipment_status in ('shipped', 'closed'):
            return _error('销售订单当前不可下推出库', 409)
        warehouse, error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
        if error:
            db.session.rollback()
            return _error(error)
        pending = find_pending_sales_outbound_by_source_line(order)
        if pending and (pending.source_sales_order_id != order.id
                        or not all(row.sales_equipment_id for row in pending.items)):
            original_url = _outbound_open_url(pending)
            db.session.rollback()
            return _error('本订单已有普通或跨单出库草稿，请先处理原草稿', 409, url=original_url)
        if pending:
            pending, locked = _acquire_order_write_lock(OutOrder, pending.id, 'pending')
            order = db.session.get(SalesOrder, id, populate_existing=True)
            if not locked or not order or order.status != 'confirmed' or order.shipment_status in ('shipped', 'closed'):
                db.session.rollback()
                return _error('出库草稿或销售订单已变化，请刷新后重试', 409)
        try:
            selected = save_sales_equipment(order, payload.devices, for_shipment=True,
                                            draft_id=pending.id if pending else None)
            counts = shipment_device_counts(selected)
            materials = defaultdict(int)
            for line, _ in selected:
                materials[line.material_id] += 1
            shortages = _sales_push_shortages(warehouse, materials, order_id=order.id)
            if shortages:
                raise ValueError(f'物料 {shortages[0][0]} 在发货仓 {warehouse.name} 的可用库存不足')
            if pending:
                outbound = pending
            else:
                outbound, _ = build_sales_outbound_draft(order, counts)
                if not outbound:
                    raise ValueError('本批设备数量超过来源订单可发数量')
            _apply_devices_to_draft(outbound, selected)
            allowed, error = sales_outbound_remaining_check(outbound)
            if not allowed:
                raise ValueError(error)
            stage_order_audit('save_equipment_outbound', outbound,
                              new={'device_count': len(selected), 'sales_order_id': order.id})
            result = dict(status='success', id=outbound.id, msg='已保存逐台销售出库草稿',
                          url=url_for('out_order_detail', id=outbound.id))
            stage_document_response(result)
            db.session.commit()
        except ValueError as error:
            db.session.rollback()
            return _error(str(error), 409)
        except IntegrityError:
            db.session.rollback()
            return _error('设备已被其他人选择或发货，请刷新核对', 409)
        return jsonify(result)

    @app.route('/sales/<int:id>/equipment/remove', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    @web_document_command_idempotent
    def remove_sales_equipment(id):
        from pydantic import ValidationError

        try:
            payload = EquipmentRemoveInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError as error:
            return _error(str(error))
        order, locked = _acquire_order_write_lock(SalesOrder, id, ('draft', 'confirmed'))
        if not locked or order.shipment_status in ('closed', 'shipped'):
            return _error('销售订单当前不可移除设备', 409)
        device = db.session.get(SalesEquipment, payload.id)
        if not device or device.sales_order_item_id not in {line.id for line in order.items}:
            return _error('设备不存在或不属于本订单', 404)
        if OutOrderItem.query.filter_by(sales_equipment_id=device.id).first():
            db.session.rollback()
            return _error('设备已经出库或在草稿中，请先处理出库单', 409)
        stage_order_audit('remove_sales_equipment', order, old=_device_data(device))
        db.session.delete(device)
        result = dict(status='success', msg='已移除未发货设备')
        stage_document_response(result)
        db.session.commit()
        return jsonify(result)
