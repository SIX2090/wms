#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 销售/领料/其他出库（out_order）域路由。
#
# 批量拆分模式：与售后出库（after_sale_out）域一致，采用「register_out_order_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 out_order_list、
# add_out_order、complete_out_order 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（OutOrder / OutOrderItem 模型、OutOrderPrintTemplate、
#   DocumentPushLine、各辅助函数 _get_order_list_filters / _apply_status_date_filters /
#   _apply_out_order_search / _apply_header_or_item_contract_filters / api_error /
#   _check_out_order_anomalies / _acquire_order_write_lock / _release_document_push_lines /
#   recalculate_order_total / is_future_date / parse_date_value /
#   validate_sales_warehouse / validate_sales_outbound_warehouse /
#   sync_sales_order_shipment / deduct_stock_atomic / deduct_location_inventory_atomic /
#   create_print_template / set_default_print_template / delete_print_template /
#   _render_html_print_content 等）
#   在各路由函数内延迟导入（请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_out_order_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from services.sales_report_analytics import sales_quantity
import io
import json
import math

from collections import Counter
from datetime import datetime
from flask import abort, has_app_context, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import login_required

from db import db
from services.sales_fulfillment import sales_delivery_identity
from services.document_detail import document_list_return, get_out_order_box_numbers
from services.document_duplicate import duplicate_warnings_confirmed, new_document_duplicate_warnings
from services.web_document_idempotency import web_document_save_result
from services.web_document_idempotency import (web_document_idempotent,
                                                   web_document_command_idempotent, stage_document_response)
from utils import get_default_print_template, print_token_or_login_required, require_role
from utils import round_money_product


_OUT_ORDER_URLS = {
    '领料单': ('/out_order/add', '/out_order'),
    '销售出库': ('/out_order/add?type=sale', '/out_order?type=sale'),
    '其他出库': ('/other_out_order/add', '/other_out_order'),
    '采购退货出库': ('/out_order/add?type=purchase_return', '/out_order?type=purchase_return'),
}


def _load_out_order_for_print(order_id):
    """预加载出库单打印/导出常用关联对象，避免逐行触发 N+1 查询。"""
    from sqlalchemy.orm import joinedload, selectinload
    from app import Material, OutOrder, OutOrderItem
    return OutOrder.query.options(
        joinedload(OutOrder.department),
        joinedload(OutOrder.operator),
        joinedload(OutOrder.source_in_order),
        selectinload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
    ).get_or_404(order_id)


def _out_order_departments(order):
    from app import Department

    eligible = Department.status.in_(('active', '启用'))
    if order and order.department_id:
        eligible = db.or_(eligible, Department.id == order.department_id)
    return Department.query.filter(eligible).order_by(Department.code, Department.id).all()


def _issue_department_id(value, order=None):
    from app import Department

    raw = str(value if value is not None else '').strip()
    if raw.lower() in ('', 'null', 'none'):
        return None, None
    if raw.isascii() and raw.isdecimal() and len(raw) <= 18:
        department = db.session.get(Department, int(raw))
        if department and (department.status in ('active', '启用') or
                           (order and department.id == order.department_id)):
            return department.id, None
    return None, '领料部门不存在或已停用，请重新选择或留空'


def _out_order_detail_ordering(sort_by, sort_order):
    from app import Department, OutOrder, OutOrderItem

    if sort_by == 'total_amount':
        column = db.func.coalesce(OutOrderItem.amount, OutOrder.total_amount)
    elif sort_by == 'customer':
        department = db.select(Department.name).where(
            Department.id == OutOrder.department_id).correlate(OutOrder).scalar_subquery()
        column = db.func.coalesce(db.func.nullif(OutOrder.customer, ''), department, '')
    elif sort_by == 'picker':
        column = db.func.coalesce(OutOrder.picker, '')
    else:
        column = getattr(OutOrder, sort_by)
    return column.asc() if sort_order == 'asc' else column.desc(), OutOrder.id.desc(), OutOrderItem.id.asc()


def _active_outbound_allocations(order):
    from app import DocumentPushLine
    return DocumentPushLine.query.filter_by(target_document_id=order.id, status='active').filter(
        DocumentPushLine.target_document_type.in_(('requisition', 'other_out', 'sales_out')))


def _linked_sales_outbound(order):
    purpose = (order.purpose or '').strip()
    return order.business_type == '销售出库' and (
        bool(order.source_sales_order_id)
        or purpose == '选单生成销售出库'
        or purpose.startswith('来源销售订单 ')
        or any(item.source_sales_order_item_id for item in order.items)
    )


def _sales_outbound_source_customer(order):
    if order.customer:
        return order.customer
    source = order.source_sales_order or next(
        (item.source_sales_order_item.sales_order for item in order.items
         if item.source_sales_order_item), None,
    )
    return source.customer.name if source and source.customer else ''


_PUSH_EDIT_MESSAGE = '下推单据的物料和数量由来源入库单确定。需要更改时，请删除这张草稿，再从来源入库单重新下推。'


def _out_order_stock_error(order):
    from services.device_quantities import equipment_document_error
    quantity_error = equipment_document_error(order)
    if quantity_error:
        return quantity_error
    from app import (DocumentPushLine, InOrderItem, allow_negative_stock, get_warehouse_stock_quantities,
                     is_stock_sufficient, normalize_stock_quantity,
                     validate_inventory_warehouse)

    warehouse, error = validate_inventory_warehouse(order.warehouse)
    if error:
        return error
    links = (_active_outbound_allocations(order)
             .outerjoin(InOrderItem, InOrderItem.id == DocumentPushLine.source_item_id)
             .add_entity(InOrderItem).all())
    if links:
        items = {item.id: item for item in order.items}
        target_ids = {link.target_item_id for link, _ in links}
        equipment_order = all(getattr(item, 'sales_equipment_id', None) for item in items.values())
        if not target_ids <= items.keys() or (not equipment_order and target_ids != items.keys()):
            return _PUSH_EDIT_MESSAGE
        allocated = Counter()
        for link, source in links:
            if (not source or source.in_order_id != link.source_document_id
                    or source.material_id != items[link.target_item_id].material_id):
                return _PUSH_EDIT_MESSAGE
            if equipment_order and link.source_document_type == 'product_in_order':
                from app import WorkOrder, resolve_inventory_warehouse_id
                target = items[link.target_item_id]
                original_box = (source.box_no or '').strip()
                work_id = source.in_order.source_work_order_id
                work = db.session.get(WorkOrder, work_id) if work_id else None
                if (source.in_order.status != 'completed' or source.in_order.business_type != '产品入库'
                        or not work or work.source_sales_order_item_id != target.source_sales_order_item_id
                        or resolve_inventory_warehouse_id(source.in_order.warehouse) != warehouse.id
                        or not target.box_no or (original_box and original_box != target.box_no)):
                    return '完工入库来源的状态、仓库或箱号已变化，请重新核对逐台出库草稿'
            allocated[link.target_item_id] += link.pushed_quantity
        if any(normalize_stock_quantity(items[item_id].quantity) != normalize_stock_quantity(quantity)
               for item_id, quantity in allocated.items()):
            return _PUSH_EDIT_MESSAGE
    requirements = {}
    material_labels = {}
    for item in order.items:
        if not item.material_id or item.material is None:
            return '出库明细物料不存在，请修正后重新提交'
        sourced = order.business_type == '销售出库' and (item.source_sales_order_item_id or order.source_sales_order_id)
        quantity = (sales_quantity if sourced else normalize_stock_quantity)(item.quantity or 0)
        if quantity <= 0:
            return f'物料 {item.material.code} 出库数量必须是有限正数'
        requirements[item.material_id] = requirements.get(item.material_id, 0) + quantity
        material_labels[item.material_id] = f'{item.material.code}({item.material.name})'
    if not allow_negative_stock():
        stock = get_warehouse_stock_quantities(warehouse)
        for material_id, quantity in requirements.items():
            available = stock.get(material_id, 0)
            from utils import STOCK_COMPARE_EPSILON
            enough = (available + STOCK_COMPARE_EPSILON >= quantity if order.business_type == '销售出库'
                      else is_stock_sufficient(available, quantity))
            if not enough:
                label = material_labels.get(material_id, str(material_id))
                return f'出库仓库 {warehouse.name} 库存不足：物料 {label} 需要 {sales_quantity(quantity)}，可用 {sales_quantity(available)}'
    return None


def _out_order_title(business_type):
    return {'销售出库': '销售出库单', '其他出库': '其他出库单',
            '采购退货出库': '采购退货出库单'}.get(business_type, '领料单')


def _batch_out_order_title(orders):
    titles = {_out_order_title(order.business_type) for order in orders}
    return titles.pop() if len(titles) == 1 else '出库单'


def _out_order_party_label(business_type):
    return {'其他出库': '客户/领用单位', '采购退货出库': '供应商',
            '销售出库': '客户'}.get(business_type, '领料部门')


def _sales_delivery_quantity(order):
    from collections import defaultdict
    from decimal import Decimal
    from utils import format_quantity

    totals = defaultdict(Decimal)
    for line in getattr(order, 'items', None) or []:
        unit = getattr(getattr(getattr(line, 'material', None), 'unit', None), 'name', '') or '未设单位'
        totals[unit] += Decimal(str(line.quantity or 0))
    return ' / '.join(f'{format_quantity(total)} {unit}' for unit, total in totals.items()) or '0'


def _build_out_order_excel(order, box_numbers=None, show_price=None):
    """生成带签名栏的出库单 Excel，销售出库不显示品牌。"""
    import io as _io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side
    from openpyxl.utils import get_column_letter
    from utils import _sanitize_excel_cell

    if show_price is None:
        if has_app_context():
            from app import price_dimension_enabled
            show_price = price_dimension_enabled()
        else:
            show_price = True

    wb = Workbook()
    ws = wb.active
    ws.title = _out_order_title(getattr(order, 'business_type', None))
    box_numbers = box_numbers or {}
    business_type = getattr(order, 'business_type', None)
    show_brand = business_type != '销售出库'
    columns = [('箱体编号', 20)] if box_numbers else []
    columns.append(('物料编码', 12))
    if show_brand:
        columns.append(('品牌', 10))
    columns.extend([('物料名称', 20), ('规格', 14), ('单位', 6), ('数量', 8),
                    ('单价', 10), ('金额', 10), ('合同编号', 12)])
    if business_type == '销售出库':
        columns.append(('工程名称', 18))
        preferred = {'物料编码': 19, '规格': 24, '数量': 12, '合同编号': 17}
        columns = [(name, preferred.get(name, width)) for name, width in columns]
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        if not show_price:
            # Keep the paper header and signature layout, with actual delivery fields.
            replacements = {'单价': ('来源销售单', 16), '金额': ('备注', 14)}
            columns = [replacements.get(col[0], col) for col in columns]
    elif not show_price:
        replacements = {'单价': ('工程名称', 18), '金额': ('备注', 14)}
        columns = [replacements.get(col[0], col) for col in columns]
    indexes = {name: col for col, (name, _) in enumerate(columns, start=1)}
    last_column = len(columns)
    date_column = indexes['数量']
    signature_column = indexes['数量'] + 1
    numeric_columns = {indexes[name] for name in ('数量', '单价', '金额') if name in indexes}

    thin = Side(style='thin', color='000000')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left_align = Alignment(horizontal='left', vertical='center')
    right_align = Alignment(horizontal='right', vertical='center')
    title_font = Font(name='微软雅黑', size=16, bold=True)
    body_font = Font(name='微软雅黑', size=11)
    header_font = Font(name='微软雅黑', size=11, bold=True)

    for idx, (_, width) in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_column)
    ws['A1'] = _out_order_title(getattr(order, 'business_type', None))
    if getattr(order, 'order_no', None):
        ws['A1'] = f"{ws['A1'].value}    单号 {order.order_no}"
        ws.print_title_rows = '1:3'
    ws['A1'].font = title_font
    ws['A1'].alignment = center
    ws.row_dimensions[1].height = 26

    department = order.department.name if getattr(order, 'department', None) else (getattr(order, 'customer', None) or '')
    date_str = ''
    if getattr(order, 'date', None):
        try:
            date_str = order.date.strftime('%Y-%m-%d')
        except Exception:
            date_str = str(order.date)
    contract_no = getattr(order, 'contract_no', None) or ''

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=date_column - 1)
    party_label = _out_order_party_label(business_type)
    party = (getattr(order, 'customer', None) or '') if business_type in ('销售出库', '采购退货出库', '其他出库') else department
    ws['A2'] = _sanitize_excel_cell(f'{party_label}：{party}')
    ws.merge_cells(start_row=2, start_column=date_column, end_row=2, end_column=indexes['合同编号'])
    if business_type == '销售出库':
        warehouse_text = getattr(order, 'warehouse', None) or '未登记'
        wh_cell = ws.cell(row=2, column=indexes['工程名称'], value=_sanitize_excel_cell(f'仓库：{warehouse_text}'))
        wh_cell.font = body_font
        wh_cell.alignment = Alignment(horizontal='left', vertical='center', shrink_to_fit=True)
    date_cell = ws.cell(row=2, column=date_column, value=_sanitize_excel_cell(f'日期：{date_str}'))
    ws['A2'].font = body_font
    ws['A2'].alignment = left_align
    date_cell.font = body_font
    date_cell.alignment = left_align

    for col, (text, _) in enumerate(columns, start=1):
        c = ws.cell(row=3, column=col, value=text)
        c.font = header_font
        c.alignment = center
        c.border = border

    row = 4
    for item in list(getattr(order, 'items', None) or []):
        material = getattr(item, 'material', None)
        values = {
            '物料编码': getattr(material, 'code', None) or '',
            '物料名称': getattr(item, 'equipment_name', None) or getattr(material, 'name', None) or '',
            '规格': getattr(item, 'equipment_spec', None) or getattr(material, 'spec', None) or '',
            '单位': getattr(getattr(material, 'unit', None), 'name', None) or '',
            '合同编号': getattr(item, 'contract_no', None) or contract_no,
        }
        if business_type == '销售出库':
            delivery = sales_delivery_identity(item, order)
            values['合同编号'] = delivery['contract_no']
            values['工程名称'] = delivery['project_name']
            source = getattr(item, 'source_sales_order_item', None)
            sale = getattr(source, 'sales_order', None) or getattr(order, 'source_sales_order', None)
            if show_price and getattr(sale, 'order_no', None):
                values['物料名称'] += f'\n来源 {sale.order_no}'
            if not show_price:
                values['来源销售单'] = getattr(sale, 'order_no', None) or ''
                values['备注'] = getattr(item, 'remark', None) or ''
        if show_brand:
            values['品牌'] = getattr(material, 'brand', None) or ''
            if not show_price:
                values['工程名称'] = getattr(item, 'project_name', None) or ''
                values['备注'] = getattr(item, 'remark', None) or ''
        if box_numbers:
            raw_box = box_numbers.get(item.id, '')
            # 箱体编号用显式字符串单元格（data_type='s'）避免公式求值，同时保留原样箱号文本（如 =001+A）
            cell = ws.cell(row=row, column=1, value=raw_box or '-')
            cell.data_type = 's'
        for name, value in values.items():
            ws.cell(row=row, column=indexes[name], value=_sanitize_excel_cell(value))
        ws.cell(row=row, column=indexes['数量'], value=float(getattr(item, 'quantity', None) or 0)).number_format = '0.####' if business_type == '销售出库' else '0.##'
        for name, field in (('单价', 'price'), ('金额', 'amount')):
            if name not in indexes:
                continue
            value = float(getattr(item, field, None) or 0) if show_price else ''
            ws.cell(row=row, column=indexes[name], value=value).number_format = '0.00'
        for col in range(1, last_column + 1):
            c = ws.cell(row=row, column=col)
            c.font = body_font
            c.border = border
            c.alignment = right_align if col in numeric_columns else center
        row += 1

    # 预留空白明细行（至少补到第 11 行结束，便于打印/手写补录）
    while row < 12:
        for col in range(1, last_column + 1):
            c = ws.cell(row=row, column=col)
            c.border = border
            c.font = body_font
        row += 1

    if business_type == '销售出库':
        last_qty_column = indexes.get('金额', last_column + 1) - 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_qty_column)
        summary = ws.cell(row=row, column=1, value='数量合计：' + _sales_delivery_quantity(order))
        summary.alignment, summary.font = Alignment(horizontal='left', wrap_text=True), header_font
        if show_price:
            from utils import round_to_2_decimals
            total = round_to_2_decimals(sum(getattr(item, 'amount', 0) or 0 for item in order.items))
            ws.cell(row=row, column=indexes['金额'], value=total).number_format = '0.00'
        row += 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=signature_column - 1)
        ws.cell(row=row, column=1, value='发货人：                  签收日期：       年    月    日').font = body_font

    else:
        warehouse_text = getattr(order, 'warehouse', None) or '未登记'
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_column)
        summary = ws.cell(row=row, column=1, value=f'仓库：{warehouse_text}    数量合计：{_sales_delivery_quantity(order)}')
        summary.alignment, summary.font = Alignment(horizontal='left', wrap_text=True), header_font
        row += 1

    # 签名栏从单价列起，向右留出签字空间。
    ws.merge_cells(start_row=row, start_column=signature_column, end_row=row, end_column=last_column)
    signature = {'销售出库': '收货：', '采购退货出库': '供方签收：', '其他出库': '领用人：'}.get(business_type, '领料：')
    if business_type == '采购退货出库':
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=signature_column - 1)
        ws.cell(row=row, column=1, value='退货经办：                  仓管：').font = body_font
    ws.cell(row=row, column=signature_column, value=signature).alignment = Alignment(
        horizontal='left', vertical='center')
    for col in range(signature_column, last_column + 1):
        ws.cell(row=row, column=col).font = body_font
    ws.row_dimensions[row].height = 39 if business_type == '销售出库' else 22

    output = _io.BytesIO()
    from services.excel_print_layout import fit_print_rows
    fit_print_rows(ws)
    wb.save(output)
    output.seek(0)
    return output


