#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 批量导入（batch_import）域路由。
#
# 批量拆分模式：为避免 endpoint 前缀化导致大量 url_for 引用改动，
# 采用「register_batch_import_routes(app)」直接在 app 上注册路由，endpoint 名保持不变
# （如 batch_import_page、import_out_order、import_in_order），与 app.py 内原有
# url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / db / utils），不导入 app，避免循环导入。
# - 模型和服务使用各自的实现，应用自定义行为由路由注册时传入。
# - 日志统一使用 current_app.logger 替代 app.logger。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from datetime import datetime
import math
import zipfile

from flask import flash, jsonify, redirect, render_template, request, url_for
from flask_login import login_required

from db import db
from services.import_rows import DocumentImportRow
from utils import require_role, validate_excel_extension, validate_excel_size, round_to_2_decimals
from utils import round_money_product

from flask import current_app
from flask_login import current_user

from core.audit import log_operation
from core.responses import api_error
from core.settings import import_max_rows, location_management_enabled, resolve_document_batch_no
from models import (
    Customer, Department, InOrder, InOrderItem, Material, OpeningStock, OpeningStockDoc, OutOrder,
    OutOrderItem, Supplier, Unit, Warehouse,
)
from services.document_line_values import is_future_date, resolve_item_contract
from services.import_rows import reuse_material_by_name_spec
from services.opening_lines import _apply_opening_stock_balance
from services.opening_stock_legacy import _parse_opening_stock_date
from services.operation_history import log_audit
from services.order_numbering import generate_order_no
from services.stock_primitives import assert_warehouse_active, get_default_warehouse
from services.warehouse_validation import validate_inventory_warehouse
from utils import (
    normalize_stock_quantity, parse_float_value, recalculate_order_total, sanitize_text_input,
    STOCK_COMPARE_EPSILON,
)


IN_ORDER_IMPORT_TYPES = ('采购入库', '产品入库', '其他入库')
OUT_ORDER_IMPORT_TYPES = ('领料单', '其他出库')


def _import_type_conflict(ws, col_map, expected):
    if not expected or 'business_type' not in col_map:
        return None
    order_column = col_map['order_no']
    type_column = col_map['business_type']
    for line, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        order_no = str(row[order_column] or '').strip()
        actual = str(row[type_column] or '').strip()
        if order_no and actual and actual != expected:
            return f'第 {line} 行：业务类型为“{actual}”，当前入口只支持“{expected}”，请从对应列表导入'
    return None


def _parse_nonneg_import_number(col_map, row, key, label):
    if key not in col_map:
        return 0.0, None
    idx = col_map[key]
    if idx >= len(row) or row[idx] is None or str(row[idx]).strip() == '':
        return 0.0, None
    try:
        raw_val = float(row[idx])
    except (ValueError, TypeError):
        return None, f'{label}格式不正确'
    if not math.isfinite(raw_val) or raw_val < 0:
        return None, f'{label}不能小于 0'
    return round_to_2_decimals(raw_val), None


def _opening_stock_existing_summary(OpeningStock, OpeningStockDoc, material_id, warehouse_id):
    """该 (物料, 仓库) 当前已有期初合计与涉及单据数（P1-B 预检用，只读）。

    口径与 INVENTORY_TRUTH.md §2.1.2 一致：跨**全部单据**累加 quantity，
    不取单行。预检要如实告诉用户"这行会并入已有账（当前合计 X，涉及 N 张单）"，
    而不是等正式导入后才让人发现期初被叠加了。

    注意：跨单据累加是刻意的——同物料同仓可以有多张单，此处只做只读汇总，
    不修改任何数据。
    """
    rows = db.session.query(
        OpeningStockDoc.doc_no,
        OpeningStock.quantity,
    ).join(
        OpeningStock, OpeningStock.doc_id == OpeningStockDoc.id
    ).filter(
        OpeningStock.material_id == material_id,
        OpeningStock.warehouse_id == warehouse_id,
    ).all()
    total = sum(float(qty or 0) for _, qty in rows)
    doc_nos = {doc_no for doc_no, _ in rows}
    # 兼容历史直连台账行（doc_id 为 NULL，不参与上面的 JOIN）
    orphan_total = db.session.query(
        db.func.coalesce(db.func.sum(OpeningStock.quantity), 0)
    ).filter(
        OpeningStock.material_id == material_id,
        OpeningStock.warehouse_id == warehouse_id,
        OpeningStock.doc_id.is_(None),
    ).scalar()
    total += float(orphan_total or 0)
    return total, len(doc_nos)


