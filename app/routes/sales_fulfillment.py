"""Sales order amendment, warehouse availability and contract execution routes."""
from services.sales_report_analytics import sales_quantity, sales_quantity_step
import json
from io import BytesIO
from datetime import date
from decimal import Decimal, ROUND_DOWN

from flask import jsonify, render_template, request, send_file, url_for
from flask_login import login_required
from openpyxl import Workbook
from pydantic import BaseModel, Field
from sqlalchemy.orm import joinedload, selectinload

from db import db
from models import Customer, Material, OperationAudit, SalesOrder, SalesOrderItem
from services.device_quantities import requires_whole_quantity
from services.document_stock_audit import stage_order_audit
from services.sales_fulfillment import amend_confirmed_sale, contract_fulfillment_rows, sales_warehouse_availability
from services.warehouse_identity import warehouse_id_or_legacy_text
from utils import _sanitize_excel_cell, require_role, round_to_2_decimals

from core.settings import price_dimension_enabled
from services.stock_primitives import get_active_warehouses, get_committed_quantities
from services.warehouse_validation import validate_sales_warehouse


class AmendmentLine(BaseModel):
    id: int = Field(gt=0, lt=2**63)
    delivery_date: date | None = None
    quantity: Decimal = Field(gt=0, lt=10**14, allow_inf_nan=False)
    price: Decimal | None = Field(default=None, ge=0, lt=10**14, allow_inf_nan=False)


class AmendmentRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=200)
    delivery_date: date | None = None
    items: list[AmendmentLine] = Field(default_factory=list, max_length=1000)


_COLUMNS = (
    ('contract', '合同编号'), ('project', '工程'), ('customer', '客户'), ('order_no', '销售订单'),
    ('line_id', '订单行'), ('date', '下单日期'), ('delivery_date', '当前承诺交期'), ('warehouse', '订单发货仓'),
    ('material', '物料'), ('unit', '单位'), ('currency', '币别'), ('ordered', '关联有效订单量'),
    ('held', '草稿占用'), ('shipped', '累计实发'), ('returned', '累计实退'), ('net', '净实发'),
    ('pending', '待发（含草稿）'), ('replacement', '累计补发'), ('closed_balance', '结案尾差'),
    ('review', '待核事项'),
)
_REFERENCE_TYPES = (
    ('held', '草稿', 'out_order_detail'), ('shipped', '发货', 'out_order_detail'),
    ('returned', '退货', 'in_order_detail'), ('replacement', '补发', 'after_sale_out_detail'),
    ('unlinked_out', '待核出库', 'out_order_detail'), ('unlinked_return', '待核退货', 'in_order_detail'),
)
_QUANTITIES = _COLUMNS[11:19]
_SUMMARY_COLUMNS = (_COLUMNS[0], _COLUMNS[2], _COLUMNS[9], _COLUMNS[10], *_QUANTITIES, ('review', '待核行数'))


def _contract_fulfillment_summary(rows):
    groups = {}
    for row in rows:
        group_key = (row['contract'] or row['order_id'], row['customer_id'],
                     row['unit_id'] if row['unit_id'] is not None else row['material'], row['currency'])
        if group_key not in groups:
            totals = {key: 0 for key, _ in _QUANTITIES}
            groups[group_key] = {
                **{key: row[key] for key in ('contract', 'customer', 'unit', 'currency')},
                **totals, 'review': 0, 'first_line': row['line_id'],
            }
        group = groups[group_key]
        for key, _ in _QUANTITIES:
            group[key] = sales_quantity(group[key] + row[key])
        group['review'] += bool(row['review'])
    return list(groups.values())


def _export_contract_fulfillment(rows, summary):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = '合同履约汇总'
    sheet.append([label for _, label in _SUMMARY_COLUMNS])
    for row in summary:
        sheet.append([_sanitize_excel_cell(row[key]) for key, _ in _SUMMARY_COLUMNS])
    detail = workbook.create_sheet('合同履约明细')
    detail.append([label for _, label in _COLUMNS] + [label + '单据 / 实际仓' for _, label, _ in _REFERENCE_TYPES])
    for row in rows:
        values = [row[key] for key, _ in _COLUMNS]
        values.extend('、'.join(f'{number} / {warehouse or "待核"}'
                               for _, number, warehouse in sorted(row['references'].get(key, ())))
                      for key, _, _ in _REFERENCE_TYPES)
        detail.append([_sanitize_excel_cell(value) for value in values])
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(output, download_name='合同履约明细.xlsx', as_attachment=True)


