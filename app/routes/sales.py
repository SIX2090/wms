#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 销售（sales）域路由。
#
# 批量拆分模式：与售后出库（after_sale_out）域一致，采用「register_sales_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 sales_order_list、
# add_sales_order、sales_order_add、confirm_sales_order 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（SalesOrder 模型、SalesOrderItem、Customer、Material、
#   OutOrder、OutOrderItem、AfterSaleOutOrder、Warehouse、Employee、StockTransaction、
#   各辅助函数 _workbook_response / validate_sales_warehouse / _read_import_sheet /
#   _get_excel_cell / _get_excel_number / _order_no_from_row / _parse_excel_date /
#   validate_excel_extension / validate_excel_size / round_to_2_decimals /
#   parse_float_value / recalculate_sales_order / generate_sales_order_no /
#   generate_order_no / recalculate_order_total / build_sales_outbound_draft /
#   resolve_active_sales_warehouse / _sales_report_orders / _sales_report_filters_context 等）
#   在各路由函数内延迟导入（请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_sales_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations
from services.sales_report_analytics import sales_quantity
from services.warehouse_identity import warehouse_id_or_legacy_text
from services.reconciliation_reports import sales_statement_currency

import json
from collections import Counter, defaultdict

from flask import flash, g, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import login_required
from sqlalchemy.exc import IntegrityError

from db import db
from services.web_document_idempotency import (web_document_idempotent,
                                                   web_document_command_idempotent, stage_document_response)
from utils import require_role
from utils import parse_float_value, round_money_product, round_to_2_decimals


from pydantic import BaseModel, Field

_SALES_OPEN_SHIPMENT_STATUSES = ('pending', 'partial')
_SALES_SHIPMENT_SCOPES = {
    'open': _SALES_OPEN_SHIPMENT_STATUSES,
    'pending': ('pending',),
    'partial': ('partial',),
    'shipped': ('shipped',),
    'closed': ('closed',),
}

def _sales_amount_label(entries):
    totals = {}
    unknown = 0
    for currency, amount in entries:
        currency = sales_statement_currency(currency)
        if currency:
            totals[currency] = totals.get(currency, 0) + (amount or 0)
        else:
            unknown += 1
    parts = [
        f'¥{amount:.2f}' if currency == 'CNY' and len(totals) == 1 else f'{currency} {amount:.2f}'
        for currency, amount in sorted(totals.items())
    ]
    if unknown:
        parts.append(f'币别待核 {unknown} 项')
    return ' / '.join(parts) or '¥0.00'


class CloseSalesOrderRequest(BaseModel):
    reason: str = Field(default='', max_length=200)


class ReopenSalesOrderRequest(BaseModel):
    reason: str = Field(default='', max_length=200)


def _apply_sales_shipment_filter(query, scope):
    from app import SalesOrder

    statuses = _SALES_SHIPMENT_SCOPES.get(scope)
    return query.filter(SalesOrder.shipment_status.in_(statuses)) if statuses else query


# STOCK-TRUTH-P16：下单软校验——可用量不足时返回缺口提示（不阻断）。
# 可用量 = get_warehouse_stock_quantities(wh) − get_committed_quantities(wh)，
# 均为派生值（P1-6，D1：审批通过后占用）。下划线前缀为内部 helper。
def _sales_stock_shortage_warnings(warehouse, qty_by_material_id, exclude_sales_order_id=None):
    from app import (Material, STOCK_COMPARE_EPSILON, get_committed_quantities,
                     get_warehouse_stock_quantities, round_to_2_decimals)
    if not warehouse or not qty_by_material_id:
        return []
    stock_map = get_warehouse_stock_quantities(warehouse)
    committed_map = get_committed_quantities(warehouse.id, exclude_sales_order_id=exclude_sales_order_id)
    materials = Material.query.filter(Material.id.in_(list(qty_by_material_id.keys()))).all()
    name_by_id = {m.id: (m.name or m.code) for m in materials}
    warnings = []
    for material_id, qty in qty_by_material_id.items():
        name = name_by_id.get(material_id)
        if not name:
            continue
        available = float(stock_map.get(material_id, 0)) - float(committed_map.get(material_id, 0))
        if qty - available > STOCK_COMPARE_EPSILON:
            warnings.append(
                f'物料 {name} 在 {warehouse.name} 可用量 {sales_quantity(available)}，'
                f'本单占用 {sales_quantity(qty)}，缺口 {sales_quantity(qty - available)}。'
                '可继续，但请与仓库确认。'
            )
    return warnings


# 下推、选单、缺货提示共用发货仓库存、已选单草稿和交期顺序。
def _sales_push_shortages(warehouse, qty_by_material_id, *, order_id, dispatch=None):
    from app import Material, STOCK_COMPARE_EPSILON
    from services.sales_fulfillment import sales_dispatch_snapshot
    if not warehouse or not qty_by_material_id:
        return []
    if dispatch is None:
        _, dispatch, _ = sales_dispatch_snapshot(warehouse)
    materials = Material.query.filter(Material.id.in_(list(qty_by_material_id.keys()))).all()
    name_by_id = {m.id: (m.name or m.code) for m in materials}
    shortages = []
    for material_id, qty in qty_by_material_id.items():
        name = name_by_id.get(material_id)
        if not name:
            continue
        available = dispatch.get((order_id, material_id), 0)
        if qty - available > STOCK_COMPARE_EPSILON:
            shortages.append((
                name,
                sales_quantity(qty),
                sales_quantity(available),
                sales_quantity(qty - available),
            ))
    return shortages


# no-test:reason=路由注册辅助函数，能力由 sales_* 各路由测试覆盖
def _sales_analysis_stock(order, cache):
    from app import get_warehouse_stock_quantities, validate_sales_warehouse

    key = (order.warehouse_id, order.warehouse)
    if key not in cache:
        warehouse, error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
        if error:
            cache[key] = None
        else:
            stock_key = ('stock', warehouse.id)
            if stock_key not in cache:
                cache[stock_key] = get_warehouse_stock_quantities(warehouse)
            cache[key] = cache[stock_key]
    return cache[key]


def _sales_shortage_rows(order, cache):
    from app import validate_sales_warehouse
    from services.sales_fulfillment import sales_dispatch_snapshot

    stock = _sales_analysis_stock(order, cache)
    if stock is None:
        return []
    warehouse, _ = validate_sales_warehouse(order.warehouse, order.warehouse_id)
    key = ('dispatch', warehouse.id)
    if key not in cache:
        cache[key] = sales_dispatch_snapshot(warehouse, stock=stock)
    _, dispatch, ahead = cache[key]
    earlier_lines = defaultdict(float)
    rows = []
    for item in sorted(order.items, key=lambda line: line.id):
        remaining = sales_quantity((item.quantity or 0) - (item.shipped_quantity or 0))
        if remaining <= 0:
            continue
        material_id = item.material_id
        order_material = order.id, material_id
        available = max(0, sales_quantity(dispatch.get(order_material, 0) - earlier_lines[material_id]))
        earlier_lines[material_id] += remaining
        if remaining > available:
            physical = sales_quantity(stock.get(material_id, 0))
            rows.append({
                'order': order, 'item': item, 'remaining': remaining, 'stock': physical,
                'available': available,
                'is_cumulative_shortage': physical >= remaining,
                'cumulative_demand': sales_quantity(ahead.get(order_material, 0) + earlier_lines[material_id]),
                'shortage_qty': sales_quantity(remaining - available),
            })
    return rows


def _sales_edit_line_id(value):
    if value is None or value == '':
        return None
    if type(value) is int:
        line_id = value
    elif (isinstance(value, str) and len(value.strip()) <= 19
          and value.strip().isascii() and value.strip().isdigit()):
        line_id = int(value.strip())
    else:
        raise ValueError('销售明细标识无效')
    if not 0 < line_id < 2**63:
        raise ValueError('销售明细标识无效')
    return line_id


def _sales_edit_number_unchanged(value, saved, missing_display=0):
    historical = parse_float_value(saved, None) if saved is not None else None
    if saved is not None and historical is None:
        raise ValueError('历史销售数量或单价无效，请先核对')
    shown = historical if saved is not None else missing_display
    return value == shown


def _sales_edit_financial_values(quantity, price, tax_rate, *, included_amount=None):
    rate = tax_rate if tax_rate is not None else 0.13
    rate = max(rate, 0)
    included = (round_money_product(quantity or 0, price or 0) if included_amount is None
                else float(included_amount))
    untaxed = round_to_2_decimals(included / (1 + rate))
    return {'amount': included, 'tax_included_amount': included, 'untaxed_amount': untaxed,
            'tax_amount': round_to_2_decimals(included - untaxed),
            'untaxed_price': round((price or 0) / (1 + rate), 4) if quantity > 0 else 0}


_SALES_ORDER_SORT_FIELDS = {'order_no', 'date', 'delivery_date', 'status', 'total_amount', 'created_at'}


def _sales_outbound_sort(model, field, direction):
    column = getattr(model, field if field in ('order_no', 'status') else 'date')
    return (column.desc() if direction == 'desc' else column.asc()), model.id.desc()


def _sales_outbound_documents(query, status, search):
    from app import OutOrder, OutOrderItem, SalesOrder, SalesOrderItem, _apply_status_date_filters

    start = request.args.get('date_start') or ''
    end = request.args.get('date_end') or ''
    query = _apply_status_date_filters(query, OutOrder, status if status in ('pending', 'completed') else '', start, end)
    if search:
        query = query.filter(db.or_(OutOrder.order_no.icontains(search, autoescape=True),
            OutOrder.customer.icontains(search, autoescape=True), OutOrder.purpose.icontains(search, autoescape=True),
            OutOrder.contract_no.icontains(search, autoescape=True),
            OutOrder.source_sales_order.has(SalesOrder.order_no.icontains(search, autoescape=True)),
            OutOrder.items.any(db.or_(OutOrderItem.contract_no.icontains(search, autoescape=True),
                OutOrderItem.source_sales_order_item.has(SalesOrderItem.sales_order.has(
                    SalesOrder.order_no.icontains(search, autoescape=True)))))))
    return query


