#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 采购订单（purchase_order）域路由。
#
# 批量拆分模式：与销售（sales）/采购入库（in_order）域一致，采用
# 「register_purchase_order_routes(app)」直接在 app 上注册路由，endpoint 名保持不变
# （如 purchase_order_list、save_purchase_order、purchase_order_detail、
# create_in_order_from_purchase_order 等），与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（PurchaseOrder 模型、PurchaseOrderItem、Supplier、Material、
#   InOrder、InOrderItem、PurchaseRequest、Unit、STOCK_COMPARE_EPSILON、
#   各辅助函数 api_error / generate_order_no / log_operation / parse_date_value /
#   parse_float_value / round_to_2_decimals / _get_order_list_filters /
#   _apply_status_date_filters / _apply_header_or_item_contract_filters /
#   _find_or_create_supplier / _find_or_create_material / _read_import_sheet /
#   _get_excel_cell / _get_excel_number / _order_no_from_row / _parse_excel_date /
#   validate_excel_extension / validate_excel_size / _import_result /
#   _workbook_response / _render_generic_document_print / _material_row_common /
#   _fmt_date / _operator_name / serialize_material / serialize_supplier /
#   get_active_warehouses / get_recent_operation_logs / build_purchase_order_execution /
#   build_purchase_order_todo_summary / update_purchase_order_status /
#   validate_purchase_receive_quantity / recalculate_order_total /
#   purchase_order_status_label / purchase_order_to_in_order_enabled /
#   _create_in_order_from_purchase_order_core 等）在各路由函数内延迟导入
#   （请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_purchase_order_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

import json

from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from flask import g, flash, jsonify, redirect, render_template, request, url_for
from flask_login import login_required
from pydantic import BaseModel, Field, ValidationError

from db import db
from services.import_validation import InactiveMaterialImportError
from services.web_document_idempotency import web_document_idempotent, web_document_command_idempotent, stage_document_response
from utils import parse_non_negative_price, require_role
from utils import round_money_product


purchase_order_read_required = require_role('warehouse', 'purchase')
_PURCHASE_ORDER_SORT_FIELDS = {'order_no', 'date', 'expected_date', 'status', 'created_at', 'total_amount'}
_PURCHASE_ORDER_STATUS_FILTERS = ('pending', 'partial', 'completed', 'closed', 'open', 'overdue')


class PurchaseLineChange(BaseModel):
    action: Literal['save', 'terminate'] = 'save'
    revision: int = Field(ge=0)
    quantity: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    confirmed_quantity: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    warehouse_id: int | None = Field(default=None, gt=0)
    receipt_date: date | None = None
    reason: str = Field(min_length=1, max_length=200)


def _apply_purchase_order_status_date_filters(query, status, date_start, date_end, today):
    from app import PurchaseOrder, _apply_status_date_filters, purchase_order_overdue_filter

    if status == 'overdue':
        query = query.filter(purchase_order_overdue_filter(today))
    elif status == 'open':
        query = query.filter(PurchaseOrder.status.in_(('pending', 'partial')))
    status_for_base_filter = '' if status in ('open', 'overdue') else status
    return _apply_status_date_filters(query, PurchaseOrder, status_for_base_filter, date_start, date_end)


def _device_push_error(rows, items, keys):
    from services.device_quantities import device_line_error
    by_id = {item.id: item for item in items}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        try:
            item = by_id.get(int(next((row[k] for k in keys if row.get(k) not in (None, '')), 0)))
        except (TypeError, ValueError):
            continue
        if item and row.get('quantity') not in ('', None):
            error = device_line_error(item.material, row['quantity'], index, document='采购收货')
            if error:
                return error
    return None


def _aggregate_submitted_qty_by_item_id(rows, id_keys=('item_id', 'id'), skip_non_positive=False):
    """把「明细行列表」聚合为 {采购明细id: 累计数量}（同一 id 出现多次则累加）。

    BUG-2026-09-22-011（R6 同模式收口）：采购单下推入库有两条入口——
    `create_in_order_from_purchase_order`（按单全量/部分下推，此前用**赋值**）
    与 `create_in_order_from_selection`（多单勾选下推，此前用**累加**）。
    同一份请求体 `[{item_id:1, quantity:60}, {item_id:1, quantity:60}]`：
    赋值口径只记 60（静默少入库，用户以为入了 120）、累加口径得 120 并被
    `validate_purchase_receive_quantity` 超量校验正常拦下。两条路径行为必须
    一致，统一收敛为**累加**——累加是唯一能反映「用户实际提交总量」的口径，
    赋值会让超量校验失去输入依据。

    `skip_non_positive=True` 保留选单路径既有语义（显式 0/负数行不参与，
    全为 0 时由调用方报「请选择大于 0 的转换数量」）；按单路径 False，
    交由 `_create_in_order_from_purchase_order_core` 按 `receive_qty <= 0`
    跳过并给出各自提示，不改变原有错误文案。
    仅做解析与求和，不校验明细存在性/数量上限（由调用方各自把关）。
    """
    from app import parse_float_value, round_to_2_decimals

    result = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        raw_id = None
        for key in id_keys:
            raw_id = row.get(key)
            if raw_id not in (None, ''):
                break
        try:
            row_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        quantity = round_to_2_decimals(parse_float_value(row.get('quantity'), 0))
        if skip_non_positive and quantity <= 0:
            continue
        result[row_id] = round_to_2_decimals(result.get(row_id, 0) + quantity)
    return result


def _purchase_edit_line_id(value):
    if value is None or value == '':
        return None
    if type(value) is int:
        line_id = value
    elif (isinstance(value, str) and len(value.strip()) <= 19
          and value.strip().isascii() and value.strip().isdigit()):
        line_id = int(value.strip())
    else:
        raise ValueError('采购明细标识无效')
    if not 0 < line_id < 2**63:
        raise ValueError('采购明细标识无效')
    return line_id


