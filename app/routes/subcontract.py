#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 委外（subcontract）域路由。
#
# 批量拆分模式：与销售（sales）域一致，采用「register_subcontract_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 subcontract_list、
# add_subcontract、subcontract_issue_list、subcontract_receive_list 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（SubcontractOrder、SubcontractItem、SubcontractIssue、
#   SubcontractIssueItem、SubcontractReceive、SubcontractReceiveItem、Material、
#   Supplier、Unit 及各辅助函数 _get_order_list_filters / _apply_subcontract_search /
#   _apply_subcontract_issue_search / _apply_subcontract_receive_search /
#   _subcontract_status_label / _subcontract_issue_status_label /
#   _subcontract_receive_status_label / _acquire_order_write_lock /
#   get_recent_operation_logs / serialize_material / _material_row_common /
#   _render_generic_document_print / _fmt_date / _operator_name / api_error 等）
#   在各路由函数内延迟导入（请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_subcontract_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明。
from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field, PositiveInt
from flask import jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from db import db
from services.document_stock_audit import (stage_order_audit, stage_stock_document_snapshot,
                                           stock_document_audit_checkpoint)
from services.import_validation import InactiveMaterialImportError
from services.subcontract_receipts import refresh_subcontract_receipts, subcontract_receipt_balances
from services.web_document_idempotency import (web_document_idempotent,
                                                   web_document_command_idempotent, stage_document_response)
from utils import require_role
from utils import round_money_product


class SubcontractProductImportRow(BaseModel):
    material_code: str = Field(min_length=1)
    quantity: float = Field(gt=0, allow_inf_nan=False)
    unit: str = ''


class SubcontractReturnDraftItem(BaseModel):
    material_id: int = Field(gt=0)
    quantity: float = Field(gt=0, allow_inf_nan=False)


class SubcontractReturnDraftRequest(BaseModel):
    remark: str = ''
    items: list[SubcontractReturnDraftItem] = Field(default_factory=list)


class SubcontractBomIssueLine(BaseModel):
    model_config = ConfigDict(extra='ignore')
    material_id: PositiveInt
    quantity: float = Field(gt=0, allow_inf_nan=False)
    remark: str = Field(default='', max_length=200)


class SubcontractBomIssueDraftRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    warehouse_id: PositiveInt | None = None
    location: str = Field(default='', max_length=100)
    remark: str = Field(default='', max_length=200)
    bom_ids: list[PositiveInt] = Field(default_factory=list)
    items: list[SubcontractBomIssueLine] = Field(default_factory=list)


def _subcontract_material_error(material, unit_id=None, code=None):
    from services.stock_unit_guard import require_stock_unit
    if not material or material.status == 'inactive':
        return f'委外物料 {material.code} 已停用，请重新选择' if material else '委外物料不存在，请重新选择'
    if code and material.code != code:
        return '物料编码与所选物料不一致，请重新选择'
    try:
        require_stock_unit(material, unit_id)
    except ValueError as error:
        return str(error)
    return None


def _compute_subcontract_issue_plan_context(order, *, target_warehouse=None, bom_ids=()):
    """汇总委外加工单按启用 BOM 展开后的原料应发、已发、待发草稿与仓存上下文。"""
    from app import (
        Material,
        get_warehouse_stock_quantities,
        material_selectable_filter,
        validate_inventory_warehouse,
    )
    from routes.mrp import _load_active_bom_nodes
    from services.production_reconciliation import freeze_subcontract_bom
    from services.work_order_service import compute_subcontract_bom_issue_plan

    wh_obj = target_warehouse
    wh_err = ''
    if wh_obj is None:
        wh_obj, wh_err = validate_inventory_warehouse(order.warehouse or '')
    bom_basis = getattr(order, 'bom_snapshot', None)
    bom_nodes = {}
    defaults = {}
    if bom_basis is None:
        bom_nodes, defaults = _load_active_bom_nodes()

    issued_by_mat = {}
    pending_by_mat = {}
    for iss in (order.issue_orders or ()):
        target_map = issued_by_mat if iss.status == 'completed' else (pending_by_mat if iss.status == 'pending' else None)
        if target_map is None:
            continue
        for row in (iss.items or ()):
            if row.material_id:
                target_map[row.material_id] = round(
                    target_map.get(row.material_id, 0.0) + float(row.quantity or 0),
                    4,
                )

    product_lines = []
    for item in (order.items or ()):
        mat = item.material
        product_lines.append({
            'material_id': item.material_id,
            'material_code': (mat.code if mat else '') or '',
            'material_name': (mat.name if mat else '') or '',
            'quantity': float(item.quantity or 0),
        })

    choices = {}
    selected = {}
    product_codes = {line['material_code'] for line in product_lines}
    for bid in bom_ids:
        code = bom_nodes.get(bid, {}).get('product_code')
        if code not in product_codes or code in selected:
            raise ValueError('委外产品 BOM 已变化或重复选择，请重新打开核对')
        selected[code] = bid
    freeze_basis = None
    if bom_basis is None:
        for bid, node in bom_nodes.items():
            code = node['product_code']
            if code in product_codes and not defaults.get(code):
                choices.setdefault(code, []).append({
                    'id': bid, 'bom_no': node['bom_no'], 'version': node.get('version'),
                })
        for product in product_lines:
            code = product['material_code']
            product['bom_id'] = selected.get(code) or defaults.get(code)
        if not order.issue_orders and not order.receive_orders:
            freeze_basis = freeze_subcontract_bom(product_lines, bom_nodes, defaults)
    else:
        for product in product_lines:
            product_basis = bom_basis.get(str(product['material_id']))
            if product_basis:
                product['bom_id'] = product_basis['bom_id']
                bom_nodes[product['bom_id']] = {
                    'items': [{**line, 'quantity': line['per_unit_qty'], 'scrap_rate': 0} for line in product_basis['lines']],
                }
    active_ids = {
        mid for (mid,) in db.session.query(Material.id).filter(material_selectable_filter(False)).all()
    }
    plan = compute_subcontract_bom_issue_plan(
        product_lines,
        bom_nodes,
        issued_by_mat=issued_by_mat,
        pending_issued_by_mat=pending_by_mat,
        active_material_ids=active_ids,
    )
    plan['freeze_basis'] = freeze_basis
    plan['bom_choices'] = choices
    plan['bom_ids'] = sorted({p['bom_id'] for p in product_lines if p.get('bom_id')}) if bom_basis is None else []
    plan['needs_choice'] = bool(choices.keys() - selected.keys())
    if plan['needs_choice']:
        plan['items'] = []
    stock_map = get_warehouse_stock_quantities(wh_obj) if wh_obj is not None else {}
    for row in plan['items']:
        mid = row['material_id']
        row['current_stock'] = round(float(stock_map.get(mid, 0.0) or 0.0), 4)
    return plan, wh_obj, wh_err


def resolve_subcontract_import_warehouse(value, parent=None):
    """Resolve file warehouse without silently routing explicit errors to a default."""
    from app import get_default_warehouse, validate_inventory_warehouse, assert_warehouse_active
    if not value:
        value = parent.warehouse if parent else ''
    if not value:
        default = get_default_warehouse()
        value = default.name if default else ''
    warehouse, error = validate_inventory_warehouse(value)
    if error or warehouse is None:
        raise ValueError(error or '请选择仓库')
    valid, error = assert_warehouse_active(warehouse.name, allow_empty=False)
    if not valid:
        raise ValueError(error)
    return warehouse


def _complete_subcontract_location(document):
    """在原单写锁内补录库位，随本次过账一并提交。"""
    from app import location_management_enabled
    from request_input import json_object_body
    if not location_management_enabled():
        return None
    try:
        data = json_object_body() if request.is_json else request.form
        supplied = data.get('location', '')
        if not isinstance(supplied, str) or len(supplied.strip()) > 100:
            return '库位须为不超过100字的文本'
        supplied = supplied.strip()
    except ValueError:
        return '库位参数格式不正确'
    original = (document.location or '').strip()
    if original and supplied and original != supplied:
        return '单据已有其他库位，请刷新后核对'
    if not original and not supplied:
        return '库位管理已启用，请先补录本单实际库位再完成'
    if not original:
        document.location = supplied
    return None