def register_sales_routes(app):
    from routes.sales_equipment import register_sales_equipment_routes

    register_sales_equipment_routes(app)

    from routes.sales_fulfillment import register_sales_fulfillment_routes

    register_sales_fulfillment_routes(app)

    from routes.sales_shipment import register_sales_shipment_routes

    register_sales_shipment_routes(app)

    @app.route('/workflow/sales-to-delivery')
    @login_required
    def sales_delivery_workflow():
        return render_template('sales_delivery_workflow.html')

    @app.route('/sales/download_template')
    @require_role('warehouse', 'sales')
    @login_required
    def download_sales_order_template():
        from datetime import date
        from app import _workbook_response, get_system_setting_bool
        batch_enabled = get_system_setting_bool('batch_management_enabled')
        return _workbook_response(
            'sales_order_import_template.xlsx',
            '销售订单导入',
            ['销售订单号', '订单日期', '客户名称', '交货日期', '发货仓库', '业务员', '项目号', '币别', '结算方式', '物料编码', '物料名称', '规格', '单位', '数量', '含税单价', '税率', *(['批次号'] if batch_enabled else []), '序列号', '备注', '合同编号', '工程名称'],
            [['SO240001', date.today().isoformat(), '示例客户', date.today().isoformat(), '', '张三', 'PRJ-001', 'CNY', '月结30天', 'A001', '示例物料', '', '', 1, 100, 0.13, *([''] if batch_enabled else []), '', '导入后为草稿', '', '']],
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/import', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def import_sales_orders():
        from app import resolve_document_batch_no
        from datetime import date
        from flask_login import current_user
        from services.import_material_guard import (
            inspect_import_unknown_materials, build_unknown_materials_confirm_response)
        from services.sales_contracts import _common_sales_contract, _sales_contract
        from utils import parse_non_negative_price
        from app import (Customer, Employee, Material, SalesOrder, SalesOrderItem,
                         _find_or_create_material,
                         _get_excel_cell, _get_excel_number, _import_result,
                         _order_no_from_row, _parse_excel_date, _read_import_sheet,
                         recalculate_sales_order, round_to_2_decimals,
                         validate_excel_extension, validate_excel_size, validate_sales_warehouse)
        file = request.files.get('file')
        if not file:
            return jsonify({'status': 'error', 'msg': '请选择销售订单 Excel 文件'}), 400
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return jsonify({'status': 'error', 'msg': _ext_msg}), 400
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return jsonify({'status': 'error', 'msg': _size_msg}), 400
        aliases = {
            'order_no': ['销售订单号', '订单号', '单据编号'],
            'date': ['订单日期'],
            'customer': ['客户名称', '客户'],
            'delivery_date': ['交货日期', '交期'],
            'warehouse': ['发货仓库', '仓库'],
            'salesperson': ['业务员', '业务员名称'],
            'project_no': ['项目号', '项目编号'],
            'contract_no': ['合同编号', '合同单号', '合同号'],
            'project_name': ['工程名称'],
            'currency': ['币别', '币种'],
            'settlement_method': ['结算方式', '结算'],
            'material_code': ['物料编码', '物料代码'],
            'material_name': ['物料名称'],
            'spec': ['规格', '规格型号'],
            'unit': ['单位'],
            'quantity': ['数量', '订单数量'],
            'price': ['含税单价', '单价', '价格'],
            'tax_rate': ['税率'],
            'batch_no': ['批次号', '批次'],
            'serial_no': ['序列号', '序列号/批号'],
            'remark': ['备注'],
        }
        try:
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            # 简称仅允许精确匹配，避免把“物料编码”认作“物料”、“交货日期”认作“日期”。
            for label, key in (('物料', 'material_name'), ('日期', 'date')):
                if label in header_row:
                    col_map.setdefault(key, header_row.index(label))
            from services.device_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '销售订单')
            if problem:
                return jsonify(status='error', msg=problem), 400
            required = {'customer', 'material_code', 'quantity'}
            if not required.issubset(col_map):
                return jsonify({'status': 'error', 'msg': f'Excel 缺少必填列：客户名称、物料编码、数量；当前表头：{", ".join(header_row)}'}), 400
            orders_by_no = {}
            order_count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            headers = {}
            pending = []
            materials = []
            warehouse_cache, material_cache, contract_cache, existing_orders = {}, {}, {}, {}
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                order_no = _get_excel_cell(row, col_map, 'order_no')
                customer_name = _get_excel_cell(row, col_map, 'customer')
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = _get_excel_number(row, col_map, 'quantity')
                warehouse_value = _get_excel_cell(row, col_map, 'warehouse')
                if warehouse_value not in warehouse_cache:
                    warehouse_cache[warehouse_value] = validate_sales_warehouse(warehouse_value)
                warehouse, warehouse_error = warehouse_cache[warehouse_value]
                currency = _get_excel_cell(row, col_map, 'currency') or 'CNY'
                delivery = _get_excel_cell(row, col_map, 'delivery_date')
                ordered = _get_excel_cell(row, col_map, 'date')
                if order_no and (customer_name or material_code):
                    fields = {
                        '客户': customer_name, '发货仓库': warehouse.name if warehouse else warehouse_value,
                        '币别': currency, '交期': _parse_excel_date(delivery, delivery) if delivery else '',
                        '订单日期': _parse_excel_date(ordered, ordered) if ordered else date.today(),
                        '项目号': _get_excel_cell(row, col_map, 'project_no'),
                        '业务员': _get_excel_cell(row, col_map, 'salesperson'),
                        '结算方式': _get_excel_cell(row, col_map, 'settlement_method'),
                    }
                    first, original = headers.setdefault(order_no, (row_idx, fields))
                    conflicts = [f'{key}「{original[key]}」与「{value}」' for key, value in fields.items()
                                 if original[key] != value]
                    if conflicts:
                        return jsonify(status='error', msg=f'销售订单 {order_no} 第 {first} 行与第 {row_idx} 行'
                                       f'单头冲突：{"；".join(conflicts)}，请核对或拆分订单号'), 400
                if not customer_name or not material_code or quantity <= 0:
                    skip += 1
                    skip_details.append(f'第 {row_idx} 行：客户、物料编码或数量无效')
                    continue
                if material_code not in material_cache:
                    material_cache[material_code] = Material.query.filter_by(code=material_code).first()
                known_material = material_cache[material_code]
                from services.device_quantities import check_device_quantity
                try:
                    if quantity != sales_quantity(quantity):
                        raise ValueError('销售订单数量最多保留四位小数')
                    check_device_quantity(known_material, row[col_map['quantity']])
                except ValueError as error:
                    skip += 1
                    skip_details.append(f'第 {row_idx} 行，物料 {material_code}：{error}')
                    continue
                normalized_batch_no, batch_error = resolve_document_batch_no(_get_excel_cell(row, col_map, 'batch_no'))
                if batch_error:
                    skip += 1
                    skip_details.append(f'第 {row_idx} 行：{batch_error}')
                    continue
                if known_material and (known_material.status or 'active') != 'active':
                    skip += 1
                    skip_details.append(f'第 {row_idx} 行：物料 {material_code} 已停用，不能新增销售明细')
                    continue
                if order_no and order_no not in existing_orders:
                    existing_orders[order_no] = SalesOrder.query.filter_by(order_no=order_no).first() is not None
                if existing_orders.get(order_no):
                    skip += 1
                    skip_details.append(f'第 {row_idx} 行：销售订单号 {order_no} 已存在')
                    continue
                if warehouse_error:
                    skip += 1
                    skip_details.append(f'第 {row_idx} 行：{warehouse_error}')
                    continue
                price, price_error = parse_non_negative_price(
                    row[col_map['price']] if 'price' in col_map else None,
                    default=(known_material.price or 0) if known_material else 0,
                    item_label=f'第 {row_idx} 行：')
                if price_error:
                    return jsonify(status='error', msg=price_error), 400
                key = (_get_excel_cell(row, col_map, 'contract_no'), _get_excel_cell(row, col_map, 'project_name'))
                if key not in contract_cache:
                    try:
                        contract_cache[key] = _sales_contract(
                            dict(contract_no=key[0], project_name=key[1]), f'第 {row_idx} 行：')
                    except ValueError as error:
                        return jsonify(status='error', msg=str(error)), 400
                contract = contract_cache[key]
                if not known_material:
                    materials.append(dict(row_no=row_idx, order_no=order_no, material_code=material_code,
                                          material_name=_get_excel_cell(row, col_map, 'material_name'),
                                          spec=_get_excel_cell(row, col_map, 'spec'),
                                          unit=_get_excel_cell(row, col_map, 'unit')))
                pending.append((row_idx, row, order_no, customer_name, warehouse, currency, material_code,
                                known_material, normalized_batch_no, quantity, round_to_2_decimals(price), contract))

            customers = {}
            for row_idx, _, _, name, *_ in pending:
                if name not in customers:
                    customer = Customer.query.filter_by(name=name).first() or Customer.query.filter_by(code=name).first()
                    if not customer:
                        return jsonify(status='error', msg=f'第 {row_idx} 行：客户 {name} 不存在，请先核对或在客户管理建档'), 400
                    customers[name] = customer
            summary = inspect_import_unknown_materials(materials)
            definitions = {}
            for missing in summary['unknown_materials']:
                code = missing['material_code']
                values = (missing['material_name'], missing['spec'], missing['unit'])
                first, initial = definitions.setdefault(code, (missing['row_no'], values))
                if values != initial:
                    return jsonify(status='error', msg=f"第 {first} 行与第 {missing['row_no']} 行："
                                   f"同一新编码 {code} 的名称、规格或单位不同，请核对"), 400
                if missing['missing_name'] or missing['missing_unit']:
                    return jsonify(status='error', msg=f"第 {missing['row_no']} 行：未知编码 {missing['material_code']}，"
                                   "请填写与编码不同的物料名称和单位"), 400
            if summary['reusable_materials']:
                reuse = summary['reusable_materials'][0]
                return jsonify(status='error', msg=f"第 {reuse['row_no']} 行：未知编码 {reuse['material_code']}，"
                               f"发现同名同规格物料 {reuse['reused_code']}，请核对后使用正确编码"), 400
            if summary['unknown_count'] and request.form.get('confirm_create_materials') != '1':
                body, status = build_unknown_materials_confirm_response(summary, '销售订单', total_rows=len(pending))
                return jsonify(body), status

            # 空单号沿用逐行编号，必须等前一单入库后再生成下一单号。
            for (row_idx, row, order_no, customer_name, warehouse, currency, material_code,
                 known_material, normalized_batch_no, quantity, price, contract) in pending:
                if not order_no:
                    order_no = _order_no_from_row(row, col_map, 'order_no', 'SO')
                    while order_no in headers:
                        order_no = _order_no_from_row(row, col_map, 'order_no', 'SO')
                order = orders_by_no.get(order_no)
                if not order:
                    customer = customers[customer_name]
                    salesperson_name = _get_excel_cell(row, col_map, 'salesperson')
                    salesperson = Employee.query.filter_by(name=salesperson_name).first() if salesperson_name else None
                    order = SalesOrder(order_no=order_no, date=_parse_excel_date(_get_excel_cell(row, col_map, 'date'), date.today()), delivery_date=_parse_excel_date(_get_excel_cell(row, col_map, 'delivery_date'), None) if _get_excel_cell(row, col_map, 'delivery_date') else None, customer_id=customer.id, warehouse=warehouse.name, warehouse_id=warehouse.id, salesperson_id=salesperson.id if salesperson else None, project_no=_get_excel_cell(row, col_map, 'project_no'), currency=currency, settlement_method=_get_excel_cell(row, col_map, 'settlement_method'), status='draft', shipment_status='pending', remark=_get_excel_cell(row, col_map, 'remark'), operator_id=current_user.id)
                    db.session.add(order)
                    db.session.flush()
                    orders_by_no[order_no] = order
                    order_count += 1
                material = known_material or _find_or_create_material(material_code, _get_excel_cell(row, col_map, 'material_name'), _get_excel_cell(row, col_map, 'spec'), _get_excel_cell(row, col_map, 'unit'), warnings=warnings)
                if not material or (not known_material and (material.code != material_code or not material.unit_id)):
                    db.session.rollback()
                    return jsonify(status='error', msg=f'第 {row_idx} 行：物料 {material_code} 可能重复或缺单位，请核对档案'), 400
                tax_rate = _get_excel_number(row, col_map, 'tax_rate', default=0.13)
                included_amount = round_money_product(quantity, price)
                untaxed_amount = round_to_2_decimals(included_amount / (1 + tax_rate)) if (1 + tax_rate) > 0 else included_amount
                tax_amount = round_to_2_decimals(included_amount - untaxed_amount)
                untaxed_price = round(price / (1 + tax_rate), 4) if quantity > 0 and (1 + tax_rate) > 0 else 0
                db.session.add(SalesOrderItem(
                    sales_order_id=order.id, material_id=material.id, quantity=quantity, price=price,
                    tax_rate=tax_rate, untaxed_price=untaxed_price, untaxed_amount=untaxed_amount,
                    tax_amount=tax_amount, tax_included_amount=included_amount, amount=included_amount,
                    contract_id=contract[0], contract_no=contract[1], project_name=contract[2],
                    batch_no=normalized_batch_no, serial_no=_get_excel_cell(row, col_map, 'serial_no'),
                    remark=_get_excel_cell(row, col_map, 'remark')))
                item_count += 1
            db.session.flush()
            for order in list(orders_by_no.values()):
                if not order.items:
                    db.session.delete(order)
                    order_count = max(0, order_count - 1)
                    continue
                order.contract_id, order.contract_no, order.project_name = _common_sales_contract([
                    (line.contract_id, line.contract_no, line.project_name) for line in order.items])
                recalculate_sales_order(order)
                order.status = 'draft'
                order.shipment_status = 'pending'
            db.session.commit()
            return _import_result('销售订单', order_count, item_count, skip, skip_details, {'draft_only': True}, notes=warnings)
        except Exception as exc:
            db.session.rollback()
            app.logger.exception('导入销售订单失败')
            return jsonify({'status': 'error', 'msg': f'导入失败：{exc}'}), 500

    @app.route('/sales')
    @login_required
    def sales_order_list():
        from datetime import date, datetime
        from sqlalchemy.orm import joinedload
        from app import (Customer, Employee, Material, SalesOrder, SalesOrderItem,
                         _apply_header_or_item_contract_filters, _shift_month_start, sales_shipment_status_label,
                         sales_status_label)
        from app import get_active_warehouses
        warehouses = get_active_warehouses()
        selected_id = request.args.get('warehouse_id', type=int)
        selected = next((wh for wh in warehouses if wh.id == selected_id), None)
        if request.args.get('warehouse_id') and selected is None:
            if request.accept_mimetypes.best_match(['text/html', 'application/json']) == 'text/html':
                return '查询失败，所选发货仓不存在或已停用。请返回销售订单重新选择仓库。', 400
            return jsonify(status='error', msg='所选发货仓不存在或已停用，请重新选择'), 400
        search = (request.args.get('search') or '').strip()
        status = (request.args.get('status') or '').strip()
        shipment_status = (request.args.get('shipment_status') or '').strip()
        if shipment_status not in _SALES_SHIPMENT_SCOPES:
            shipment_status = ''
        customer_id = request.args.get('customer_id', type=int)
        salesperson_id = request.args.get('salesperson_id', type=int)
        date_start = request.args.get('date_start') or ''
        date_end = request.args.get('date_end') or ''
        sort_by = request.args.get('sort', 'date')
        sort_order = request.args.get('order', 'desc')

        # 排序字段白名单
        if sort_by not in _SALES_ORDER_SORT_FIELDS:
            sort_by = 'date'
        if sort_order not in ['asc', 'desc']:
            sort_order = 'desc'

        query = SalesOrder.query.join(Customer).outerjoin(SalesOrderItem, SalesOrderItem.sales_order_id == SalesOrder.id).outerjoin(Material, SalesOrderItem.material_id == Material.id).distinct()
        if selected:
            query = query.filter(warehouse_id_or_legacy_text(SalesOrder, selected))
        if search:
            like = f'%{search}%'
            query = query.filter(db.or_(SalesOrder.order_no.like(like), Customer.name.like(like), Customer.code.like(like), Material.code.like(like), Material.name.like(like), Material.spec.like(like), SalesOrder.project_no.like(like)))
        contract_no_filter = (request.args.get('contract_no') or '').strip()
        project_name_filter = (request.args.get('project_name') or '').strip()
        query = _apply_header_or_item_contract_filters(
            query, SalesOrder, SalesOrderItem, 'sales_order_id',
            contract_no_filter=contract_no_filter,
            project_name_filter=project_name_filter,
        )
        if status:
            query = query.filter(SalesOrder.status == status)
        query = _apply_sales_shipment_filter(query, shipment_status)
        if customer_id:
            query = query.filter(SalesOrder.customer_id == customer_id)
        if salesperson_id:
            query = query.filter(SalesOrder.salesperson_id == salesperson_id)
        if date_start:
            try:
                query = query.filter(SalesOrder.date >= datetime.strptime(date_start, '%Y-%m-%d').date())
            except ValueError:
                date_start = ''
        if date_end:
            try:
                query = query.filter(SalesOrder.date <= datetime.strptime(date_end, '%Y-%m-%d').date())
            except ValueError:
                date_end = ''

        # 排序
        sort_col = getattr(SalesOrder, sort_by, SalesOrder.date)
        query = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc(), SalesOrder.id.desc())

        # SM-P6-03-2: 每页条数选择器（白名单 20/50/100/200，默认 20，避免极端值导致性能问题）
        requested_per_page = request.args.get('per_page', 20, type=int)
        per_page = requested_per_page if requested_per_page in (20, 50, 100, 200) else 20
        from services.document_contracts import document_terms
        pagination = query.options(joinedload(SalesOrder.customer), joinedload(SalesOrder.salesperson),
                                   joinedload(SalesOrder.items)).paginate(page=request.args.get('page', 1, type=int), per_page=per_page, error_out=False)

        # 计算汇总数据
        summary = {
            'pending_count': 0,
            'partial_count': 0,
            'pending_amount': 0,
            'partial_amount': 0,
            'overdue_count': 0,
            'month_amount': 0
        }

        # 统计待发货单据和金额（仅统计已确认订单，排除草稿与已结案）
        pending_orders = SalesOrder.query.filter(SalesOrder.status == 'confirmed', SalesOrder.shipment_status == 'pending').all()
        summary['pending_count'] = len(pending_orders)
        summary['pending_amount'] = sum(float(order.remaining_amount or 0) for order in pending_orders)

        # 统计部分发货（仅统计已确认订单）
        partial_orders = SalesOrder.query.filter(SalesOrder.status == 'confirmed', SalesOrder.shipment_status == 'partial').all()
        summary['partial_count'] = len(partial_orders)
        summary['partial_amount'] = sum(float(order.remaining_amount or 0) for order in partial_orders)

        # 统计逾期未发货（仅统计已确认且未发完订单，草稿与结案单不计逾期）
        today = date.today()
        overdue_orders = SalesOrder.query.filter(
            SalesOrder.status == 'confirmed',
            SalesOrder.shipment_status.in_(('pending', 'partial')),
            SalesOrder.delivery_date < today,
            SalesOrder.delivery_date.isnot(None)
        ).all()
        summary['overdue_count'] = len(overdue_orders)

        # 统计本月销售金额（排除已取消与草稿订单）
        month_start = today.replace(day=1)
        next_month_start = _shift_month_start(month_start, 1)
        month_orders = SalesOrder.query.filter(
            SalesOrder.date >= month_start,
            SalesOrder.date < next_month_start,
            SalesOrder.status.notin_(['cancelled', 'draft'])
        ).all()
        summary['month_amount'] = sum(float(order.total_amount or 0) for order in month_orders)
        summary['month_amount_label'] = _sales_amount_label(
            (order.currency, order.total_amount) for order in month_orders)
        summary['pending_amount_label'] = _sales_amount_label(
            (order.currency, order.remaining_amount) for order in (*pending_orders, *partial_orders))

        return render_template('sales_order.html', document_terms=document_terms,
            warehouses=warehouses, selected_warehouse_id=selected_id,
            pagination=pagination,
            customers=Customer.query.order_by(Customer.code.asc()).all(),
            employees=Employee.query.order_by(Employee.id.asc()).all(),
            filters={
                'search': search,
                'status': status,
                'shipment_status': shipment_status,
                'customer_id': customer_id,
                'salesperson_id': salesperson_id,
                'date_start': date_start,
                'date_end': date_end,
                'contract_no': contract_no_filter,
                'project_name': project_name_filter,
            },
            status_label=sales_status_label,
            shipment_status_label=sales_shipment_status_label,
            summary=summary,
            sort_by=sort_by,
            sort_order=sort_order,
            today=today
        )

    @app.route('/sales/outbound_selection')
    @login_required
    def sales_outbound_selection_page():
        from app import Customer, Employee, get_active_warehouses
        return render_template(
            'sales_outbound_selection.html',
            customers=Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all(),
            employees=Employee.query.order_by(Employee.id.asc()).all(),
            warehouses=get_active_warehouses(),
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/create_outbound_from_selection', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    @web_document_command_idempotent
    def create_sales_outbound_from_selection():
        from datetime import date
        from flask_login import current_user
        from sqlalchemy.orm import joinedload
        from app import (OutOrder, OutOrderItem, SalesOrder, SalesOrderItem,
                         STOCK_COMPARE_EPSILON, find_pending_sales_outbound_by_source_line,
                         generate_order_no, location_management_enabled, log_operation, parse_float_value, resolve_item_contract,
                         recalculate_order_total, round_to_2_decimals,
                         validate_sales_warehouse)
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify({'status': 'error', 'msg': '请重新选择销售订单明细'}), 400
        selected_items = payload.get('items') or []
        if not isinstance(selected_items, list) or not selected_items:
            return jsonify({'status': 'error', 'msg': '请选择要下推的销售订单明细'}), 400
        location = ''
        if location_management_enabled():
            provided_location = payload.get('location')
            if not isinstance(provided_location, str) or not provided_location.strip():
                return jsonify({'status': 'error', 'msg': '请填写发货库位'}), 400
            location = provided_location.strip()
            if len(location) > 100:
                return jsonify({'status': 'error', 'msg': '发货库位最多填写 100 个字符'}), 400

        selected_qty_by_item_id = {}
        submitted_quantities = []
        for row in selected_items:
            if not isinstance(row, dict):
                continue
            item_id = row.get('sales_order_item_id') or row.get('item_id') or row.get('id')
            try:
                item_id = int(item_id)
            except (TypeError, ValueError):
                continue
            quantity = parse_float_value(row.get('quantity'), 0)
            if quantity != sales_quantity(quantity):
                db.session.rollback()
                return jsonify(status='error', msg='销售下推数量最多保留四位小数'), 400
            submitted_quantities.append((item_id, row.get('quantity')))
            if quantity > 0:
                selected_qty_by_item_id[item_id] = sales_quantity(selected_qty_by_item_id.get(item_id, 0) + quantity)
        if not selected_qty_by_item_id:
            return jsonify({'status': 'error', 'msg': '请选择大于 0 的下推数量'}), 400

        # 幂等回执已持有 SQLite 写锁，无回执的旧客户端在读取来源行前加锁。
        query = SalesOrderItem.query
        if db.engine.dialect.name == 'sqlite' and not getattr(g, 'web_document_receipt', None):
            db.session.rollback()
            db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        elif db.engine.dialect.name != 'sqlite':
            query = query.with_for_update()
        source_items = query.options(
            joinedload(SalesOrderItem.sales_order).joinedload(SalesOrder.customer),
            joinedload(SalesOrderItem.material),
        ).filter(SalesOrderItem.id.in_(selected_qty_by_item_id.keys())).order_by(SalesOrderItem.id).all()
        if len(source_items) != len(selected_qty_by_item_id):
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '部分销售订单明细不存在，请刷新后重试'}), 400

        from services.device_quantities import check_device_quantity
        materials = {item.id: item.material for item in source_items}
        try:
            for item_id, raw_quantity in submitted_quantities:
                if item_id in materials:
                    check_device_quantity(materials[item_id], raw_quantity)
        except ValueError as error:
            db.session.rollback()
            return jsonify(status='error', msg=str(error)), 400

        order_ids = set()
        customer_ids = set()
        warehouses = set()
        warehouse_ids = set()
        conversions = []
        for item in source_items:
            order = item.sales_order
            if not order or order.status != 'confirmed' or order.shipment_status in ('shipped', 'closed'):
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '只能选择已确认且仍有待发货数量的销售订单明细'}), 400
            if item.material and (getattr(item.material, 'status', 'active') or 'active') != 'active':
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': f'物料 {item.material.code} 已停用，禁止下推销售出库'}), 400
            warehouse, warehouse_error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
            if warehouse_error:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': f'销售订单 {order.order_no} {warehouse_error}'}), 400
            order.warehouse = warehouse.name
            order.warehouse_id = warehouse.id
            quantity = selected_qty_by_item_id[item.id]
            remaining = sales_quantity((item.quantity or 0) - (item.shipped_quantity or 0))
            if quantity - remaining > STOCK_COMPARE_EPSILON:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': f'销售订单 {order.order_no} 的下推数量不能超过未发货数量'}), 400
            if order.id not in order_ids and find_pending_sales_outbound_by_source_line(order):
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': f'销售订单 {order.order_no} 已存在待处理销售出库草稿，请先处理'}), 400
            order_ids.add(order.id)
            customer_ids.add(order.customer_id)
            warehouses.add(warehouse.name)
            warehouse_ids.add(warehouse.id)
            conversions.append((item, order, quantity))

        if len(customer_ids) != 1:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '一张销售出库单只能选择同一客户的销售订单明细'}), 400
        if len(warehouses) != 1 or len(warehouse_ids) != 1:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '一张销售出库单只能选择同一发货仓库的销售订单明细'}), 400
        currencies = {sales_statement_currency(order.currency) for _, order, _ in conversions}
        if len(order_ids) > 1 and (len(currencies) != 1 or '' in currencies):
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '来源销售订单币别不一致或待核，请按币别分别选单'}), 400

        # STOCK-TRUTH-P16：下推硬校验——聚合本次下推量与仓库级可用量比对
        # （排除涉及订单自身的占用），缺口 400 阻断。
        from services.sales_fulfillment import sales_dispatch_snapshot
        push_by_order = {}
        for item, order, quantity in conversions:
            quantities = push_by_order.setdefault(order.id, {})
            quantities[item.material_id] = sales_quantity(quantities.get(item.material_id, 0) + quantity)
        _, dispatch, _ = sales_dispatch_snapshot(warehouse)
        push_shortages = [
            shortage for order_id, quantities in push_by_order.items()
            for shortage in _sales_push_shortages(warehouse, quantities, order_id=order_id, dispatch=dispatch)
        ]
        if push_shortages:
            db.session.rollback()
            _sname, _spush, _savail, _sgap = push_shortages[0]
            return jsonify({'status': 'error', 'msg': (
                f'物料 {_sname} 在 {warehouse.name} 可用量 {_savail}，'
                f'本次下推 {_spush}，缺口 {_sgap}，请先补货或调整数量')}), 400

        try:
            order_nos = sorted({order.order_no for _, order, _ in conversions})
            customer = source_items[0].sales_order.customer
            outbound = OutOrder(
                order_no=generate_order_no('OU'),
                date=date.today(),
                customer=customer.name if customer else '',
                business_type='销售出库',
                warehouse=next(iter(warehouses)),
                location=location,
                purpose='选单生成销售出库',
                source_sales_order_id=next(iter(order_ids)) if len(order_ids) == 1 else None,
                remark=(payload.get('remark') or '').strip() or ('由销售订单选单生成：' + '、'.join(order_nos)),
                status='pending',
                operator_id=current_user.id,
            )
            db.session.add(outbound)
            db.session.flush()
            for item, order, quantity in conversions:
                price = round_to_2_decimals(item.price or 0)
                contract_id, contract_no, project_name = resolve_item_contract(order, source_purchase_order_item=item)
                db.session.add(OutOrderItem(
                    out_order_id=outbound.id,
                    material_id=item.material_id,
                    source_sales_order_item_id=item.id,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                    contract_id=contract_id,
                    contract_no=contract_no,
                    project_name=project_name,
                    remark=f'来源销售订单 {order.order_no}',
                ))
                order.shipment_order_no = outbound.order_no
            recalculate_order_total(outbound)
            response = {'status': 'success', 'id': outbound.id, 'order_no': outbound.order_no,
                        'redirect_url': url_for('out_order_detail', id=outbound.id)}
            stage_document_response(response)
            db.session.commit()
            log_operation('销售订单选单生成销售出库单', f'{", ".join(order_nos)} -> {outbound.order_no}', 'out_order', outbound.id)
            return jsonify(response)
        except Exception:
            db.session.rollback()
            app.logger.exception('销售订单选单生成销售出库单失败')
            return jsonify({'status': 'error', 'msg': '生成销售出库草稿失败，请稍后重试'}), 500

    @app.route('/sales/add')
    @require_role('warehouse', 'sales')
    @login_required
    def sales_order_add_page():
        from flask import abort
        from flask_login import current_user
        if current_user.role not in ('admin', 'warehouse', 'sales'):
            abort(403)
        from datetime import date
        from sqlalchemy.orm import joinedload
        from app import (Customer, Employee, Material, generate_sales_order_no,
                         get_active_warehouses, material_selectable_filter,
                         serialize_material_without_stock)
        return render_template('sales_order_add.html', order_no=generate_sales_order_no(), order_date=date.today().isoformat(), customers=Customer.query.order_by(Customer.code.asc()).all(), warehouses=get_active_warehouses(), materials=[
            dict(serialize_material_without_stock(material),
                 whole_device=bool(material.category and material.category.name in ('配电柜', '配电箱')))
            for material in Material.query.options(joinedload(Material.unit), joinedload(Material.category))
                .filter(material_selectable_filter(False)).order_by(Material.code.asc()).limit(500).all()
        ], employees=Employee.query.order_by(Employee.id.asc()).all(), default_tax_rate=0.13)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/add', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    @web_document_idempotent
    def sales_order_add():
        from app import resolve_document_batch_no
        from datetime import date, datetime
        from flask_login import current_user
        from app import (Customer, Employee, Material, SalesOrder, SalesOrderItem,
                         generate_sales_order_no, log_operation, parse_float_value,
                         recalculate_sales_order, round_to_2_decimals, validate_sales_warehouse)
        payload = request.get_json(silent=True) or request.form
        order_no = ''
        try:
            customer_id = int(payload.get('customer_id') or 0)
            customer = db.session.get(Customer, customer_id)
            if not customer:
                return jsonify({'status': 'error', 'msg': '请选择客户'}), 400
            items = payload.get('items', [])
            if isinstance(items, str):
                items = json.loads(items or '[]')
            if not items:
                return jsonify({'status': 'error', 'msg': '请至少添加一条销售明细'}), 400
            salesperson_id = int(payload.get('salesperson_id') or 0) if payload.get('salesperson_id') else None
            if salesperson_id and not db.session.get(Employee, salesperson_id):
                salesperson_id = None
            warehouse, warehouse_error = validate_sales_warehouse(
                payload.get('warehouse'), payload.get('warehouse_id')
            )
            if warehouse_error:
                return jsonify({'status': 'error', 'msg': warehouse_error}), 400
            from services.sales_contracts import _sales_contract_plan
            try:
                common, contracts = _sales_contract_plan(payload, items)
            except ValueError as error:
                return jsonify({'status': 'error', 'msg': str(error)}), 400
            order_no = generate_sales_order_no()
            order = SalesOrder(
                order_no=order_no,
                customer_id=customer.id,
                operator_id=current_user.id,
                date=datetime.strptime(payload.get('date') or date.today().isoformat(), '%Y-%m-%d').date(),
                delivery_date=datetime.strptime(payload.get('delivery_date'), '%Y-%m-%d').date() if payload.get('delivery_date') else None,
                warehouse=warehouse.name,
                warehouse_id=warehouse.id,
                remark=(payload.get('remark') or '').strip(),
                salesperson_id=salesperson_id,
                project_no=(payload.get('project_no') or '').strip() or None,
                currency=(payload.get('currency') or '').strip() or 'CNY',
                settlement_method=(payload.get('settlement_method') or '').strip() or None,
                contract_id=common[0], contract_no=common[1], project_name=common[2],
                status='draft',
            )
            db.session.add(order)
            db.session.flush()
            for data, contract in zip(items, contracts):
                material = Material.query.filter_by(code=(data.get('code') or data.get('material_code') or '').strip()).first()
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, data.get('quantity'))
                except ValueError as error:
                    db.session.rollback()
                    return jsonify(status='error', msg=str(error)), 400
                quantity = round_to_2_decimals(parse_float_value(data.get('quantity'), 0))
                if not material or quantity <= 0:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '物料编码不存在或数量无效'}), 400
                if (material.status or 'active') != 'active':
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '物料已停用，不能新增销售明细'}), 400
                from utils import parse_non_negative_price
                parsed_price, price_err = parse_non_negative_price(
                    data.get('price'), default=(material.price or 0), field_label='单价',
                )
                if price_err:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': price_err}), 400
                price = round_to_2_decimals(parsed_price)
                tax_rate = parse_float_value(data.get('tax_rate'), 0.13)
                if tax_rate < 0:
                    tax_rate = 0
                batch_no, batch_error = resolve_document_batch_no(data.get('batch_no'))
                if batch_error:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': batch_error}), 400
                db.session.add(SalesOrderItem(
                    sales_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                    tax_rate=tax_rate,
                    batch_no=batch_no,
                    serial_no=(data.get('serial_no') or '').strip() or None,
                    remark=(data.get('remark') or '').strip() or None,
                    contract_id=contract[0], contract_no=contract[1], project_name=contract[2],
                ))
            recalculate_sales_order(order)
            # STOCK-TRUTH-P16：下单软校验（提示不阻断）——仓库级可用量不足时
            # 响应携带 warnings，前端 showToast 提示后延迟跳转（本系统页面层
            # 不渲染 flash，提示通道是 JSON -> showToast）。
            qty_by_material_id = {}
            for item_row in order.items:
                qty_by_material_id[item_row.material_id] = sales_quantity(
                    qty_by_material_id.get(item_row.material_id, 0) + float(item_row.quantity or 0))
            shortage_warnings = _sales_stock_shortage_warnings(warehouse, qty_by_material_id)
            db.session.flush()
            stage_document_response({'status': 'success', 'id': order.id, 'order_no': order.order_no, 'warnings': shortage_warnings})
            db.session.commit()
            log_operation('保存销售订单', f'销售订单：{order.order_no}', 'sales_order', order.id)
            return jsonify({'status': 'success', 'id': order.id, 'order_no': order.order_no,
                            'warnings': shortage_warnings})
        except IntegrityError:
            db.session.rollback()
            # The unique constraint arbitrates simultaneous saves; never reuse a draft by number.
            if order_no and SalesOrder.query.filter_by(order_no=order_no).first() is not None:
                return jsonify({'status': 'error', 'msg':
                                '销售订单号已存在，不能覆盖原单据。请刷新新增页面后重试；编辑原单请从原单据打开。'}), 409
            app.logger.exception('保存销售订单失败')
            return jsonify({'status': 'error', 'msg': '保存失败，请稍后重试'}), 500
        except (ValueError, TypeError, json.JSONDecodeError):
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '日期或明细格式不正确'}), 400
        except Exception:
            db.session.rollback()
            app.logger.exception('保存销售订单失败')
            return jsonify({'status': 'error', 'msg': '保存失败，请稍后重试'}), 500

    @app.route('/sales/<int:id>')
    @login_required
    def sales_order_detail(id):
        from datetime import date
        from flask_login import current_user
        from sqlalchemy.orm import joinedload
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, DocumentPushLine,
                         InOrder, InOrderItem, Material, OutOrder, OutOrderItem,
                         SalesOrder, SalesOrderItem, STOCK_COMPARE_EPSILON, WorkOrder, round_to_2_decimals,
                         sales_shipment_status_label, sales_status_label)
        from services.work_order_service import compute_sales_order_pushable_wo_lines
        order = SalesOrder.query.options(joinedload(SalesOrder.customer), joinedload(SalesOrder.salesperson), joinedload(SalesOrder.operator), joinedload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.unit)).get_or_404(id)
        from models import SalesQuotation
        source_quote = SalesQuotation.query.filter_by(sales_order_id=order.id).first()
        item_ids = [item.id for item in order.items]
        out_filter = db.or_(
            OutOrder.source_sales_order_id == order.id,
            OutOrder.purpose == f'来源销售订单 {order.order_no}',
        )
        if item_ids:
            row_linked_out_ids = [
                row[0] for row in db.session.query(OutOrderItem.out_order_id)
                .filter(OutOrderItem.source_sales_order_item_id.in_(item_ids))
                .distinct().all()
            ]
            if row_linked_out_ids:
                out_filter = db.or_(out_filter, OutOrder.id.in_(row_linked_out_ids))
        related_sales_out_orders = OutOrder.query.options(
            joinedload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
        ).filter(
            out_filter,
            OutOrder.business_type == '销售出库',
        ).order_by(OutOrder.date.desc(), OutOrder.id.desc()).all()
        # 第7项：准确统计当前待处理销售出库草稿对各订单行的占用量与剩余可新建上限
        pending_sales_outbound_orders = [o for o in related_sales_out_orders if o.status == 'pending']
        pending_draft_qty_by_item = {item.id: 0.0 for item in order.items}
        items_by_material = {}
        for item in order.items:
            items_by_material.setdefault(item.material_id, []).append(item.id)
        for draft in pending_sales_outbound_orders:
            for out_item in (draft.items or ()):
                sid = out_item.source_sales_order_item_id
                if sid in pending_draft_qty_by_item:
                    pending_draft_qty_by_item[sid] = sales_quantity(
                        pending_draft_qty_by_item[sid] + float(out_item.quantity or 0)
                    )
                elif not sid and draft.source_sales_order_id == order.id:
                    cands = items_by_material.get(out_item.material_id, [])
                    if len(cands) == 1:
                        pending_draft_qty_by_item[cands[0]] = sales_quantity(
                            pending_draft_qty_by_item[cands[0]] + float(out_item.quantity or 0)
                        )
        creatable_qty_by_item = {}
        for item in order.items:
            unshipped = max(0.0, sales_quantity((item.quantity or 0) - (item.shipped_quantity or 0)))
            occupied = pending_draft_qty_by_item.get(item.id, 0.0)
            creatable = sales_quantity(max(0.0, unshipped - occupied))
            creatable_qty_by_item[item.id] = 0.0 if creatable <= STOCK_COMPARE_EPSILON else creatable
        # 追溯关联销售退货入库单，汇总已退货与净实发数量
        ret_conds = [InOrder.source_sales_order_id == order.id]
        if item_ids:
            ret_conds.append(InOrderItem.source_sales_order_item_id.in_(item_ids))
        related_sales_return_orders = InOrder.query.options(
            joinedload(InOrder.items),
        ).outerjoin(InOrderItem, InOrderItem.in_order_id == InOrder.id).filter(
            InOrder.business_type.in_(('销售退货入库', '销售退货')),
            db.or_(*ret_conds),
        ).distinct().order_by(InOrder.date.desc(), InOrder.id.desc()).all()
        returned_qty_by_item = {item.id: 0.0 for item in order.items}
        total_returned_qty = 0.0
        return_totals = {}
        for ret_in in related_sales_return_orders:
            # 合并退货按原销售行拆开显示。旧单只有在单头明确指向本单时才可按唯一物料回查。
            own_qty = own_amount = 0.0
            for ret_item in ret_in.items:
                sid = ret_item.source_sales_order_item_id
                if sid and sid not in returned_qty_by_item:
                    continue
                if not sid:
                    if ret_in.source_sales_order_id != order.id:
                        continue
                    candidates = items_by_material.get(ret_item.material_id, [])
                    if len(candidates) == 1:
                        sid = candidates[0]
                qty = float(ret_item.quantity or 0)
                if qty <= 0:
                    continue
                own_qty = sales_quantity(own_qty + qty)
                own_amount += float(ret_item.amount or 0)
                if ret_in.status == 'completed' and sid in returned_qty_by_item:
                    returned_qty_by_item[sid] = sales_quantity(returned_qty_by_item[sid] + qty)
            if ret_in.status == 'completed':
                total_returned_qty = sales_quantity(total_returned_qty + own_qty)
            return_totals[ret_in.id] = (own_qty, round_to_2_decimals(own_amount))
        total_shipped_qty = sales_quantity(sum(float(item.shipped_quantity or 0) for item in order.items))
        sales_return_summary = {
            'shipped_qty': total_shipped_qty,
            'returned_qty': total_returned_qty,
            'net_shipped_qty': sales_quantity(max(0.0, total_shipped_qty - total_returned_qty)),
        }
        # 跨订单退货没有唯一销售单头，沿有效的退货行 → 补发行关联核对，不按客户或物料猜测。
        replacement_amounts = {}
        if related_sales_return_orders and item_ids:
            linked_rows = (db.session.query(AfterSaleOutOrderItem)
                .join(AfterSaleOutOrder, AfterSaleOutOrder.id == AfterSaleOutOrderItem.after_sale_out_order_id)
                .join(DocumentPushLine, db.and_(
                    DocumentPushLine.target_item_id == AfterSaleOutOrderItem.id,
                    DocumentPushLine.target_document_id == AfterSaleOutOrder.id,
                    DocumentPushLine.target_document_no == AfterSaleOutOrder.order_no))
                .join(InOrderItem, InOrderItem.id == DocumentPushLine.source_item_id)
                .join(InOrder, db.and_(InOrder.id == InOrderItem.in_order_id,
                                      InOrder.id == DocumentPushLine.source_document_id,
                                      InOrder.order_no == DocumentPushLine.source_document_no))
                .filter(DocumentPushLine.source_document_type == 'sales_return',
                        DocumentPushLine.target_document_type == 'after_sale_out',
                        DocumentPushLine.status == 'active', InOrder.status == 'completed',
                        InOrder.business_type == '销售退货入库',
                        InOrderItem.source_sales_order_item_id.in_(item_ids)).distinct().all())
            for row in linked_rows:
                target_id = row.after_sale_out_order_id
                replacement_amounts[target_id] = replacement_amounts.get(target_id, 0.0) + float(row.amount or 0)
        related_after_sale_orders = AfterSaleOutOrder.query.filter(
            db.or_(AfterSaleOutOrder.source_sales_order_id == order.id,
                   AfterSaleOutOrder.id.in_(list(replacement_amounts))),
        ).order_by(AfterSaleOutOrder.date.desc(), AfterSaleOutOrder.id.desc()).all()
        related_work_orders = WorkOrder.query.filter(
            db.or_(WorkOrder.source_sales_order_id == order.id,
                   WorkOrder.source_sales_order_item_id.in_(item_ids)),
        ).order_by(WorkOrder.id.desc()).all()
        finished_receipts_by_work_order = {}
        work_order_ids = [work.id for work in related_work_orders if work.source_sales_order_item_id in item_ids]
        if work_order_ids:
            finished_receipts = InOrder.query.filter(
                InOrder.source_work_order_id.in_(work_order_ids),
                InOrder.business_type == '产品入库',
            ).order_by(InOrder.date.desc(), InOrder.id.desc()).all()
            for receipt in finished_receipts:
                finished_receipts_by_work_order.setdefault(receipt.source_work_order_id, []).append(receipt)
        receipt_handoff = None
        receipt_id = request.args.get('from_product_receipt', type=int)
        if receipt_id:
            from app import validate_sales_warehouse
            from services.work_order_sales import (
                find_unreconciled_work_order_shipment,
                resolve_work_order_receipt_sales_line,
            )
            receipt = db.session.get(InOrder, receipt_id)
            line, _ = resolve_work_order_receipt_sales_line(receipt) if receipt else (None, '')
            if line and line.sales_order_id == order.id and receipt.status == 'completed':
                warehouse, warehouse_error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
                conflict = find_unreconciled_work_order_shipment([line.id])
                quantity = 0
                if (current_user.role in ('admin', 'warehouse', 'sales') and warehouse and not conflict
                        and order.status == 'confirmed' and order.shipment_status not in ('shipped', 'closed')
                        and not pending_sales_outbound_orders):
                    receipt_qty = sum(max(0, item.quantity or 0) for item in receipt.items
                                      if item.material_id == line.material_id)
                    quantity = sales_quantity(min(receipt_qty, creatable_qty_by_item[line.id]))
                    shortages = _sales_push_shortages(warehouse, {line.material_id: quantity}, order_id=order.id)
                    if shortages:
                        quantity = max(0, min(quantity, shortages[0][2]))
                receipt_handoff = dict(receipt=receipt, item_id=line.id, quantity=quantity, conflict=conflict,
                                       warehouse=warehouse, warehouse_error=warehouse_error)
        from app import BOM
        active_boms = BOM.query.filter(BOM.status == 'active').order_by(BOM.id.asc()).all()
        active_bom_by_code = {}
        for b in active_boms:
            pcode = (b.product_code or '').strip()
            if pcode:
                info = active_bom_by_code.setdefault(pcode, {'options': []})
                info['options'].append({'id': b.id, 'bom_no': b.bom_no, 'version': b.version})
                info['id'] = b.id if len(info['options']) == 1 else None
                info['bom_no'] = b.bom_no if info['id'] else None
        from services.work_order_service import sales_work_reservations
        existing_wo_qty_by_item = sales_work_reservations(order.items, related_work_orders)
        pushable_wo_lines = compute_sales_order_pushable_wo_lines(
            [
                {
                    'id': item.id,
                    'material_id': item.material_id,
                    'material_code': item.material.code if item.material else '',
                    'material_name': item.material.name if item.material else '',
                    'spec': item.material.spec if item.material else '',
                    'unit': item.material.unit.name if item.material and item.material.unit else '',
                    'quantity': float(item.quantity or 0),
                    'shipped_quantity': float(item.shipped_quantity or 0),
                }
                for item in (order.items or ())
            ],
            existing_wo_qty_by_item,
            active_bom_by_code,
        )
        from services.document_contracts import document_terms, line_terms
        from app import get_active_warehouses
        return render_template(
            'sales_order_detail.html', bom_choices=active_bom_by_code, wo_warehouses=get_active_warehouses(), contract_labels=document_terms(order), line_terms=line_terms,
            source_quote=source_quote,
            order=order,
            related_sales_out_orders=related_sales_out_orders,
            related_sales_return_orders=related_sales_return_orders,
            returned_qty_by_item=returned_qty_by_item,
            sales_return_summary=sales_return_summary,
            pending_sales_outbound_orders=pending_sales_outbound_orders,
            pending_draft_qty_by_item=pending_draft_qty_by_item,
            creatable_qty_by_item=creatable_qty_by_item,
            related_after_sale_orders=related_after_sale_orders,
            return_totals=return_totals, replacement_amounts=replacement_amounts,
            related_work_orders=related_work_orders,
            finished_receipts_by_work_order=finished_receipts_by_work_order,
            receipt_handoff=receipt_handoff,
            pushable_wo_lines=pushable_wo_lines,
            today=date.today(),
            status_label=sales_status_label,
            shipment_status_label=sales_shipment_status_label,
        )

    @app.route('/sales/<int:id>/edit', methods=['GET'])
    @require_role('warehouse', 'sales')
    @login_required
    def sales_order_edit_page(id):
        from flask import abort
        from flask_login import current_user
        if current_user.role not in ('admin', 'warehouse', 'sales'):
            abort(403)
        from sqlalchemy.orm import joinedload
        from app import (Customer, Employee, Material, SalesOrder, SalesOrderItem, Warehouse,
                         material_selectable_filter, serialize_material_without_stock)
        order = SalesOrder.query.options(joinedload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.unit)).get_or_404(id)
        if order.status != 'draft':
            flash('仅草稿状态的销售订单可修改，请先反确认或新建订单', 'warning')
            return redirect(url_for('sales_order_detail', id=id))
        customers = Customer.query.order_by(Customer.code.asc()).all()
        employees = Employee.query.order_by(Employee.id.asc()).all()
        warehouses = Warehouse.query.order_by(Warehouse.id.asc()).all()
        materials = Material.query.options(joinedload(Material.unit)).filter(
            material_selectable_filter(False)).order_by(Material.code.asc()).limit(500).all()
        _loaded_ids = {m.id for m in materials}
        _need_ids = {it.material_id for it in (order.items or []) if it.material_id and it.material_id not in _loaded_ids}
        if _need_ids:
            materials.extend(
                Material.query.options(joinedload(Material.unit))
                .filter(material_selectable_filter(False), Material.id.in_(_need_ids))
                .all()
            )
        material_list = [
            dict(serialize_material_without_stock(m),
                 whole_device=bool(m.category and m.category.name in ('配电柜', '配电箱')))
            for m in materials
        ]
        # 已有明细项转 JSON 供前端回填
        from services.document_contracts import line_terms
        existing_items = [{'line_id': item.id, 'amount': item.amount, 'tax_included_amount': item.tax_included_amount, 'untaxed_amount': item.untaxed_amount, 'tax_amount': item.tax_amount, 'code': item.material.code if item.material else '', 'material': serialize_material_without_stock(item.material) if item.material else None, 'quantity': item.quantity, 'price': item.price, 'tax_rate': item.tax_rate, 'batch_no': item.batch_no or '', 'serial_no': item.serial_no or '', 'remark': item.remark or '', 'contract_id': cid, 'contract_no': number, 'project_name': project}
                          for item in order.items for cid, number, project in [line_terms(item, order)]]
        from app import price_dimension_enabled
        if not price_dimension_enabled():
            for row in existing_items:
                for key in ('amount', 'price', 'tax_included_amount', 'untaxed_amount', 'tax_amount'):
                    row.pop(key, None)
        return render_template('sales_order_edit.html', order=order, customers=customers, employees=employees, warehouses=warehouses, materials=materials, material_list=material_list, existing_items=existing_items, default_tax_rate=0.13)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/<int:id>/edit', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def sales_order_edit(id):
        from app import resolve_document_batch_no
        from datetime import date, datetime
        from app import (Customer, Employee, InOrder, InOrderItem, Material, OutOrder, OutOrderItem,
                         SalesOrder, SalesOrderItem, STOCK_COMPARE_EPSILON, WorkOrder,
                         log_operation, parse_float_value, recalculate_sales_order,
                         round_to_2_decimals, validate_sales_warehouse)
        order = SalesOrder.query.get_or_404(id)
        if order.status != 'draft':
            return jsonify({'status': 'error', 'msg': '仅草稿状态的销售订单可修改'}), 400
        payload = request.get_json(silent=True) or request.form
        try:
            customer_id = int(payload.get('customer_id') or 0)
            customer = db.session.get(Customer, customer_id)
            if not customer:
                return jsonify({'status': 'error', 'msg': '请选择客户'}), 400
            items = payload.get('items', [])
            if isinstance(items, str):
                items = json.loads(items or '[]')
            if not items:
                return jsonify({'status': 'error', 'msg': '请至少保留一条销售明细'}), 400
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise ValueError('销售明细格式不正确')
            original_rows = list(order.items)
            original_by_id = {item.id: item for item in original_rows}
            original_ids = list(original_by_id)
            # 草稿异常保留了下游或已发记录时，不得改行身份/数量或拆掉来源链。
            linked = (any((item.shipped_quantity or 0) > STOCK_COMPARE_EPSILON for item in original_rows)
                      or OutOrder.query.filter(db.or_(OutOrder.source_sales_order_id == order.id,
                          OutOrder.purpose == f'来源销售订单 {order.order_no}')).first()
                      or InOrder.query.filter_by(source_sales_order_id=order.id).first())
            if original_ids and not linked:
                linked = (OutOrderItem.query.filter(OutOrderItem.source_sales_order_item_id.in_(original_ids)).first()
                          or InOrderItem.query.filter(InOrderItem.source_sales_order_item_id.in_(original_ids)).first())
            if linked:
                return jsonify({'status': 'error', 'msg': '销售订单已有发货或关联出入库单，请先核对关联单据，不能编辑明细'}), 409
            work = WorkOrder.query.filter(db.or_(WorkOrder.source_sales_order_id == order.id,
                                                  WorkOrder.source_sales_order_item_id.in_(original_ids))).first()
            if work:
                return jsonify({'status': 'error', 'msg': f'销售订单已关联工单 {work.work_order_no}，请先核对来源'}), 409
            identified = any('line_id' in data for data in items)
            submitted_ids = []
            if identified:
                if not getattr(g, 'document_edit_guard', False):
                    return jsonify({'status': 'error', 'msg': '缺少销售单据版本，请刷新后重试'}), 409
                for data in items:
                    line_id = _sales_edit_line_id(data.get('line_id'))
                    if line_id is not None and (line_id not in original_by_id or line_id in submitted_ids):
                        return jsonify({'status': 'error', 'msg': '销售明细归属或标识已变化，请刷新后重试'}), 400
                    submitted_ids.append(line_id)
            salesperson_id = int(payload.get('salesperson_id') or 0) if payload.get('salesperson_id') else None
            if salesperson_id and not db.session.get(Employee, salesperson_id):
                salesperson_id = None
            warehouse, warehouse_error = validate_sales_warehouse(
                payload.get('warehouse'), payload.get('warehouse_id')
            )
            if warehouse_error:
                return jsonify({'status': 'error', 'msg': warehouse_error}), 400
            from services.sales_contracts import _sales_contract_plan
            previous = [original_by_id.get(line_id) for line_id in submitted_ids]
            try:
                common, contracts = _sales_contract_plan(payload, items, order, previous)
            except ValueError as error:
                return jsonify({'status': 'error', 'msg': str(error)}), 400
            # 更新订单头
            order.customer_id = customer.id
            order.date = datetime.strptime(payload.get('date') or date.today().isoformat(), '%Y-%m-%d').date()
            order.delivery_date = datetime.strptime(payload.get('delivery_date'), '%Y-%m-%d').date() if payload.get('delivery_date') else None
            order.warehouse = warehouse.name
            order.warehouse_id = warehouse.id
            order.remark = (payload.get('remark') or '').strip()
            order.salesperson_id = salesperson_id
            order.project_no = (payload.get('project_no') or '').strip() or None
            order.currency = (payload.get('currency') or '').strip() or 'CNY'
            order.settlement_method = (payload.get('settlement_method') or '').strip() or None
            order.contract_id, order.contract_no, order.project_name = common
            # 新页面使用已签名单据中的行ID；旧无ID请求仍是明确整单替换，不猜物料匹配。
            historical_material_rows = Counter(item.material_id for item in original_rows)
            legacy_batches = Counter((item.material_id, item.batch_no) for item in original_rows
                                     if not identified and item.batch_no)
            if not identified:
                if any(getattr(line, 'equipment', ()) for line in original_rows):
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '订单已有逐台设备，请重新打开订单编辑页保留原明细行'}), 409
                SalesOrderItem.query.filter_by(sales_order_id=order.id).delete()
                db.session.flush()
            final_rows = []
            financial_change = identified and set(filter(None, submitted_ids)) != set(original_by_id)
            for row_index, data in enumerate(items):
                old_line = original_by_id.get(submitted_ids[row_index]) if identified else None
                material = Material.query.filter_by(code=(data.get('code') or data.get('material_code') or '').strip()).first()
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, data.get('quantity'))
                except ValueError as error:
                    db.session.rollback()
                    return jsonify(status='error', msg=str(error)), 400
                raw_quantity = parse_float_value(data.get('quantity'), None)
                quantity = round_to_2_decimals(raw_quantity)
                if not material or raw_quantity is None:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '物料编码不存在或数量无效'}), 400
                same_material = old_line is not None and old_line.material_id == material.id
                if old_line is not None and not same_material and getattr(old_line, 'equipment', ()):
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '请先处理此销售行登记的逐台设备，再更换成品编码'}), 409
                if (material.status or 'active') != 'active':
                    if (identified and not same_material) or (not identified and historical_material_rows[material.id] <= 0):
                        db.session.rollback()
                        return jsonify({'status': 'error', 'msg': '物料已停用，只能保留本单原有关联行，不能新增'}), 400
                    historical_material_rows[material.id] -= 1
                from app import price_dimension_enabled
                price_input = data.get('price')
                if not price_dimension_enabled() and same_material:
                    price_input = old_line.price
                price_missing = price_input is None or (isinstance(price_input, str) and not price_input.strip())
                if (old_line is not None and old_line.price is None and not price_missing
                        and (isinstance(price_input, bool) or parse_float_value(price_input, None) is None)):
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '该历史明细缺少单价，请明确填写有效非负单价（可填0）'}), 400
                raw_price = parse_float_value(price_input, material.price or 0)
                price = round_to_2_decimals(raw_price)
                tax_rate = parse_float_value(data.get('tax_rate'), 0.13)
                if not price_dimension_enabled() and same_material:
                    tax_rate = old_line.tax_rate if old_line.tax_rate is not None else 0.13
                if tax_rate < 0:
                    tax_rate = 0
                quantity_unchanged = same_material and _sales_edit_number_unchanged(raw_quantity, old_line.quantity)
                price_unchanged = same_material and (
                    (old_line.price is None and price_missing)
                    or (old_line.price is not None and _sales_edit_number_unchanged(raw_price, old_line.price)))
                tax_unchanged = same_material and _sales_edit_number_unchanged(tax_rate, old_line.tax_rate, 0.13)
                row_financial_change = not (quantity_unchanged and price_unchanged and tax_unchanged)
                if old_line is not None and old_line.price is None and price_unchanged and row_financial_change:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '该历史明细缺少单价，修改数量或税率前请明确填写单价（可填0）'}), 400
                if quantity_unchanged:
                    quantity = old_line.quantity
                if quantity <= 0:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '物料编码不存在或数量无效'}), 400
                if price_unchanged:
                    price = old_line.price
                if tax_unchanged:
                    tax_rate = old_line.tax_rate
                line = old_line or SalesOrderItem(sales_order_id=order.id, material_id=material.id,
                                                  quantity=quantity, price=price, tax_rate=tax_rate)
                line.material_id = material.id
                line.quantity = quantity
                line.price = price
                line.tax_rate = tax_rate
                financial_fields = ('amount', 'tax_included_amount', 'untaxed_amount', 'tax_amount', 'untaxed_price')
                if row_financial_change or any(getattr(line, field) is None for field in financial_fields):
                    stored_included = line.tax_included_amount
                    if not stored_included and line.amount is not None:
                        stored_included = line.amount
                    values = _sales_edit_financial_values(quantity, price, tax_rate,
                        included_amount=stored_included if not row_financial_change else None)
                    for field, value in values.items():
                        if row_financial_change or getattr(line, field) is None:
                            setattr(line, field, value)
                previous_batch = old_line.batch_no if same_material else None
                if not identified and legacy_batches:
                    batch_key = (material.id, data.get('batch_no'))
                    if legacy_batches[batch_key] > 0:
                        previous_batch = batch_key[1]
                        legacy_batches[batch_key] -= 1
                    elif not data.get('batch_no') and any(mid == material.id and count for (mid, _), count in legacy_batches.items()):
                        from app import get_system_setting_bool
                        if not get_system_setting_bool('batch_management_enabled'):
                            db.session.rollback()
                            return jsonify({'status': 'error', 'msg': '原销售明细有批次号，请刷新后再保存'}), 409
                line.batch_no, batch_error = resolve_document_batch_no(data.get('batch_no', previous_batch), previous_batch)
                if batch_error:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': batch_error}), 400
                line.serial_no = (data.get('serial_no') or '').strip() or None
                line.remark = (data.get('remark') or '').strip() or None
                line.contract_id, line.contract_no, line.project_name = contracts[row_index]
                if old_line is None:
                    db.session.add(line)
                final_rows.append(line)
                financial_change = financial_change or row_financial_change
            if identified:
                for old_line in original_rows:
                    if old_line.id not in submitted_ids:
                        db.session.delete(old_line)
                # 元数据编辑保留历史头行差异；确实改了明细财务时，按保留/新算的行金额合计。
                if financial_change:
                    order.total_amount = round_to_2_decimals(sum(float(line.tax_included_amount or line.amount or 0) for line in final_rows))
                    order.untaxed_amount = round_to_2_decimals(sum(float(line.untaxed_amount or 0) for line in final_rows))
                    order.tax_amount = round_to_2_decimals(sum(float(line.tax_amount or 0) for line in final_rows))
                recalculate_sales_order(order, recalculate_amounts=False)
            else:
                recalculate_sales_order(order)
            # STOCK-TRUTH-P16：改单软校验（提示不阻断），响应携带 warnings。草稿本不占用，
            # exclude 自身仅作防御（未来放开已确认订单编辑时口径自动正确）。
            qty_by_material_id = {}
            for item_row in order.items:
                qty_by_material_id[item_row.material_id] = sales_quantity(
                    qty_by_material_id.get(item_row.material_id, 0) + float(item_row.quantity or 0))
            shortage_warnings = _sales_stock_shortage_warnings(
                warehouse, qty_by_material_id, exclude_sales_order_id=order.id)
            db.session.commit()
            log_operation('修改销售订单', f'销售订单：{order.order_no}', 'sales_order', order.id)
            return jsonify({'status': 'success', 'id': order.id, 'order_no': order.order_no,
                            'warnings': shortage_warnings})
        except (ValueError, TypeError, json.JSONDecodeError):
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '日期或明细格式不正确'}), 400
        except Exception:
            db.session.rollback()
            app.logger.exception('修改销售订单失败')
            return jsonify({'status': 'error', 'msg': '保存失败，请稍后重试'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/<int:id>/confirm', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def confirm_sales_order(id):
        from sqlalchemy.orm import selectinload
        from app import SalesOrder, _acquire_order_write_lock, log_operation, validate_sales_warehouse
        order = SalesOrder.query.get_or_404(id)
        if order.status != 'draft' or not order.items:
            return jsonify({'status': 'error', 'msg': '只有有明细的草稿订单可以确认'}), 400
        locked, lock_ok = _acquire_order_write_lock(SalesOrder, id, 'draft', selectinload(SalesOrder.items))
        if not lock_ok or locked is None:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '销售订单状态已变更，请刷新后重试'}), 409
        order = locked
        if not order.items:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '只有有明细的草稿订单可以确认'}), 400
        if any(not row.material or row.material.status == 'inactive' for row in order.items):
            db.session.rollback()
            return jsonify(status='error', msg='销售订单含已停用或不存在的物料，请先核对明细'), 400
        warehouse, warehouse_error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
        if warehouse_error:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': warehouse_error}), 400
        order.warehouse = warehouse.name
        order.warehouse_id = warehouse.id
        order.status = 'confirmed'
        db.session.commit()
        log_operation('确认销售订单', f'销售订单：{order.order_no}', 'sales_order', order.id)
        return jsonify({'status': 'success', 'msg': '销售订单已确认'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/<int:id>/create_outbound', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def create_sales_outbound_draft(id):
        from sqlalchemy.orm import joinedload
        from app import (_acquire_order_write_lock, SalesOrder, SalesOrderItem,
                         STOCK_COMPARE_EPSILON, build_sales_outbound_draft,
                         log_operation, parse_float_value, round_to_2_decimals,
                         validate_sales_warehouse)
        # SALES-AUDIT-003：加写锁并重读状态，防止并发重复下推导致超扣。
        # 对照 create_sales_outbound_from_selection 的 BEGIN IMMEDIATE / FOR UPDATE。
        order, lock_ok = _acquire_order_write_lock(
            SalesOrder, id, ('confirmed', 'closed'),
            joinedload(SalesOrder.items).joinedload(SalesOrderItem.material),
        )
        if not lock_ok:
            return jsonify({'status': 'error', 'msg': '请先确认销售订单或订单已被并发修改'}), 400
        if order.shipment_status == 'closed':
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '该销售订单已尾差结案，请先重新打开后再生成出库草稿'}), 400
        warehouse, warehouse_error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
        if warehouse_error:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': warehouse_error}), 400
        order.warehouse = warehouse.name
        order.warehouse_id = warehouse.id
        try:
            payload = request.get_json(silent=True) or {}
            from app import location_management_enabled
            location = payload.get('location') if location_management_enabled() else ''
            if location_management_enabled() and (not isinstance(location, str) or not 1 <= len(location.strip()) <= 100):
                db.session.rollback()
                return jsonify(status='error', msg='请填写发货库位，最多100个字符'), 400
            selected_qty_by_item_id = None
            if isinstance(payload.get('items'), list):
                selected_qty_by_item_id = {}
                from services.device_quantities import check_device_quantity
                source_lines = {line.id: line for line in order.items}
                for row in payload['items']:
                    if not isinstance(row, dict):
                        continue
                    try:
                        item_id = int(row.get('sales_order_item_id') or row.get('item_id'))
                    except (TypeError, ValueError):
                        continue
                    if item_id not in source_lines:
                        db.session.rollback()
                        return jsonify(status='error', msg='请重新选择本订单的发货明细'), 400
                    try:
                        check_device_quantity(source_lines[item_id].material, row.get('quantity'))
                    except ValueError as error:
                        db.session.rollback()
                        return jsonify(status='error', msg=f'明细 {item_id}：{error}'), 400
                    quantity = parse_float_value(row.get('quantity'), 0)
                    if quantity != sales_quantity(quantity):
                        db.session.rollback()
                        return jsonify(status='error', msg='销售下推数量最多保留四位小数'), 400
                    if quantity > STOCK_COMPARE_EPSILON:
                        selected_qty_by_item_id[item_id] = sales_quantity(selected_qty_by_item_id.get(item_id, 0) + quantity)
            # STOCK-TRUTH-P16：下推硬校验（作业指令必须拦）——可用量（排除本单
            # 自身占用）不足时 400，不让工人到库位才发现没货。
            push_qty_by_material = {}
            for item in order.items:
                if selected_qty_by_item_id is None:
                    qty = sales_quantity((item.quantity or 0) - (item.shipped_quantity or 0))
                else:
                    qty = selected_qty_by_item_id.get(item.id)
                    if qty is None:
                        continue
                if qty and qty > STOCK_COMPARE_EPSILON:
                    push_qty_by_material[item.material_id] = sales_quantity(
                        push_qty_by_material.get(item.material_id, 0) + qty)
            if any(item.material_id in push_qty_by_material and
                   (not item.material or item.material.status == 'inactive') for item in order.items):
                db.session.rollback()
                return jsonify(status='error', msg='出库明细有停用物料，请先核对'), 400
            push_shortages = _sales_push_shortages(warehouse, push_qty_by_material, order_id=order.id)
            if push_shortages:
                db.session.rollback()
                _sname, _spush, _savail, _sgap = push_shortages[0]
                return jsonify({'status': 'error', 'msg': (
                    f'物料 {_sname} 在 {warehouse.name} 可用量 {_savail}，'
                    f'本次下推 {_spush}，缺口 {_sgap}，请先补货或调整数量')}), 400
            outbound, result = build_sales_outbound_draft(order, selected_qty_by_item_id)
            if result == 'invalid_selection':
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '请至少选择一条大于 0 的未发货明细'}), 400
            if result == 'over_quantity':
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '出库数量不能超过销售订单未发货数量'}), 400
            if result == 'completed':
                db.session.commit()
                return jsonify({'status': 'error', 'msg': '销售订单已全部发货'}), 400
            if result == 'created':
                outbound.location = location.strip()
            db.session.commit()
            log_operation('生成销售出库草稿', f'{order.order_no} -> {outbound.order_no}', 'out_order', outbound.id)
            return jsonify({'status': 'success', 'id': outbound.id, 'order_no': outbound.order_no, 'url': url_for('out_order_detail', id=outbound.id), 'existing': result == 'existing'})
        except Exception:
            db.session.rollback()
            app.logger.exception('生成销售出库草稿失败')
            return jsonify({'status': 'error', 'msg': '生成销售出库草稿失败，请稍后重试'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/batch_confirm', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def batch_confirm_sales_orders():
        from sqlalchemy.orm import selectinload
        from app import SalesOrder, _acquire_order_write_lock, log_operation, validate_sales_warehouse
        payload = request.get_json(silent=True) or {}
        raw_ids = payload.get('ids') or request.form.getlist('ids')
        ids = [int(value) for value in raw_ids if str(value).isdigit()]
        if not ids:
            return jsonify({'status': 'error', 'msg': '请先选择销售订单'}), 400
        confirmed = 0
        confirmed_orders = []
        skipped = []
        for oid in sorted(set(ids)):
            locked, lock_ok = _acquire_order_write_lock(SalesOrder, oid, 'draft', selectinload(SalesOrder.items))
            if not lock_ok or locked is None:
                db.session.rollback()
                existing = db.session.get(SalesOrder, oid)
                if existing:
                    skipped.append(existing.order_no)
                continue
            if not locked.items:
                db.session.rollback()
                skipped.append(locked.order_no)
                continue
            if any(not line.material or line.material.status == 'inactive' for line in locked.items):
                skipped.append(f'{locked.order_no}(物料已停用或不存在)')
                db.session.rollback()
                continue
            warehouse, warehouse_error = validate_sales_warehouse(locked.warehouse, locked.warehouse_id)
            if warehouse_error:
                db.session.rollback()
                skipped.append(f'{locked.order_no}(仓库无效)')
                continue
            locked.warehouse = warehouse.name
            locked.warehouse_id = warehouse.id
            locked.status = 'confirmed'
            locked.shipment_status = 'pending'
            db.session.commit()
            confirmed += 1
            confirmed_orders.append((locked.id, locked.order_no))
        for oid, order_no in confirmed_orders:
            log_operation('批量确认销售订单', f'销售订单：{order_no}', 'sales_order', oid)
        return jsonify({'status': 'success', 'msg': f'已确认 {confirmed} 张销售订单，跳过 {len(skipped)} 张', 'confirmed': confirmed, 'skipped': skipped})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/batch_create_outbound', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def batch_create_sales_outbound():
        from app import (_acquire_order_write_lock, SalesOrder, build_sales_outbound_draft,
                         log_operation, round_to_2_decimals, STOCK_COMPARE_EPSILON,
                         validate_sales_warehouse)
        payload = request.get_json(silent=True) or {}
        from app import location_management_enabled
        locations = payload.get('locations') or {}
        if not isinstance(locations, dict):
            return jsonify(status='error', msg='请按销售订单选择发货库位'), 400
        raw_ids = payload.get('ids') or request.form.getlist('ids')
        ids = [int(value) for value in raw_ids if str(value).isdigit()]
        if not ids:
            return jsonify({'status': 'error', 'msg': '请先选择销售订单'}), 400
        # SALES-AUDIT-003：逐张加写锁重读状态后下推，每张订单独立提交，
        # 防止并发重复生成草稿导致超扣。（_acquire_order_write_lock 内部会
        # 先 rollback 再 BEGIN IMMEDIATE，因此每张订单必须在同一锁事务内提交。）
        pre_orders = SalesOrder.query.filter(SalesOrder.id.in_(ids)).all()
        order_no_by_id = {o.id: o.order_no for o in pre_orders}
        created = []
        skipped = []
        for oid in ids:
            try:
                order, lock_ok = _acquire_order_write_lock(
                    SalesOrder, oid, ('confirmed', 'closed'),
                )
                if not lock_ok:
                    skipped.append(f'{order_no_by_id.get(oid, oid)}(状态不允许或已被并发修改)')
                    continue
                if order.shipment_status == 'shipped':
                    skipped.append(f'{order.order_no}(已全部发货)')
                    db.session.rollback()
                    continue
                if order.shipment_status == 'closed':
                    skipped.append(f'{order.order_no}(已尾差结案)')
                    db.session.rollback()
                    continue
                warehouse, warehouse_error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
                if warehouse_error:
                    skipped.append(f'{order.order_no}(仓库无效)')
                    db.session.rollback()
                    continue
                order.warehouse = warehouse.name
                order.warehouse_id = warehouse.id
                # STOCK-TRUTH-P16：批量下推同样硬校验，缺口单进 skipped（批量
                # 语义为尽力而为，不因单张缺口整批失败）。
                batch_qty_by_material = {}
                for item in order.items:
                    qty = sales_quantity((item.quantity or 0) - (item.shipped_quantity or 0))
                    if qty and qty > STOCK_COMPARE_EPSILON:
                        batch_qty_by_material[item.material_id] = sales_quantity(
                            batch_qty_by_material.get(item.material_id, 0) + qty)
                location = locations.get(str(oid)) if location_management_enabled() else ''
                if location_management_enabled() and (not isinstance(location, str) or not 1 <= len(location.strip()) <= 100):
                    skipped.append(f'{order.order_no}(请按单填写发货库位)')
                    db.session.rollback()
                    continue
                if any(item.material_id in batch_qty_by_material and
                       (not item.material or item.material.status == 'inactive') for item in order.items):
                    skipped.append(f'{order.order_no}(物料已停用)')
                    db.session.rollback()
                    continue
                batch_shortages = _sales_push_shortages(warehouse, batch_qty_by_material, order_id=order.id)
                if batch_shortages:
                    _sname, _spush, _savail, _sgap = batch_shortages[0]
                    skipped.append(f'{order.order_no}(库存不足：{_sname} 缺口 {_sgap})')
                    db.session.rollback()
                    continue
                outbound, result = build_sales_outbound_draft(order)
                if result == 'completed':
                    skipped.append(f'{order.order_no}(已全部发货)')
                    db.session.rollback()
                    continue
                if result == 'created':
                    outbound.location = location.strip()
                db.session.commit()
                created.append({'sales_order_no': order.order_no, 'outbound_id': outbound.id, 'outbound_no': outbound.order_no, 'existing': result == 'existing'})
            except Exception:
                db.session.rollback()
                app.logger.exception('批量生成销售出库草稿失败 order_id=%s', oid)
                skipped.append(f'{order_no_by_id.get(oid, oid)}(生成失败)')
        for item in created:
            log_operation('批量生成销售出库草稿', f"{item['sales_order_no']} -> {item['outbound_no']}", 'out_order', item['outbound_id'])
        return jsonify({'status': 'success', 'msg': f'生成 {len(created)} 张销售出库草稿，跳过 {len(skipped)} 张', 'created': created, 'skipped': skipped})

    @app.route('/sales/<int:id>/print')
    @login_required
    def print_sales_order(id):
        from services.document_contracts import document_terms, line_terms
        from app import get_system_setting_bool
        from sqlalchemy.orm import joinedload, selectinload
        from app import (Material, SalesOrder, SalesOrderItem, _fmt_date, _material_row_common,
                         _operator_name, _render_generic_document_print,
                         sales_shipment_status_label)
        order = SalesOrder.query.options(
            joinedload(SalesOrder.customer),
            joinedload(SalesOrder.salesperson),
            joinedload(SalesOrder.operator),
            selectinload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        rows = [_material_row_common(
            item,
            extra={
                'tax_rate': '{:.0f}%'.format((item.tax_rate or 0) * 100),
                'untaxed_amount': item.untaxed_amount or 0,
                'tax_amount': item.tax_amount or 0,
                'tax_included_amount': item.tax_included_amount or item.amount or 0,
                'batch_no': item.batch_no or '',
                'serial_no': item.serial_no or '',
                'contract_no': number or '-',
                'project_name': project or '-',
            },
        ) for item in order.items for _, number, project in [line_terms(item, order)]]
        number, project = document_terms(order)
        return _render_generic_document_print({
            'title': '销售订单',
            'subtitle': 'SALES ORDER',
            'number_label': '销售订单号',
            'number': order.order_no,
            'date_label': '订单日期',
            'date': _fmt_date(order.date),
            'status': order.status,
            'info': [
                ('客户名称', order.customer.name if order.customer else ''),
                ('交货日期', _fmt_date(order.delivery_date)),
                ('发货仓库', order.warehouse or ''),
                ('业务员', order.salesperson.name if order.salesperson else ''),
                ('项目号', order.project_no or ''),
                # SALES-AUDIT-009：补齐合同编号与工程名称
                ('合同编号', number),
                ('工程名称', project),
                ('币别', sales_statement_currency(order.currency) or '待核'),
                ('结算方式', order.settlement_method or ''),
                ('发货状态', sales_shipment_status_label(order.shipment_status)),
                ('制单人', _operator_name(order)),
                ('未税金额', f'{order.untaxed_amount or 0:.2f}'),
                ('税额', f'{order.tax_amount or 0:.2f}'),
                ('含税金额', f'{order.total_amount or 0:.2f}'),
            ],
            'remark': order.remark or '',
            'columns': [
                ('code', '物料编码', ''),
                ('name', '物料名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('quantity', '订单数量', 'right'),
                ('price', '含税单价', 'right money'),
                ('tax_rate', '税率', 'center'),
                ('untaxed_amount', '未税金额', 'right money'),
                ('tax_amount', '税额', 'right money'),
                ('tax_included_amount', '含税金额', 'right money'),
                *([('batch_no', '批次号', '')] if get_system_setting_bool('batch_management_enabled') else []),
                ('serial_no', '序列号', ''),
                ('contract_no', '合同编号', ''),
                ('project_name', '工程名称', ''),
                ('remark', '备注', ''),
            ],
            'rows': rows,
            'total_amount': order.total_amount or sum(row.get('tax_included_amount', 0) or 0 for row in rows),
            'signatures': ['制单', '销售确认', '仓库', '客户确认'],
        })

    @app.route('/sales/outbound')
    @login_required
    def sales_outbound_list():
        from sqlalchemy.orm import joinedload, selectinload
        from app import OutOrder, OutOrderItem, SalesOrderItem, Warehouse, price_dimension_enabled
        page = max(1, request.args.get('page', 1, type=int))
        requested_per_page = request.args.get('per_page', 30, type=int)
        per_page = requested_per_page if requested_per_page in (20, 50, 100, 200) else 30
        status = (request.args.get('status') or '').strip()
        search = (request.args.get('search') or '').strip()
        sort_by = request.args.get('sort', 'date')
        sort_order = request.args.get('order', 'desc')
        query = OutOrder.query.filter(OutOrder.business_type == '销售出库')
        warehouse_id = request.args.get('warehouse_id', type=int)
        if warehouse_id:
            selected = db.session.get(Warehouse, warehouse_id)
            query = query.filter(OutOrder.warehouse.in_({selected.name, selected.code}) if selected else db.false())
        query = _sales_outbound_documents(query, status, search)
        query = query.order_by(*_sales_outbound_sort(OutOrder, sort_by, sort_order))
        pagination = query.options(
            joinedload(OutOrder.source_sales_order),
            selectinload(OutOrder.items).joinedload(OutOrderItem.material),
            selectinload(OutOrder.items).joinedload(OutOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order),
        ).paginate(page=page, per_page=per_page, error_out=False)
        amount_labels = {}
        if price_dimension_enabled():
            for order in pagination.items:
                amounts = []
                for row in order.items:
                    source = row.source_sales_order_item.sales_order if row.source_sales_order_item else order.source_sales_order
                    amounts.append((source.currency if source else None, row.amount))
                amount_labels[order.id] = _sales_amount_label(amounts)
        return render_template('sales_outbound_list.html', pagination=pagination, status=status, search=search,
                               sort_by=sort_by, sort_order=sort_order, warehouse_id=warehouse_id,
                               warehouses=Warehouse.query.order_by(Warehouse.code).all(),
                               amount_labels=amount_labels)

    @app.route('/sales/outbound/export')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def export_sales_outbound():
        from datetime import datetime
        import io
        from openpyxl import Workbook
        from sqlalchemy.orm import joinedload, selectinload
        from app import Material, OutOrder, OutOrderItem, SalesOrderItem, _require_report_warehouse, price_dimension_enabled
        from utils import _sanitize_excel_cell
        show_price = price_dimension_enabled()
        # SALES-AUDIT-007：仓库必填门禁，未提供且无默认仓库时返回 400
        selected_warehouse, _wh_err = _require_report_warehouse()
        if not selected_warehouse:
            return jsonify({'status': 'error', 'msg': _wh_err or '请选择仓库'}), 400
        warehouse = selected_warehouse.name
        wh_tokens = [tok for tok in {selected_warehouse.name, selected_warehouse.code} if tok]
        wb = Workbook()
        ws = wb.active
        ws.title = '销售出库单列表'
        # SALES-AUDIT-009：补齐合同单号与工程名称（来自关联销售订单）
        ws.append(['出库单号', '日期', '客户', '合同单号', '工程名称', '仓库', '来源销售订单', '物料编码', '物料名称', '规格', '单位', '数量', '单价', '金额', '状态', '币别'])
        status = (request.args.get('status') or '').strip()
        search = (request.args.get('search') or '').strip()
        query = OutOrder.query.filter(OutOrder.business_type == '销售出库')
        if len(wh_tokens) > 1:
            query = query.filter(OutOrder.warehouse.in_(wh_tokens))
        else:
            query = query.filter(OutOrder.warehouse == warehouse)
        query = _sales_outbound_documents(query, status, search)
        orders = query.options(
            joinedload(OutOrder.source_sales_order),
            selectinload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
            selectinload(OutOrder.items).joinedload(OutOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order),
        ).order_by(*_sales_outbound_sort(
            OutOrder, request.args.get('sort'), request.args.get('order', 'desc')
        )).all()
        for order in orders:
            if order.items:
                for item in order.items:
                    line_so = (item.source_sales_order_item.sales_order
                               if item.source_sales_order_item and item.source_sales_order_item.sales_order
                               else order.source_sales_order)
                    ws.append([_sanitize_excel_cell(v) for v in [
                        order.order_no,
                        order.date.strftime('%Y-%m-%d') if order.date else '',
                        order.customer or '',
                        item.contract_no or order.contract_no or (line_so.contract_no if line_so else '') or '',
                        item.project_name or order.project_name or (line_so.project_name if line_so else '') or '',
                        order.warehouse or '',
                        line_so.order_no if line_so else '',
                        item.material.code if item.material else '',
                        item.material.name if item.material else '',
                        item.material.spec if item.material else '',
                        item.material.unit.name if item.material and item.material.unit else '',
                        item.quantity or 0,
                        (item.price or 0) if show_price else '',
                        (item.amount or 0) if show_price else '',
                        '已完成' if order.status == 'completed' else '草稿',
                        sales_statement_currency(line_so.currency if line_so else None) or '待核',
                    ]])
            else:
                ws.append([_sanitize_excel_cell(v) for v in [order.order_no, order.date.strftime('%Y-%m-%d') if order.date else '', order.customer or '', (order.source_sales_order.contract_no or '') if order.source_sales_order else '', (order.source_sales_order.project_name or '') if order.source_sales_order else '', order.warehouse or '', order.source_sales_order.order_no if order.source_sales_order else '', '', '', '', '', '', '', '', '已完成' if order.status == 'completed' else '草稿']])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', as_attachment=True, download_name='销售出库单列表_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.xlsx')

    @app.route('/sales/dashboard')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_dashboard():
        from datetime import date
        from sqlalchemy.orm import joinedload, selectinload
        from app import (InOrder, OutOrder, SalesOrder, SalesOrderItem, STOCK_COMPARE_EPSILON,
                         round_to_2_decimals, _shift_month_start,
                         sales_shipment_status_label, sales_status_label)
        today = date.today()
        month_start = today.replace(day=1)
        next_month_start = _shift_month_start(month_start, 1)
        active_orders = SalesOrder.query.options(
            joinedload(SalesOrder.customer),
            selectinload(SalesOrder.items).joinedload(SalesOrderItem.material),
        ).filter(SalesOrder.status != 'cancelled').all()
        # 批次 4：本月正式订单与金额排除草稿；待发货/逾期仅含已确认且未发完订单（排除草稿与已结案）
        month_orders = [
            order for order in active_orders
            if order.status != 'draft' and order.date and month_start <= order.date < next_month_start
        ]
        draft_orders = [order for order in active_orders if order.status == 'draft']
        ready_orders = [order for order in active_orders
                        if order.status == 'confirmed' and order.shipment_status in _SALES_OPEN_SHIPMENT_STATUSES]
        pending_orders = list(ready_orders)
        overdue_orders = [order for order in pending_orders if order.delivery_date and order.delivery_date < today]
        pending_outbounds = OutOrder.query.filter_by(business_type='销售出库', status='pending').order_by(OutOrder.date.asc(), OutOrder.id.asc()).limit(12).all()

        stock_cache = {}
        shortage_items = sorted(
            (row for order in ready_orders for row in _sales_shortage_rows(order, stock_cache)),
            key=lambda row: (-row['shortage_qty'], row['order'].delivery_date or date.max, row['order'].id),
        )

        # 本月已完成销售退货入库金额
        month_returns = InOrder.query.options(selectinload(InOrder.items)).filter(
            InOrder.business_type == '销售退货入库',
            InOrder.status == 'completed',
            InOrder.date >= month_start,
            InOrder.date < next_month_start,
        ).all()
        from services.sales_returns import sales_return_report_rows

        return_rows = list(sales_return_report_rows(month_returns))
        month_return_amount = _sales_amount_label(
            (currency, round_money_product(item.quantity or 0, item.price or 0))
            for item, _, _, currency, pending in return_rows if not pending)
        month_return_review_count = sum(pending for _, _, _, _, pending in return_rows)

        customer_summary = {}
        for order in month_orders:
            name = order.customer.name if order.customer else '未设置客户'
            currency = sales_statement_currency(order.currency)
            if not currency:
                continue
            key = (order.customer_id, currency)
            row = customer_summary.setdefault(key, {'name': name, 'currency': currency, 'orders': 0, 'amount': 0, 'pending_amount': 0})
            row['orders'] += 1
            row['amount'] += float(order.total_amount or 0)
            if order.status == 'confirmed' and order.shipment_status in _SALES_OPEN_SHIPMENT_STATUSES:
                row['pending_amount'] += float(order.remaining_amount or 0)
        for row in customer_summary.values():
            row['amount'] = round_to_2_decimals(row['amount'])
            row['pending_amount'] = round_to_2_decimals(row['pending_amount'])

        month_amount = _sales_amount_label((order.currency, order.total_amount) for order in month_orders)
        pending_amount = _sales_amount_label((order.currency, order.remaining_amount) for order in pending_orders)
        ranked = []
        for currency in sorted({row['currency'] for row in customer_summary.values()}):
            group = [row for row in customer_summary.values() if row['currency'] == currency]
            ranked.extend(sorted(group, key=lambda row: (-row['amount'], row['name']))[:10])
        return render_template(
            'sales_dashboard.html',
            month_orders=month_orders,
            today=today,
            pending_orders=sorted(pending_orders, key=lambda order: (order.delivery_date or date.max, order.id))[:12],
            draft_orders=sorted(draft_orders, key=lambda order: order.id, reverse=True)[:12],
            ready_orders=sorted(ready_orders, key=lambda order: (order.delivery_date or date.max, order.id))[:12],
            overdue_orders=overdue_orders,
            pending_outbounds=pending_outbounds,
            shortage_items=shortage_items[:12],
            stock_scope_incomplete=any(value is None for value in stock_cache.values()),
            month_amount=month_amount,
            month_return_amount=month_return_amount,
            month_return_review_count=month_return_review_count,
            pending_amount=pending_amount,
            pending_count=len(pending_orders),
            overdue_count=len(overdue_orders),
            customer_summary=ranked,
            status_label=sales_status_label,
            shipment_status_label=sales_shipment_status_label,
        )

    @app.route('/sales/exceptions')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_exceptions():
        """Read-only sales exception workbench; every row drills into a source document."""
        from datetime import date
        from sqlalchemy.orm import joinedload, selectinload
        from app import (DocumentPushLine, OutOrder, OutOrderItem, SalesOrder, SalesOrderItem, STOCK_COMPARE_EPSILON,
                         price_dimension_enabled, sales_outbound_requires_order)
        kind = (request.args.get('kind') or '').strip()
        today = date.today()
        show_price = price_dimension_enabled()
        exceptions = []
        orders = SalesOrder.query.filter(SalesOrder.status != 'cancelled').options(
            joinedload(SalesOrder.customer),
            selectinload(SalesOrder.items).joinedload(SalesOrderItem.material),
        ).order_by(SalesOrder.delivery_date.asc(), SalesOrder.id.asc()).all()
        stock_cache = {}
        shortage_entries = []
        for order in orders:
            is_open_confirmed = (order.status == 'confirmed' and order.shipment_status in _SALES_OPEN_SHIPMENT_STATUSES)
            if is_open_confirmed:
                shortage_entries.extend(_sales_shortage_rows(order, stock_cache))
            if is_open_confirmed and order.delivery_date and order.delivery_date < today:
                exceptions.append({
                    'kind': 'overdue', 'label': '逾期未发货', 'severity': '高', 'order': order,
                    'item': None, 'outbound': None, 'detail': f'交货日期 {order.delivery_date}',
                })
            for item in order.items:
                quantity = float(item.quantity or 0)
                shipped = float(item.shipped_quantity or 0)
                if shipped > quantity + STOCK_COMPARE_EPSILON:
                    exceptions.append({
                        'kind': 'over_shipped', 'label': '超发数量', 'severity': '高', 'order': order,
                        'item': item, 'outbound': None,
                        'detail': f'订单 {quantity:g}，已发货 {shipped:g}',
                    })
                if show_price and float(item.price or 0) <= 0:
                    exceptions.append({
                        'kind': 'price', 'label': '销售价异常', 'severity': '中', 'order': order,
                        'item': item, 'outbound': None, 'detail': '含税单价为 0 或负数',
                    })

        for row in shortage_entries:
            detail = (
                f"待发 {row['remaining']:g}（多单累计待发 {row['cumulative_demand']:g}），本仓现存 {row['stock']:g}"
                if row['is_cumulative_shortage']
                else f"待发 {row['remaining']:g}，本仓现存 {row['stock']:g}"
            )
            exceptions.append({
                'kind': 'shortage', 'label': '库存不足', 'severity': '高',
                'order': row['order'], 'item': row['item'],
                'outbound': None, 'detail': detail,
            })

        outbound_items = OutOrderItem.query.join(OutOrder).filter(
            OutOrder.business_type == '销售出库',
            OutOrder.status.in_(('pending', 'completed')),
            OutOrder.source_sales_order_id.is_(None),
            OutOrderItem.source_sales_order_item_id.is_(None),
            ~db.exists().where(
                DocumentPushLine.source_document_type == 'product_in_order',
                DocumentPushLine.target_document_type == 'sales_out',
                DocumentPushLine.target_document_id == OutOrder.id,
                DocumentPushLine.status == 'active',
            ),
        ).options(
            joinedload(OutOrderItem.out_order).joinedload(OutOrder.source_sales_order),
            joinedload(OutOrderItem.material),
            joinedload(OutOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order),
        ).all()
        source_required = sales_outbound_requires_order()
        for item in outbound_items:
            purpose = item.out_order.purpose or ''
            if source_required or purpose == '选单生成销售出库' or purpose.startswith('来源销售订单 '):
                exceptions.append({
                    'kind': 'missing_source', 'label': '缺少销售来源', 'severity': '中', 'order': None,
                    'item': item, 'outbound': item.out_order, 'detail': '出库明细未关联销售订单或销售订单行',
                })

        counts = Counter(row['kind'] for row in exceptions)
        total_count = len(exceptions)
        if kind:
            exceptions = [row for row in exceptions if row['kind'] == kind]
        severity_order = {'高': 0, '中': 1, '低': 2}
        exceptions.sort(key=lambda row: (
            severity_order.get(row['severity'], 9),
            (row['order'].delivery_date if row['order'] else None) or date.max,
            row['detail'],
        ))
        return render_template(
            'sales_exceptions.html', exceptions=exceptions, kind=kind,
            stock_scope_incomplete=any(value is None for value in stock_cache.values()),
            counts=counts, total_count=total_count,
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/<int:id>/cancel', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def cancel_sales_order(id):
        from sqlalchemy.orm import selectinload
        from app import (OutOrder, OutOrderItem, SalesOrder, STOCK_COMPARE_EPSILON,
                         _acquire_order_write_lock, log_operation)
        order = SalesOrder.query.get_or_404(id)
        if order.status not in ('draft', 'confirmed') or any((item.shipped_quantity or 0) > STOCK_COMPARE_EPSILON for item in order.items):
            return jsonify({'status': 'error', 'msg': '已发货或当前状态不允许取消销售订单'}), 400
        locked, ok = _acquire_order_write_lock(
            SalesOrder, id, order.status, selectinload(SalesOrder.items)
        )
        if not ok or not locked:
            return jsonify({'status': 'error', 'msg': '该销售订单状态已变更，请刷新后重试'}), 409
        order = locked
        if any((item.shipped_quantity or 0) > STOCK_COMPARE_EPSILON for item in order.items):
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '已发货或当前状态不允许取消销售订单'}), 400
        # SALES-AUDIT-002 / PC-P0-05：同时检查表头关联与多单选单行级关联的 pending 出库草稿
        from services.sales_fulfillment import sales_production_dependencies
        jobs, reserved = sales_production_dependencies(order)
        for job in jobs:
            if (job.status != 'closed' or job.completed_quantity):
                number = job.work_order_no
                db.session.rollback()
                return jsonify(status='error', msg=f'工单 {number} 尚有关联生产数量，请先核对工单及发货'), 409
        pending_outbound = OutOrder.query.filter_by(
            source_sales_order_id=order.id, status='pending'
        ).first()
        if not pending_outbound:
            item_ids = [item.id for item in order.items if item.id]
            if item_ids:
                pending_outbound = (
                    OutOrder.query.join(OutOrderItem, OutOrderItem.out_order_id == OutOrder.id)
                    .filter(
                        OutOrder.status == 'pending',
                        OutOrderItem.source_sales_order_item_id.in_(item_ids),
                    ).first()
                )
        if pending_outbound:
            db.session.rollback()
            return jsonify({
                'status': 'error',
                'msg': f'存在未完成的销售出库草稿 {pending_outbound.order_no}，请先处理后再取消'
            }), 400
        order.status = 'cancelled'
        order.shipment_status = 'pending'
        db.session.commit()
        log_operation('取消销售订单', f'销售订单：{order.order_no}', 'sales_order', order.id)
        return jsonify({'status': 'success', 'msg': '销售订单已取消'})

    @app.route('/sales/<int:id>/close', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def close_sales_order(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import selectinload
        from app import (OutOrder, OutOrderItem, SalesOrder, _acquire_order_write_lock,
                         log_operation)
        from services.document_stock_audit import stage_order_audit
        try:
            body = request.get_json(silent=True)
            if body is None:
                body = {'reason': request.form.get('reason', '')}
            req = CloseSalesOrderRequest(**(body if isinstance(body, dict) else {}))
        except ValidationError as exc:
            return jsonify({'status': 'error', 'msg': f'参数无效：{exc}'}), 400
        reason = (req.reason or '').strip()
        order = SalesOrder.query.get_or_404(id)
        if order.status != 'confirmed' or order.shipment_status not in ('pending', 'partial'):
            return jsonify({'status': 'error', 'msg': '只有已确认且待发货或部分发货的销售订单可以尾差结案'}), 400
        locked, ok = _acquire_order_write_lock(
            SalesOrder, id, 'confirmed', selectinload(SalesOrder.items)
        )
        if not ok or not locked:
            return jsonify({'status': 'error', 'msg': '销售订单状态已变更，请刷新后重试'}), 409
        order = locked
        if order.shipment_status not in ('pending', 'partial'):
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '只有待发货或部分发货的销售订单可以尾差结案'}), 400
        from services.sales_fulfillment import sales_production_dependencies
        jobs, reserved = sales_production_dependencies(order)
        for job in jobs:
            if (job.status in ('draft', 'released', 'in_progress') or job.source_sales_order_item_id not in reserved or reserved[job.source_sales_order_item_id] > 1e-6):
                number = job.work_order_no
                db.session.rollback()
                return jsonify(status='error', msg=f'工单 {number} 尚有关联生产数量，请先核对工单及发货'), 409
        pending_outbound = OutOrder.query.filter_by(
            source_sales_order_id=order.id, status='pending'
        ).first()
        if not pending_outbound:
            item_ids = [item.id for item in order.items if item.id]
            if item_ids:
                pending_outbound = (
                    OutOrder.query.join(OutOrderItem, OutOrderItem.out_order_id == OutOrder.id)
                    .filter(
                        OutOrder.status == 'pending',
                        OutOrderItem.source_sales_order_item_id.in_(item_ids),
                    ).first()
                )
        if pending_outbound:
            db.session.rollback()
            return jsonify({
                'status': 'error',
                'msg': f'存在未完成的关联销售出库草稿 {pending_outbound.order_no}，请先完成或删除草稿后再尾差结案',
            }), 400
        old_state = {'status': order.status, 'shipment_status': order.shipment_status}
        order.status = 'closed'
        order.shipment_status = 'closed'
        if reason:
            order.remark = ((order.remark or '') + f'\n结案原因：{reason}').strip()
        stage_order_audit(
            'close_sales_order', order, old=old_state,
            new={'status': order.status, 'shipment_status': order.shipment_status},
            reason=reason or '销售订单尾差结案',
        )
        db.session.commit()
        log_operation('结案销售订单', f'销售订单：{order.order_no}' + (f'（{reason}）' if reason else ''), 'sales_order', order.id)
        return jsonify({'status': 'success', 'msg': '销售订单已尾差结案，未发余量已关闭'})

    @app.route('/sales/<int:id>/reopen', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def reopen_sales_order(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import selectinload
        from app import (SalesOrder, _acquire_order_write_lock, log_operation,
                         recalculate_sales_order)
        from services.document_stock_audit import stage_order_audit
        try:
            body = request.get_json(silent=True) or {}
            req = ReopenSalesOrderRequest(**(body if isinstance(body, dict) else {}))
        except ValidationError as exc:
            return jsonify({'status': 'error', 'msg': f'参数无效：{exc}'}), 400
        order = SalesOrder.query.get_or_404(id)
        if order.status != 'closed' or order.shipment_status != 'closed':
            return jsonify({'status': 'error', 'msg': '只有人工尾差结案的销售订单可以重新打开'}), 400
        locked, ok = _acquire_order_write_lock(
            SalesOrder, id, 'closed', selectinload(SalesOrder.items)
        )
        if not ok or not locked:
            return jsonify({'status': 'error', 'msg': '销售订单状态已变更，请刷新后重试'}), 409
        order = locked
        if order.shipment_status != 'closed':
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '只有人工尾差结案的销售订单可以重新打开'}), 400
        old_state = {'status': order.status, 'shipment_status': order.shipment_status}
        order.status = 'confirmed'
        order.shipment_status = 'pending'
        recalculate_sales_order(order, recalculate_amounts=False)
        stage_order_audit(
            'reopen_sales_order', order, old=old_state,
            new={'status': order.status, 'shipment_status': order.shipment_status},
            reason=(req.reason or '').strip() or '重开已结案销售订单',
        )
        db.session.commit()
        log_operation('重开销售订单', f'销售订单：{order.order_no}', 'sales_order', order.id)
        return jsonify({
            'status': 'success',
            'msg': '销售订单已重新打开',
            'order_status': order.status,
            'shipment_status': order.shipment_status,
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/<int:id>/delete', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def delete_sales_order(id):
        from app import SalesOrder, _acquire_order_write_lock, api_error, log_operation
        from sqlalchemy.orm import selectinload
        order = SalesOrder.query.get_or_404(id)
        if order.status != 'draft':
            return jsonify({'status': 'error', 'msg': '只有草稿销售订单可以删除'}), 400
        try:
            # P1-BUGFIX: 重新锁定并校验 draft 状态，防止并发确认后仍被物理删除
            locked, ok = _acquire_order_write_lock(
                SalesOrder, id, 'draft',
                selectinload(SalesOrder.items),
            )
            if not ok:
                return jsonify({'status': 'error', 'msg': '该销售订单状态已变更，请刷新后重试'}), 409
            order = locked
            from models import SalesQuotation
            if SalesQuotation.query.filter_by(sales_order_id=order.id).first():
                db.session.rollback()
                return jsonify(status='error', msg='报价转换的订单需保留来源记录，不能删除'), 409
            for item in list(order.items):
                db.session.delete(item)
            db.session.delete(order)
            db.session.commit()
            log_operation('删除销售订单', f'销售订单：{order.order_no}', 'sales_order', id)
            return jsonify({'status': 'success', 'msg': '销售订单已删除'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'删除销售订单失败: {e}')
            return jsonify({'status': 'error', 'msg': '操作失败'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/<int:id>/copy', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    @web_document_command_idempotent
    def copy_sales_order(id):
        from app import get_system_setting_bool
        from datetime import date
        from flask_login import current_user
        from app import (SalesOrder, SalesOrderItem, generate_sales_order_no,
                         log_operation, recalculate_sales_order)
        order = SalesOrder.query.get_or_404(id)
        from app import validate_sales_warehouse
        warehouse, error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
        if error:
            return jsonify(status='error', msg=error), 400
        for line in order.items:
            if not line.material or (line.material.status or 'active') != 'active':
                return jsonify(status='error', msg='原销售订单含已停用或不存在的物料，不能复制'), 400
        try:
            new_order = SalesOrder(
                order_no=generate_sales_order_no(),
                customer_id=order.customer_id,
                operator_id=current_user.id,
                date=date.today(),
                delivery_date=order.delivery_date,
                warehouse=warehouse.name,
                warehouse_id=warehouse.id,
                remark=order.remark,
                salesperson_id=order.salesperson_id,
                project_no=order.project_no,
                currency=order.currency,
                settlement_method=order.settlement_method,
                status='draft',
                shipment_status='pending',
            )
            if any(getattr(row, key, None) for row in [order, *order.items]
                   for key in ('contract_id', 'contract_no', 'project_name')):
                from services.sales_contracts import _sales_contract_plan
                try:
                    common, contracts = _sales_contract_plan({}, [{} for _ in order.items], order, order.items)
                except ValueError as error:
                    return jsonify({'status': 'error', 'msg': str(error)}), 400
                new_order.contract_id, new_order.contract_no, new_order.project_name = common
            else:
                contracts = [(None, None, None)] * len(order.items)
            db.session.add(new_order)
            db.session.flush()
            for item, contract in zip(order.items, contracts):
                new_item = SalesOrderItem(
                    contract_id=contract[0], contract_no=contract[1], project_name=contract[2],
                    sales_order_id=new_order.id,
                    material_id=item.material_id,
                    quantity=item.quantity,
                    price=item.price,
                    tax_rate=item.tax_rate,
                    batch_no=item.batch_no if get_system_setting_bool('batch_management_enabled') else None,
                    serial_no=item.serial_no,
                    remark=item.remark,
                )
                db.session.add(new_item)
            db.session.flush()
            recalculate_sales_order(new_order)
            response_payload = {'status': 'success', 'msg': f'已复制为新销售订单 {new_order.order_no}', 'id': new_order.id}
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('复制销售订单', f'从 {order.order_no} 复制到 {new_order.order_no}', 'sales_order', new_order.id)
            return jsonify(response_payload)
        except Exception as exc:
            db.session.rollback()
            app.logger.exception('复制销售订单失败')
            return jsonify({'status': 'error', 'msg': f'复制失败：{exc}'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/sales/batch_delete', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    def batch_delete_sales_orders():
        from app import SalesOrder, _acquire_order_write_lock, api_error, log_operation
        from models import SalesQuotation
        from sqlalchemy.orm import selectinload
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids', [])
        if not ids:
            return jsonify({'status': 'error', 'msg': '请选择要删除的销售订单'}), 400
        if SalesQuotation.query.filter(SalesQuotation.sales_order_id.in_(ids)).first():
            return jsonify(status='error', msg='所选订单包含报价转换单，须保留来源记录'), 409
        # 预筛：状态校验
        for order_id in ids:
            order = db.session.get(SalesOrder, order_id)
            if not order:
                continue
            if order.status != 'draft':
                return jsonify({'status': 'error', 'msg': f'{order.order_no} 不是草稿状态，无法删除'}), 400
        deleted = []
        errors = []
        try:
            # P1-BUGFIX: 逐张加写锁再校验状态，防止并发确认后仍被物理删除。
            # _acquire_order_write_lock 内部 rollback 会撤销前一张未提交的 delete，
            # 因此每张单必须在循环内独立 commit。
            for order_id in ids:
                locked, ok = _acquire_order_write_lock(
                    SalesOrder, order_id, 'draft',
                    selectinload(SalesOrder.items),
                )
                if not ok:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': f'销售订单 {order_id} 状态已变更，请刷新后重试'}), 409
                order = locked
                if order.status != 'draft':
                    db.session.rollback()
                    errors.append(f'{order.order_no} 不是草稿状态，无法删除')
                    continue
                order_no = order.order_no
                for item in list(order.items):
                    db.session.delete(item)
                db.session.delete(order)
                db.session.commit()
                deleted.append(order_no)
                log_operation('批量删除销售订单', f'删除草稿销售订单：{order_no}', 'sales_order', order_id)
            msg = f'成功删除 {len(deleted)} 张销售订单'
            if errors:
                msg += '；' + '；'.join(errors)
            return jsonify({'status': 'success', 'msg': msg})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量删除销售订单失败: {e}')
            return jsonify({'status': 'error', 'msg': '操作失败'}), 500

    @app.route('/sales/export')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def export_sales_orders():
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from app import (Customer, Material, SalesOrder, SalesOrderItem,
                         _apply_header_or_item_contract_filters,
                         _require_report_warehouse, price_dimension_enabled, sales_shipment_status_label, sales_status_label)
        show_price = price_dimension_enabled()
        # SALES-AUDIT-007：仓库必填门禁，未提供且无默认仓库时返回 400
        selected_warehouse, _wh_err = _require_report_warehouse()
        if not selected_warehouse:
            return jsonify({'status': 'error', 'msg': _wh_err or '请选择仓库'}), 400
        if (selected_warehouse.status != 'active' or
                (request.args.get('warehouse_id') and request.args.get('warehouse_id', type=int) != selected_warehouse.id)):
            return jsonify(status='error', msg='发货仓无效或已停用，请重新选择'), 400
        search = (request.args.get('search') or '').strip()
        status = (request.args.get('status') or '').strip()
        shipment_status = (request.args.get('shipment_status') or '').strip()
        customer_id = request.args.get('customer_id', type=int)
        salesperson_id = request.args.get('salesperson_id', type=int)
        date_start = request.args.get('date_start') or ''
        date_end = request.args.get('date_end') or ''
        query = SalesOrder.query.join(Customer).outerjoin(SalesOrderItem, SalesOrderItem.sales_order_id == SalesOrder.id).outerjoin(Material, SalesOrderItem.material_id == Material.id).distinct()
        query = query.filter(warehouse_id_or_legacy_text(SalesOrder, selected_warehouse))
        if search:
            like = f'%{search}%'
            query = query.filter(db.or_(SalesOrder.order_no.like(like), Customer.name.like(like), Customer.code.like(like), Material.code.like(like), Material.name.like(like), Material.spec.like(like), SalesOrder.project_no.like(like)))
        # AI-WMS-FILTER-002：与列表页一致，表头或明细任一命中；并补 project_name
        contract_no_filter = (request.args.get('contract_no') or '').strip()
        project_name_filter = (request.args.get('project_name') or '').strip()
        query = _apply_header_or_item_contract_filters(
            query, SalesOrder, SalesOrderItem, 'sales_order_id',
            contract_no_filter=contract_no_filter,
            project_name_filter=project_name_filter,
        )
        if status:
            query = query.filter(SalesOrder.status == status)
        query = _apply_sales_shipment_filter(query, shipment_status)
        if customer_id:
            query = query.filter(SalesOrder.customer_id == customer_id)
        if salesperson_id:
            query = query.filter(SalesOrder.salesperson_id == salesperson_id)
        if date_start:
            try:
                query = query.filter(SalesOrder.date >= datetime.strptime(date_start, '%Y-%m-%d').date())
            except ValueError:
                pass
        if date_end:
            try:
                query = query.filter(SalesOrder.date <= datetime.strptime(date_end, '%Y-%m-%d').date())
            except ValueError:
                pass
        sort_by = request.args.get('sort', 'date')
        sort_col = getattr(SalesOrder, sort_by if sort_by in _SALES_ORDER_SORT_FIELDS else 'date')
        sort_expr = sort_col.asc() if request.args.get('order') == 'asc' else sort_col.desc()
        orders = query.options(
            joinedload(SalesOrder.customer), joinedload(SalesOrder.salesperson),
            joinedload(SalesOrder.items).joinedload(SalesOrderItem.material),
        ).order_by(sort_expr, SalesOrder.id.desc()).all()
        from openpyxl import Workbook
        try:
            from utils import _sanitize_excel_cell
        except ImportError:
            def _sanitize_excel_cell(value):
                if isinstance(value, str) and value and value[0] in ('=', '+', '-', '@', '\t', '\r'):
                    if value[0] in ('+', '-'):
                        try:
                            float(value)
                            return value
                        except ValueError:
                            pass
                    return "'" + value
                return value
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '销售订单'
        # SALES-AUDIT-009：补齐合同单号与工程名称（与 PUR-AUDIT-004 对齐）
        sheet.append(['订单号', '订单日期', '客户', '合同单号', '工程名称', '业务员', '项目号', '仓库', '交货日期', '未税金额', '税额', '含税金额', '已发货金额', '待发货金额', '订单状态', '发货状态', '币别', '结算方式', '备注'])
        from services.document_contracts import document_terms
        for order in orders:
            number, project = document_terms(order)
            sheet.append([_sanitize_excel_cell(v) for v in [
                order.order_no,
                order.date.isoformat() if order.date else '',
                order.customer.name if order.customer else '',
                number, project,
                order.salesperson.name if order.salesperson else '',
                order.project_no or '',
                order.warehouse or '',
                order.delivery_date.isoformat() if order.delivery_date else '',
                float(order.untaxed_amount or 0) if show_price else '',
                float(order.tax_amount or 0) if show_price else '',
                float(order.total_amount or 0) if show_price else '',
                float(order.shipped_amount or 0) if show_price else '',
                float(order.remaining_amount or 0) if show_price else '',
                sales_status_label(order.status),
                sales_shipment_status_label(order.shipment_status),
                sales_statement_currency(order.currency) or '待核',
                order.settlement_method or '',
                order.remark or '',
            ]])
        from flask import Response
        import io
        output = io.BytesIO()
        if not show_price:
            sheet.delete_cols(10, 5)
        workbook.save(output)
        output.seek(0)
        return Response(output.read(), headers={'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'Content-Disposition': 'attachment; filename=sales_orders.xlsx'}), 200

    @app.route('/sales/<report_kind>/print_preview')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_report_template_preview(report_kind):
        from app import price_dimension_enabled
        from services.sales_report_print import (collect_sales_report_print,
                                                resolve_sales_report_print_template)
        from services.report_print_preview import build_report_print_preview
        context = dict(title='销售报表', sheets=[], total=0, template_name='', error=None)
        try:
            include_prices = price_dimension_enabled()
            data = collect_sales_report_print(report_kind)
            template_path, template_name = resolve_sales_report_print_template(data['target_code'])
            context.update(title=data['title'], total=len(data['rows']), template_name=template_name, print_scope=data['print_scope'],
                sheets=build_report_print_preview(data['title'], data['columns'], data['rows'],
                    template_path=template_path, include_prices=include_prices,
                    report_type='sales_execution' if report_kind == 'execution' else None))
        except ValueError as exc:
            context['error'] = str(exc)
            return render_template('report_print_preview.html', **context), 400
        except Exception:
            app.logger.exception('销售报表打印预览失败(%s)', report_kind)
            context['error'] = '打印预览生成失败，请检查模板和筛选条件后重试'
            return render_template('report_print_preview.html', **context), 500
        response = app.make_response(render_template('report_print_preview.html', **context))
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.route('/sales/<report_kind>/print_excel')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_report_template_excel(report_kind):
        from app import price_dimension_enabled
        from services.sales_report_print import (collect_sales_report_print,
            resolve_sales_report_print_template, render_sales_report_excel)
        try:
            include_prices = price_dimension_enabled()
            data = collect_sales_report_print(report_kind)
            template_path, template_name = resolve_sales_report_print_template(data['target_code'])
            output = render_sales_report_excel(data['title'], data['columns'], data['rows'], template_path,
                print_scope=data['print_scope'], include_prices=include_prices,
                report_type='sales_execution' if report_kind == 'execution' else None)
        except ValueError as exc:
            return jsonify(status='error', msg=str(exc)), 400
        except Exception:
            app.logger.exception('销售报表模板Excel生成失败(%s)', report_kind)
            return jsonify(status='error', msg='模板文件生成失败，请检查模板和筛选条件'), 500
        response = send_file(output, download_name=data['title'] + '.xlsx', as_attachment=True,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.route('/sales/report/export')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def export_sales_report():
        from datetime import date, datetime
        import io
        from app import (_require_report_warehouse, price_dimension_enabled, round_to_2_decimals,
                         sales_shipment_status_label, sales_status_label)
        show_price = price_dimension_enabled()
        from services.sales_report_print import sales_summary_context
        # SALES-AUDIT-007：仓库必填门禁，未提供且无默认仓库时返回 400
        selected_warehouse, _wh_err = _require_report_warehouse()
        if not selected_warehouse:
            return jsonify({'status': 'error', 'msg': _wh_err or '请选择仓库'}), 400
        date_start = request.args.get('date_start') or date.today().replace(day=1).isoformat()
        date_end = request.args.get('date_end') or date.today().isoformat()
        try:
            start = datetime.strptime(date_start, '%Y-%m-%d').date()
            end = datetime.strptime(date_end, '%Y-%m-%d').date()
        except ValueError:
            return jsonify({'status': 'error', 'msg': '日期格式不正确'}), 400
        # Reuse the page's applied customer/salesperson/status/project filters.
        # This legacy export remains a detail sheet, so material drill filters lines.
        summary_ctx = sales_summary_context()
        if summary_ctx.get('basis') == 'shipment':
            ship = summary_ctx['shipment_summary']
            from openpyxl import Workbook
            try:
                from utils import _sanitize_excel_cell
            except ImportError:
                def _sanitize_excel_cell(value):
                    if isinstance(value, str) and value and value[0] in ('=', '+', '-', '@', '\t', '\r'):
                        if value[0] in ('+', '-'):
                            try:
                                float(value)
                                return value
                            except ValueError:
                                pass
                        return "'" + value
                    return value
            workbook = Workbook()
            sheets = (
                ('按客户实发净额', 'by_customer', '客户', 'name', True),
                ('按物料实发净额', 'by_material', '物料编码', 'code', True),
                ('按月份实发净额', 'by_month', '月份', 'month', False),
            )
            for idx, (title_text, bucket_key, key_label, key_field, has_name) in enumerate(sheets):
                sheet = workbook.active if idx == 0 else workbook.create_sheet(title=title_text)
                sheet.title = title_text
                headers = [key_label]
                if bucket_key == 'by_material':
                    headers.extend(['物料名称', '单位'])
                headers.extend(['实发数量', '退货数量', '实发净量', '单位分项说明'])
                if show_price:
                    headers.extend(['实发金额', '退货金额', '实发净额', '发出参考成本(参考估值)', '参考毛利', '币别'])
                sheet.append(headers)
                for row in ship.get(bucket_key, []):
                    vals = [row.get(key_field, '')]
                    if bucket_key == 'by_material':
                        vals.extend([row.get('name', ''), row.get('unit', '')])
                    vals.extend([
                        row.get('out_qty') if row.get('out_qty') is not None else '',
                        row.get('return_qty') if row.get('return_qty') is not None else '',
                        row.get('net_qty') if row.get('net_qty') is not None else '',
                        row.get('net_qty_text', ''),
                    ])
                    if show_price:
                        vals.extend([
                            row.get('out_amount') if row.get('out_amount') is not None else '',
                            row.get('return_amount') if row.get('return_amount') is not None else '',
                            row.get('net_amount') if row.get('net_amount') is not None else '',
                            row.get('estimated_cost') if row.get('estimated_cost') is not None else '',
                            row.get('estimated_gross_profit') if row.get('estimated_gross_profit') is not None else '',
                            ','.join(row.get('currencies') or []),
                        ])
                    sheet.append([_sanitize_excel_cell(v) for v in vals])
            output = io.BytesIO()
            workbook.save(output)
            output.seek(0)
            return send_file(output, download_name=f'sales_shipment_net_{start:%Y%m%d}_{end:%Y%m%d}.xlsx', as_attachment=True)
        orders = summary_ctx['orders']
        material_code = (request.args.get('material_code') or '').strip()
        from openpyxl import Workbook
        try:
            from utils import _sanitize_excel_cell
        except ImportError:
            def _sanitize_excel_cell(value):
                if isinstance(value, str) and value and value[0] in ('=', '+', '-', '@', '\t', '\r'):
                    if value[0] in ('+', '-'):
                        try:
                            float(value)
                            return value
                        except ValueError:
                            pass
                    return "'" + value
                return value
        workbook = Workbook()
        sheet = workbook.active
        from services.document_contracts import line_terms
        sheet.title = '销售订单执行'
        # SALES-AUDIT-009：补齐合同单号与工程名称
        sheet.append(['销售订单号', '订单日期', '客户', '合同单号', '工程名称', '仓库', '订单状态', '发货状态', '物料编码', '物料名称', '规格', '单位', '订单数量', '已发货数量', '未发货数量', '含税单价', '含税金额', '备注'])
        for order in orders:
            for item in order.items:
                if material_code and (not item.material or item.material.code != material_code):
                    continue
                shipped = item.shipped_quantity or 0
                _, number, project = line_terms(item, order)
                sheet.append([_sanitize_excel_cell(v) for v in [
                    order.order_no,
                    order.date.isoformat() if order.date else '',
                    order.customer.name if order.customer else '',
                    number, project,
                    order.warehouse or '',
                    sales_status_label(order.status),
                    sales_shipment_status_label(order.shipment_status),
                    item.material.code if item.material else '',
                    item.material.name if item.material else '',
                    item.material.spec if item.material else '',
                    item.material.unit.name if item.material and item.material.unit else '',
                    item.quantity or 0,
                    shipped,
                    sales_quantity((item.quantity or 0) - shipped),
                    (item.price or 0) if show_price else '',
                    (item.amount or 0) if show_price else '',
                    item.remark or order.remark or '',
                ]])
        output = io.BytesIO()
        if not show_price:
            sheet.delete_cols(16, 2)
        workbook.save(output)
        output.seek(0)
        return send_file(output, download_name=f'sales_execution_{start:%Y%m%d}_{end:%Y%m%d}.xlsx', as_attachment=True)

    @app.route('/sales/reconciliation')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_reconciliation_report():
        from services.sales_report_print import sales_reconciliation_context
        context = sales_reconciliation_context()
        if not isinstance(context, dict):
            return context
        context.pop('_drill_items_all', None)
        return render_template('sales_reconciliation_report.html', **context)

    @app.route('/sales/reconciliation/export')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def export_sales_reconciliation_report():
        import io
        from app import _require_report_warehouse, price_dimension_enabled
        from services.sales_report_print import (
            _reconciliation_excel_amount, sales_reconciliation_context,
            _RECONCILIATION_UNKNOWN_WAREHOUSE_NOTE,
        )
        from openpyxl import Workbook
        try:
            from utils import _sanitize_excel_cell
        except ImportError:
            def _sanitize_excel_cell(value):
                if isinstance(value, str) and value and value[0] in ('=', '+', '-', '@', '\t', '\r'):
                    if value[0] in ('+', '-'):
                        try:
                            float(value)
                            return value
                        except ValueError:
                            pass
                    return "'" + value
                return value
        # SALES-AUDIT-007：仓库必填门禁，未提供且无默认仓库时返回 400
        selected_warehouse, _wh_err = _require_report_warehouse()
        if not selected_warehouse:
            return jsonify({'status': 'error', 'msg': _wh_err or '请选择仓库'}), 400
        # 复用 sales_reconciliation_context，彻底消除网页与导出双轨不一致及漏校验 inventory_qty
        context = sales_reconciliation_context()
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '销售对账'
        show_price = price_dimension_enabled()
        # Preserve the six-column priced reconciliation used by existing finance imports.
        common = ['销售订单号', '仓库', '订单已发货数量', '出库完成数量']
        notes = workbook.create_sheet('归属说明')
        notes.append([_RECONCILIATION_UNKNOWN_WAREHOUSE_NOTE])
        detailed = not show_price or request.args.get('detail') == '1'
        extra = ['库存流水数量', '数量差异', '流水差异', '客户', '合同编号', '工程名称', '关联出库单号', '待核原因']
        sheet.append(common + (['订单已发货金额'] if show_price else []) + (extra if detailed else []) + ['对账状态'])
        for row in context['rows']:
            order = row['order']
            warehouse_reason = row['warehouse_reason']
            if row['amount_diff'] is None or row['quantity_diff'] is None:
                status = '待人工核对'
            elif row['ok']:
                status = '通过'
            elif row.get('enforce_inventory_check') and not row.get('inventory_ok', True):
                status = '不一致（库存流水差异）'
            else:
                status = '不一致'
            if warehouse_reason:
                status += '：' + warehouse_reason
            summary = [order.order_no, order.warehouse or '', row['shipped_qty'], row['completed_qty']]
            if show_price:
                summary.append(_reconciliation_excel_amount(order.shipped_amount))
            if detailed:
                summary.extend([
                    row.get('inventory_qty'), row.get('quantity_diff'), row.get('inventory_diff'),
                    getattr(getattr(order, 'customer', None), 'name', ''), getattr(order, 'contract_no', ''),
                    getattr(order, 'project_name', ''), row['outbound_numbers'],
                    warehouse_reason or ('' if row['ok'] else status)
                ])
            sheet.append([_sanitize_excel_cell(v) for v in summary + [status]])
        output = io.BytesIO()
        workbook.save(output)
        output.seek(0)
        return send_file(output, download_name='sales_reconciliation.xlsx', as_attachment=True)

    @app.route('/sales/report')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_report():
        from services.sales_report_print import sales_summary_context
        context = sales_summary_context()
        if not isinstance(context, dict):
            return context
        context.pop('_drill_items_all', None)
        return render_template('sales_report.html', **context)

    @app.route('/sales/outflow_report')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_outflow_report():
        from services.sales_report_print import sales_outflow_context
        context = sales_outflow_context()
        if not isinstance(context, dict):
            return context
        context.pop('_drill_items_all', None)
        return render_template('sales_outflow_report.html', **context)

    @app.route('/sales/outflow_report/export')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def export_sales_outflow_report():
        import io
        from openpyxl import Workbook
        from app import _require_report_warehouse, price_dimension_enabled
        from services.sales_report_print import sales_outflow_context
        from utils import _sanitize_excel_cell

        warehouse, error = _require_report_warehouse()
        if warehouse is None:
            return jsonify(status='error', msg=error or '请选择仓库'), 400
        context = sales_outflow_context()
        if not isinstance(context, dict):
            return context

        show_price = price_dimension_enabled()
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '销售出库明细'
        sheet.append(['出库日期', '出库单号', '客户', '合同单号', '工程名称', '仓库', '物料编码', '物料名称', '规格', '单位', '数量', '含税单价', '税率', '未税金额', '税额', '含税金额', '状态', '来源', '备注'])
        for row in sorted(context['rows'], key=lambda item: (item['out_date'], item['out_order_id'])):
            tax_rate = row['tax_rate'] if row['tax_rate'] is not None else '待核'
            prices = [row['price'], tax_rate, row['untaxed_amount'], row['tax_amount'], row['amount']]
            sheet.append([_sanitize_excel_cell(value) for value in [
                row['out_date'].isoformat(), row['out_order_no'], row['customer'], row['contract_no'],
                row['project_name'], row['warehouse'], row['material_code'], row['material_name'],
                row['spec'], row['unit'], row['quantity'], *(prices if show_price else [''] * 5),
                '已完成' if row['out_status'] == 'completed' else '待完成', row['purpose'], row['remark'],
            ]])
        totals = workbook.create_sheet('出库与退货汇总')
        totals.append(['项目', '数量'] + (['金额'] if show_price else []))
        for label, quantity, amount in (
            ('已完成销售出库', 'total_quantity', 'total_amount'),
            ('同期销售退货入库', 'return_quantity', 'return_amount'),
            ('净出库', 'net_quantity', 'net_amount'),
        ):
            totals.append([label, context[quantity]] + ([context[amount]] if show_price else []))
        output = io.BytesIO()
        if not show_price:
            sheet.delete_cols(12, 5)
        workbook.save(output)
        output.seek(0)
        start = context['date_start'].replace('-', '')
        end = context['date_end'].replace('-', '')
        return send_file(output, download_name=f'sales_outflow_{start}_{end}.xlsx', as_attachment=True)

    @app.route('/sales/trend_report')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_trend_report():
        from services.sales_report_print import sales_trend_context
        context = sales_trend_context()
        if not isinstance(context, dict):
            return context
        context.pop('_drill_items_all', None)
        return render_template('sales_trend_report.html', **context)

    @app.route('/sales/trend_report/export')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def export_sales_trend_report():
        import io
        from openpyxl import Workbook
        from app import _require_report_warehouse, price_dimension_enabled
        from services.sales_report_print import sales_trend_context
        from utils import _sanitize_excel_cell
        show_price = price_dimension_enabled()
        # SALES-AUDIT-007：仓库必填门禁，未提供且无默认仓库时返回 400
        selected_warehouse, _wh_err = _require_report_warehouse()
        if not selected_warehouse:
            return jsonify({'status': 'error', 'msg': _wh_err or '请选择仓库'}), 400
        # 批次 4：直接复用 sales_trend_context，彻底消灭草稿混入、31天漂移、未来日期和跳月误算环比
        context = sales_trend_context()
        months_back = context['months_back']
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '销售趋势分析'
        sheet.append(['月份', '订单数', '客户数', '数量', '未税金额', '税额', '含税金额', '已发货金额', '环比增长%', '退货金额', '净销售额'])
        for row in context['rows']:
            growth = '' if row['growth'] is None else row['growth']
            sheet.append([_sanitize_excel_cell(v) for v in [
                row['month'], row['orders'], row['customers'], row['quantity'],
                row['untaxed_amount'] if show_price else '',
                row['tax_amount'] if show_price else '',
                row['amount'] if show_price else '',
                row['shipped_amount'] if show_price else '',
                growth if show_price else '',
                row['return_amount'] if show_price else '',
                row['net_amount'] if show_price else '',
            ]])
        output = io.BytesIO()
        if not show_price:
            sheet.delete_cols(5, 7)
        workbook.save(output)
        output.seek(0)
        return send_file(output, download_name=f'sales_trend_{months_back}months.xlsx', as_attachment=True)

    @app.route('/sales/execution_report')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_execution_report():
        from services.sales_report_print import sales_execution_context
        context = sales_execution_context()
        if not isinstance(context, dict):
            return context
        context.pop('_drill_items_all', None)
        return render_template('sales_execution_report.html', **context)

    @app.route('/sales/execution_report/export')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def export_sales_execution_report():
        import io
        from openpyxl import Workbook
        from app import price_dimension_enabled, sales_status_label
        from doc_print_excel import SALES_REPORT_PRINT_SPECS
        from services.report_print_preview import visible_report_data
        from services.sales_report_print import sales_execution_context
        from utils import _sanitize_excel_cell

        context = sales_execution_context()
        rows = []
        for original in context['rows']:
            order = original['order']
            rows.append(dict(original, order_no=order.order_no,
                             date=order.date.isoformat() if order.date else '',
                             customer=order.customer.name if order.customer else '',
                             status=sales_status_label(order.status)))
        # Keep the original spreadsheet columns in place for existing consumers.
        existing_fields = (
            'order_no', 'date', 'customer', 'contract_no', 'project_name', 'status',
            'quantity', 'shipped_quantity', 'remaining_quantity', 'amount', 'shipped_amount', 'remaining_amount',
            'execution_rate', 'returned_quantity', 'net_shipped_quantity', 'returned_amount', 'net_shipped_amount',
        )
        labels = {field: label for label, field, _ in SALES_REPORT_PRINT_SPECS['execution'][1]}
        labels.update(contract_no='合同单号', execution_rate='金额执行率%',
                      net_shipped_quantity='净已发数量', returned_amount='已退货金额', net_shipped_amount='净已发金额')
        columns = [dict(title=labels[field], field=field) for field in (
            *existing_fields, *(field for field in labels if field not in existing_fields),
        )]
        show_price = price_dimension_enabled()
        _, rows = visible_report_data(columns, rows, show_price)
        if not show_price:
            for row in rows:
                row.pop('execution_rate', None)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '销售订单执行'
        sheet.append([column['title'] for column in columns])
        for row in rows:
            sheet.append([_sanitize_excel_cell(row.get(column['field'])) for column in columns])
        output = io.BytesIO()
        workbook.save(output)
        output.seek(0)
        return send_file(output, download_name='sales_execution_report.xlsx', as_attachment=True)

    @app.route('/sales/price_analysis')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def sales_price_analysis():
        from services.sales_report_print import sales_price_context
        context = sales_price_context()
        if not isinstance(context, dict):
            return context
        context.pop('_drill_items_all', None)
        return render_template('sales_price_analysis.html', **context)

    @app.route('/sales/price_analysis/export')
    @require_role('warehouse', 'sales', 'finance', 'viewer')
    @login_required
    def export_sales_price_analysis():
        import io
        from openpyxl import Workbook
        from app import price_dimension_enabled
        from services.sales_report_print import sales_price_context
        from utils import _sanitize_excel_cell
        if not price_dimension_enabled():
            flash('价格维度未启用，销售价格分析导出已下线。', 'warning')
            return redirect(url_for('sales_report'))
        # 批次 4：直接复用 sales_price_context（彻底统一加权均价、排除 0 价拉低最低价、按物料行精准过滤、补单位与币别）
        context = sales_price_context()
        if not isinstance(context, dict):
            return context
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '销售价格分析'
        sheet.append(['物料编码', '物料名称', '规格', '单位', '币别', '销售数量', '平均成交价', '最低成交价', '最高成交价', '含税金额'])
        for row in context['rows']:
            sheet.append([_sanitize_excel_cell(v) for v in [
                row['code'], row['name'], row['spec'], row.get('unit', ''), row.get('currency', 'CNY'),
                row['quantity'], row['avg_price'], row['min_price'], row['max_price'], row['amount'],
            ]])
        output = io.BytesIO()
        workbook.save(output)
        output.seek(0)
        return send_file(output, download_name='sales_price_analysis.xlsx', as_attachment=True)
