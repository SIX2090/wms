#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 售后出库（after_sale_out）域路由。
#
# 批量拆分模式：与合同（contract）域一致，采用「register_after_sale_out_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 after_sale_out_list、
# add_after_sale_out_order、complete_after_sale_out_order 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（AfterSaleOutOrder 模型、AfterSaleOutOrderItem、
#   各辅助函数 _get_order_list_filters / _apply_status_date_filters / api_error /
#   _workbook_response / validate_excel_extension / validate_excel_size /
#   _read_import_sheet / _get_excel_cell / _get_excel_number / _order_no_from_row 等）
#   在各路由函数内延迟导入（请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_xxx_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

import json

from collections import Counter
from flask import g, flash, jsonify, redirect, render_template, request, url_for
from flask_login import login_required

from db import db
from services.import_validation import InactiveMaterialImportError
from services.web_document_idempotency import (web_document_idempotent,
                                                   web_document_command_idempotent, stage_document_response)
from utils import require_role
from utils import round_money_product


def _after_sale_edit_line_id(value):
    if value is None or value == '':
        return None
    if type(value) is int:
        line_id = value
    elif (isinstance(value, str) and len(value.strip()) <= 19
          and value.strip().isascii() and value.strip().isdigit()):
        line_id = int(value.strip())
    else:
        raise ValueError('售后明细标识无效')
    if not 0 < line_id < 2**63:
        raise ValueError('售后明细标识无效')
    return line_id