# no-test:reason=路由注册辅助函数，能力由 subcontract_* 各路由测试覆盖
def register_subcontract_routes(app):
    @app.route('/subcontract/<int:id>/items/import', methods=['POST'])
    @require_role('production')
    @login_required
    def import_subcontract_products(id):
        from pydantic import ValidationError
        from app import (Material, SubcontractItem, SubcontractOrder, _read_import_sheet,
                         _get_excel_cell, api_error, round_to_2_decimals,
                         _acquire_order_write_lock, log_operation)
        order = SubcontractOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error('只有草稿状态的委外单可以导入产品明细')
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的产品Excel文件')
        try:
            sheet, columns, _header = _read_import_sheet(file, {
                'material_code': ['产品编码', '物料编码'],
                'quantity': ['数量', '委外数量'], 'unit': ['单位'],
            })
            if not {'material_code', 'quantity'}.issubset(columns):
                return api_error('Excel表头缺少必要列：产品编码、数量')
            prepared = []
            for row_number, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), 2):
                if not any(value is not None and str(value).strip() for value in row):
                    continue
                if len(prepared) >= 2000:
                    return api_error('一次最多导入2000条产品明细，请拆分文件')
                try:
                    values = SubcontractProductImportRow.model_validate({
                        key: _get_excel_cell(row, columns, key)
                        for key in ('material_code', 'quantity', 'unit')})
                except ValidationError:
                    return api_error(f'第{row_number}行产品编码或数量无效，数量须为大于0的有限数字')
                quantity = round_to_2_decimals(values.quantity)
                if quantity <= 0 or abs(quantity - values.quantity) > 1e-8:
                    return api_error(f'第{row_number}行数量须大于0且最多两位小数')
                material = Material.query.filter_by(code=values.material_code, status='active').first()
                if material is None:
                    return api_error(f'第{row_number}行产品编码不存在或已停用：{values.material_code}')
                if values.unit and (not material.unit or values.unit != material.unit.name):
                    return api_error(f'第{row_number}行单位与产品库存单位不一致，系统未配置单位换算')
                prepared.append((material, quantity))
            if not prepared:
                return api_error('文件没有可导入的产品明细')
            order, locked = _acquire_order_write_lock(SubcontractOrder, id, 'pending')
            if not locked:
                return api_error('单据状态已变化或正在操作，请刷新后重试')
            for material, quantity in prepared:
                db.session.add(SubcontractItem(subcontract_order_id=id,
                    material_id=material.id, unit_id=material.unit_id, quantity=quantity))
            db.session.flush()
            order.total_amount = round_to_2_decimals(sum(
                round_money_product(item.quantity or 0, item.material.price or 0) for item in order.items))
            db.session.commit()
            log_operation('导入委外产品', f'委外单：{order.order_no}，新增{len(prepared)}行', 'subcontract', id)
            return jsonify(status='success', count=len(prepared), msg=f'成功导入{len(prepared)}条产品明细')
        except Exception:
            db.session.rollback()
            app.logger.exception('委外产品文件导入失败')
            return api_error('无法导入产品Excel，请核对文件格式、产品编码及数量后重试')

    @app.route('/subcontract')
    @login_required
    def subcontract_list():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SubcontractItem, SubcontractOrder, Supplier,
                         _apply_status_date_filters, _apply_subcontract_search,
                         _get_order_list_filters, parse_date_value,
                         get_active_warehouses, get_default_warehouse)
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'processing', 'completed', 'cancelled'))
        deadline_start = parse_date_value(request.args.get('deadline_start'))
        deadline_end = parse_date_value(request.args.get('deadline_end'))
        page = max(1, request.args.get('page', default=1, type=int))
        per_page = request.args.get('per_page', default=20, type=int)
        if per_page not in (20, 50, 100, 200):
            per_page = 20
        allowed_sorts = {'order_no', 'date', 'supplier_id', 'deadline', 'status', 'created_at', 'total_amount'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = SubcontractOrder.query.options(
            joinedload(SubcontractOrder.supplier),
            joinedload(SubcontractOrder.operator),
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.material)
        )
        query = _apply_status_date_filters(query, SubcontractOrder, status_filter, date_start, date_end)
        if deadline_start:
            query = query.filter(SubcontractOrder.deadline >= deadline_start)
        if deadline_end:
            query = query.filter(SubcontractOrder.deadline <= deadline_end)
        query = _apply_subcontract_search(query, search)
        sort_col = getattr(SubcontractOrder, sort_by, SubcontractOrder.created_at)
        pagination = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).paginate(page=page, per_page=per_page, error_out=False)
        orders = pagination.items
        suppliers = Supplier.query.all()
        filters = {
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
            'deadline_start': deadline_start.strftime('%Y-%m-%d') if deadline_start else '',
            'deadline_end': deadline_end.strftime('%Y-%m-%d') if deadline_end else '',
        }
        return render_template('subcontract.html', orders=orders, pagination=pagination, suppliers=suppliers, filters=filters, sort_by=sort_by, sort_order=sort_order, per_page=per_page,
                               warehouses=get_active_warehouses(), default_warehouse=get_default_warehouse())

    @app.route('/subcontract/progress')
    @require_role('warehouse', 'production', 'finance', 'viewer')
    @login_required
    def subcontract_progress_page():
        from sqlalchemy.orm import joinedload, selectinload
        from app import SubcontractOrder, SubcontractItem, SubcontractReceive, price_dimension_enabled
        orders = SubcontractOrder.query.options(
            joinedload(SubcontractOrder.supplier), selectinload(SubcontractOrder.issue_orders),
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.material),
            selectinload(SubcontractOrder.receive_orders).selectinload(SubcontractReceive.items),
        ).filter(SubcontractOrder.status != 'cancelled').order_by(SubcontractOrder.created_at.desc()).all()
        include_prices = price_dimension_enabled()
        progress_data = []
        total_receive_fee = 0.0
        total_planned_ref_amount = 0.0
        for order in orders:
            balances = subcontract_receipt_balances(order)
            materials = {row.material_id: row.material for row in order.items}
            completed_receive_fee = sum(
                float(item.amount or 0)
                for rec in (order.receive_orders or [])
                if rec.status == 'completed'
                for item in (rec.items or [])
            )
            planned_ref_amount = float(order.total_amount or 0)
            total_receive_fee += completed_receive_fee
            total_planned_ref_amount += planned_ref_amount
            progress_data.append({
                'order': order,
                'issue_count': sum(row.status == 'completed' for row in order.issue_orders),
                'receive_count': sum(row.status == 'completed' for row in order.receive_orders),
                'products': [(materials[mid], planned, received) for mid, (planned, received) in balances.items()],
                'completed_receive_fee': round(completed_receive_fee, 2),
                'planned_ref_amount': round(planned_ref_amount, 2),
            })
        return render_template(
            'subcontract_progress.html',
            progress_data=progress_data,
            include_prices=include_prices,
            total_receive_fee=round(total_receive_fee, 2),
            total_planned_ref_amount=round(total_planned_ref_amount, 2),
        )

    @app.route('/subcontract/<int:id>')
    @login_required
    def subcontract_detail(id):
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SubcontractIssue, SubcontractIssueItem,
                         SubcontractOrder, SubcontractItem, SubcontractReceive,
                         SubcontractReceiveItem, Supplier, Unit,
                         get_recent_operation_logs, get_warehouse_stock_quantities,
                         serialize_material_with_stock, validate_inventory_warehouse,
                         get_active_warehouses, material_selectable_filter)
        # F2.16：详情页预加载，消除 order.items / issue_orders / receive_orders
        # 三重懒加载 N+1（对齐同文件 print_subcontract 的 .options 写法）。
        order = SubcontractOrder.query.options(
            joinedload(SubcontractOrder.supplier),
            joinedload(SubcontractOrder.operator),
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.material).joinedload(Material.unit),
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.unit),
            selectinload(SubcontractOrder.issue_orders).joinedload(SubcontractIssue.operator),
            selectinload(SubcontractOrder.issue_orders).joinedload(SubcontractIssue.items).joinedload(SubcontractIssueItem.material).joinedload(Material.unit),
            selectinload(SubcontractOrder.receive_orders).joinedload(SubcontractReceive.operator),
            selectinload(SubcontractOrder.receive_orders).joinedload(SubcontractReceive.items).joinedload(SubcontractReceiveItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        materials = Material.query.filter(material_selectable_filter()).options(joinedload(Material.unit)).order_by(Material.code.asc()).all()
        units = Unit.query.all()
        suppliers = Supplier.query.order_by(Supplier.name.asc()).all()
        # BUG-2026-10-17-015-F07：委外详情页库存按委外单仓库口径展示。
        sub_warehouse, _wh_err = validate_inventory_warehouse(order.warehouse or '')
        sub_stock_map = get_warehouse_stock_quantities(sub_warehouse) if sub_warehouse else {}
        from app import price_dimension_enabled
        hide_prices = not price_dimension_enabled()
        materials = [serialize_material_with_stock(material, sub_warehouse, sub_stock_map, quantity_only=hide_prices)
                     for material in materials]
        from services.production_reconciliation import build_subcontract_reconciliation
        reconciliation = build_subcontract_reconciliation(order)
        from app import SubcontractProgress
        from services.subcontract_receipts import subcontract_receipt_balances
        balances = subcontract_receipt_balances(order)
        products = {p.material_id: p.material for p in order.items}
        shortages = [(mid, products[mid], planned - actual)
                     for mid, (planned, actual) in balances.items() if planned > actual]
        history = SubcontractProgress.query.filter_by(
            subcontract_order_id=id, process_type='short_close').order_by(SubcontractProgress.id.desc()).all()
        return render_template(
            'subcontract_detail.html',
            shortages=shortages, short_history=history,
            order=order,
            materials=materials,
            units=units,
            suppliers=suppliers,
            warehouses=get_active_warehouses(),
            reconciliation=reconciliation,
            operation_logs=get_recent_operation_logs('subcontract', id, document_created_at=order.created_at),
        )

    @app.route('/subcontract/<int:id>/create_return_draft', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def create_subcontract_return_draft(id):
        """从委外订单一键生成「委外余料退回」其他入库草稿（零 DDL，人工核对数量后入库）。"""
        from datetime import date as _date
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload, selectinload
        from app import (InOrder, InOrderItem, Material, SubcontractIssue,
                         SubcontractIssueItem, SubcontractItem, SubcontractOrder,
                         SubcontractReceive, SubcontractReceiveItem, api_error,
                         generate_order_no, log_operation, round_to_2_decimals,
                         validate_inventory_warehouse)
        from services.production_reconciliation import build_subcontract_reconciliation

        try:
            body = request.get_json(silent=True) or {}
            req_payload = SubcontractReturnDraftRequest(**(body if isinstance(body, dict) else {}))
        except ValidationError as exc:
            return api_error(f'退料参数无效：{exc}')

        from app import _acquire_order_write_lock
        order, ok = _acquire_order_write_lock(SubcontractOrder, id, ('pending', 'processing', 'partial', 'completed'))
        if not ok:
            return api_error('委外退料来源已变化，请刷新核对', 409)
        warehouse, wh_err = validate_inventory_warehouse(order.warehouse or '')
        if wh_err or warehouse is None:
            return api_error(wh_err or '委外单仓库无效或已停用，无法生成余料退回草稿')

        reconciliation = build_subcontract_reconciliation(order)
        issued_by_mat = {
            row['material_id']: float(row['issued_qty'])
            for row in reconciliation['materials']
            if float(row['issued_qty']) > 0
        }
        if not issued_by_mat:
            return api_error('该委外单尚无已完成的发料记录，无法生成余料退回草稿')

        # AUD-017：扣除历史累计已退回数量（含草稿与已完成），避免反复生成超额退料单
        returned_total_by_mat = {}
        return_prefix = f'委外余料退回：原委外单 {order.order_no}'
        escaped_prefix = return_prefix.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        existing_return_orders = (
            InOrder.query
            .options(selectinload(InOrder.items))
            .filter(
                InOrder.business_type == '其他入库',
                InOrder.status.in_(('pending', 'completed')),
                db.or_(
                    InOrder.purpose == return_prefix,
                    InOrder.purpose.like(f'{escaped_prefix} /%', escape='\\'),
                    InOrder.purpose.like(f'{escaped_prefix} %', escape='\\'),
                ),
            )
            .all()
        )
        for ret_ord in existing_return_orders:
            for ritem in (ret_ord.items or ()):
                if not ritem.material_id:
                    continue
                returned_total_by_mat[ritem.material_id] = round_to_2_decimals(
                    returned_total_by_mat.get(ritem.material_id, 0.0) + float(ritem.quantity or 0)
                )
        returnable_by_mat = {
            mid: round_to_2_decimals(max(0.0, issued_qty - returned_total_by_mat.get(mid, 0.0)))
            for mid, issued_qty in issued_by_mat.items()
        }

        draft_lines = []
        if req_payload.items:
            requested_sum = {}
            for row in req_payload.items:
                if row.material_id not in issued_by_mat:
                    return api_error('退料明细包含不在该委外单已发料中的物料')
                requested_sum[row.material_id] = round_to_2_decimals(
                    requested_sum.get(row.material_id, 0.0) + float(row.quantity)
                )
            for mid, qty in requested_sum.items():
                max_returnable = returnable_by_mat.get(mid, 0.0)
                if qty > max_returnable + 1e-6:
                    mat = db.session.get(Material, mid)
                    code = mat.code if mat else str(mid)
                    already = returned_total_by_mat.get(mid, 0.0)
                    return api_error(
                        f'物料 {code} 退回数量 {qty:.2f} 超过剩余可退数量 {max_returnable:.2f}（累计已发 {issued_by_mat[mid]:.2f}，已退含草稿 {already:.2f}）'
                    )
                draft_lines.append((mid, qty))
        else:
            for row in reconciliation['materials']:
                if row['vendor_remaining_verified']:
                    max_returnable = returnable_by_mat.get(row['material_id'], 0.0)
                    remaining = min(float(row['vendor_remaining_qty']), max_returnable)
                    if remaining > 1e-6:
                        draft_lines.append((row['material_id'], round_to_2_decimals(remaining)))
            if not draft_lines:
                return api_error('未算出可退余料，请核对供应商实物后填写实际退回数量')

        order_no = generate_order_no('OI')
        purpose_text = f'委外余料退回：原委外单 {order.order_no}'[:200]
        remark_text = (req_payload.remark or '').strip() or f'来源委外单 {order.order_no}，请核对实退数量后完成入库'

        in_order = InOrder(
            order_no=order_no,
            date=_date.today(),
            business_type='其他入库',
            supplier_id=order.supplier_id,
            warehouse=warehouse.name,
            location='',
            purpose=purpose_text,
            remark=remark_text[:200],
            status='pending',
            operator_id=current_user.id,
            total_amount=0.0,
        )
        try:
            db.session.add(in_order)
            db.session.flush()
            total_amount = 0.0
            for mid, qty in draft_lines:
                mat = db.session.get(Material, mid)
                price = round_to_2_decimals(float(getattr(mat, 'price', 0) or 0))
                amount = round_to_2_decimals(qty * price)
                total_amount = round_to_2_decimals(total_amount + amount)
                db.session.add(InOrderItem(
                    in_order_id=in_order.id,
                    material_id=mid,
                    quantity=qty,
                    price=price,
                    amount=amount,
                    remark=f'委外余料退回（原委外单 {order.order_no}）',
                ))
            in_order.total_amount = total_amount
            from services.subcontract_returns import _return_error
            db.session.flush()
            error = _return_error(in_order, parent=order, editing=True)
            if error:
                db.session.rollback()
                return api_error(error)
            stage_order_audit(
                'create_subcontract_return_draft',
                in_order,
                new={'source_subcontract_id': order.id, 'source_order_no': order.order_no, 'line_count': len(draft_lines)},
                reason=purpose_text,
            )
            payload = {
                'status': 'success',
                'msg': f'已生成委外余料退回入库草稿 {in_order.order_no}，请核对实退数量后人工完成入库',
                'id': in_order.id,
                'order_no': in_order.order_no,
                'redirect_url': f'/in_order/add?order_id={in_order.id}&type=other_in',
            }
            stage_document_response(payload)
            db.session.commit()
            log_operation('生成委外余料退回草稿', f'原委外单：{order.order_no} → 其他入库单：{in_order.order_no}', 'in_order', in_order.id)
            return jsonify(payload)
        except Exception as exc:
            db.session.rollback()
            app.logger.error(f'生成委外余料退回草稿失败: {exc}', exc_info=True)
            return jsonify({'status': 'error', 'msg': '生成委外余料退回草稿失败，请稍后重试'}), 500

    @app.route('/subcontract/<int:id>/bom_issue_plan')
    @require_role('admin', 'production', 'warehouse', 'finance')
    @login_required
    def subcontract_bom_issue_plan(id):
        from sqlalchemy.orm import joinedload, selectinload
        from app import Material, SubcontractIssue, SubcontractIssueItem, SubcontractItem, SubcontractOrder

        order = SubcontractOrder.query.options(
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.material).joinedload(Material.unit),
            selectinload(SubcontractOrder.issue_orders).selectinload(SubcontractIssue.items),
        ).get_or_404(id)
        try:
            plan, wh_obj, wh_err = _compute_subcontract_issue_plan_context(
                order, bom_ids=[int(value) for value in request.args.getlist('bom_id')])
        except ValueError:
            return jsonify(status='error', msg='请为每种委外产品选择一份有效 BOM'), 400
        return jsonify({
            'status': 'success',
            'order_id': order.id,
            'order_no': order.order_no,
            'warehouse_id': wh_obj.id if wh_obj else None,
            'warehouse_name': wh_obj.name if wh_obj else (order.warehouse or ''),
            'warehouse_warning': wh_err or '',
            'items': plan['items'],
            'bom_choices': plan['bom_choices'],
            'bom_ids': plan['bom_ids'],
            'needs_choice': plan['needs_choice'],
            'ambiguous_codes': plan['ambiguous_codes'],
            'missing_bom_products': plan['missing_bom_products'],
            'cycle_detected': plan['cycle_detected'],
            'max_depth_reached': plan['max_depth_reached'],
        })

    @app.route('/subcontract/<int:id>/create_bom_issue_draft', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_command_idempotent
    def create_subcontract_bom_issue_draft(id):
        from datetime import date as _date
        from pydantic import ValidationError
        from sqlalchemy.orm import selectinload
        from app import (
            Material,
            SubcontractIssue,
            SubcontractIssueItem,
            SubcontractItem,
            SubcontractOrder,
            Warehouse,
            _acquire_order_write_lock,
            api_error,
            assert_warehouse_active,
            generate_order_no,
            get_default_warehouse,
            location_management_enabled,
            log_audit,
            log_operation,
            round_to_2_decimals,
            validate_inventory_warehouse,
        )

        raw_payload = request.get_json(silent=True) or {}
        try:
            req_payload = SubcontractBomIssueDraftRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        order = SubcontractOrder.query.get_or_404(id)
        if order.status not in ('pending', 'processing'):
            return api_error('仅草稿或加工中的委外加工单可按 BOM 生成发料草稿', 400)

        order, locked = _acquire_order_write_lock(
            SubcontractOrder,
            id,
            ('pending', 'processing'),
            [
                selectinload(SubcontractOrder.items).joinedload(SubcontractItem.material),
                selectinload(SubcontractOrder.issue_orders).selectinload(SubcontractIssue.items),
            ],
        )
        if not locked:
            return api_error('委外单状态已变化或正在被并发处理，请刷新后重试', 409)

        wh_obj = None
        if req_payload.warehouse_id is not None:
            cand = db.session.get(Warehouse, req_payload.warehouse_id)
            if not cand or cand.status != 'active':
                db.session.rollback()
                return api_error('所选发料仓库不存在或已停用', 400)
            wh_obj = cand
        else:
            wh_name = (order.warehouse or '').strip()
            if not wh_name:
                default_wh = get_default_warehouse()
                wh_name = default_wh.name if default_wh else ''
            wh_obj, wh_err = validate_inventory_warehouse(wh_name)
            if wh_err or wh_obj is None:
                db.session.rollback()
                return api_error(wh_err or '委外单未指定有效仓库，请先选择发料仓库', 400)
            ok_wh, err_wh = assert_warehouse_active(wh_obj.name, allow_empty=False)
            if not ok_wh:
                db.session.rollback()
                return api_error(err_wh or '发料仓库已停用', 400)

        location = (req_payload.location or '').strip()
        if location_management_enabled() and not location:
            db.session.rollback()
            return api_error('库位管理已启用，请输入发料库位', 400)

        try:
            plan, _, _ = _compute_subcontract_issue_plan_context(
                order, target_warehouse=wh_obj, bom_ids=req_payload.bom_ids)
        except ValueError as exc:
            db.session.rollback()
            return api_error(str(exc), 400)
        if plan['needs_choice']:
            db.session.rollback()
            return api_error('同一委外产品存在多份启用 BOM，请明确选择一份', 400)
        if (plan['cycle_detected'] or plan['max_depth_reached']
                or plan['missing_bom_products'] or plan.get('ambiguous_codes')):
            db.session.rollback()
            return api_error('委外 BOM 缺失、版本不明确或无法完整展开，请核对总表或使用手工发料', 400)
        allowed = {row['material_id'] for row in plan['items']}
        draft_lines = []
        if req_payload.items:
            merged = {}
            remarks_by_mat = {}
            for line in req_payload.items:
                if line.material_id not in allowed:
                    db.session.rollback()
                    return api_error('原料不在当前所选 BOM 中，请刷新核对或手工发料', 400)
                qty = round_to_2_decimals(line.quantity)
                if qty <= 0:
                    db.session.rollback()
                    return api_error('发料数量必须大于 0', 400)
                merged[line.material_id] = round_to_2_decimals(merged.get(line.material_id, 0.0) + qty)
                if line.remark.strip():
                    remarks_by_mat[line.material_id] = line.remark.strip()[:200]
            for mid, qty in merged.items():
                mat = db.session.get(Material, mid)
                if not mat:
                    db.session.rollback()
                    return api_error(f'物料 {mid} 不存在', 400)
                if mat.status != 'active':
                    db.session.rollback()
                    return api_error(f'物料 {mat.code} 已停用，不能写入发料草稿', 400)
                draft_lines.append((mat, qty, remarks_by_mat.get(mid, f'委外按BOM带料 {order.order_no}')))
        else:
            for row in plan['items']:
                if row['is_inactive']:
                    continue
                qty = round_to_2_decimals(row['suggest_qty'])
                if qty <= 0:
                    continue
                mat = db.session.get(Material, row['material_id'])
                if mat and mat.status == 'active':
                    draft_lines.append((mat, qty, f'委外按BOM带料 {order.order_no}'))
            if not draft_lines:
                db.session.rollback()
                if plan['missing_bom_products']:
                    return api_error('委外产品暂未配置启用 BOM，或已无可发剩余原料，请检查 BOM 或手工新增发料单', 400)
                return api_error('当前委外单 BOM 原料已全部发料或已包含在待发草稿中', 400)

        try:
            freeze_basis = plan.get('freeze_basis')
            if freeze_basis:
                order.bom_snapshot = freeze_basis
            issue_no = generate_order_no('SF')
            issue = SubcontractIssue(
                issue_no=issue_no,
                date=_date.today(),
                subcontract_order_id=order.id,
                supplier_id=order.supplier_id,
                warehouse=wh_obj.name,
                location=location,
                remark=((req_payload.remark or '').strip() or f'来源于委外单 {order.order_no} 按 BOM 带料')[:200],
                status='pending',
                operator_id=current_user.id,
            )
            db.session.add(issue)
            db.session.flush()
            for mat, qty, item_remark in draft_lines:
                db.session.add(SubcontractIssueItem(
                    issue_id=issue.id,
                    material_id=mat.id,
                    quantity=qty,
                    unit_id=mat.unit_id,
                    remark=item_remark[:200],
                ))
            log_operation(
                '委外按BOM生成发料草稿',
                f'委外单 {order.order_no} 生成发料草稿 {issue_no}（{len(draft_lines)} 行）',
                'subcontract_issue',
                issue.id, commit=False,
            )
            log_audit(
                'create_bom_issue_draft',
                'subcontract_order',
                order.id,
                target_name=order.order_no,
                new_data={'issue_id': issue.id, 'issue_no': issue_no, 'line_count': len(draft_lines)}, commit=False,
            )
            payload = {
                'status': 'success',
                'msg': f'已按 BOM 生成委外发料草稿 {issue_no}（共 {len(draft_lines)} 项原料），请核对实发数量后完成过账',
                'id': issue.id,
                'issue_no': issue_no,
                'redirect_url': url_for('subcontract_issue_list', search=issue_no, detail_id=issue.id),
            }
            stage_document_response(payload)
            db.session.commit()
            return jsonify(payload)
        except Exception as exc:
            db.session.rollback()
            app.logger.error(f'委外按BOM生成发料草稿失败: {exc}', exc_info=True)
            return api_error('生成委外发料草稿失败，请稍后重试', 500)

    @app.route('/subcontract/<int:id>/print')
    @login_required
    def print_subcontract(id):
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SubcontractItem, SubcontractOrder, _fmt_date,
                         _material_row_common, _operator_name, _render_generic_document_print)
        order = SubcontractOrder.query.options(
            joinedload(SubcontractOrder.supplier),
            joinedload(SubcontractOrder.operator),
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.material).joinedload(Material.unit),
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.unit),
        ).get_or_404(id)
        rows = [
            _material_row_common(
                item,
                price=item.material.price if item.material else 0,
                amount=(item.quantity or 0) * (item.material.price or 0) if item.material else 0,
                extra={
                    'returned_quantity': item.returned_quantity or 0,
                    'loss': item.loss or 0,
                }
            )
            for item in order.items
        ]
        return _render_generic_document_print({
            'title': '委外加工单',
            'subtitle': 'SUBCONTRACT ORDER',
            'number_label': '委外单号',
            'number': order.order_no,
            'date_label': '委外日期',
            'date': _fmt_date(order.date),
            'status': order.status,
            'info': [
                ('加工厂商', order.supplier.name if order.supplier else ''),
                ('联系人', order.contact or ''),
                ('联系电话', order.phone or ''),
                ('交货期限', _fmt_date(order.deadline)),
                ('制单人', _operator_name(order)),
                ('总金额', f'{order.total_amount or 0:.2f}'),
            ],
            'remark': order.remark or '',
            'columns': [
                ('code', '产品编码', ''),
                ('name', '产品名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('quantity', '委外数量', 'right'),
                ('returned_quantity', '已回数量', 'right'),
                ('loss', '损耗', 'right'),
                ('price', '参考单价', 'right money'),
                ('amount', '参考金额', 'right money'),
            ],
            'rows': rows,
            'total_amount': order.total_amount or sum(row.get('amount', 0) or 0 for row in rows),
            'signatures': ['制单', '委外确认', '仓库', '财务'],
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/add', methods=['POST'])
    @require_role('production')
    @login_required
    @web_document_idempotent
    def add_subcontract():
        from flask_login import current_user
        from app import (SubcontractOrder, api_error, assert_warehouse_active,
                         generate_order_no, get_default_warehouse, log_operation,
                         parse_date_value, validate_inventory_warehouse)
        try:
            supplier_id = request.form.get('supplier_id')
            order_no = (request.form.get('order_no') or '').strip()
            contact = (request.form.get('contact') or '').strip()
            phone = (request.form.get('phone') or '').strip()
            deadline = parse_date_value(request.form.get('deadline'))
            remark = (request.form.get('remark') or '').strip()
            # P0-BUGFIX: 仓库必填（AGENTS.md 规则一）
            # P1-6（2026-09-25）：同时收 warehouse_id（ID 优先）与 warehouse 名称（旧客户端兜底）
            warehouse = (request.form.get('warehouse') or '').strip()
            raw_warehouse_id = request.form.get('warehouse_id')
            if not warehouse and not raw_warehouse_id:
                default_wh = get_default_warehouse()
                warehouse = default_wh.name if default_wh else ''
            if not warehouse and not raw_warehouse_id:
                return api_error('请选择仓库')
            wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
            if wh_err:
                return api_error(wh_err)
            warehouse = wh_obj.name
            wh_ok, wh_err = assert_warehouse_active(warehouse, allow_empty=False)
            if not wh_ok:
                return api_error(wh_err)

            order_no = generate_order_no('SC')

            order = SubcontractOrder(
                order_no=order_no,
                supplier_id=int(supplier_id) if supplier_id else None,
                contact=contact,
                phone=phone,
                deadline=deadline,
                warehouse=warehouse,
                remark=remark,
                status='pending',
                operator_id=current_user.id
            )
            db.session.add(order)
            try:
                db.session.flush()
                stage_document_response({'status': 'success'})
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试'}), 500
            log_operation('新建委外单', f'委外单：{order_no}', 'subcontract', order.id)
            return jsonify({'status': 'success'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/item/add', methods=['POST'])
    @require_role('production')
    @login_required
    def add_subcontract_item(id):
        from app import (Material, SubcontractItem, SubcontractOrder, api_error,
                         parse_float_value, round_to_2_decimals)
        order = SubcontractOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error('只有草稿状态的委外单可以添加明细')
        try:
            material_code = (request.form.get('material_code') or '').strip()
            quantity = parse_float_value(request.form.get('quantity'), 0)
            unit_id = request.form.get('unit_id')

            material = Material.query.filter_by(code=material_code).first()
            if not material:
                return api_error('物料编码不存在')
            error = _subcontract_material_error(material, unit_id)
            if error:
                db.session.rollback()
                return api_error(error)
            if quantity <= 0:
                return api_error('委外数量必须大于 0')
            from services.device_quantities import check_device_quantity
            try:
                check_device_quantity(material, request.form.get('quantity'))
            except ValueError as error:
                return api_error(f'{material_code}：{error}')

            item = SubcontractItem(
                subcontract_order_id=id,
                material_id=material.id,
                quantity=quantity,
                unit_id=int(unit_id) if unit_id else (material.unit_id or None)
            )
            db.session.add(item)
            db.session.flush()
            order.total_amount = round_to_2_decimals(sum(
                round_money_product(order_item.quantity or 0, order_item.material.price or 0)
                for order_item in order.items
            ))
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败'}), 500
            return jsonify({'status': 'success', 'msg': '委外明细新增成功', 'id': item.id})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/item/<int:item_id>/delete', methods=['POST'])
    @require_role('production')
    @login_required
    def delete_subcontract_item(id, item_id):
        from app import (SubcontractItem, SubcontractOrder, api_error, round_to_2_decimals)
        order = SubcontractOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error('只有草稿状态的委外单可以删除明细')
        item = SubcontractItem.query.get_or_404(item_id)
        if item.subcontract_order_id != id:
            return api_error('委外明细不存在或已被删除')
        db.session.delete(item)
        from services.mrp_reservations import _sync_lines
        _sync_lines('subcontract_order', order, order.order_no)
        order.total_amount = round_to_2_decimals(sum(
            round_money_product(order_item.quantity or 0, order_item.material.price or 0)
            for order_item in order.items
            if order_item.id != item_id
        ))
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"数据库操作失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500
        return jsonify({'status': 'success'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/issue', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_command_idempotent
    def quick_issue_subcontract(id):
        from flask_login import current_user
        from app import (Material, SubcontractIssue, SubcontractIssueItem,
                         SubcontractOrder, _acquire_order_write_lock,
                         allow_negative_stock, api_error,
                         assert_warehouse_active, generate_order_no,
                         get_warehouse_stock_quantities, is_stock_sufficient, location_management_enabled,
                         validate_inventory_warehouse,
                         log_operation, normalize_stock_quantity,
                         parse_float_value, round_to_2_decimals)
        # P2-3 收敛：库存三账（总账+流水+库位账）写入唯一入口。
        from services.warehouse_stock_service import apply_stock_delta
        order = SubcontractOrder.query.get_or_404(id)
        material_code = (request.form.get('material_code') or '').strip()
        quantity = round_to_2_decimals(parse_float_value(request.form.get('quantity'), 0))
        if not material_code:
            return api_error('请输入物料编码')
        if quantity <= 0:
            return api_error('发料数量必须大于 0')

        try:
            # BUG-2026-08-16-020 / AUD-005：加写锁后复核状态，已完结/已取消主单禁止继续发料
            order, ok = _acquire_order_write_lock(
                SubcontractOrder, id, ('pending', 'processing'))
            if not ok:
                return api_error('委外单已完结、已取消或已被删除，不能继续发料')

            # P0-BUGFIX: 仓库必填，从父委外单继承（AGENTS.md 规则一）
            warehouse = getattr(order, 'warehouse', '') or ''
            if not warehouse:
                db.session.rollback()
                return api_error('委外单未指定仓库，请先编辑委外单补充仓库')
            wh_ok, wh_err = assert_warehouse_active(warehouse, allow_empty=False)
            if not wh_ok:
                db.session.rollback()
                return api_error(wh_err)

            material = Material.query.filter_by(code=material_code).first()
            if not material:
                db.session.rollback()
                return api_error('物料编码不存在')
            error = _subcontract_material_error(material)
            if error:
                db.session.rollback()
                return api_error(error)
            warehouse_obj, warehouse_err = validate_inventory_warehouse(warehouse)
            if warehouse_err:
                db.session.rollback()
                return api_error(warehouse_err)
            current_stock = normalize_stock_quantity(
                get_warehouse_stock_quantities(warehouse_obj).get(material.id, 0) or 0
            )
            if not allow_negative_stock() and not is_stock_sufficient(current_stock, quantity):
                db.session.rollback()
                return api_error(f'物料 {material.code} 库存不足，当前库存：{current_stock:.2f}')

            # BUG-2026-08-16-001：开启库位管理时库位必填（AGENTS.md 规则二）
            location = (request.form.get('location') or '').strip()
            if location_management_enabled() and not location:
                db.session.rollback()
                return api_error('请输入库位')
            issue_no = generate_order_no('SF')
            issue = SubcontractIssue(
                issue_no=issue_no,
                subcontract_order_id=id,
                supplier_id=order.supplier_id,
                warehouse=warehouse,
                location=location,
                status='completed',
                operator_id=current_user.id
            )
            db.session.add(issue)
            db.session.flush()
            audit_checkpoint = stock_document_audit_checkpoint(issue, created=True)
            db.session.add(SubcontractIssueItem(
                issue_id=issue.id,
                material_id=material.id,
                quantity=quantity,
                unit_id=material.unit_id
            ))
            # P2-3 收敛：总账+流水+库位账经单点入口，delta 取负（发料=出库）。
            # BUG-2026-08-16-001 的库位同步由入口内部完成（库位键 location or warehouse
            # 与存量逐字一致，并发原子扣减语义保留）。
            ok, error_msg = apply_stock_delta(
                material, -quantity,
                transaction_type='subcontract_issue',
                reference_type='subcontract_issue',
                reference_id=issue.id,
                warehouse=issue.warehouse,
                location=location,
            )
            if not ok:
                db.session.rollback()
                return api_error(error_msg or '库存扣减失败')
            if order.status == 'pending':
                order.status = 'processing'
            stage_stock_document_snapshot(
                issue, deleting=False, operation='complete_subcontract_issue', checkpoint=audit_checkpoint,
                target_name=issue.issue_no, reason='快速委外发料',
            )
            payload = {'status': 'success', 'msg': '发料成功', 'issue_id': issue.id, 'issue_no': issue_no}
            stage_document_response(payload)
            db.session.commit()
            log_operation('委外发料', f'委外发料单：{issue_no}', 'subcontract_issue', issue.id)
            return jsonify(payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'委外快速发料失败: {e}')
            return api_error('发料失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/receive', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_command_idempotent
    def quick_receive_subcontract(id):
        from flask_login import current_user
        from app import (Material, SubcontractOrder, SubcontractReceive,
                         SubcontractReceiveItem, _acquire_order_write_lock,
                         api_error,
                         assert_warehouse_active, generate_order_no,
                         location_management_enabled, log_operation,
                         parse_float_value, round_to_2_decimals)
        # P2-3 收敛：库存三账写入唯一入口。
        from services.warehouse_stock_service import apply_stock_delta
        order = SubcontractOrder.query.get_or_404(id)
        material_code = (request.form.get('material_code') or '').strip()
        raw_qty_in = request.form.get('quantity')
        raw_price_in = request.form.get('price')
        if not material_code:
            return api_error('请输入产品编码')
        raw_qty = parse_float_value(raw_qty_in, None)
        if raw_qty is None or raw_qty <= 0:
            return api_error('收货数量必须大于 0')
        raw_price = 0.0 if raw_price_in in (None, '') else parse_float_value(raw_price_in, None)
        if raw_price is None or raw_price < 0:
            return api_error('加工费单价不能为负数')
        quantity = round_to_2_decimals(raw_qty)
        price = round_to_2_decimals(raw_price)
        if quantity <= 0:
            return api_error('收货数量必须大于 0')

        try:
            # BUG-2026-08-16-020 / AUD-005：加写锁后复核状态，已完结/已取消主单禁止继续收货
            order, ok = _acquire_order_write_lock(
                SubcontractOrder, id, ('pending', 'processing'))
            if not ok:
                return api_error('委外单已完结、已取消或已被删除，不能继续收货')

            # P0-BUGFIX: 仓库必填，从父委外单继承（AGENTS.md 规则一）
            warehouse = getattr(order, 'warehouse', '') or ''
            if not warehouse:
                db.session.rollback()
                return api_error('委外单未指定仓库，请先编辑委外单补充仓库')
            wh_ok, wh_err = assert_warehouse_active(warehouse, allow_empty=False)
            if not wh_ok:
                db.session.rollback()
                return api_error(wh_err)

            # BUG-2026-08-16-001：开启库位管理时库位必填（AGENTS.md 规则二）
            location = (request.form.get('location') or '').strip()
            if location_management_enabled() and not location:
                db.session.rollback()
                return api_error('请输入库位')
            material = Material.query.filter_by(code=material_code).populate_existing().with_for_update().first()
            if not material or material.status == 'inactive':
                db.session.rollback()
                return api_error(f'物料 {material_code} 已停用，不能收货' if material else '产品编码不存在')
            from services.subcontract_receipts import unlisted_receipt_error
            plan_error = unlisted_receipt_error(order, [material.id])
            if plan_error:
                db.session.rollback()
                return api_error(plan_error, 400)
            receive_no = generate_order_no('SR')
            receive = SubcontractReceive(
                receive_no=receive_no,
                subcontract_order_id=id,
                supplier_id=order.supplier_id,
                warehouse=warehouse,
                location=location,
                status='completed',
                total_quantity=quantity,
                total_scrap=0,
                operator_id=current_user.id
            )
            db.session.add(receive)
            db.session.flush()
            audit_checkpoint = stock_document_audit_checkpoint(receive, created=True)
            db.session.add(SubcontractReceiveItem(
                receive_id=receive.id,
                material_id=material.id,
                quantity=quantity,
                scrap_quantity=0,
                unit_id=material.unit_id,
                price=price,
                amount=round_money_product(quantity, price)
            ))
            # P2-3 收敛：收货入账经单点入口（BUG-2026-08-16-001 库位同步
            # 由入口内部完成，库位键 location or warehouse 与存量逐字一致）。
            ok, msg = apply_stock_delta(
                material, quantity,
                transaction_type='subcontract_receive',
                reference_type='subcontract_receive',
                reference_id=receive.id,
                warehouse=receive.warehouse,
                location=location,
            )
            if not ok:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': msg or '库存增加失败'}), 500

            refresh_subcontract_receipts(order.id)
            stage_stock_document_snapshot(
                receive, deleting=False, operation='complete_subcontract_receive', checkpoint=audit_checkpoint,
                target_name=receive.receive_no, reason='快速委外收货',
            )
            payload = {'status': 'success', 'msg': '收货成功', 'receive_id': receive.id, 'receive_no': receive_no}
            stage_document_response(payload)
            db.session.commit()
            log_operation('委外收货', f'委外收货单：{receive_no}', 'subcontract_receive', receive.id)
            return jsonify(payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'委外快速收货失败: {e}')
            return api_error('收货失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/edit', methods=['POST'])
    @require_role('production')
    @login_required
    def edit_subcontract_header(id):
        """编辑委外单基础信息（仅 pending 状态可编辑）"""
        from app import (SubcontractOrder, Supplier, api_error, log_operation, parse_date_value,
                         validate_inventory_warehouse, assert_warehouse_active,
                         _acquire_order_write_lock)
        order = SubcontractOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error('只有待处理状态的委外单可以编辑')

        data = request.get_json(silent=True) or request.form
        try:
            order, locked = _acquire_order_write_lock(SubcontractOrder, id, 'pending')
            if not locked:
                return api_error('单据状态已变化或正在操作，请刷新后重试')
            if 'warehouse_id' in data or 'warehouse' in data:
                warehouse, error = validate_inventory_warehouse(data.get('warehouse') or '', data.get('warehouse_id'))
                if error or warehouse is None:
                    return api_error(error or '请选择仓库')
                valid, error = assert_warehouse_active(warehouse.name, allow_empty=False)
                if not valid:
                    return api_error(error)
                if warehouse.name != order.warehouse:
                    if order.issue_orders or order.receive_orders:
                        return api_error('已有发料或收货记录，不能修改委外单仓库')
                    order.warehouse = warehouse.name
            if 'date' in data and data.get('date'):
                new_date = parse_date_value(data.get('date'))
                if new_date:
                    order.date = new_date
            if 'deadline' in data:
                deadline_str = (data.get('deadline') or '').strip()
                order.deadline = parse_date_value(deadline_str) if deadline_str else None
            if 'contact' in data:
                order.contact = (data.get('contact') or '').strip() or None
            if 'phone' in data:
                order.phone = (data.get('phone') or '').strip() or None
            if 'remark' in data:
                order.remark = (data.get('remark') or '').strip() or None
            if 'supplier_id' in data and data.get('supplier_id'):
                try:
                    supplier_id = int(data.get('supplier_id'))
                    if Supplier.query.get(supplier_id):
                        order.supplier_id = supplier_id
                except (TypeError, ValueError):
                    pass
            db.session.commit()
            log_operation('编辑委外单', f'委外单：{order.order_no}', 'subcontract', id)
            return jsonify({'status': 'success', 'msg': '保存成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'编辑委外单失败: {e}')
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/copy', methods=['POST'])
    @require_role('production')
    @login_required
    @web_document_command_idempotent
    def copy_subcontract(id):
        """复制委外加工单为新草稿（不复制发料/收货关联，避免脏数据）。"""
        from datetime import date
        from flask_login import current_user
        from sqlalchemy.orm import selectinload
        from app import (SubcontractItem, SubcontractOrder, api_error, generate_order_no,
                         log_operation, round_to_2_decimals, validate_inventory_warehouse,
                         get_default_warehouse, assert_warehouse_active)
        source = SubcontractOrder.query.options(
            selectinload(SubcontractOrder.items),
        ).get_or_404(id)
        if not source.items:
            return api_error('原委外单没有产品明细，不能复制')
        if any(not item.material or (item.material.status or 'active') != 'active' for item in source.items):
            return api_error('原委外单含已停用或不存在的产品，不能复制', 400)

        try:
            warehouse_name = source.warehouse or ''
            if not warehouse_name:
                default = get_default_warehouse()
                warehouse_name = default.name if default else ''
            warehouse, error = validate_inventory_warehouse(warehouse_name)
            if error or warehouse is None:
                return api_error(error or '请选择仓库')
            valid, error = assert_warehouse_active(warehouse.name, allow_empty=False)
            if not valid:
                return api_error(error)
            new_order = SubcontractOrder(
                order_no=generate_order_no('SUB'),
                date=date.today(),
                supplier_id=source.supplier_id,
                contact=source.contact,
                phone=source.phone,
                warehouse=warehouse.name,
                deadline=source.deadline,
                remark=(f'由委外单 {source.order_no} 复制生成'
                        + (f'；原备注：{source.remark}' if source.remark else '')),
                status='pending',
                operator_id=current_user.id,
                total_amount=0,
            )
            db.session.add(new_order)
            db.session.flush()

            total_amount = 0
            for item in source.items:
                qty = round_to_2_decimals(item.quantity or 0)
                if qty <= 0:
                    continue
                price = round_to_2_decimals(item.material.price if item.material and item.material.price else 0)
                amount = round_money_product(qty, price)
                db.session.add(SubcontractItem(
                    subcontract_order_id=new_order.id,
                    material_id=item.material_id,
                    unit_id=item.unit_id or (item.material.unit_id if item.material else None),
                    quantity=qty,
                    returned_quantity=0,
                    loss=0,
                ))
                total_amount = round_to_2_decimals(total_amount + amount)

            new_order.total_amount = total_amount
            response_payload = {'status': 'success', 'msg': '复制成功，已生成新的委外单草稿', 'id': new_order.id, 'order_no': new_order.order_no, 'redirect_url': url_for('subcontract_detail', id=new_order.id)}
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('复制委外单', f'{source.order_no} -> {new_order.order_no}', 'subcontract', new_order.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'复制委外单失败: {e}')
            return api_error('复制失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/submit', methods=['POST'])
    @require_role('production')
    @login_required
    def submit_subcontract(id):
        """提交委外单（pending -> processing）"""
        from app import SubcontractOrder, api_error, log_operation
        order = SubcontractOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error('只有待处理状态的委外单可以提交')
        if not order.items:
            return api_error('请先添加产品明细再提交')
        try:
            order.status = 'processing'
            db.session.commit()
            log_operation('提交委外单', f'委外单：{order.order_no}', 'subcontract', id)
            return jsonify({'status': 'success', 'msg': '委外单已提交，进入加工中'})
        except Exception:
            db.session.rollback()
            return api_error('提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/revert_to_pending', methods=['POST'])
    @require_role('production')
    @login_required
    def revert_subcontract_to_pending(id):
        """反提交委外单（processing/cancelled -> pending）"""
        from sqlalchemy.orm import selectinload
        from app import SubcontractOrder, _acquire_order_write_lock, api_error, log_operation
        order = SubcontractOrder.query.get_or_404(id)
        if order.status == 'completed':
            return api_error('已完结的委外单请使用「反完结」按钮')
        if order.status == 'pending':
            return api_error('该委外单已经是待处理状态')
        # 已发料或已收货的反提交需要先处理关联单据
        if order.issue_orders:
            return api_error('该委外单已发料，不能反提交')
        if order.receive_orders:
            return api_error('该委外单已收货，不能反提交')
        try:
            locked, ok = _acquire_order_write_lock(
                SubcontractOrder, id, order.status,
                [selectinload(SubcontractOrder.issue_orders),
                 selectinload(SubcontractOrder.receive_orders)],
            )
            if not ok or not locked:
                return api_error('该委外单状态已变更，请刷新后重试', 409)
            order = locked
            if order.issue_orders:
                db.session.rollback()
                return api_error('该委外单已发料，不能反提交')
            if order.receive_orders:
                db.session.rollback()
                return api_error('该委外单已收货，不能反提交')
            order.status = 'pending'
            stage_order_audit('revert_subcontract_to_pending', order, target_type='subcontract',
                              reason='撤回委外提交')
            db.session.commit()
            log_operation('反提交委外单', f'委外单：{order.order_no}', 'subcontract', id)
            return jsonify({'status': 'success', 'msg': '反提交成功，单据已回到待处理'})
        except Exception:
            db.session.rollback()
            return api_error('反提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/delete', methods=['POST'])
    @require_role('production')
    @login_required
    def delete_subcontract(id):
        from app import (SubcontractItem, SubcontractOrder, _acquire_order_write_lock,
                         api_error, log_operation)
        from sqlalchemy.orm import selectinload
        order = SubcontractOrder.query.get_or_404(id)
        # 仅待处理状态可删除，避免删除已发料/已收货/进行中的委外单造成库存与单据不一致
        if order.status != 'pending':
            return api_error('只有待处理状态的委外加工单可以删除')
        if order.project_links:
            return api_error('请先在工程进度解除委外单关联')
        # 已有发料/收货单据关联的委外单不能删除，否则会破坏外键与库存追溯链
        if order.issue_orders:
            return api_error('该委外加工单已有关联发料单，不能删除')
        if order.receive_orders:
            return api_error('该委外加工单已有关联收货单，不能删除')
        try:
            # P1-BUGFIX: 重新锁定并校验 pending 状态，防止并发提交后仍被物理删除
            locked, ok = _acquire_order_write_lock(
                SubcontractOrder, id, 'pending',
                [selectinload(SubcontractOrder.items),
                 selectinload(SubcontractOrder.issue_orders),
                 selectinload(SubcontractOrder.receive_orders)],
            )
            if not ok:
                return jsonify({'status': 'error', 'msg': '该委外加工单状态已变更，请刷新后重试'}), 409
            order = locked
            if order.project_links:
                db.session.rollback()
                return api_error('请先在工程进度解除委外单关联')
            if order.issue_orders:
                db.session.rollback()
                return api_error('该委外加工单已有关联发料单，不能删除')
            if order.receive_orders:
                db.session.rollback()
                return api_error('该委外加工单已有关联收货单，不能删除')
            from services.mrp_reservations import _resize_push
            _resize_push('subcontract_order', order.id, order.order_no)
            SubcontractItem.query.filter_by(subcontract_order_id=id).delete()
            db.session.delete(order)
            db.session.commit()
            log_operation('删除委外加工单', f'委外单：{order.order_no}', 'subcontract_order', id)
            return jsonify({'status': 'success'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"删除委外加工单失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/batch_delete', methods=['POST'])
    @require_role('production')
    @login_required
    def batch_delete_subcontract():
        from app import (SubcontractItem, SubcontractOrder, _acquire_order_write_lock,
                         api_error, log_operation)
        from sqlalchemy.orm import selectinload
        data = request.get_json(silent=True) or {}
        ids = data.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的委外加工单')
        # 预筛：状态与关联校验
        for oid in ids:
            order = db.session.get(SubcontractOrder, oid)
            if not order:
                continue
            if order.status != 'pending':
                return api_error(f'委外加工单“{order.order_no}”非待处理状态，不能删除')
            if order.project_links:
                return api_error('请先在工程进度解除委外单关联')
            if order.issue_orders:
                return api_error(f'委外加工单“{order.order_no}”已有关联发料单，不能删除')
            if order.receive_orders:
                return api_error(f'委外加工单“{order.order_no}”已有关联收货单，不能删除')
        deleted = []
        try:
            # P1-BUGFIX: 逐张加写锁再校验状态，防止并发提交后仍被物理删除。
            # _acquire_order_write_lock 内部 rollback 会撤销前一张未提交的 delete，
            # 因此每张单必须在循环内独立 commit。
            for oid in ids:
                locked, ok = _acquire_order_write_lock(
                    SubcontractOrder, oid, 'pending',
                    [selectinload(SubcontractOrder.items),
                     selectinload(SubcontractOrder.issue_orders),
                     selectinload(SubcontractOrder.receive_orders)],
                )
                if not ok:
                    db.session.rollback()
                    return api_error(f'委外加工单 {oid} 状态已变更，请刷新后重试')
                order = locked
                if order.issue_orders or order.receive_orders or order.project_links:
                    db.session.rollback()
                    return api_error(f'委外加工单“{order.order_no}”已有关联单据，不能删除')
                from services.mrp_reservations import _resize_push
                _resize_push('subcontract_order', order.id, order.order_no)
                SubcontractItem.query.filter_by(subcontract_order_id=oid).delete()
                db.session.delete(order)
                order_no = order.order_no
                db.session.commit()
                deleted.append(order_no)
            for order_no in deleted:
                log_operation('批量删除委外加工单', f'委外单：{order_no}', 'subcontract_order', None)
            return jsonify({'status': 'success'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"批量删除委外加工单失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/batch_update_status', methods=['POST'])
    @require_role('production')
    @login_required
    def batch_update_subcontract_status():
        from sqlalchemy.orm import selectinload
        from app import OperationLog, SubcontractOrder, SubcontractProgress, api_error, get_request_ip
        data = request.get_json(silent=True)
        if isinstance(data, dict):
            ids = data.get('ids', [])
            status = data.get('status', data.get('action', 'pending'))
        else:
            ids = request.form.getlist('ids')
            status = request.form.get('status') or request.form.get('action') or 'pending'

        try:
            ids = list(dict.fromkeys(int(item) for item in ids))
        except (TypeError, ValueError):
            return api_error('委外单参数格式错误')

        if not ids:
            return api_error('请选择要更新状态的委外单')

        if status not in {'pending', 'processing', 'completed', 'cancelled'}:
            return api_error('目标状态不合法')

        changes = []
        try:
            # Acquire all locks in one transaction. The per-document SQLite lock
            # helper starts a new transaction and cannot be called once per row here.
            db.session.rollback()
            query = SubcontractOrder.query.filter(SubcontractOrder.id.in_(ids)).order_by(SubcontractOrder.id)
            if db.engine.dialect.name == 'sqlite':
                db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            else:
                query = query.with_for_update()
            orders = {order.id: order for order in query.options(
                selectinload(SubcontractOrder.items),
                selectinload(SubcontractOrder.issue_orders),
                selectinload(SubcontractOrder.receive_orders),
            ).populate_existing().all()}
            for oid in ids:
                order = orders.get(oid)
                if order is None:
                    db.session.rollback()
                    return api_error('选中的委外单已不存在，请刷新后重试', 409)
                old_status = order.status
                if old_status == status:
                    continue
                if old_status == 'completed':
                    db.session.rollback()
                    return api_error(f'委外单 {order.order_no} 已完结，不能直接改为当前目标状态，请先执行反完结')
                if old_status == 'cancelled' and status in {'processing', 'completed'}:
                    db.session.rollback()
                    action = '开始加工' if status == 'processing' else '完结'
                    return api_error(f'委外单 {order.order_no} 已取消，不能直接{action}')
                if status in {'pending', 'cancelled'} and (order.issue_orders or order.receive_orders):
                    db.session.rollback()
                    action = '待处理' if status == 'pending' else '已取消'
                    return api_error(f'委外单 {order.order_no} 已有关联发料单或收货单，不能改为{action}')
                if status == 'processing' and not order.items:
                    db.session.rollback()
                    return api_error(f'委外单 {order.order_no} 缺少产品明细，不能进入加工中')
                if status == 'completed':
                    from services.subcontract_receipts import subcontract_receipt_balances
                    from services.subcontract_returns import _pending_error
                    reason = _pending_error(order)
                    if reason:
                        db.session.rollback()
                        return api_error(reason)
                    if any(d.status == 'pending' for d in [*order.issue_orders, *order.receive_orders]):
                        db.session.rollback()
                        return api_error(f'委外单 {order.order_no} 有未处理的收发草稿')
                    if any(a > b for a, b in subcontract_receipt_balances(order).values()):
                        db.session.rollback()
                        return api_error(f'委外单 {order.order_no} 有少收产品，请到详情逐项填写处理原因后完结')
                changes.append((order, old_status))

            for order, old_status in changes:
                oid = order.id
                SubcontractProgress.query.filter_by(subcontract_order_id=oid, process_type='auto_receipt_close').delete()
                order.status = status
                db.session.add(OperationLog(
                    user_id=current_user.id, operation_type='批量更新委外单状态',
                    operation_content=f'委外单：{order.order_no} ({old_status} -> {status})',
                    target_type='subcontract', target_id=oid, ip_address=get_request_ip(),
                ))
                stage_order_audit('batch_update_subcontract_status', order, target_type='subcontract',
                                  old={'status': old_status}, new={'status': status},
                                  reason='批量更新委外单状态')
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"数据库操作失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500
        updated = len(changes)
        return jsonify({'status': 'success', 'count': updated, 'msg': f'状态更新成功，共处理 {updated} 条'})

    @app.route('/subcontract/export')
    @login_required
    def export_subcontract():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SubcontractItem, SubcontractOrder,
                         _apply_status_date_filters, _apply_subcontract_search,
                         _get_order_list_filters, _subcontract_status_label,
                         _workbook_response, parse_date_value)
        rows = []
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'processing', 'completed', 'cancelled'))
        deadline_start = parse_date_value(request.args.get('deadline_start'))
        deadline_end = parse_date_value(request.args.get('deadline_end'))
        allowed_sorts = {'order_no', 'date', 'supplier_id', 'deadline', 'status', 'created_at', 'total_amount'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = SubcontractOrder.query.options(
            joinedload(SubcontractOrder.supplier),
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.material).joinedload(Material.unit),
            selectinload(SubcontractOrder.items).joinedload(SubcontractItem.unit),
        )
        query = _apply_status_date_filters(query, SubcontractOrder, status_filter, date_start, date_end)
        if deadline_start:
            query = query.filter(SubcontractOrder.deadline >= deadline_start)
        if deadline_end:
            query = query.filter(SubcontractOrder.deadline <= deadline_end)
        query = _apply_subcontract_search(query, search)
        sort_col = getattr(SubcontractOrder, sort_by, SubcontractOrder.created_at)
        orders = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).all()
        for order in orders:
            if order.items:
                for item in order.items:
                    material = item.material
                    unit = item.unit or (material.unit if material and material.unit else None)
                    rows.append([
                        order.order_no,
                        order.date.strftime('%Y-%m-%d') if order.date else '',
                        order.supplier.name if order.supplier else '',
                        order.contact or '',
                        order.phone or '',
                        order.deadline.strftime('%Y-%m-%d') if order.deadline else '',
                        material.code if material else '',
                        material.name if material else '',
                        material.spec if material else '',
                        unit.name if unit else '',
                        item.quantity or 0,
                        item.returned_quantity or 0,
                        item.loss or 0,
                        _subcontract_status_label(order.status),
                        order.remark or '',
                        order.warehouse or '',
                    ])
            else:
                rows.append([order.order_no, order.date.strftime('%Y-%m-%d') if order.date else '', order.supplier.name if order.supplier else '', order.contact or '', order.phone or '', order.deadline.strftime('%Y-%m-%d') if order.deadline else '', '', '', '', '', 0, 0, 0, _subcontract_status_label(order.status), order.remark or '', order.warehouse or ''])
        return _workbook_response(
            'subcontract_orders.xlsx',
            '委外加工',
            ['单据编号', '日期', '加工厂商', '联系人', '电话', '交货期限', '物料编码', '物料名称', '规格', '单位', '数量', '已回数量', '损耗', '状态', '备注', '仓库'],
            rows,
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/import', methods=['POST'])
    @require_role('production')
    @login_required
    def import_subcontract():
        from flask_login import current_user
        from app import (SubcontractItem, SubcontractOrder, _find_or_create_material,
                         _find_or_create_supplier, _get_excel_cell, _get_excel_number,
                         _import_result, _order_no_from_row, _parse_excel_date,
                         _read_import_sheet, api_error, round_to_2_decimals,
                         validate_excel_extension, validate_excel_size)
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的委外加工文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        aliases = {
            'order_no': ['单据编号', '委外加工单号', '委外单号'],
            'date': ['日期'],
            'supplier': ['加工厂商', '供应商'],
            'contact': ['联系人'],
            'phone': ['电话'],
            'deadline': ['交货期限', '交期'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['数量'],
            'remark': ['备注'],
            'warehouse': ['仓库', '仓库名称', '仓库编码'],
        }
        try:
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            from services.device_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '委外订单')
            if problem:
                return jsonify(status='error', msg=problem), 400
            required = {'supplier', 'material_code', 'quantity'}
            if not required.issubset(col_map):
                return api_error(f'Excel表头缺少必要列（加工厂商、物料编码、数量）。检测到的表头：{", ".join(header_row)}')
            from services.import_headers import import_header_conflict
            headers_by_no = {}
            orders_by_no = {}
            order_count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                supplier_name = _get_excel_cell(row, col_map, 'supplier')
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = _get_excel_number(row, col_map, 'quantity')
                if not supplier_name or not material_code or quantity <= 0:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：加工厂商、物料编码为空或数量不正确')
                    continue
                try:
                    warehouse = resolve_subcontract_import_warehouse(_get_excel_cell(row, col_map, 'warehouse'))
                except ValueError as error:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：{error}')
                order_no = _order_no_from_row(row, col_map, 'order_no', 'SC')
                conflict = import_header_conflict(headers_by_no, order_no, row_idx, {
                    '日期': _get_excel_cell(row, col_map, 'date'),
                    '加工厂商': _get_excel_cell(row, col_map, 'supplier'),
                    '联系人': _get_excel_cell(row, col_map, 'contact'),
                    '电话': _get_excel_cell(row, col_map, 'phone'),
                    '交货期限': _get_excel_cell(row, col_map, 'deadline'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                order = orders_by_no.get(order_no)
                if order and order.warehouse != warehouse.name:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：同一委外单不能使用不同仓库')
                if not order:
                    if SubcontractOrder.query.filter_by(order_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：委外单号 {order_no} 已存在')
                        continue
                    supplier = _find_or_create_supplier(supplier_name)
                    order = SubcontractOrder(
                        order_no=order_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        supplier_id=supplier.id if supplier else None,
                        warehouse=warehouse.name,
                        contact=_get_excel_cell(row, col_map, 'contact'),
                        phone=_get_excel_cell(row, col_map, 'phone'),
                        deadline=_parse_excel_date(_get_excel_cell(row, col_map, 'deadline'), None) if _get_excel_cell(row, col_map, 'deadline') else None,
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
                order.total_amount = (order.total_amount or 0) + round_money_product(quantity, material.price or 0)
                db.session.add(SubcontractItem(
                    subcontract_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=material.unit_id,
                ))
                item_count += 1
            db.session.commit()
            return _import_result('委外加工单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'委外加工导入失败: {e}')
            return api_error(f'委外加工导入失败，请稍后重试或联系管理员')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/complete', methods=['POST'])
    @require_role('production')
    @login_required
    def complete_subcontract_order(id):
        """完结委外单"""
        from app import SubcontractOrder, _acquire_order_write_lock, api_error, log_operation
        order = SubcontractOrder.query.get_or_404(id)
        if order.status == 'completed':
            return api_error('该委外单已完结', 409)
        if order.status == 'cancelled':
            return api_error('已取消的委外单不能完结')

        try:
            order, ok = _acquire_order_write_lock(SubcontractOrder, id, order.status)
            if not ok:
                db.session.rollback()
                return api_error('该委外单状态已变更，请刷新后重试', 409)
            from services.subcontract_returns import _pending_error
            reason = _pending_error(order)
            if reason:
                db.session.rollback()
                return api_error(reason)
            # AUD-030：存在待处理的委外发料单或收货单草稿时禁止直接完结主单
            from app import SubcontractIssue, SubcontractReceive
            pending_issue = SubcontractIssue.query.filter_by(subcontract_order_id=order.id, status='pending').first()
            if pending_issue:
                db.session.rollback()
                return api_error(f'存在待处理的委外发料单 {pending_issue.issue_no}，请先完成或删除后再完结委外单')
            pending_receive = SubcontractReceive.query.filter_by(subcontract_order_id=order.id, status='pending').first()
            if pending_receive:
                db.session.rollback()
                return api_error(f'存在待处理的委外收货单 {pending_receive.receive_no}，请先完成或删除后再完结委外单')
            from app import SubcontractProgress
            from services.subcontract_receipts import subcontract_receipt_balances
            inputs = request.get_json(silent=True) if request.is_json else request.form
            if not isinstance(inputs, dict) and request.is_json:
                return api_error('请按产品填写处理原因')
            products = {p.material_id: p.material for p in order.items}
            for mid, (planned, received) in subcontract_receipt_balances(order).items():
                if planned <= received:
                    continue
                missing = planned - received
                product = products[mid]
                reason = inputs.get(f'short_{mid}', '')
                if (not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 180
                        or (not request.is_json and inputs.get(f'gap_{mid}') != str(missing))):
                    db.session.rollback()
                    return api_error(f'{product.code} 少收 {missing}，请核对最新数量并填写该产品的处理原因（1至180字）')
                db.session.add(SubcontractProgress(
                    subcontract_order_id=id, process_type='short_close', operator_id=current_user.id,
                    quantity=float(missing), status='completed',
                    remark=f'{product.code}（物料ID {mid}）计划 {planned}，实收 {received}，少收 {missing}，处理原因：{reason.strip()}'))
            order.status = 'completed'
            db.session.commit()
            
            log_operation('完结委外单', f'委外单：{order.order_no}', 'subcontract', id)
            if not request.is_json and not request.headers.get('X-Requested-With'):
                return redirect(url_for('subcontract_detail', id=id))
            return jsonify({'status': 'success', 'msg': '委外单已完结'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/<int:id>/revert', methods=['POST'])
    @require_role('production')
    @login_required
    def revert_subcontract_order(id):
        """反完结委外单"""
        from app import SubcontractOrder, SubcontractProgress, _acquire_order_write_lock, api_error, log_operation
        order = SubcontractOrder.query.get_or_404(id)
        if order.status != 'completed':
            return api_error('只有已完结的委外单可以反完结', 409)
        try:
            order, ok = _acquire_order_write_lock(SubcontractOrder, id, 'completed')
            if not ok:
                return api_error('该委外单状态已变更，请刷新后重试', 409)
            SubcontractProgress.query.filter_by(subcontract_order_id=id, process_type='auto_receipt_close').delete()
            order.status = 'processing' if any(issue.status == 'completed' for issue in order.issue_orders) or any(receive.status == 'completed' for receive in order.receive_orders) else 'pending'
            stage_order_audit('revert_subcontract_order', order, target_type='subcontract',
                              reason='反完结委外单')
            db.session.commit()
            log_operation('反完结委外单', f'委外单：{order.order_no}', 'subcontract', id)
            if not request.is_json and not request.headers.get('X-Requested-With') and request.accept_mimetypes.best == 'text/html':
                return redirect(url_for('subcontract_detail', id=id))
            return jsonify({'status': 'success', 'msg': '反完结成功'})
        except Exception:
            db.session.rollback()
            return api_error('反完结失败，请稍后重试')

    @app.route('/subcontract_issue')
    @app.route('/subcontract/issue')
    @login_required
    def subcontract_issue_list():
        """委外发料单列表"""
        from datetime import date
        from sqlalchemy.orm import joinedload, selectinload
        from app import (SubcontractIssue, SubcontractIssueItem, SubcontractOrder,
                         Supplier, Unit, _apply_status_date_filters,
                         _apply_subcontract_issue_search, _get_order_list_filters,
                         get_active_warehouses, get_default_warehouse)
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        page = max(1, request.args.get('page', default=1, type=int))
        per_page = request.args.get('per_page', default=20, type=int)
        if per_page not in (20, 50, 100, 200):
            per_page = 20
        allowed_sorts = {'issue_no', 'date', 'subcontract_order_id', 'supplier_id', 'status', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = SubcontractIssue.query.options(
            joinedload(SubcontractIssue.subcontract_order),
            joinedload(SubcontractIssue.supplier),
            joinedload(SubcontractIssue.operator),
            selectinload(SubcontractIssue.items).joinedload(SubcontractIssueItem.material)
        )
        query = _apply_status_date_filters(query, SubcontractIssue, status_filter, date_start, date_end)
        query = _apply_subcontract_issue_search(query, search)
        sort_col = getattr(SubcontractIssue, sort_by, SubcontractIssue.created_at)
        pagination = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).paginate(page=page, per_page=per_page, error_out=False)
        issues = pagination.items
        subcontract_orders = SubcontractOrder.query.filter(
            SubcontractOrder.status.in_(['pending', 'processing'])
        ).order_by(SubcontractOrder.id.desc()).all()
        suppliers = Supplier.query.all()
        units = Unit.query.all()
        filters = {
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
        }
        return render_template(
            'subcontract_issue.html',
            issues=issues,
            pagination=pagination,
            subcontract_orders=subcontract_orders,
            suppliers=suppliers,
            units=units,
            filters=filters,
            sort_by=sort_by,
            sort_order=sort_order,
            per_page=per_page,
            today=date.today(),
            warehouses=get_active_warehouses(),
            default_warehouse=get_default_warehouse()
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_issue/add', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/issue/add', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_idempotent
    def add_subcontract_issue():
        """新增委外发料单"""
        from flask_login import current_user
        from app import (Material, SubcontractIssue, SubcontractIssueItem,
                         SubcontractOrder, api_error, assert_warehouse_active,
                         generate_order_no, get_default_warehouse,
                         location_management_enabled, log_operation,
                         parse_float_value, round_to_2_decimals,
                         validate_inventory_warehouse)
        try:
            subcontract_order_id = request.form.get('subcontract_order_id')
            issue_no = (request.form.get('issue_no') or '').strip()
            remark = (request.form.get('remark') or '').strip()

            if not subcontract_order_id:
                return api_error('请选择委外加工单')

            subcontract_order = SubcontractOrder.query.get(int(subcontract_order_id))
            if not subcontract_order:
                return api_error('委外加工单不存在')
            if subcontract_order.status not in ('pending', 'processing'):
                return api_error('委外加工单已完结或已取消，不能新增发料单')

            # P0-BUGFIX: 仓库必填，优先从父委外单继承（AGENTS.md 规则一）
            # P1-6（2026-09-25）：同时收 warehouse_id（ID 优先）与 warehouse 名称（旧客户端兜底）
            warehouse = (request.form.get('warehouse') or '').strip() or getattr(subcontract_order, 'warehouse', '') or ''
            raw_warehouse_id = request.form.get('warehouse_id')
            if not warehouse and not raw_warehouse_id:
                default_wh = get_default_warehouse()
                warehouse = default_wh.name if default_wh else ''
            if not warehouse and not raw_warehouse_id:
                return api_error('请选择仓库')
            wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
            if wh_err:
                return api_error(wh_err)
            warehouse = wh_obj.name
            wh_ok, wh_err = assert_warehouse_active(warehouse, allow_empty=False)
            if not wh_ok:
                return api_error(wh_err)

            # BUG-2026-08-16-001：开启库位管理时库位必填（AGENTS.md 规则二）
            location = (request.form.get('location') or '').strip()
            if location_management_enabled() and not location:
                return api_error('请输入库位')

            issue_no = generate_order_no('SF')

            issue = SubcontractIssue(
                issue_no=issue_no,
                subcontract_order_id=int(subcontract_order_id),
                supplier_id=subcontract_order.supplier_id,
                warehouse=warehouse,
                location=location,
                remark=remark,
                status='pending',
                operator_id=current_user.id
            )
            db.session.add(issue)
            db.session.flush()

            material_ids = request.form.getlist('material_id')
            material_codes = request.form.getlist('material_code')
            quantities = request.form.getlist('quantity')
            unit_ids = request.form.getlist('unit_id')
            remarks = request.form.getlist('item_remark')
            added = 0
            for idx, material_id in enumerate(material_ids):
                quantity = round_to_2_decimals(parse_float_value(quantities[idx] if idx < len(quantities) else None, 0))
                material_code = (material_codes[idx] if idx < len(material_codes) else '').strip()
                if not material_id and not material_code:
                    continue
                if quantity <= 0:
                    db.session.rollback()
                    return api_error(f'第{idx + 1}行发料数量必须大于0')
                material = None
                if material_id:
                    try:
                        material = db.session.get(Material, int(material_id))
                    except (TypeError, ValueError):
                        material = None
                if not material_id and material_code:
                    material = Material.query.filter_by(code=material_code).first()
                if not material:
                    db.session.rollback()
                    return api_error(f'第{idx + 1}行物料不存在，请重新选择')
                unit_id = unit_ids[idx] if idx < len(unit_ids) else ''
                error = _subcontract_material_error(material, unit_id, material_code)
                if error:
                    db.session.rollback()
                    return api_error(error)
                db.session.add(SubcontractIssueItem(
                    issue_id=issue.id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=int(unit_id) if unit_id else material.unit_id,
                    remark=remarks[idx] if idx < len(remarks) else ''
                ))
                added += 1
            if not added:
                db.session.rollback()
                return api_error('请至少填写一条有效发料明细')
            try:
                db.session.flush()
                response_payload = {'status': 'success', 'msg': '委外发料单创建成功', 'id': issue.id}
                if request.form.get('save_and_complete') == '1':
                    from services.web_document_idempotency import _post_saved_stock
                    return _post_saved_stock(issue, response_payload, 'complete_subcontract_issue')
                stage_document_response(response_payload, stock_family='subcontract_issue', stock_document=issue)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '创建失败，请稍后重试'}), 500
            
            log_operation('新增委外发料单', f'发料单：{issue_no}', 'subcontract_issue', issue.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            return api_error('创建失败，请稍后重试')

    @app.route('/subcontract/issue/<int:id>')
    @app.route('/subcontract_issue/<int:id>')
    @login_required
    def subcontract_issue_detail_fragment(id):
        from app import SubcontractIssue
        from markupsafe import escape as html_escape
        issue = SubcontractIssue.query.get_or_404(id)
        rows = [
            f'<p class="mb-2">发料单号：{html_escape(issue.issue_no)}</p>',
            '<div class="table-responsive"><table class="table table-sm table-bordered mb-0" data-detail-sort>',
            '<thead><tr><th>物料编码</th><th>物料名称</th><th class="text-end">数量</th><th>单位</th><th>备注</th></tr></thead><tbody>'
        ]
        for item in issue.items:
            rows.append(
                f'<tr><td>{html_escape(item.material.code) if item.material else ""}</td>'
                f'<td>{html_escape(item.material.name) if item.material else ""}</td>'
                f'<td class="text-end">{item.quantity or 0:.2f}</td>'
                f'<td>{html_escape(item.unit.name) if item.unit else ""}</td>'
                f'<td>{html_escape(item.remark or "")}</td></tr>'
            )
        if not issue.items:
            rows.append('<tr><td colspan="5" class="text-center text-muted">暂无明细</td></tr>')
        rows.append('</tbody></table></div>')
        from flask import make_response
        from services.document_edit_guard import page_revision
        response = make_response(''.join(rows))
        response.headers['X-WMS-Document-Read-Revision'] = page_revision()['token']
        return response

    @app.route('/subcontract/issue/<int:id>/print')
    @app.route('/subcontract_issue/<int:id>/print')
    @login_required
    def print_subcontract_issue(id):
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SubcontractIssue, SubcontractIssueItem, _fmt_date,
                         _material_row_common, _operator_name, _render_generic_document_print)
        issue = SubcontractIssue.query.options(
            joinedload(SubcontractIssue.subcontract_order),
            joinedload(SubcontractIssue.supplier),
            joinedload(SubcontractIssue.operator),
            selectinload(SubcontractIssue.items).joinedload(SubcontractIssueItem.material).joinedload(Material.unit),
            selectinload(SubcontractIssue.items).joinedload(SubcontractIssueItem.unit),
        ).get_or_404(id)
        rows = [_material_row_common(item) for item in issue.items]
        return _render_generic_document_print({
            'title': '委外发料单',
            'subtitle': 'SUBCONTRACT ISSUE',
            'number_label': '发料单号',
            'number': issue.issue_no,
            'date_label': '发料日期',
            'date': _fmt_date(issue.date),
            'status': issue.status,
            'info': [
                ('委外加工单', issue.subcontract_order.order_no if issue.subcontract_order else ''),
                ('加工厂商', issue.supplier.name if issue.supplier else ''),
                ('仓库', issue.warehouse or ''),
                ('库位', issue.location or ''),
                ('制单人', _operator_name(issue)),
                ('创建时间', _fmt_date(issue.created_at)),
            ],
            'remark': issue.remark or '',
            'columns': [
                ('code', '物料编码', ''),
                ('name', '物料名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('quantity', '发料数量', 'right'),
                ('remark', '备注', ''),
            ],
            'rows': rows,
            'signatures': ['制单', '发料', '委外签收', '仓库主管'],
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_issue/<int:id>/item/add', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/issue/<int:id>/item/add', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def add_subcontract_issue_item(id):
        """添加委外发料明细"""
        from app import (Material, SubcontractIssue, SubcontractIssueItem,
                         allow_negative_stock, api_error, get_warehouse_stock_quantities,
                         is_stock_sufficient, normalize_stock_quantity, parse_float_value,
                         validate_inventory_warehouse)
        issue = SubcontractIssue.query.get_or_404(id)
        if issue.status != 'pending':
            return api_error('只有待发料状态可以添加明细')
        
        try:
            material_code = (request.form.get('material_code') or '').strip()
            quantity = parse_float_value(request.form.get('quantity'), 0)

            if not material_code:
                return api_error('请选择物料')
            if quantity <= 0:
                return api_error('数量必须大于0')

            material = Material.query.filter_by(code=material_code).first()
            if not material:
                return api_error(f'物料 {material_code} 不存在')

            error = _subcontract_material_error(material)
            if error:
                db.session.rollback()
                return api_error(error)
            # 检查库存是否充足
            warehouse_obj, warehouse_err = validate_inventory_warehouse(issue.warehouse)
            if warehouse_err:
                return api_error(warehouse_err)
            required_quantity = quantity + sum(
                normalize_stock_quantity(sibling.quantity or 0)
                for sibling in issue.items
                if sibling.material_id == material.id
            )
            current_stock = normalize_stock_quantity(
                get_warehouse_stock_quantities(warehouse_obj).get(material.id, 0) or 0
            )
            if not allow_negative_stock() and not is_stock_sufficient(current_stock, required_quantity):
                return api_error(f'物料 {material_code} 库存不足：当前库存 {current_stock:.2f}，需要 {required_quantity:.2f}')
            
            item = SubcontractIssueItem(
                issue_id=id,
                material_id=material.id,
                quantity=quantity,
                unit_id=material.unit_id
            )
            db.session.add(item)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '添加失败，请稍后重试'}), 500
            
            return jsonify({'status': 'success', 'msg': '发料明细添加成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('添加失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_issue/<int:id>/complete', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/issue/<int:id>/complete', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def complete_subcontract_issue(id):
        """完成委外发料"""
        from sqlalchemy.orm import selectinload
        from app import (SubcontractIssue, _acquire_order_write_lock,
                         allow_negative_stock, api_error, assert_warehouse_active,
                         get_warehouse_stock_quantities, is_stock_sufficient,
                         log_operation, normalize_stock_quantity,
                         validate_inventory_warehouse)
        # P2-3 收敛：库存三账写入唯一入口。
        from services.warehouse_stock_service import apply_stock_delta
        issue = SubcontractIssue.query.get_or_404(id)
        if issue.status != 'pending':
            return api_error('只有待发料状态可以完成发料')

        if not issue.items:
            return api_error('发料单没有明细，无法完成')

        # P0-BUGFIX: 完成前校验仓库必填（AGENTS.md 规则一）
        if not getattr(issue, 'warehouse', ''):
            return api_error('发料单未指定仓库，无法完成')
        wh_ok, wh_err = assert_warehouse_active(issue.warehouse, allow_empty=False)
        if not wh_ok:
            return api_error(wh_err)

        try:
            # 加写锁并重新读取状态，避免多 worker 并发重复扣库存
            locked, ok = _acquire_order_write_lock(SubcontractIssue, id, 'pending', selectinload(SubcontractIssue.items))
            if not ok:
                return api_error('该委外发料单已提交，不能重复操作')
            issue = locked
            if issue.subcontract_order_id:
                from app import SubcontractOrder
                parent_order = SubcontractOrder.query.filter_by(id=issue.subcontract_order_id).with_for_update().first()
                if not parent_order or parent_order.status not in ('pending', 'processing'):
                    db.session.rollback()
                    return api_error('关联委外加工单已完结、已取消或不存在，不能完成发料')
            location_error = _complete_subcontract_location(issue)
            if location_error:
                db.session.rollback()
                return api_error(location_error)
            if not issue.items:
                db.session.rollback()
                return api_error('发料单没有明细，无法完成')
            # 先检查库存是否充足
            warehouse_obj, warehouse_err = validate_inventory_warehouse(issue.warehouse)
            if warehouse_err:
                db.session.rollback()
                return api_error(warehouse_err)
            warehouse_stock = get_warehouse_stock_quantities(warehouse_obj)
            required_by_material = {}
            materials_by_id = {}
            for item in issue.items:
                error = _subcontract_material_error(item.material, item.unit_id)
                if error:
                    db.session.rollback()
                    return api_error(error)
                if item.material:
                    required_by_material[item.material_id] = required_by_material.get(item.material_id, 0) + normalize_stock_quantity(item.quantity or 0)
                    materials_by_id[item.material_id] = item.material
            if not allow_negative_stock():
                for material_id, required_quantity in required_by_material.items():
                    material = materials_by_id[material_id]
                    current_stock = normalize_stock_quantity(warehouse_stock.get(material_id, 0) or 0)
                    if not is_stock_sufficient(current_stock, required_quantity):
                        db.session.rollback()
                        return jsonify({
                            'status': 'error',
                            'msg': f'物料 {material.code} 库存不足：当前库存 {current_stock:.2f}，需要 {required_quantity:.2f}'
                        })

            # 扣减库存（P2-3 收敛：经单点入口，原子扣减与库位同步由入口内部完成，
            # 并发超卖与失败仍标记 completed 的防护语义保留；
            # 库位键 issue.location or issue.warehouse 与 BUG-2026-08-16-001 逐字一致）
            audit_checkpoint = stock_document_audit_checkpoint(issue)
            for item in issue.items:
                if item.material:
                    ok, error_msg = apply_stock_delta(
                        item.material, -(item.quantity or 0),
                        transaction_type='subcontract_issue',
                        reference_type='subcontract_issue',
                        reference_id=issue.id,
                        warehouse=issue.warehouse,
                        location=issue.location,
                    )
                    if not ok:
                        db.session.rollback()
                        return api_error(error_msg or '库存扣减失败')

            issue.status = 'completed'
            if issue.subcontract_order_id and parent_order.status == 'pending':
                parent_order.status = 'processing'
            try:
                stage_stock_document_snapshot(
                    issue, deleting=False, operation='complete_subcontract_issue', checkpoint=audit_checkpoint,
                    target_name=issue.issue_no, reason='完成委外发料',
                )
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return api_error('提交失败，请稍后重试')

            log_operation('完成委外发料', f'发料单：{issue.issue_no}', 'subcontract_issue', id)
            return jsonify({'status': 'success', 'msg': '委外发料完成，库存已扣减'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_issue/<int:id>/revert', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/issue/<int:id>/revert', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def revert_subcontract_issue(id):
        """反提交委外发料"""
        from sqlalchemy.orm import selectinload
        from app import (SubcontractIssue, _acquire_order_write_lock,
                         api_error, log_operation)
        # P2-3 收敛：反提交经同一入口，delta 取正与发料严格对称。
        from services.warehouse_stock_service import apply_stock_delta, _reverse_recorded_order_stock
        issue = SubcontractIssue.query.get_or_404(id)
        if issue.status != 'completed':
            return api_error('只有已发料的委外发料单可以反提交')
        try:
            # 加写锁并重新读取状态，避免多 worker 并发反提交导致库存重复恢复
            locked, ok = _acquire_order_write_lock(SubcontractIssue, id, 'completed', selectinload(SubcontractIssue.items))
            if not ok:
                return api_error('该委外发料单已反提交，不能重复操作')
            issue = locked
            if issue.subcontract_order_id:
                from app import SubcontractOrder
                parent_order = SubcontractOrder.query.filter_by(id=issue.subcontract_order_id).with_for_update().first()
                if parent_order and parent_order.status in ('completed', 'cancelled'):
                    db.session.rollback()
                    return api_error('关联委外加工单已完结或已取消，不能反提交发料单')
                if parent_order:
                    from services.subcontract_returns import _reversal_error
                    reason = _reversal_error(parent_order, issue)
                    if reason:
                        db.session.rollback()
                        return api_error(reason)
            audit_checkpoint = stock_document_audit_checkpoint(issue)
            recorded_result = _reverse_recorded_order_stock(issue)
            if recorded_result is not None and not recorded_result[0]:
                db.session.rollback()
                return api_error(recorded_result[1])
            if recorded_result is None:
                for item in issue.items:
                    if item.material:
                        # P2-3 收敛：库存恢复经单点入口（库位恢复由入口内部完成，
                        # 库位键与完成端严格对称）。
                        ok, err = apply_stock_delta(
                            item.material, item.quantity or 0,
                            transaction_type='revert_subcontract_issue',
                            reference_type='subcontract_issue',
                            reference_id=issue.id,
                            remark=f'反提交委外发料 {issue.issue_no}',
                            warehouse=issue.warehouse,
                            location=issue.location,
                        )
                        if not ok:
                            db.session.rollback()
                            return api_error(err or '库存恢复失败')
            issue.status = 'pending'
            stage_stock_document_snapshot(
                issue, deleting=False, operation='revert_subcontract_issue', checkpoint=audit_checkpoint,
                target_name=issue.issue_no, reason='反提交委外发料',
            )
            db.session.commit()
            log_operation('反提交委外发料', f'发料单：{issue.issue_no}', 'subcontract_issue', id)
            return jsonify({'status': 'success', 'msg': '反提交成功，库存已恢复'})
        except Exception:
            db.session.rollback()
            return api_error('反提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_issue/<int:id>/delete', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/issue/<int:id>/delete', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/issue/delete/<int:id>', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def delete_subcontract_issue(id):
        """删除委外发料单"""
        from services.draft_stock_guard import DraftStockConflict
        from app import (SubcontractIssue, SubcontractIssueItem, StockTransaction,
                         _acquire_order_write_lock, api_error, log_operation)
        from sqlalchemy.orm import selectinload
        issue = SubcontractIssue.query.get_or_404(id)
        if issue.status != 'pending':
            return api_error('只有待发料状态可以删除')
        try:
            # P1-BUGFIX: 重新锁定并校验 pending 状态，防止并发完成后仍被物理删除
            locked, ok = _acquire_order_write_lock(
                SubcontractIssue, id, 'pending',
                selectinload(SubcontractIssue.items),
            )
            if not ok:
                return jsonify({'status': 'error', 'msg': '该委外发料单状态已变更，请刷新后重试'}), 409
            issue = locked
            stage_stock_document_snapshot(issue, deleting=True, reference_type='subcontract_issue',
                                          target_name=issue.issue_no)
            # 删除明细
            SubcontractIssueItem.query.filter_by(issue_id=id).delete()
            # BUG-2026-09-10-001：已反提交的单据可物理删除；同步清理完成与反提交
            # 产生的库存流水，避免库存台账保留指向已删除委外发料单的悬挂引用
            # （与 delete_in_order 对齐）。
            StockTransaction.query.filter_by(
                reference_type='subcontract_issue', reference_id=issue.id
            ).delete(synchronize_session=False)
            db.session.delete(issue)
            db.session.commit()
            log_operation('删除委外发料单', f'发料单：{issue.issue_no}', 'subcontract_issue', id)
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except DraftStockConflict as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'删除委外发料单失败: {e}')
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_issue/batch_delete', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/issue/batch_delete', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def batch_delete_subcontract_issue():
        from services.draft_stock_guard import DraftStockConflict
        from app import (SubcontractIssue, SubcontractIssueItem, StockTransaction,
                         _acquire_order_write_lock, api_error, log_operation)
        from sqlalchemy.orm import selectinload
        data = request.get_json(silent=True) or {}
        ids = data.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的委外发料单')
        issues = SubcontractIssue.query.filter(SubcontractIssue.id.in_(ids)).all()
        blocked = [issue.issue_no for issue in issues if issue.status != 'pending']
        if blocked:
            return api_error('只能删除待发料单据：' + '、'.join(blocked))
        deleted = []
        try:
            # P1-BUGFIX: 逐张加写锁再校验状态，防止并发完成后仍被物理删除。
            # _acquire_order_write_lock 内部 rollback 会撤销前一张未提交的 delete，
            # 因此每张单必须在循环内独立 commit。
            for issue_id in ids:
                locked, ok = _acquire_order_write_lock(
                    SubcontractIssue, issue_id, 'pending',
                    selectinload(SubcontractIssue.items),
                )
                if not ok:
                    db.session.rollback()
                    return api_error(f'委外发料单 {issue_id} 状态已变更，请刷新后重试')
                issue = locked
                stage_stock_document_snapshot(issue, deleting=True, reference_type='subcontract_issue',
                                              target_name=issue.issue_no, reason='批量草稿删除')
                SubcontractIssueItem.query.filter_by(issue_id=issue_id).delete()
                # BUG-2026-09-10-001：同步清理该委外发料单完成/反提交产生的库存流水
                StockTransaction.query.filter_by(
                    reference_type='subcontract_issue', reference_id=issue.id
                ).delete(synchronize_session=False)
                db.session.delete(issue)
                issue_no = issue.issue_no
                db.session.commit()
                deleted.append(issue_no)
            for issue_no in deleted:
                log_operation('批量删除委外发料单', f'发料单：{issue_no}', 'subcontract_issue', None)
            return jsonify({'status': 'success', 'msg': f'删除成功，共删除 {len(deleted)} 张委外发料单'})
        except DraftStockConflict as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量删除委外发料单失败: {e}')
            return api_error('删除失败，请稍后重试')

    @app.route('/subcontract_issue/export')
    @app.route('/subcontract/issue/export')
    @login_required
    def export_subcontract_issue():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SubcontractIssue, SubcontractIssueItem,
                         _apply_status_date_filters, _apply_subcontract_issue_search,
                         _get_order_list_filters, _subcontract_issue_status_label,
                         _workbook_response)
        rows = []
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        allowed_sorts = {'issue_no', 'date', 'subcontract_order_id', 'supplier_id', 'status', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = SubcontractIssue.query.options(
            joinedload(SubcontractIssue.subcontract_order),
            joinedload(SubcontractIssue.supplier),
            selectinload(SubcontractIssue.items).joinedload(SubcontractIssueItem.material).joinedload(Material.unit),
            selectinload(SubcontractIssue.items).joinedload(SubcontractIssueItem.unit),
        )
        query = _apply_status_date_filters(query, SubcontractIssue, status_filter, date_start, date_end)
        query = _apply_subcontract_issue_search(query, search)
        sort_col = getattr(SubcontractIssue, sort_by, SubcontractIssue.created_at)
        issues = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).all()
        for issue in issues:
            if issue.items:
                for item in issue.items:
                    material = item.material
                    unit = item.unit or (material.unit if material and material.unit else None)
                    rows.append([
                        issue.issue_no,
                        issue.date.strftime('%Y-%m-%d') if issue.date else '',
                        issue.subcontract_order.order_no if issue.subcontract_order else '',
                        issue.supplier.name if issue.supplier else '',
                        material.code if material else '',
                        material.name if material else '',
                        material.spec if material else '',
                        unit.name if unit else '',
                        item.quantity or 0,
                        _subcontract_issue_status_label(issue.status),
                        item.remark or issue.remark or '',
                        issue.warehouse or '',
                        issue.location or '',
                    ])
            else:
                rows.append([issue.issue_no, issue.date.strftime('%Y-%m-%d') if issue.date else '', issue.subcontract_order.order_no if issue.subcontract_order else '', issue.supplier.name if issue.supplier else '', '', '', '', '', 0, _subcontract_issue_status_label(issue.status), issue.remark or '', issue.warehouse or '', issue.location or ''])
        return _workbook_response(
            'subcontract_issues.xlsx',
            '委外发料',
            ['发料单号', '日期', '委外加工单号', '加工厂商', '物料编码', '物料名称', '规格', '单位', '数量', '状态', '备注', '仓库', '库位'],
            rows,
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_issue/import', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/issue/import', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def import_subcontract_issue():
        from flask_login import current_user
        from app import location_management_enabled
        from app import (SubcontractIssue, SubcontractIssueItem, SubcontractOrder,
                         _find_or_create_material, _find_or_create_supplier,
                         _get_excel_cell, _get_excel_number, _import_result,
                         _order_no_from_row, _parse_excel_date, _read_import_sheet,
                         api_error, validate_excel_extension, validate_excel_size)
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的委外发料文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        aliases = {
            'order_no': ['发料单号', '单据编号'],
            'date': ['日期'],
            'subcontract_no': ['委外加工单号', '委外单号'],
            'supplier': ['加工厂商', '供应商'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['数量'],
            'remark': ['备注'],
            'warehouse': ['仓库', '仓库名称', '仓库编码'],
            'location': ['库位', '库位名称'],
        }
        try:
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            from services.device_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '委外发料单')
            if problem:
                return jsonify(status='error', msg=problem), 400
            required = {'material_code', 'quantity'}
            if not required.issubset(col_map):
                return api_error(f'Excel表头缺少必要列（物料编码、数量）。检测到的表头：{", ".join(header_row)}')
            from services.import_headers import import_header_conflict
            headers_by_no = {}
            orders_by_no = {}
            order_count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = _get_excel_number(row, col_map, 'quantity')
                if not material_code or quantity <= 0:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：物料编码为空或数量不正确')
                    continue
                subcontract_no = _get_excel_cell(row, col_map, 'subcontract_no')
                subcontract_order = SubcontractOrder.query.filter_by(order_no=subcontract_no).first() if subcontract_no else None
                try:
                    warehouse = resolve_subcontract_import_warehouse(
                        _get_excel_cell(row, col_map, 'warehouse'), subcontract_order)
                except ValueError as error:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：{error}')
                issue_no = _order_no_from_row(row, col_map, 'order_no', 'SF')
                conflict = import_header_conflict(headers_by_no, issue_no, row_idx, {
                    '日期': _get_excel_cell(row, col_map, 'date'),
                    '加工厂商': _get_excel_cell(row, col_map, 'supplier'),
                    '委外单号': _get_excel_cell(row, col_map, 'subcontract_no'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                issue = orders_by_no.get(issue_no)
                location = _get_excel_cell(row, col_map, 'location') or (issue.location if issue else '')
                if location_management_enabled() and not location:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：库位管理已启用，请填写库位')
                if issue and issue.location != location:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：同一单据不能使用不同库位')
                if issue and issue.warehouse != warehouse.name:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：同一单据不能使用不同仓库')
                if not issue:
                    if SubcontractIssue.query.filter_by(issue_no=issue_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：发料单号 {issue_no} 已存在')
                        continue
                    supplier = subcontract_order.supplier if subcontract_order else _find_or_create_supplier(_get_excel_cell(row, col_map, 'supplier'))
                    issue = SubcontractIssue(
                        issue_no=issue_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        subcontract_order_id=subcontract_order.id if subcontract_order else None,
                        supplier_id=supplier.id if supplier else None,
                        warehouse=warehouse.name,
                        location=location,
                        remark=_get_excel_cell(row, col_map, 'remark'),
                        status='pending',
                        operator_id=current_user.id,
                    )
                    db.session.add(issue)
                    db.session.flush()
                    orders_by_no[issue_no] = issue
                    order_count += 1
                material = _find_or_create_material(
                    material_code,
                    _get_excel_cell(row, col_map, 'material_name'),
                    _get_excel_cell(row, col_map, 'spec'),
                    _get_excel_cell(row, col_map, 'unit'),
                    warnings=warnings,
                )
                error = _subcontract_material_error(material)
                if error:
                    db.session.rollback()
                    return api_error(error)
                db.session.add(SubcontractIssueItem(
                    issue_id=issue.id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=material.unit_id,
                    remark=_get_excel_cell(row, col_map, 'remark'),
                ))
                item_count += 1
            db.session.commit()
            return _import_result('委外发料单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'委外发料导入失败: {e}')
            return api_error(f'委外发料导入失败，请稍后重试或联系管理员')

    @app.route('/subcontract_receive')
    @app.route('/subcontract/receive')
    @login_required
    def subcontract_receive_list():
        """委外收货单列表"""
        from datetime import date
        from sqlalchemy.orm import joinedload, selectinload
        from app import (SubcontractOrder, SubcontractReceive, SubcontractReceiveItem,
                         Supplier, Unit, _apply_status_date_filters,
                         _apply_subcontract_receive_search, _get_order_list_filters,
                         get_active_warehouses, get_default_warehouse)
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        page = max(1, request.args.get('page', default=1, type=int))
        per_page = request.args.get('per_page', default=20, type=int)
        if per_page not in (20, 50, 100, 200):
            per_page = 20
        allowed_sorts = {'receive_no', 'date', 'subcontract_order_id', 'supplier_id', 'total_quantity', 'total_scrap', 'status', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = SubcontractReceive.query.options(
            joinedload(SubcontractReceive.subcontract_order),
            joinedload(SubcontractReceive.supplier),
            joinedload(SubcontractReceive.operator),
            selectinload(SubcontractReceive.items).joinedload(SubcontractReceiveItem.material)
        )
        query = _apply_status_date_filters(query, SubcontractReceive, status_filter, date_start, date_end)
        query = _apply_subcontract_receive_search(query, search)
        sort_col = getattr(SubcontractReceive, sort_by, SubcontractReceive.created_at)
        pagination = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).paginate(page=page, per_page=per_page, error_out=False)
        receives = pagination.items
        subcontract_orders = SubcontractOrder.query.filter_by(status='processing').all()
        suppliers = Supplier.query.all()
        units = Unit.query.all()
        filters = {
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
        }
        return render_template(
            'subcontract_receive.html',
            receives=receives,
            pagination=pagination,
            subcontract_orders=subcontract_orders,
            suppliers=suppliers,
            units=units,
            filters=filters,
            sort_by=sort_by,
            sort_order=sort_order,
            per_page=per_page,
            today=date.today(),
            warehouses=get_active_warehouses(),
            default_warehouse=get_default_warehouse()
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_receive/add', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/receive/add', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_idempotent
    def add_subcontract_receive():
        """新增委外收货单"""
        from flask_login import current_user
        from app import (Material, SubcontractOrder, SubcontractReceive,
                         SubcontractReceiveItem, api_error, assert_warehouse_active,
                         generate_order_no, get_default_warehouse,
                         location_management_enabled, log_operation,
                         parse_float_value, round_to_2_decimals,
                         validate_inventory_warehouse)
        try:
            subcontract_order_id = request.form.get('subcontract_order_id')
            receive_no = (request.form.get('receive_no') or '').strip()
            remark = (request.form.get('remark') or '').strip()

            if not subcontract_order_id:
                return api_error('请选择委外加工单')

            subcontract_order = SubcontractOrder.query.get(int(subcontract_order_id))
            if not subcontract_order:
                return api_error('委外加工单不存在')
            if subcontract_order.status not in ('pending', 'processing'):
                return api_error('委外加工单已完结或已取消，不能新增收货单')

            # P0-BUGFIX: 仓库必填，优先从父委外单继承（AGENTS.md 规则一）
            # P1-6（2026-09-25）：同时收 warehouse_id（ID 优先）与 warehouse 名称（旧客户端兜底）
            warehouse = (request.form.get('warehouse') or '').strip() or getattr(subcontract_order, 'warehouse', '') or ''
            raw_warehouse_id = request.form.get('warehouse_id')
            if not warehouse and not raw_warehouse_id:
                default_wh = get_default_warehouse()
                warehouse = default_wh.name if default_wh else ''
            if not warehouse and not raw_warehouse_id:
                return api_error('请选择仓库')
            wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
            if wh_err:
                return api_error(wh_err)
            warehouse = wh_obj.name
            wh_ok, wh_err = assert_warehouse_active(warehouse, allow_empty=False)
            if not wh_ok:
                return api_error(wh_err)

            # BUG-2026-08-16-001：开启库位管理时库位必填（AGENTS.md 规则二）
            location = (request.form.get('location') or '').strip()
            if location_management_enabled() and not location:
                return api_error('请输入库位')

            receive_no = generate_order_no('SR')

            receive = SubcontractReceive(
                receive_no=receive_no,
                subcontract_order_id=int(subcontract_order_id),
                supplier_id=subcontract_order.supplier_id,
                warehouse=warehouse,
                location=location,
                remark=remark,
                status='pending',
                operator_id=current_user.id
            )
            db.session.add(receive)
            db.session.flush()

            material_ids = request.form.getlist('material_id')
            material_codes = request.form.getlist('material_code')
            quantities = request.form.getlist('quantity')
            scrap_quantities = request.form.getlist('scrap_quantity')
            unit_ids = request.form.getlist('unit_id')
            prices = request.form.getlist('price')
            remarks = request.form.getlist('item_remark')
            total_quantity = 0
            total_scrap = 0
            for idx, material_id in enumerate(material_ids):
                raw_qty_in = quantities[idx] if idx < len(quantities) else None
                raw_scrap_in = scrap_quantities[idx] if idx < len(scrap_quantities) else None
                raw_price_in = prices[idx] if idx < len(prices) else None
                material_code = (material_codes[idx] if idx < len(material_codes) else '').strip()
                if not material_id and not material_code:
                    continue
                raw_qty = parse_float_value(raw_qty_in, None)
                if raw_qty is None:
                    db.session.rollback()
                    return api_error('收货数量必须是大于 0 的有限数字')
                if round_to_2_decimals(raw_qty) <= 0:
                    db.session.rollback()
                    return api_error(f'第{idx + 1}行收货数量必须大于0')
                raw_scrap = 0.0 if raw_scrap_in in (None, '') else parse_float_value(raw_scrap_in, None)
                if raw_scrap is None or raw_scrap < 0:
                    db.session.rollback()
                    return api_error('报废数量不能为负数')
                raw_price = 0.0 if raw_price_in in (None, '') else parse_float_value(raw_price_in, None)
                if raw_price is None or raw_price < 0:
                    db.session.rollback()
                    return api_error('加工费单价不能为负数')
                quantity = round_to_2_decimals(raw_qty)
                scrap_quantity = round_to_2_decimals(raw_scrap)
                price = round_to_2_decimals(raw_price)
                material = None
                if material_id:
                    try:
                        material = db.session.get(Material, int(material_id))
                    except (TypeError, ValueError):
                        material = None
                if not material_id and material_code:
                    material = Material.query.filter_by(code=material_code).first()
                if not material:
                    db.session.rollback()
                    return api_error(f'第{idx + 1}行物料不存在，请重新选择')
                if material.status == 'inactive':
                    db.session.rollback()
                    return api_error(f'物料 {material.code} 已停用，不能收货')
                unit_id = unit_ids[idx] if idx < len(unit_ids) else ''
                error = _subcontract_material_error(material, unit_id, material_code)
                if error:
                    db.session.rollback()
                    return api_error(error)
                db.session.add(SubcontractReceiveItem(
                    receive_id=receive.id,
                    material_id=material.id,
                    quantity=quantity,
                    scrap_quantity=scrap_quantity,
                    unit_id=int(unit_id) if unit_id else material.unit_id,
                    price=price,
                    amount=round_money_product(quantity, price),
                    remark=remarks[idx] if idx < len(remarks) else ''
                ))
                total_quantity += quantity
                total_scrap += scrap_quantity
            from services.subcontract_receipts import unlisted_receipt_error
            plan_error = unlisted_receipt_error(subcontract_order, [row.material_id for row in receive.items])
            if plan_error:
                db.session.rollback()
                return api_error(plan_error, 400)
            receive.total_quantity = total_quantity
            receive.total_scrap = total_scrap
            try:
                db.session.flush()
                response_payload = {'status': 'success', 'msg': '委外收货单创建成功', 'id': receive.id}
                if request.form.get('save_and_complete') == '1':
                    from services.web_document_idempotency import _post_saved_stock
                    return _post_saved_stock(receive, response_payload, 'complete_subcontract_receive')
                stage_document_response(response_payload, stock_family='subcontract_receive', stock_document=receive)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '创建失败，请稍后重试'}), 500
            
            log_operation('新增委外收货单', f'收货单：{receive_no}', 'subcontract_receive', receive.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            return api_error('创建失败，请稍后重试')

    @app.route('/subcontract/receive/<int:id>')
    @app.route('/subcontract_receive/<int:id>')
    @login_required
    def subcontract_receive_detail_fragment(id):
        from app import SubcontractReceive, price_dimension_enabled
        from markupsafe import escape as html_escape
        from services.price_visibility import PricePurpose, can_expose_price
        receive = SubcontractReceive.query.get_or_404(id)
        show_price = can_expose_price(PricePurpose.DOCUMENT_QUERY, price_enabled=price_dimension_enabled())
        fee_headers = (
            '<th class="text-end">单位加工费</th><th class="text-end">加工费金额</th>' if show_price else ''
        )
        rows = [
            f'<p class="mb-2">收货单号：{html_escape(receive.receive_no)}</p>',
            '<div class="table-responsive"><table class="table table-sm table-bordered mb-0" data-detail-sort>',
            '<thead><tr><th>物料编码</th><th>物料名称</th><th class="text-end">收货数量</th>'
            f'<th class="text-end">报废数量</th><th>单位</th>{fee_headers}</tr></thead><tbody>'
        ]
        for item in receive.items:
            fees = (
                f'<td class="text-end">{item.price or 0:.2f}</td>'
                f'<td class="text-end">{item.amount or 0:.2f}</td>'
            ) if show_price else ''
            rows.append(
                f'<tr><td>{html_escape(item.material.code) if item.material else ""}</td>'
                f'<td>{html_escape(item.material.name) if item.material else ""}</td>'
                f'<td class="text-end">{item.quantity or 0:.2f}</td>'
                f'<td class="text-end">{item.scrap_quantity or 0:.2f}</td>'
                f'<td>{html_escape(item.unit.name) if item.unit else ""}</td>{fees}</tr>'
            )
        if not receive.items:
            rows.append(f'<tr><td colspan="{7 if show_price else 5}" class="text-center text-muted">暂无明细</td></tr>')
        rows.append('</tbody></table></div>')
        from flask import make_response
        from services.document_edit_guard import page_revision
        response = make_response(''.join(rows))
        response.headers['X-WMS-Document-Read-Revision'] = page_revision()['token']
        return response

    @app.route('/subcontract/receive/<int:id>/print')
    @app.route('/subcontract_receive/<int:id>/print')
    @login_required
    def print_subcontract_receive(id):
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SubcontractReceive, SubcontractReceiveItem, _fmt_date,
                         _material_row_common, _operator_name, _render_generic_document_print)
        receive = SubcontractReceive.query.options(
            joinedload(SubcontractReceive.subcontract_order),
            joinedload(SubcontractReceive.supplier),
            joinedload(SubcontractReceive.operator),
            selectinload(SubcontractReceive.items).joinedload(SubcontractReceiveItem.material).joinedload(Material.unit),
            selectinload(SubcontractReceive.items).joinedload(SubcontractReceiveItem.unit),
        ).get_or_404(id)
        rows = [
            _material_row_common(
                item,
                price=item.price or 0,
                amount=item.amount or 0,
                extra={'scrap_quantity': item.scrap_quantity or 0}
            )
            for item in receive.items
        ]
        return _render_generic_document_print({
            'title': '委外入库单',
            'subtitle': 'SUBCONTRACT RECEIVE',
            'number_label': '入库单号',
            'number': receive.receive_no,
            'date_label': '入库日期',
            'date': _fmt_date(receive.date),
            'status': receive.status,
            'info': [
                ('委外加工单', receive.subcontract_order.order_no if receive.subcontract_order else ''),
                ('加工厂商', receive.supplier.name if receive.supplier else ''),
                ('仓库', receive.warehouse or ''),
                ('库位', receive.location or ''),
                ('收货数量', f'{receive.total_quantity or 0:.2f}'),
                ('报废数量', f'{receive.total_scrap or 0:.2f}'),
                ('制单人', _operator_name(receive)),
                ('创建时间', _fmt_date(receive.created_at)),
            ],
            'remark': receive.remark or '',
            'columns': [
                ('code', '物料编码', ''),
                ('name', '物料名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('quantity', '收货数量', 'right'),
                ('scrap_quantity', '报废数量', 'right'),
                ('price', '单位加工费', 'right money'),
                ('amount', '加工费金额', 'right money'),
                ('remark', '备注', ''),
            ],
            'rows': rows,
            'total_quantity': receive.total_quantity or sum(row.get('quantity', 0) or 0 for row in rows),
            'total_amount': sum(row.get('amount', 0) or 0 for row in rows),
            'signatures': ['制单', '收货', '质检', '仓库'],
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_receive/<int:id>/item/add', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/receive/<int:id>/item/add', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def add_subcontract_receive_item(id):
        """添加委外收货明细"""
        from app import (Material, SubcontractReceive, SubcontractReceiveItem,
                         api_error, parse_float_value, round_to_2_decimals)
        receive = SubcontractReceive.query.get_or_404(id)
        if receive.status != 'pending':
            return api_error('只有待收货状态可以添加明细')
        if receive.subcontract_order_id:
            from app import SubcontractOrder
            parent_order = db.session.get(SubcontractOrder, receive.subcontract_order_id)
            if not parent_order or parent_order.status not in ('pending', 'processing'):
                return api_error('关联委外加工单已完结或已取消，不能添加收货明细')
        
        try:
            material_code = (request.form.get('material_code') or '').strip()
            raw_qty_in = request.form.get('quantity')
            raw_scrap_in = request.form.get('scrap_quantity')
            raw_price_in = request.form.get('price')

            if not material_code:
                return api_error('请选择物料')
            raw_qty = parse_float_value(raw_qty_in, None)
            if raw_qty is None or raw_qty <= 0:
                return api_error('收货数量必须大于0')
            raw_scrap = 0.0 if raw_scrap_in in (None, '') else parse_float_value(raw_scrap_in, None)
            if raw_scrap is None or raw_scrap < 0:
                return api_error('报废数量不能为负数')
            raw_price = 0.0 if raw_price_in in (None, '') else parse_float_value(raw_price_in, None)
            if raw_price is None or raw_price < 0:
                return api_error('加工费单价不能为负数')
            quantity = round_to_2_decimals(raw_qty)
            scrap_quantity = round_to_2_decimals(raw_scrap)
            if quantity <= 0:
                return api_error('收货数量必须大于0')
            
            material = Material.query.filter_by(code=material_code).populate_existing().with_for_update().first()
            if not material or material.status == 'inactive':
                db.session.rollback()
                return api_error(f'物料 {material_code} 已停用，不能收货' if material else f'物料 {material_code} 不存在')

            from services.subcontract_receipts import unlisted_receipt_error
            plan_error = unlisted_receipt_error(parent_order if receive.subcontract_order_id else None, [material.id])
            if plan_error:
                db.session.rollback()
                return api_error(plan_error, 400)
            price = round_to_2_decimals(raw_price)
            item = SubcontractReceiveItem(
                receive_id=id,
                material_id=material.id,
                quantity=quantity,
                scrap_quantity=scrap_quantity,
                unit_id=material.unit_id,
                price=price,
                amount=round_money_product(quantity, price),
            )
            db.session.add(item)
            try:
                db.session.flush()
                db.session.expire(receive, ['items'])
                receive.total_quantity = sum(i.quantity for i in receive.items)
                receive.total_scrap = sum(i.scrap_quantity or 0 for i in receive.items)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '添加失败，请稍后重试'}), 500
            
            return jsonify({'status': 'success', 'msg': '收货明细添加成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('添加失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_receive/<int:id>/complete', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/receive/<int:id>/complete', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def complete_subcontract_receive(id):
        """完成委外收货"""
        from sqlalchemy.orm import selectinload
        from app import (SubcontractReceive, _acquire_order_write_lock,
                         api_error, assert_warehouse_active,
                         log_operation)
        # P2-3 收敛：库存三账写入唯一入口。
        from services.warehouse_stock_service import apply_stock_delta
        receive = SubcontractReceive.query.get_or_404(id)
        if receive.status != 'pending':
            return api_error('只有待收货状态可以完成收货')

        if not receive.items:
            return api_error('收货单没有明细，无法完成')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发重复入库
            locked, ok = _acquire_order_write_lock(SubcontractReceive, id, 'pending', selectinload(SubcontractReceive.items))
            if not ok:
                return api_error('该委外收货单已提交，不能重复操作')
            receive = locked
            if receive.subcontract_order_id:
                from app import SubcontractOrder
                parent_order = SubcontractOrder.query.filter_by(id=receive.subcontract_order_id).with_for_update().first()
                if not parent_order or parent_order.status not in ('pending', 'processing'):
                    db.session.rollback()
                    return api_error('关联委外加工单已完结、已取消或不存在，不能完成收货')
            if not getattr(receive, 'warehouse', ''):
                db.session.rollback()
                return api_error('收货单未指定仓库，无法完成')
            wh_ok, wh_err = assert_warehouse_active(receive.warehouse, allow_empty=False)
            if not wh_ok:
                db.session.rollback()
                return api_error(wh_err)
            location_error = _complete_subcontract_location(receive)
            if location_error:
                db.session.rollback()
                return api_error(location_error)
            if not receive.items:
                db.session.rollback()
                return api_error('收货单没有明细，无法完成')
            for row in receive.items:
                error = _subcontract_material_error(row.material, row.unit_id)
                if error:
                    db.session.rollback()
                    return api_error(error)
            from services.subcontract_receipts import unlisted_receipt_error
            plan_error = unlisted_receipt_error(parent_order if receive.subcontract_order_id else None, [row.material_id for row in receive.items])
            if plan_error:
                db.session.rollback()
                return api_error(plan_error, 400)
            # 增加库存
            audit_checkpoint = stock_document_audit_checkpoint(receive)
            total_quantity = 0
            total_scrap = 0
            for item in receive.items:
                if (item.scrap_quantity or 0) < 0:
                    db.session.rollback()
                    return api_error('收货明细报废数量不能为负数')
                if (item.price or 0) < 0:
                    db.session.rollback()
                    return api_error('收货明细加工费单价不能为负数')
                # P2-3 收敛：与 quick_receive_subcontract 对称，经单点入口
                # （库位同步由入口内部完成，库位键与存量逐字一致）。
                ok, err = apply_stock_delta(
                    item.material, item.quantity or 0,
                    transaction_type='subcontract_receive',
                    reference_type='subcontract_receive',
                    reference_id=receive.id,
                    remark=f'完成委外收货 {receive.receive_no}',
                    warehouse=receive.warehouse,
                    location=receive.location,
                )
                if not ok:
                    db.session.rollback()
                    return api_error(err or '库存增加失败')
                total_quantity += item.quantity or 0
                total_scrap += item.scrap_quantity or 0

            receive.status = 'completed'
            receive.total_quantity = total_quantity
            receive.total_scrap = total_scrap
            refresh_subcontract_receipts(receive.subcontract_order_id)
            try:
                stage_stock_document_snapshot(
                    receive, deleting=False, operation='complete_subcontract_receive', checkpoint=audit_checkpoint,
                    target_name=receive.receive_no, reason='完成委外收货',
                )
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试'}), 500

            log_operation('完成委外收货', f'收货单：{receive.receive_no}', 'subcontract_receive', id)
            return jsonify({'status': 'success', 'msg': '委外收货完成，库存已增加'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_receive/<int:id>/revert', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/receive/<int:id>/revert', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def revert_subcontract_receive(id):
        """反提交委外收货"""
        from sqlalchemy.orm import selectinload
        from app import (SubcontractReceive, _acquire_order_write_lock, api_error,
                         log_operation)
        # P2-3 收敛：反提交经同一入口，delta 取负与收货严格对称。
        from services.warehouse_stock_service import apply_stock_delta, _reverse_recorded_order_stock
        receive = SubcontractReceive.query.get_or_404(id)
        if receive.status != 'completed':
            return api_error('只有已入库的委外收货单可以反提交')
        try:
            # 加写锁并重新读取状态，避免多 worker 并发反提交导致库存重复回退
            locked, ok = _acquire_order_write_lock(SubcontractReceive, id, 'completed', selectinload(SubcontractReceive.items))
            if not ok:
                return api_error('该委外收货单已反提交，不能重复操作')
            receive = locked
            if receive.subcontract_order_id:
                from app import SubcontractOrder, SubcontractProgress
                parent = db.session.get(SubcontractOrder, receive.subcontract_order_id)
                if not parent or parent.status == 'cancelled' or (
                    parent.status == 'completed' and not SubcontractProgress.query.filter_by(
                        subcontract_order_id=parent.id, process_type='auto_receipt_close').first()
                ):
                    db.session.rollback()
                    return api_error('原委外单不存在、已取消或已人工完结，不能反提交收货')
            audit_checkpoint = stock_document_audit_checkpoint(receive)
            recorded_result = _reverse_recorded_order_stock(receive)
            if recorded_result is not None and not recorded_result[0]:
                db.session.rollback()
                return api_error(recorded_result[1])
            if recorded_result is None:
                for item in receive.items:
                    if item.material:
                        # P2-3 收敛：库存回退经单点入口，delta 取负（与收货对称），
                        # 库位回退由入口内部完成。
                        ok, error_msg = apply_stock_delta(
                            item.material,
                            -(item.quantity or 0),
                            transaction_type='revert_subcontract_receive',
                            reference_type='subcontract_receive',
                            reference_id=receive.id,
                            remark=f'反提交委外收货 {receive.receive_no}',
                            warehouse=receive.warehouse,
                            location=receive.location,
                        )
                        if not ok:
                            db.session.rollback()
                            return api_error(error_msg or '库存回退失败')
            receive.status = 'pending'
            refresh_subcontract_receipts(receive.subcontract_order_id)
            stage_stock_document_snapshot(
                receive, deleting=False, operation='revert_subcontract_receive', checkpoint=audit_checkpoint,
                target_name=receive.receive_no, reason='反提交委外收货',
            )
            db.session.commit()
            log_operation('反提交委外收货', f'收货单：{receive.receive_no}', 'subcontract_receive', id)
            return jsonify({'status': 'success', 'msg': '反提交成功，库存已回退'})
        except Exception:
            db.session.rollback()
            return api_error('反提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_receive/<int:id>/delete', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/receive/<int:id>/delete', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/receive/delete/<int:id>', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def delete_subcontract_receive(id):
        """删除委外收货单"""
        from services.draft_stock_guard import DraftStockConflict
        from app import (SubcontractReceive, SubcontractReceiveItem, StockTransaction,
                         _acquire_order_write_lock, api_error, log_operation)
        from sqlalchemy.orm import selectinload
        receive = SubcontractReceive.query.get_or_404(id)
        if receive.status != 'pending':
            return api_error('只有待收货状态可以删除')

        try:
            # P1-BUGFIX: 重新锁定并校验 pending 状态，防止并发完成后仍被物理删除
            locked, ok = _acquire_order_write_lock(
                SubcontractReceive, id, 'pending',
                selectinload(SubcontractReceive.items),
            )
            if not ok:
                return jsonify({'status': 'error', 'msg': '该委外收货单状态已变更，请刷新后重试'}), 409
            receive = locked
            stage_stock_document_snapshot(receive, deleting=True, reference_type='subcontract_receive',
                                          target_name=receive.receive_no)
            # 删除明细
            SubcontractReceiveItem.query.filter_by(receive_id=id).delete()
            # BUG-2026-09-10-001：已反提交的单据可物理删除；同步清理完成与反提交
            # 产生的库存流水，避免库存台账保留指向已删除委外收货单的悬挂引用
            # （与 delete_in_order 对齐）。
            StockTransaction.query.filter_by(
                reference_type='subcontract_receive', reference_id=receive.id
            ).delete(synchronize_session=False)
            db.session.delete(receive)
            db.session.commit()

            log_operation('删除委外收货单', f'收货单：{receive.receive_no}', 'subcontract_receive', id)
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except DraftStockConflict as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'删除委外收货单失败: {e}')
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_receive/batch_delete', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/receive/batch_delete', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def batch_delete_subcontract_receive():
        from services.draft_stock_guard import DraftStockConflict
        from app import (SubcontractReceive, SubcontractReceiveItem, StockTransaction,
                         _acquire_order_write_lock, api_error, log_operation)
        from sqlalchemy.orm import selectinload
        data = request.get_json(silent=True) or {}
        ids = data.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的委外入库单')
        receives = SubcontractReceive.query.filter(SubcontractReceive.id.in_(ids)).all()
        blocked = [receive.receive_no for receive in receives if receive.status != 'pending']
        if blocked:
            return api_error('只能删除待入库单据：' + '、'.join(blocked))
        deleted = []
        try:
            # P1-BUGFIX: 逐张加写锁再校验状态，防止并发完成后仍被物理删除。
            # _acquire_order_write_lock 内部 rollback 会撤销前一张未提交的 delete，
            # 因此每张单必须在循环内独立 commit。
            for receive_id in ids:
                locked, ok = _acquire_order_write_lock(
                    SubcontractReceive, receive_id, 'pending',
                    selectinload(SubcontractReceive.items),
                )
                if not ok:
                    db.session.rollback()
                    return api_error(f'委外收货单 {receive_id} 状态已变更，请刷新后重试')
                receive = locked
                stage_stock_document_snapshot(receive, deleting=True, reference_type='subcontract_receive',
                                              target_name=receive.receive_no, reason='批量草稿删除')
                SubcontractReceiveItem.query.filter_by(receive_id=receive_id).delete()
                # BUG-2026-09-10-001：同步清理该委外收货单完成/反提交产生的库存流水
                StockTransaction.query.filter_by(
                    reference_type='subcontract_receive', reference_id=receive.id
                ).delete(synchronize_session=False)
                db.session.delete(receive)
                receive_no = receive.receive_no
                db.session.commit()
                deleted.append(receive_no)
            for receive_no in deleted:
                log_operation('批量删除委外入库单', f'收货单：{receive_no}', 'subcontract_receive', None)
            return jsonify({'status': 'success', 'msg': f'删除成功，共删除 {len(deleted)} 张委外入库单'})
        except DraftStockConflict as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量删除委外入库单失败: {e}')
            return api_error('删除失败，请稍后重试')

    @app.route('/subcontract_receive/export')
    @app.route('/subcontract/receive/export')
    @login_required
    def export_subcontract_receive():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SubcontractReceive, SubcontractReceiveItem,
                         _apply_status_date_filters, _apply_subcontract_receive_search,
                         _get_order_list_filters, _subcontract_receive_status_label,
                         _workbook_response, price_dimension_enabled)
        show_price = price_dimension_enabled()
        rows = []
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        allowed_sorts = {'receive_no', 'date', 'subcontract_order_id', 'supplier_id', 'total_quantity', 'total_scrap', 'status', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = SubcontractReceive.query.options(
            joinedload(SubcontractReceive.subcontract_order),
            joinedload(SubcontractReceive.supplier),
            selectinload(SubcontractReceive.items).joinedload(SubcontractReceiveItem.material).joinedload(Material.unit),
            selectinload(SubcontractReceive.items).joinedload(SubcontractReceiveItem.unit),
        )
        query = _apply_status_date_filters(query, SubcontractReceive, status_filter, date_start, date_end)
        query = _apply_subcontract_receive_search(query, search)
        sort_col = getattr(SubcontractReceive, sort_by, SubcontractReceive.created_at)
        receives = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).all()
        for receive in receives:
            if receive.items:
                for item in receive.items:
                    material = item.material
                    unit = item.unit or (material.unit if material and material.unit else None)
                    rows.append([
                        receive.receive_no,
                        receive.date.strftime('%Y-%m-%d') if receive.date else '',
                        receive.subcontract_order.order_no if receive.subcontract_order else '',
                        receive.supplier.name if receive.supplier else '',
                        material.code if material else '',
                        material.name if material else '',
                        material.spec if material else '',
                        unit.name if unit else '',
                        item.quantity or 0,
                        item.scrap_quantity or 0,
                        (item.price or 0) if show_price else '',
                        (item.amount or 0) if show_price else '',
                        _subcontract_receive_status_label(receive.status),
                        item.remark or receive.remark or '',
                        receive.warehouse or '',
                        receive.location or '',
                    ])
            else:
                rows.append([receive.receive_no, receive.date.strftime('%Y-%m-%d') if receive.date else '', receive.subcontract_order.order_no if receive.subcontract_order else '', receive.supplier.name if receive.supplier else '', '', '', '', '', 0, 0, 0 if show_price else '', 0 if show_price else '', _subcontract_receive_status_label(receive.status), receive.remark or '', receive.warehouse or '', receive.location or ''])
        return _workbook_response(
            'subcontract_receives.xlsx',
            '委外入库',
            ['入库单号', '日期', '委外加工单号', '加工厂商', '物料编码', '物料名称', '规格', '单位', '收货数量', '报废数量', *(['单位加工费', '加工费金额'] if show_price else []), '状态', '备注', '仓库', '库位'],
            rows if show_price else [row[:10] + row[12:] for row in rows],
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract_receive/import', methods=['POST'])
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/subcontract/receive/import', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def import_subcontract_receive():
        from flask_login import current_user
        from app import location_management_enabled
        from app import (SubcontractOrder, SubcontractReceive, SubcontractReceiveItem,
                         _find_or_create_material,
                         _get_excel_cell, _get_excel_number, _import_result,
                         _order_no_from_row, _parse_excel_date, _read_import_sheet,
                         api_error, round_to_2_decimals, validate_excel_extension,
                         validate_excel_size)
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的委外入库文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        aliases = {
            'order_no': ['入库单号', '单据编号'],
            'date': ['日期'],
            'subcontract_no': ['委外加工单号', '委外单号'],
            'supplier': ['加工厂商', '供应商'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['收货数量', '入库数量', '数量'],
            'scrap_quantity': ['报废数量', '报废'],
            'price': ['单位加工费', '加工单价', '单价', '价格'],
            'remark': ['备注'],
            'warehouse': ['仓库', '仓库名称', '仓库编码'],
            'location': ['库位', '库位名称'],
        }
        try:
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            from services.device_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '委外收货单')
            if problem:
                return jsonify(status='error', msg=problem), 400
            required = {'material_code', 'quantity'}
            if not required.issubset(col_map):
                return api_error(f'Excel表头缺少必要列（物料编码、收货数量）。检测到的表头：{", ".join(header_row)}')
            from services.import_headers import import_header_conflict
            headers_by_no = {}
            missing_order_row = None
            orders_by_no = {}
            order_count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = _get_excel_number(row, col_map, 'quantity')
                if not material_code or quantity <= 0:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：物料编码为空或数量不正确')
                    continue
                subcontract_no = _get_excel_cell(row, col_map, 'subcontract_no')
                subcontract_order = SubcontractOrder.query.filter_by(order_no=subcontract_no).first() if subcontract_no else None
                try:
                    warehouse = resolve_subcontract_import_warehouse(
                        _get_excel_cell(row, col_map, 'warehouse'), subcontract_order)
                except ValueError as error:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：{error}')
                receive_no = _order_no_from_row(row, col_map, 'order_no', 'SR')
                conflict = import_header_conflict(headers_by_no, receive_no, row_idx, {
                    '日期': _get_excel_cell(row, col_map, 'date'),
                    '加工厂商': _get_excel_cell(row, col_map, 'supplier'),
                    '委外单号': _get_excel_cell(row, col_map, 'subcontract_no'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                # 先核对同号单据的表头，缺原单的行不能创建供应商或收货明细。
                if not subcontract_order:
                    missing_order_row = missing_order_row or row_idx
                    continue
                receive = orders_by_no.get(receive_no)
                location = _get_excel_cell(row, col_map, 'location') or (receive.location if receive else '')
                if location_management_enabled() and not location:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：库位管理已启用，请填写库位')
                if receive and receive.location != location:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：同一单据不能使用不同库位')
                if receive and receive.warehouse != warehouse.name:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：同一单据不能使用不同仓库')
                if not receive:
                    if SubcontractReceive.query.filter_by(receive_no=receive_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：入库单号 {receive_no} 已存在')
                        continue
                    supplier = subcontract_order.supplier
                    receive = SubcontractReceive(
                        receive_no=receive_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        subcontract_order_id=subcontract_order.id,
                        supplier_id=supplier.id if supplier else None,
                        warehouse=warehouse.name,
                        location=location,
                        remark=_get_excel_cell(row, col_map, 'remark'),
                        status='pending',
                        total_quantity=0,
                        total_scrap=0,
                        operator_id=current_user.id,
                    )
                    db.session.add(receive)
                    db.session.flush()
                    orders_by_no[receive_no] = receive
                    order_count += 1
                material = _find_or_create_material(
                    material_code,
                    _get_excel_cell(row, col_map, 'material_name'),
                    _get_excel_cell(row, col_map, 'spec'),
                    _get_excel_cell(row, col_map, 'unit'),
                    warnings=warnings,
                )
                from services.subcontract_receipts import unlisted_receipt_error
                plan_error = unlisted_receipt_error(subcontract_order, [material.id])
                if plan_error:
                    db.session.rollback()
                    return api_error(plan_error, 400)
                error = _subcontract_material_error(material)
                if error:
                    db.session.rollback()
                    return api_error(error)
                scrap_quantity = _get_excel_number(row, col_map, 'scrap_quantity', 0)
                price = _get_excel_number(row, col_map, 'price', 0)
                amount = round_money_product(quantity, price)
                receive.total_quantity = (receive.total_quantity or 0) + quantity
                receive.total_scrap = (receive.total_scrap or 0) + scrap_quantity
                db.session.add(SubcontractReceiveItem(
                    receive_id=receive.id,
                    material_id=material.id,
                    quantity=quantity,
                    scrap_quantity=scrap_quantity,
                    unit_id=material.unit_id,
                    price=price,
                    amount=amount,
                    remark=_get_excel_cell(row, col_map, 'remark'),
                ))
                item_count += 1
            if missing_order_row:
                db.session.rollback()
                return api_error(f'第{missing_order_row}行：请填写已有委外单号。额外产品请用其他入库', 400)
            db.session.commit()
            return _import_result('委外入库单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'委外入库导入失败: {e}')
            return api_error(f'委外入库导入失败，请稍后重试或联系管理员')