# no-test:reason=路由注册辅助函数，能力由 batch_import 各路由测试覆盖
def register_batch_import_routes(app):
    @app.route('/import/out_order', methods=['POST'])
    @require_role('warehouse', 'purchase')
    @login_required
    def import_out_order():
        from pydantic import ValidationError
        from services.route_inputs import read_upload_input
        business_type = (request.args.get('business_type') or '').strip() or '领料单'
        if business_type not in OUT_ORDER_IMPORT_TYPES:
            return api_error(f'{business_type}不支持从 Excel 批量导入整单，请使用原业务入口')
        if business_type == '其他出库' and current_user.role not in ('admin', 'warehouse'):
            return api_error('当前账号无权导入其他出库单', 403)
        label = '其他出库单' if business_type == '其他出库' else '领料单'
        try:
            upload = read_upload_input()
        except (ValidationError, ValueError):
            return api_error('请一次上传一个 Excel 文件', 400)
        file = upload.file
        if not file:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(f'请选择要导入的{label}文件')
            flash(f'请选择要导入的{label}文件', 'danger')
            return redirect(url_for('batch_import_page'))
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(_ext_msg)
            flash(_ext_msg, 'danger')
            return redirect(url_for('batch_import_page'))
        # m-03：限制 Excel 上传 ≤ 5MB
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(_size_msg)
            flash(_size_msg, 'danger')
            return redirect(url_for('batch_import_page'))
        try:
            from openpyxl import load_workbook
            from openpyxl.utils.exceptions import InvalidFileException
            try:
                wb = load_workbook(file, read_only=True, data_only=True)
            except (zipfile.BadZipFile, InvalidFileException):
                err_msg = '文件格式不受支持（不支持旧版 .xls），请在 Excel 中另存为 .xlsx 后重新导入'
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(err_msg)
                flash(err_msg, 'danger')
                return redirect(url_for('batch_import_page'))
            ws = wb.active
            if (ws.max_row or 1) - 1 > import_max_rows():
                wb.close()
                err_msg = f'导入行数超过系统上限（最多 {import_max_rows()} 行），请拆分后重新导入'
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(err_msg)
                flash(err_msg, 'danger')
                return redirect(url_for('batch_import_page'))
            header_row = [str(cell).strip() if cell else '' for cell in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
            col_map = {}
            for idx, h in enumerate(header_row):
                if not h:
                    continue
                if '单据编号' in h or '领料单号' in h or '出库单号' in h or '订单编号' in h:
                    col_map['order_no'] = idx
                elif h == '日期' or '日期' in h:
                    col_map['date'] = idx
                elif '业务类型' in h or '出库类型' in h:
                    col_map['business_type'] = idx
                elif h == '用途' or '用途' in h:
                    col_map['purpose'] = idx
                elif '部门' in h:
                    col_map['department'] = idx
                elif h == '领料人' or '领料人' in h:
                    col_map['picker'] = idx
                elif h in ('领用单位', '客户', '往来单位'):
                    col_map['customer'] = idx
                elif h == '仓库' or '仓库' in h:
                    col_map['warehouse'] = idx
                elif h == '库位' or '库位' in h:
                    col_map['location'] = idx
                elif '合同编号' in h or '合同单号' in h:
                    col_map['contract_no'] = idx
                elif '工程名称' in h:
                    col_map['project_name'] = idx
                elif ('物料编码' in h or '编码' in h) and ('物料编码' in h or ('仓库' not in h and '供应商' not in h and '客户' not in h and '合同' not in h and 'material_code' not in col_map)):
                    col_map['material_code'] = idx
                elif ('物料名称' in h or '名称' in h) and ('物料名称' in h or ('仓库' not in h and '供应商' not in h and '客户' not in h and '工程' not in h and '部门' not in h and 'material_name' not in col_map)):
                    col_map['material_name'] = idx
                elif h == '规格' or '规格' in h:
                    col_map['spec'] = idx
                elif h == '单位' or '单位' in h:
                    col_map['unit'] = idx
                elif '数量' in h:
                    col_map['quantity'] = idx
                elif '单价' in h or '价格' in h:
                    col_map['price'] = idx
                elif '金额' in h or '总额' in h:
                    col_map['amount'] = idx
                elif '客供' in h:
                    col_map['customer_supplied'] = idx
                elif '备注' in h:
                    col_map['remark'] = idx
            if 'order_no' not in col_map:
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(f'Excel表头缺少"单据编号"列。检测到的表头：{", ".join(header_row)}')
                flash(f'Excel表头缺少"单据编号"列', 'danger')
                return redirect(url_for('batch_import_page'))
            type_conflict = _import_type_conflict(ws, col_map, business_type)
            if type_conflict:
                return api_error(type_conflict)
            from services.device_import_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '导入')
            if problem:
                return jsonify(status='error', msg=problem), 400
            from services.entry_precision import review_import_decimals
            review = review_import_decimals(ws, col_map)
            if review is not None:
                return review
            count = 0
            skip = 0
            skip_details = []
            warnings = []
            from services.import_headers import import_header_conflict
            headers_by_no = {}
            current_order = None
            current_items = []
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                values = DocumentImportRow(row, col_map)
                get_val, get_num = values.get_val, values.get_num
                order_no = get_val('order_no')
                if not order_no:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：单据编号为空')
                    continue
                row_error = ('物料编码不能为空' if not get_val('material_code') else
                             '数量必须大于 0' if get_num('quantity') <= 0 else None)
                if row_error:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：{row_error}')
                    continue
                if current_order and order_no != current_order.order_no:
                    if current_items:
                        for item in current_items:
                            db.session.add(item)
                        db.session.flush()
                        recalculate_order_total(current_order)
                        count += 1
                    else:
                        db.session.delete(current_order)
                    current_order = None
                    current_items = []
                if not current_order:
                    warehouse_raw = get_val('warehouse')
                    default_wh = get_default_warehouse() if not warehouse_raw else None
                    warehouse, warehouse_error = validate_inventory_warehouse(
                        warehouse_raw or (default_wh.name if default_wh else ''))
                    if warehouse_error:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：{warehouse_error}')
                        continue
                    location = get_val('location')
                    if location_management_enabled() and not location:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：库位管理已开启，请填写库位')
                        continue
                    dept_name = get_val('department') if business_type == '领料单' else ''
                    department = None
                    if dept_name:
                        department = Department.query.filter(
                            Department.status.in_(('active', '启用')),
                            db.or_(Department.name == dept_name, Department.code == dept_name),
                        ).first()
                        if not department:
                            skip += 1
                            skip_details.append(f'第{row_idx}行：领料部门 {dept_name} 不存在或已停用')
                            continue
                    date_str = get_val('date')
                    raw_date = row[col_map['date']] if 'date' in col_map and col_map['date'] < len(row) else None
                    date_val = None
                    if date_str:
                        try:
                            date_val = datetime.strptime(date_str, '%Y-%m-%d').date()
                        except ValueError:
                            try:
                                date_val = datetime.strptime(date_str, '%Y/%m/%d').date()
                            except ValueError:
                                try:
                                    date_val = datetime.strptime(date_str, '%Y-%m-%d %H:%M:%S').date()
                                except ValueError:
                                    pass
                    if date_val is None and raw_date is not None:
                        if hasattr(raw_date, 'date'):
                            date_val = raw_date.date()
                        elif hasattr(raw_date, 'year'):
                            date_val = raw_date
                    if date_val is None:
                        if date_str or raw_date is not None:
                            skip += 1
                            skip_details.append(f'第{row_idx}行：出库日期格式不正确')
                            continue
                        date_val = datetime.now().date()
                    if is_future_date(date_val):
                        skip += 1
                        skip_details.append(f'第{row_idx}行：出库日期不能晚于今天')
                        continue
                    purpose = get_val('purpose')
                    if business_type == '领料单' and purpose == '生产出库':
                        purpose = '领料单'
                    current_order = OutOrder(
                        order_no=order_no,
                        date=date_val,
                        purpose=purpose,
                        business_type=business_type,
                        warehouse=warehouse.name,
                        location=location,
                        department_id=department.id if department else None,
                        customer=sanitize_text_input(get_val('customer'), max_len=100) if business_type == '其他出库' else None,
                        picker=get_val('picker') or None,
                        contract_no=get_val('contract_no') or None,
                        project_name=get_val('project_name') or None,
                        remark=get_val('remark'),
                        operator_id=current_user.id
                    )
                    if OutOrder.query.filter_by(order_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：单据编号{order_no}已存在')
                        current_order = None
                        continue
                    db.session.add(current_order)
                    db.session.flush()
                elif get_val('warehouse'):
                    row_warehouse, row_error = validate_inventory_warehouse(get_val('warehouse'))
                    if row_error or row_warehouse.name != current_order.warehouse:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：同一单据不能包含不同仓库')
                        continue
                conflict = import_header_conflict(headers_by_no, order_no, row_idx, {
                    '日期': get_val('date'),
                    '客户': get_val('customer'),
                    '部门': get_val('department'),
                    '领料人': get_val('picker'),
                    '用途': get_val('purpose'),
                    '库位': get_val('location'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                material_code = get_val('material_code')
                if material_code:
                    material_name = sanitize_text_input(get_val('material_name'), max_len=100)
                    material_spec = sanitize_text_input(get_val('spec'), max_len=200)
                    unit_name = sanitize_text_input(get_val('unit'), max_len=20)
                    if len(material_code) > 50:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：物料编码长度不能超过 50 个字符')
                        continue
                    if len(get_val('unit')) > 20:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：单位名称长度不能超过 20 个字符')
                        continue
                    qty = get_num('quantity')
                    prc, prc_err = _parse_nonneg_import_number(col_map, row, 'price', '单价')
                    amt, amt_err = _parse_nonneg_import_number(col_map, row, 'amount', '金额')
                    # BUG-2026-08-30-007：负数数量/单价直接拒绝（与 Web 端校验对齐），
                    # 此前 -5 可原样写入导致库存被反扣/金额倒挂
                    if qty <= 0:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：数量必须大于 0')
                        continue
                    if prc_err:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：{prc_err}')
                        continue
                    if amt_err:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：{amt_err}')
                        continue
                    material = Material.query.filter_by(code=material_code).first()
                    if material and getattr(material, 'status', None) == 'inactive':
                        skip += 1
                        skip_details.append(f'第{row_idx}行：物料 {material_code} 已停用，不能导入出库明细')
                        continue
                    if not material:
                        # 2026-09-25（判重收敛）：编码查不到时按名称+规格复用已有
                        # 物料，避免「同一个物料在 Excel 里换个编码就被再建一条」，
                        # 详见 reuse_material_by_name_spec 注释。
                        material = reuse_material_by_name_spec(
                            material_code, material_name, material_spec,
                            warnings=warnings)
                        if material and getattr(material, 'status', None) == 'inactive':
                            skip += 1
                            skip_details.append(f'第{row_idx}行：物料 {material.code} 已停用，不能导入出库明细')
                            continue
                    if not material:
                        material = Material(
                            code=material_code,
                            name=material_name or material_code,
                            spec=material_spec
                        )
                        db.session.add(material)
                        db.session.flush()
                        warnings.append(f'自动创建物料：{material_code}')
                    unit = Unit.query.filter_by(name=unit_name).first() if unit_name else None
                    if not unit and unit_name:
                        unit = Unit.query.filter_by(code=unit_name).first()
                    if not unit and unit_name:
                        unit = Unit(code=unit_name, name=unit_name)
                        db.session.add(unit)
                        db.session.flush()
                        warnings.append(f'自动创建单位：{unit_name}')
                    if material and unit and not material.unit_id:
                        material.unit_id = unit.id
                    # 空白或原填零沿用回算。明确的正金额舍入到零时仍为零。
                    raw_amount = get_val('amount')
                    if amt == 0:
                        if not raw_amount or float(raw_amount) == 0:
                            amt = round_money_product(qty, prc)
                    _c_id, _c_no, _p_name = resolve_item_contract(
                        current_order,
                        user_contract_no=get_val('contract_no'),
                        user_project_name=get_val('project_name'),
                    )
                    item = OutOrderItem(
                        out_order_id=current_order.id,
                        material_id=material.id if material else None,
                        quantity=qty,
                        price=prc,
                        amount=amt,
                        contract_id=_c_id,
                        contract_no=_c_no,
                        project_name=_p_name,
                        remark=(get_val('remark') or '').strip() or None
                    )
                    current_items.append(item)
            if current_order and current_items:
                for item in current_items:
                    db.session.add(item)
                db.session.flush()
                recalculate_order_total(current_order)
                count += 1
            elif current_order:
                db.session.delete(current_order)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(f'导入失败，请稍后重试或联系管理员')
                flash(f'导入失败，请稍后重试或联系管理员', 'danger')
                return redirect(url_for('batch_import_page'))
            if count > 0:
                log_operation(f'批量导入{label}', f'导入{label} {count} 张（跳过 {skip} 行）', 'out_order', None)
                log_audit('batch_import_out_order', 'out_order', 0, new_data={'imported_orders': count, 'skipped_rows': skip})
            if count > 0:
                msg = f'{label}导入成功，共导入 {count} 张单据'
            else:
                msg = '未导入任何其他出库单' if business_type == '其他出库' else '未导入任何领料单'
            if skip:
                msg += f'，跳过 {skip} 条'
            if skip_details:
                warnings.append(f'跳过详情：{"; ".join(skip_details[:20])}')
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                resp = {'status': 'success', 'msg': msg, 'count': count}
                if warnings:
                    resp['warnings'] = '；'.join(warnings)
                return jsonify(resp)
            flash(msg, 'success' if count > 0 else 'warning')
            for w in warnings:
                flash(w, 'warning')
        except Exception as e:
            db.session.rollback()
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(f'{label}导入失败，请稍后重试或联系管理员')
            flash(f'{label}导入失败，请稍后重试或联系管理员', 'danger')
        return redirect(url_for('batch_import_page'))

    @app.route('/import/in_order', methods=['POST'])
    @require_role('warehouse', 'purchase')
    @login_required
    def import_in_order():
        from pydantic import ValidationError
        from services.route_inputs import read_upload_input
        expected_type = (request.args.get('business_type') or '').strip()
        if expected_type and expected_type not in IN_ORDER_IMPORT_TYPES:
            return api_error(f'{expected_type}不支持从 Excel 批量导入整单，请使用原业务入口')
        label = f'{expected_type}单' if expected_type else '入库单'
        default_type = expected_type or '采购入库'
        try:
            upload = read_upload_input()
        except (ValidationError, ValueError):
            return api_error('请一次上传一个 Excel 文件', 400)
        file = upload.file
        if not file:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error('请选择要导入的入库单文件')
            flash('请选择要导入的入库单文件', 'danger')
            return redirect(url_for('batch_import_page'))
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(_ext_msg)
            flash(_ext_msg, 'danger')
            return redirect(url_for('batch_import_page'))
        # m-03：限制 Excel 上传 ≤ 5MB
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(_size_msg)
            flash(_size_msg, 'danger')
            return redirect(url_for('batch_import_page'))
        try:
            from openpyxl import load_workbook
            from openpyxl.utils.exceptions import InvalidFileException
            try:
                wb = load_workbook(file, read_only=True, data_only=True)
            except (zipfile.BadZipFile, InvalidFileException):
                err_msg = '文件格式不受支持（不支持旧版 .xls），请在 Excel 中另存为 .xlsx 后重新导入'
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(err_msg)
                flash(err_msg, 'danger')
                return redirect(url_for('batch_import_page'))
            ws = wb.active
            if (ws.max_row or 1) - 1 > import_max_rows():
                wb.close()
                err_msg = f'导入行数超过系统上限（最多 {import_max_rows()} 行），请拆分后重新导入'
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(err_msg)
                flash(err_msg, 'danger')
                return redirect(url_for('batch_import_page'))
            header_row = [str(cell).strip() if cell else '' for cell in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
            col_map = {}
            for idx, h in enumerate(header_row):
                if not h:
                    continue
                if '单据编号' in h or '入库单号' in h or '订单编号' in h:
                    col_map['order_no'] = idx
                elif h == '日期' or '日期' in h:
                    col_map['date'] = idx
                elif '业务类型' in h or '入库类型' in h or '入库来源' in h:
                    col_map['business_type'] = idx
                elif h == '用途' or '用途' in h:
                    col_map['purpose'] = idx
                elif h == '仓库' or '仓库' in h:
                    col_map['warehouse'] = idx
                elif h == '库位' or '库位' in h:
                    col_map['location'] = idx
                elif '供应商' in h and '客户' in h:
                    col_map['party'] = idx
                elif '供应商' in h:
                    col_map['supplier'] = idx
                elif h == '客户' or '客户' in h or '客供方' in h:
                    col_map['customer'] = idx
                elif '工程名称' in h:
                    col_map['project_name'] = idx
                elif ('物料编码' in h or '编码' in h) and ('物料编码' in h or ('仓库' not in h and '供应商' not in h and '客户' not in h and '合同' not in h and 'material_code' not in col_map)):
                    col_map['material_code'] = idx
                elif ('物料名称' in h or '名称' in h) and ('物料名称' in h or ('仓库' not in h and '供应商' not in h and '客户' not in h and '工程' not in h and '部门' not in h and 'material_name' not in col_map)):
                    col_map['material_name'] = idx
                elif h == '规格' or '规格' in h:
                    col_map['spec'] = idx
                elif h == '单位' or '单位' in h:
                    col_map['unit'] = idx
                elif '数量' in h:
                    col_map['quantity'] = idx
                elif '单价' in h or '价格' in h:
                    col_map['price'] = idx
                elif '金额' in h or '总额' in h:
                    col_map['amount'] = idx
                elif '客供' in h:
                    col_map['customer_supplied'] = idx
                elif '合同编号' in h or '合同单号' in h:
                    col_map['contract_no'] = idx
                # P0 批次/有效期捕获：入库 Excel 支持行级批次号与有效期列。
                # 该分支必须位于「备注」之前：否则「批次备注」这类表头会被
                # '备注' in h 先吃掉，批次数据静默丢失。
                elif '批次' in h:
                    col_map['batch_no'] = idx
                elif '有效期' in h or '失效日期' in h or '到期' in h:
                    col_map['expiry_date'] = idx
                elif '备注' in h:
                    col_map['remark'] = idx
            if 'order_no' not in col_map:
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(f'Excel表头缺少"单据编号"列。检测到的表头：{", ".join(header_row)}')
                flash(f'Excel表头缺少"单据编号"列', 'danger')
                return redirect(url_for('batch_import_page'))
            type_conflict = _import_type_conflict(ws, col_map, expected_type)
            if type_conflict:
                return api_error(type_conflict)
            from services.device_import_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '导入')
            if problem:
                return jsonify(status='error', msg=problem), 400
            from services.entry_precision import review_import_decimals
            review = review_import_decimals(ws, col_map)
            if review is not None:
                return review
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
            strict_unknown = (
                request.form.get('strict_unknown_material_check')
                or request.args.get('strict_unknown_material_check') or ''
            ).strip().lower() in ('1', 'true', 'yes', 'on')
            data_rows = list(ws.iter_rows(min_row=2, values_only=True))
            precheck_rows = []
            existing_order_nos = set()
            row_order_nos = {
                str(r[col_map['order_no']]).strip()
                for r in data_rows
                if col_map['order_no'] < len(r) and r[col_map['order_no']] is not None and str(r[col_map['order_no']]).strip()
            }
            if row_order_nos:
                existing_order_nos = {
                    o[0] for o in db.session.query(InOrder.order_no).filter(InOrder.order_no.in_(list(row_order_nos))).all()
                }
            for row_idx, row in enumerate(data_rows, start=2):
                def _pv(key):
                    if key not in col_map:
                        return ''
                    idx = col_map[key]
                    if idx >= len(row) or row[idx] is None:
                        return ''
                    return str(row[idx]).strip()
                p_order_no = _pv('order_no')
                p_code = _pv('material_code')
                if not p_order_no or p_order_no in existing_order_nos or not p_code or len(p_code) > 50:
                    continue
                p_qty_idx = col_map.get('quantity')
                try:
                    p_qty = round_to_2_decimals(row[p_qty_idx]) if (p_qty_idx is not None and p_qty_idx < len(row) and row[p_qty_idx] is not None) else 0
                except (ValueError, TypeError):
                    p_qty = 0
                if p_qty <= 0:
                    continue
                _, p_prc_err = _parse_nonneg_import_number(col_map, row, 'price', '单价')
                _, p_amt_err = _parse_nonneg_import_number(col_map, row, 'amount', '金额')
                if p_prc_err or p_amt_err:
                    continue
                precheck_rows.append({
                    'row_no': row_idx,
                    'order_no': p_order_no,
                    'material_code': p_code,
                    'material_name': sanitize_text_input(_pv('material_name'), max_len=100),
                    'spec': sanitize_text_input(_pv('spec'), max_len=200),
                    'unit': sanitize_text_input(_pv('unit'), max_len=20),
                })
            unknown_summary = inspect_import_unknown_materials(precheck_rows)
            if preview_only:
                payload, status_code = build_unknown_materials_confirm_response(
                    unknown_summary, label, preview_only=True, total_rows=len(precheck_rows)
                )
                return jsonify(payload), status_code
            need_block = (
                (strict_unknown and unknown_summary['unknown_count'] > 0)
                or (not strict_unknown and unknown_summary['incomplete_count'] > 0)
            )
            if need_block and not confirm_create:
                payload, status_code = build_unknown_materials_confirm_response(
                    unknown_summary, label, preview_only=False, total_rows=len(precheck_rows)
                )
                return jsonify(payload), status_code
            count = 0
            skip = 0
            skip_details = []
            warnings = []
            from services.import_headers import import_header_conflict
            headers_by_no = {}
            current_order = None
            current_items = []
            for row_idx, row in enumerate(data_rows, start=2):
                values = DocumentImportRow(row, col_map)
                get_val, get_num = values.get_val, values.get_num
                order_no = get_val('order_no')
                if not order_no:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：单据编号为空')
                    continue
                from routes.in_order import _parse_item_expiry_date
                expiry_raw = row[col_map['expiry_date']] if 'expiry_date' in col_map and col_map['expiry_date'] < len(row) else None
                _, expiry_error = _parse_item_expiry_date(expiry_raw)
                normalized_batch_no, batch_error = resolve_document_batch_no(get_val('batch_no'))
                row_kind = current_order.business_type if current_order and current_order.order_no == order_no else (get_val('business_type') or default_type)
                row_customer_supplied = get_val('customer_supplied').lower() in ('是', 'yes', 'y', 'true', '1')
                row_prc, row_prc_err = _parse_nonneg_import_number(col_map, row, 'price', '单价')
                row_amt, row_amt_err = _parse_nonneg_import_number(col_map, row, 'amount', '金额')
                row_error = ('物料编码不能为空' if not get_val('material_code') else
                             '物料编码长度不能超过 50 个字符' if len(get_val('material_code')) > 50 else
                             '单位名称长度不能超过 20 个字符' if len(get_val('unit')) > 20 else
                             '数量必须大于 0' if get_num('quantity') <= 0 else
                             row_prc_err if row_prc_err else
                             row_amt_err if row_amt_err else
                             '批次号超过50个字符' if len(get_val('batch_no')) > 50 else
                             batch_error if batch_error else
                             '客供料只能用于其他入库' if row_customer_supplied and row_kind != '其他入库' else expiry_error)
                if row_error:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：{row_error}')
                    continue
                if current_order and order_no != current_order.order_no:
                    if current_items:
                        for item in current_items:
                            db.session.add(item)
                        db.session.flush()
                        recalculate_order_total(current_order)
                        count += 1
                    else:
                        # PC-P1-11：所有明细行均被跳过时清理空单据头，不留 0 行孤儿入库单
                        db.session.delete(current_order)
                    current_order = None
                    current_items = []
                if not current_order:
                    business_type = get_val('business_type') or default_type
                    if business_type not in IN_ORDER_IMPORT_TYPES:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：业务类型无效')
                        continue
                    warehouse = get_val('warehouse') or (get_default_warehouse().name if get_default_warehouse() else '')
                    if not warehouse:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：仓库为空且未配置默认仓库')
                        continue
                    wh_obj, wh_err = validate_inventory_warehouse(warehouse)
                    if wh_err or not wh_obj:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：{wh_err or "仓库无效或已停用"}')
                        continue
                    warehouse = wh_obj.name
                    location = get_val('location')
                    if location_management_enabled() and not location:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：库位为空')
                        continue
                    supplier_raw = get_val('supplier') or (get_val('party') if business_type == '采购入库' else '')
                    customer_raw = get_val('customer') or (get_val('party') if business_type == '其他入库' else '')
                    if len(supplier_raw) > 50:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：供应商名称长度不能超过 50 个字符')
                        continue
                    if len(customer_raw) > 50:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：客户名称长度不能超过 50 个字符')
                        continue
                    supplier_name = sanitize_text_input(supplier_raw, max_len=50)
                    customer_name = sanitize_text_input(customer_raw, max_len=50)
                    # PC-P1-11：先校验必填往来方，再自动创建供应商/客户档案，避免跳过行污染主数据
                    if business_type == '采购入库' and not supplier_name:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：采购入库缺少供应商')
                        continue
                    # 2026-11-21 现场确认：其他入库单仅含客供料时必须选择客户，全自有料允许留空
                    if business_type == '其他入库' and row_customer_supplied and not customer_name:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：含客供料的其他入库单必须选择客户')
                        continue
                    if InOrder.query.filter_by(order_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：单据编号{order_no}已存在')
                        continue
                    date_str = get_val('date')
                    date_val = None
                    if date_str:
                        try:
                            date_val = datetime.strptime(date_str, '%Y-%m-%d').date()
                        except ValueError:
                            try:
                                date_val = datetime.strptime(date_str, '%Y/%m/%d').date()
                            except ValueError:
                                try:
                                    date_val = datetime.strptime(date_str, '%Y-%m-%d %H:%M:%S').date()
                                except ValueError:
                                    pass
                    if date_val is None and 'date' in col_map:
                        raw_date = row[col_map['date']] if col_map['date'] < len(row) else None
                        if raw_date is not None:
                            if hasattr(raw_date, 'date'):
                                date_val = raw_date.date()
                            elif hasattr(raw_date, 'year'):
                                date_val = raw_date
                    if date_val is not None and is_future_date(date_val):
                        skip += 1
                        skip_details.append(f'第{row_idx}行：入库日期不能晚于今天')
                        continue
                    supplier = Supplier.query.filter_by(name=supplier_name).first() if supplier_name else None
                    if not supplier and supplier_name:
                        supplier = Supplier.query.filter_by(code=supplier_name).first()
                    if not supplier and supplier_name:
                        supplier = Supplier(code=supplier_name, name=supplier_name)
                        db.session.add(supplier)
                        db.session.flush()
                        warnings.append(f'自动创建供应商：{supplier_name}')
                    customer = Customer.query.filter_by(name=customer_name).first() if customer_name else None
                    if not customer and customer_name:
                        customer = Customer.query.filter_by(code=customer_name).first()
                    if not customer and customer_name:
                        customer = Customer(code=customer_name, name=customer_name)
                        db.session.add(customer)
                        db.session.flush()
                        warnings.append(f'自动创建客户：{customer_name}')
                    current_order = InOrder(
                        order_no=order_no,
                        date=date_val,
                        business_type=business_type,
                        purpose=get_val('purpose'),
                        warehouse=warehouse,
                        location=location,
                        supplier_id=supplier.id if supplier else None,
                        customer_id=customer.id if customer else None,
                        contract_no=get_val('contract_no') or None,
                        project_name=get_val('project_name') or None,
                        remark=get_val('remark'),
                        operator_id=current_user.id
                    )
                    if InOrder.query.filter_by(order_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：单据编号{order_no}已存在')
                        current_order = None
                        continue
                    db.session.add(current_order)
                    db.session.flush()
                elif get_val('warehouse') and get_val('warehouse') != current_order.warehouse:
                    row_wh, row_error = validate_inventory_warehouse(get_val('warehouse'))
                    if row_error or not row_wh or row_wh.name != current_order.warehouse:
                        db.session.rollback()
                        return api_error(f'第{row_idx}行：单号 {order_no} 的仓库与首行不一致，请核对或分单导入')
                conflict = import_header_conflict(headers_by_no, order_no, row_idx, {
                    '日期': get_val('date'),
                    '业务类型': get_val('business_type') or row_kind,
                    '供应商': get_val('supplier') or (get_val('party') if row_kind == '采购入库' else ''),
                    '客户': get_val('customer') or (get_val('party') if row_kind == '其他入库' else ''),
                    '用途': get_val('purpose'),
                    '库位': get_val('location'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                material_code = get_val('material_code')
                if material_code:
                    customer_supplied = row_customer_supplied
                    if customer_supplied and current_order.business_type != '其他入库':
                        skip += 1
                        skip_details.append(f'第{row_idx}行：客供料只能用于其他入库')
                        continue
                    if customer_supplied and not current_order.customer_id:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：含客供料的其他入库单必须选择客户')
                        continue
                    material_name = sanitize_text_input(get_val('material_name'), max_len=100)
                    material_spec = sanitize_text_input(get_val('spec'), max_len=200)
                    unit_name = sanitize_text_input(get_val('unit'), max_len=20)
                    material = Material.query.filter_by(code=material_code).first()
                    if material and getattr(material, 'status', None) == 'inactive':
                        skip += 1
                        skip_details.append(f'第{row_idx}行：物料 {material_code} 已停用，不能导入入库明细')
                        continue
                    if not material:
                        # 2026-09-25（判重收敛）：编码查不到时按名称+规格复用已有
                        # 物料，避免「同一个物料在 Excel 里换个编码就被再建一条」，
                        # 详见 reuse_material_by_name_spec 注释。
                        material = reuse_material_by_name_spec(
                            material_code, material_name, material_spec,
                            warnings=warnings)
                        if material and getattr(material, 'status', None) == 'inactive':
                            skip += 1
                            skip_details.append(f'第{row_idx}行：物料 {material.code} 已停用，不能导入入库明细')
                            continue
                    if not material:
                        material = Material(
                            code=material_code,
                            name=material_name or material_code,
                            spec=material_spec
                        )
                        db.session.add(material)
                        db.session.flush()
                        warnings.append(f'自动创建物料：{material_code}')
                    unit = Unit.query.filter_by(name=unit_name).first() if unit_name else None
                    if not unit and unit_name:
                        unit = Unit.query.filter_by(code=unit_name).first()
                    if not unit and unit_name:
                        unit = Unit(code=unit_name, name=unit_name)
                        db.session.add(unit)
                        db.session.flush()
                        warnings.append(f'自动创建单位：{unit_name}')
                    if material and unit and not material.unit_id:
                        material.unit_id = unit.id
                    qty = get_num('quantity')
                    prc = row_prc
                    amt = row_amt
                    # BUG-2026-08-30-007：负数数量/单价直接拒绝（与 Web 端校验对齐）
                    if qty <= 0:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：数量必须大于 0')
                        continue
                    # 空白或原填零沿用回算。明确的正金额舍入到零时仍为零。
                    raw_amount = get_val('amount')
                    if amt == 0:
                        if not raw_amount or float(raw_amount) == 0:
                            amt = round_money_product(qty, prc)
                    # 逐行保留合同。另一合同未填工程时不能继承首行工程。
                    line_contract = get_val('contract_no')
                    _c_id, _c_no, _p_name = resolve_item_contract(
                        current_order if not line_contract or line_contract == current_order.contract_no else None,
                        user_contract_no=line_contract,
                        user_project_name=get_val('project_name'),
                    )
                    # P0 批次/有效期捕获：与 Web 录入共用同一解析器，保证
                    # 「Excel 导入」与「页面粘贴」两种口径完全一致。
                    # 延迟导入：routes.in_order 模块级只依赖 flask/db/utils，不触发循环导入。
                    from routes.in_order import _parse_item_expiry_date
                    # P0 批次/有效期捕获：Excel 单元格取原始值（openpyxl 可能给
                    # datetime/date 对象），文本写法再走统一解析器。
                    batch_no = normalized_batch_no
                    if batch_no and len(batch_no) > 50:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：批次号超过50个字符')
                        continue
                    expiry_raw = None
                    if 'expiry_date' in col_map and col_map['expiry_date'] < len(row):
                        expiry_raw = row[col_map['expiry_date']]
                    expiry_date, expiry_err = _parse_item_expiry_date(expiry_raw)
                    if expiry_err:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：{expiry_err}')
                        continue
                    item = InOrderItem(
                        in_order_id=current_order.id,
                        material_id=material.id if material else None,
                        quantity=qty,
                        price=prc,
                        amount=amt,
                        is_customer_supplied=customer_supplied,
                        batch_no=batch_no,
                        expiry_date=expiry_date,
                        contract_id=_c_id,
                        contract_no=_c_no,
                        project_name=_p_name,
                    )
                    current_items.append(item)
            if current_order and current_items:
                for item in current_items:
                    db.session.add(item)
                db.session.flush()
                recalculate_order_total(current_order)
                count += 1
            elif current_order:
                db.session.delete(current_order)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(f'导入失败，请稍后重试或联系管理员')
                flash(f'导入失败，请稍后重试或联系管理员', 'danger')
                return redirect(url_for('batch_import_page'))
            if count > 0:
                log_operation('批量导入入库单', f'导入入库单 {count} 张（跳过 {skip} 行）', 'in_order', None)
                log_audit('batch_import_in_order', 'in_order', 0, new_data={'imported_orders': count, 'skipped_rows': skip})
            msg = f'{label}导入成功，共导入 {count} 张单据' if count else f'未导入任何{label}'
            if skip:
                msg += f'，跳过 {skip} 条'
            if skip_details:
                warnings.append(f'跳过详情：{"; ".join(skip_details[:20])}')
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                resp = {'status': 'success', 'msg': msg, 'count': count}
                if warnings:
                    resp['warnings'] = '；'.join(warnings)
                return jsonify(resp)
            flash(msg, 'success')
            for w in warnings:
                flash(w, 'warning')
        except Exception as e:
            db.session.rollback()
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(f'入库单导入失败，请稍后重试或联系管理员')
            flash(f'入库单导入失败，请稍后重试或联系管理员', 'danger')
        return redirect(url_for('batch_import_page'))

    @app.route('/batch_import')
    @require_role('warehouse', 'purchase', 'production')
    @login_required
    def batch_import_page():
        _module_type = request.args.get('type', '').strip().lower() or None
        return render_template('batch_import.html', module_type=_module_type)

    # P1-类别 B：基础资料 /import 与 /export 便捷入口（统一跳转集中式 /batch_import）
    @app.route('/user/import', methods=['POST'])
    @login_required
    @require_role('admin')
    def user_import_stub():
        from pydantic import ValidationError
        from services.route_inputs import read_upload_input
        try:
            read_upload_input()
        except (ValidationError, ValueError):
            from core.responses import api_error
            return api_error('请一次上传一个 Excel 文件', 400)
        return redirect(url_for('batch_import_page', type='user'))

    @app.route('/user/export')
    @login_required
    @require_role('admin')
    def user_export_stub():
        return redirect(url_for('batch_import_page', type='user'))

    @app.route('/label_template/import', methods=['POST'])
    @login_required
    @require_role('admin')
    def label_template_import_stub():
        from pydantic import ValidationError
        from services.route_inputs import read_upload_input
        try:
            read_upload_input()
        except (ValidationError, ValueError):
            from core.responses import api_error
            return api_error('请一次上传一个 Excel 文件', 400)
        return redirect('/print_templates?target_type=label&target_code=material_label')

    @app.route('/label_template/export')
    @login_required
    @require_role('admin')
    def label_template_export_stub():
        return redirect('/print_templates?target_type=label&target_code=material_label')

    # ARCH-OS-IMPORT：期初库存 Excel 批量导入（替代原"仅重定向到批量导入页"的空 stub）。
    # 解析 xlsx → 复用 batch_save 的同一校验/入账路径（_apply_opening_stock_balance），
    # 仓库/物料/数量/单价/唯一键/停用仓库校验与手工保存完全一致。
    @app.route('/opening_stock/import', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def opening_stock_import():
        """期初库存 Excel 导入（P1-B 两段式：预检 → 确认）。

        两段式原因：导入是**批量写库存**的高风险动作，原来"选文件 → 直接入账"
        一步到位，用户看不到会导入什么、会跳过哪些行、会不会覆盖已有单据，
        出错只能事后删单回冲。现在：
          - 第一段 `dry_run=true`：走完全相同的解析+校验，**不写任何数据**，
            返回逐行结果（将导入/将跳过 + 原因 + 与既有单据的关系），
            让用户先看清再决定；
          - 第二段不带 dry_run：真正落库。

        关键设计：两段**共用同一条代码路径**，dry_run 只控制"写不写"。
        绝不为了预检另写一套校验——两套校验必然漂移，出现"预检说没问题、
        正式导入却跳过"（或反之）是最坏结果，比没有预检更伤信任（R6）。
        """
        from pydantic import ValidationError
        from services.route_inputs import read_upload_input

        # 预检开关：只接受 true/false/1/0 等常见真值写法，其余按正式导入处理
        try:
            upload = read_upload_input()
        except (ValidationError, ValueError):
            return api_error('请一次上传一个 Excel 文件', 400)
        _dry_raw = upload.dry_run.strip().lower()
        dry_run = _dry_raw in ('1', 'true', 'yes', 'on')

        file = upload.file
        if not file:
            return api_error('请选择要导入的期初库存文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)

        try:
            from openpyxl import load_workbook
            wb = load_workbook(file, read_only=True, data_only=True)
            ws = wb.active
            if (ws.max_row or 1) - 1 > import_max_rows():
                wb.close()
                return api_error(f'导入行数超过系统上限（最多 {import_max_rows()} 行），请拆分后重新导入')
            rows_iter = ws.iter_rows(values_only=True)
            header_row = [str(c).strip() if c is not None else '' for c in next(rows_iter, [])]
            col_map = {}
            for idx, h in enumerate(header_row):
                if not h:
                    continue
                if '仓库编码' in h or h == '仓库' or '仓库' in h:
                    col_map.setdefault('warehouse', idx)
                if '物料编码' in h or ('编码' in h and '物料' in h):
                    col_map['material_code'] = idx
                elif '物料名称' in h or ('名称' in h and '物料' in h):
                    col_map['material_name'] = idx
                elif '数量' in h:
                    col_map['quantity'] = idx
                elif '单价' in h or '价格' in h:
                    col_map['price'] = idx
                elif '日期' in h:
                    col_map['date'] = idx
                elif '备注' in h:
                    col_map['remark'] = idx
            if 'material_code' not in col_map or 'quantity' not in col_map:
                return api_error(f'Excel 表头缺少"物料编码"或"数量"列。检测到的表头：{", ".join(header_row)}')

            from services.device_import_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '导入')
            if problem:
                return jsonify(status='error', msg=problem), 400
            from services.entry_precision import review_import_decimals
            review = review_import_decimals(ws, col_map)
            if review is not None:
                return review
            def _v(row, key, default=''):
                i = col_map.get(key)
                if i is None or i >= len(row):
                    return default
                v = row[i]
                return '' if v is None else str(v).strip()

            def _raw(row, key):
                # FIX-OS-DATE-001: 取原始单元格值（日期列可能是 datetime/date 对象，str() 会带时间部分）
                i = col_map.get(key)
                if i is None or i >= len(row):
                    return None
                return row[i]

            def _row_date(row):
                # 解析行日期：支持 datetime/date 对象与 YYYY-MM-DD 字符串；非法或空返回 None（回落当天）
                import datetime as _dt
                v = _raw(row, 'date')
                if v is None or (isinstance(v, str) and not v.strip()):
                    return None
                if isinstance(v, _dt.datetime):
                    return v.date().isoformat()
                if isinstance(v, _dt.date):
                    return v.isoformat()
                s = str(v).strip()
                for fmt in ('%Y-%m-%d', '%Y/%m/%d', '%Y.%m.%d', '%Y%m%d'):
                    try:
                        return _dt.datetime.strptime(s[:10] if fmt == '%Y-%m-%d' else s, fmt).date().isoformat()
                    except (ValueError, TypeError):
                        continue
                return None

            def _is_example_row(row):
                # 模板示例行：物料名称含"示例"则跳过
                name = _v(row, 'material_name')
                return '示例' in name

            imported = 0
            skipped = 0
            errors = []
            seen_keys = set()
            # P1-B：预检逐行结果（dry_run 时返回给前端，正式导入时为空）
            preview_rows = []
            # ARCH-OS-DOC-01：整批导入归入一张新单据，用户导入完就能在期初库存
            # 列表里按单查看/改日期/走 首上下末 导航。单头日期取导入当天并允许
            # 导入后修改（用户诉求"导入的期初库存单据怎么修改日期"）。
            batch_doc = None
            batch_lines = []

            def _ensure_batch_doc():
                """懒建单据头：整表全是错误行时不产生空单据污染列表。"""
                nonlocal batch_doc
                if batch_doc is None:
                    batch_doc = OpeningStockDoc(
                        doc_no=generate_order_no('QS'),
                        date=_parse_opening_stock_date(None),
                        warehouse_id=None,  # 一单可含多仓库，仓库在明细行上
                        status='active',
                        remark=f'Excel 导入（{file.filename or "未命名文件"}）',
                        operator_id=current_user.id if current_user.is_authenticated else None,
                    )
                    db.session.add(batch_doc)
                    db.session.flush()
                return batch_doc

            for row_no, row in enumerate(rows_iter, start=2):
                if _is_example_row(row):
                    continue
                code = _v(row, 'material_code')
                qty_raw = _v(row, 'quantity')
                if not code and not qty_raw:
                    continue  # 空行
                # P1-B：本行处理结果，统一在循环末尾落到 preview_rows
                # （只加一个记录点，避免在 6 个跳过分支各写一遍导致漏记）
                outcome = {'row_no': row_no, 'material_code': code, 'action': 'import',
                           'reason': '', 'material_name': '', 'warehouse': '',
                           'quantity': None, 'price': None, 'date': '',
                           'existing_quantity': None, 'existing_docs': 0}
                material = Material.query.filter_by(code=code).first()
                if not material:
                    errors.append(f'第 {row_no} 行：物料编码 [{code}] 不存在')
                    skipped += 1
                    outcome.update(action='skip', reason=f'物料编码 [{code}] 不存在')
                    preview_rows.append(outcome)
                    continue
                if getattr(material, 'status', None) == 'inactive':
                    errors.append(f'第 {row_no} 行：物料 [{code}] 已停用，禁止导入期初库存')
                    skipped += 1
                    outcome.update(action='skip', reason=f'物料 [{code}] 已停用')
                    preview_rows.append(outcome)
                    continue
                wh_code = _v(row, 'warehouse')
                warehouse = None
                if wh_code:
                    from services.warehouse_identity import resolve_warehouse_text
                    warehouse = resolve_warehouse_text(wh_code)
                    if not warehouse:
                        errors.append(f'第 {row_no} 行：仓库 [{wh_code}] 不存在')
                        skipped += 1
                        outcome.update(action='skip', reason=f'仓库 [{wh_code}] 不存在')
                        preview_rows.append(outcome)
                        continue
                else:
                    # AGENTS.md 仓库必填：期初建账未指定仓库属数据错误，报错引导用户补列，
                    # 不做静默默认仓回落（避免账实错仓）。
                    errors.append(f'第 {row_no} 行：未指定仓库编码（期初建账仓库必填）')
                    skipped += 1
                    outcome.update(action='skip', reason='未指定仓库编码（期初建账仓库必填）')
                    preview_rows.append(outcome)
                    continue
                if (warehouse.status or 'active') != 'active':
                    errors.append(f'第 {row_no} 行：仓库 [{warehouse.name}] 已停用')
                    skipped += 1
                    outcome.update(action='skip', reason=f'仓库 [{warehouse.name}] 已停用')
                    preview_rows.append(outcome)
                    continue
                dedup_key = (material.id, warehouse.id)
                if dedup_key in seen_keys:
                    errors.append(f'第 {row_no} 行：物料+仓库重复，请合并后导入')
                    skipped += 1
                    outcome.update(action='skip', reason='物料+仓库在文件内重复')
                    preview_rows.append(outcome)
                    continue
                # 注意：dedup_key 在**本行校验全部通过后**才登记（见下方
                # seen_keys.add）。若在此处提前登记，一行"数量非法/负数"被跳过
                # 之后，同 (物料,仓库) 的后续合法行会被误判成"文件内重复"一并
                # 跳过——用户改了错误行重传仍然导入不进来，且提示驴唇不对马嘴。

                quantity = parse_float_value(qty_raw, None)
                raw_price = _v(row, 'price')
                price = (0 if raw_price is None or not str(raw_price).strip()
                         else parse_float_value(raw_price, None))
                if quantity is None:
                    # BUG-2026-09-16-015：负数/非数字/空值统一落到这里，
                    # 提示要能区分，否则用户看到"无效"不知道该改什么
                    if not str(qty_raw or '').strip():
                        reason = '数量为空'
                    elif str(qty_raw).strip().startswith('-'):
                        reason = f'数量 [{qty_raw}] 不能小于 0'
                    else:
                        reason = f'数量 [{qty_raw}] 无效，必须是大于等于 0 的数字'
                    errors.append(f'第 {row_no} 行：{reason}')
                    skipped += 1
                    outcome.update(action='skip', reason=reason)
                    preview_rows.append(outcome)
                    continue
                if price is None:
                    reason = '单价无效，必须是大于等于 0 的有限数字'
                    errors.append(f'第 {row_no} 行：{reason}')
                    skipped += 1
                    outcome.update(action='skip', reason=reason)
                    preview_rows.append(outcome)
                    continue

                row_savepoint = None
                try:
                    quantity = normalize_stock_quantity(quantity)
                    price = round_to_2_decimals(price)
                    amount = round_money_product(quantity, price)
                    # Only valid numeric rows reserve the file's deduplication key.
                    seen_keys.add(dedup_key)
                    row_date = _row_date(row)

                    # 预检：查该 (物料,仓库) 是否已有期初（跨全部单据），
                    # 告诉用户这行是"新增"还是"并入已有账"。只读查询，无副作用。
                    existing_qty, existing_docs = _opening_stock_existing_summary(
                        OpeningStock, OpeningStockDoc, material.id, warehouse.id)
                    outcome.update(
                        material_name=material.name, warehouse=warehouse.name,
                        quantity=quantity, price=price, date=row_date or '',
                        existing_quantity=existing_qty, existing_docs=existing_docs)

                    if dry_run:
                        # 预检阶段绝不写库：不建单据、不动库存、不落明细
                        imported += 1
                        preview_rows.append(outcome)
                        continue

                    # BUG-2026-10-17-015-F05 / PC-P0-07：单据头在外层事务创建，
                    # 行写入包在 SAVEPOINT 内，防止首行回滚后 batch_doc 残留悬空对象导致后续外键损坏。
                    doc = _ensure_batch_doc()
                    row_savepoint = db.session.begin_nested()
                    # 只在本批单据内查找同 (物料,仓库) 行：跨单据允许重复，
                    # 若不带 doc_id 过滤会命中别的单据的行，导致改错单/库存错算。
                    opening = OpeningStock.query.filter_by(
                        doc_id=doc.id, material_id=material.id, warehouse_id=warehouse.id
                    ).with_for_update().first()
                    _, delta = _apply_opening_stock_balance(
                        opening, material, quantity, price, amount,
                        _v(row, 'remark') or None, warehouse,
                        _parse_opening_stock_date(row_date),
                        '',
                        doc_id=doc.id,
                    )
                    batch_lines.append((doc, material, warehouse, row_date))
                    if opening is None or abs(delta) > STOCK_COMPARE_EPSILON:
                        imported += 1
                    preview_rows.append(outcome)
                    row_savepoint.commit()
                except (ArithmeticError, ValueError, OverflowError) as ve:
                    if not isinstance(ve, ValueError):
                        ve = ValueError('数量或金额超出可处理范围')
                    try:
                        if row_savepoint is not None:
                            row_savepoint.rollback()
                    except Exception:  # noqa: BLE001 保存点可能已随外层回滚失效
                        pass
                    errors.append(f'第 {row_no} 行：{ve}')
                    skipped += 1
                    outcome.update(action='skip', reason=str(ve))
                    preview_rows.append(outcome)

            # ===== 预检分支：任何写操作到此为止，回滚只读事务后返回逐行结果 =====
            if dry_run:
                # 预检路径上没有写操作，但查询可能开了只读事务；
                # 显式 rollback 确保即使将来有人在预检路径里误加写入也不会落库。
                db.session.rollback()
                importable = [r for r in preview_rows if r['action'] == 'import']
                overwrite = [r for r in importable if r.get('existing_docs')]
                fresh = [r for r in importable if not r.get('existing_docs')]
                return jsonify({
                    'status': 'success',
                    'dry_run': True,
                    'msg': (f'预检完成：{len(importable)} 行可导入'
                            f'（其中 {len(fresh)} 行新增、{len(overwrite)} 行并入已有期初），'
                            f'{skipped} 行有问题'),
                    'imported': len(importable),
                    'skipped': skipped,
                    'errors': errors[:20],
                    'rows': preview_rows[:500],
                    'total_rows': len(preview_rows),
                    'truncated': len(preview_rows) > 500,
                    'fresh_count': len(fresh),
                    'overwrite_count': len(overwrite),
                })

            # 明细行日期为空时跟随单头（导入行自带日期则保留，尊重 Excel 里的建账日）
            db.session.flush()
            for doc, material, warehouse, row_date in batch_lines:
                if not row_date:
                    line = OpeningStock.query.filter_by(
                        doc_id=doc.id, material_id=material.id,
                        warehouse_id=warehouse.id,
                    ).first()
                    if line is not None:
                        line.date = doc.date

            # 一行都没导入成功则不留空单据
            if batch_doc is not None and not batch_lines:
                db.session.delete(batch_doc)
                batch_doc = None

            db.session.commit()
            doc_no = batch_doc.doc_no if batch_doc is not None else None
            log_operation(
                '批量导入期初库存',
                f'导入 {imported} 行，跳过 {skipped} 行，单据 {doc_no or "-"}',
                'opening_stock', batch_doc.id if batch_doc is not None else None,
            )
            msg = f'期初库存导入完成，共导入 {imported} 行'
            if doc_no:
                msg += f'，已生成单据 {doc_no}'
            if skipped:
                msg += f'，跳过 {skipped} 行'
            return jsonify({
                'status': 'success',
                'msg': msg,
                'imported': imported,
                'skipped': skipped,
                'errors': errors[:20],
                # 与预检同一份逐行结果契约：调用方（前端/AI/脚本）不必为两段写
                # 两套解析，也让"预检结果 vs 实际结果"可直接逐行比对（P1-B）。
                'rows': preview_rows[:500],
                'total_rows': len(preview_rows),
                'truncated': len(preview_rows) > 500,
                'doc_id': batch_doc.id if batch_doc is not None else None,
                'doc_no': doc_no,
                'detail_url': f'/opening_stock/{batch_doc.id}' if batch_doc is not None else None,
            })
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            current_app.logger.error(f'期初库存批量导入失败: {e}')
            return api_error('期初库存导入失败，请检查文件格式后重试')

    @app.route('/opening_stock/export')
    @login_required
    def opening_stock_export_stub():
        return redirect(url_for('batch_import_page', type='opening_stock'))