# no-test:reason=路由注册辅助函数，能力由 purchase_order_* 各路由测试覆盖
def register_purchase_order_routes(app):
    @app.route('/purchase_order/followup')
    @require_role('warehouse', 'purchase', 'production')
    @login_required
    def purchase_work_order_followup():
        from app import Warehouse, get_active_warehouses
        from services.purchase_followup import work_order_purchase_followup

        warehouse_id = request.args.get('warehouse_id', type=int)
        warehouse = db.session.get(Warehouse, warehouse_id) if warehouse_id else None
        warehouse = warehouse if warehouse and warehouse.status == 'active' else None
        return render_template('purchase_work_order_followup.html', warehouses=get_active_warehouses(),
                               warehouse=warehouse, rows=work_order_purchase_followup(warehouse) if warehouse else [])

    @app.route('/purchase_order')
    @purchase_order_read_required
    @login_required
    def purchase_order_list():
        from sqlalchemy.orm import joinedload
        from app import (Material, PurchaseOrder, PurchaseOrderItem, PurchaseRequest,
                         Supplier, STOCK_COMPARE_EPSILON,
                         _apply_header_or_item_contract_filters,
                         _get_order_list_filters,
                         build_purchase_order_execution,
                         build_purchase_order_todo_summary,
                         purchase_order_status_label, round_to_2_decimals)
        # BUG-2026-07-28-003 修复：直接访问 /purchase_order 必须落到列表页；
        # 不再无脑重定向到新增页。保留 ?view=add/new 显式跳新增的兼容行为，
        # 同时支持嵌入式调用（embedded=1）保持原语义。
        view = (request.args.get('view') or '').strip().lower()
        if view in ('add', 'new'):
            return redirect(url_for('purchase_order_add_page'))
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        # per_page 必须有下限保护，传入 0 或负数会让 paginate 抛 ValueError 导致接口 500
        per_page = max(1, per_page)
        if per_page not in [10, 20, 50, 100, 200]:
            per_page = 20
        today = date.today()
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(
            _PURCHASE_ORDER_STATUS_FILTERS
        )
        supplier_id = request.args.get('supplier_id', type=int) or 0
        if sort_by not in _PURCHASE_ORDER_SORT_FIELDS:
            sort_by = 'created_at'

        query = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            joinedload(PurchaseOrder.purchase_request),
            joinedload(PurchaseOrder.items),
        )
        query = _apply_purchase_order_status_date_filters(query, status_filter, date_start, date_end, today)
        if supplier_id:
            query = query.filter(PurchaseOrder.supplier_id == supplier_id)
        if search:
            search_like = f'%{search}%'
            query = query.outerjoin(Supplier, PurchaseOrder.supplier_id == Supplier.id).outerjoin(
                PurchaseRequest, PurchaseOrder.purchase_request_id == PurchaseRequest.id
            ).filter(db.or_(
                PurchaseOrder.order_no.like(search_like),
                PurchaseOrder.remark.like(search_like),
                Supplier.name.like(search_like),
                PurchaseRequest.request_no.like(search_like),
            ))
        contract_no_filter = (request.args.get('contract_no') or '').strip()
        project_name_filter = (request.args.get('project_name') or '').strip()
        query = _apply_header_or_item_contract_filters(
            query, PurchaseOrder, PurchaseOrderItem, 'purchase_order_id',
            contract_no_filter=contract_no_filter,
            project_name_filter=project_name_filter,
        )

        sort_col = getattr(PurchaseOrder, sort_by, PurchaseOrder.created_at)
        query = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc(), PurchaseOrder.id.desc())
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        qty_stats = {}
        for order in pagination.items:
            item_execution = build_purchase_order_execution(order)
            total_qty = round(sum(item.get('order_quantity', 0) for item in item_execution.values()), 4)
            pushed_qty = round(sum(item.get('pushed_quantity', 0) for item in item_execution.values()), 4)
            completed_qty = round(sum(item.get('completed_quantity', 0) for item in item_execution.values()), 4)
            pending_receive_qty = round(sum(item.get('pending_receive_quantity', 0) for item in item_execution.values()), 4)
            remaining_to_push = round(sum(item.get('remaining_to_push', 0) for item in item_execution.values()), 4)
            if order.status == 'closed':
                execution_status = 'closed'
            elif order.status == 'completed':
                execution_status = 'completed'
            elif completed_qty > 0:
                execution_status = 'partial_completed'
            elif pushed_qty > 0:
                execution_status = 'pushed'
            else:
                execution_status = 'pending'
            active_dates = [item.confirmed_receipt_date or order.expected_date for item in order.items
                            if item_execution[item.id]['fulfilled_quantity'] + STOCK_COMPARE_EPSILON < item.quantity
                            and (item.confirmed_receipt_date or order.expected_date)]
            effective_date = min(active_dates, default=order.expected_date)
            qty_stats[order.id] = {
                'total_qty': total_qty,
                'pushed_qty': pushed_qty,
                'completed_qty': completed_qty,
                'pending_receive_qty': pending_receive_qty,
                'remaining_to_push': remaining_to_push,
                'status': execution_status,
                'received_qty': pushed_qty,
                'remaining_qty': remaining_to_push,
                'effective_date': effective_date,
            }
        suppliers = Supplier.query.order_by(Supplier.code.asc(), Supplier.id.asc()).all()
        summary = build_purchase_order_todo_summary()
        # 已下推草稿仍未入库；不得把未下推数量当成待收货数量。
        from sqlalchemy import case, func, select
        from app import _purchase_completed_receipts_subquery
        open_orders = select(PurchaseOrder.id).where(PurchaseOrder.status.in_(('pending', 'partial')))
        receipts = _purchase_completed_receipts_subquery(order_ids=open_orders, deduct_returns=True)
        fulfilled_reservation = func.coalesce(
            receipts.c.received_quantity + receipts.c.returned_quantity - receipts.c.replacement_quantity, 0,
        )
        unposted = func.coalesce(PurchaseOrderItem.received_quantity, 0) - fulfilled_reservation
        summary['pending_receive_qty'] = round_to_2_decimals(db.session.query(func.sum(
            case((unposted > 0, unposted), else_=0),
        )).select_from(PurchaseOrderItem).join(
            PurchaseOrder, PurchaseOrder.id == PurchaseOrderItem.purchase_order_id,
        ).outerjoin(receipts, receipts.c.item_id == PurchaseOrderItem.id).filter(
            PurchaseOrder.status.in_(('pending', 'partial')),
        ).scalar() or 0)
        filters = {
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
            'supplier_id': supplier_id,
            'contract_no': contract_no_filter,
            'project_name': project_name_filter,
        }
        return render_template(
            'purchase_order.html',
            pagination=pagination,
            per_page=per_page,
            sort_by=sort_by,
            sort_order=sort_order,
            filters=filters,
            suppliers=suppliers,
            qty_stats=qty_stats,
            today=today,
            summary=summary,
            status_label=purchase_order_status_label,
        )

    @app.route('/purchase_order/export')
    @purchase_order_read_required
    @login_required
    def export_purchase_order():
        from services.document_contracts import line_terms
        from sqlalchemy.orm import joinedload
        from app import (Material, PurchaseOrder, PurchaseOrderItem, PurchaseRequest,
                         Supplier, _apply_header_or_item_contract_filters,
                         _get_order_list_filters,
                         _workbook_response, build_purchase_order_execution, price_dimension_enabled,
                         purchase_order_status_label, round_to_2_decimals)
        show_price = price_dimension_enabled()
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(
            _PURCHASE_ORDER_STATUS_FILTERS
        )
        supplier_id = request.args.get('supplier_id', type=int) or 0
        query = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
        )
        query = _apply_purchase_order_status_date_filters(query, status_filter, date_start, date_end, date.today())
        if supplier_id:
            query = query.filter(PurchaseOrder.supplier_id == supplier_id)
        if search:
            search_like = f'%{search}%'
            query = query.outerjoin(Supplier, PurchaseOrder.supplier_id == Supplier.id).outerjoin(
                PurchaseRequest, PurchaseOrder.purchase_request_id == PurchaseRequest.id
            ).filter(db.or_(
                PurchaseOrder.order_no.like(search_like),
                PurchaseOrder.remark.like(search_like),
                Supplier.name.like(search_like),
                PurchaseRequest.request_no.like(search_like),
            ))
        # AI-WMS-FILTER-002：导出必须与列表页筛选口径一致（表头或明细任一命中）
        contract_no_filter = (request.args.get('contract_no') or '').strip()
        project_name_filter = (request.args.get('project_name') or '').strip()
        query = _apply_header_or_item_contract_filters(
            query, PurchaseOrder, PurchaseOrderItem, 'purchase_order_id',
            contract_no_filter=contract_no_filter,
            project_name_filter=project_name_filter,
        )
        if sort_by not in _PURCHASE_ORDER_SORT_FIELDS:
            sort_by = 'created_at'
        sort_col = getattr(PurchaseOrder, sort_by)
        query = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc(), PurchaseOrder.id.desc())
        rows = []
        for order in query.all():
            item_execution = build_purchase_order_execution(order)
            if order.items:
                for item in order.items:
                    received_qty = item_execution[item.id]['completed_quantity']
                    remain_qty = round_to_2_decimals(max((item.quantity or 0) - received_qty, 0))
                    rows.append([
                        order.order_no,
                        order.date.strftime('%Y-%m-%d') if order.date else '',
                        order.supplier.name if order.supplier else '',
                        order.expected_date.strftime('%Y-%m-%d') if order.expected_date else '',
                        purchase_order_status_label(order.status),
                        item.material.code if item.material else '',
                        item.material.name if item.material else '',
                        item.material.spec if item.material else '',
                        item.material.unit.name if item.material and item.material.unit else '',
                        item.quantity or 0,
                        received_qty,
                        remain_qty,
                        *([item.price or 0, item.amount or 0] if show_price else []),
                        *line_terms(item, order)[1:],
                        order.remark or '',
                    ])
            else:
                rows.append([
                    order.order_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.supplier.name if order.supplier else '',
                    order.expected_date.strftime('%Y-%m-%d') if order.expected_date else '',
                    purchase_order_status_label(order.status),
                    '', '', '', '', 0, 0, 0, *([0, 0] if show_price else []), *line_terms(None, order)[1:], order.remark or '',
                ])
        return _workbook_response(
            'purchase_orders.xlsx',
            '采购单',
            ['采购单号', '日期', '供应商', '预计到货', '状态', '物料编码', '物料名称', '规格', '单位', '采购数量', '已入库', '未入库', *(['单价', '金额'] if show_price else []), '合同编号', '工程名称', '备注'],
            rows,
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/import', methods=['POST'])
    @require_role('purchase')
    @login_required
    def import_purchase_order():
        from flask_login import current_user
        from app import (Contract, Material, PurchaseOrder, PurchaseOrderItem,
                         _find_or_create_material, _find_or_create_supplier,
                         _get_excel_cell, _get_excel_number, _import_result,
                         _order_no_from_row, _parse_excel_date, _read_import_sheet,
                         api_error, round_to_2_decimals, validate_excel_extension,
                         validate_excel_size)
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的采购单文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        aliases = {
            'order_no': ['采购单号', '单据编号', '订单编号'],
            'date': ['日期', '采购日期'],
            'supplier': ['供应商'],
            'expected_date': ['预计到货', '预计到货日期', '期望到货'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['数量', '采购数量'],
            'price': ['单价', '价格'],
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
            problem = import_quantity_error(ws, col_map, '采购订单')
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
                if order_no_cell and PurchaseOrder.query.filter_by(order_no=order_no_cell).first():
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
                    unknown_summary, '采购单', preview_only=True, total_rows=len(precheck_rows)
                )
                return jsonify(payload), status_code
            if unknown_summary['unknown_count'] > 0 and not confirm_create:
                payload, status_code = build_unknown_materials_confirm_response(
                    unknown_summary, '采购单', preview_only=False, total_rows=len(precheck_rows)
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
                order_no = _order_no_from_row(row, col_map, 'order_no', 'PO')
                conflict = import_header_conflict(headers_by_no, order_no, row_idx, {
                    '日期': _get_excel_cell(row, col_map, 'date'),
                    '供应商': _get_excel_cell(row, col_map, 'supplier'),
                    '预计到货': _get_excel_cell(row, col_map, 'expected_date'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                order = orders_by_no.get(order_no)
                if not order:
                    if PurchaseOrder.query.filter_by(order_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：采购单号 {order_no} 已存在')
                        continue
                    supplier_name = _get_excel_cell(row, col_map, 'supplier')
                    if not supplier_name:
                        db.session.rollback()
                        return api_error(f'第{row_idx}行：采购单 {order_no} 必须填写供应商')
                    supplier = _find_or_create_supplier(supplier_name)
                    order = PurchaseOrder(
                        order_no=order_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        supplier_id=supplier.id,
                        expected_date=_parse_excel_date(_get_excel_cell(row, col_map, 'expected_date'), None) if _get_excel_cell(row, col_map, 'expected_date') else None,
                        status='pending',
                        remark=_get_excel_cell(row, col_map, 'remark'),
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
                raw_price_cell = row[col_map['price']] if ('price' in col_map and col_map['price'] < len(row)) else None
                parsed_price, price_err = parse_non_negative_price(
                    raw_price_cell,
                    default=(material.price or 0),
                    field_label='单价',
                )
                if price_err is not None:
                    db.session.rollback()
                    return api_error(f'第 {row_idx} 行：{price_err}')
                price = round_to_2_decimals(parsed_price)
                amount = round_money_product(quantity, price)
                contract_no = _get_excel_cell(row, col_map, 'contract_no')
                project_name = _get_excel_cell(row, col_map, 'project_name')
                contract = Contract.query.filter_by(contract_no=contract_no, status='active').first() if contract_no else None
                if (contract_no or project_name) and not contract:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：请填写合同档案中有效的合同编号')
                if project_name and project_name != contract.project_name:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：工程名称与合同档案不一致，请核对合同编号')
                order.total_amount = round_to_2_decimals((order.total_amount or 0) + amount)
                db.session.add(PurchaseOrderItem(
                    purchase_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    received_quantity=0,
                    price=price,
                    amount=amount,
                    contract_id=contract.id if contract else None,
                    contract_no=contract.contract_no if contract else None,
                    project_name=contract.project_name if contract else None,
                    remark=_get_excel_cell(row, col_map, 'remark'),
                ))
                item_count += 1
            db.session.commit()
            return _import_result('采购单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'采购单导入失败: {e}')
            return api_error(f'采购单导入失败，请稍后重试或联系管理员')

    @app.route('/purchase_order/add')
    @purchase_order_read_required
    @login_required
    def purchase_order_add_page():
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from app import (Material, Supplier, generate_order_no, serialize_material_without_stock,
                         serialize_supplier)
        materials = Material.query.options(joinedload(Material.unit)).filter(Material.status != 'inactive').order_by(Material.code.asc(), Material.id.asc()).limit(500).all()
        suppliers = Supplier.query.order_by(Supplier.code.asc(), Supplier.id.asc()).all()
        order_no = generate_order_no('PO')
        order_date = datetime.now().strftime('%Y-%m-%d')
        return render_template(
            'purchase_order_add.html',
            order=None,
            order_id=None,
            order_no=order_no,
            order_date=order_date,
            expected_date='',
            materials=[serialize_material_without_stock(material) for material in materials],
            suppliers=[serialize_supplier(supplier) for supplier in suppliers],
            page_title='新增采购订单',
        )

    @app.route('/purchase_order/<int:id>/edit')
    @purchase_order_read_required
    @login_required
    def purchase_order_edit_page(id):
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from app import (Material, PurchaseOrder, PurchaseOrderItem, Supplier,
                         serialize_material_without_stock, serialize_supplier)
        order = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        if order.status != 'pending':
            flash('只有未入库的采购单可以编辑。', 'warning')
            return redirect(url_for('purchase_order_detail', id=id))
        materials = Material.query.options(joinedload(Material.unit)).order_by(Material.code.asc(), Material.id.asc()).limit(500).all()
        _loaded_ids = {m.id for m in materials}
        _need_ids = {it.material_id for it in (order.items or []) if it.material_id and it.material_id not in _loaded_ids}
        if _need_ids:
            materials.extend(Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(_need_ids)).all())
        suppliers = Supplier.query.order_by(Supplier.code.asc(), Supplier.id.asc()).all()
        return render_template(
            'purchase_order_add.html',
            order=order,
            order_id=order.id,
            order_no=order.order_no,
            order_date=order.date.strftime('%Y-%m-%d') if order.date else datetime.now().strftime('%Y-%m-%d'),
            expected_date=order.expected_date.strftime('%Y-%m-%d') if order.expected_date else '',
            materials=[serialize_material_without_stock(material) for material in materials],
            suppliers=[serialize_supplier(supplier) for supplier in suppliers],
            page_title='编辑采购单',
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/save', methods=['POST'])
    @require_role('purchase')
    @login_required
    @web_document_idempotent
    def save_purchase_order():
        from datetime import date
        from sqlalchemy.orm import joinedload
        from flask_login import current_user
        from app import (Material, PurchaseOrder, PurchaseOrderItem, Supplier,
                         _acquire_order_write_lock, _find_or_create_supplier,
                         api_error, generate_order_no, has_inbound_reference,
                         log_operation, parse_date_value, parse_float_value,
                         round_to_2_decimals)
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
                return api_error('采购日期格式不正确，请重新选择日期')
            expected_date = parse_date_value(data.get('expected_date'))
            supplier_id = data.get('supplier_id')
            supplier_name = (data.get('supplier_name') or '').strip()
            try:
                supplier_id = int(supplier_id) if supplier_id not in (None, '', 'null', 'None') else None
            except (TypeError, ValueError):
                return api_error('请选择有效的供应商')
            supplier = db.session.get(Supplier, supplier_id) if supplier_id else None
            if supplier_id is not None and not supplier:
                return api_error('请选择有效的供应商')
            if supplier and supplier_name and supplier_name not in (supplier.name, supplier.code):
                return api_error('请选择有效的供应商')
            if not supplier and supplier_name:
                supplier = _find_or_create_supplier(supplier_name)
                supplier_id = supplier.id if supplier else None
            remark = (data.get('remark') or '').strip()
            contract_id = data.get('contract_id')
            contract_no = (data.get('contract_no') or '').strip()
            project_name = (data.get('project_name') or '').strip()

            if order_id:
                order = db.session.get(PurchaseOrder, order_id)
                if not order:
                    return api_error('采购单不存在，请刷新后重试')
                order_no = order.order_no
                if order.status != 'pending':
                    return api_error('只有未入库的采购单可以编辑')
                # BUG-2026-09-22-009：编辑保存会「整批删除旧明细再按页面重建」
                # （下方 for existing_item in list(order.items): delete），
                # 而 InOrderItem.source_purchase_order_item_id 是指向这些明细的
                # 外键。若该采购单已被下游入库单引用（表头级或行级来源），
                # 重建会把引用方指向**已删除的明细**：轻则入库单来源断链、
                # 采购执行进度（received_quantity）丢失，重则级联删除/约束报错
                # 使保存整体失败并留下半删状态。
                # 删除路径（delete_purchase_order 918/926）早有此保护（PUR-AUDIT-002），
                # 保存路径此前漏配 ——「改个备注就能拆掉已入库单的来源」。
                # 与删除路径同口径：表头 + 行级两层引用任一命中即拒绝。
                if any((line.received_quantity or 0) > 0 or getattr(line, 'fulfillment_revision', None) for line in order.items):
                    return api_error('该采购单已有收货或履约变更记录，请使用订单详情中的变更入口')
                if has_inbound_reference(order.id):
                    return api_error('该采购单已有下游入库单，不能编辑明细。'
                                     '如需变更请先作废或删除下游入库单')
            else:
                order_no = generate_order_no('PO')
                order = PurchaseOrder.query.filter_by(order_no=order_no).first()
                if order:
                    return api_error('采购单号已存在，不能重复保存')
                order = PurchaseOrder(order_no=order_no, status='pending', operator_id=current_user.id)
                db.session.add(order)
                db.session.flush()

            items_data = []
            if isinstance(payload, dict):
                items_data = payload.get('items', []) or []
            elif request.form.get('items'):
                try:
                    items_data = json.loads(request.form.get('items', '[]'))
                except json.JSONDecodeError:
                    items_data = []
            valid_items = []
            for item_data in items_data:
                if not isinstance(item_data, dict):
                    continue
                material_code = (item_data.get('material_code') or item_data.get('code') or '').strip()
                if (item_data.get('material_id') or material_code
                        or (order_id and item_data.get('line_id') not in (None, ''))):
                    valid_items.append(item_data)
            if not valid_items:
                return api_error('请至少添加一条采购明细')

            if not supplier_id:
                db.session.rollback()
                return api_error('采购单必须填写供应商')

            # BUG-2026-09-22-009：加写锁后复核状态与下游引用，防止「检查通过 →
            # 并发入库单落地 → 本请求仍在重建明细」的竞态（与删除路径
            # delete_purchase_order 926 行同一手法，BUG-2026-08-16-020 同款）。
            if order_id:
                order, lock_ok = _acquire_order_write_lock(
                    PurchaseOrder, order.id, 'pending', joinedload(PurchaseOrder.items))
                if not lock_ok or order is None:
                    return api_error('采购单状态已变化，请刷新后重试')
                if any((line.received_quantity or 0) > 0 or getattr(line, 'fulfillment_revision', None) for line in order.items):
                    db.session.rollback()
                    return api_error('该采购单已有收货或履约变更记录，请使用订单详情中的变更入口')
                if has_inbound_reference(order.id):
                    db.session.rollback()
                    return api_error('该采购单已有下游入库单，不能编辑明细。'
                                     '如需变更请先作废或删除下游入库单')

            original_rows = list(order.items)
            original_by_id = {line.id: line for line in original_rows}
            identified = bool(order_id) and any('line_id' in item for item in valid_items)
            submitted_ids = []
            if identified:
                if not getattr(g, 'document_edit_guard', False):
                    db.session.rollback()
                    return api_error('缺少采购单据版本，请刷新后重试', 409)
                for item_data in valid_items:
                    try:
                        line_id = _purchase_edit_line_id(item_data.get('line_id'))
                    except ValueError:
                        db.session.rollback()
                        return api_error('采购明细标识无效，请刷新后重试')
                    if line_id is not None and (line_id not in original_by_id or line_id in submitted_ids):
                        db.session.rollback()
                        return api_error('采购明细归属或标识已变化，请刷新后重试')
                    submitted_ids.append(line_id)
            elif not order_id and any(item.get('line_id') not in (None, '') for item in valid_items):
                db.session.rollback()
                return api_error('新增采购明细不能携带原单行标识')
            if not identified:
                # 旧无ID客户端仍按明确整单替换，不猜测同物料的行身份。
                for existing_item in original_rows:
                    db.session.delete(existing_item)
                db.session.flush()

            order.order_no = order_no
            order.date = order_date
            order.expected_date = expected_date
            order.supplier_id = supplier_id
            order.remark = remark
            order.contract_id = int(contract_id) if contract_id else None
            order.contract_no = contract_no or None
            order.project_name = project_name or None

            existing_material_counts = Counter(row.material_id for row in original_rows)
            order_total = 0
            financial_change = identified and set(filter(None, submitted_ids)) != set(original_by_id)
            for row_index, item_data in enumerate(valid_items):
                old_line = original_by_id.get(submitted_ids[row_index]) if identified else None
                material_id = item_data.get('material_id')
                material_code = (item_data.get('material_code') or item_data.get('code') or '').strip()
                material = None
                if material_id:
                    try:
                        material = db.session.get(Material, int(material_id))
                    except (TypeError, ValueError):
                        material = None
                if not material and material_code:
                    material = Material.query.filter_by(code=material_code).first()
                if not material:
                    db.session.rollback()
                    return api_error(f'物料 {material_code or material_id or ""} 不存在')

                if material.status == 'inactive' and not existing_material_counts[material.id]:
                    db.session.rollback()
                    return api_error(f'物料 {material.code} 已停用，不能新增明细')
                if material.status == 'inactive':
                    existing_material_counts[material.id] -= 1

                if old_line is not None and old_line.material_id != material.id:
                    db.session.rollback()
                    return api_error('采购明细物料与原行不一致，请删除旧行后新增')
                raw_quantity = parse_float_value(item_data.get('quantity'), None)
                from app import price_dimension_enabled
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, item_data.get('quantity'))
                except ValueError as error:
                    db.session.rollback()
                    return api_error(f'第 {row_index + 1} 行 {material.code} {material.name}：{error}')
                price_input = item_data.get('price')
                if old_line is not None and not price_dimension_enabled():
                    price_input = old_line.price
                price_missing = price_input is None or (isinstance(price_input, str) and not price_input.strip())
                if old_line is not None and old_line.price is None and not price_missing:
                    parsed_price, price_err = parse_non_negative_price(price_input, default=None, field_label='单价')
                    if price_err is not None or parsed_price is None:
                        db.session.rollback()
                        return api_error('该历史明细缺少单价，请明确填写有效非负单价（可填0）')
                    raw_price = parsed_price
                else:
                    parsed_price, price_err = parse_non_negative_price(
                        price_input,
                        default=(material.price or 0),
                        field_label='单价',
                        item_label=f'物料 {material.code} 的',
                        strict=False,
                    )
                    if price_err is not None:
                        db.session.rollback()
                        return api_error(price_err)
                    raw_price = parsed_price
                quantity_unchanged = old_line is not None and raw_quantity == old_line.quantity
                price_unchanged = old_line is not None and (
                    (old_line.price is None and price_missing)
                    or (old_line.price is not None and raw_price == old_line.price))
                quantity = old_line.quantity if quantity_unchanged else round_to_2_decimals(raw_quantity)
                price = old_line.price if price_unchanged else round_to_2_decimals(raw_price)
                if raw_quantity is None or quantity <= 0:
                    db.session.rollback()
                    return api_error(f'物料 {material.code} 的数量必须大于0')
                row_financial_change = not (quantity_unchanged and price_unchanged)
                if old_line is not None and old_line.price is None and price_unchanged and row_financial_change:
                    db.session.rollback()
                    return api_error('该历史明细缺少单价，修改数量前请明确填写单价（可填0）')
                amount = (old_line.amount if not row_financial_change and old_line.amount is not None
                          else round_money_product(quantity, price or 0))
                order_total += amount
                line = old_line or PurchaseOrderItem(purchase_order_id=order.id, material_id=material.id,
                                                      quantity=quantity, received_quantity=0, price=price, amount=amount)
                line.quantity = quantity
                line.price = price
                line.amount = amount
                line.remark = (item_data.get('remark') or '').strip()
                if 'contract_id' in item_data or old_line is None:
                    line.contract_id = int(item_data.get('contract_id')) if item_data.get('contract_id') else None
                line.contract_no = (item_data.get('contract_no') or '').strip() or None
                line.project_name = (item_data.get('project_name') or '').strip() or None
                if old_line is None:
                    db.session.add(line)
                financial_change = financial_change or row_financial_change
            if identified:
                for old_line in original_rows:
                    if old_line.id not in submitted_ids:
                        db.session.delete(old_line)
            if not identified or financial_change or order.total_amount is None:
                order.total_amount = round_to_2_decimals(order_total)
            order.status = 'pending'
            db.session.flush()
            stage_document_response({'status': 'success', 'msg': '保存成功', 'id': order.id, 'order_no': order.order_no})
            db.session.commit()
            log_operation('保存采购单', f'采购单：{order.order_no}', 'purchase_order', order.id)
            return jsonify({'status': 'success', 'msg': '保存成功', 'id': order.id, 'order_no': order.order_no})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'保存采购单失败: {e}')
            return api_error('保存失败，请稍后重试')

    @app.route('/purchase_order/<int:id>/export')
    @purchase_order_read_required
    @login_required
    def export_purchase_order_detail(id):
        from sqlalchemy.orm import joinedload
        from app import (Material, PurchaseOrder, PurchaseOrderItem, _workbook_response,
                         build_purchase_order_execution, price_dimension_enabled)
        from services.document_contracts import line_terms
        order = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material).joinedload(Material.unit)
        ).get_or_404(id)
        execution = build_purchase_order_execution(order)
        prices = price_dimension_enabled()
        rows = []
        for index, item in enumerate(order.items, 1):
            material = item.material
            progress = execution[item.id]
            rows.append([
                order.order_no, index, order.supplier.name if order.supplier else '',
                material.code if material else '', material.name if material else '',
                material.spec if material else '', material.unit.name if material and material.unit else '',
                item.quantity, progress['completed_quantity'], progress['returned_quantity'],
                progress['pending_receive_quantity'],
                0 if order.status == 'closed' else round(max(item.quantity - progress['fulfilled_quantity'], 0), 4),
                progress['remaining_to_push'], str(order.expected_date or ''),
                str(item.confirmed_receipt_date or ''), item.confirmed_receipt_quantity,
                *line_terms(item, order)[1:], *([item.price, item.amount] if prices else []), item.remark,
            ])
        return _workbook_response(
            f'purchase_order_{order.order_no}.xlsx', '采购订单明细',
            ['采购单号', '行号', '供应商', '物料编码', '物料名称', '规格', '单位', '采购数量', '已入库',
             '已退货', '待办入库', '未入库', '可下推', '预计到货日', '确认到货日', '确认到货量',
             '合同编号', '工程名称', *(['单价', '金额'] if prices else []), '备注'], rows)

    @app.route('/purchase_order/<int:id>')
    @purchase_order_read_required
    @login_required
    def purchase_order_detail(id):
        from sqlalchemy.orm import joinedload
        from app import (InOrder, InOrderItem, Material, OperationAudit, OutOrder, OutOrderItem,
                         PurchaseOrder, PurchaseOrderItem,
                         build_purchase_order_execution, get_active_warehouses, get_default_warehouse,
                         get_recent_operation_logs, purchase_order_status_label, round_to_2_decimals)
        order = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            joinedload(PurchaseOrder.purchase_request),
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        item_ids = [item.id for item in order.items]
        related_query = InOrder.query.options(
            joinedload(InOrder.items),
        ).outerjoin(InOrderItem, InOrderItem.in_order_id == InOrder.id).filter(
            db.or_(
                InOrder.source_purchase_order_id == order.id,
                InOrderItem.source_purchase_order_item_id.in_(item_ids) if item_ids else False,
            )
        ).distinct()
        related_in_orders = related_query.order_by(
            InOrder.date.desc(),
            InOrder.id.desc()
        ).all()
        warehouses = get_active_warehouses()
        item_execution = build_purchase_order_execution(order)
        from services.purchase_fulfillment import purchase_receipt_totals_in_warehouse, remaining_confirmed_receipt
        confirmed_quantities = {}
        for warehouse in warehouses:
            confirmed_items = [item for item in order.items if item.confirmed_warehouse_id == warehouse.id]
            if not confirmed_items:
                continue
            posted = purchase_receipt_totals_in_warehouse([item.id for item in confirmed_items], warehouse)
            for item in confirmed_items:
                outstanding = max(0, item.quantity - item_execution[item.id]['fulfilled_quantity'])
                confirmed_quantities[item.id] = remaining_confirmed_receipt(item, posted.get(item.id, 0) or 0, outstanding)
        # 追溯关联采购退货单，汇总已退货与净实收数量
        in_order_ids = [in_ord.id for in_ord in related_in_orders if in_ord.id]
        in_item_to_po_item = {}
        po_items_by_material = {}
        for po_item in order.items:
            po_items_by_material.setdefault(po_item.material_id, []).append(po_item.id)
        for in_ord in related_in_orders:
            for in_item in (in_ord.items or ()):
                if in_item.source_purchase_order_item_id in item_ids:
                    in_item_to_po_item[in_item.id] = in_item.source_purchase_order_item_id
                else:
                    cands = po_items_by_material.get(in_item.material_id, [])
                    if len(cands) == 1:
                        in_item_to_po_item[in_item.id] = cands[0]
        in_item_ids = list(in_item_to_po_item.keys())
        related_return_orders = []
        if in_order_ids or in_item_ids:
            ret_conds = []
            if in_order_ids:
                ret_conds.append(OutOrder.source_in_order_id.in_(in_order_ids))
            if in_item_ids:
                ret_conds.append(OutOrderItem.source_in_order_item_id.in_(in_item_ids))
            related_return_orders = OutOrder.query.options(
                joinedload(OutOrder.items),
            ).outerjoin(OutOrderItem, OutOrderItem.out_order_id == OutOrder.id).filter(
                OutOrder.business_type.in_(('采购退货出库', '采购退货')),
                db.or_(*ret_conds),
            ).distinct().order_by(OutOrder.date.desc(), OutOrder.id.desc()).all()
        returned_qty_by_item = {po_item.id: 0.0 for po_item in order.items}
        total_returned_qty = 0.0
        for ret_order in related_return_orders:
            if ret_order.status != 'completed':
                continue
            for ret_item in (ret_order.items or ()):
                qty = float(ret_item.quantity or 0)
                if qty <= 0:
                    continue
                target_po_item_id = in_item_to_po_item.get(ret_item.source_in_order_item_id)
                if target_po_item_id is None:
                    cands = po_items_by_material.get(ret_item.material_id, [])
                    if len(cands) == 1:
                        target_po_item_id = cands[0]
                if target_po_item_id in returned_qty_by_item:
                    returned_qty_by_item[target_po_item_id] = round_to_2_decimals(
                        returned_qty_by_item[target_po_item_id] + qty
                    )
                total_returned_qty = round_to_2_decimals(total_returned_qty + qty)
        total_completed_received_qty = round_to_2_decimals(
            sum(float(item_execution.get(po_item.id, {}).get('completed_quantity', 0) or 0) for po_item in order.items)
        )
        purchase_return_summary = {
            'completed_received_qty': total_completed_received_qty,
            'returned_qty': total_returned_qty,
            'net_received_qty': round_to_2_decimals(max(0.0, total_completed_received_qty - total_returned_qty)),
        }
        changes = OperationAudit.query.filter_by(target_type='purchase_order', target_id=order.id,
                                                operation='change_purchase_order_line').order_by(
            OperationAudit.operation_time.desc(), OperationAudit.id.desc(),
        ).limit(20).all()
        return render_template(
            'purchase_order_detail.html',
            order=order,
            related_in_orders=related_in_orders,
            related_return_orders=related_return_orders,
            returned_qty_by_item=returned_qty_by_item,
            purchase_return_summary=purchase_return_summary,
            warehouses=warehouses, default_warehouse=get_default_warehouse(),
            status_label=purchase_order_status_label,
            item_execution=item_execution,
            confirmed_quantities=confirmed_quantities,
            fulfillment_changes=[(row, json.loads(row.old_data), json.loads(row.new_data)) for row in changes],
            operation_logs=get_recent_operation_logs('purchase_order', id, document_created_at=order.created_at),
        )

    @app.route('/purchase_order/<int:id>/print')
    @purchase_order_read_required
    @login_required
    def print_purchase_order(id):
        from services.document_contracts import line_terms
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, PurchaseOrder, PurchaseOrderItem, _fmt_date,
                         _material_row_common, _operator_name,
                         _render_generic_document_print, build_purchase_order_execution, purchase_order_status_label,
                         round_to_2_decimals)
        order = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            joinedload(PurchaseOrder.purchase_request),
            joinedload(PurchaseOrder.operator),
            selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        item_execution = build_purchase_order_execution(order)
        rows = [
            _material_row_common(
                item,
                extra={
                    'contract_no': line_terms(item, order)[1] or '待核对',
                    'project_name': line_terms(item, order)[2] or '待核对',
                    'received_quantity': item_execution[item.id]['completed_quantity'],
                    'remaining_quantity': round_to_2_decimals(max(
                        (item.quantity or 0) - item_execution[item.id]['completed_quantity'], 0)),
                }
            )
            for item in order.items
        ]
        return _render_generic_document_print({
            'title': '采购订单',
            'subtitle': 'PURCHASE ORDER',
            'number_label': '采购单号',
            'number': order.order_no,
            'date_label': '采购日期',
            'date': _fmt_date(order.date),
            'status': order.status,
            'status_label': purchase_order_status_label(order.status),
            'info': [
                ('供应商', order.supplier.name if order.supplier else ''),
                ('预计到货', _fmt_date(order.expected_date)),
                ('来源申请', order.purchase_request.request_no if order.purchase_request else ''),
                ('制单人', _operator_name(order)),
                ('创建时间', _fmt_date(order.created_at)),
                ('总金额', f'{order.total_amount or 0:.2f}'),
            ],
            'remark': order.remark or '',
            'columns': [
                ('code', '物料编码', ''),
                ('name', '物料名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('contract_no', '合同编号', ''),
                ('project_name', '工程名称', ''),
                ('quantity', '采购数量', 'right'),
                ('received_quantity', '已入库', 'right'),
                ('remaining_quantity', '未入库', 'right'),
                ('price', '单价', 'right money'),
                ('amount', '金额', 'right money'),
                ('remark', '备注', ''),
            ],
            'rows': rows,
            'total_amount': order.total_amount or sum(row.get('amount', 0) or 0 for row in rows),
            'signatures': ['制单', '采购', '供应商', '仓库'],
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/create_in_order_from_selection', methods=['POST'])
    @require_role('warehouse', 'purchase')
    @login_required
    @web_document_command_idempotent
    def create_in_order_from_purchase_order_selection():
        from datetime import date
        from flask_login import current_user
        from app import (_purchase_reservation_error, InOrder, InOrderItem, PurchaseOrder, PurchaseOrderItem, api_error,
                         assert_warehouse_active, generate_order_no, get_default_warehouse,
                         log_operation,
                         purchase_order_to_in_order_enabled, recalculate_order_total,
                         round_to_2_decimals, update_purchase_order_status,
                         validate_purchase_receive_quantity)
        if not purchase_order_to_in_order_enabled():
            return api_error('系统已关闭采购订单下推入库单')
        payload = request.get_json(silent=True) or {}
        selected_items = payload.get('items') or []
        if not isinstance(selected_items, list) or not selected_items:
            return api_error('请选择要转换的采购单明细')

        warehouse = (payload.get('warehouse') or '').strip()
        # P1-6：前端仓库选择器已改为传 warehouse_id（ID），此处同时接受两种；
        # 传 ID 时用 validate_inventory_warehouse 解析出规范化仓库名再落库。
        raw_warehouse_id = payload.get('warehouse_id')
        if raw_warehouse_id:
            from app import validate_inventory_warehouse
            wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
            if wh_err:
                return api_error(wh_err)
            warehouse = wh_obj.name
        if not warehouse:
            default_wh = get_default_warehouse()
            if default_wh:
                warehouse = default_wh.name
        if not warehouse:
            return api_error('请选择仓库')
        # PUR-AUDIT-001 修复：assert_warehouse_active 返回 (ok, msg) 二元组，
        # 非空元组恒为真，导致 (True, '') 也触发拒绝，选单下推功能不可用。
        # 必须解构后按 ok 判断，仅在 not ok 时返回 msg。
        wh_ok, wh_msg = assert_warehouse_active(warehouse, allow_empty=False)
        if not wh_ok:
            return api_error(wh_msg)
        remark = (payload.get('remark') or '').strip()
        # BUG-2026-09-22-011：与按单下推共用同一聚合口径（同一明细多次出现累加），
        # 详见 _aggregate_submitted_qty_by_item_id 注释。
        selected_qty_by_item_id = _aggregate_submitted_qty_by_item_id(
            selected_items,
            id_keys=('purchase_order_item_id', 'item_id', 'id'),
            skip_non_positive=True,
        )
        if not selected_qty_by_item_id:
            return api_error('请选择大于 0 的转换数量')

        from sqlalchemy.exc import OperationalError
        from app import _locked_purchase_push_items
        try:
            source_items = _locked_purchase_push_items(PurchaseOrderItem.id.in_(selected_qty_by_item_id.keys()))
        except OperationalError:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '系统正忙，请稍后重试'}), 503
        if len(source_items) != len(selected_qty_by_item_id):
            db.session.rollback()
            return api_error('部分采购单明细不存在，请刷新后重试')

        error = _device_push_error(selected_items, source_items, ('purchase_order_item_id', 'item_id', 'id'))
        if error:
            db.session.rollback()
            return api_error(error)
        supplier_ids = set()
        purchase_order_ids = set()
        conversion_items = []
        for item in source_items:
            order = item.purchase_order
            if not order or order.status not in ('pending', 'partial'):
                db.session.rollback()
                return api_error('只能选择未入库或部分入库的采购单明细')
            receive_qty = selected_qty_by_item_id[item.id]
            material_code = item.material.code if item.material else item.material_id
            reservation_error = _purchase_reservation_error(item)
            if reservation_error:
                db.session.rollback()
                return api_error(reservation_error)
            valid_qty, qty_msg = validate_purchase_receive_quantity(item, receive_qty, material_code)
            if not valid_qty:
                db.session.rollback()
                return api_error(qty_msg)
            if not order.supplier:
                db.session.rollback()
                return api_error(f'采购单 {order.order_no} 缺少有效供应商，请先核对原单')
            supplier_ids.add(order.supplier_id)
            purchase_order_ids.add(order.id)
            conversion_items.append((item, order, receive_qty))
        if len(supplier_ids) > 1:
            db.session.rollback()
            return api_error('采购入库单只能选择同一供应商的采购单明细')

        try:
            purchase_order_nos = sorted({order.order_no for _, order, _ in conversion_items})
            in_order = InOrder(
                order_no=generate_order_no('IN'),
                date=date.today(),
                supplier_id=(next(iter(supplier_ids)) or None),
                business_type='采购入库',
                purpose='选单生成采购入库',
                warehouse=warehouse,
                source_purchase_order_id=next(iter(purchase_order_ids)) if len(purchase_order_ids) == 1 else None,
                remark=remark or ('由采购单选单生成：' + '、'.join(purchase_order_nos)),
                status='pending',
                operator_id=current_user.id,
            )
            db.session.add(in_order)
            db.session.flush()

            affected_orders = set()
            for item, order, receive_qty in conversion_items:
                price = round_to_2_decimals(item.price if item.price is not None else ((item.material.price if item.material else 0) or 0))
                # BUG-2026-09-18-013：把采购明细的合同编号带到入库明细行。
                # 采购入库单的合同归属来自采购明细，不传下来则入库明细行
                # 无法按合同溯源（且会导致同物料跨合同的行无法区分）。
                db.session.add(InOrderItem(
                    in_order_id=in_order.id,
                    material_id=item.material_id,
                    source_purchase_order_item_id=item.id,
                    quantity=receive_qty,
                    price=price,
                    amount=round_money_product(receive_qty, price),
                    contract_id=item.contract_id,
                    contract_no=item.contract_no,
                    project_name=item.project_name,
                ))
                item.received_quantity = round_to_2_decimals((item.received_quantity or 0) + receive_qty)
                affected_orders.add(order)

            recalculate_order_total(in_order)
            for order in affected_orders:
                update_purchase_order_status(order)
            response_payload = {
                'status': 'success',
                'msg': '采购入库单生成成功',
                'id': in_order.id,
                'order_no': in_order.order_no,
                'redirect_url': url_for('in_order_detail', id=in_order.id),
            }
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('采购单选单生成采购入库单', f'{", ".join(purchase_order_nos)} -> {in_order.order_no}', 'in_order', in_order.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'采购单选单生成采购入库单失败: {e}')
            return api_error('生成采购入库单失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/<int:id>/copy', methods=['POST'])
    @require_role('purchase')
    @login_required
    @web_document_command_idempotent
    def copy_purchase_order(id):
        from datetime import date
        from flask_login import current_user
        from sqlalchemy.orm import joinedload
        from app import (PurchaseOrder, PurchaseOrderItem, api_error, generate_order_no,
                         log_operation, round_to_2_decimals)
        source = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material),
        ).get_or_404(id)
        if not source.items:
            return api_error('原采购单没有明细，不能复制')
        inactive_codes = [
            item.material.code for item in source.items
            if item.material and getattr(item.material, 'status', None) == 'inactive'
        ]
        if inactive_codes:
            return api_error(f'原采购单包含已停用物料（{"、".join(inactive_codes[:5])}），不能直接复制')
        if not source.supplier:
            return api_error('原采购单缺少有效供应商，请先核对原单')
        try:
            new_order = PurchaseOrder(
                order_no=generate_order_no('PO'),
                date=date.today(),
                supplier_id=source.supplier_id,
                expected_date=None,
                purchase_request_id=None,
                contract_id=getattr(source, 'contract_id', None),
                contract_no=getattr(source, 'contract_no', None),
                project_name=getattr(source, 'project_name', None),
                status='pending',
                remark=f'由采购单 {source.order_no} 复制生成',
                operator_id=current_user.id,
                total_amount=0,
            )
            db.session.add(new_order)
            db.session.flush()
            total_amount = 0
            copied_items = 0
            for item in source.items:
                quantity = round_to_2_decimals(item.quantity or 0)
                if quantity <= 0:
                    continue
                price = round_to_2_decimals(item.price or 0)
                amount = round_money_product(quantity, price)
                total_amount += amount
                copied_items += 1
                db.session.add(PurchaseOrderItem(
                    purchase_order_id=new_order.id,
                    material_id=item.material_id,
                    purchase_request_item_id=None,
                    quantity=quantity,
                    received_quantity=0,
                    price=price,
                    amount=amount,
                    contract_id=getattr(item, 'contract_id', None),
                    contract_no=getattr(item, 'contract_no', None),
                    project_name=getattr(item, 'project_name', None),
                    remark=item.remark,
                ))
            if copied_items == 0 or total_amount < 0:
                db.session.rollback()
                return api_error('原采购单没有有效数量，不能复制')
            new_order.total_amount = round_to_2_decimals(total_amount)
            response_payload = {'status': 'success', 'msg': '复制成功', 'id': new_order.id, 'order_no': new_order.order_no, 'redirect_url': url_for('purchase_order_edit_page', id=new_order.id)}
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('复制采购单', f'{source.order_no} -> {new_order.order_no}', 'purchase_order', new_order.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'复制采购单失败: {e}')
            return api_error('复制失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/<int:id>/create_in_order', methods=['POST'])
    @require_role('warehouse', 'purchase')
    @login_required
    @web_document_command_idempotent
    def create_in_order_from_purchase_order(id):
        from sqlalchemy.orm import joinedload
        from app import (PurchaseOrder, PurchaseOrderItem, _create_in_order_from_purchase_order_core,
                         api_error)
        order = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material),
            joinedload(PurchaseOrder.supplier),
        ).get_or_404(id)

        payload = request.get_json(silent=True) or request.form
        warehouse = (payload.get('warehouse') or '').strip()
        if payload.get('warehouse_id') or payload.get('warehouse_code'):
            from app import resolve_request_warehouse
            selected, error = resolve_request_warehouse(payload)
            if error:
                return api_error(error)
            warehouse = selected.name
        remark = (payload.get('remark') or '').strip()
        submitted_items = payload.get('items') if isinstance(payload, dict) else None

        try:
            submitted_qty_by_id = None
            if isinstance(submitted_items, list):
                # BUG-2026-09-22-011：与选单下推（create_in_order_from_selection）共用
                # 同一聚合口径，详见 _aggregate_submitted_qty_by_item_id 注释。
                error = _device_push_error(submitted_items, order.items, ('item_id', 'id'))
                if error:
                    db.session.rollback()
                    return api_error(error)
                submitted_qty_by_id = _aggregate_submitted_qty_by_item_id(submitted_items)
                if not submitted_qty_by_id:
                    return api_error('请选择要下推入库的采购明细')
            in_order, error = _create_in_order_from_purchase_order_core(
                order,
                warehouse=warehouse,
                remark=remark,
                submitted_qty_by_id=submitted_qty_by_id,
            )
            if error:
                return api_error(error)
            return jsonify({
                'status': 'success',
                'msg': '采购入库单生成成功',
                'id': in_order.id,
                'order_no': in_order.order_no,
                'redirect_url': url_for('in_order_detail', id=in_order.id)
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'采购单下推入库单失败: {e}')
            return api_error('生成采购入库单失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/<int:id>/lines/<int:item_id>/change', methods=['POST'])
    @require_role('purchase')
    @login_required
    def change_purchase_order_line(id, item_id):
        from sqlalchemy.orm import selectinload
        from app import (PurchaseOrder, PurchaseRequestItem, Warehouse, _acquire_order_write_lock,
                         _purchase_reservation_error, api_error, build_purchase_order_execution,
                         build_purchase_request_execution, update_purchase_order_status)
        from services.document_stock_audit import stage_order_audit
        from services.purchase_fulfillment import purchase_change_quantity, purchase_receipt_totals_in_warehouse

        def reject(message, status=400):
            db.session.rollback()
            if request.is_json:
                return api_error(message, status)
            flash(message, 'warning')
            return redirect(url_for('purchase_order_detail', id=id), code=303)

        raw = request.get_json(silent=True) if request.is_json else request.form.to_dict()
        if not isinstance(raw, dict):
            return reject('采购订单变更参数无效')
        try:
            change = PurchaseLineChange.model_validate({key: value for key, value in raw.items() if value != ''})
        except ValidationError:
            return reject('请填写有效的数量、交期和变更原因')
        reason = change.reason.strip()
        if not reason:
            return reject('请填写变更原因')
        order, locked = _acquire_order_write_lock(PurchaseOrder, id, ('pending', 'partial'), selectinload(PurchaseOrder.items))
        if not locked:
            return reject('订单已结案或发生变化，请刷新后重试', 409)
        item = next((row for row in order.items if row.id == item_id), None)
        if item is None or (item.fulfillment_revision or 0) != change.revision:
            return reject('采购明细已变更，请刷新后重试', 409)
        precision_error = _purchase_reservation_error(item)
        if precision_error:
            return reject(precision_error)

        execution = build_purchase_order_execution(order)[item.id]
        fulfilled = execution['fulfilled_quantity']
        reserved = float(item.received_quantity or 0)
        try:
            new_quantity = purchase_change_quantity(
                item.quantity, reserved, fulfilled, float(change.quantity) if change.quantity is not None else None,
                terminate=change.action == 'terminate',
            )
        except ValueError as error:
            return reject(str(error))
        if new_quantity > item.quantity and (item.purchase_request_item_id or order.purchase_request_id):
            source = PurchaseRequestItem.query
            if item.purchase_request_item_id:
                source = source.filter_by(id=item.purchase_request_item_id)
            else:
                source = source.filter_by(purchase_request_id=order.purchase_request_id, material_id=item.material_id)
            request_items = source.order_by(PurchaseRequestItem.id).with_for_update().all()
            request_item = request_items[0] if len(request_items) == 1 else None
            if not request_item:
                return reject('无法唯一确认来源采购申请明细，请先核对')
            request_order = order.purchase_request
            request_lines = request_order.items if request_order else [request_item]
            capacity = build_purchase_request_execution(request_lines, request_order)[request_item.id]['remaining_to_order']
            if round(new_quantity - item.quantity, 2) > capacity:
                return reject('增加订购量会超出来源采购申请的未下单数量')

        confirmation = (change.receipt_date, change.warehouse_id, change.confirmed_quantity)
        clear_confirmation = change.action == 'terminate' or not any(confirmation)
        warehouse = None
        if not clear_confirmation:
            if not all(confirmation):
                return reject('确认到货须同时填写日期、仓库和数量')
            warehouse = db.session.get(Warehouse, change.warehouse_id)
            if not warehouse or warehouse.status != 'active':
                return reject('请选择启用的到货仓库')
            if float(change.confirmed_quantity) > round(new_quantity - fulfilled, 2):
                return reject('确认到货数量不能超过未履约数量')

        audit_fields = ('quantity', 'amount', 'confirmed_receipt_date', 'confirmed_warehouse_id',
                        'confirmed_receipt_quantity', 'confirmed_receipt_base_qty', 'fulfillment_revision')
        before = {key: getattr(item, key) for key in audit_fields}
        item.quantity = new_quantity
        if new_quantity != before['quantity']:
            item.amount = round_money_product(new_quantity, item.price or 0)
        item.confirmed_receipt_date = change.receipt_date if warehouse else None
        item.confirmed_warehouse_id = warehouse.id if warehouse else None
        item.confirmed_receipt_quantity = float(change.confirmed_quantity) if warehouse else None
        item.confirmed_receipt_base_qty = (
            purchase_receipt_totals_in_warehouse([item.id], warehouse).get(item.id, 0) if warehouse else None
        )
        item.fulfillment_revision = change.revision + 1
        update_purchase_order_status(order)
        if all(row.quantity == 0 for row in order.items):
            order.status = 'closed'
        identity = {'item_id': item.id, 'material_code': item.material.code if item.material else ''}
        stage_order_audit('change_purchase_order_line', order, old={**identity, **before},
                          new={**identity, **{key: getattr(item, key) for key in audit_fields}}, reason=reason)
        db.session.commit()
        if request.is_json:
            return jsonify({'status': 'success', 'revision': item.fulfillment_revision, 'order_status': order.status})
        flash('采购订单明细已变更', 'success')
        return redirect(url_for('purchase_order_detail', id=id), code=303)

    @app.route('/purchase_order/<int:id>/close', methods=['POST'])
    @require_role('purchase')
    @login_required
    def close_purchase_order(id):
        from app import PurchaseOrder, _acquire_order_write_lock, api_error, log_operation
        from services.in_order_completion import (
            find_pending_in_orders_for_purchase_order,
            get_purchase_order_completed_receipt_signature,
        )
        order = PurchaseOrder.query.get_or_404(id)
        if order.status not in ('pending', 'partial'):
            return api_error('只有未入库或部分入库的采购单可以关闭')
        pending_drafts = find_pending_in_orders_for_purchase_order(id)
        if pending_drafts:
            draft_nos = [d.order_no or f'IN#{d.id}' for d in pending_drafts]
            return jsonify({
                'status': 'error',
                'msg': f'存在未完成的关联采购入库草稿（{"、".join(draft_nos)}），请先完成或删除草稿后再关闭采购单',
                'pending_in_order_nos': draft_nos,
            }), 400
        before_receipt_sig = get_purchase_order_completed_receipt_signature(id)
        payload = request.get_json(silent=True) or request.form
        reason = (payload.get('reason') or '').strip()
        try:
            locked, ok = _acquire_order_write_lock(PurchaseOrder, id, order.status)
            if not ok or not locked:
                return api_error('采购单状态已变更，请刷新后重试', 409)
            order = locked
            pending_drafts = find_pending_in_orders_for_purchase_order(id)
            if pending_drafts:
                db.session.rollback()
                draft_nos = [d.order_no or f'IN#{d.id}' for d in pending_drafts]
                return jsonify({
                    'status': 'error',
                    'msg': f'存在未完成的关联采购入库草稿（{"、".join(draft_nos)}），请先完成或删除草稿后再关闭采购单',
                    'pending_in_order_nos': draft_nos,
                }), 400
            if get_purchase_order_completed_receipt_signature(id) != before_receipt_sig:
                db.session.rollback()
                return api_error('采购单收货状态已变更，请刷新后重试', 409)
            order.status = 'closed'
            if reason:
                order.remark = ((order.remark or '') + f'\n关闭原因：{reason}').strip()
            db.session.commit()
            log_operation('关闭采购单', f'采购单：{order.order_no}', 'purchase_order', order.id)
            return jsonify({'status': 'success', 'msg': '采购单已关闭'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'关闭采购单失败: {e}')
            return api_error('关闭失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/<int:id>/reopen', methods=['POST'])
    @require_role('purchase')
    @login_required
    def reopen_purchase_order(id):
        from app import (PurchaseOrder, _acquire_order_write_lock, api_error,
                         log_operation, update_purchase_order_status)
        order = PurchaseOrder.query.get_or_404(id)
        if order.status != 'closed':
            return api_error('只有已关闭的采购单可以重新打开')
        try:
            locked, ok = _acquire_order_write_lock(PurchaseOrder, id, 'closed')
            if not ok or not locked:
                return api_error('采购单状态已变更，请刷新后重试', 409)
            order = locked
            order.status = 'pending'
            update_purchase_order_status(order)
            from services.document_stock_audit import stage_order_audit
            stage_order_audit('reopen_purchase_order', order, reason='重开采购单')
            db.session.commit()
            log_operation('重新打开采购单', f'采购单：{order.order_no}', 'purchase_order', order.id)
            return jsonify({'status': 'success', 'msg': '采购单已重新打开', 'order_status': order.status})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'重新打开采购单失败: {e}')
            return api_error('重新打开失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/<int:id>/delete', methods=['POST'])
    @require_role('purchase')
    @login_required
    def delete_purchase_order(id):
        from sqlalchemy.orm import joinedload
        from app import (InOrder, PurchaseOrder, PurchaseOrderItem, _acquire_order_write_lock,
                         api_error, has_inbound_reference, log_operation)
        order = PurchaseOrder.query.options(joinedload(PurchaseOrder.items)).get_or_404(id)
        if order.status != 'pending':
            return api_error('只有未入库的采购单可以删除')
        # PUR-AUDIT-002：同时检查表头和行级来源，防止多来源选单入库被遗漏
        if has_inbound_reference(order.id):
            return api_error('该采购单已有下游入库单，不能删除')
        try:
            # BUG-2026-08-16-020：加写锁后复核 status 与下游引用，防止并发入库产生孤儿引用竞态
            order, ok = _acquire_order_write_lock(
                PurchaseOrder, id, 'pending', joinedload(PurchaseOrder.items))
            if not ok:
                return api_error('采购单状态已变化或已被删除，请刷新后重试')
            if has_inbound_reference(order.id):
                db.session.rollback()
                return api_error('该采购单已有下游入库单，不能删除')
            order_no = order.order_no
            for item in list(order.items):
                db.session.delete(item)
            db.session.delete(order)
            deleted_at = datetime.now()
            db.session.commit()
            log_operation('删除采购单', f'采购单：{order_no}', 'purchase_order', id, occurred_at=deleted_at)
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'删除采购单失败: {e}')
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/purchase_order/batch_delete', methods=['POST'])
    @require_role('purchase')
    @login_required
    def batch_delete_purchase_order():
        from sqlalchemy.orm import joinedload
        from app import (InOrder, PurchaseOrder, PurchaseOrderItem, _acquire_order_write_lock,
                         api_error, has_inbound_reference, log_operation,
                         purchase_order_status_label)
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的采购单')

        orders = PurchaseOrder.query.options(joinedload(PurchaseOrder.items)).filter(PurchaseOrder.id.in_(ids)).all()
        blocked = []
        delete_orders = []
        for order in orders:
            if order.status != 'pending':
                blocked.append(f'{order.order_no}（{purchase_order_status_label(order.status)}）')
                continue
            # PUR-AUDIT-002：同时检查表头和行级来源，防止多来源选单入库被遗漏
            if has_inbound_reference(order.id):
                blocked.append(f'{order.order_no}（已有入库单）')
                continue
            delete_orders.append(order)
        if blocked:
            return api_error('以下采购单不能删除：' + '、'.join(blocked))

        try:
            # BUG-2026-08-16-020 / PC-P2-04：逐单加写锁、复核状态与下游引用并在循环内独立 commit，
            # 避免 SQLite 分支中 _acquire_order_write_lock 内部 rollback 释放前序单据锁。
            delete_ids = [order.id for order in delete_orders]
            deleted = 0
            for oid in delete_ids:
                order, ok = _acquire_order_write_lock(
                    PurchaseOrder, oid, 'pending', joinedload(PurchaseOrder.items))
                if not ok:
                    db.session.rollback()
                    return api_error('采购单状态已变化或已被删除，请刷新后重试')
                if has_inbound_reference(order.id):
                    db.session.rollback()
                    return api_error(f'采购单 {order.order_no} 已有下游入库单，不能删除')
                for item in list(order.items):
                    db.session.delete(item)
                db.session.delete(order)
                db.session.commit()
                deleted += 1
            log_operation('批量删除采购单', f'共删除 {deleted} 张采购单', 'purchase_order')
            return jsonify({'status': 'success', 'msg': f'删除成功，共删除 {deleted} 张采购单'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量删除采购单失败: {e}')
            return api_error('删除失败，请稍后重试')