# no-test:reason=路由注册辅助函数，能力由 after_sale_out_* 各路由测试覆盖
def register_after_sale_out_routes(app):
    def _out_label(order):
        from models import DocumentPushLine
        linked = DocumentPushLine.query.filter_by(
            target_document_type='after_sale_out', target_document_id=order.id,
            source_document_type='sales_return', status='active').first()
        return '售后补发单' if linked else '售后出库单'

    @app.route('/after_sale_out/source_options')
    @require_role('warehouse')
    @login_required
    def after_sale_source_options():
        from app import SalesOrder, OutOrder, Customer, api_error
        from sqlalchemy.orm import joinedload
        kind = request.args.get('type', 'sales')
        search = (request.args.get('search') or '').strip()
        page = max(1, request.args.get('page', 1, type=int) or 1)
        if kind == 'sales':
            query = SalesOrder.query.options(joinedload(SalesOrder.customer))
            if search:
                query = query.outerjoin(Customer).filter(db.or_(
                    SalesOrder.order_no.contains(search), Customer.name.contains(search)))
            query = query.order_by(SalesOrder.id.desc())
        elif kind == 'out':
            query = OutOrder.query.filter(OutOrder.business_type == '销售出库')
            if search:
                query = query.filter(db.or_(OutOrder.order_no.contains(search), OutOrder.customer.contains(search)))
            query = query.order_by(OutOrder.id.desc())
        else:
            return api_error('无效的来源单据类型')
        pagination = query.paginate(page=page, per_page=20, error_out=False)
        labels = {'draft':'草稿', 'confirmed':'已确认', 'closed':'已结案',
                  'cancelled':'已取消', 'pending':'草稿', 'completed':'已完成'}
        return jsonify(status='success', items=[{
            'id':row.id, 'order_no':row.order_no,
            'customer':(row.customer.name if row.customer else '') if kind == 'sales' else (row.customer or ''),
            'date':row.date.isoformat() if row.date else '',
            'status':labels.get(row.status, row.status or ''),
        } for row in pagination.items], total=pagination.total, page=pagination.page,
            page_size=20, total_pages=pagination.pages)

    @app.route('/after_sale_out')
    @login_required
    def after_sale_out_list():
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, Material,
                         _apply_status_date_filters, _get_order_list_filters,
                         _status_from_search_keyword)
        from sqlalchemy.orm import selectinload, joinedload
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        # per_page 必须有下限保护，传入 0 或负数会让 paginate 抛 ValueError 导致接口 500
        per_page = max(1, per_page)
        if per_page not in [10, 20, 50, 100, 200]:
            per_page = 20
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        allowed_sorts = {'order_no', 'date', 'customer', 'reason', 'status', 'created_at', 'total_amount'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = AfterSaleOutOrder.query.options(
            selectinload(AfterSaleOutOrder.items).joinedload(AfterSaleOutOrderItem.material)
        )
        query = _apply_status_date_filters(query, AfterSaleOutOrder, status_filter, date_start, date_end)
        if search:
            search_like = f'%{search}%'
            status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
            conditions = [
                AfterSaleOutOrder.order_no.like(search_like),
                AfterSaleOutOrder.customer.like(search_like),
                AfterSaleOutOrder.items.any(AfterSaleOutOrderItem.replacement_box_no.like(search_like)),
                AfterSaleOutOrder.contact.like(search_like),
                AfterSaleOutOrder.phone.like(search_like),
                AfterSaleOutOrder.reason.like(search_like),
                AfterSaleOutOrderItem.contract_no.like(search_like),
                AfterSaleOutOrderItem.project_name.like(search_like),
                AfterSaleOutOrder.remark.like(search_like),
                AfterSaleOutOrderItem.contract_no.like(search_like),
                Material.code.like(search_like),
                Material.name.like(search_like),
                Material.spec.like(search_like),
            ]
            if status_from_search:
                conditions.append(AfterSaleOutOrder.status == status_from_search)
            query = query.outerjoin(
                AfterSaleOutOrderItem, AfterSaleOutOrderItem.after_sale_out_order_id == AfterSaleOutOrder.id
            ).outerjoin(Material, AfterSaleOutOrderItem.material_id == Material.id).filter(db.or_(*conditions)).distinct()
        sort_col = getattr(AfterSaleOutOrder, sort_by, AfterSaleOutOrder.created_at)
        query = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc())
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        filters = {
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
        }
        from models import DocumentPushLine
        exchanges = {row[0] for row in DocumentPushLine.query.with_entities(DocumentPushLine.target_document_id).filter_by(
            source_document_type='sales_return', target_document_type='after_sale_out', status='active').filter(
                DocumentPushLine.target_document_id.in_([doc.id for doc in pagination.items]))}
        return render_template('after_sale_out.html', exchange_ids=exchanges, pagination=pagination, filters=filters, sort_by=sort_by, sort_order=sort_order, per_page=per_page)

    @app.route('/after_sale_out/<int:id>')
    @login_required
    def after_sale_out_detail(id):
        from app import (AfterSaleOutOrder, DocumentPushLine, get_recent_operation_logs,
                         validate_inventory_warehouse, get_warehouse_stock_quantities)
        order = AfterSaleOutOrder.query.get_or_404(id)
        push_links = DocumentPushLine.query.filter_by(
            target_document_type='after_sale_out', target_document_id=order.id, status='active'
        ).all()
        push_source = next(iter(push_links), None)
        from services.sales_returns import original_return_boxes
        return_boxes = original_return_boxes(push_links)
        warehouse, _error = validate_inventory_warehouse(order.warehouse or '')
        warehouse_stock = get_warehouse_stock_quantities(warehouse) if warehouse else None
        return render_template('after_sale_out_detail.html', order=order, push_source=push_source,
                               return_boxes=return_boxes, warehouse_stock=warehouse_stock, operation_logs=get_recent_operation_logs('after_sale_out_order', id, document_created_at=order.created_at))

    @app.route('/after_sale_out/<int:id>/print')
    @login_required
    def print_after_sale_out(id):
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, Material,
                         _fmt_date, _material_row_common, _operator_name,
                         _render_generic_document_print)
        from sqlalchemy.orm import selectinload, joinedload
        order = AfterSaleOutOrder.query.options(
            joinedload(AfterSaleOutOrder.operator),
            selectinload(AfterSaleOutOrder.items).joinedload(AfterSaleOutOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        from models.documents import DocumentPushLine
        from services.sales_returns import original_return_boxes
        boxes = original_return_boxes(DocumentPushLine.query.filter_by(
            target_document_type='after_sale_out', target_document_id=order.id, status='active').all())
        rows = [_material_row_common(item, extra={
            'original_box': boxes.get(item.id) or '待核对',
            'replacement_box': item.replacement_box_no or '待核对',
        }) for item in order.items]
        total_amount = (order.total_amount if order.total_amount is not None
                        else sum(row.get('amount', 0) or 0 for row in rows))
        from services.document_contracts import document_terms
        terms = document_terms(order)
        return _render_generic_document_print({
            'title': '售后补发单' if boxes else '售后出库单',
            'subtitle': 'AFTER-SALE OUTBOUND',
            'number_label': '出库单号',
            'number': order.order_no,
            'date_label': '出库日期',
            'date': _fmt_date(order.date),
            'status': order.status,
            'info': [
                ('合同编号', terms[0]), ('工程名称', terms[1]),
                ('客户名称', order.customer or ''),
                ('联系人', order.contact or ''),
                ('联系电话', order.phone or ''),
                ('售后原因', order.reason or ''),
                ('制单人', _operator_name(order)),
                ('总金额', f'{total_amount:.2f}'),
            ],
            'remark': order.remark or '',
            'columns': [
                *([('original_box', '原退箱号', ''), ('replacement_box', '实际补发箱号', '')] if boxes else []),
                ('code', '物料编码', ''),
                ('name', '物料名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('quantity', '出库数量', 'right'),
                ('price', '单价', 'right money'),
                ('amount', '金额', 'right money'),
                ('remark', '备注', ''),
            ],
            'rows': rows,
            'total_amount': total_amount,
            'signatures': ['制单', '客户签收', '售后', '仓库'],
        })

    @app.route('/after_sale_out/add')
    @require_role('warehouse')
    @login_required
    def after_sale_out_add_page():
        from datetime import datetime
        from app import (Customer, Material, Unit, generate_order_no,
                         get_active_warehouses, get_default_warehouse,
                         get_warehouse_stock_quantities, location_management_enabled,
                         serialize_customer, serialize_material_with_stock, serialize_unit)
        from sqlalchemy.orm import joinedload
        materials = Material.query.options(joinedload(Material.unit)).filter(Material.status != 'inactive').order_by(Material.code.asc()).limit(500).all()
        units = Unit.query.all()
        customers = Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all()
        order_no = generate_order_no('ASO')
        order_date = datetime.now().strftime('%Y-%m-%d')
        from app import price_dimension_enabled
        prices_visible = price_dimension_enabled()
        as_add_wh = get_default_warehouse()
        as_add_stock_map = get_warehouse_stock_quantities(as_add_wh) if as_add_wh else None
        return render_template(
                              'after_sale_out_add.html',
                              page_title='新增售后出库单',
                              order=None,
                              materials=[serialize_material_with_stock(material, as_add_wh, as_add_stock_map, quantity_only=not prices_visible)
                                         for material in materials],
                              units=[serialize_unit(unit) for unit in units],
                              customers=[serialize_customer(customer) for customer in customers],
                              warehouses=get_active_warehouses(),
                              default_warehouse=get_default_warehouse(),
                              location_management_enabled=location_management_enabled(),
                              order_id=None, order_no=order_no, order_date=order_date,
                              initial_items=[])

    # Existing drafts share this GET view with read-only users. Writes stay warehouse-only.
    @app.route('/after_sale_out/<int:id>/edit')
    @login_required
    def after_sale_out_edit_page(id):
        from app import price_dimension_enabled
        prices_visible = price_dimension_enabled()
        from datetime import date
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, Customer,
                         Material, Unit, get_active_warehouses, get_default_warehouse,
                         get_warehouse_stock_quantities, location_management_enabled, serialize_customer,
                         serialize_material_with_stock, serialize_unit,
                         validate_inventory_warehouse, SalesOrder, OutOrder)
        from sqlalchemy.orm import joinedload
        order = AfterSaleOutOrder.query.options(
            joinedload(AfterSaleOutOrder.items).joinedload(AfterSaleOutOrderItem.material).joinedload(Material.unit)
        ).get_or_404(id)
        if order.status != 'pending':
            flash('只有待完成的售后出库单可以编辑。', 'warning')
            return redirect(url_for('after_sale_out_detail', id=id))
        materials = Material.query.options(joinedload(Material.unit)).order_by(Material.code.asc()).limit(500).all()
        _loaded_ids = {m.id for m in materials}
        _need_ids = {it.material_id for it in (order.items or []) if it.material_id and it.material_id not in _loaded_ids}
        if _need_ids:
            materials.extend(Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(_need_ids)).all())
        units = Unit.query.all()
        customers = Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all()
        # BUG-2026-10-17-015-F07：编辑页同样按单据仓库口径展示库存，
        # 否则 A 仓单据显示全局合计，前端放行超量、提交才被后端拒绝。
        edit_warehouse, _wh_err = validate_inventory_warehouse(order.warehouse or '')
        edit_stock_map = get_warehouse_stock_quantities(edit_warehouse) if edit_warehouse else {}
        initial_items = []
        for item in order.items:
            material = item.material
            initial_items.append({
                'material_code': material.code if material else '',
                'material_name': material.name if material else '',
                'spec': material.spec if material else '',
                'unit_name': material.unit.name if material and material.unit else '',
                'stock': (float(edit_stock_map.get(material.id, 0) or 0) if material and edit_warehouse
                          else (float(material.stock or 0) if material else 0)),
                'line_id': item.id,
                'quantity': float(item.quantity or 0),
                **({'price': float(item.price or 0), 'amount': item.amount} if prices_visible else {}),
                'remark': item.remark or '',
            })
        return render_template(
            'after_sale_out_add.html',
            page_title='编辑' + _out_label(order),
            order=order,
            materials=[serialize_material_with_stock(material, edit_warehouse, edit_stock_map, quantity_only=not prices_visible)
                       for material in materials],
            units=[serialize_unit(unit) for unit in units],
            customers=[serialize_customer(customer) for customer in customers],
            warehouses=get_active_warehouses(),
            default_warehouse=get_default_warehouse(),
            location_management_enabled=location_management_enabled(),
            order_id=order.id,
            order_no=order.order_no,
            order_date=(order.date if order.date else date.today()).strftime('%Y-%m-%d'),
            initial_items=initial_items,
            source_sales_order=db.session.get(SalesOrder, order.source_sales_order_id) if order.source_sales_order_id else None,
            source_out_order=db.session.get(OutOrder, order.source_out_order_id) if order.source_out_order_id else None)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/after_sale_out/add', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_idempotent
    def add_after_sale_out_order():
        from datetime import date
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, DocumentPushLine,
                         Material, OutOrder, SalesOrder, _clean_int,
                         assert_warehouse_active, api_error,
                         generate_order_no, get_default_warehouse, location_management_enabled,
                         log_operation,
                         parse_date_value, parse_float_value, round_to_2_decimals,
                         validate_inventory_warehouse)
        from flask_login import current_user
        try:
            payload = request.get_json(silent=True)
            data = payload if isinstance(payload, dict) else request.form
            order_id = data.get('order_id')
            if order_id in ('', 'None', 'null'):
                order_id = None
            elif order_id:
                try:
                    order_id = int(order_id)
                except (TypeError, ValueError):
                    order_id = None

            order_no = (data.get('order_no') or '').strip()
            order_date = parse_date_value(data.get('date'), date.today())
            if not order_date:
                return api_error('日期格式不正确，请重新选择日期')
            if order_date > date.today():
                return api_error('出库日期不能晚于今天')
            customer = (data.get('customer') or '').strip()
            contact = (data.get('contact') or '').strip()
            phone = (data.get('phone') or '').strip()
            reason = (data.get('reason') or '').strip()
            remark = (data.get('remark') or '').strip()
            # BUG-2026-08-02-005 修复：售后出库仓库必填，模型字段已存在但之前闲置。
            # P1-6（2026-09-25）：同时收 warehouse_id（ID 优先）与 warehouse 名称（旧客户端兜底）
            warehouse = (data.get('warehouse') or '').strip()
            raw_warehouse_id = data.get('warehouse_id')
            # P1-BUGFIX: 库位（开启库位管理时必填，AGENTS.md 规则二）
            location = (data.get('location') or '').strip()
            source_sales_order_id = _clean_int(data.get('source_sales_order_id'))
            source_out_order_id = _clean_int(data.get('source_out_order_id'))
            if source_sales_order_id and not db.session.get(SalesOrder, source_sales_order_id):
                return jsonify({'status': 'error', 'msg': '来源销售订单不存在'}), 400
            if source_out_order_id and not db.session.get(OutOrder, source_out_order_id):
                return jsonify({'status': 'error', 'msg': '来源销售出库单不存在'}), 400

            # BUG-2026-08-02-005 修复：仓库必填，未填写时自动带入默认仓库，无默认仓库则拒绝保存。
            if not warehouse and not raw_warehouse_id:
                default_wh = get_default_warehouse()
                if default_wh:
                    warehouse = default_wh.name
            if not warehouse and not raw_warehouse_id:
                return jsonify({'status': 'error', 'msg': '请选择仓库'}), 400
            # P1-6：ID 优先解析（JSON 模式下 warehouse_id 可能是 int，不可 .strip()）
            if raw_warehouse_id:
                wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
                if wh_err:
                    return jsonify({'status': 'error', 'msg': wh_err}), 400
                warehouse = wh_obj.name
            # BUG-2026-08-16-014：仓库必须处于启用状态（与完成路由/其他单据一致）
            wh_ok, wh_msg = assert_warehouse_active(warehouse, allow_empty=False)
            if not wh_ok:
                return jsonify({'status': 'error', 'msg': wh_msg}), 400
            # BUG-2026-08-16-014：库位管理启用时库位必填（AGENTS.md 规则二），
            # 否则草稿无法录入库位，完成路由的库位门禁会卡死工作流。
            if location_management_enabled() and not location:
                return jsonify({'status': 'error', 'msg': '库位管理已启用，请选择库位'}), 400

            if order_id:
                order = db.session.get(AfterSaleOutOrder, order_id)
                if not order:
                    return api_error('售后出库单不存在，请刷新后重试')
                order_no = order.order_no
                if order.status != 'pending':
                    return api_error('已完成的售后出库单不能修改')
                if DocumentPushLine.query.filter_by(
                    target_document_type='after_sale_out', target_document_id=order.id, status='active'
                ).first():
                    return jsonify({'status': 'error', 'msg': '下推生成的售后出库草稿必须从来源单重新选择明细，不能通过普通编辑接口重建明细。'}), 409
            else:
                order_no = generate_order_no('ASO')
                order = AfterSaleOutOrder.query.filter_by(order_no=order_no).first()
                if order:
                    if order.status != 'pending':
                        return api_error('售后出库单号已存在，不能重复保存')
                    db.session.rollback()
                    return api_error('售后出库单号已存在，不能覆盖原单据。请刷新新增页面后重试；编辑原单请从原单据打开。', 409)
                else:
                    order = AfterSaleOutOrder(
                        order_no=order_no,
                        status='pending',
                        operator_id=current_user.id
                    )
            db.session.add(order)
            db.session.flush()

            order.order_no = order_no
            order.date = order_date
            # customer字段已移除，使用department和purpose代替
            order.customer = customer
            order.contact = contact
            order.phone = phone
            order.reason = reason
            order.source_sales_order_id = source_sales_order_id
            order.source_out_order_id = source_out_order_id
            order.warehouse = warehouse
            order.location = location
            order.responsibility = (data.get('responsibility') or '').strip() or None
            order.customer_feedback = (data.get('customer_feedback') or '').strip() or None
            order.remark = remark

            items_data = []
            if isinstance(payload, dict):
                items_data = payload.get('items', []) or []
            elif request.form.get('items'):
                try:
                    items_data = json.loads(request.form.get('items', '[]'))
                except json.JSONDecodeError:
                    items_data = []

            if not items_data:
                db.session.rollback()
                return api_error('请至少添加一条售后出库明细')

            existing_items = {item.id: item for item in order.items}
            identified_edit = any('line_id' in item_data for item_data in items_data)
            try:
                line_ids = [_after_sale_edit_line_id(item_data.get('line_id')) for item_data in items_data]
            except ValueError as exc:
                db.session.rollback()
                return api_error(str(exc))
            owned_ids = [line_id for line_id in line_ids if line_id is not None]
            if (len(owned_ids) != len(set(owned_ids))
                    or any(line_id not in existing_items for line_id in owned_ids)
                    or (not order_id and owned_ids)):
                db.session.rollback()
                return api_error('售后明细标识重复或不属于当前单据，请刷新后重试')
            if order_id and identified_edit and not getattr(g, 'document_edit_guard', None):
                db.session.rollback()
                return api_error('编辑状态已失效，请重新打开单据后重试', 409)
            financial_change = not order_id or not identified_edit or set(owned_ids) != set(existing_items)
            for existing_item in list(order.items):
                if not identified_edit or existing_item.id not in owned_ids:
                    db.session.delete(existing_item)
            db.session.flush()

            existing_material_counts = Counter(row.material_id for row in existing_items.values())
            total_amount = 0
            for row_no, item_data in enumerate(items_data):
                material_code = (item_data.get('code') or item_data.get('material_code') or '').strip()
                material = Material.query.filter_by(code=material_code).first()
                if not material:
                    db.session.rollback()
                    return api_error(f'物料 {material_code} 不存在')
                old_item = existing_items.get(line_ids[row_no]) if identified_edit else None
                if material.status == 'inactive' and not existing_material_counts[material.id]:
                    db.session.rollback()
                    return api_error(f'物料 {material_code} 已停用，不能新增明细')
                if material.status == 'inactive':
                    existing_material_counts[material.id] -= 1
                if old_item is not None and old_item.material_id != material.id:
                    db.session.rollback()
                    return api_error('原售后明细不能更换物料，请新增明细后移除原行')
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, item_data.get('quantity'))
                except ValueError as error:
                    db.session.rollback()
                    return api_error(f'{material.code} {material.name}：{error}')
                quantity = parse_float_value(item_data.get('quantity'), 0)
                if quantity <= 0:
                    db.session.rollback()
                    return api_error(f'物料 {material_code} 的数量必须大于0')
                from app import price_dimension_enabled
                from utils import parse_non_negative_price
                price, price_err = parse_non_negative_price(
                    item_data.get('price') if price_dimension_enabled() else None,
                    default=(old_item.price if old_item is not None else material.price or 0),
                    field_label='单价', item_label=f'物料 {material_code} 的',
                )
                if price_err:
                    db.session.rollback()
                    return api_error(price_err)
                quantity_unchanged = old_item is not None and quantity == old_item.quantity
                price_unchanged = old_item is not None and price == old_item.price
                row_financial_change = not quantity_unchanged or not price_unchanged
                if quantity_unchanged:
                    quantity = old_item.quantity
                if price_unchanged:
                    price = old_item.price
                amount = (old_item.amount
                    if old_item is not None and not row_financial_change and old_item.amount is not None
                    else round_money_product(quantity, price))
                financial_change = financial_change or row_financial_change
                total_amount = round_to_2_decimals(total_amount + amount)
                values = dict(
                    after_sale_out_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=amount,
                    remark=(item_data.get('remark') or '').strip() or None
                )
                if old_item is not None:
                    item = old_item
                    for field, value in values.items():
                        setattr(item, field, value)
                else:
                    item = AfterSaleOutOrderItem(**values)
                    db.session.add(item)

            if financial_change or order.total_amount is None:
                order.total_amount = round_to_2_decimals(total_amount)
            try:
                db.session.flush()
                response_payload = {'status': 'success', 'msg': '保存成功', 'id': order.id, 'order_no': order.order_no}
                if (request.get_json(silent=True) or {}).get('save_and_complete') is True:
                    from services.web_document_idempotency import _post_saved_stock
                    return _post_saved_stock(order, response_payload, 'complete_after_sale_out_order')
                stage_document_response(response_payload, stock_family='after_sale_out', stock_document=order)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return api_error('保存失败，请稍后重试')
            log_operation('保存售后出库单', f'售后出库单：{order.order_no}', 'after_sale_out_order', order.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/after_sale_out/<int:id>/complete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def complete_after_sale_out_order(id):
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from app import (AfterSaleOutOrder, Warehouse, _acquire_order_write_lock, allow_negative_stock,
                         api_error, assert_warehouse_active,
                         get_default_warehouse, get_warehouse_stock_quantities,
                         is_stock_sufficient, location_management_enabled, log_operation,
                         normalize_stock_quantity,
                         _material_stock_unattributed)
        from app import DocumentPushLine, InOrder, Material
        from services.sales_returns import RETURN_KIND, exchange_return_error
        # P2-3 收敛：库存三账（总账+流水+库位账）写入唯一入口。
        from services.warehouse_stock_service import apply_stock_delta
        from sqlalchemy.orm import selectinload
        order = AfterSaleOutOrder.query.get_or_404(id)
        try:
            if order.status != 'pending':
                return api_error('该售后出库单已提交，不能重复操作')
            if not order.items:
                return api_error('请至少添加一条售后出库明细')

            locked, ok = _acquire_order_write_lock(
                AfterSaleOutOrder, id, 'pending', selectinload(AfterSaleOutOrder.items)
            )
            if not ok:
                return jsonify({'status': 'error', 'msg': '该售后出库单状态已变化，不能重复完成'}), 409
            order = locked
            exchange_links = DocumentPushLine.query.filter_by(
                source_document_type=RETURN_KIND, target_document_type='after_sale_out',
                target_document_id=order.id, status='active',
            ).all()
            if exchange_links:
                source_ids = {link.source_document_id for link in exchange_links}
                target_ids = {link.target_item_id for link in exchange_links}
                source = (db.session.get(InOrder, next(iter(source_ids))) if len(source_ids) == 1 else None)
                source_items = {item.id: item for item in source.items} if source else {}
                if (not source or len(exchange_links) != len(order.items) or
                        target_ids != {item.id for item in order.items} or any(
                            link.target_document_no != order.order_no or link.source_document_no != source.order_no
                            or link.source_item_id not in source_items for link in exchange_links)):
                    db.session.rollback()
                    return api_error('补发单与原退货明细的关联待核，请先核对原单', 409)
                reason = exchange_return_error(source, [source_items[link.source_item_id] for link in exchange_links],
                                               order.customer_id)
                if reason:
                    db.session.rollback()
                    return api_error(reason, 409)
            from services.device_quantities import check_device_quantity
            try:
                links_by_item = {link.target_item_id: link for link in exchange_links}
                for item in order.items:
                    link = links_by_item.get(item.id)
                    original = source_items[link.source_item_id] if link else None
                    check_device_quantity(item.material, item.quantity, serialized=bool(original and original.box_no))
                    if original and (original.box_no or item.replacement_box_no):
                        from services.sales_returns import check_replacement_box
                        check_replacement_box(original, item.material_id, item.replacement_box_no, exclude_item_id=item.id)
                    if original:
                        check_device_quantity(original.material, item.quantity, serialized=bool(original.box_no))
            except ValueError as error:
                db.session.rollback()
                return api_error(str(error), 400)
            from datetime import date as _today_date
            if order.date and order.date > _today_date.today():
                db.session.rollback()
                return api_error('出库日期不能晚于今天')

            # BUG-2026-08-02-006 修复：售后出库完成时仓库必填校验，与出库单一致。
            # 存量未填仓库的 pending 单据完成时先自动带入默认仓库，无默认仓库才拒绝。
            if not order.warehouse:
                default_wh = get_default_warehouse()
                if default_wh:
                    order.warehouse = default_wh.name
            if not order.warehouse:
                db.session.rollback()
                return api_error('请选择仓库')

            wh_ok, wh_err = assert_warehouse_active(order.warehouse, allow_empty=False)
            if not wh_ok:
                db.session.rollback()
                return api_error(wh_err or '仓库已停用，请先切换有效仓库')

            # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
            if location_management_enabled() and not (order.location or '').strip():
                db.session.rollback()
                return api_error('库位管理已启用，请选择库位')

            # BUG-2026-09-19-001：完成校验改为按「单据仓库」口径（get_warehouse_stock_quantities），
            # 不再用全局 Material.stock —— 否则 A 仓库存会掩护 B 仓超卖（A11 / R2，
            # BUG-2026-08-16-009 同类）。兜底：库存全部来自无法归属仓库的历史遗留流水时
            # （warehouse_id/location 全空），仓库级必然查不到，回退全局口径，避免
            # "有库存却拒绝完成"（BUG-2026-08-18-002 同类，R2 历史脏数据兼容）。
            wh_name = (order.warehouse or '').strip()
            from services.warehouse_identity import resolve_warehouse_text
            wh_obj = resolve_warehouse_text(wh_name, strict=True) if wh_name else None
            warehouse_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj else None
            # BUG-2026-10-17-013-F01：按物料合计校验，避免多行同物料逐行通过、
            # 合计超过单仓库存（审计 I2）。
            required_by_material = {}
            for item in order.items:
                required_by_material[item.material_id] = (
                    required_by_material.get(item.material_id, 0)
                    + normalize_stock_quantity(item.quantity or 0))
            for material_id, quantity in required_by_material.items():
                material = db.session.get(Material, material_id)
                if material:
                    if warehouse_stock is not None:
                        current_stock = normalize_stock_quantity(warehouse_stock.get(material.id, 0))
                        if (not is_stock_sufficient(current_stock, quantity)
                                and _material_stock_unattributed(material.id)):
                            # stock-truth: reason=无法归属仓库的历史遗留库存兜底，与 deduct_stock_atomic 口径一致
                            current_stock = normalize_stock_quantity(material.stock or 0)
                    else:
                        # stock-truth: reason=仓库名无法解析为仓库档案（脏数据），回退全局口径保持原行为
                        current_stock = normalize_stock_quantity(material.stock or 0)
                    if not allow_negative_stock() and not is_stock_sufficient(current_stock, quantity):
                        db.session.rollback()
                        return api_error(f'物料 {material.code} 库存不足，当前库存：{current_stock:.2f}')

            audit_checkpoint = stock_document_audit_checkpoint(order)
            for item in order.items:
                material = db.session.get(Material, item.material_id)
                if material:
                    # P2-3 收敛：总账+流水+库位账经单点入口，delta 取负（出库）。
                    # 库位键口径与存量逐字一致（(order.location or '').strip() or warehouse）。
                    ok, error_msg = apply_stock_delta(
                        material, -(item.quantity or 0),
                        transaction_type='after_sale_out',
                        reference_type='after_sale_out_order',
                        reference_id=order.id,
                        remark=f'After-sales outbound order {order.order_no}',
                        warehouse=order.warehouse,
                        location=order.location,
                    )
                    if not ok:
                        db.session.rollback()
                        return api_error(error_msg or '库存扣减失败')

            order.status = 'completed'
            try:
                stage_stock_document_snapshot(
                    order, deleting=False, operation='complete_after_sale_out',
                    checkpoint=audit_checkpoint, reason='完成售后出库',
                )
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return api_error('提交失败，请稍后重试')
            label = _out_label(order)
            log_operation(label + '完成', f'{label}：{order.order_no}', 'after_sale_out_order', order.id)
            return jsonify({'status': 'success', 'msg': '提交成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/after_sale_out/<int:id>/revert', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def revert_after_sale_out_order(id):
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from app import (AfterSaleOutOrder, _acquire_order_write_lock, api_error,
                         log_operation)
        # P2-3 收敛：反提交经同一入口，delta 取正与 complete 严格对称。
        from services.warehouse_stock_service import apply_stock_delta, _reverse_recorded_order_stock
        from sqlalchemy.orm import selectinload
        order = AfterSaleOutOrder.query.get_or_404(id)
        try:
            if order.status != 'completed':
                return api_error('只有已完成的售后出库单可以反提交')

            locked, ok = _acquire_order_write_lock(
                AfterSaleOutOrder, id, 'completed', selectinload(AfterSaleOutOrder.items)
            )
            if not ok:
                return jsonify({'status': 'error', 'msg': '该售后出库单状态已变化，不能重复反提交'}), 409
            order = locked

            audit_checkpoint = stock_document_audit_checkpoint(order)
            recorded_result = _reverse_recorded_order_stock(order)
            if recorded_result is not None and not recorded_result[0]:
                db.session.rollback()
                return api_error(recorded_result[1])
            if recorded_result is None:
                for item in order.items:
                    if item.material and (item.quantity or 0) > 0:
                        # P2-3 收敛：库存还原经单点入口（库位还原由入口内部完成，
                        # 库位键口径与存量逐字一致）。
                        ok, err = apply_stock_delta(
                            item.material,
                            item.quantity or 0,
                            transaction_type='revert_after_sale_out',
                            reference_type='after_sale_out_order',
                            reference_id=order.id,
                            remark=f'反提交售后出库 {order.order_no}',
                            warehouse=order.warehouse,
                            location=order.location,
                        )
                        if not ok:
                            db.session.rollback()
                            return api_error(err or '库存恢复失败')

            order.status = 'pending'
            stage_stock_document_snapshot(
                order, deleting=False, operation='revert_after_sale_out',
                checkpoint=audit_checkpoint, reason='反提交售后出库',
            )
            db.session.commit()
            label = _out_label(order)
            log_operation(label + '反提交', f'{label}：{order.order_no}', 'after_sale_out_order', order.id)
            return jsonify({'status': 'success', 'msg': '反提交成功，库存已恢复'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'售后出库反提交失败: {e}')
            return api_error('反提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/after_sale_out/<int:id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_after_sale_out_order(id):
        from services.draft_stock_guard import DraftStockConflict
        from datetime import datetime
        from app import (AfterSaleOutOrder, StockTransaction, _acquire_order_write_lock,
                         _release_document_push_lines, api_error, log_operation)
        from services.document_stock_audit import stage_stock_document_snapshot
        from sqlalchemy.orm import selectinload
        order = AfterSaleOutOrder.query.get_or_404(id)
        # 与其他模块一致：仅草稿状态可删除，用 != 'pending' 而非 == 'completed'
        if order.status != 'pending':
            return api_error('只有草稿状态的售后出库单可以删除')

        try:
            # 重新锁定并校验草稿状态，防止并发完成后仍被物理删除。
            locked, ok = _acquire_order_write_lock(AfterSaleOutOrder, id, 'pending', [
                selectinload(AfterSaleOutOrder.items),
            ])
            if not ok:
                return jsonify({'status': 'error', 'msg': '该售后出库单状态已变更；已完成单请先反提交后再删除'}), 409
            order = locked

            stage_stock_document_snapshot(order, deleting=True)
            label = _out_label(order)
            _release_document_push_lines('after_sale_out', order.id, f'目标草稿 {order.order_no} 已删除')
            for item in list(order.items):
                db.session.delete(item)
            # BUG-2026-09-10-001：已反提交的单据可物理删除；同步清理完成与反提交
            # 产生的库存流水，避免库存台账保留指向已删除售后出库单的悬挂引用
            # （与 delete_in_order 对齐）。
            StockTransaction.query.filter_by(
                reference_type='after_sale_out_order', reference_id=order.id
            ).delete(synchronize_session=False)
            db.session.delete(order)
            deleted_at = datetime.now()
            db.session.commit()
            log_operation('删除' + label, f'{label}：{order.order_no}', 'after_sale_out_order', order.id, occurred_at=deleted_at)
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except DraftStockConflict as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except Exception as e:
            db.session.rollback()
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/after_sale_out/<int:id>/copy', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_command_idempotent
    def copy_after_sale_out_order(id):
        # Copy an after-sale outbound order into a new draft order.
        from datetime import date
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, api_error,
                         assert_warehouse_active, generate_order_no, log_operation, round_to_2_decimals)
        from sqlalchemy.orm import joinedload
        from flask_login import current_user
        source = AfterSaleOutOrder.query.options(
            joinedload(AfterSaleOutOrder.items).joinedload(AfterSaleOutOrderItem.material),
        ).get_or_404(id)
        if not source.items:
            return api_error('原售后出库单没有明细，不能复制')
        # PC-P2-04：复制售后出库单校验仓库与物料均处于启用状态
        if source.warehouse:
            wh_ok, wh_err = assert_warehouse_active(source.warehouse, allow_empty=False)
            if not wh_ok:
                return api_error(wh_err or '原单仓库已停用，不能直接复制')
        inactive_codes = [
            item.material.code for item in source.items
            if item.material and getattr(item.material, 'status', None) == 'inactive'
        ]
        if inactive_codes:
            return api_error(f'原售后出库单包含已停用物料（{"、".join(inactive_codes[:5])}），不能直接复制')

        try:
            new_order = AfterSaleOutOrder(
                order_no=generate_order_no('ASO'),
                date=date.today(),
                customer=source.customer,
                customer_id=source.customer_id,
                warehouse=source.warehouse or '',
                location=getattr(source, 'location', '') or '',
                contact=source.contact,
                phone=source.phone,
                reason=source.reason,
                source_sales_order_id=None,
                source_out_order_id=None,
                responsibility=source.responsibility,
                customer_feedback=source.customer_feedback,
                remark=(f'由售后出库单 {source.order_no} 复制生成'
                        + (f'；原备注：{source.remark}' if source.remark else '')),
                status='pending',
                operator_id=current_user.id,
                total_amount=0,
            )
            db.session.add(new_order)
            db.session.flush()

            copied_count = 0
            total_amount = 0
            for item in source.items:
                qty = round_to_2_decimals(item.quantity or 0)
                price = round_to_2_decimals(item.price or 0)
                amount = round_money_product(qty, price)
                db.session.add(AfterSaleOutOrderItem(
                    after_sale_out_order_id=new_order.id,
                    material_id=item.material_id,
                    quantity=qty,
                    price=price,
                    amount=amount,
                    remark=item.remark,
                    contract_id=item.contract_id,
                    contract_no=item.contract_no,
                    project_name=item.project_name,
                ))
                total_amount = round_to_2_decimals(total_amount + amount)
                copied_count += 1

            if copied_count <= 0:
                db.session.rollback()
                return api_error('原售后出库单没有有效明细，不能复制')

            new_order.total_amount = total_amount
            response_payload = {'status': 'success', 'msg': '复制成功，已生成新的售后出库草稿', 'id': new_order.id, 'order_no': new_order.order_no, 'redirect_url': url_for('after_sale_out_detail', id=new_order.id)}
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('复制售后出库单', f'{source.order_no} -> {new_order.order_no}', 'after_sale_out_order', new_order.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'复制售后出库单失败: {e}')
            return api_error('复制失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/after_sale_out/batch_delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_delete_after_sale_out():
        from services.draft_stock_guard import DraftStockConflict
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, StockTransaction,
                         _acquire_order_write_lock, api_error,
                         _release_document_push_lines, log_operation)
        from services.document_stock_audit import stage_stock_document_snapshot
        from sqlalchemy.orm import selectinload
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的售后出库单')

        orders = AfterSaleOutOrder.query.filter(AfterSaleOutOrder.id.in_(ids)).all()
        # 与其他模块一致：仅草稿状态可删除
        blocked = [order.order_no for order in orders if order.status != 'pending']
        if blocked:
            return api_error('以下售后出库单非草稿状态，不能删除：' + '、'.join(blocked))

        deleted_count = 0
        skipped = []
        # 逐条加写锁并独立提交，单点失败仅回滚自身，不影响其余单据。
        for order_id in ids:
            order_no = None
            try:
                locked, ok = _acquire_order_write_lock(
                    AfterSaleOutOrder, order_id, 'pending', selectinload(AfterSaleOutOrder.items)
                )
                if not ok or locked is None:
                    existing = AfterSaleOutOrder.query.get(order_id)
                    order_no = existing.order_no if existing else f'ID:{order_id}'
                    skipped.append(f'{order_no}(状态已变更)')
                    db.session.rollback()
                    continue
                order = locked
                order_no = order.order_no
                stage_stock_document_snapshot(order, deleting=True, reason='批量草稿删除')
                _release_document_push_lines('after_sale_out', order.id, f'目标草稿 {order.order_no} 已批量删除')
                for item in list(order.items):
                    db.session.delete(item)
                # BUG-2026-09-10-001：同步清理该售后出库单完成/反提交产生的库存流水
                StockTransaction.query.filter_by(
                    reference_type='after_sale_out_order', reference_id=order.id
                ).delete(synchronize_session=False)
                db.session.delete(order)
                db.session.commit()
                deleted_count += 1
            except DraftStockConflict as exc:
                db.session.rollback()
                skipped.append(f'{order_no or f"ID:{order_id}"}({exc})')
            except Exception:
                db.session.rollback()
                skipped.append(f'{order_no or f"ID:{order_id}"}(错误)')
                app.logger.exception('批量删除售后出库单失败: ID=%s', order_id)

        msg = f'批量删除完成，共删除 {deleted_count} 张售后出库单'
        if skipped:
            msg += f'，跳过 {len(skipped)} 张：{", ".join(skipped[:10])}'
        log_operation('批量删除售后出库单', f'共删除 {deleted_count} 张售后出库单', 'after_sale_out_order')
        return jsonify({'status': 'success', 'msg': msg, 'deleted': deleted_count, 'skipped': skipped})

    @app.route('/export/template/after_sale_out')
    @login_required
    def export_after_sale_out_template():
        from app import _workbook_response
        return _workbook_response(
            'after_sale_out_template.xlsx',
            '售后出库导入模板',
            ['单据编号', '日期', '客户', '联系人', '电话', '售后原因', '物料编码', '物料名称', '规格', '单位', '数量', '单价', '备注', '仓库', '库位'],
            [['ASO24010001', '2024-01-01', '示例客户', '李四', '13800138000', '售后换货', 'MAT001', '示例物料', '规格A', '个', 1, 0, '', '', '']],
        )

    @app.route('/after_sale_out/download_template')
    @login_required
    def download_after_sale_out_template():
        from app import _workbook_response
        return _workbook_response(
            'after_sale_out_template.xlsx',
            '售后出库导入模板',
            ['单据编号', '日期', '客户', '联系人', '电话', '售后原因', '物料编码', '物料名称', '规格', '单位', '数量', '单价', '备注', '仓库', '库位'],
            [['ASO24010001', '2024-01-01', '示例客户', '李四', '13800138000', '售后换货', 'MAT001', '示例物料', '规格A', '个', 1, 0, '', '', '']],
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/after_sale_out/import', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def import_after_sale_out():
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, _find_or_create_customer,
                         _find_or_create_material, _get_excel_cell, _get_excel_number,
                         _import_result, _order_no_from_row, _parse_excel_date,
                         _read_import_sheet, api_error, location_management_enabled,
                         resolve_request_warehouse, round_to_2_decimals,
                         validate_excel_extension, validate_excel_size)
        from flask_login import current_user
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的售后出库文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        aliases = {
            'order_no': ['单据编号', '售后出库单号', '订单编号'],
            'date': ['日期'],
            'customer': ['客户'],
            'contact': ['联系人'],
            'phone': ['电话', '手机'],
            'reason': ['售后原因', '原因'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['数量'],
            'price': ['单价', '价格'],
            'remark': ['备注'],
            'warehouse': ['仓库', '仓库名称', '仓库编码'],
            'location': ['库位', '库位名称', '库位编码'],
        }
        try:
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            from services.device_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '售后出库单')
            if problem:
                return jsonify(status='error', msg=problem), 400
            required = {'customer', 'material_code', 'quantity'}
            if not required.issubset(col_map):
                return api_error(f'Excel表头缺少必要列（客户、物料编码、数量）。检测到的表头：{", ".join(header_row)}')
            # Validate all new row places before creating customer/material masters or drafts.
            # Old 13-column files use the configured active default, never a blank warehouse.
            row_places = {}
            order_places = {}
            warehouses = {}
            existing_orders = {}
            locations_required = location_management_enabled()
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                if (not _get_excel_cell(row, col_map, 'customer')
                        or not _get_excel_cell(row, col_map, 'material_code')
                        or _get_excel_number(row, col_map, 'quantity') <= 0):
                    continue
                explicit_no = _get_excel_cell(row, col_map, 'order_no')
                if explicit_no:
                    if explicit_no not in existing_orders:
                        existing_orders[explicit_no] = AfterSaleOutOrder.query.filter_by(order_no=explicit_no).first() is not None
                    if existing_orders[explicit_no]:
                        continue
                warehouse_value = _get_excel_cell(row, col_map, 'warehouse')
                if warehouse_value not in warehouses:
                    warehouse, error = resolve_request_warehouse({'warehouse': warehouse_value})
                    if error:
                        return api_error(f'第{row_idx}行：{error}')
                    warehouses[warehouse_value] = warehouse.name
                location = _get_excel_cell(row, col_map, 'location')
                if locations_required and not location:
                    return api_error(f'第{row_idx}行：库位管理已开启，请填写库位')
                place = (warehouses[warehouse_value], location)
                if explicit_no and explicit_no in order_places and order_places[explicit_no] != place:
                    return api_error(f'第{row_idx}行：同一售后出库单的仓库、库位必须一致')
                if explicit_no:
                    order_places[explicit_no] = place
                row_places[row_idx] = place
            from services.import_headers import import_header_conflict
            headers_by_no = {}
            orders_by_no = {}
            order_count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                customer_name = _get_excel_cell(row, col_map, 'customer')
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = _get_excel_number(row, col_map, 'quantity')
                if not customer_name or not material_code or quantity <= 0:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：客户、物料编码为空或数量不正确')
                    continue
                order_no = _order_no_from_row(row, col_map, 'order_no', 'ASO')
                conflict = import_header_conflict(headers_by_no, order_no, row_idx, {
                    '日期': _get_excel_cell(row, col_map, 'date'),
                    '客户': _get_excel_cell(row, col_map, 'customer'),
                    '联系人': _get_excel_cell(row, col_map, 'contact'),
                    '电话': _get_excel_cell(row, col_map, 'phone'),
                    '售后原因': _get_excel_cell(row, col_map, 'reason'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                order = orders_by_no.get(order_no)
                if not order:
                    if AfterSaleOutOrder.query.filter_by(order_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：售后出库单号 {order_no} 已存在')
                        continue
                    contact = _get_excel_cell(row, col_map, 'contact')
                    phone = _get_excel_cell(row, col_map, 'phone')
                    _find_or_create_customer(customer_name, contact, phone)
                    order = AfterSaleOutOrder(
                        order_no=order_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        customer=customer_name,
                        contact=contact,
                        phone=phone,
                        reason=_get_excel_cell(row, col_map, 'reason'),
                        remark=_get_excel_cell(row, col_map, 'remark'),
                        warehouse=row_places[row_idx][0],
                        location=row_places[row_idx][1],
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
                price = _get_excel_number(row, col_map, 'price', material.price or 0)
                amount = round_money_product(quantity, price)
                order.total_amount = (order.total_amount or 0) + amount
                item_remark = (_get_excel_cell(row, col_map, 'remark') or '').strip() or None
                db.session.add(AfterSaleOutOrderItem(
                    after_sale_out_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=amount,
                    remark=item_remark,
                ))
                item_count += 1
            db.session.commit()
            return _import_result('售后出库单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'售后出库导入失败: {e}')
            return api_error(f'售后出库导入失败，请稍后重试或联系管理员')
