#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 采购申请（purchase_request）域路由。
#
# 批量拆分模式：与销售（sales）域一致，采用「register_purchase_request_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 purchase_request_list、
# add_purchase_request、purchase_request_detail、approve_purchase_request 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（PurchaseRequest、PurchaseRequestItem、PurchaseOrder、
#   PurchaseOrderItem、Material、Unit、Supplier、各辅助函数 _get_order_list_filters /
#   _apply_status_date_filters / _apply_purchase_request_search / _apply_header_or_item_contract_filters /
#   round_to_2_decimals / purchase_request_item_has_material / purchase_request_item_data_has_material /
#   build_purchase_request_execution / generate_order_no / parse_date_value / parse_float_value /
#   api_error / log_operation / update_purchase_order_status / serialize_material / serialize_unit /
#   serialize_supplier / _material_row_common / _render_generic_document_print / _fmt_date /
#   _operator_name / validate_excel_extension / validate_excel_size / _read_import_sheet /
#   _get_excel_cell / _get_excel_number / _order_no_from_row / _parse_excel_date /
#   _find_or_create_material / _find_or_create_supplier / _import_result 等）
#   在各路由函数内延迟导入（请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_purchase_request_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

import json
from collections import Counter

from flask import g, flash, jsonify, redirect, render_template, request, url_for
from flask_login import login_required
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from db import db
from services.import_validation import InactiveMaterialImportError
from services.web_document_idempotency import (
    stage_document_response,
    web_document_command_idempotent,
    web_document_idempotent,
)
from utils import parse_non_negative_price, require_role
from utils import round_money_product