# no-test:reason=路由注册辅助函数，能力由 out_order_* 各路由测试覆盖
def register_out_order_routes(app):
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/<int:id>/copy', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_command_idempotent
    def copy_out_order(id):
        """复制独立出库单；关联销售订单的后续发货从订单下推。"""
        from datetime import date
        from app import (OutOrder, OutOrderItem, api_error, generate_order_no,
                         log_operation, purchase_return_requires_order,
                         recalculate_order_total, round_to_2_decimals,
                         validate_inventory_warehouse, validate_sales_warehouse)
        from flask_login import current_user
        from sqlalchemy.orm import joinedload
        source = OutOrder.query.options(
            joinedload(OutOrder.items).joinedload(OutOrderItem.material),
            joinedload(OutOrder.department),
        ).get_or_404(id)
        if (source.source_sales_order_id or any(row.source_sales_order_item_id for row in source.items)
                or (source.business_type == '销售出库' and ('来源销售订单' in (source.purpose or '') or source.purpose == '选单生成销售出库'))):
            return api_error('请从原销售订单下推剩余发货数量', 409)
        if source.business_type == '销售出库':
            from app import sales_outbound_requires_order
            if _active_outbound_allocations(source).first() or sales_outbound_requires_order():
                return api_error('销售出库单不能直接复制；请从原销售订单下推剩余发货数量，无来源发货请使用「其他出库」', 409)
        elif _active_outbound_allocations(source).first():
            return api_error('由入库单下推生成的出库单不能直接复制，请从来源入库单重新下推', 409)
        if source.business_type == '采购退货出库':
            if (source.source_in_order_id or any(row.source_in_order_item_id for row in source.items)
                    or purchase_return_requires_order()):
                return api_error('请从原采购入库单发起采购退货，不能直接复制退货出库单', 409)
        if not source.items:
            return api_error('原出库单没有明细，不能复制')

        business_type = source.business_type or '领料单'
        if business_type == '销售出库':
            wh_obj, wh_err = validate_sales_warehouse(source.warehouse or '')
        else:
            wh_obj, wh_err = validate_inventory_warehouse(source.warehouse or '')
        if wh_err or not wh_obj:
            return api_error(wh_err or '原出库单仓库无效或已停用，不能复制')
        if any(item.material and item.material.status == 'inactive' for item in source.items):
            return api_error('原出库单包含已停用物料，不能复制')

        prefix = {'其他出库': 'OO', '销售出库': 'SO', '采购退货出库': 'PR'}.get(business_type, 'OUT')

        try:
            remark_parts = [f'由出库单 {source.order_no} 复制生成']
            if source.remark:
                remark_parts.append(f'原备注：{source.remark}')
            new_order = OutOrder(
                order_no=generate_order_no(prefix),
                date=date.today(),
                department_id=source.department_id,
                supplier_id=source.supplier_id,
                customer=source.customer,
                business_type=business_type,
                warehouse=wh_obj.name,
                location=getattr(source, 'location', '') or '',
                purpose=source.purpose,
                picker=source.picker,
                source_sales_order_id=None,
                remark='；'.join(remark_parts)[:200],
                contract_id=source.contract_id,
                contract_no=source.contract_no,
                project_name=source.project_name,
                status='pending',
                operator_id=current_user.id,
                total_amount=0,
            )
            db.session.add(new_order)
            db.session.flush()

            copied_count = 0
            for item in source.items:
                quantity = round_to_2_decimals(item.quantity or 0)
                if quantity <= 0:
                    continue
                price = round_to_2_decimals(max(0.0, float(item.price or 0)))
                db.session.add(OutOrderItem(
                    out_order_id=new_order.id,
                    material_id=item.material_id,
                    source_sales_order_item_id=None,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                    remark=item.remark,
                    contract_id=item.contract_id,
                    contract_no=item.contract_no,
                    project_name=item.project_name,
                ))
                copied_count += 1

            if copied_count <= 0:
                db.session.rollback()
                return api_error('原出库单没有有效数量，不能复制')

            recalculate_order_total(new_order)
            response_payload = {'status': 'success', 'msg': '复制成功，已生成新的出库草稿', 'id': new_order.id, 'order_no': new_order.order_no, 'redirect_url': url_for('out_order_detail', id=new_order.id)}
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('复制出库单', f'{source.order_no} -> {new_order.order_no}', 'out_order', new_order.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'复制出库单失败: {e}')
            return api_error('复制失败，请稍后重试')

    @app.route('/out_order')
    @app.route('/other_out_order')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def out_order_list():
        from app import (Material, OutOrder, OutOrderItem,
                         _apply_header_or_item_contract_filters,
                         _apply_out_order_search, _apply_status_date_filters,
                         _get_order_list_filters, _warehouse_document_match_clause,
                         get_default_warehouse, get_warehouse_query_options, resolve_request_warehouse)
        from sqlalchemy.orm import joinedload, selectinload
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        # per_page 必须有下限保护，传入 0 或负数会让 paginate 抛 ValueError 导致接口 500
        per_page = max(1, per_page)
        if per_page not in [10, 20, 50, 100, 200]:
            per_page = 20
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        allowed_sorts = {'order_no', 'date', 'department_id', 'customer', 'picker', 'business_type', 'purpose', 'status', 'created_at', 'total_amount'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        # 按单据左连接明细展示，待完成但没有明细的单据也能查到。
        query = db.session.query(OutOrder, OutOrderItem).outerjoin(OutOrderItem, OutOrderItem.out_order_id == OutOrder.id).options(
            joinedload(OutOrder.department),
            selectinload(OutOrder.items),
            joinedload(OutOrderItem.material).joinedload(Material.unit),
        )
        query = _apply_status_date_filters(query, OutOrder, status_filter, date_start, date_end)
        warehouse, warehouse_error = resolve_request_warehouse(request.args, include_inactive=True)
        if warehouse:
            # BUG-2026-09-22-014：兼容仓库名/编码两种历史写法（R6 同根因收敛）
            query = query.filter(
                _warehouse_document_match_clause(OutOrder.warehouse, warehouse))
        elif warehouse_error:
            query = query.filter(db.false())
        query = _apply_out_order_search(query, search)
        picker_filter = (request.args.get('picker') or '').strip()
        if picker_filter:
            query = query.filter(OutOrder.picker.like(f'%{picker_filter}%'))
        contract_no_filter = (request.args.get('contract_no') or '').strip()
        project_name_filter = (request.args.get('project_name') or '').strip()
        # BUG-2026-09-18-012：列表/导出均按明细行展开（一个单据有几条明细就渲染几行），
        # 筛选必须落到**明细行**；否则任一明细命中就整单通过，同单据内合同号
        # 不匹配的行也会显示（用户按 HD260909 筛选却看到 HD260708 的行）。
        query = _apply_header_or_item_contract_filters(
            query, OutOrder, OutOrderItem, 'out_order_id',
            contract_no_filter=contract_no_filter,
            project_name_filter=project_name_filter,
            item_level=True,
        )
        # 领料明细默认排除"销售出库"（销售出库归销售管理，见 /sales/outflow_report），
        # 避免销售单据混入仓库领料明细。显式传 business_type=销售出库 时仍可查看。
        # P1-7：新增 type=purchase_return 别名，与 in_order 的 type=sales_return 同构。
        _type_alias = {
            'requisition': '领料单',
            'other_out': '其他出库',
            'sale': '销售出库',
            'sales': '销售出库',
            'purchase_return': '采购退货出库',
            'return_out': '采购退货出库',
        }
        raw_bt = '其他出库' if request.path == '/other_out_order' else (request.args.get('business_type') or '').strip()
        explicit_bt = _type_alias.get((request.args.get('type') or '').strip().lower(), raw_bt)
        if explicit_bt not in ('领料单', '其他出库', '销售出库', '采购退货出库'):
            explicit_bt = ''
        if not explicit_bt:
            query = query.filter(OutOrder.requisition_filter())
        else:
            query = query.filter(OutOrder.business_type == explicit_bt)
        confirm_status_filter = (request.args.get('confirm_status') or '').strip()
        if confirm_status_filter in ('wechat_confirmed', 'direct_fallback', 'qr_pending', 'pc_direct'):
            from models.documents import OutboundConfirmToken
            if confirm_status_filter == 'wechat_confirmed':
                query = query.filter(
                    OutOrder.status == 'completed',
                    db.exists().where(
                        OutboundConfirmToken.out_order_id == OutOrder.id,
                        OutboundConfirmToken.confirm_mode == 'wechat_qr',
                        OutboundConfirmToken.status == 'confirmed',
                    ),
                )
            elif confirm_status_filter == 'direct_fallback':
                query = query.filter(
                    OutOrder.status == 'completed',
                    db.exists().where(
                        OutboundConfirmToken.out_order_id == OutOrder.id,
                        OutboundConfirmToken.confirm_mode == 'direct_fallback',
                        OutboundConfirmToken.status == 'confirmed',
                    ),
                )
            elif confirm_status_filter == 'qr_pending':
                query = query.filter(
                    OutOrder.status == 'pending',
                    db.exists().where(
                        OutboundConfirmToken.out_order_id == OutOrder.id,
                        OutboundConfirmToken.confirm_mode == 'wechat_qr',
                        OutboundConfirmToken.status.in_(('pending', 'expired')),
                    ),
                )
            elif confirm_status_filter == 'pc_direct':
                query = query.filter(
                    ~db.exists().where(
                        OutboundConfirmToken.out_order_id == OutOrder.id,
                    ),
                    db.or_(
                        OutOrder.purpose.is_(None),
                        ~OutOrder.purpose.in_(('Android原生端提交', 'Android扫码出库', '手机扫码出库')),
                    ),
                    db.or_(
                        OutOrder.business_type.is_(None),
                        OutOrder.business_type != 'Android扫码出库',
                    ),
                )
        else:
            confirm_status_filter = ''
        query = query.order_by(*_out_order_detail_ordering(sort_by, sort_order))
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        from services.outbound_qr_confirm import load_out_order_confirm_map
        confirm_map = load_out_order_confirm_map([order.id for order, _ in pagination.items])
        items = [
            type('OutOrderListRow', (), {
                'out_order': order,
                'material': item.material if item else None,
                'quantity': item.quantity if item else 0,
                'price': item.price if item else 0,
                'amount': item.amount if item else 0,
                'contract_no': item.contract_no if item else '',
                'project_name': item.project_name if item else '',
                'confirm_info': confirm_map.get(order.id),
            })()
            for order, item in pagination.items
        ]
        filters = {
            'status': status_filter,
            'confirm_status': confirm_status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
            'business_type': explicit_bt,
            'picker': picker_filter,
            'contract_no': contract_no_filter,
            'project_name': project_name_filter,
            'warehouse_id': warehouse.id if warehouse else '',
        }
        _page_titles = {
            '其他出库': '其他出库明细表',
            '销售出库': '销售出库明细表',
            '采购退货出库': '采购退货出库明细表',
        }
        page_title = _page_titles.get(explicit_bt, '领料明细表')
        # BUG-2026-09-23-003：同 in_order_list——本视图同时挂在 /out_order 与
        # /other_out_order 两个规则上，url_for('out_order_list') 只稳定解析到后注册的
        # /other_out_order，会让领料出库明细表/销售出库明细表的翻页链接全部指到
        # 其他出库明细表（后端对 /other_out_order 会强制 raw_bt='其他出库'）。
        # 故把本次请求的真实 path 显式传给模板，分页按它拼绝对路径。
        return render_template('out_order.html', items=items, pagination=pagination, sort_by=sort_by, sort_order=sort_order, per_page=per_page, filters=filters, page_title=page_title, list_base_path=request.path, source_list_url=document_list_return(request.full_path, (request.path,)), warehouses=get_warehouse_query_options(), default_warehouse=get_default_warehouse())

    @app.route('/out_order/<int:id>')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def out_order_detail(id):
        from datetime import date
        from app import (DocumentPushLine, Material, OutOrder,
                         OutOrderItem, Supplier, get_active_warehouses,
                         get_default_warehouse, get_recent_operation_logs,
                         location_management_enabled, serialize_supplier,
                         validate_inventory_warehouse,
                         get_warehouse_stock_quantities_for_materials)
        from sqlalchemy.orm import joinedload
        order = OutOrder.query.options(
            joinedload(OutOrder.department),
            joinedload(OutOrder.supplier),
            joinedload(OutOrder.operator),
            joinedload(OutOrder.source_in_order),
            joinedload(OutOrder.source_sales_order),
            joinedload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        warehouse, _stock_error = validate_inventory_warehouse(order.warehouse or '')
        item_material_ids = [item.material_id for item in order.items if item.material_id]
        warehouse_stock = (
            get_warehouse_stock_quantities_for_materials(warehouse, material_ids=item_material_ids)
            if warehouse else None
        )
        source_sales_orders = {}
        if order.source_sales_order:
            source_sales_orders[order.source_sales_order.id] = order.source_sales_order
        for item in order.items:
            if item.source_sales_order_item and item.source_sales_order_item.sales_order:
                source_order = item.source_sales_order_item.sales_order
                source_sales_orders[source_order.id] = source_order
        allocations = _active_outbound_allocations(order).order_by(DocumentPushLine.id).all()
        push_source = allocations[0] if allocations else None
        receipt_sources = {link.target_item_id: link for link in allocations
                           if link.source_document_type == 'product_in_order'}
        suppliers = (
            [serialize_supplier(s) for s in Supplier.query.order_by(Supplier.code.asc(), Supplier.id.asc()).all()]
            if order.business_type == '采购退货出库' else []
        )
        from services.outbound_qr_confirm import load_out_order_confirm_map
        confirm_info = load_out_order_confirm_map([order.id]).get(order.id)
        from flask_login import current_user
        delivery_reference = None
        if order.business_type == '销售出库' and current_user.role in ('admin', 'sales', 'warehouse'):
            from routes.sales_shipment import _delivery_customer_references
            delivery_reference = _delivery_customer_references([order]).get(order.id)
        return render_template('out_order_detail.html', order=order,
                               delivery_reference=delivery_reference, confirm_info=confirm_info,
                               linked_sales_outbound=_linked_sales_outbound(order),
                               return_list_url=_OUT_ORDER_URLS.get(order.business_type, _OUT_ORDER_URLS['领料单'])[1],
                               source_list_url=document_list_return(request.args.get('from_list'), ('/out_order', '/other_out_order', '/sales/outbound')),
                               equipment_order=any(item.sales_equipment_id for item in order.items),
                               receipt_sources=receipt_sources,
                               box_numbers=get_out_order_box_numbers(order), warehouse_stock=warehouse_stock, source_sales_orders=list(source_sales_orders.values()), push_source=push_source, operation_logs=get_recent_operation_logs('out_order', id, document_created_at=order.created_at), departments=_out_order_departments(order), suppliers=suppliers, warehouses=get_active_warehouses(), default_warehouse=None if order.business_type == '销售出库' else get_default_warehouse(), location_management_enabled=location_management_enabled(), today=date.today())

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/<int:id>/update', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def update_out_order(id):
        """Update the header fields of a draft out/requisition order (items untouched)."""
        from app import (Department, InOrder, OutOrder, _acquire_order_write_lock, api_error, assert_warehouse_active,
                         get_default_warehouse, is_future_date,
                         location_management_enabled, log_operation,
                         parse_date_value, purchase_return_remaining_check, sales_outbound_remaining_check,
                         validate_inventory_warehouse)
        from services.purchase_return_validation import resolve_purchase_return_supplier
        order = OutOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error('只有草稿状态的出库/领料单可以编辑')

        payload = request.get_json(silent=True)
        data = payload if isinstance(payload, dict) else request.form

        order_date = parse_date_value(data.get('date'), None)
        if not order_date:
            return api_error('日期格式不正确，请重新选择日期')
        if is_future_date(order_date):
            return jsonify({'status': 'error', 'msg': '出库日期不能晚于今天'}), 400

        # 销售出库单保持仓库与来源销售订单一致，不允许在此修改仓库/库位
        is_sale = order.business_type == '销售出库'
        is_purchase_return = order.business_type == '采购退货出库'
        if is_sale:
            order, locked = _acquire_order_write_lock(OutOrder, id, 'pending')
            if not locked:
                return api_error('单据状态已变化，请刷新后重试', 409)
        linked_sales_outbound = _linked_sales_outbound(order)
        if not is_sale:
            warehouse = (data.get('warehouse') or '').strip()
            # P1-6：同时收 warehouse_id（前端已改为传 ID）与 warehouse 名称（旧客户端兜底）。
            # data 在 JSON 模式是 dict（warehouse_id 为 int）、表单模式是 request.form（str），
            # 均不可 .strip()，交给 validate_inventory_warehouse 的 int() 处理。
            raw_warehouse_id = data.get('warehouse_id')
            if not warehouse and not raw_warehouse_id and is_purchase_return and (order.warehouse or '').strip():
                # 采购退货仅修改日期/来源单号等字段时保留原仓库，避免悄悄改回默认仓
                warehouse = order.warehouse.strip()
            if not warehouse and not raw_warehouse_id:
                default_wh = get_default_warehouse()
                if default_wh:
                    warehouse = default_wh.name
            if not warehouse and not raw_warehouse_id:
                return jsonify({'status': 'error', 'msg': '请选择仓库'}), 400
            # ID 优先解析为规范化仓库名（与 INV-AUDIT-005 写侧口径一致）
            wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
            if wh_err:
                return jsonify({'status': 'error', 'msg': wh_err}), 400
            warehouse = wh_obj.name
            order.warehouse = warehouse
            location = (data.get('location') or '').strip()
            if location_management_enabled() and not location:
                return jsonify({'status': 'error', 'msg': '请选择库位'}), 400
            order.location = location

        order.date = order_date
        department_id = str(data.get('department_id') or '').strip()
        if order.business_type in (None, '', '领料单', '生产出库'):
            resolved_id, error = _issue_department_id(department_id, order)
            if error:
                return api_error(error)
            order.department_id = resolved_id
        elif department_id in ('', 'None', 'null'):
            order.department_id = None
        else:
            try:
                department_id = int(department_id)
            except (TypeError, ValueError):
                department_id = None
            department = db.session.get(Department, department_id) if department_id else None
            order.department_id = department.id if department else None
        if is_purchase_return:
            if 'supplier_id' in data or 'customer' in data:
                supplier_obj, supplier_display, supplier_err = resolve_purchase_return_supplier(
                    data.get('supplier_id'), data.get('customer')
                )
                if supplier_err:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': supplier_err}), 400
                order.supplier_id = supplier_obj.id if supplier_obj else None
                order.customer = supplier_display or None
        else:
            customer = (data.get('customer') or '').strip()
            if linked_sales_outbound:
                source_customer = _sales_outbound_source_customer(order)
                if customer and customer != source_customer:
                    db.session.rollback()
                    return api_error('关联销售订单的出库单不能更改客户，请从原销售订单重新选单')
                customer = source_customer
            order.customer = customer or None
        order.picker = (data.get('picker') or '').strip() or None
        if not linked_sales_outbound:
            order.purpose = (data.get('purpose') or '').strip() or None
        # 合同编号/工程名称：领料单（含下推生成的草稿）允许修改
        order.contract_no = (data.get('contract_no') or '').strip() or None
        order.project_name = (data.get('project_name') or '').strip() or None
        order.remark = (data.get('remark') or '').strip()
        # P1-7 / D-01 / D-02 采购退货出库：草稿单头编辑时同步校验来源单、供应商与原仓一致。
        if is_purchase_return:
            has_src_fields = ('source_in_order_no' in data) or ('source_in_order_id' in data)
            src_io_no = (data.get('source_in_order_no') or '').strip()
            raw_src_io_id = data.get('source_in_order_id')
            if src_io_no:
                src_io = InOrder.query.filter_by(
                    order_no=src_io_no,
                    business_type='采购入库',
                    status='completed',
                ).first()
                if not src_io:
                    exists = InOrder.query.filter_by(order_no=src_io_no).first()
                    db.session.rollback()
                    if exists:
                        return jsonify({'status': 'error', 'msg':
                                        f'来源单据 {src_io_no} 不是已完成的采购入库单，不能作为退货来源'}), 400
                    return jsonify({'status': 'error', 'msg': f'来源采购入库单 {src_io_no} 不存在'}), 400
                order.source_in_order_id = src_io.id
                order.source_in_order_no = src_io.order_no
            elif raw_src_io_id not in (None, '', 'None', 'null'):
                try:
                    src_io = db.session.get(InOrder, int(raw_src_io_id))
                except (TypeError, ValueError):
                    src_io = None
                if not src_io:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '来源采购入库单不存在'}), 400
                if not (src_io.business_type == '采购入库' and src_io.status == 'completed'):
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg':
                                    f'来源单据 {src_io.order_no} 不是已完成的采购入库单，不能作为退货来源'}), 400
                order.source_in_order_id = src_io.id
                order.source_in_order_no = src_io.order_no
            elif has_src_fields:
                order.source_in_order_id = None
                order.source_in_order_no = None

            valid_ret, ret_err = purchase_return_remaining_check(order, check_requires_order=True)
            if not valid_ret:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': ret_err}), 400
        elif is_sale:
            valid, message = sales_outbound_remaining_check(order)
            if not valid:
                db.session.rollback()
                return api_error(message)

        try:
            db.session.commit()
            log_operation('编辑出库单', f'{order.business_type or "领料单"}：{order.order_no}', 'out_order', id)
            return jsonify({'status': 'success', 'msg': '保存成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'编辑出库单失败: {e}')
            return api_error('保存失败，请稍后重试')

    @app.route('/other_out_order/add')
    @app.route('/out_order/add')
    @require_role('warehouse', 'production')
    @login_required
    def out_order_add_page():
        from datetime import date, datetime
        from flask_login import current_user
        from app import (Customer, InOrder, Material, OutOrder, OutOrderItem, Supplier, Unit,
                         generate_order_no, get_active_warehouses,
                         get_default_warehouse, get_warehouse_stock_quantities_for_materials,
                         location_management_enabled, price_dimension_enabled, purchase_return_requires_order,
                         sales_outbound_requires_order,
                         serialize_customer, serialize_material_with_stock,
                         serialize_supplier, serialize_unit,
                         validate_inventory_warehouse)
        from sqlalchemy.orm import joinedload
        order_type = 'other_out' if request.path == '/other_out_order/add' else (request.args.get('type') or '').strip().lower()
        order_id = request.args.get('order_id', type=int)
        production_draft_only = current_user.role == 'production'
        if production_draft_only and (order_type or order_id is not None):
            abort(403, '生产账号只能新增普通领料草稿')
        # AUD-026：单据录入页加安全预载上限（500条），大库搜索走 /api/material/search，防止 HTML 膨胀数十 MB
        _mat_q = Material.query.options(joinedload(Material.unit))
        if not order_id:
            _mat_q = _mat_q.filter(Material.status != 'inactive')
        materials = _mat_q.order_by(Material.code.asc()).limit(500).all()
        units = Unit.query.all()
        order = None
        if order_id:
            order = OutOrder.query.options(
                joinedload(OutOrder.supplier),
                joinedload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit)
            ).get_or_404(order_id)
            if order.status != 'pending':
                abort(409, f'只有反提交后的草稿{_out_order_title(order.business_type)}可以编辑')
            if _active_outbound_allocations(order).first():
                return redirect(url_for('out_order_detail', id=order.id))
            _loaded_ids = {m.id for m in materials}
            for _it in (order.items or []):
                if _it.material and _it.material.id not in _loaded_ids:
                    materials.append(_it.material)
                    _loaded_ids.add(_it.material.id)
        is_sale_order = order.business_type == '销售出库' if order else order_type in ('sale', 'sales')
        sales_quantity_only = not price_dimension_enabled()
        is_other_out = order.business_type == '其他出库' if order else order_type in ('other', 'other_out')
        # P1-7 / D-05 采购退货出库：type=purchase_return 进入；使用供应商选择器并关联来源采购入库单。
        is_purchase_return = order.business_type == '采购退货出库' if order else order_type in ('purchase_return', 'return_out')
        # 按出库业务类型按需加载往来档案，避免销售出库页拉取无用全量供应商或领料单拉取全量客户/供应商
        customers = (
            Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all()
            if (is_sale_order or is_other_out) else []
        )
        suppliers = (
            Supplier.query.order_by(Supplier.code.asc(), Supplier.id.asc()).all()
            if is_purchase_return else []
        )
        departments = _out_order_departments(order)
        warehouses = get_active_warehouses()
        order_no = order.order_no if order else generate_order_no(
            'OO' if is_other_out else ('SO' if is_sale_order else ('PR' if is_purchase_return else 'OUT')))
        order_date = order.date.strftime('%Y-%m-%d') if order and order.date else datetime.now().strftime('%Y-%m-%d')
        # BUG-2026-10-17-015-F07：单据页库存按单据仓库口径；新增页用默认仓。
        # D-05：若新建采购退货 URL 带入 source_in_order_id，优先预填原入库单仓库和原供应商。
        prefill_source_in_id = str(order.source_in_order_id or '') if order else (request.args.get('source_in_order_id') or '').strip()
        prefill_source_in_no = order.source_in_order_no if order else (request.args.get('source_in_order_no') or '').strip()
        prefill_warehouse = (order.warehouse if order else request.args.get('warehouse')) or ''
        prefill_customer = order.customer if order else (request.args.get('customer') or '').strip()
        prefill_supplier_id = ''
        if is_purchase_return:
            if order:
                if order.supplier_id:
                    prefill_supplier_id = str(order.supplier_id)
                    if order.supplier:
                        prefill_customer = order.supplier.name
                elif order.customer:
                    matched_sup = next((s for s in suppliers if s.name == order.customer), None)
                    if matched_sup:
                        prefill_supplier_id = str(matched_sup.id)
            else:
                prefill_supplier_id = (request.args.get('supplier_id') or '').strip()
                if prefill_source_in_id.isdigit():
                    src_in = InOrder.query.options(joinedload(InOrder.supplier)).filter_by(
                        id=int(prefill_source_in_id), business_type='采购入库', status='completed'
                    ).first()
                    if src_in:
                        if not prefill_source_in_no:
                            prefill_source_in_no = src_in.order_no or ''
                        if not prefill_warehouse.strip() and src_in.warehouse:
                            prefill_warehouse = src_in.warehouse
                        if not prefill_supplier_id and src_in.supplier_id:
                            prefill_supplier_id = str(src_in.supplier_id)
                        if not prefill_customer and src_in.supplier:
                            prefill_customer = src_in.supplier.name
                if prefill_supplier_id.isdigit() and not prefill_customer:
                    matched_sup = next((s for s in suppliers if s.id == int(prefill_supplier_id)), None)
                    if matched_sup:
                        prefill_customer = matched_sup.name
        stock_warehouse = get_default_warehouse()
        if prefill_warehouse.strip():
            stock_warehouse, _wh_err = validate_inventory_warehouse(prefill_warehouse.strip())
            if stock_warehouse:
                prefill_warehouse = stock_warehouse.name
        stock_map = (
            get_warehouse_stock_quantities_for_materials(stock_warehouse, [m.id for m in materials])
            if stock_warehouse else None
        )
        entry_type = '其他出库' if is_other_out else ('销售出库' if is_sale_order else ('采购退货出库' if is_purchase_return else '领料单'))
        return_add_url, return_list_url = _OUT_ORDER_URLS[entry_type]
        return render_template('out_order_add.html',
                             materials=[
                                 serialize_material_with_stock(
                                     material, stock_warehouse, stock_map, quantity_only=sales_quantity_only,
                                 ) for material in materials
                             ],
                             units=[serialize_unit(unit) for unit in units],
                             customers=[serialize_customer(customer) for customer in customers],
                             suppliers=[serialize_supplier(supplier) for supplier in suppliers],
                             departments=departments,
                             warehouses=warehouses,
                             default_warehouse=get_default_warehouse(),
                             location_management_enabled=location_management_enabled(),
                             is_sale_order=is_sale_order,
                             is_other_out=is_other_out,
                             is_purchase_return=is_purchase_return,
                             production_draft_only=production_draft_only,
                             purchase_return_requires_order=purchase_return_requires_order(),
                             sales_outbound_requires_order=sales_outbound_requires_order(),
                             default_business_type=entry_type,
                             # BUG-MENU-2026-07-29-A1: ?type=sale 是"销售出库"业务（单号前缀 SO），
                             # 原本 page_title="新增销售单"会让用户误以为是新建销售订单，改为"新增销售出库单"
                             page_title=('编辑' if order else '新增') + _out_order_title(entry_type),
                             party_label='客户/领用单位' if is_other_out else ('客户名称' if is_sale_order else ('退货供应商' if is_purchase_return else '领料部门')),
                             return_list_url=return_list_url,
                             return_add_url=return_add_url,
                             prefill={
                                 'purchase_return_disposition': order.purchase_return_disposition if order else None,
                                 'warehouse': prefill_warehouse,
                                 'location': order.location if order else (request.args.get('location') or '').strip(),
                                 'purpose': order.purpose if order else (request.args.get('purpose') or '').strip(),
                                 'contract_id': str(order.contract_id or '') if order else (request.args.get('contract_id') or '').strip(),
                                 'contract_no': order.contract_no if order else (request.args.get('contract_no') or '').strip(),
                                 'project_name': order.project_name if order else (request.args.get('project_name') or '').strip(),
                                 'remark': order.remark if order else (request.args.get('remark') or '').strip(),
                                 'customer': prefill_customer,
                                 'supplier_id': prefill_supplier_id,
                                 'department_id': str(order.department_id or '') if order else (request.args.get('department_id') or '').strip(),
                                 'picker': order.picker if order else (request.args.get('picker') or '').strip(),
                                 'business_type': order.business_type if order else (request.args.get('business_type') or '').strip(),
                                 # P1-7：来源采购入库单号（由采购入库单页「采购退货」入口带入，可手工填写/修改）
                                 'source_in_order_no': prefill_source_in_no,
                                 'source_in_order_id': prefill_source_in_id,
                             },
                             order_id=order.id if order else None,
                             order_no=order_no,
                             order_date=order_date,
                             edit_items=[{
                                 'material_code': item.material.code,
                                 # P1-7：行级来源采购入库明细，编辑草稿时必须回填，
                                 # 否则重建明细后丢失来源关联，防超退闸形同虚设。
                                 'source_in_order_item_id': item.source_in_order_item_id,
                                 'source_sales_order_item_id': item.source_sales_order_item_id,
                                 'quantity': item.quantity,
                                 **({'out_order_item_id': item.id} if sales_quantity_only else {'price': item.price}),
                                 'contract_no': item.contract_no or '',
                                 'project_name': item.project_name or '',
                                 'remark': item.remark or '',
                             } for item in order.items] if order else [],
                             today=date.today())

    @app.route('/out_order/save-result')
    @require_role('warehouse', 'production')
    @login_required
    def out_order_save_result():
        from app import OutOrder
        return web_document_save_result('add_out_order', OutOrder)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/add', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_idempotent
    def add_out_order():
        from datetime import date
        from app import (Contract, Department, InOrder, InOrderItem, Material,
                         OutOrder, OutOrderItem, SalesOrder, api_error,
                         generate_order_no, get_default_warehouse, is_future_date,
                         location_management_enabled, log_operation,
                         parse_date_value, parse_float_value, price_dimension_enabled,
                         purchase_return_requires_order,
                         recalculate_order_total, resolve_item_contract,
                         round_to_2_decimals, validate_inventory_warehouse,
                         validate_purchase_return_quantity,
                         validate_sales_outbound_warehouse, validate_sales_warehouse)
        from flask_login import current_user
        try:
            payload = request.get_json(silent=True)
            data = payload if isinstance(payload, dict) else request.form
            order_id = data.get('order_id')
            business_type = (data.get('business_type') or '').strip()
            if current_user.role == 'production' and (
                    order_id not in (None, '', 'None', 'null') or business_type != '领料单'):
                return api_error('生产账号只能新增普通领料草稿', 403)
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
            if is_future_date(order_date):
                return jsonify({'status': 'error', 'msg': '出库日期不能晚于今天'}), 400
            if business_type in ('', '生产出库'):
                business_type = '领料单'
            if business_type not in ('领料单', '销售出库', '其他出库', '采购退货出库'):
                return api_error('出库业务类型无效，请重新选择')
            department_id = data.get('department_id')
            if department_id is None or str(department_id).strip().lower() in ('', 'none', 'null'):
                department_id = None
            customer = (data.get('customer') or '').strip()
            picker = (data.get('picker') or '').strip()
            warehouse = (data.get('warehouse') or '').strip()
            location = (data.get('location') or '').strip()
            has_purpose = 'purpose' in data
            purpose = (data.get('purpose') or '').strip()
            remark = (data.get('remark') or '').strip()
            contract_id = data.get('contract_id')
            contract_no = (data.get('contract_no') or '').strip()
            project_name = (data.get('project_name') or '').strip()

            sales_warehouse = None
            source_sales_order = None
            if business_type == '销售出库':
                sales_warehouse, warehouse_error = validate_sales_warehouse(
                    warehouse, data.get('warehouse_id')
                )
                if warehouse_error:
                    return jsonify({'status': 'error', 'msg': warehouse_error}), 400
                warehouse = sales_warehouse.name
                raw_src_so_id = data.get('source_sales_order_id')
                if not order_id and raw_src_so_id not in (None, '', 'None', 'null'):
                    try:
                        source_sales_order = db.session.get(SalesOrder, int(raw_src_so_id))
                    except (TypeError, ValueError):
                        source_sales_order = None
                    if not source_sales_order:
                        return jsonify({'status': 'error', 'msg': '来源销售订单不存在'}), 400
                    if source_sales_order.status == 'cancelled':
                        return jsonify({'status': 'error', 'msg': f'销售订单 {source_sales_order.order_no} 已取消，不能创建销售出库'}), 400
                    if source_sales_order.status == 'closed' or source_sales_order.shipment_status == 'closed':
                        return jsonify({'status': 'error', 'msg': f'销售订单 {source_sales_order.order_no} 已结案，不能创建销售出库'}), 400
                    if source_sales_order.status == 'draft':
                        return jsonify({'status': 'error', 'msg': f'销售订单 {source_sales_order.order_no} 尚未确认，请先确认后再出库'}), 400
                    if source_sales_order.warehouse_id and source_sales_order.warehouse_id != sales_warehouse.id:
                        return jsonify({'status': 'error', 'msg': '销售出库仓库必须与来源销售订单一致'}), 400
                    if source_sales_order.customer:
                        source_customer = source_sales_order.customer.name
                        if customer and customer != source_customer:
                            return api_error('销售出库客户必须与来源销售订单一致')
                        customer = source_customer
            else:
                # BUG-2026-08-02-002 修复：领料单/其他出库仓库是必填字段，与库位管理无关。
                # 未填写时优先自动带入默认仓库，无默认仓库则拒绝保存。
                # P1-6：同时收 warehouse_id（ID 优先）与 warehouse 名称（旧客户端兜底）。
                raw_warehouse_id = data.get('warehouse_id')
                if not warehouse and not raw_warehouse_id:
                    default_wh = get_default_warehouse()
                    if default_wh:
                        warehouse = default_wh.name
                if not warehouse and not raw_warehouse_id:
                    return jsonify({'status': 'error', 'msg': '请选择仓库'}), 400
                # INV-AUDIT-005：领料单/其他出库仓库必须存在且 active
                wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
                if wh_err:
                    return jsonify({'status': 'error', 'msg': wh_err}), 400
                warehouse = wh_obj.name

            # AGENTS.md 规则二：开启库位管理时，库位为必填项
            if location_management_enabled() and not location:
                return jsonify({'status': 'error', 'msg': '请选择库位'}), 400

            # 转换并校验非领料单 department_id
            if department_id and business_type != '领料单':
                raw_dept = str(department_id).strip()
                if not (raw_dept.isascii() and raw_dept.isdecimal() and len(raw_dept) <= 18):
                    return api_error('部门参数无效，请重新选择')
                dept_obj = db.session.get(Department, int(raw_dept))
                if not dept_obj or dept_obj.status not in ('active', '启用'):
                    return api_error('所选部门不存在或已停用，请重新选择')
                department_id = dept_obj.id

            # 安全解析并校验表头 contract_id
            resolved_contract_id = None
            if contract_id not in (None, '', 'None', 'null'):
                try:
                    cid_int = int(contract_id)
                except (TypeError, ValueError):
                    return api_error('合同ID格式不正确')
                contract_obj = db.session.get(Contract, cid_int)
                if not contract_obj:
                    return api_error('所选合同档案不存在，请重新选择')
                resolved_contract_id = contract_obj.id
                if not contract_no:
                    contract_no = contract_obj.contract_no or ''
                if not project_name:
                    project_name = contract_obj.project_name or ''

            # P1-7 / D-01 采购退货出库：用稳定 supplier_id 解析退货供应商；解析来源采购入库单。
            is_purchase_return = business_type == '采购退货出库'
            source_in_order = None
            resolved_supplier_id = None
            disposition = data.get('purchase_return_disposition')
            if is_purchase_return and disposition not in (None, '', 'replace', 'terminate'):
                return api_error('请选择有效的采购退货处理方式')
            if is_purchase_return:
                from services.purchase_return_validation import resolve_purchase_return_supplier
                supplier_obj, customer, supplier_err = resolve_purchase_return_supplier(
                    data.get('supplier_id'), customer
                )
                if supplier_err:
                    return jsonify({'status': 'error', 'msg': supplier_err}), 400
                resolved_supplier_id = supplier_obj.id if supplier_obj else None
                src_io_id = data.get('source_in_order_id')
                src_io_no = (data.get('source_in_order_no') or '').strip()
                # BUG-2026-09-22-010：两条解析路径（按 id / 按单号）都必须与选源接口
                # /api/purchase_in_order/selectable 同口径——只认
                # business_type=='采购入库' AND status=='completed' 的入库单。
                if src_io_id not in (None, '', 'None', 'null'):
                    try:
                        candidate = db.session.get(InOrder, int(src_io_id))
                    except (TypeError, ValueError):
                        candidate = None
                    if not candidate:
                        return jsonify({'status': 'error', 'msg': '来源采购入库单不存在'}), 400
                    if not (candidate.business_type == '采购入库' and candidate.status == 'completed'):
                        return jsonify({'status': 'error', 'msg':
                                        f'来源单据 {candidate.order_no} 不是已完成的采购入库单，'
                                        '不能作为退货来源'}), 400
                    source_in_order = candidate
                elif src_io_no:
                    source_in_order = InOrder.query.filter_by(
                        order_no=src_io_no,
                        business_type='采购入库',
                        status='completed',
                    ).first()
                    if not source_in_order:
                        exists = InOrder.query.filter_by(order_no=src_io_no).first()
                        if exists:
                            return jsonify({'status': 'error', 'msg':
                                            f'来源单据 {src_io_no} 不是已完成的采购入库单，'
                                            '不能作为退货来源'}), 400
                        return jsonify({'status': 'error', 'msg': f'来源采购入库单 {src_io_no} 不存在'}), 400

            if order_id:
                order = db.session.get(OutOrder, order_id)
                if not order:
                    return api_error(f'{_out_order_title(business_type)}不存在，请刷新后重试')
                order_no = order.order_no
                if order.status != 'pending':
                    return api_error(f'已完成的{_out_order_title(order.business_type)}不能修改')
                if any(item.sales_equipment_id for item in order.items):
                    return api_error('请从出库详情使用「编辑逐台出库」修改此单', 409)
                if _active_outbound_allocations(order).first():
                    return api_error(_PUSH_EDIT_MESSAGE, 409)
                if order.business_type == '销售出库' and business_type != order.business_type and (
                        order.source_sales_order_id or any(row.source_sales_order_item_id for row in order.items)
                        or '来源销售订单' in (order.purpose or '') or order.purpose == '选单生成销售出库'):
                    return api_error('有关联销售订单的出库单不能更改业务类型', 409)
                if business_type == '销售出库' and order.source_sales_order_id:
                    source_order = db.session.get(SalesOrder, order.source_sales_order_id)
                    if source_order and source_order.warehouse_id and source_order.warehouse_id != sales_warehouse.id:
                        return jsonify({'status': 'error', 'msg': '销售出库仓库必须与来源销售订单一致'}), 400
            else:
                order_no = generate_order_no({'销售出库': 'SO', '其他出库': 'OO', '采购退货出库': 'PR'}.get(business_type, 'OUT'))
                order = OutOrder.query.filter_by(order_no=order_no).first()
                if order:
                    if order.status != 'pending':
                        return api_error(f'{_out_order_title(business_type)}号已存在，不能重复保存')
                    db.session.rollback()
                    return api_error('出库单号已存在，不能覆盖原单据。请刷新新增页面后重试；编辑原单请从原单据打开。', 409)
                else:
                    order = OutOrder(
                        order_no=order_no,
                        status='pending',
                        operator_id=current_user.id,
                        source_sales_order_id=source_sales_order.id if source_sales_order else None,
                    )
            if business_type == '领料单':
                department_id, error = _issue_department_id(department_id, order)
                if error:
                    return api_error(error)
            db.session.add(order)
            db.session.flush()

            order.order_no = order_no
            order.date = order_date
            order.business_type = business_type
            order.department_id = department_id
            order.supplier_id = resolved_supplier_id if is_purchase_return else None
            if not is_purchase_return:
                order.purchase_return_disposition = None
            elif 'purchase_return_disposition' in data:
                order.purchase_return_disposition = disposition or None
            order.picker = picker or None
            order.warehouse = warehouse
            order.location = location
            linked_sales_outbound = _linked_sales_outbound(order)
            if order_id and linked_sales_outbound:
                original_customer = _sales_outbound_source_customer(order)
                if customer and customer != original_customer:
                    db.session.rollback()
                    return api_error('关联销售订单的出库单不能更改客户，请从原销售订单重新选单')
                customer = original_customer
            order.customer = customer
            if has_purpose and not linked_sales_outbound:
                order.purpose = purpose or None
            order.remark = remark
            order.contract_id = resolved_contract_id
            order.contract_no = contract_no or None
            order.project_name = project_name or None

            submitted_items = []
            if isinstance(payload, dict):
                submitted_items = payload.get('items', []) or []
            elif request.form.get('items'):
                try:
                    submitted_items = json.loads(request.form.get('items', '[]'))
                except json.JSONDecodeError:
                    submitted_items = []

            if not isinstance(submitted_items, list) or not submitted_items:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '出库单至少需要一条明细'}), 400

            sales_quantity_only = not price_dimension_enabled()
            original_rows = {row.id: row for row in order.items} if sales_quantity_only else {}
            if submitted_items:
                # SALES-AUDIT-005：编辑重建明细前，按 material_id 保留
                # source_sales_order_item_id 映射，否则重建后丢失来源关联，
                # sync_sales_order_shipment 无法按行级来源回写 shipped_quantity。
                existing_material_counts = Counter(item.material_id for item in order.items) if order_id else Counter()
                source_item_by_material = {}
                for existing_item in order.items:
                    source_item_by_material.setdefault(existing_item.material_id, set()).add(existing_item.source_sales_order_item_id)
                for existing_item in list(order.items):
                    db.session.delete(existing_item)
                db.session.flush()
            else:
                source_item_by_material = {}

            # P1-7 采购退货出库：收集本单关联到的来源采购入库单（用于单头聚合与开关联动）
            source_in_order_ids = set()

            for submitted_item in submitted_items:
                material_code = (submitted_item.get('code') or submitted_item.get('material_code') or '').strip()
                material = Material.query.filter_by(code=material_code).first()
                if not material:
                    db.session.rollback()
                    return api_error(f'物料 {material_code} 不存在')

                if material.status == 'inactive' and not existing_material_counts[material.id]:
                    db.session.rollback()
                    return api_error(f'物料 {material_code} 已停用，不能用于新单据')
                if material.status == 'inactive':
                    existing_material_counts[material.id] -= 1

                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, submitted_item.get('quantity'))
                except ValueError as error:
                    db.session.rollback()
                    return api_error(f'{material.code}：{error}')

                # SALES-AUDIT-005：优先用前端回传的来源，其次按 material_id 恢复
                candidates = source_item_by_material.get(material.id, set())
                preserved_source_id = submitted_item.get('source_sales_order_item_id')
                if preserved_source_id in ('', 'None', 'null'):
                    preserved_source_id = None
                elif preserved_source_id is not None:
                    try:
                        preserved_source_id = int(preserved_source_id)
                    except (TypeError, ValueError):
                        db.session.rollback()
                        return api_error('销售订单明细来源无效')
                if preserved_source_id and business_type != '销售出库':
                    db.session.rollback()
                    return api_error('只有销售出库可以关联销售订单明细')
                if (order.purpose == '选单生成销售出库' and not order.source_sales_order_id and preserved_source_id
                        and str(preserved_source_id) not in {str(sid) for sid in candidates if sid}):
                    db.session.rollback()
                    return api_error('销售来源不属于原选单明细，请从销售订单下推', 409)
                if not preserved_source_id and len(candidates) > 1:
                    db.session.rollback()
                    return api_error('同一物料有多条销售来源，请重新打开出库单并核对明细', 409)
                if not preserved_source_id:
                    preserved_source_id = next(iter(candidates), None)

                quantity = parse_float_value(submitted_item.get('quantity'), 0)
                if preserved_source_id:
                    if quantity != sales_quantity(quantity):
                        db.session.rollback()
                        return api_error('销售出库数量最多保留四位小数')
                else:
                    quantity = round_to_2_decimals(quantity)
                if quantity <= 0:
                    db.session.rollback()
                    return api_error(f'物料 {material_code} 的数量必须大于0')

                raw_price = submitted_item.get('price')
                if business_type == '销售出库' and not sales_quantity_only and 'out_order_item_id' in submitted_item:
                    db.session.rollback()
                    return api_error('价格显示设置已变化，请刷新出库单后重试', 409)
                if sales_quantity_only:
                    # 数量模式只回传行标识，由服务端恢复本单原物料价格。
                    raw_price = None
                    original_row_id = submitted_item.get('out_order_item_id')
                    if original_row_id is not None:
                        original_row = original_rows.get(original_row_id) if type(original_row_id) is int else None
                        if original_row is None:
                            db.session.rollback()
                            return api_error('出库明细已变化，请刷新后重试', 409)
                        if original_row.material_id == material.id:
                            raw_price = original_row.price if original_row.price is not None else 0
                    elif 'out_order_item_id' not in submitted_item:
                        # 兼容尚未传行标识的旧客户端，同物料同来源出现多个价格时要求刷新。
                        prices = {row.price or 0 for row in original_rows.values()
                                  if row.material_id == material.id
                                  and row.source_sales_order_item_id == preserved_source_id}
                        if len(prices) > 1:
                            db.session.rollback()
                            return api_error('同一物料有不同单价，请刷新出库单后重试', 409)
                        raw_price = next(iter(prices), None)
                if raw_price in (None, ''):
                    price = round_to_2_decimals(max(0.0, float(material.price or 0)))
                else:
                    try:
                        parsed_price = float(raw_price)
                    except (TypeError, ValueError):
                        db.session.rollback()
                        return api_error(f'物料 {material_code} 的单价格式不正确')
                    if not math.isfinite(parsed_price) or parsed_price < 0:
                        db.session.rollback()
                        return api_error(f'物料 {material_code} 的单价不能小于0')
                    price = round_to_2_decimals(parsed_price)
                # P1-7 / D-01 采购退货出库：来源采购入库行校验（表头来源单/来源行/物料一致与可退量）。
                source_in_order_item_id = None
                src_ii_id = submitted_item.get('source_in_order_item_id')
                source_ii = None
                if src_ii_id not in (None, '', 'None', 'null'):
                    if not is_purchase_return:
                        db.session.rollback()
                        return api_error(f'物料 {material.code} 仅采购退货出库单可关联采购入库来源')
                    try:
                        source_ii = db.session.get(InOrderItem, int(src_ii_id))
                    except (TypeError, ValueError):
                        source_ii = None
                    if not source_ii or source_ii.material_id != material.id or not source_ii.in_order:
                        db.session.rollback()
                        return api_error(f'采购入库来源明细无效：{material.code}')
                    if source_in_order is not None and source_ii.in_order_id != source_in_order.id:
                        db.session.rollback()
                        return api_error(
                            f'物料 {material.code} 的来源入库行不属于来源采购入库单 {source_in_order.order_no}，请重新选择'
                        )
                elif is_purchase_return and source_in_order is not None:
                    candidates = [ii for ii in source_in_order.items if ii.material_id == material.id]
                    if len(candidates) == 1:
                        source_ii = candidates[0]
                    elif len(candidates) == 0:
                        db.session.rollback()
                        return api_error(f'物料 {material.code} 不在来源采购入库单 {source_in_order.order_no} 中，不能退货')
                    else:
                        db.session.rollback()
                        return api_error(
                            f'来源采购入库单 {source_in_order.order_no} 存在多行物料 {material.code}，请明确选择对应的来源入库明细行'
                        )
                if source_ii is not None:
                    valid_ret, ret_msg = validate_purchase_return_quantity(source_ii, quantity, material.code)
                    if not valid_ret:
                        db.session.rollback()
                        return api_error(ret_msg)
                    source_in_order_item_id = source_ii.id
                    source_in_order_ids.add(source_ii.in_order_id)
                raw_line_cid = submitted_item.get('contract_id')
                if raw_line_cid not in (None, '', 'None', 'null'):
                    try:
                        line_cid = int(raw_line_cid)
                    except (TypeError, ValueError):
                        db.session.rollback()
                        return api_error('合同ID格式不正确')
                else:
                    line_cid = None
                item_cid, item_cno, item_pname = resolve_item_contract(
                    order,
                    user_contract_no=submitted_item.get('contract_no'),
                    user_project_name=submitted_item.get('project_name'),
                    user_contract_id=line_cid,
                )
                if preserved_source_id:
                    from app import SalesOrderItem
                    source_line = db.session.get(SalesOrderItem, preserved_source_id)
                    if not source_line or source_line.material_id != material.id:
                        db.session.rollback()
                        return api_error('原销售订单明细与出库物料不一致，请刷新核对')
                    basis = source_line if source_line.contract_no or source_line.contract_id else source_line.sales_order
                    if basis and (basis.contract_no or basis.contract_id):
                        if ((line_cid and line_cid != basis.contract_id)
                                or (submitted_item.get('contract_no') and
                                    str(submitted_item['contract_no']).strip() != basis.contract_no)
                                or (submitted_item.get('project_name') and
                                    str(submitted_item['project_name']).strip() != basis.project_name)
                                or (resolved_contract_id and resolved_contract_id != basis.contract_id)
                                or (contract_no and contract_no != basis.contract_no)):
                            db.session.rollback()
                            return api_error('出库合同与原销售明细不一致，请按原销售订单核对')
                        item_cid, item_cno, item_pname = basis.contract_id, basis.contract_no, basis.project_name
                db.session.add(OutOrderItem(
                    out_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                    remark=(submitted_item.get('remark') or '').strip() or None,
                    contract_id=item_cid,
                    contract_no=item_cno,
                    project_name=item_pname,
                    source_sales_order_item_id=preserved_source_id,
                    source_in_order_item_id=source_in_order_item_id,
                ))

            recalculate_order_total(order)
            # P1-7 / D-01 / D-02 采购退货出库：先写入单头来源聚合，再执行统一整单全要素校验。
            if is_purchase_return:
                if source_in_order_ids and len(source_in_order_ids) == 1:
                    src_io = db.session.get(InOrder, next(iter(source_in_order_ids)))
                    if src_io:
                        order.source_in_order_id = src_io.id
                        order.source_in_order_no = src_io.order_no
                elif source_in_order is not None:
                    order.source_in_order_id = source_in_order.id
                    order.source_in_order_no = source_in_order.order_no
                else:
                    order.source_in_order_id = None
                    order.source_in_order_no = None
            # Aggregate all current rows by their actual source line before saving.
            from app import sales_outbound_remaining_check, purchase_return_remaining_check
            db.session.flush()
            db.session.expire(order, ['items'])
            if is_purchase_return:
                valid, message = purchase_return_remaining_check(order, check_requires_order=True)
                if not valid:
                    db.session.rollback()
                    return api_error(message)
                if order.purchase_return_disposition == 'replace':
                    from services.purchase_fulfillment import purchase_return_sources
                    try:
                        purchase_return_sources(order)
                    except ValueError as error:
                        db.session.rollback()
                        return api_error(str(error))
            elif business_type == '销售出库':
                warehouse, warehouse_error = validate_sales_outbound_warehouse(order)
                if not warehouse:
                    db.session.rollback()
                    return api_error(warehouse_error)
                valid, message = sales_outbound_remaining_check(order)
                if not valid:
                    db.session.rollback()
                    return api_error(message)
            if not order_id and business_type == '领料单':
                db.session.flush()
                db.session.expire(order, ['items'])
                duplicates = new_document_duplicate_warnings(order, OutOrder)
                if duplicates and not duplicate_warnings_confirmed(duplicates, data):
                    db.session.rollback()
                    return jsonify(status='warning', code='DUPLICATE_DOCUMENT',
                                   msg='发现内容相同的单据，请先核对', anomalies=duplicates)

            try:
                db.session.flush()
                result = {
                    'status': 'success', 'msg': '保存成功', 'id': order.id, 'order_no': order.order_no,
                    'return_add_url': _OUT_ORDER_URLS.get(order.business_type, _OUT_ORDER_URLS['领料单'])[0],
                }
                if (request.get_json(silent=True) or {}).get('save_and_complete') is True:
                    from services.web_document_idempotency import _post_saved_stock
                    return _post_saved_stock(order, result, 'complete_out_order')
                stage_document_response(result, stock_family='out_order', stock_document=order)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '保存失败，请稍后重试'}), 500

            log_operation(f'保存{order.business_type or "领料单"}', f'出库单：{order_no}', 'out_order', order.id)
            app.logger.info(f'{_out_order_title(order.business_type)}创建成功：{order.order_no}')
            return jsonify(result)
        except Exception as e:
            db.session.rollback()
            app.logger.exception(f'保存出库单失败: {e}')
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/<int:id>/item/add', methods=['POST'])
    @app.route('/out_order/<int:id>/add_item', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def add_out_order_item(id):
        from app import (_acquire_order_write_lock, Material, OutOrder, OutOrderItem, api_error,
                         log_operation, parse_float_value, price_dimension_enabled, recalculate_order_total,
                         resolve_item_contract, round_to_2_decimals)
        order = OutOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error(f'只有待处理的{_out_order_title(order.business_type)}可以添加明细')
        locked, ok = _acquire_order_write_lock(OutOrder, id, 'pending')
        if not ok:
            return api_error('出库单状态已变更，请刷新后重试', 409)
        order = locked

        def fail(message, code=400):
            db.session.rollback()
            return api_error(message, code)

        if _active_outbound_allocations(order).first():
            return fail(_PUSH_EDIT_MESSAGE, 409)
        # BUG-2026-09-22-007：采购退货出库单的明细必须带「来源采购入库行」，
        # 本接口是单行裸加（只收物料+数量，无 source_in_order_item_id），
        # 加出来的行**无来源 → 防超退闸整行跳过 → 可无限退货**，直接击穿
        # P1-7 的整单真闸。故采购退货模式一律拒绝，指引用整单编辑页维护行级来源。
        if order.business_type == '采购退货出库':
            return fail('采购退货出库单的明细必须关联来源采购入库行，'
                        '请使用编辑页维护退货明细')
        # PC-P1-04 / BUG-2026-11-26-009：销售出库开启强制来源或已关联销售订单时，禁止裸新增无来源明细
        if order.business_type == '销售出库':
            from app import sales_outbound_requires_order
            if (
                    sales_outbound_requires_order()
                    or order.source_sales_order_id
                    or (order.purpose or '').strip() == '选单生成销售出库'
                    or (order.purpose or '').strip().startswith('来源销售订单 ')
                    or any(item.source_sales_order_item_id for item in order.items)
            ):
                return fail('销售出库单不能直接追加无来源明细，请从原销售订单重新下推或使用编辑页维护')

        material_code = (request.form.get('material_code') or request.form.get('code') or '').strip()
        if not material_code:
            return fail('请选择物料后再添加')

        material = Material.query.filter_by(code=material_code).first()
        if not material:
            return fail(f'物料 {material_code} 不存在')

        if material.status == 'inactive':
            return fail(f'物料 {material_code} 已停用，不能新增明细')

        from services.device_quantities import check_device_quantity
        try:
            check_device_quantity(material, request.form.get('quantity'))
        except ValueError as error:
            return fail(str(error))
        quantity = round_to_2_decimals(parse_float_value(request.form.get('quantity'), 0))
        if quantity <= 0:
            return fail('数量必须大于0')

        raw_price = request.form.get('price')
        if order.business_type == '销售出库' and not price_dimension_enabled():
            raw_price = None
            if 'copy_source_item_id' in request.form:
                source_id = request.form.get('copy_source_item_id', type=int)
                source = next((line for line in order.items if line.id == source_id and line.material_id == material.id), None)
                if source is None:
                    return fail('原明细已变更，请刷新后重新复制', 409)
                raw_price = source.price if source.price is not None else 0
        if raw_price in (None, ''):
            price = round_to_2_decimals(max(0.0, float(material.price or 0)))
        else:
            try:
                parsed_price = float(raw_price)
            except (TypeError, ValueError):
                return fail('单价必须是数字')
            if not math.isfinite(parsed_price) or parsed_price < 0:
                return fail('单价不能小于0')
            price = round_to_2_decimals(parsed_price)

        # BUG-2026-09-18-013：出库明细也带合同归属。领料单没有「来源销售行」这一层，
        # 因此按「用户本行输入 > 表头」解析；出库侧本就不合并同物料，本次只补字段。
        item_contract_id, item_contract_no, item_project_name = resolve_item_contract(
            order,
            user_contract_no=request.form.get('contract_no'),
            user_project_name=request.form.get('project_name'),
            user_contract_id=request.form.get('contract_id'),
        )

        try:
            item = OutOrderItem(
                out_order_id=id,
                material_id=material.id,
                quantity=quantity,
                price=price,
                amount=round_money_product(quantity, price),
                contract_id=item_contract_id,
                contract_no=item_contract_no,
                project_name=item_project_name,
                remark=(request.form.get('remark') or '').strip() or None
            )
            db.session.add(item)
            recalculate_order_total(order)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败'}), 500
            log_operation('添加出库明细', f'出库单 {order.order_no} 添加物料 {material.code} × {quantity}', 'out_order', id)
            return jsonify({'status': 'success', 'msg': '明细添加成功', 'item_id': item.id})
        except Exception as e:
            db.session.rollback()
            return api_error('明细添加失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/<int:id>/delete_item/<int:item_id>', methods=['POST'])
    @app.route('/out_order/<int:id>/item/<int:item_id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_out_order_item(id, item_id):
        from app import (_acquire_order_write_lock, OutOrder, OutOrderItem, api_error,
                         log_operation, recalculate_order_total)
        order = OutOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error(f'只有待处理的{_out_order_title(order.business_type)}可以删除明细')
        locked, ok = _acquire_order_write_lock(OutOrder, id, 'pending')
        if not ok:
            return api_error('出库单状态已变更，请刷新后重试', 409)
        order = locked
        if any(row.sales_equipment_id for row in order.items):
            db.session.rollback()
            return api_error('请通过「编辑逐台出库」取消本台设备', 409)
        if _active_outbound_allocations(order).first():
            db.session.rollback()
            return api_error(_PUSH_EDIT_MESSAGE, 409)

        item = db.session.get(OutOrderItem, item_id)
        if item is None:
            db.session.rollback()
            abort(404)
        if item.out_order_id != id:
            db.session.rollback()
            return api_error(f'明细不属于当前{_out_order_title(order.business_type)}')

        try:
            del_code = item.material.code if item.material else str(item.material_id)
            db.session.delete(item)
            recalculate_order_total(order)
            db.session.commit()
            log_operation('删除出库明细', f'出库单 {order.order_no} 删除物料 {del_code}', 'out_order', id)
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/item/update', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def update_out_order_item():
        from app import (_acquire_order_write_lock, InOrderItem, Material, OutOrder, OutOrderItem, api_error,
                         log_operation, purchase_return_remaining_check,
                         purchase_return_requires_order, recalculate_order_total, round_to_2_decimals,
                         sales_outbound_remaining_check, validate_purchase_return_quantity)
        item_id = request.form.get('id', type=int)
        if not item_id:
            return api_error('缺少明细ID')

        item = OutOrderItem.query.get_or_404(item_id)
        order = item.out_order
        if getattr(item, 'sales_equipment_id', None):
            return api_error('请通过「编辑逐台出库」修改此设备', 409)
        if order.status != 'pending':
            return api_error(f'只有待处理的{_out_order_title(order.business_type)}可以修改明细')
        locked, ok = _acquire_order_write_lock(OutOrder, item.out_order_id, 'pending')
        if not ok:
            return api_error('出库单状态已变更，请刷新后重试', 409)
        order = locked
        item = db.session.get(OutOrderItem, item_id)
        if item is None:
            db.session.rollback()
            abort(404)

        def fail(message, code=400):
            db.session.rollback()
            return api_error(message, code)

        if _active_outbound_allocations(order).first():
            return fail(_PUSH_EDIT_MESSAGE, 409)

        material_code = (request.form.get('code') or '').strip()
        if material_code:
            material = Material.query.filter_by(code=material_code).first()
            if not material:
                return fail(f'物料 {material_code} 不存在')
            if material.status == 'inactive':
                return fail(f'物料 {material_code} 已停用，不能修改为停用物料')
            if (item.source_sales_order_item_id or item.source_in_order_item_id) and material.id != item.material_id:
                return fail('已关联来源单据的明细不能更换物料，请使用整单编辑页维护')
            item.material_id = material.id

        raw_quantity = request.form.get('quantity')
        if raw_quantity in (None, ''):
            quantity = (sales_quantity if item.source_sales_order_item_id else round_to_2_decimals)(item.quantity or 0)
        else:
            from services.device_quantities import check_device_quantity
            try:
                check_device_quantity(material if material_code else item.material, raw_quantity, serialized=bool(item.box_no))
            except ValueError as error:
                return fail(str(error))
            try:
                parsed_quantity = float(raw_quantity)
            except (TypeError, ValueError):
                return fail('数量必须是数字')
            if not math.isfinite(parsed_quantity) or parsed_quantity <= 0:
                return fail('数量必须大于0')
            if item.source_sales_order_item_id and parsed_quantity != sales_quantity(parsed_quantity):
                return fail('销售出库数量最多保留四位小数')
            quantity = parsed_quantity if item.source_sales_order_item_id else round_to_2_decimals(parsed_quantity)
        if quantity <= 0:
            return fail('数量必须大于0')

        raw_price = request.form.get('price')
        if raw_price in (None, ''):
            price = round_to_2_decimals(max(0.0, float(item.price or 0)))
        else:
            try:
                parsed_price = float(raw_price)
            except (TypeError, ValueError):
                return fail('单价必须是数字')
            if not math.isfinite(parsed_price) or parsed_price < 0:
                return fail('单价不能小于0')
            price = round_to_2_decimals(parsed_price)

        # BUG-2026-09-22-007：采购退货出库单有来源的明细改数量必须复校可退量。
        # 本接口是明细表内联改量（ExcelTable autoSave / 行内编辑），此前只校验
        # 「>0」就落库，等价于给「保存时限额校验」开了后门：草稿保存后把数量
        # 改大即可超退（保存校验不会重跑），只能靠完成时的整单闸兜底——而
        # 批量完成此前正是第二个后门（BUG-2026-09-22-005）。此处补上同口径
        # 行级校验，让限额改不动，而不是等完成时才发现。
        if order.business_type == '采购退货出库':
            if not item.source_in_order_item_id:
                if purchase_return_requires_order() or order.source_in_order_id or any(
                    row.source_in_order_item_id for row in order.items
                ):
                    return fail('采购退货出库明细必须关联来源采购入库行，'
                                '当前行无来源，无法修改数量')
            else:
                source_item = db.session.get(InOrderItem, item.source_in_order_item_id)
                if not source_item:
                    return fail('来源采购入库明细不存在，请重新关联来源')
                qty_ok, qty_msg = validate_purchase_return_quantity(
                    source_item, quantity + sum((row.quantity or 0) for row in order.items
                        if row.id != item.id and row.source_in_order_item_id == item.source_in_order_item_id),
                    item.material.code if item.material else str(item.material_id))
                if not qty_ok:
                    return fail(qty_msg)

        try:
            item.quantity = quantity
            item.price = price
            item.amount = round_money_product(quantity, price)
            if 'remark' in request.form:
                item.remark = (request.form.get('remark') or '').strip() or None
            if order.business_type == '销售出库':
                db.session.flush()
                db.session.expire(order, ['items'])
                remaining_ok, remaining_msg = sales_outbound_remaining_check(order)
                if not remaining_ok:
                    return fail(remaining_msg)
            elif order.business_type == '采购退货出库':
                db.session.flush()
                db.session.expire(order, ['items'])
                remaining_ok, remaining_msg = purchase_return_remaining_check(order, check_requires_order=True)
                if not remaining_ok:
                    return fail(remaining_msg)
            recalculate_order_total(order)
            db.session.commit()
            log_operation('编辑出库明细', f'出库单 {order.order_no} 明细#{item_id} 数量={quantity}', 'out_order', order.id)
            return jsonify({'status': 'success', 'msg': '保存成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/<int:id>/check_anomalies', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def check_out_order_anomalies(id):
        """检查出库单异常，返回异常列表供前端确认。"""
        from app import (OutOrder, _ai_call_llm_chat, _ai_llm_configured,
                         _check_out_order_anomalies, api_error)
        order = OutOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error('该出库单已提交，不能检查异常')

        anomalies = _check_out_order_anomalies(order)

        # 如果有异常且启用了AI，添加AI原因分析
        if anomalies and _ai_llm_configured():
            for anomaly in anomalies:
                # 生成AI分析提示（FEAT-2026-10-03-001：异常检测仅保留重复单据，
                # anomaly 只有 type/material/msg 等通用键；原 current/average/
                # deviation 三键仅偏离类异常才有，重复单据直接索引会 KeyError）
                prompt = f"作为仓库管理专家，请分析以下出库异常情况并给出简短建议（50字内）：\n"
                prompt += f"异常类型：{anomaly['type']}\n"
                prompt += f"物料：{anomaly['material']}\n"
                prompt += f"提示：{anomaly['msg']}\n"
                prompt += f"可能原因和建议："

                try:
                    ai_suggestion = _ai_call_llm_chat(prompt)
                    if ai_suggestion:
                        anomaly['ai_suggestion'] = ai_suggestion.strip()
                except Exception as e:
                    app.logger.warning(f'AI异常分析失败: {e}')

        return jsonify({
            'status': 'success',
            'anomalies': anomalies,
            'has_anomalies': len(anomalies) > 0
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/<int:id>/complete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def complete_out_order(id):
        from app import (OutOrder, Warehouse, _acquire_order_write_lock,
                         _check_out_order_anomalies, allow_negative_stock,
                         api_error, assert_warehouse_active,
                         get_default_warehouse, get_warehouse_stock_quantities,
                         is_future_date, location_management_enabled,
                         log_operation, normalize_stock_quantity,
                         recalculate_order_total,
                         sales_outbound_remaining_check,
                         purchase_return_remaining_check,
                         sync_sales_order_shipment,
                         validate_sales_outbound_warehouse)
        # P2-3 收敛：库存三账（总账+流水+库位账）写入唯一入口。
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta
        from sqlalchemy.orm import selectinload
        order = OutOrder.query.get_or_404(id)
        if order.status != 'pending':
            return jsonify(status='error', code='DOCUMENT_STATE_CHANGED', msg=f'该{_out_order_title(order.business_type)}已提交，不能重复操作'), 400
        if is_future_date(order.date):
            return jsonify({'status': 'error', 'msg': '出库日期不能晚于今天，请先修改单据日期'}), 400
        if not order.items:
            return api_error('请至少添加一条出库明细' if order.business_type == '销售出库' else '请至少添加一条领料明细')
        if order.business_type == '销售出库':
            _, warehouse_error = validate_sales_outbound_warehouse(order)
            if warehouse_error:
                return jsonify({'status': 'error', 'msg': warehouse_error}), 400
        # BUG-2026-08-02-003 修复：仓库是出库单必填字段，与库位管理是否启用无关。
        # 存量未填仓库的 pending 单据完成时，先自动带入默认仓库，无默认仓库才拒绝。
        # 注意：此处只做读校验（fast-path），不修改 order.warehouse。
        # 因为下方 _acquire_order_write_lock 在 SQLite 分支会 db.session.rollback()，
        # 锁前的修改会被丢弃。实际赋值放到加锁后完成，保证 commit 时仓库已落库。
        if not order.warehouse and not get_default_warehouse():
            return api_error('请选择仓库')

        # 异常检测（force=true时跳过）
        force_submit = request.args.get('force', '').lower() in ('true', '1', 'yes')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发重复扣库存
            locked, ok = _acquire_order_write_lock(OutOrder, id, 'pending', selectinload(OutOrder.items))
            if not ok:
                return jsonify(status='error', code='DOCUMENT_STATE_CHANGED', msg=f'该{_out_order_title(order.business_type)}已提交，不能重复操作'), 400
            order = locked
            if not force_submit:
                anomalies = _check_out_order_anomalies(order)
                payload = request.get_json(silent=True)
                force_submit = duplicate_warnings_confirmed(anomalies, payload if isinstance(payload, dict) else {})
                if anomalies and not force_submit:
                    db.session.rollback()
                    return jsonify(status='warning', msg='检测到异常，请确认是否继续提交',
                                   anomalies=anomalies, order_status='pending')
            audit_checkpoint = stock_document_audit_checkpoint(order)
            if not order.items:
                db.session.rollback()
                return api_error('请至少添加一条出库明细' if order.business_type == '销售出库' else '请至少添加一条领料明细')
            # 加锁后再做仓库赋值与必填校验，避免锁前修改被 rollback 丢弃。
            if not order.warehouse:
                default_wh = get_default_warehouse()
                if default_wh:
                    order.warehouse = default_wh.name
            if not order.warehouse:
                db.session.rollback()
                return api_error('请选择仓库')
            # BUG-2026-08-16-021：完成前复核仓库 active（销售出库走专属校验，其余走通用断言）
            if order.business_type != '销售出库':
                wh_ok, wh_err = assert_warehouse_active(order.warehouse, allow_empty=False)
                if not wh_ok:
                    db.session.rollback()
                    return api_error(wh_err or '仓库已停用，请先切换有效仓库')
            # SALES-AUDIT-008：草稿保存后仓库可能被停用，完成前必须复核
            # active 状态（对照 PUR-AUDIT-003 的 in_order.py:1389 修复模式）。
            if order.business_type == '销售出库':
                wh_ok, wh_err = validate_sales_outbound_warehouse(order)
                if not wh_ok:
                    db.session.rollback()
                    return api_error(wh_err or '仓库已停用，请先切换有效仓库')
            # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
            if location_management_enabled() and not (order.location or '').strip():
                db.session.rollback()
                return api_error('库位管理已启用，请选择库位')
            # P2-3 收敛：use_location 判定下沉到 apply_stock_delta 内部。
            # SALES-AUDIT-006：完成前校验每条有来源的明细数量不超过销售订单行
            # 未发货数量，防止"生成小数量草稿→编辑改大→完成"超量出库。
            if order.business_type == '销售出库':
                remaining_ok, remaining_err = sales_outbound_remaining_check(order)
                if not remaining_ok:
                    db.session.rollback()
                    return api_error(remaining_err or '出库数量超过销售订单未发货数量')
            # P1-7 / D-01 / D-02 采购退货出库：完成前整单全要素校验（加锁后调用，含开关重检）。
            if order.business_type == '采购退货出库':
                remaining_ok, remaining_err = purchase_return_remaining_check(order, check_requires_order=True)
                if not remaining_ok:
                    db.session.rollback()
                    return api_error(remaining_err or '退货数量超过采购入库单可退数量')
                from services.purchase_fulfillment import apply_purchase_return_reservations
                error = apply_purchase_return_reservations(order)
                if error:
                    db.session.rollback()
                    return api_error(error)
            stock_error = _out_order_stock_error(order)
            if stock_error:
                db.session.rollback()
                return api_error(stock_error)
            for item in order.items:
                if not item.material_id:
                    continue
                material_code = item.material.code if item.material else str(item.material_id)
                # P2-3 收敛：总账+流水+库位账经单点入口，delta 取负（出库）。
                # 原 deduct_location_inventory_atomic 与入口内部 update_location_inventory
                # 同参同仓（仓库 id 由入口统一解析，失败语义一致）。
                ok, err = apply_stock_delta(
                    item.material, -(item.quantity or 0),
                    transaction_type='out',
                    reference_type='out_order',
                    reference_id=order.id,
                    warehouse=order.warehouse,
                    location=order.location,
                )
                if not ok:
                    db.session.rollback()
                    return api_error(err or f'物料 {material_code} 库存不足')
            order.status = 'completed'
            sync_sales_order_shipment(order, quantity_sign=1)
            if order.business_type == '采购退货出库':
                from services.report_detail_summary import sync_purchase_orders_for_return_out_order
                sync_purchase_orders_for_return_out_order(order)
            recalculate_order_total(order)
            audit_reason = '完成出库单'
            if force_submit:
                ignored_dups = [a.get('existing_order') for a in _check_out_order_anomalies(order) if a.get('existing_order')]
                if ignored_dups:
                    audit_reason = f'完成出库单（人工确认忽略疑似重复提醒：{"、".join(ignored_dups[:3])}）'
            stage_stock_document_snapshot(
                order, deleting=False, operation='complete_out_order',
                checkpoint=audit_checkpoint, reason=audit_reason,
            )
            db.session.commit()
            log_operation(f'完成{order.business_type or "领料单"}', f'出库单：{order.order_no}', 'out_order', id)
            app.logger.info(f'{_out_order_title(order.business_type)}完成：{order.order_no}')
            return jsonify({'status': 'success', 'msg': '提交成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'出库单完成失败：{e}')
            return api_error('提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/<int:id>/revert', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def revert_out_order(id):
        from app import (OutOrder, _acquire_order_write_lock,
                         api_error,
                         log_operation, recalculate_order_total,
                         sync_sales_order_shipment)
        # P2-3 收敛：反提交经同一入口，delta 取正与 complete 严格对称。
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta, _reverse_recorded_order_stock
        from sqlalchemy.orm import selectinload
        order = OutOrder.query.get_or_404(id)
        if order.status != 'completed':
            return api_error(f'只有已完成的{_out_order_title(order.business_type)}可以反提交')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发反提交导致库存重复恢复
            locked, ok = _acquire_order_write_lock(OutOrder, id, 'completed', selectinload(OutOrder.items))
            if not ok:
                return api_error(f'该{_out_order_title(order.business_type)}已反提交，不能重复操作')
            order = locked
            audit_checkpoint = stock_document_audit_checkpoint(order)
            if order.business_type == '采购退货出库':
                from services.purchase_fulfillment import apply_purchase_return_reservations
                error = apply_purchase_return_reservations(order, reverse=True)
                if error:
                    db.session.rollback()
                    return api_error(error)
            from services.document_return_guard import sales_outbound_revert_check
            valid, message = sales_outbound_revert_check(order)
            if not valid:
                db.session.rollback()
                return api_error(message)
            recorded_result = _reverse_recorded_order_stock(order)
            if recorded_result is not None and not recorded_result[0]:
                db.session.rollback()
                return api_error(recorded_result[1])
            if recorded_result is None:
                for item in order.items:
                    if not item.material or (item.quantity or 0) <= 0:
                        continue
                    # P2-3 收敛：库存还原经单点入口（库位还原由入口内部完成）。
                    ok, err = apply_stock_delta(
                        item.material, item.quantity or 0,
                        transaction_type='revert_out',
                        reference_type='out_order',
                        reference_id=order.id,
                        warehouse=order.warehouse,
                        location=order.location,
                    )
                    if not ok:
                        db.session.rollback()
                        return api_error(err or '库存恢复失败')
            order.status = 'pending'
            try:
                from models.documents import OutboundConfirmToken
            except ModuleNotFoundError:
                OutboundConfirmToken = globals().get('OutboundConfirmToken')
            if OutboundConfirmToken is not None:
                OutboundConfirmToken.query.filter_by(
                    out_order_id=order.id,
                    status='confirmed',
                ).update({'status': 'reverted'}, synchronize_session=False)
            sync_sales_order_shipment(order, quantity_sign=-1)
            if order.business_type == '采购退货出库':
                from services.report_detail_summary import sync_purchase_orders_for_return_out_order
                sync_purchase_orders_for_return_out_order(order)
            recalculate_order_total(order)
            stage_stock_document_snapshot(
                order, deleting=False, operation='revert_out_order',
                checkpoint=audit_checkpoint, reason='反提交出库单',
            )
            db.session.commit()
            log_operation(f'反提交{order.business_type or "领料单"}', f'出库单：{order.order_no}', 'out_order', id)
            return jsonify({'status': 'success', 'msg': '操作完成'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/<int:id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_out_order(id):
        from services.draft_stock_guard import DraftStockConflict
        from app import (OutOrder, StockTransaction, _acquire_order_write_lock,
                         _release_document_push_lines, api_error,
                         log_operation)
        from sqlalchemy.orm import selectinload
        order = OutOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error(f'只有待处理的{_out_order_title(order.business_type)}可以删除')

        try:
            # 重新锁定并校验草稿状态，防止并发完成后仍被物理删除。
            locked, ok = _acquire_order_write_lock(OutOrder, id, 'pending', [
                selectinload(OutOrder.items),
            ])
            if not ok:
                return jsonify({'status': 'error', 'msg': f'该{_out_order_title(order.business_type)}状态已变更；已完成单请先反提交后再删除'}), 409
            order = locked
            if order.business_type == '销售出库':
                from services.sales_returns import returned_by_shipment
                if returned_by_shipment(order.id, reserve_pending=True):
                    db.session.rollback()
                    return api_error('该销售出库存在关联退货，请先核对退货单')
            from services.document_stock_audit import stage_stock_document_snapshot
            stage_stock_document_snapshot(order, deleting=True)

            _release_document_push_lines(
                'sales_out' if order.business_type == '销售出库' else ('other_out' if order.business_type == '其他出库' else 'requisition'),
                order.id, f'目标草稿 {order.order_no} 已删除'
            )
            for item in list(order.items):
                db.session.delete(item)
            # BUG-2026-09-10-001：已反提交的单据可物理删除；同步清理完成与反提交
            # 产生的库存流水，避免库存台账保留指向已删除领料单的悬挂引用
            # （与 delete_in_order 对齐）。
            StockTransaction.query.filter_by(
                reference_type='out_order', reference_id=order.id
            ).delete(synchronize_session=False)
            try:
                from document_evidence import DocumentEvidence
            except ModuleNotFoundError:
                DocumentEvidence = globals().get('DocumentEvidence')
            try:
                from models.documents import OutboundConfirmToken, PickerDeviceBinding
            except ModuleNotFoundError:
                OutboundConfirmToken = globals().get('OutboundConfirmToken')
                PickerDeviceBinding = globals().get('PickerDeviceBinding')
            if DocumentEvidence is not None:
                DocumentEvidence.query.filter_by(out_order_id=order.id).delete(synchronize_session=False)
            if PickerDeviceBinding is not None:
                PickerDeviceBinding.query.filter_by(first_bound_order_id=order.id).update(
                    {'first_bound_order_id': None}, synchronize_session=False
                )
            if OutboundConfirmToken is not None:
                OutboundConfirmToken.query.filter_by(out_order_id=order.id).delete(synchronize_session=False)
            db.session.delete(order)
            deleted_at = datetime.now()
            db.session.commit()
            log_operation(f'删除{order.business_type or "领料单"}', f'出库单：{order.order_no}', 'out_order', id, occurred_at=deleted_at)
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except DraftStockConflict as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except Exception as e:
            db.session.rollback()
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/batch_delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_delete_out_order():
        from services.draft_stock_guard import DraftStockConflict
        from app import (OutOrder, StockTransaction, _acquire_order_write_lock,
                         _release_document_push_lines, api_error,
                         log_operation)
        from sqlalchemy.orm import joinedload, selectinload
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的出库单')
        if len(ids) > 100:
            return jsonify({'status': 'error', 'msg': '单次批量操作不能超过 100 条，请分批处理'}), 400

        orders = OutOrder.query.options(joinedload(OutOrder.items)).filter(OutOrder.id.in_(ids)).all()
        label = _batch_out_order_title(orders)
        blocked = [order.order_no for order in orders if order.status != 'pending']
        if blocked:
            return api_error(f'以下{label}已完成，不能删除：' + ', '.join(blocked))

        deleted_count = 0
        skipped = []
        # 逐条加写锁并独立提交，单点失败仅回滚自身，不影响其余单据。
        for order in list(orders):
            order_id = order.id
            order_no = order.order_no
            try:
                # 重新加锁并校验草稿状态，防止并发完成/反提交后状态已变更。
                locked, ok = _acquire_order_write_lock(
                    OutOrder, order_id, 'pending', selectinload(OutOrder.items)
                )
                if not ok or locked is None:
                    skipped.append(f'{order_no}(状态已变更)')
                    db.session.rollback()
                    continue
                order = locked
                order_label = _out_order_title(order.business_type)
                if order.business_type == '销售出库':
                    from services.sales_returns import returned_by_shipment
                    if returned_by_shipment(order.id, reserve_pending=True):
                        skipped.append(f'{order_no}(存在关联退货)')
                        db.session.rollback()
                        continue
                from services.document_stock_audit import stage_stock_document_snapshot
                stage_stock_document_snapshot(order, deleting=True)
                _release_document_push_lines(
                    'sales_out' if order.business_type == '销售出库' else ('other_out' if order.business_type == '其他出库' else 'requisition'),
                    order.id, f'目标草稿 {order.order_no} 已批量删除'
                )
                for item in list(order.items):
                    db.session.delete(item)
                # BUG-2026-09-10-001：同步清理该领料单完成/反提交产生的库存流水
                StockTransaction.query.filter_by(
                    reference_type='out_order', reference_id=order.id
                ).delete(synchronize_session=False)
                try:
                    from document_evidence import DocumentEvidence
                except ModuleNotFoundError:
                    DocumentEvidence = globals().get('DocumentEvidence')
                try:
                    from models.documents import OutboundConfirmToken, PickerDeviceBinding
                except ModuleNotFoundError:
                    OutboundConfirmToken = globals().get('OutboundConfirmToken')
                    PickerDeviceBinding = globals().get('PickerDeviceBinding')
                if DocumentEvidence is not None:
                    DocumentEvidence.query.filter_by(out_order_id=order.id).delete(synchronize_session=False)
                if PickerDeviceBinding is not None:
                    PickerDeviceBinding.query.filter_by(first_bound_order_id=order.id).update(
                        {'first_bound_order_id': None}, synchronize_session=False
                    )
                if OutboundConfirmToken is not None:
                    OutboundConfirmToken.query.filter_by(out_order_id=order.id).delete(synchronize_session=False)
                db.session.delete(order)
                deleted_at = datetime.now()
                db.session.commit()
                deleted_count += 1
                log_operation(f'批量删除{order_label}', f'{order_label}：{order_no}', 'out_order', order_id, occurred_at=deleted_at)
            except DraftStockConflict as exc:
                db.session.rollback()
                skipped.append(f'{order_no}({exc})')
            except Exception:
                db.session.rollback()
                skipped.append(f'{order_no}(错误)')
                app.logger.exception('批量删除出库单失败: %s', order_no)

        msg = f'批量删除完成，共删除 {deleted_count} 张{label}' if deleted_count else f'未删除任何{label}'
        if skipped:
            msg += f'，跳过 {len(skipped)} 张：{", ".join(skipped[:10])}'
        if deleted_count == 0:
            if not orders:
                return jsonify({'status': 'error', 'msg': '未找到符合条件的出库单', 'deleted': 0, 'skipped': skipped}), 400
            return jsonify({'status': 'error', 'msg': msg, 'deleted': 0, 'skipped': skipped}), 400
        return jsonify({
            'status': 'success',
            'msg': msg,
            'deleted': deleted_count,
            'skipped': skipped,
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order/batch_complete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_complete_out_order():
        from app import (OutOrder, Warehouse, _acquire_order_write_lock,
                         _check_out_order_anomalies, allow_negative_stock,
                         api_error, assert_warehouse_active, get_default_warehouse,
                         get_warehouse_stock_quantities, is_future_date,
                         is_stock_sufficient, location_management_enabled,
                         log_operation, normalize_stock_quantity,
                         purchase_return_remaining_check,
                         recalculate_order_total,
                         sales_outbound_remaining_check,
                         sync_sales_order_shipment,
                         validate_sales_outbound_warehouse)
        # P2-3 收敛：批量完成与 complete_out_order 共用同一写入入口。
        from services.document_edit_guard import verify_document_revision
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta
        from sqlalchemy.orm import joinedload, selectinload
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        raw_revisions = payload.get('revisions')
        revisions = raw_revisions if isinstance(raw_revisions, dict) else {}
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要完成的出库单')
        if len(ids) > 100:
            return jsonify({'status': 'error', 'msg': '单次批量操作不能超过 100 条，请分批处理'}), 400
        orders = OutOrder.query.options(joinedload(OutOrder.items)).filter(OutOrder.id.in_(ids)).all()
        label = _batch_out_order_title(orders)
        completed = 0
        completed_orders = []
        skipped = []
        conflicts = []
        for order in list(orders):
            # 防止列表中重复 id 触发同一单据被处理两次
            order_id = order.id
            if order.status != 'pending':
                skipped.append(order.order_no)
                continue
            if not order.items:
                skipped.append(f'{order.order_no}(无明细)')
                continue
            # 重新加锁并校验状态，避免并发批量/单据完成请求重复审核同一张领料单
            # （重复审核会重复扣库存、重复推进销售单发货进度）
            locked, lock_ok = _acquire_order_write_lock(
                OutOrder, order_id, 'pending', selectinload(OutOrder.items)
            )
            if not lock_ok or locked is None:
                skipped.append(f'{order.order_no}(状态已变更)')
                db.session.rollback()
                continue
            order = locked
            order_rev = revisions.get(str(order_id))
            if order_rev is None and order_id in revisions:
                order_rev = revisions.get(order_id)
            if order_rev is not None:
                rev_ok, rev_err = verify_document_revision('out_order', order, order_rev)
                if not rev_ok:
                    skipped.append(f'{order.order_no}({rev_err})')
                    conflicts.append({'id': order.id, 'order_no': order.order_no, 'msg': rev_err})
                    db.session.rollback()
                    continue
            # BUG-2026-08-16-004 修复：批量完成补齐与单据版 complete_out_order
            # 一致的业务校验，防止批量入口绕过单据完成门禁。
            # ① 未来日期拒绝（BUG-DATE-2026-07-27-001 同款规则）
            if is_future_date(order.date):
                skipped.append(f'{order.order_no}(出库日期晚于今天)')
                db.session.rollback()
                continue
            # BUG-2026-08-02-004 修复：批量完成时仓库必填校验，与单据版 complete_out_order 一致。
            # 未填仓库时自动带入默认仓库，无默认仓库则跳过本单（不阻断整批）。
            if not order.warehouse:
                default_wh = get_default_warehouse()
                if default_wh:
                    order.warehouse = default_wh.name
            if not order.warehouse:
                skipped.append(f'{order.order_no}(未填写仓库)')
                db.session.rollback()
                continue
            # ② 销售出库仓库有效性 + 与来源销售订单一致（SALES-AUDIT-008）
            if order.business_type == '销售出库':
                wh_ok, wh_err = validate_sales_outbound_warehouse(order)
                if not wh_ok:
                    skipped.append(f'{order.order_no}({wh_err or "仓库无效"})')
                    db.session.rollback()
                    continue
            else:
                # BUG-2026-10-17-012-F03：领料/其他出库/采购退货同样要拒绝已停用仓库，
                # 与单张 complete_out_order 口径一致（审计 §5.3）。
                wh_ok, wh_err = assert_warehouse_active(order.warehouse, allow_empty=False)
                if not wh_ok:
                    skipped.append(f'{order.order_no}({wh_err or "仓库已停用"})')
                    db.session.rollback()
                    continue
            # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
            if location_management_enabled() and not (order.location or '').strip():
                skipped.append(f'{order.order_no}(未填写库位)')
                db.session.rollback()
                continue
            # ③ 销售出库超发拦截（SALES-AUDIT-006）：草稿改大后批量放行会超发
            if order.business_type == '销售出库':
                remaining_ok, remaining_err = sales_outbound_remaining_check(order)
                if not remaining_ok:
                    skipped.append(f'{order.order_no}({remaining_err or "出库数量超过销售订单未发货数量"})')
                    db.session.rollback()
                    continue
            # ③-b 采购退货出库整单防错真闸（BUG-2026-09-22-005 / D-01 / D-02）：
            # 批量完成与单张完成同口径，含开关重检、供应商一致、原仓一致、物料一致与可退量。
            if order.business_type == '采购退货出库':
                remaining_ok, remaining_err = purchase_return_remaining_check(order, check_requires_order=True)
                if not remaining_ok:
                    skipped.append(f'{order.order_no}({remaining_err or "退货数量超过采购入库单可退数量"})')
                    db.session.rollback()
                    continue
                from services.purchase_fulfillment import apply_purchase_return_reservations
                error = apply_purchase_return_reservations(order)
                if error:
                    skipped.append(f'{order.order_no}({error})')
                    db.session.rollback()
                    continue
            # ④ 异常检测：批量无 force 交互通道，异常单一律跳过转人工单独审核
            anomalies = _check_out_order_anomalies(order)
            if anomalies:
                skipped.append(f'{order.order_no}(检测到异常，请单独审核)')
                db.session.rollback()
                continue
            stock_error = _out_order_stock_error(order)
            if stock_error:
                skipped.append(f'{order.order_no}({stock_error})')
                db.session.rollback()
                continue
            try:
                audit_checkpoint = stock_document_audit_checkpoint(order)
                for item in order.items:
                    # P2-3 收敛：与单据版 complete_out_order 同一入口（原子扣减
                    # 与库位同步由入口内部完成，单张失败经 ValueError 只回滚本单）。
                    ok, error_msg = apply_stock_delta(
                        item.material, -(item.quantity or 0),
                        transaction_type='out',
                        reference_type='out_order',
                        reference_id=order.id,
                        warehouse=order.warehouse,
                        location=order.location,
                    )
                    if not ok:
                        raise ValueError(error_msg or f'物料 {item.material.code if item.material else ""} 库存不足')
                order.status = 'completed'
                sync_sales_order_shipment(order, quantity_sign=1)
                if order.business_type == '采购退货出库':
                    from services.report_detail_summary import sync_purchase_orders_for_return_out_order
                    sync_purchase_orders_for_return_out_order(order)
                recalculate_order_total(order)
                # 每张单据独立 commit，保证单点失败仅回滚自身，不影响后续单据
                stage_stock_document_snapshot(
                    order, deleting=False, operation='complete_out_order',
                    checkpoint=audit_checkpoint, reason='批量完成出库单',
                )
                db.session.commit()
                completed += 1
                completed_orders.append(order.order_no)
                log_operation(f'批量完成{order.business_type or "领料单"}', f'出库单：{order.order_no}', 'out_order', order_id)
            except ValueError as e:
                db.session.rollback()
                skipped.append(f'{order.order_no}({e})')
            except Exception:
                db.session.rollback()
                app.logger.exception('批量完成出库单失败: %s', order.order_no)
                skipped.append(f'{order.order_no}(处理失败，请稍后重试)')
        msg = f'批量完成，共完成 {completed} 张{label}' if completed else f'未完成任何{label}'
        if completed and skipped and completed_orders:
            msg += f'（成功：{", ".join(completed_orders[:10])}）'
        if skipped:
            msg += f'，跳过 {len(skipped)} 张：{", ".join(skipped[:10])}'
        # BUG-2026-10-17-012-F03：与 in_order 的 BUG-2026-09-23-004 同口径——
        # 一张都没成功不是成功，必须返回 error 契约，否则前端绿色弹窗 + reload。
        if completed == 0:
            if not orders:
                return jsonify({'status': 'error', 'msg': '未找到符合条件的出库单', 'completed': 0}), 400
            err_body = {
                'status': 'error',
                'msg': msg,
                'skipped': skipped,
                'completed': 0,
                'completed_orders': [],
            }
            if conflicts:
                err_body['code'] = 'DOCUMENT_EDIT_CONFLICT'
                err_body['conflicts'] = conflicts
            return jsonify(err_body), (409 if conflicts else 400)
        ok_body = {
            'status': 'success',
            'msg': msg,
            'completed': completed,
            'completed_orders': completed_orders,
        }
        if skipped:
            ok_body['skipped'] = skipped
        if conflicts:
            ok_body['conflicts'] = conflicts
        return jsonify(ok_body)

    @app.route('/out_order/<int:id>/preview_template')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def preview_out_order_template(id):
        from app import OutOrderPrintTemplate
        order = _load_out_order_for_print(id)
        box_numbers = get_out_order_box_numbers(order)
        template = None if box_numbers else get_default_print_template(OutOrderPrintTemplate)

        if template and template.template_type == 'excel' and template.excel_template_path:
            return jsonify({
                'status': 'success',
                'msg': '操作完成',
                'type': 'excel',
                'template_path': template.excel_template_path
            })

        # 打印模板仅允许 Excel：无 Excel 模板时预览内置打印页
        return jsonify({'status': 'success', 'msg': '操作完成', 'type': 'html',
                        'content': render_template('print_out.html', order=order, delivery_quantity=_sales_delivery_quantity(order), box_numbers=box_numbers)})

    def _render_out_order_print(id):
        # PRINT-ROUTING-F01-P3：抽出的未装饰实现，供 /print（ptoken 免登录）复用，
        # 避免直接调用带 @login_required 的视图函数导致 ptoken 通过外层仍被内层重定向。
        from app import OutOrderPrintTemplate
        order = _load_out_order_for_print(id)
        box_numbers = {} if request.args.get('show_box') == '0' else get_out_order_box_numbers(order)
        template = None if box_numbers else get_default_print_template(OutOrderPrintTemplate)
        from services.outbound_qr_confirm import load_out_order_confirm_map
        confirm_info = load_out_order_confirm_map([order.id]).get(order.id)
        # 打印模板仅允许 Excel：历史 HTML 模板不再渲染，一律回退内置打印页
        if request.args.get('format') != 'html' and template and template.template_type == 'excel':
            return render_template('print_out_with_excel.html', order=order, template=template,
                                   delivery_identity=sales_delivery_identity, delivery_quantity=_sales_delivery_quantity(order), confirm_info=confirm_info)
        return render_template('print_out.html', order=order, delivery_quantity=_sales_delivery_quantity(order), box_numbers=box_numbers, confirm_info=confirm_info)

    @app.route('/out_order/<int:id>/print_with_template')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def print_out_order_with_template(id):
        return _render_out_order_print(id)

    @app.route('/out_order/<int:id>/print')
    @print_token_or_login_required(job_type='out_order', roles=('warehouse', 'finance', 'purchase', 'production', 'sales'))  # PRINT-ROUTING-F01-P3 + BUG-2026-08-24-002 + D-08
    def print_out_order(id):
        return _render_out_order_print(id)

    @app.route('/out_order/<int:id>/print_excel')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def print_out_order_excel(id):
        """按用户选定（或默认）Excel 打印模板填充并下载；销售出库支持 6行短版/A4整页25行 送货单自由切换。"""
        from app import OutOrderPrintTemplate, api_error, price_dimension_enabled
        from models.print import ExcelPrintTemplate
        from print_display import PrintFieldError, _field_paths, _project
        from utils import resolve_print_template
        order = _load_out_order_for_print(id)
        box_numbers = {} if request.args.get('show_box') == '0' else get_out_order_box_numbers(order)
        raw_tid = (request.args.get('template_id') or '').strip()
        template_id = int(raw_tid) if raw_tid.isdigit() else None

        # 销售出库单优先走独立 sales_out 送货单双内置模板（6行短版 / A4整页25行）或模板中心自定义送货单
        if order.business_type == '销售出库' and not raw_tid.startswith('legacy:'):
            import os
            from services.delivery_note_print import fill_delivery_note_excel, generate_delivery_note_template
            from print_fill import sanitize_download_filename, template_file_abspath
            show_price = price_dimension_enabled()
            if raw_tid in ('builtin:sales_out_6', 'builtin:sales_out_25'):
                rows_pp = 25 if raw_tid.endswith('_25') else 6
                tpl_name = '送货单（A4整页25行）' if rows_pp == 25 else '送货单（6行短版）'
                output = fill_delivery_note_excel(
                    generate_delivery_note_template(rows_per_page=rows_pp),
                    order, box_numbers=box_numbers, show_price=show_price,
                )
                filename = sanitize_download_filename(f'{tpl_name}_{order.order_no or id}', default='delivery_note') + '.xlsx'
                return send_file(
                    output, download_name=filename, as_attachment=True,
                    mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                )
            sales_tpl = None
            try:
                if template_id:
                    sales_tpl = ExcelPrintTemplate.query.filter_by(
                        id=template_id, target_type='document', target_code='sales_out', template_type='excel'
                    ).first()
                else:
                    from doc_print_excel import get_disabled_print_template_ids
                    disabled_ids = get_disabled_print_template_ids()
                    sales_q = ExcelPrintTemplate.query.filter_by(
                        target_type='document', target_code='sales_out', template_type='excel'
                    )
                    if disabled_ids:
                        sales_q = sales_q.filter(~ExcelPrintTemplate.id.in_(disabled_ids))
                    sales_tpl = sales_q.order_by(
                        ExcelPrintTemplate.is_default.desc(), ExcelPrintTemplate.id.asc()
                    ).first()
            except Exception:
                sales_tpl = None
            if sales_tpl and sales_tpl.excel_template_path:
                tpath = template_file_abspath(sales_tpl.excel_template_path, app.static_folder)
                if tpath and os.path.exists(tpath):
                    output = fill_delivery_note_excel(tpath, order, box_numbers=box_numbers, show_price=show_price)
                    filename = sanitize_download_filename(f'{sales_tpl.name or "送货单"}_{order.order_no or id}', default='delivery_note') + '.xlsx'
                    return send_file(
                        output, download_name=filename, as_attachment=True,
                        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    )
        if raw_tid.startswith('legacy:') and raw_tid[7:].isdigit():
            template_id = int(raw_tid[7:])

        center_out_tpl = None
        if order.business_type != '销售出库':
            if raw_tid.startswith('center:') and raw_tid[7:].isdigit():
                center_out_tpl = ExcelPrintTemplate.query.filter_by(
                    id=int(raw_tid[7:]), target_type='document', target_code='out_order', template_type='excel'
                ).first()
            elif not raw_tid:
                from doc_print_excel import get_disabled_print_template_ids
                disabled_ids = get_disabled_print_template_ids()
                cq = ExcelPrintTemplate.query.filter_by(
                    target_type='document', target_code='out_order', template_type='excel', is_default=True
                )
                if disabled_ids:
                    cq = cq.filter(~ExcelPrintTemplate.id.in_(disabled_ids))
                center_out_tpl = cq.order_by(ExcelPrintTemplate.updated_at.desc()).first()

        template = (
            center_out_tpl
            if center_out_tpl is not None
            else (None if box_numbers and not template_id else resolve_print_template(OutOrderPrintTemplate, template_id))
        )
        if (template and (order.business_type != '领料单' or not price_dimension_enabled()) and
                (template.excel_template_path or '').replace('\\', '/').split('/')[-1] == 'builtin_out_order_default_v2.xlsx'):
            template = None  # 内置领料模板不适用于其他出库业务或数量版。
        if template and template.excel_template_path:
            import os
            from print_fill import build_filled_print_excel, template_file_abspath
            template_path = template_file_abspath(template.excel_template_path, app.static_folder)
            if template_path and os.path.exists(template_path):
                from datetime import datetime
                from flask import g
                fields = _field_paths('item')
                sales_delivery = order.business_type == '销售出库'
                brand_overrides = {'brand': '', 'material.brand': ''} if sales_delivery else {}
                show_price = price_dimension_enabled()
                order_fields = _field_paths('order')
                try:
                    hidden_item_values = {} if show_price else {'price': '', 'amount': ''}
                    display_items = [_project(item, fields, {
                        **brand_overrides,
                        **sales_delivery_identity(item, order),
                        'box_no': box_numbers.get(item.id, ''),
                        **({'name': item.equipment_name, 'spec': item.equipment_spec} if getattr(item, 'equipment_name', None) else {}),
                        **hidden_item_values,
                    })
                                     for item in order.items]
                    print_order = order if show_price else _project(order, order_fields, {'total_amount': '', 'amount_words': ''})
                    output = build_filled_print_excel(
                        template_path, print_order, items=display_items,
                        date_str=datetime.now().strftime('%Y-%m-%d'),
                        preserve_layout=bool(getattr(g, 'document_excel_layout', False)),
                        hide_item_brand_column=sales_delivery,
                    )
                except PrintFieldError as error:
                    return api_error(str(error), 400)
                filename = f'{template.name or _out_order_title(order.business_type)}_{order.order_no or id}.xlsx'
                return send_file(
                    output,
                    download_name=filename,
                    as_attachment=True,
                    mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                )
        output = _build_out_order_excel(order, box_numbers)
        filename = f'{_out_order_title(order.business_type)}_{order.order_no or id}.xlsx'
        return send_file(
            output,
            download_name=filename,
            as_attachment=True,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

    @app.route('/out_order_print_templates.json')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def out_order_print_templates_json():
        """返回可选的 Excel 打印模板列表（用于打印时选择模板）。"""
        from app import OutOrderPrintTemplate
        templates = OutOrderPrintTemplate.query.filter_by(template_type='excel').order_by(
            OutOrderPrintTemplate.is_default.desc(), OutOrderPrintTemplate.updated_at.desc()
        ).all()
        return jsonify({
            'status': 'success',
            'templates': [{
                'id': t.id,
                'name': t.name,
                'is_default': bool(t.is_default),
                'has_file': bool(t.excel_template_path),
            } for t in templates],
        })

    @app.route('/out_order_print_template/<int:template_id>/download')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def download_out_order_print_template(template_id):
        """下载指定打印模板的 Excel 文件。"""
        import os
        from app import OutOrderPrintTemplate, api_error
        from print_fill import template_file_abspath
        template = OutOrderPrintTemplate.query.get_or_404(template_id)
        if not template.excel_template_path:
            return api_error('打印模板缺少 Excel 文件', 404)
        template_path = template_file_abspath(template.excel_template_path, app.static_folder)
        if not template_path or not os.path.exists(template_path):
            return api_error('打印模板文件不存在', 404)
        from flask import send_from_directory
        return send_from_directory(
            os.path.dirname(template_path) or '.',
            os.path.basename(template_path),
            as_attachment=True,
            download_name=f'{template.name or "打印模板"}.xlsx',
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

    @app.route('/out_order/print_template')
    @app.route('/out_order_print_template')
    @login_required
    def out_order_print_template_list():
        # 全系统统一收口至唯一「打印模板中心」（显式 ?legacy=1 保留历史模板只读/兼容回退）
        if (request.args.get('legacy') or '').strip() != '1':
            from flask import redirect, url_for
            params = {'target_type': 'document', 'target_code': 'out_order'}
            if (request.args.get('embedded') or '').strip() == '1':
                params['embedded'] = '1'
            return redirect(url_for('print_templates', **params))
        from app import OutOrderPrintTemplate, _print_template_query_from_args
        from utils import get_default_print_template
        query, filters, sort_by, sort_order = _print_template_query_from_args(OutOrderPrintTemplate)
        templates = query.all()
        default_template = get_default_print_template(OutOrderPrintTemplate)
        return render_template('out_order_print_template.html', templates=templates, filters=filters, sort_by=sort_by, sort_order=sort_order, default_template=default_template)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order_print_template/add', methods=['POST'])
    @login_required
    def add_out_order_print_template():
        from app import OutOrderPrintTemplate, create_print_template
        return create_print_template(OutOrderPrintTemplate, 'out_order_template')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order_print_template/<int:template_id>/set_default', methods=['POST'])
    @login_required
    @require_role('warehouse')
    def set_default_out_order_print_template(template_id):
        from app import OutOrderPrintTemplate, log_audit, log_operation, set_default_print_template
        tpl = db.session.get(OutOrderPrintTemplate, template_id)
        resp = set_default_print_template(OutOrderPrintTemplate, template_id)
        if tpl is not None:
            log_operation('设置出库单默认打印模板', f'模板：{tpl.name}', 'out_order_print_template', tpl.id)
            log_audit('set_default_out_order_print_template', 'out_order_print_template', tpl.id, target_name=tpl.name, new_data={'is_default': True})
        return resp

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/out_order_print_template/<int:template_id>/delete', methods=['POST'])
    @login_required
    @require_role('warehouse')
    def delete_out_order_print_template(template_id):
        from app import OutOrderPrintTemplate, delete_print_template, log_audit, log_operation
        tpl = db.session.get(OutOrderPrintTemplate, template_id)
        tpl_name = tpl.name if tpl else str(template_id)
        resp = delete_print_template(OutOrderPrintTemplate, template_id)
        if tpl is not None:
            log_operation('删除出库单打印模板', f'模板：{tpl_name}', 'out_order_print_template', template_id)
            log_audit('delete_out_order_print_template', 'out_order_print_template', template_id, target_name=tpl_name, old_data={'name': tpl_name})
        return resp

    @app.route('/out_order/export')
    @require_role('warehouse', 'finance', 'sales', 'purchase')
    @login_required
    def export_out_order():
        from app import (Material, OutOrder, OutOrderItem,
                         _apply_header_or_item_contract_filters,
                         _apply_out_order_search, _apply_status_date_filters,
                         _get_order_list_filters, _warehouse_document_match_clause,
                         resolve_request_warehouse)
        from openpyxl import Workbook
        from sqlalchemy.orm import joinedload
        from utils import _sanitize_excel_cell
        wb = Workbook()
        ws = wb.active
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        allowed_sorts = {'order_no', 'date', 'department_id', 'customer', 'picker', 'business_type', 'purpose', 'status', 'created_at', 'total_amount'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        # BUG-2026-09-18-012：导出改为与列表**同构的明细级查询**
        # （`query(OutOrder, OutOrderItem)` + `outerjoin`，一行 = 一条明细），
        # 使导出的筛选口径与行数与列表页严格一致。
        # 此前导出用 `query(OutOrder).outerjoin(OutOrderItem)` 后在 Python 侧
        # 遍历 `order.items` 输出全部明细行，粒度与明细级筛选不匹配。
        query = db.session.query(OutOrder, OutOrderItem).outerjoin(
            OutOrderItem, OutOrderItem.out_order_id == OutOrder.id
        ).options(
            joinedload(OutOrder.department),
            joinedload(OutOrderItem.material).joinedload(Material.unit),
        )
        query = _apply_status_date_filters(query, OutOrder, status_filter, date_start, date_end)
        query = _apply_out_order_search(query, search)
        picker_filter = (request.args.get('picker') or '').strip()
        if picker_filter:
            query = query.filter(OutOrder.picker.like(f'%{picker_filter}%'))
        # AI-WMS-FILTER-002：导出必须与列表页筛选口径一致
        # （口径已由 BUG-2026-09-18-012 统一为「明细级」）
        contract_no_filter = (request.args.get('contract_no') or '').strip()
        project_name_filter = (request.args.get('project_name') or '').strip()
        query = _apply_header_or_item_contract_filters(
            query, OutOrder, OutOrderItem, 'out_order_id',
            contract_no_filter=contract_no_filter,
            project_name_filter=project_name_filter,
            item_level=True,
        )
        # 列表页默认排除"销售出库"（销售出库归销售管理），导出需保持同一口径。
        # P1-7：导出同样支持 type 别名（与列表页 _type_alias 同构）。
        export_bt = (request.args.get('business_type') or '').strip()
        _export_bt_alias = {
            'requisition': '领料单', 'other_out': '其他出库',
            'sale': '销售出库', 'sales': '销售出库',
            'purchase_return': '采购退货出库', 'return_out': '采购退货出库',
        }
        export_bt = _export_bt_alias.get(
            (request.args.get('type') or '').strip().lower(), export_bt)
        if export_bt not in ('领料单', '其他出库', '销售出库', '采购退货出库'):
            export_bt = ''
        from app import price_dimension_enabled
        show_price = price_dimension_enabled()
        ws.title = _out_order_title(export_bt)
        ws.append(['单据编号', '日期', _out_order_party_label(export_bt), '退货经办' if export_bt == '采购退货出库' else '领料人', '用途', '仓库', '物料编码', '物料名称', '规格', '合同单号', '工程名称', '单位', '数量', '单价', '金额', '状态', '备注', '确认方式', '确认详情'])
        if export_bt:
            query = query.filter(OutOrder.business_type == export_bt)
        else:
            query = query.filter(OutOrder.requisition_filter())
        export_confirm_status = (request.args.get('confirm_status') or '').strip()
        if export_confirm_status in ('wechat_confirmed', 'direct_fallback', 'qr_pending', 'pc_direct'):
            from models.documents import OutboundConfirmToken
            if export_confirm_status == 'wechat_confirmed':
                query = query.filter(
                    OutOrder.status == 'completed',
                    db.exists().where(
                        OutboundConfirmToken.out_order_id == OutOrder.id,
                        OutboundConfirmToken.confirm_mode == 'wechat_qr',
                        OutboundConfirmToken.status == 'confirmed',
                    ),
                )
            elif export_confirm_status == 'direct_fallback':
                query = query.filter(
                    OutOrder.status == 'completed',
                    db.exists().where(
                        OutboundConfirmToken.out_order_id == OutOrder.id,
                        OutboundConfirmToken.confirm_mode == 'direct_fallback',
                        OutboundConfirmToken.status == 'confirmed',
                    ),
                )
            elif export_confirm_status == 'qr_pending':
                query = query.filter(
                    OutOrder.status == 'pending',
                    db.exists().where(
                        OutboundConfirmToken.out_order_id == OutOrder.id,
                        OutboundConfirmToken.confirm_mode == 'wechat_qr',
                        OutboundConfirmToken.status.in_(('pending', 'expired')),
                    ),
                )
            elif export_confirm_status == 'pc_direct':
                query = query.filter(
                    ~db.exists().where(
                        OutboundConfirmToken.out_order_id == OutOrder.id,
                    ),
                    db.or_(
                        OutOrder.purpose.is_(None),
                        ~OutOrder.purpose.in_(('Android原生端提交', 'Android扫码出库', '手机扫码出库')),
                    ),
                    db.or_(
                        OutOrder.business_type.is_(None),
                        OutOrder.business_type != 'Android扫码出库',
                    ),
                )
        warehouse, warehouse_error = resolve_request_warehouse(request.args, include_inactive=True)
        if warehouse_error:
            from app import api_error
            return api_error(warehouse_error, 400)
        query = query.filter(
            _warehouse_document_match_clause(OutOrder.warehouse, warehouse))
        query = query.order_by(*_out_order_detail_ordering(sort_by, sort_order))
        rows = query.all()
        from services.outbound_qr_confirm import load_out_order_confirm_map
        export_confirm_map = load_out_order_confirm_map([order.id for order, _ in rows])
        for order, item in rows:
            cinfo = export_confirm_map.get(order.id)
            confirm_mode_label = cinfo['label'] if cinfo else ''
            confirm_detail_text = ''
            if cinfo:
                if cinfo['category'] == 'wechat_confirmed':
                    confirm_detail_text = f"{cinfo.get('confirmed_by') or ''} {cinfo.get('confirmed_at') or ''}".strip()
                elif cinfo['category'] == 'direct_fallback':
                    confirm_detail_text = cinfo.get('fallback_reason') or ''
                elif cinfo['category'] == 'reverted':
                    confirm_detail_text = f"原确认人：{cinfo.get('confirmed_by') or '-'}（已反提交）"
            if item is not None:
                delivery = sales_delivery_identity(item, order)
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.order_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.customer or (order.department.name if order.department else '') or '',
                    order.picker or '',
                    order.purpose or '',
                    order.warehouse or '',
                    item.material.code if item.material else '',
                    item.material.name if item.material else '',
                    item.material.spec if item.material else '',
                    delivery['contract_no'],
                    delivery['project_name'],
                    item.material.unit.name if item.material and item.material.unit else '',
                    item.quantity or 0,
                    (item.price or 0) if show_price else '',
                    (item.amount or 0) if show_price else '',
                    '未审核/待完成' if order.status == 'pending' else ('已完成' if order.status == 'completed' else (order.status or '')),
                    order.remark or '',
                    confirm_mode_label,
                    confirm_detail_text,
                ]])
            else:
                # 待完成但尚无明细的单据也导出（outerjoin 保留），数量/金额留空
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.order_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.customer or (order.department.name if order.department else '') or '',
                    order.picker or '',
                    order.purpose or '',
                    order.warehouse or '',
                    '', '', '', order.contract_no or '', order.project_name or '', '', None, None, None,
                    '未审核/待完成' if order.status == 'pending' else ('已完成' if order.status == 'completed' else (order.status or '')),
                    order.remark or '',
                    confirm_mode_label,
                    confirm_detail_text,
                ]])
        if not show_price:
            ws.delete_cols(14, 2)
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name='out_orders.xlsx', as_attachment=True)

    @app.route('/out_order/<int:id>/export')
    @require_role('warehouse', 'finance', 'sales', 'purchase')
    @login_required
    def export_single_out_order(id):
        from app import Material, OutOrder, OutOrderItem, price_dimension_enabled
        from openpyxl import Workbook
        from sqlalchemy.orm import joinedload, selectinload
        from utils import _sanitize_excel_cell
        show_price = price_dimension_enabled()
        order = OutOrder.query.options(
            joinedload(OutOrder.department),
            selectinload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        wb = Workbook()
        ws = wb.active
        ws.title = _out_order_title(order.business_type)
        ws.append(['单据编号', '日期', _out_order_party_label(order.business_type), '退货经办' if order.business_type == '采购退货出库' else '领料人', '用途', '仓库', '物料编码', '物料名称', '规格', '合同单号', '工程名称', '单位', '数量', '单价', '金额', '备注'])
        if order.items:
            for item in order.items:
                delivery = sales_delivery_identity(item, order)
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.order_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.customer or (order.department.name if order.department else '') or '',
                    order.picker or '',
                    order.purpose or '',
                    order.warehouse or '',
                    item.material.code if item.material else '',
                    item.material.name if item.material else '',
                    item.material.spec if item.material else '',
                    delivery['contract_no'],
                    delivery['project_name'],
                    item.material.unit.name if item.material and item.material.unit else '',
                    item.quantity or 0,
                    (item.price or 0) if show_price else '',
                    (item.amount or 0) if show_price else '',
                    order.remark or ''
                ]])
        if not show_price:
            ws.delete_cols(14, 2)
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name=f'out_order_{order.order_no}.xlsx', as_attachment=True)

    @app.route('/out_order/<int:id>/batch_add_items', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_add_out_order_items(id):
        """Atomically append pasted rows or uploaded detail Excel rows to an ordinary outbound draft."""
        import math
        import zipfile
        from openpyxl.utils.exceptions import InvalidFileException
        from pydantic import BaseModel, Field, ValidationError, field_validator
        from app import (Material, OutOrder, OutOrderItem, _acquire_order_write_lock,
                         _get_excel_cell, _read_import_sheet,
                         api_error, get_default_warehouse, import_max_rows,
                         location_management_enabled, log_operation,
                         recalculate_order_total, resolve_item_contract,
                         round_to_2_decimals, validate_inventory_warehouse)
        from utils import validate_excel_extension, validate_excel_size

        class BatchPasteRequest(BaseModel):
            content: str = Field(min_length=1, max_length=100000, strict=True)

            @field_validator('content')
            @classmethod
            def validate_content(cls, value):
                count = sum(bool(line.strip()) for line in value.splitlines())
                if not 1 <= count <= 500:
                    raise ValueError('请输入1至500行物料')
                return value

        class PasteRow(BaseModel):
            quantity: float = Field(gt=0, allow_inf_nan=False)
            price: float = Field(ge=0, allow_inf_nan=False)

        upload_file = request.files.get('file')
        parsed = []
        if upload_file:
            ext_ok, ext_msg = validate_excel_extension(upload_file.filename)
            if not ext_ok:
                return jsonify({'status': 'error', 'msg': ext_msg}), 400
            size_ok, size_msg = validate_excel_size(upload_file)
            if not size_ok:
                return jsonify({'status': 'error', 'msg': size_msg}), 400
            try:
                sheet, columns, _ = _read_import_sheet(upload_file, {
                    'code': ['物料编码', '材料编码'],
                    'quantity': ['数量'],
                    'price': ['单价', '价格'],
                    'remark': ['备注'],
                })
            except (zipfile.BadZipFile, InvalidFileException):
                return jsonify({'status': 'error', 'msg': '文件格式无效或为旧版 .xls，请另存为标准 .xlsx 文件后重新导入'}), 400
            if not {'code', 'quantity'}.issubset(columns):
                return jsonify({'status': 'error', 'msg': '明细文件必须包含物料编码和数量列'}), 400
            row_limit = min(500, import_max_rows())
            if (sheet.max_row or 1) - 1 > row_limit:
                return jsonify({'status': 'error', 'msg': f'明细文件最多导入 {row_limit} 行，请拆分后重新导入'}), 400
            for excel_row_no, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
                if not any(value is not None and str(value).strip() != '' for value in row):
                    continue
                raw_code = str(_get_excel_cell(row, columns, 'code') or '').strip()
                raw_qty = _get_excel_cell(row, columns, 'quantity')
                raw_price_cell = _get_excel_cell(row, columns, 'price')
                raw_remark = str(_get_excel_cell(row, columns, 'remark') or '').strip()
                if not raw_code or raw_qty is None or str(raw_qty).strip() == '':
                    return jsonify({'status': 'error', 'msg': f'第{excel_row_no}行缺少物料编码或数量'}), 400
                if len(raw_remark) > 500:
                    return jsonify({'status': 'error', 'msg': f'第{excel_row_no}行备注不能超过500个字符'}), 400
                parts = [raw_code, str(raw_qty).strip()]
                if raw_price_cell is not None and str(raw_price_cell).strip() != '':
                    parts.append(str(raw_price_cell).strip())
                parsed.append((excel_row_no, parts, raw_remark or None))
            if not parsed:
                return jsonify({'status': 'error', 'msg': '明细文件为空，请填写至少一行物料'}), 400
            if len(parsed) > 500:
                return jsonify({'status': 'error', 'msg': '单次最多导入500行物料'}), 400
        else:
            try:
                payload = BatchPasteRequest.model_validate(request.get_json(silent=True))
            except ValidationError:
                return jsonify({'status': 'error', 'msg':
                                '请提交JSON物料文本：1至500行，总长度不超过100000字符'}), 400

        order = OutOrder.query.get_or_404(id)
        if order.status != 'pending':
            return jsonify({'status': 'error', 'msg': '只有草稿状态的出库单可以添加明细'}), 400
        try:
            order, locked = _acquire_order_write_lock(OutOrder, id, 'pending')
            if not locked:
                return jsonify({'status': 'error', 'msg': '单据状态已变更或正在处理，请刷新后重试'}), 409
            if (order.business_type == '采购退货出库' or order.source_in_order_id
                    or any(item.source_in_order_item_id for item in order.items)):
                raise ValueError('采购退货出库单的明细必须关联来源采购入库行，请使用编辑页维护退货明细')
            if _active_outbound_allocations(order).first():
                db.session.rollback()
                return api_error(_PUSH_EDIT_MESSAGE, 409)
            if (order.business_type == '销售出库' or order.source_sales_order_id
                    or any(item.source_sales_order_item_id for item in order.items)):
                raise ValueError('销售来源出库明细必须保留来源销售订单行，请使用整单编辑页维护明细')
            if order.business_type not in (None, '', '领料单', '生产出库', '其他出库'):
                raise ValueError('当前出库类型不支持粘贴添加，请使用整单编辑页维护明细')
            warehouse_name = (order.warehouse or '').strip()
            if not warehouse_name:
                default_warehouse = get_default_warehouse()
                warehouse_name = default_warehouse.name if default_warehouse else ''
            warehouse, warehouse_error = validate_inventory_warehouse(warehouse_name)
            if warehouse_error:
                raise ValueError(warehouse_error)
            if location_management_enabled() and not (order.location or '').strip():
                raise ValueError('库位管理已启用，请先编辑单据选择库位')

            if not upload_file:
                for line_no, line in enumerate(payload.content.splitlines(), 1):
                    if not line.strip():
                        continue
                    parts = [part.strip() for part in line.split('\t' if '\t' in line else ',')]
                    if len(parts) not in (2, 3) or not parts[0]:
                        raise ValueError(f'第{line_no}行格式不正确：请使用编码,数量,单价（可选）')
                    parsed.append((line_no, parts, None))
            materials = {material.code: material for material in Material.query.filter(
                Material.code.in_({parts[0] for _, parts, _ in parsed})).all()}
            prepared = []
            contract_id, contract_no, project_name = resolve_item_contract(order)
            for line_no, parts, row_remark in parsed:
                material = materials.get(parts[0])
                if material is None:
                    raise ValueError(f'第{line_no}行物料不存在：{parts[0]}')
                if material.status == 'inactive':
                    raise ValueError(f'第{line_no}行物料 {material.code} 已停用')
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, parts[1])
                except ValueError as error:
                    raise ValueError(f'第{line_no}行 {material.code} {material.name} 数量 {parts[1]}：{error}') from error
                raw_price = parts[2] if len(parts) == 3 and parts[2] else (material.price or 0)
                try:
                    values = PasteRow.model_validate({'quantity': parts[1], 'price': raw_price})
                except ValidationError:
                    raise ValueError(f'第{line_no}行数量必须为有限正数，单价必须为有限非负数') from None
                try:
                    quantity = round_to_2_decimals(values.quantity)
                    price = round_to_2_decimals(values.price)
                    product = quantity * price
                    amount = round_money_product(quantity, price)
                except (ArithmeticError, ValueError):
                    raise ValueError(f'第{line_no}行数量、单价或金额超出有效精度范围') from None
                if (quantity <= 0 or not math.isfinite(product)
                        or (values.price >= 1 and price == 0) or (product >= 1 and amount == 0)):
                    raise ValueError(f'第{line_no}行数量、单价或金额超出有效精度范围')
                prepared.append(dict(
                    material_id=material.id, quantity=quantity,
                    price=price, amount=amount, contract_id=contract_id,
                    contract_no=contract_no, project_name=project_name,
                    remark=row_remark))
            # A batch can overflow the existing total precision even when every
            # individual line fits. Include old lines before touching the session.
            total = sum((item.amount or 0) for item in order.items) + sum(row['amount'] for row in prepared)
            try:
                rounded_total = round_to_2_decimals(total)
            except ArithmeticError:
                raise ValueError('单据合计金额超出有效精度范围，请减少数量或单价') from None
            if not math.isfinite(total) or (abs(total) >= 1 and rounded_total == 0):
                raise ValueError('单据合计金额超出有效精度范围，请减少数量或单价')
            # Validation above creates no persisted rows. Add all rows and normalize
            # a historical blank warehouse only in the same successful transaction.
            db.session.add_all([OutOrderItem(out_order=order, **row) for row in prepared])
            order.warehouse = warehouse.name
            db.session.flush()
            recalculate_order_total(order)
            db.session.commit()
        except ValueError as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 400
        except Exception:
            db.session.rollback()
            app.logger.exception('出库单批量粘贴失败，order_id=%s', id)
            return jsonify({'status': 'error', 'msg': '批量添加失败，未保存任何明细，请稍后重试'}), 500
        # log_operation commits independently; never commit a partial batch via it.
        try:
            log_operation('批量添加出库明细', f'出库单 {order.order_no} 新增 {len(prepared)} 行', 'out_order', id)
        except Exception:
            app.logger.exception('出库粘贴已保存，操作日志写入失败，order_id=%s', id)
        return jsonify({'status': 'success', 'msg': f'成功添加 {len(prepared)} 行明细',
                        'added': len(prepared), 'count': len(prepared)})