# no-test:reason=注册器由销售变更、库存查询、合同履约 HTTP 测试覆盖
def register_sales_fulfillment_routes(app):
    @app.route('/sales/<int:id>/amend')
    @require_role('warehouse', 'sales')
    @login_required
    def sales_order_amend_page(id):

        order = SalesOrder.query.options(selectinload(SalesOrder.items).joinedload(SalesOrderItem.material)).get_or_404(id)
        audits = OperationAudit.query.filter_by(
            target_type='sales_order', target_id=id, operation='amend_sales_order'
        ).order_by(OperationAudit.id.desc()).all()
        history = [(audit, json.loads(audit.old_data), json.loads(audit.new_data)) for audit in audits]
        return render_template('sales_order_amend.html', order=order, history=history,
                               allow_price=price_dimension_enabled())

    @app.route('/sales/<int:id>/amend', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def sales_order_amend(id):
        from pydantic import ValidationError

        order = SalesOrder.query.get_or_404(id)
        try:
            payload = AmendmentRequest.model_validate(request.get_json(silent=True))
            reason = payload.reason.strip()
            if not reason or len({line.id for line in payload.items}) != len(payload.items):
                raise ValueError('请填写变更原因，且每条明细只能变更一次')
            requested = {line.id: (float(line.quantity), float(line.price) if line.price is not None else None)
                         for line in payload.items}
            delivery_date = payload.delivery_date if 'delivery_date' in payload.model_fields_set else order.delivery_date
            dates = {line.id: line.delivery_date for line in payload.items if 'delivery_date' in line.model_fields_set}
            before, after = amend_confirmed_sale(order, delivery_date, requested, price_dimension_enabled(), line_dates=dates)
        except ValidationError:
            db.session.rollback()
            return jsonify(status='error', msg='请核对变更原因、日期、数量和单价'), 400
        except ValueError as exc:
            db.session.rollback()
            return jsonify(status='error', msg=str(exc)), 409
        stage_order_audit('amend_sales_order', order, old=before, new=after, reason=reason)
        db.session.commit()
        return jsonify(status='success', url=url_for('sales_order_amend_page', id=id))

    @app.route('/sales/availability')
    @require_role('warehouse', 'sales')
    @login_required
    def sales_availability():

        warehouse_id = request.args.get('warehouse_id', type=int)
        order_id = request.args.get('order_id', type=int)
        if 'warehouse_id' in request.args and (warehouse_id is None or not 0 < warehouse_id < 2**63):
            return jsonify(status='error', msg='请选择有效且启用的发货仓库'), 400
        if 'order_id' in request.args and (order_id is None or not 0 < order_id < 2**63):
            return jsonify(status='error', msg='请指定有效的销售订单'), 400
        order = db.session.get(SalesOrder, order_id) if order_id else None
        warehouse, error = validate_sales_warehouse(
            order.warehouse if order and warehouse_id is None else None,
            warehouse_id if warehouse_id is not None else (order.warehouse_id if order else None),
        )
        if error:
            return jsonify(status='error', msg=error), 400
        codes = list(dict.fromkeys(code for code in request.args.getlist('code') if code and len(code) <= 100))
        if not codes or len(codes) > 100:
            return jsonify(status='error', msg='请指定 1 至 100 个有效物料编码'), 400
        materials = db.session.query(Material.id, Material.code).filter(Material.code.in_(codes)).all()
        snapshot = sales_warehouse_availability(warehouse, [item.id for item in materials], order=order)
        return jsonify(status='success', warehouse=warehouse.name,
                       items={item.code: snapshot[item.id] for item in materials})

    @app.route('/sales/availability/selection')
    @require_role('warehouse', 'sales')
    @login_required
    def sales_selection_availability():
        from services.document_detail import find_pending_sales_outbounds_for_orders
        from services.sales_fulfillment import sales_dispatch_snapshot

        ids = set(request.args.getlist('order_id', type=int))
        if len(ids) > 100 or any(not 0 < identity < 2**63 for identity in ids):
            return jsonify(status='error', msg='请指定有效的销售订单'), 400
        orders = (SalesOrder.query.filter(SalesOrder.id.in_(ids), SalesOrder.status == 'confirmed',
                                          SalesOrder.shipment_status.notin_(('closed', 'shipped')))
                  .options(selectinload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.unit),
                           selectinload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.category))
                  .all())
        if not orders:
            return jsonify(status='success', items={})

        # 1) 一次性批量查出所有待发订单关联的待处理草稿，消除循环内 N+1 双层子查询
        draft_by_order = find_pending_sales_outbounds_for_orders(orders)

        # 2) 按仓库汇总本批次涉及的物料集合，避免整仓全表流水扫描
        resolved_orders = []
        materials_by_wh = {}
        for order in orders:
            warehouse, error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
            if error:
                continue
            resolved_orders.append((order, warehouse))
            mat_set = materials_by_wh.setdefault(warehouse.id, set())
            for row in order.items:
                if row.material_id is not None:
                    mat_set.add(row.material_id)

        warehouse_cache = {}
        line_dispatch = {}
        result = {}
        for order, warehouse in resolved_orders:
            if warehouse.id not in warehouse_cache:
                wh_mats = materials_by_wh.get(warehouse.id) or set()
                stock, dispatch, _ = sales_dispatch_snapshot(warehouse, material_ids=wh_mats,
                                                            line_dispatch=line_dispatch)
                warehouse_cache[warehouse.id] = [stock, dispatch, None]
            entry = warehouse_cache[warehouse.id]
            stock, dispatch, committed = entry
            order_mat_ids = {row.material_id for row in order.items}
            # 仅当存在未被 dispatch 覆盖的订单行时，才惰性加载全仓 committed
            if committed is None and any((order.id, mid) not in dispatch for mid in order_mat_ids):
                committed = get_committed_quantities(warehouse.id)
                entry[2] = committed
            draft = draft_by_order.get(order.id)
            numbers = sales_warehouse_availability(warehouse, order_mat_ids,
                                                   order=order, stock=stock,
                                                   committed=(committed or {}), dispatch=dispatch)
            for item in order.items:
                row = numbers[item.material_id]
                remaining = sales_quantity(item.quantity - (item.shipped_quantity or 0))
                assigned, _ = line_dispatch.get(item.id, (0, 0))
                limit = 0 if draft else max(0, min(assigned, row['available'], remaining))
                step = (Decimal('1') if requires_whole_quantity(item.material)
                        else sales_quantity_step(item.quantity, item.shipped_quantity))
                # 其他行可能占用历史小数尾量，建议数不能向上舍入超过实际余量。
                pushable = Decimal(str(limit)).quantize(step, rounding=ROUND_DOWN)
                result[item.id] = {**row, 'open_draft': draft.order_no if draft else '', 'remaining': remaining,
                                   'pushable': float(pushable), 'quantity_step': float(step)}
        return jsonify(status='success', items=result)

    @app.route('/sales/contracts/fulfillment')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_contract_fulfillment():

        format_name = request.args.get('format', '')
        filters = {key: request.args.get(key, '').strip()[:200] for key in (
            'warehouse_id', 'customer_id', 'contract', 'project', 'material', 'start', 'end', 'unresolved',
        )}
        warehouses = get_active_warehouses()
        customers = Customer.query.order_by(Customer.name, Customer.id).all()
        rows, error = [], None
        if filters['warehouse_id']:
            try:
                warehouse_id = int(filters['warehouse_id'])
                customer_id = int(filters['customer_id']) if filters['customer_id'] else None
                if not 0 < warehouse_id < 2**63 or (customer_id is not None and not 0 < customer_id < 2**63):
                    raise ValueError
                start = date.fromisoformat(filters['start']) if filters['start'] else None
                end = date.fromisoformat(filters['end']) if filters['end'] else None
                if start and end and end < start:
                    raise ValueError
            except ValueError:
                error = '请核对仓库、客户和起止日期'
            else:
                warehouse, error = validate_sales_warehouse(warehouse_id=warehouse_id)
                if warehouse:
                    query = SalesOrder.query.filter(
                        SalesOrder.status.in_(('confirmed', 'closed')), warehouse_id_or_legacy_text(SalesOrder, warehouse))
                    if customer_id:
                        query = query.filter(SalesOrder.customer_id == customer_id)
                    if start:
                        query = query.filter(SalesOrder.date >= start)
                    if end:
                        query = query.filter(SalesOrder.date <= end)
                    rows = contract_fulfillment_rows(query, warehouse, contract=filters['contract'],
                                                    project=filters['project'], material=filters['material'],
                                                    unresolved=filters['unresolved'] == '1')
        elif format_name in ('xlsx', 'print'):
            error = '请选择查询仓库'
        summary = _contract_fulfillment_summary(rows)
        if format_name == 'xlsx' and not error:
            return _export_contract_fulfillment(rows, summary)
        return render_template('sales_contract_fulfillment.html', columns=_COLUMNS, references=_REFERENCE_TYPES,
                               rows=rows, summary=summary, summary_columns=_SUMMARY_COLUMNS,
                               filters=filters, warehouses=warehouses, customers=customers,
                               error=error, printing=format_name == 'print'), (400 if error else 200)