class PurchaseRequestContractFields(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    contract_no: str | None = Field(default=None, max_length=50, strict=True)
    project_name: str | None = Field(default=None, max_length=200, strict=True)
    remark: str | None = Field(default=None, max_length=200, strict=True)


def resolve_purchase_request_line_fields(data):
    """Resolve line contract text from the master and keep the manual remark."""
    from app import Contract
    fields = PurchaseRequestContractFields.model_validate(data)
    if fields.contract_no:
        contract = Contract.query.filter_by(contract_no=fields.contract_no).first()
        if not contract:
            raise ValueError('合同编号不在合同档案中，请重新选择')
        fields.project_name = contract.project_name
    elif fields.project_name:
        raise ValueError('请先从合同档案选择合同编号')
    return fields


def _request_edit_line_id(value):
    if value is None or value == '':
        return None
    if type(value) is int:
        line_id = value
    elif (isinstance(value, str) and len(value.strip()) <= 19
          and value.strip().isascii() and value.strip().isdigit()):
        line_id = int(value.strip())
    else:
        raise ValueError('申请明细标识无效')
    if not 0 < line_id < 2**63:
        raise ValueError('申请明细标识无效')
    return line_id


def _request_edit_has_purchase(request_order):
    from app import PurchaseOrder, PurchaseOrderItem
    if PurchaseOrder.query.filter_by(purchase_request_id=request_order.id).first():
        return True
    item_ids = [item.id for item in request_order.items]
    return bool(item_ids and PurchaseOrderItem.query.filter(
        PurchaseOrderItem.purchase_request_item_id.in_(item_ids)).first())


# no-test:reason=路由注册辅助函数，能力由 purchase_request_* 各路由测试覆盖
def register_purchase_request_routes(app):
    @app.route('/purchase_request')
    @login_required
    def purchase_request_list():
        from sqlalchemy.orm import joinedload
        from app import (PurchaseRequest, STOCK_COMPARE_EPSILON,
                         _apply_purchase_request_search, _apply_status_date_filters,
                         _get_order_list_filters, build_purchase_request_execution,
                         purchase_request_item_has_material)
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        # per_page 必须有下限保护，传入 0 或负数会让 paginate 抛 ValueError 导致接口 500
        per_page = max(1, per_page)
        if per_page not in [10, 20, 50, 100, 200]:
            per_page = 20
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'approved', 'rejected', 'completed'))
        allowed_sorts = {'request_no', 'date', 'applicant', 'department', 'urgency', 'expected_date', 'status', 'created_at', 'total_amount'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'

        query = PurchaseRequest.query.options(joinedload(PurchaseRequest.items))
        query = _apply_status_date_filters(query, PurchaseRequest, status_filter, date_start, date_end)
        query = _apply_purchase_request_search(query, search)

        sort_col = getattr(PurchaseRequest, sort_by, PurchaseRequest.created_at)
        query = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc())
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        execution_stats = {}
        for request_order in pagination.items:
            valid_items = [item for item in request_order.items if purchase_request_item_has_material(item)]
            item_execution = build_purchase_request_execution(valid_items, request_order)
            request_qty = round(sum(item.get('request_quantity', 0) for item in item_execution.values()), 4)
            ordered_qty = round(sum(item.get('ordered_quantity', 0) for item in item_execution.values()), 4)
            received_qty = round(sum(item.get('received_quantity', 0) for item in item_execution.values()), 4)
            remaining_to_order = round(sum(item.get('remaining_to_order', 0) for item in item_execution.values()), 4)
            if request_order.status == 'rejected':
                execution_status = 'rejected'
            elif received_qty + STOCK_COMPARE_EPSILON >= request_qty and request_qty > 0:
                execution_status = 'completed'
            elif ordered_qty > 0 or received_qty > 0:
                execution_status = 'partial'
            elif request_order.status == 'approved':
                execution_status = 'approved'
            else:
                execution_status = 'pending'
            execution_stats[request_order.id] = {
                'request_quantity': request_qty,
                'ordered_quantity': ordered_qty,
                'received_quantity': received_qty,
                'remaining_to_order': remaining_to_order,
                'status': execution_status,
            }
        filters = {
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
        }
        return render_template(
            'purchase_request.html',
            pagination=pagination,
            per_page=per_page,
            sort_by=sort_by,
            sort_order=sort_order,
            filters=filters,
            execution_stats=execution_stats,
        )

    @app.route('/purchase_request/<int:id>/export')
    @login_required
    def export_purchase_request_detail(id):
        from sqlalchemy.orm import joinedload
        from app import (Material, PurchaseRequest, PurchaseRequestItem, _workbook_response,
                         build_purchase_request_execution, price_dimension_enabled,
                         purchase_request_item_has_material)
        order = PurchaseRequest.query.options(
            joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.material).joinedload(Material.unit),
            joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.unit),
        ).get_or_404(id)
        items = [item for item in order.items if purchase_request_item_has_material(item)]
        execution = build_purchase_request_execution(items, order)
        prices = price_dimension_enabled()
        rows = []
        for index, item in enumerate(items, 1):
            material = item.material
            unit = item.unit or (material.unit if material else None)
            progress = execution[item.id]
            rows.append([
                order.request_no, index, item.material_code or (material.code if material else ''),
                item.material_name or (material.name if material else ''),
                item.spec or (material.spec if material else ''), unit.name if unit else '',
                item.quantity, progress['ordered_quantity'], progress['remaining_to_order'],
                str(order.expected_date or ''), item.contract_no, item.project_name,
                *([item.estimated_price, item.estimated_amount] if prices else []), item.remark,
            ])
        return _workbook_response(
            f'purchase_request_{order.request_no}.xlsx', '采购申请明细',
            ['申请编号', '行号', '物料编码', '物料名称', '规格', '单位', '申请数量', '已转采购', '未转采购',
             '期望到货日', '合同编号', '工程名称', *(['预估单价', '预估金额'] if prices else []), '备注'], rows)

    @app.route('/purchase_request/<int:id>')
    @login_required
    def purchase_request_detail(id):
        from app import (PurchaseOrder, PurchaseRequest, Supplier, build_purchase_request_execution,
                         purchase_request_item_has_material)
        request_order = PurchaseRequest.query.get_or_404(id)
        valid_items = [item for item in request_order.items if purchase_request_item_has_material(item)]
        related_purchase_orders = PurchaseOrder.query.filter_by(purchase_request_id=request_order.id).order_by(PurchaseOrder.id.asc()).all()
        item_execution = build_purchase_request_execution(valid_items, request_order)
        item_purchase_orders = {item.id: [] for item in valid_items}
        for po in related_purchase_orders:
            for po_item in po.items:
                if po_item.purchase_request_item_id in item_purchase_orders:
                    item_purchase_orders[po_item.purchase_request_item_id].append(po)
        return render_template(
            'purchase_request_detail.html',
            order=request_order,
            valid_items=valid_items,
            related_purchase_orders=related_purchase_orders,
            item_execution=item_execution,
            item_purchase_orders=item_purchase_orders,
            fallback_suppliers=Supplier.query.order_by(Supplier.code).all() if (
                request_order.status == 'approved' and any(
                    not item.supplier_id and not (item.material and item.material.supplier_id)
                    for item in valid_items
                )
            ) else [],
        )

    @app.route('/purchase_request/<int:id>/print')
    @login_required
    def print_purchase_request(id):
        from flask import send_file
        from doc_print_excel import render_doc_excel_print, resolve_excel_template
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, PurchaseRequest, PurchaseRequestItem,
                         _fmt_date, _material_row_common, purchase_request_item_has_material)
        request_order = PurchaseRequest.query.options(
            joinedload(PurchaseRequest.operator),
            selectinload(PurchaseRequest.items).joinedload(PurchaseRequestItem.material).joinedload(Material.unit),
            selectinload(PurchaseRequest.items).joinedload(PurchaseRequestItem.unit),
            selectinload(PurchaseRequest.items).joinedload(PurchaseRequestItem.supplier),
        ).get_or_404(id)
        valid_items = [item for item in request_order.items if purchase_request_item_has_material(item)]
        template_error = ''
        if request.args.get('format') != 'html':
            default = resolve_excel_template('document', 'purchase_request')
            if default and default.is_default:
                try:
                    output, filename = render_doc_excel_print(
                        'purchase_request', request_order, items=valid_items,
                        template_id=default.id, static_folder=app.static_folder)
                    return send_file(output, download_name=filename, as_attachment=True,
                        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                except Exception as exc:
                    app.logger.warning('采购申请Excel模板暂不可用，回退网页打印：%s', exc)
                    template_error = 'Excel模板暂不可用，已使用网页打印；请到模板中心检查并重新保存模板。'
        rows = [
            _material_row_common(
                item,
                price=item.estimated_price or 0,
                amount=item.estimated_amount or 0,
                extra={'supplier': item.supplier.name if item.supplier else (item.supplier_name or ''),
                       'contract_no': item.contract_no or '', 'project_name': item.project_name or ''}
            )
            for item in valid_items
        ]
        pages = [rows[start:start + 15] for start in range(0, len(rows), 15)] or [[]]
        return render_template(
            'purchase_request_print.html', pages=pages, request_id=request_order.id,
            request_no=request_order.request_no, request_date=_fmt_date(request_order.date),
            template_error=template_error)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/<int:id>/create_purchase_order', methods=['POST'])
    @require_role('purchase')
    @login_required
    @web_document_command_idempotent
    def create_purchase_order_from_request(id):
        from datetime import date
        from flask_login import current_user
        from sqlalchemy.orm import joinedload
        from app import (PurchaseOrder, PurchaseOrderItem, PurchaseRequest,
                         PurchaseRequestItem, Supplier, STOCK_COMPARE_EPSILON, _acquire_order_write_lock,
                         api_error, build_purchase_request_execution, generate_order_no,
                         log_operation, parse_float_value, purchase_request_item_has_material,
                         round_to_2_decimals, update_purchase_order_status)
        payload = request.get_json(silent=True) or {}
        request_order = PurchaseRequest.query.options(
            joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.material),
            joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.supplier),
        ).get_or_404(id)
        if request_order.status == 'completed':
            return api_error('该采购申请已人工完成终结，不能继续生成采购单；如需继续转单请先反审')
        if request_order.status != 'approved':
            return api_error('采购申请需审核通过后才能生成采购单')

        try:
            # PC-P1-02 + D-06：仅允许已审批（未人工终结）的采购申请下推，加写锁后重查状态与逐行剩余量
            locked, ok = _acquire_order_write_lock(
                PurchaseRequest, id, 'approved',
                [joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.material),
                 joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.supplier)],
            )
            if not ok or not locked:
                return api_error('该采购申请单状态已变更，请刷新后重试', 409)
            request_order = locked
            valid_items = [item for item in request_order.items if item.material_id and purchase_request_item_has_material(item)]
            if not valid_items:
                db.session.rollback()
                return api_error('采购申请没有可下推的物料明细')
            item_execution = build_purchase_request_execution(valid_items, request_order)
            selected_quantities = {}
            selected_items = payload.get('items') if isinstance(payload, dict) else None
            if selected_items is not None:
                if not isinstance(selected_items, list) or not selected_items:
                    db.session.rollback()
                    return api_error('请选择要下推的采购申请明细')
                valid_item_by_id = {item.id: item for item in valid_items}
                for selected in selected_items:
                    if not isinstance(selected, dict):
                        db.session.rollback()
                        return api_error('下推明细格式不正确')
                    try:
                        item_id = int(selected.get('purchase_request_item_id') or selected.get('item_id') or 0)
                    except (TypeError, ValueError):
                        item_id = 0
                    req_item = valid_item_by_id.get(item_id)
                    if not req_item:
                        db.session.rollback()
                        return api_error('下推明细不属于当前采购申请')
                    remaining_qty = round(item_execution.get(item_id, {}).get('remaining_to_order', 0), 4)
                    from services.device_quantities import check_device_quantity
                    try:
                        check_device_quantity(req_item.material, selected.get('quantity', remaining_qty))
                    except ValueError as error:
                        db.session.rollback()
                        return api_error(str(error))
                    quantity = round(parse_float_value(selected.get('quantity'), remaining_qty), 4)
                    if quantity <= 0:
                        db.session.rollback()
                        return api_error('本次下推数量必须大于 0')
                    if quantity - remaining_qty > STOCK_COMPARE_EPSILON:
                        db.session.rollback()
                        return api_error('本次下推数量不能大于未下推数量')
                    selected_quantities[item_id] = round(selected_quantities.get(item_id, 0) + quantity, 4)
                for item_id, quantity in selected_quantities.items():
                    remaining_qty = round(item_execution.get(item_id, {}).get('remaining_to_order', 0), 4)
                    if quantity - remaining_qty > STOCK_COMPARE_EPSILON:
                        db.session.rollback()
                        return api_error('同一明细累计下推数量不能大于未下推数量')
                push_items = [valid_item_by_id[item_id] for item_id in selected_quantities.keys()]
            else:
                push_items = [
                    item for item in valid_items
                    if item_execution.get(item.id, {}).get('remaining_to_order', 0) > STOCK_COMPARE_EPSILON
                ]
            if not push_items:
                existing_orders = PurchaseOrder.query.filter_by(purchase_request_id=request_order.id).order_by(PurchaseOrder.id.asc()).all()
                if existing_orders:
                    existing = existing_orders[0]
                    response_payload = {
                        'status': 'success',
                        'msg': '该采购申请已全部下推',
                        'id': existing.id,
                        'order_no': existing.order_no,
                        'ids': [order.id for order in existing_orders],
                        'order_nos': [order.order_no for order in existing_orders],
                        'redirect_url': url_for('purchase_order_detail', id=existing.id)
                    }
                    db.session.rollback()
                    return jsonify(response_payload)
                db.session.rollback()
                return api_error('采购申请没有可下推数量')

            inactive_codes = [
                req_item.material.code for req_item in push_items
                if req_item.material and getattr(req_item.material, 'status', None) == 'inactive'
            ]
            if inactive_codes:
                db.session.rollback()
                return api_error(f'包含已停用物料（{"、".join(inactive_codes[:5])}），不能下推生成采购单')

            grouped_items = {}
            fallback = str(payload.get('supplier_id') or '').strip() if isinstance(payload, dict) else ''
            for req_item in push_items:
                supplier_id = req_item.supplier_id or (req_item.material.supplier_id if req_item.material else None)
                if not supplier_id and fallback.isdecimal() and len(fallback) <= 18:
                    supplier_id = int(fallback)
                if not supplier_id:
                    db.session.rollback()
                    return api_error('所选明细缺少供应商，请为缺少供应商的明细选择供应商后再生成采购单')
                grouped_items.setdefault(supplier_id, []).append(req_item)
            if Supplier.query.filter(Supplier.id.in_(grouped_items.keys())).count() != len(grouped_items):
                db.session.rollback()
                return api_error('采购申请明细的供应商无效，请核对供应商档案')
            if len(grouped_items) > 1:
                created_orders = []
                for supplier_id, group_items in grouped_items.items():
                    order = PurchaseOrder(
                        order_no=generate_order_no('PO'),
                        date=date.today(),
                        supplier_id=supplier_id or None,
                        purchase_request_id=request_order.id,
                        expected_date=request_order.expected_date,
                        status='pending',
                        remark=f'由采购申请 {request_order.request_no} 下推生成',
                        operator_id=current_user.id,
                    )
                    db.session.add(order)
                    db.session.flush()

                    for req_item in group_items:
                        price = round_to_2_decimals(req_item.estimated_price if req_item.estimated_price is not None else ((req_item.material.price if req_item.material else 0) or 0))
                        quantity = round(selected_quantities.get(req_item.id, item_execution.get(req_item.id, {}).get('remaining_to_order', req_item.quantity or 0)), 4)
                        if quantity <= 0:
                            continue
                        db.session.add(PurchaseOrderItem(
                            purchase_order_id=order.id,
                            purchase_request_item_id=req_item.id,
                            material_id=req_item.material_id,
                            quantity=quantity,
                            received_quantity=0,
                            price=price,
                            amount=round_money_product(quantity, price),
                            remark=req_item.remark or '',
                            contract_no=req_item.contract_no,
                            project_name=req_item.project_name,
                        ))

                    db.session.flush()
                    db.session.expire(order, ['items'])
                    update_purchase_order_status(order)
                    created_orders.append(order)

                if not created_orders:
                    db.session.rollback()
                    return api_error('采购申请没有有效数量，不能生成采购单')
                response_payload = {
                    'status': 'success',
                    'msg': f'已按供应商生成 {len(created_orders)} 张采购单',
                    'id': created_orders[0].id,
                    'order_no': created_orders[0].order_no,
                    'ids': [order.id for order in created_orders],
                    'order_nos': [order.order_no for order in created_orders],
                    'redirect_url': url_for('purchase_order_detail', id=created_orders[0].id)
                }
                stage_document_response(response_payload)
                db.session.commit()
                log_operation(
                    '采购申请下推采购单',
                    f'{request_order.request_no} -> {", ".join(order.order_no for order in created_orders)}',
                    'purchase_order',
                    created_orders[0].id
                )
                return jsonify(response_payload)

            supplier_id = next(iter(grouped_items.keys()), 0) or None
            order = PurchaseOrder(
                order_no=generate_order_no('PO'),
                date=date.today(),
                supplier_id=supplier_id,
                purchase_request_id=request_order.id,
                expected_date=request_order.expected_date,
                status='pending',
                remark=f'由采购申请 {request_order.request_no} 下推生成',
                operator_id=current_user.id,
            )
            db.session.add(order)
            db.session.flush()

            for req_item in push_items:
                price = round_to_2_decimals(req_item.estimated_price if req_item.estimated_price is not None else ((req_item.material.price if req_item.material else 0) or 0))
                quantity = round(selected_quantities.get(req_item.id, item_execution.get(req_item.id, {}).get('remaining_to_order', req_item.quantity or 0)), 4)
                if quantity <= 0:
                    continue
                db.session.add(PurchaseOrderItem(
                    purchase_order_id=order.id,
                    purchase_request_item_id=req_item.id,
                    material_id=req_item.material_id,
                    quantity=quantity,
                    received_quantity=0,
                    price=price,
                    amount=round_money_product(quantity, price),
                    remark=req_item.remark or '',
                    contract_no=req_item.contract_no,
                    project_name=req_item.project_name,
                ))

            db.session.flush()
            db.session.expire(order, ['items'])
            update_purchase_order_status(order)
            response_payload = {
                'status': 'success',
                'msg': '采购单生成成功',
                'id': order.id,
                'order_no': order.order_no,
                'redirect_url': url_for('purchase_order_detail', id=order.id)
            }
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('采购申请下推采购单', f'{request_order.request_no} -> {order.order_no}', 'purchase_order', order.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'采购申请下推采购单失败: {e}')
            return api_error('生成采购单失败，请稍后重试')

    @app.route('/purchase_request/add')
    @login_required
    def purchase_request_add_page():
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from app import (Material, Supplier, Unit, generate_order_no, serialize_material_without_stock,
                         serialize_supplier, serialize_unit)
        materials = Material.query.options(joinedload(Material.unit)).filter(Material.status != 'inactive').order_by(Material.code.asc()).limit(500).all()
        units = Unit.query.all()
        suppliers = Supplier.query.all()
        request_no = generate_order_no('PR')
        request_date = datetime.now().strftime('%Y-%m-%d')
        return render_template(
                              'purchase_request_add.html',
                              page_title='新增采购申请单',
                              order=None,
                              materials=[serialize_material_without_stock(material) for material in materials],
                              units=[serialize_unit(unit) for unit in units],
                              suppliers=[serialize_supplier(supplier) for supplier in suppliers],
                              request_id=None, request_no=request_no, request_date=request_date,
                              initial_items=[])

    @app.route('/purchase_request/<int:id>/edit')
    @login_required
    def purchase_request_edit_page(id):
        from app import price_dimension_enabled
        from datetime import date
        from sqlalchemy.orm import joinedload
        from app import (Material, PurchaseRequest, PurchaseRequestItem, Supplier, Unit,
                         serialize_material_without_stock, serialize_supplier, serialize_unit)
        request_order = PurchaseRequest.query.options(
            joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.material).joinedload(Material.unit),
            joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.unit),
            joinedload(PurchaseRequest.items).joinedload(PurchaseRequestItem.supplier),
        ).get_or_404(id)
        if request_order.status != 'pending':
            flash('只有待审批的采购申请单可以编辑。', 'warning')
            return redirect(url_for('purchase_request_detail', id=id))
        materials = Material.query.options(joinedload(Material.unit)).order_by(Material.code.asc()).limit(500).all()
        _loaded_ids = {m.id for m in materials}
        _need_ids = {it.material_id for it in (request_order.items or []) if it.material_id and it.material_id not in _loaded_ids}
        if _need_ids:
            materials.extend(Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(_need_ids)).all())
        units = Unit.query.all()
        suppliers = Supplier.query.all()
        initial_items = []
        for item in request_order.items:
            material = item.material
            unit = item.unit or (material.unit if material and material.unit else None)
            initial_items.append({
                'material_id': item.material_id or (material.id if material else None),
                'material_code': item.material_code or (material.code if material else ''),
                'material_name': item.material_name or (material.name if material else ''),
                'spec': item.spec or (material.spec if material else ''),
                'unit_id': item.unit_id or (unit.id if unit else None),
                'unit_name': unit.name if unit else '',
                'stock': float(material.stock or 0) if material else 0,
                'line_id': item.id,
                'quantity': float(item.quantity or 0),
                **({'estimated_price': item.estimated_price, 'estimated_amount': item.estimated_amount}
                   if price_dimension_enabled() else {}),
                'supplier_id': item.supplier_id or (item.supplier.id if item.supplier else None),
                'supplier_name': item.supplier.name if item.supplier else (item.supplier_name or ''),
                'contract_no': item.contract_no or '',
                'project_name': item.project_name or '',
                'remark': item.remark or '',
            })
        return render_template(
            'purchase_request_add.html',
            page_title='编辑采购申请单',
            order=request_order,
            materials=[serialize_material_without_stock(material) for material in materials],
            units=[serialize_unit(unit) for unit in units],
            suppliers=[serialize_supplier(supplier) for supplier in suppliers],
            request_id=request_order.id,
            request_no=request_order.request_no,
            request_date=(request_order.date if request_order.date else date.today()).strftime('%Y-%m-%d'),
            initial_items=initial_items)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/add', methods=['POST'])
    @require_role('purchase')
    @login_required
    @web_document_idempotent
    def add_purchase_request():
        from datetime import date
        from flask_login import current_user
        from app import (Material, PurchaseRequest, PurchaseRequestItem, Supplier,
                         api_error, generate_order_no, log_operation, parse_date_value,
                         parse_float_value, purchase_request_item_data_has_material)
        try:
            payload = request.get_json(silent=True)
            data = payload if isinstance(payload, dict) else request.form
            request_id = data.get('request_id')
            if request_id in ('', 'None', 'null'):
                request_id = None
            elif request_id:
                try:
                    request_id = int(request_id)
                except (TypeError, ValueError):
                    request_id = None

            request_no = (data.get('request_no') or '').strip()
            request_date = parse_date_value(data.get('date'), date.today())
            if not request_date:
                return api_error('申请日期格式不正确，请重新选择日期')
            applicant = (data.get('applicant') or '').strip()
            department = (data.get('department') or '').strip()
            urgency = (data.get('urgency') or 'normal').strip() or 'normal'
            if urgency not in {'normal', 'urgent', 'emergency'}:
                urgency = 'normal'
            expected_date = parse_date_value(data.get('expected_date'))
            reason = (data.get('reason') or '').strip()
            remark = (data.get('remark') or '').strip()

            if request_id:
                request_order = db.session.get(PurchaseRequest, request_id)
                if not request_order:
                    return api_error('采购申请单不存在，请刷新后重试')
                request_no = request_order.request_no
                if request_order.status != 'pending':
                    return api_error('只有待审批的采购申请单可以修改')
            else:
                request_no = generate_order_no('PR')
                request_order = PurchaseRequest.query.filter_by(request_no=request_no).first()
                if request_order:
                    if request_order.status != 'pending':
                        return api_error('采购申请单号已存在，不能重复保存')
                    db.session.rollback()
                    return api_error('采购申请单号已存在，不能覆盖原单据。请刷新新增页面后重试；编辑原单请从原单据打开。', 409)
                else:
                    request_order = PurchaseRequest(
                        request_no=request_no,
                        status='pending',
                        operator_id=current_user.id
                    )
            if request_id and _request_edit_has_purchase(request_order):
                db.session.rollback()
                return api_error('采购申请已有下游采购单，不能修改')
            db.session.add(request_order)
            db.session.flush()

            request_order.request_no = request_no
            request_order.date = request_date
            request_order.applicant = applicant
            request_order.department = department
            request_order.urgency = urgency
            request_order.expected_date = expected_date
            request_order.reason = reason
            request_order.remark = remark

            items_data = []
            if isinstance(payload, dict):
                items_data = payload.get('items', []) or []
            elif request.form.get('items'):
                try:
                    items_data = json.loads(request.form.get('items', '[]'))
                except json.JSONDecodeError:
                    items_data = []

            valid_items_data = [
                item_data for item_data in items_data
                if purchase_request_item_data_has_material(item_data)
            ]

            if not valid_items_data:
                db.session.rollback()
                return api_error('请至少添加一条采购明细')

            contract_fields = []
            for row_no, item_data in enumerate(valid_items_data, start=1):
                try:
                    contract_fields.append(resolve_purchase_request_line_fields(item_data))
                except ValidationError:
                    db.session.rollback()
                    return api_error(f'第 {row_no} 行合同编号须为不超过50字的文本，工程名称和备注须为不超过200字的文本')
                except ValueError as exc:
                    db.session.rollback()
                    return api_error(f'第 {row_no} 行：{exc}')

            existing_items = {item.id: item for item in request_order.items}
            existing_material_counts = Counter(
                item.material_id for item in existing_items.values() if item.material_id
            )
            identified_edit = any('line_id' in item_data for item_data in valid_items_data)
            line_ids = []
            try:
                for item_data in valid_items_data:
                    line_ids.append(_request_edit_line_id(item_data.get('line_id')))
            except ValueError as exc:
                db.session.rollback()
                return api_error(str(exc))
            owned_ids = [line_id for line_id in line_ids if line_id is not None]
            if (len(owned_ids) != len(set(owned_ids))
                    or any(line_id not in existing_items for line_id in owned_ids)
                    or (not request_id and owned_ids)):
                db.session.rollback()
                return api_error('申请明细标识重复或不属于当前单据，请刷新后重试')
            if request_id and identified_edit and not getattr(g, 'document_edit_guard', None):
                db.session.rollback()
                return api_error('编辑状态已失效，请重新打开单据后重试', 409)
            financial_change = not request_id or not identified_edit or set(owned_ids) != set(existing_items)
            for existing_item in list(request_order.items):
                if not identified_edit or existing_item.id not in owned_ids:
                    db.session.delete(existing_item)
            db.session.flush()

            total_amount = 0
            for row_no, item_data in enumerate(valid_items_data, start=1):
                material_id = item_data.get('material_id')
                material_code = (item_data.get('material_code') or item_data.get('code') or '').strip()
                material = None
                if material_id:
                    material = db.session.get(Material, material_id)
                if not material and material_code:
                    material = Material.query.filter_by(code=material_code).first()

                # BUG-2026-09-22-012：物料解析失败必须显式报错，禁止静默降级。
                # 修复前此处不报错，直接把 material_id 落成 None，而
                # purchase_request_item_data_has_material 只看「有编码或名称」即算
                # 有效行，于是产生一张「有明细但无物料」的申请单：
                #   - 下推时 create_purchase_order 按 `item.material_id and ...`
                #     过滤，这些行走不到——整单全是这种行时永远返回
                #     「采购申请没有可下推的物料明细」；
                #   - 表头 total_amount 却已经把这些行的金额累加进去（金额虚高）；
                #   - 单据状态是 approved，而 delete_purchase_request 只允许
                #     pending/rejected 删除 → 不能下推、不能删除，**永久卡死**，
                #     只能重建单据。
                # 编码是自由文本输入框（物料名/规格只读，靠选择回填），用户手打
                # 编码边输边提交即可稳定复现，故必须在保存这一道闸口拦住。
                # 判定口径：只要用户表达了"这条行对应某个物料"（给了 material_id
                # 或 material_code）就要求解析成功；两者都没给（仅填名称）保持
                # 原有兼容行为，不在此处新增限制。
                if (material_id or material_code) and material is None:
                    db.session.rollback()
                    row_label = material_code or item_data.get('material_name') or item_data.get('code') or '(未填写)'
                    if material_id:
                        return api_error(
                            f'第 {row_no} 行物料不存在（material_id={material_id}），'
                            f'请从物料列表重新选择后再保存')
                    return api_error(
                        f'第 {row_no} 行物料编码 {row_label} 在系统中不存在，'
                        f'请从物料列表重新选择后再保存；若要新增物料请先到「物料管理」建档')

                old_item = existing_items.get(line_ids[row_no - 1]) if identified_edit else None
                if material and getattr(material, 'status', None) == 'inactive':
                    if not existing_material_counts[material.id]:
                        db.session.rollback()
                        return api_error(f'物料 {material.code} 已停用，不能新增明细')
                    existing_material_counts[material.id] -= 1
                if old_item is not None and old_item.material_id != (material.id if material else None):
                    db.session.rollback()
                    return api_error('原申请明细不能更换物料，请新增明细后移除原行')
                from services.device_quantities import device_line_error
                error = device_line_error(material, item_data.get('quantity'), row_no, document='采购申请单',
                                          code=material_code, name=item_data.get('material_name'),
                                          unit=item_data.get('unit_name'))
                if error:
                    db.session.rollback()
                    return api_error(error)
                quantity = parse_float_value(item_data.get('quantity'), 0)
                if quantity <= 0:
                    db.session.rollback()
                    return api_error(f'物料 {material_code or item_data.get("material_name", "")} 的数量必须大于0')

                from app import price_dimension_enabled
                raw_price = item_data.get('estimated_price')
                if not price_dimension_enabled() and old_item is not None:
                    raw_price = old_item.estimated_price
                price_missing = raw_price is None or (isinstance(raw_price, str) and not raw_price.strip())
                price_row_label = material_code or (material.code if material else '') or item_data.get('material_name', '')
                if old_item is not None and old_item.estimated_price is None and not price_missing:
                    parsed_price, price_err = parse_non_negative_price(raw_price, default=None, field_label='预估单价')
                    if price_err is not None or parsed_price is None:
                        db.session.rollback()
                        return api_error('该历史明细缺少预估单价，请明确填写有效非负预估单价（可填0）')
                    estimated_price = parsed_price
                else:
                    parsed_price, price_err = parse_non_negative_price(
                        raw_price,
                        default=0,
                        field_label='预估单价',
                        item_label=f'物料 {price_row_label} 的',
                        strict=False,
                    )
                    if price_err is not None:
                        db.session.rollback()
                        return api_error(price_err)
                    estimated_price = parsed_price
                quantity_unchanged = old_item is not None and quantity == old_item.quantity
                price_unchanged = old_item is not None and (
                    estimated_price == old_item.estimated_price if not price_missing
                    else old_item.estimated_price is None)
                row_financial_change = not quantity_unchanged or not price_unchanged
                # 未报价的零额申请仍可改数量；有历史估算额但缺原价时不能猜价或清零。
                if (old_item is not None and old_item.estimated_price is None and price_unchanged
                        and row_financial_change and old_item.estimated_amount not in (None, 0)):
                    db.session.rollback()
                    return api_error('该历史明细缺少预估单价，修改数量前请明确填写预估单价（可填0）')
                if quantity_unchanged:
                    quantity = old_item.quantity
                if price_unchanged:
                    estimated_price = old_item.estimated_price
                estimated_amount = (old_item.estimated_amount
                    if old_item is not None and not row_financial_change and old_item.estimated_amount is not None
                    else round_money_product(quantity, estimated_price or 0))
                financial_change = financial_change or row_financial_change
                total_amount += estimated_amount

                unit_id = item_data.get('unit_id')
                supplier_id = item_data.get('supplier_id')
                try:
                    unit_id = int(unit_id) if unit_id not in (None, '', 'null', 'None') else None
                except (TypeError, ValueError):
                    unit_id = None
                try:
                    supplier_id = int(supplier_id) if supplier_id not in (None, '', 'null', 'None') else None
                except (TypeError, ValueError):
                    supplier_id = None
                supplier_name = (item_data.get('supplier_name') or item_data.get('supplier') or '').strip()
                supplier = db.session.get(Supplier, supplier_id) if supplier_id else None
                if not supplier and supplier_name:
                    supplier_lookup = supplier_name.lower()
                    supplier = Supplier.query.filter(
                        db.or_(
                            db.func.lower(Supplier.name) == supplier_lookup,
                            db.func.lower(Supplier.code) == supplier_lookup
                        )
                    ).first()
                supplier_id = supplier.id if supplier else None
                if supplier:
                    supplier_name = supplier.name

                values = dict(
                    purchase_request_id=request_order.id,
                    material_id=material.id if material else None,
                    material_name=(item_data.get('material_name') or (material.name if material else '')).strip(),
                    material_code=material_code or (material.code if material else ''),
                    spec=(item_data.get('spec') or (material.spec if material else '') or '').strip(),
                    quantity=quantity,
                    unit_id=unit_id,
                    estimated_price=estimated_price,
                    estimated_amount=estimated_amount,
                    supplier_id=supplier_id,
                    supplier_name=supplier_name or None,
                    contract_no=contract_fields[row_no - 1].contract_no or None,
                    project_name=contract_fields[row_no - 1].project_name or None,
                    remark=contract_fields[row_no - 1].remark or ''
                )
                if old_item is not None:
                    item = old_item
                    for field, value in values.items():
                        setattr(item, field, value)
                else:
                    item = PurchaseRequestItem(**values)
                    db.session.add(item)

            if request_id:
                from services.mrp_reservations import _sync_lines
                try:
                    _sync_lines('purchase_request', request_order, request_order.request_no)
                except ValueError as exc:
                    db.session.rollback()
                    return api_error(str(exc))
            if financial_change or request_order.total_amount is None:
                request_order.total_amount = total_amount
            try:
                db.session.flush()
                stage_document_response({'status': 'success', 'msg': '保存成功', 'id': request_order.id, 'request_no': request_order.request_no})
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '保存失败，请稍后重试'}), 500
            log_operation('保存采购申请单', f'采购申请单：{request_order.request_no}', 'purchase_request', request_order.id)
            return jsonify({'status': 'success', 'msg': '保存成功', 'id': request_order.id, 'request_no': request_order.request_no})
        except Exception as e:
            db.session.rollback()
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/<int:id>/approve', methods=['POST'])
    @require_role('purchase')
    @login_required
    def approve_purchase_request(id):
        from app import PurchaseRequest, _acquire_order_write_lock, api_error, log_operation
        request_order = PurchaseRequest.query.get_or_404(id)
        from flask_login import current_user
        from utils import check_purchase_request_self_approval
        ok_self, self_err = check_purchase_request_self_approval(request_order, current_user)
        if not ok_self:
            return api_error(self_err, 403)
        try:
            if request_order.status != 'pending':
                return api_error('只有待审批的采购申请单可以审批')
            locked, ok = _acquire_order_write_lock(PurchaseRequest, id, 'pending')
            if not ok or not locked:
                return api_error('该采购申请单状态已变更，请刷新后重试', 409)
            request_order = locked
            request_order.status = 'approved'
            db.session.commit()
            log_operation('采购申请审批通过', f'采购申请单：{request_order.request_no}', 'purchase_request', request_order.id)
            return jsonify({'status': 'success', 'msg': '操作完成'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/<int:id>/reject', methods=['POST'])
    @require_role('purchase')
    @login_required
    def reject_purchase_request(id):
        from app import PurchaseRequest, _acquire_order_write_lock, api_error, log_operation
        request_order = PurchaseRequest.query.get_or_404(id)
        from flask_login import current_user
        from utils import check_purchase_request_self_approval
        ok_self, self_err = check_purchase_request_self_approval(request_order, current_user)
        if not ok_self:
            return api_error(self_err, 403)
        try:
            data = request.get_json(silent=True) or {}
            if request_order.status != 'pending':
                return api_error('只有待审批的采购申请单可以驳回')
            locked, ok = _acquire_order_write_lock(PurchaseRequest, id, 'pending')
            if not ok or not locked:
                return api_error('该采购申请单状态已变更，请刷新后重试', 409)
            request_order = locked
            request_order.status = 'rejected'
            request_order.remark = data.get('remark', request_order.remark)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试'}), 500
            log_operation('采购申请驳回', f'采购申请单：{request_order.request_no}', 'purchase_request', request_order.id)
            return jsonify({'status': 'success', 'msg': '操作完成'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/<int:id>/revert', methods=['POST'])
    @require_role('purchase')
    @login_required
    def revert_purchase_request(id):
        from app import PurchaseOrder, PurchaseRequest, _acquire_order_write_lock, api_error, log_operation
        request_order = PurchaseRequest.query.get_or_404(id)
        from flask_login import current_user
        from utils import check_purchase_request_self_approval
        ok_self, self_err = check_purchase_request_self_approval(request_order, current_user)
        if not ok_self:
            return api_error(self_err, 403)
        try:
            if request_order.status not in ('approved', 'completed'):
                return api_error('只有已审批或已完成的采购申请单可以反审')
            locked, ok = _acquire_order_write_lock(PurchaseRequest, id, ('approved', 'completed'))
            if not ok or not locked:
                return api_error('该采购申请单状态已变更，请刷新后重试', 409)
            request_order = locked
            downstream_count = PurchaseOrder.query.filter_by(purchase_request_id=request_order.id).count()
            if downstream_count > 0:
                db.session.rollback()
                return api_error('该采购申请已有下游采购单，不能反审；请先删除下游采购单')
            request_order.status = 'pending'
            from services.document_stock_audit import stage_order_audit
            stage_order_audit('revert_purchase_request', request_order, target_type='purchase_request',
                              target_name=request_order.request_no, reason='采购申请反审')
            db.session.commit()
            log_operation('采购申请反审', f'采购申请单：{request_order.request_no}', 'purchase_request', request_order.id)
            return jsonify({'status': 'success', 'msg': '反审成功，采购申请已退回待审批'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'采购申请反审失败: {e}')
            return api_error('反审失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/<int:id>/complete', methods=['POST'])
    @require_role('purchase')
    @login_required
    def complete_purchase_request(id):
        from app import PurchaseRequest, _acquire_order_write_lock, api_error, log_operation
        request_order = PurchaseRequest.query.get_or_404(id)
        try:
            if request_order.status != 'approved':
                return api_error('只有已审批的采购申请单可以完成')
            locked, ok = _acquire_order_write_lock(PurchaseRequest, id, 'approved')
            if not ok or not locked:
                return api_error('该采购申请单状态已变更，请刷新后重试', 409)
            request_order = locked
            request_order.status = 'completed'
            db.session.commit()
            log_operation('采购申请完成', f'采购申请单：{request_order.request_no}', 'purchase_request', request_order.id)
            return jsonify({'status': 'success', 'msg': '操作完成'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/<int:id>/delete', methods=['POST'])
    @require_role('purchase')
    @login_required
    def delete_purchase_request(id):
        from sqlalchemy.orm import selectinload
        from app import PurchaseRequest, _acquire_order_write_lock, api_error, log_operation
        request_order = PurchaseRequest.query.get_or_404(id)
        try:
            if request_order.status not in ('pending', 'rejected'):
                return api_error('只有待审批或已驳回的采购申请单可以删除')
            locked, ok = _acquire_order_write_lock(
                PurchaseRequest, id, ('pending', 'rejected'),
                selectinload(PurchaseRequest.items),
            )
            if not ok or not locked:
                return api_error('该采购申请单状态已变更，请刷新后重试', 409)
            request_order = locked

            request_no = request_order.request_no
            from services.mrp_reservations import _resize_push
            _resize_push('purchase_request', request_order.id, request_no)

            # 删除明细
            for item in list(request_order.items):
                db.session.delete(item)

            # 删除主单
            db.session.delete(request_order)

            # 提交事务
            db.session.commit()

            # 记录日志
            log_operation('删除采购申请单', f'采购申请单：{request_no}', 'purchase_request', id)

            return jsonify({'status': 'success', 'msg': '删除成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'删除采购申请单失败: {str(e)}')
            return api_error(f'删除失败，请稍后重试或联系管理员')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/batch_delete', methods=['POST'])
    @require_role('purchase')
    @login_required
    def batch_delete_purchase_request():
        from app import PurchaseRequest, PurchaseRequestItem, _acquire_order_write_lock, api_error, log_operation
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的采购申请单')

        requests_list = PurchaseRequest.query.filter(PurchaseRequest.id.in_(ids)).all()
        blocked = [req.request_no for req in requests_list if req.status not in ('pending', 'rejected')]
        if blocked:
            return api_error('只能删除待审批或已驳回的采购申请：' + '、'.join(blocked))

        deleted = 0
        skipped = []
        try:
            # AUD-012：逐条加写锁并复核待审批/已驳回状态，防与审批并发冲突
            for req_id in sorted(set(ids)):
                locked, ok = _acquire_order_write_lock(PurchaseRequest, req_id, ('pending', 'rejected'))
                if not ok or locked is None:
                    db.session.rollback()
                    existing = db.session.get(PurchaseRequest, req_id)
                    if existing:
                        skipped.append(existing.request_no)
                    continue
                from services.mrp_reservations import _resize_push
                _resize_push('purchase_request', locked.id, locked.request_no)
                PurchaseRequestItem.query.filter_by(purchase_request_id=locked.id).delete(synchronize_session=False)
                db.session.delete(locked)
                db.session.commit()
                deleted += 1
            if deleted > 0:
                log_operation('批量删除采购申请单', f'共删除 {deleted} 张采购申请单', 'purchase_request')
            msg = f'删除成功，共删除 {deleted} 张采购申请单'
            if skipped:
                msg += f'，跳过状态已变更 {len(skipped)} 张'
            return jsonify({'status': 'success', 'msg': msg, 'deleted': deleted, 'skipped': skipped})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量删除采购申请单失败: {e}')
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_request/import', methods=['POST'])
    @require_role('purchase')
    @login_required
    def import_purchase_request():
        from flask_login import current_user
        from app import (PurchaseRequest, PurchaseRequestItem, _find_or_create_material,
                         _find_or_create_supplier, _get_excel_cell, _get_excel_number,
                         _import_result, _order_no_from_row, _parse_excel_date,
                         _read_import_sheet, api_error, round_to_2_decimals,
                         validate_excel_extension, validate_excel_size)
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的采购申请文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        aliases = {
            'order_no': ['申请编号', '单据编号', '采购申请号'],
            'date': ['日期'],
            'applicant': ['申请人'],
            'department': ['部门'],
            'urgency': ['紧急程度'],
            'expected_date': ['期望到货', '期望日期'],
            'reason': ['申请原因', '原因'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['数量'],
            'price': ['预估单价', '单价', '价格'],
            'supplier': ['推荐供应商', '供应商'],
            'contract_no': ['合同编号', '合同单号'],
            'project_name': ['工程名称'],
            'remark': ['备注'],
        }
        try:
            from services.import_material_guard import (
                build_unknown_materials_confirm_response,
                inspect_import_unknown_materials,
            )
            preview_only = (
                request.form.get('preview') or request.form.get('dry_run')
                or request.args.get('preview') or request.args.get('dry_run') or ''
            ).strip().lower() in ('1', 'true', 'yes', 'on')
            confirm_create = (
                request.form.get('confirm_create_materials')
                or request.args.get('confirm_create_materials') or ''
            ).strip().lower() in ('1', 'true', 'yes', 'on')
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            from services.device_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '采购申请单')
            if problem:
                return jsonify(status='error', msg=problem), 400
            required = {'material_code', 'quantity'}
            if not required.issubset(col_map):
                return api_error(f'Excel表头缺少必要列（物料编码、数量）。检测到的表头：{", ".join(header_row)}')
            data_rows = list(ws.iter_rows(min_row=2, values_only=True))
            precheck_rows = []
            for row_idx, row in enumerate(data_rows, start=2):
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = _get_excel_number(row, col_map, 'quantity')
                if not material_code or quantity <= 0:
                    continue
                order_no_cell = _get_excel_cell(row, col_map, 'order_no')
                if order_no_cell and PurchaseRequest.query.filter_by(request_no=order_no_cell).first():
                    continue
                precheck_rows.append({
                    'row_no': row_idx,
                    'order_no': order_no_cell,
                    'material_code': material_code,
                    'material_name': _get_excel_cell(row, col_map, 'material_name'),
                    'spec': _get_excel_cell(row, col_map, 'spec'),
                    'unit': _get_excel_cell(row, col_map, 'unit'),
                })
            unknown_summary = inspect_import_unknown_materials(precheck_rows)
            if preview_only:
                payload, status_code = build_unknown_materials_confirm_response(
                    unknown_summary, '采购申请单', preview_only=True, total_rows=len(precheck_rows)
                )
                return jsonify(payload), status_code
            if unknown_summary['unknown_count'] > 0 and not confirm_create:
                payload, status_code = build_unknown_materials_confirm_response(
                    unknown_summary, '采购申请单', preview_only=False, total_rows=len(precheck_rows)
                )
                return jsonify(payload), status_code
            from services.import_headers import import_header_conflict
            headers_by_no = {}
            orders_by_no = {}
            order_count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            for row_idx, row in enumerate(data_rows, start=2):
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = _get_excel_number(row, col_map, 'quantity')
                if not material_code or quantity <= 0:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：物料编码为空或数量不正确')
                    continue
                order_no = _order_no_from_row(row, col_map, 'order_no', 'PR')
                conflict = import_header_conflict(headers_by_no, order_no, row_idx, {
                    '日期': _get_excel_cell(row, col_map, 'date'),
                    '申请人': _get_excel_cell(row, col_map, 'applicant'),
                    '部门': _get_excel_cell(row, col_map, 'department'),
                    '紧急程度': _get_excel_cell(row, col_map, 'urgency'),
                    '期望到货': _get_excel_cell(row, col_map, 'expected_date'),
                    '申请原因': _get_excel_cell(row, col_map, 'reason'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                order = orders_by_no.get(order_no)
                if not order:
                    if PurchaseRequest.query.filter_by(request_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：采购申请号 {order_no} 已存在')
                        continue
                    urgency_text = _get_excel_cell(row, col_map, 'urgency') or '普通'
                    urgency = {'普通': 'normal', '正常': 'normal', '紧急': 'urgent', '特急': 'emergency'}.get(urgency_text, urgency_text)
                    if urgency not in {'normal', 'urgent', 'emergency'}:
                        urgency = 'normal'
                    order = PurchaseRequest(
                        request_no=order_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        applicant=_get_excel_cell(row, col_map, 'applicant'),
                        department=_get_excel_cell(row, col_map, 'department'),
                        urgency=urgency,
                        expected_date=_parse_excel_date(_get_excel_cell(row, col_map, 'expected_date'), None) if _get_excel_cell(row, col_map, 'expected_date') else None,
                        reason=_get_excel_cell(row, col_map, 'reason'),
                        remark=_get_excel_cell(row, col_map, 'remark'),
                        status='pending',
                        operator_id=current_user.id,
                        total_amount=0,
                    )
                    db.session.add(order)
                    db.session.flush()
                    orders_by_no[order_no] = order
                    order_count += 1
                material = _find_or_create_material(
                    material_code,
                    _get_excel_cell(row, col_map, 'material_name'),
                    _get_excel_cell(row, col_map, 'spec'),
                    _get_excel_cell(row, col_map, 'unit'),
                    warnings=warnings,
                )
                supplier_name = _get_excel_cell(row, col_map, 'supplier')
                supplier = _find_or_create_supplier(supplier_name)
                raw_price_cell = row[col_map['price']] if ('price' in col_map and col_map['price'] < len(row)) else None
                parsed_price, price_err = parse_non_negative_price(
                    raw_price_cell,
                    default=(material.price or 0),
                    field_label='预估单价',
                )
                if price_err is not None:
                    db.session.rollback()
                    return api_error(f'第 {row_idx} 行：{price_err}')
                price = round_to_2_decimals(parsed_price)
                amount = round_money_product(quantity, price)
                try:
                    fields = resolve_purchase_request_line_fields({
                        'contract_no': _get_excel_cell(row, col_map, 'contract_no'),
                        'project_name': _get_excel_cell(row, col_map, 'project_name'),
                        'remark': _get_excel_cell(row, col_map, 'remark'),
                    })
                except ValidationError:
                    db.session.rollback()
                    return api_error(f'第 {row_idx} 行合同编号、工程名称或备注超过允许长度')
                except ValueError as exc:
                    db.session.rollback()
                    return api_error(f'第 {row_idx} 行：{exc}')
                order.total_amount = (order.total_amount or 0) + amount
                db.session.add(PurchaseRequestItem(
                    purchase_request_id=order.id,
                    material_id=material.id,
                    material_name=material.name,
                    material_code=material.code,
                    spec=material.spec or '',
                    quantity=quantity,
                    unit_id=material.unit_id,
                    estimated_price=price,
                    estimated_amount=amount,
                    supplier_id=supplier.id if supplier else None,
                    supplier_name=supplier.name if supplier else supplier_name or None,
                    contract_no=fields.contract_no or None,
                    project_name=fields.project_name or None,
                    remark=fields.remark or '',
                ))
                item_count += 1
            db.session.commit()
            return _import_result('采购申请单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'采购申请导入失败: {e}')
            return api_error(f'采购申请导入失败，请稍后重试或联系管理员')
