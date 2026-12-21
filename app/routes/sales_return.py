"""Warehouse entry point for returns against a completed sales shipment."""
from services.sales_report_analytics import sales_entry_quantity, sales_quantity
from datetime import date
from uuid import uuid4

from services.device_quantities import check_device_quantity

from flask import abort, jsonify, render_template, request, url_for
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from db import db
from models import Customer, DocumentPushLine, InOrder, InOrderItem, OperationLog, OutOrder, OutOrderItem, SalesOrderItem
from services.document_edit_guard import document_row_revision, verify_document_revision
from services.sales_returns import (RETURN_KIND, SHIPMENT_KIND, check_shipment_return, returned_by_shipment,
                                    sales_return_customer, sales_return_links, sales_return_terms,
                                    unassigned_return_message, unassigned_shipment_returns)
from services.web_document_idempotency import stage_document_response, web_document_command_idempotent
from utils import require_role, round_money_product

from core.audit import get_request_ip
from core.settings import location_management_enabled, price_dimension_enabled
from services.document_detail import _release_document_push_lines
from services.order_numbering import generate_order_no
from services.sales_dispatch import sales_return_remaining_check
from services.stock_primitives import (
    _acquire_order_write_lock, get_active_warehouses, get_default_warehouse,
    get_warehouse_stock_quantities_for_materials,
)
from services.warehouse_validation import validate_inventory_warehouse
from utils import recalculate_order_total


class SalesReturnRowInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_id: int = Field(gt=0)
    quantity: float = Field(gt=0, allow_inf_nan=False)


class SalesReturnInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    order_id: int | None = Field(None, gt=0)
    revision: str = Field('', max_length=1024)
    save_and_complete: bool = Field(False, strict=True)
    shipment_id: int = Field(gt=0)
    warehouse_id: int = Field(gt=0)
    date: date
    location: str = Field('', max_length=100)
    remark: str = Field('', max_length=200)
    items: list[SalesReturnRowInput] = Field(min_length=1, max_length=1000)


# no-test:reason=注册函数由销售报价和退货组件的真实 HTTP 请求覆盖
def register_sales_return_routes(app):
    @app.route('/sales/returns/new')
    @require_role('warehouse')
    @login_required
    def sales_return_new(*, editing_id=None):

        order_id = editing_id if editing_id is not None else request.args.get('order_id', type=int)
        if editing_id is None and 'order_id' in request.args and (not order_id or order_id < 1):
            abort(404)
        shipment_id = request.args.get('shipment_id', type=int)
        sales_id = request.args.get('sales_id', type=int)
        if editing_id is None and request.args.get('review') == '1':
            linked_row = select(DocumentPushLine.id).where(
                DocumentPushLine.source_document_type == SHIPMENT_KIND,
                DocumentPushLine.target_document_type == RETURN_KIND,
                DocumentPushLine.target_document_id == InOrder.id,
                DocumentPushLine.target_document_no == InOrder.order_no,
                DocumentPushLine.target_item_id == InOrderItem.id,
                DocumentPushLine.status == 'active',
            ).correlate(InOrder, InOrderItem).exists()
            review_row = select(InOrderItem.id).where(InOrderItem.in_order_id == InOrder.id, db.or_(
                ~linked_row, db.func.coalesce(db.func.trim(InOrderItem.contract_no), '') == '',
            )).correlate(InOrder).exists()
            review = InOrder.query.filter(InOrder.business_type == '销售退货入库',
                db.or_(~InOrder.items.any(), review_row)).order_by(InOrder.date.desc(), InOrder.id.desc())
            return render_template('sales_return_entry.html', review=review.paginate(per_page=25, error_out=False))
        order = None
        quantities = {}
        source_locked = False
        if order_id:
            order = InOrder.query.filter_by(id=order_id, business_type='销售退货入库', status='pending').first_or_404()
            items = {row.id: row.quantity for row in order.items}
            links = sales_return_links(order).all()
            source_locked = bool(links)
            shipment_id = links[0].source_document_id if links else shipment_id
            quantities = {link.source_item_id: items.get(link.target_item_id) for link in links}
        shipments = OutOrder.query.filter_by(business_type='销售出库', status='completed')
        if sales_id:
            match = select(OutOrderItem.out_order_id).join(SalesOrderItem).where(SalesOrderItem.sales_order_id == sales_id)
            shipments = shipments.filter(db.or_(OutOrder.source_sales_order_id == sales_id, OutOrder.id.in_(match)))
        if shipment_id:
            shipment = shipments.filter_by(id=shipment_id).first_or_404()
            stock_warehouse_id = request.args.get('stock_warehouse_id', type=int)
            if request.args.get('stock') == '1':
                warehouse = next((row for row in get_active_warehouses() if row.id == stock_warehouse_id), None)
                if warehouse is None:
                    return jsonify(status='error', msg='请选择有效的实际退货仓'), 400
                quantities_by_material = get_warehouse_stock_quantities_for_materials(
                    warehouse, [row.material_id for row in shipment.items],
                )
                return jsonify(status='success', stock={
                    row.id: quantities_by_material.get(row.material_id, 0) for row in shipment.items
                })
            returned = returned_by_shipment(shipment.id, exclude_return_id=order.id if order else None, reserve_pending=True)
            blockers = unassigned_shipment_returns(shipment)
            rows = []
            for row in shipment.items:
                available = max(0, sales_quantity((row.quantity or 0) - (returned.get(row.id) or 0)))
                error = ''
                customer = sales_line = contract_no = price = project = None
                try:
                    sales_line, _, contract_no, project, price = sales_return_terms(row)
                    customer = db.session.get(Customer, sales_return_customer(row, sales_line))
                except ValueError as exc:
                    error = str(exc)
                if row.id in blockers:
                    error = unassigned_return_message(blockers[row.id])
                    available = 0
                rows.append(dict(source=row, customer=customer, sales_line=sales_line, contract_no=contract_no,
                                 project=project, price=price, available=available, error=error,
                                 quantity=quantities.get(row.id)))
            warehouses = get_active_warehouses()
            default_warehouse = get_default_warehouse()
            stock_warehouse = next((warehouse for warehouse in warehouses if warehouse.name == order.warehouse), None) if order else default_warehouse
            return_stock = get_warehouse_stock_quantities_for_materials(
                stock_warehouse, [row['source'].material_id for row in rows],
            ) if stock_warehouse and rows else {}
            return_customers = {row['customer'].id: row['customer'] for row in rows if row['customer']}
            return render_template('sales_return_entry.html', shipment=shipment, order=order, rows=rows,
                                   source_locked=source_locked, sales_id=sales_id,
                                   warehouses=warehouses, default_warehouse=default_warehouse,
                                   return_stock=return_stock, return_customers=list(return_customers.values()),
                                   location_required=location_management_enabled(), show_price=price_dimension_enabled(),
                                   revision=document_row_revision('in_order', order), today=date.today())
        search = request.args.get('search', '').strip()
        if search:
            shipments = shipments.filter(db.or_(
                OutOrder.order_no.icontains(search, autoescape=True), OutOrder.customer.icontains(search, autoescape=True),
                OutOrder.contract_no.icontains(search, autoescape=True), OutOrder.items.any(
                    OutOrderItem.contract_no.icontains(search, autoescape=True)),
            ))
        page = shipments.order_by(OutOrder.date.desc(), OutOrder.id.desc()).paginate(per_page=25, error_out=False)
        return render_template('sales_return_entry.html', page=page, search=search, sales_id=sales_id, order=order)

    @app.route('/sales/returns/new', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_command_idempotent
    def save_sales_return():
        from pydantic import ValidationError

        try:
            payload = SalesReturnInput.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对退货日期、仓库和明细数量'), 400
        if payload.date > date.today():
            return jsonify(status='error', msg='退货日期不能晚于今天'), 400
        if location_management_enabled() and not payload.location.strip():
            return jsonify(status='error', msg='请选择库位'), 400

        try:
            if payload.order_id:
                order, ok = _acquire_order_write_lock(InOrder, payload.order_id, 'pending')
                if not ok or order.business_type != '销售退货入库':
                    return jsonify(status='error', msg='退货草稿状态已变更，请刷新'), 409
                valid, message = verify_document_revision('in_order', order, payload.revision)
                if not valid:
                    raise ValueError(message)
                links = sales_return_links(order).all()
                if any(link.source_document_id != payload.shipment_id for link in links):
                    raise ValueError('退货草稿不能更换原出库单，请重新发起退货')
                shipment = OutOrder.query.filter_by(id=payload.shipment_id, status='completed').with_for_update().one_or_none()
            else:
                shipment, ok = _acquire_order_write_lock(OutOrder, payload.shipment_id, 'completed')
                if not ok:
                    return jsonify(status='error', msg='原销售出库单状态已变更，请刷新'), 409
                order = InOrder(order_no=generate_order_no('SR'), status='pending', business_type='销售退货入库',
                                operator_id=current_user.id, purpose='客户退货')
                db.session.add(order)
            if not shipment or shipment.business_type != '销售出库':
                raise ValueError('请选择已完成的销售出库单')
            warehouse, message = validate_inventory_warehouse(warehouse_id=payload.warehouse_id)
            if not warehouse:
                raise ValueError(message or '请选择启用的退货仓库')
            order.date = payload.date
            order.warehouse = warehouse.name
            order.location = payload.location.strip()
            order.remark = payload.remark.strip()
            source = {row.id: row for row in shipment.items}
            returned = returned_by_shipment(shipment.id, exclude_return_id=order.id, reserve_pending=True)
            if len({item.source_id for item in payload.items}) != len(payload.items):
                raise ValueError('同一原出库明细不能重复选择')
            if payload.order_id:
                _release_document_push_lines(RETURN_KIND, order.id, '重新选择退货明细')
                for row in order.items:
                    db.session.delete(row)
            db.session.flush()
            db.session.expire(order, ['items'])
            customer_ids = set()
            sales_orders = set()
            contracts = set()
            request_id = uuid4().hex
            for item in payload.items:
                row = source.get(item.source_id)
                if not row or not row.material or row.material.status not in ('active', 'inactive', None):
                    raise ValueError('请选择原出库单内的有效物料明细')
                sales_line, contract_id, contract_no, project, price = sales_return_terms(row)
                customer_ids.add(sales_return_customer(row, sales_line))
                sales_orders.add(sales_line.sales_order if sales_line else None)
                contracts.add((contract_id, contract_no, project))
                check_device_quantity(row.material, item.quantity,
                                      serialized=bool(row.sales_equipment_id or row.box_no))
                quantity = sales_entry_quantity(item.quantity, row.quantity, returned.get(row.id))
                detail = InOrderItem(in_order=order, material_id=row.material_id, quantity=quantity,
                                     price=price, amount=round_money_product(quantity, price), box_no=row.box_no,
                                     contract_id=contract_id, contract_no=contract_no, project_name=project,
                                     source_sales_order_item_id=sales_line.id if sales_line else None)
                db.session.add(detail)
                db.session.flush()
                db.session.add(DocumentPushLine(
                    source_document_type=SHIPMENT_KIND, source_document_id=shipment.id,
                    source_document_no=shipment.order_no, source_item_id=row.id,
                    target_document_type=RETURN_KIND, target_document_id=order.id,
                    target_document_no=order.order_no, target_item_id=detail.id, pushed_quantity=detail.quantity,
                    request_id=request_id, created_by=current_user.id,
                ))
            if len(customer_ids) != 1:
                raise ValueError('不同客户的明细须分单退货')
            order.customer_id = next(iter(customer_ids))
            sales_order = next(iter(sales_orders)) if len(sales_orders) == 1 else None
            order.source_sales_order_id = sales_order.id if sales_order else None
            order.source_sales_order_no = sales_order.order_no if sales_order else None
            order.contract_id, order.contract_no, order.project_name = next(iter(contracts)) if len(contracts) == 1 else (None, None, None)
            recalculate_order_total(order)
            valid, message = check_shipment_return(order)
            if valid:
                valid, message = sales_return_remaining_check(order)
            if not valid:
                raise ValueError(message)
            response = dict(status='success', id=order.id, order_no=order.order_no,
                            redirect_url=url_for('in_order_detail', id=order.id))
            if (request.get_json(silent=True) or {}).get('save_and_complete') is True:
                from routes.in_order import _finish_saved_in_order
                return _finish_saved_in_order(order, response)
            stage_document_response(response, stock_family='in_order', stock_document=order)
            db.session.add(OperationLog(user_id=current_user.id, operation_type='保存销售退货草稿',
                                        operation_content=f'{shipment.order_no} → {order.order_no}',
                                        target_type='in_order', target_id=order.id, ip_address=get_request_ip()))
            db.session.commit()
            return jsonify(response)
        except ValueError as error:
            db.session.rollback()
            return jsonify(status='error', msg=str(error)), 400
        except IntegrityError:
            db.session.rollback()
            return jsonify(status='error', msg='退货草稿写入冲突，请刷新单据后重试'), 409
