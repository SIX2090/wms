#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 采购入库（in_order）域路由。
#
# 批量拆分模式：与销售（sales）/领料（requisition）/出库（out_order）域一致，
# 采用「register_in_order_routes(app)」直接在 app 上注册路由，endpoint 名保持不变
# （如 in_order_list、in_order_detail、add_in_order、complete_in_order 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（InOrder 模型、InOrderItem、InOrderPrintTemplate、Material、
#   Supplier、Customer、PurchaseOrder、PurchaseOrderItem、OutOrder、OutOrderItem、
#   AfterSaleOutOrder、AfterSaleOutOrderItem、OperationLog、DocumentPushLine、
#   WechatShareConfig、Unit、INBOUND_PUSH_TARGETS、STOCK_COMPARE_EPSILON、
#   各辅助函数 api_error / generate_order_no / log_operation / parse_float_value /
#   round_to_2_decimals / normalize_stock_quantity / get_active_warehouses /
#   get_default_warehouse / validate_purchase_receive_quantity /
#   purchase_in_order_requires_order /
#   is_purchase_in_order /
#   should_block_purchase_over_receive / update_purchase_order_status /
#   assert_warehouse_active / is_future_date / parse_date_value / _clean_int /
#   _acquire_order_write_lock / _source_has_active_push / _in_order_push_quantities /
#   _in_order_push_source_type / _in_order_push_history / _push_target_url /
#   _check_in_order_anomalies / _ai_llm_configured / _ai_call_llm_chat /
#   _wechat_share_order / add_stock / deduct_stock / deduct_stock_atomic /
#   update_location_inventory / location_management_enabled / allow_negative_stock /
#   check_stock_sufficient / is_stock_sufficient / recalculate_order_total /
#   get_default_print_template / _render_html_print_content / create_print_template /
#   set_default_print_template / delete_print_template /
#   _print_template_query_from_args / build_purchase_order_execution /
#   get_recent_operation_logs / serialize_material / serialize_unit /
#   serialize_customer / serialize_supplier 等）在各路由函数内延迟导入
#   （请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_in_order_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

import json
import math
from datetime import datetime
from uuid import uuid4

from collections import Counter
from services.device_quantities import check_device_quantity

from flask import abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from db import db
from services.document_detail import document_list_return
from services.document_duplicate import duplicate_warnings_confirmed, new_document_duplicate_warnings
from services.web_document_idempotency import web_document_save_result
from services.web_document_idempotency import web_document_idempotent, web_document_command_idempotent, stage_document_response, merge_staged_document_response
from utils import format_quantity, print_token_or_login_required, require_role
from utils import round_money_product


_IN_ORDER_LIST_URLS = {
    '采购入库': '/in_order?type=purchase_in',
    '产品入库': '/in_order?type=product_in',
    '其他入库': '/other_in_order',
    '销售退货入库': '/in_order?type=sales_return',
}


def _load_in_order_for_print(order_id):
    """预加载入库单打印/导出常用关联对象，避免逐行触发 N+1 查询。"""
    from sqlalchemy.orm import joinedload, selectinload
    from app import InOrder, InOrderItem, Material, SalesOrderItem
    return InOrder.query.options(
        joinedload(InOrder.supplier),
        joinedload(InOrder.customer),
        joinedload(InOrder.operator),
        joinedload(InOrder.source_sales_order),
        selectinload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit),
        selectinload(InOrder.items).joinedload(InOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order),
    ).get_or_404(order_id)


def _build_batch_in_order_select_all_query(payload, *, forced_status=None):
    """为入库单批量 select_all 路径构造受仓库、状态、类型、日期约束的查询（AUD-008a）。

    多仓库环境下禁止无仓库条件的 select_all，避免跨仓批量审核/反审误伤其他仓库单据。
    """
    from app import (
        InOrder, Warehouse, _apply_in_order_search,
        _warehouse_document_match_clause, parse_date_value,
    )
    from services.warehouse_identity import resolve_warehouse_text

    query = InOrder.query

    raw_wh_id = payload.get('warehouse_id')
    raw_wh = (payload.get('warehouse') or payload.get('warehouse_code') or '').strip()
    wh_obj = None
    if raw_wh_id not in (None, '', 'None', 'null'):
        if not str(raw_wh_id).strip().isdigit():
            return None, '仓库ID格式不正确'
        wh_obj = db.session.get(Warehouse, int(str(raw_wh_id).strip()))
        if wh_obj is None:
            return None, '指定的仓库不存在'
    elif raw_wh:
        wh_obj = resolve_warehouse_text(raw_wh, strict=True)
        if wh_obj is None:
            return None, f'指定的仓库不存在：{raw_wh}'
    elif Warehouse.query.count() > 1:
        return None, '多仓库模式下禁止无仓库条件全选批量操作，请先筛选仓库或明确勾选单据'

    if wh_obj is not None:
        query = query.filter(_warehouse_document_match_clause(InOrder.warehouse, wh_obj))

    status_filter = forced_status or (payload.get('status') or '').strip()
    if status_filter:
        query = query.filter(InOrder.status == status_filter)

    type_alias = {
        'purchase_in': '采购入库',
        'product_in': '产品入库',
        'other_in': '其他入库',
        'sales_return': '销售退货入库',
    }
    raw_type = (payload.get('type') or '').strip()
    raw_btype = (payload.get('business_type') or '').strip()
    if raw_type:
        if raw_type in type_alias:
            query = query.filter(InOrder.business_type == type_alias[raw_type])
        elif raw_type in type_alias.values():
            query = query.filter(InOrder.business_type == raw_type)
        else:
            return None, f'不支持的入库类型：{raw_type}'
    elif raw_btype:
        if raw_btype in type_alias:
            query = query.filter(InOrder.business_type == type_alias[raw_btype])
        elif raw_btype in type_alias.values():
            query = query.filter(InOrder.business_type == raw_btype)
        else:
            return None, f'不支持的入库类型：{raw_btype}'

    raw_start = (payload.get('date_start') or payload.get('start_date') or '').strip()
    raw_end = (payload.get('date_end') or payload.get('end_date') or '').strip()
    if raw_start:
        start_d = parse_date_value(raw_start)
        if start_d is None:
            return None, '开始日期格式不正确，应为 YYYY-MM-DD'
        query = query.filter(InOrder.date >= start_d)
    if raw_end:
        end_d = parse_date_value(raw_end)
        if end_d is None:
            return None, '结束日期格式不正确，应为 YYYY-MM-DD'
        query = query.filter(InOrder.date <= end_d)

    raw_supplier_id = payload.get('supplier_id')
    if raw_supplier_id not in (None, '', 'None', 'null'):
        if not str(raw_supplier_id).strip().isdigit():
            return None, '供应商ID格式不正确'
        query = query.filter(InOrder.supplier_id == int(str(raw_supplier_id).strip()))

    keyword = (payload.get('search') or payload.get('keyword') or '').strip()
    if keyword:
        query = _apply_in_order_search(query, keyword)

    return query, None


def _production_draft_error(order):
    from services.work_order_sync import check_work_order_finished_receipt, check_work_order_return_remaining

    db.session.flush()
    db.session.expire(order, ['items'])
    if (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 '):
        from services.subcontract_returns import _return_error
        return _return_error(order, editing=True)
    error = check_work_order_finished_receipt(order, include_pending=True)
    if not error and getattr(order, 'source_project_requisition_id', None):
        _, error = check_work_order_return_remaining(order)
    return error


def _supplied_receipt_error(order):
    if any(row.is_customer_supplied for row in order.items):
        if order.business_type != '其他入库':
            return '含客供料的单据只能使用其他入库类型'
        if not order.customer_id:
            return '含客供料的其他入库单必须选择客户'
    return None


def get_reverted_in_order_ids(order_ids):
    """P2（2026-10-03）：批量判定哪些入库单"曾完成后被反提交"。

    判据（append-only 流水事实源，INVENTORY_TRUTH ③）：存在
    StockTransaction(transaction_type='revert_in', reference_type='in_order',
    reference_id=单据id) 的流水——revert_in_order 与 batch_revert_in_order
    均写该类型流水。

    背景：反提交只回退库存、不释放来源采购订单 received_quantity 预留（只有
    删除草稿 delete_in_order 才释放，见本文件 revert 分支注释）。此类
    "反提交草稿"若长期滞留，采购订单将持续显示已收货而仓库库存已回退。
    本函数供列表/详情页对该类草稿做醒目标识，与普通新草稿区分。

    回归测试：tests/test_reverted_in_order_badge.py。
    """
    from app import StockTransaction
    ids = [i for i in (order_ids or []) if i is not None]
    if not ids:
        return set()
    rows = (StockTransaction.query
            .with_entities(StockTransaction.reference_id)
            .filter(
                StockTransaction.transaction_type == 'revert_in',
                StockTransaction.reference_type == 'in_order',
                StockTransaction.reference_id.in_(ids),
            )
            .distinct()
            .all())
    return {row[0] for row in rows}


def get_in_order_purchase_reservation_ids(order_ids):
    """批量找出关联有效采购明细且仍有收货预留的入库单，仅用于显示提示。"""
    from app import InOrderItem, PurchaseOrder, PurchaseOrderItem
    ids = {i for i in (order_ids or []) if i is not None}
    if not ids:
        return set()
    rows = (db.session.query(InOrderItem.in_order_id)
            .join(PurchaseOrderItem, InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id)
            .join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id)
            .filter(InOrderItem.in_order_id.in_(ids), InOrderItem.quantity > 0,
                    PurchaseOrderItem.received_quantity > 0)
            .distinct().all())
    return {row[0] for row in rows}


def _parse_item_batch_no(value):
    """P0 批次/有效期捕获：解析行级批次号。

    返回 (batch_no, err_msg)。空值归一化为 None；超长（>50）返回
    错误提示（不静默截断，防止脏数据入库后对不上源头单据）。
    """
    batch_no = (value or '').strip()
    if len(batch_no) > 50:
        return None, '批次号不能超过 50 个字符'
    return batch_no or None, None


def _resolve_item_batch_no(value, previous=None):
    number, error = _parse_item_batch_no(value)
    if error or (not number and not previous):
        return number, error
    from app import resolve_document_batch_no
    return resolve_document_batch_no(number, previous)


def _parse_item_expiry_date(value):
    """P0 批次/有效期捕获：解析行级有效期（到日）。

    返回 (date_obj, err_msg)。空值归一化为 None。
    兼容从 Excel/WPS 直接复制粘贴的常见写法：
    ``2026-09-19`` / ``2026/9/19`` / ``2026.9.19`` / ``2026年9月19日``，
    并自动剥离单元格附带的时间部分（``2026/9/19 0:00``、``2026-09-19 08:30:00``）。
    非法格式返回错误提示，不静默丢弃。
    """
    if value is None:
        return None, None
    from datetime import date as _date, datetime as _datetime
    # Excel 单元格（openpyxl）常给 datetime，必须先降成日期，否则会把时间部分
    # 一起写进 db.Date 列（SQLite 宽容、MySQL/PG 会报错或截断）。datetime 是
    # date 的子类，所以这一支必须放在 isinstance(..., date) 之前。
    if isinstance(value, _datetime):
        return value.date(), None
    if isinstance(value, _date):
        return value, None
    raw = str(value).strip()
    if not raw:
        return None, None
    # Excel/WPS 单元格常带时间后缀，只取日期部分
    raw = raw.split()[0] if ' ' in raw else raw
    raw = raw.replace('年', '-').replace('月', '-').replace('日', '')
    normalized = raw.replace('/', '-').replace('.', '-')
    parts = normalized.split('-')
    if len(parts) != 3:
        return None, '有效期格式不正确，应为 YYYY-MM-DD'
    try:
        return _date(int(parts[0]), int(parts[1]), int(parts[2])), None
    except (TypeError, ValueError):
        return None, '有效期格式不正确，应为 YYYY-MM-DD'


def _product_header_project(business_type, contract_no, project_name):
    """Fill a missing product-header project from an exact contract master match."""
    if business_type != '产品入库' or project_name or not contract_no:
        return project_name
    from app import Contract
    contract = Contract.query.filter_by(contract_no=contract_no).first()
    return contract.project_name if contract else project_name


def resolve_purchase_receipt_contract(number, project, contract_id=None, *, original_contract=None):
    """Resolve an entered receipt line in the document's existing write transaction."""
    from app import Contract

    if not isinstance(number or '', str) or not isinstance(project or '', str):
        raise ValueError('合同编号和工程名称必须是文本')
    number, project = (number or '').strip(), (project or '').strip()
    if len(number) > 50 or len(project) > 200:
        raise ValueError('合同编号最多 50 个字符，工程名称最多 200 个字符')
    selected = contract_id not in (None, '', 'None', 'null')
    if selected:
        if type(contract_id) is not int and not (
                isinstance(contract_id, str) and contract_id.isascii() and contract_id.isdigit()):
            raise ValueError('合同ID格式不正确，请重新选择合同')
        contract_id = int(contract_id)
    else:
        contract_id = None
    unchanged = original_contract == (contract_id, number or None, project or None)
    contracts = Contract.query.populate_existing().with_for_update()
    if selected:
        contract = contracts.filter_by(id=contract_id).first()
        if not contract or (number and number != contract.contract_no) or (project and project != contract.project_name):
            raise ValueError('合同档案已变更或删除，请重新选择合同')
    elif not number:
        if project:
            raise ValueError('请填写合同编号')
        return None, None, None
    else:
        contract = contracts.filter_by(contract_no=number).first()
        if not contract and unchanged:
            return original_contract
        if not contract and number.isascii() and number.isdigit():
            matches = contracts.filter(Contract.status == 'active', Contract.contract_no.endswith(number)).limit(2).all()
            if len(matches) > 1:
                raise ValueError(f'尾号 {number} 匹配多个合同，请选择或填写完整合同编号')
            contract = next(iter(matches), None)
        if not contract:
            if not project:
                raise ValueError(f'合同 {number} 尚未建档，请填写工程名称')
            contract = Contract(contract_no=number, project_name=project, status='active')
            db.session.add(contract)
            db.session.flush()
    if contract.status != 'active':
        if unchanged:
            return original_contract
        raise ValueError(f'合同 {contract.contract_no} 已停用，请重新选择合同')
    if project and project != contract.project_name:
        raise ValueError(f'合同 {contract.contract_no} 的档案工程名称为“{contract.project_name}”，请核对')
    return contract.id, contract.contract_no, contract.project_name


def _in_order_print_title(order):
    """Use the saved business type consistently across built-in print outputs."""
    return (getattr(order, 'business_type', None) or '采购入库') + '单'


def _in_order_sales_sources(order):
    """Collect the saved header and line sales sources without guessing by material."""
    if order.business_type != '销售退货入库':
        return []
    sources = {}
    candidates = [order.source_sales_order] + [
        item.source_sales_order_item.sales_order
        for item in order.items if item.source_sales_order_item
    ]
    for source in candidates:
        if source:
            sources[source.order_no] = {'id': source.id, 'order_no': source.order_no}
    if order.source_sales_order_no and order.source_sales_order_no not in sources:
        sources[order.source_sales_order_no] = {'id': None, 'order_no': order.source_sales_order_no}
    return list(sources.values())


def _retitle_builtin_in_order_excel(output, order):
    """Retitle the filled managed workbook only; never rewrite a template file."""
    import io
    from openpyxl import load_workbook
    title = _in_order_print_title(order)
    if title == '采购入库单':
        return output
    workbook = load_workbook(output)
    try:
        for sheet in workbook.worksheets:
            if sheet['A1'].value == '采购入库单':
                sheet['A1'] = title
            label = sheet['D2'].value
            if isinstance(label, str) and label.startswith('采购入库单号：'):
                sheet['D2'] = title + '号：' + label.split('：', 1)[1]
            if order.business_type == '销售退货入库':
                sheet['A2'] = '退货客户：' + (order.customer.name if order.customer else '')
                sheet.cell(row=sheet.max_row + 1, column=1, value='原销售订单：' + '、'.join(
                    source['order_no'] for source in _in_order_sales_sources(order)))
        result = io.BytesIO()
        workbook.save(result)
        result.seek(0)
        return result
    finally:
        workbook.close()


def _build_in_order_excel(order, show_price=None):
    """按用户指定样式生成采购入库单 Excel（无合计行）。

    列：物料编码|品牌|物料名称|规格|单位|数量|单价|金额|合同编号；
    表头：供应商/采购入库单号/日期；底部：收货（起点对齐单价列）。
    返回填充好数据的 .xlsx 字节流。
    """
    import io as _io
    from flask import has_app_context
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
    ws.title = _in_order_print_title(order)

    thin = Side(style='thin', color='000000')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left_align = Alignment(horizontal='left', vertical='center')
    right_align = Alignment(horizontal='right', vertical='center')
    title_font = Font(name='微软雅黑', size=16, bold=True)
    body_font = Font(name='微软雅黑', size=11)
    header_font = Font(name='微软雅黑', size=11, bold=True)

    for idx, width in enumerate([12, 10, 20, 14, 6, 8, 10, 10, 12], start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    ws.merge_cells('A1:I1')
    ws['A1'] = _in_order_print_title(order)
    ws['A1'].font = title_font
    ws['A1'].alignment = center
    ws.row_dimensions[1].height = 26

    supplier = order.supplier.name if getattr(order, 'supplier', None) else ''
    order_no = getattr(order, 'order_no', None) or ''
    date_str = ''
    if getattr(order, 'date', None):
        try:
            date_str = order.date.strftime('%Y-%m-%d')
        except Exception:
            date_str = str(order.date)
    contract_no = getattr(order, 'contract_no', None) or ''

    ws.merge_cells('A2:C2')
    ws['A2'] = _sanitize_excel_cell(
        f'退货客户：{order.customer.name if order.customer else ""}'
        if getattr(order, 'business_type', None) == '销售退货入库' else f'供应商：{supplier or ""}'
    )
    ws.merge_cells('D2:F2')
    ws['D2'] = _sanitize_excel_cell(f'{_in_order_print_title(order)}号：{order_no}')
    ws.merge_cells('G2:I2')
    ws['G2'] = _sanitize_excel_cell(f'日期：{date_str}')
    for cell in ('A2', 'D2', 'G2'):
        ws[cell].font = body_font
        ws[cell].alignment = left_align

    headers = ['物料编码', '品牌', '物料名称', '规格', '单位', '数量',
               *(['单价', '金额'] if show_price else ['工程名称', '备注']), '合同编号']
    for col, text in enumerate(headers, start=1):
        c = ws.cell(row=3, column=col, value=text)
        c.font = header_font
        c.alignment = center
        c.border = border

    row = 4
    for item in list(getattr(order, 'items', None) or []):
        material = getattr(item, 'material', None)
        vals = [
            (material.code if material is not None and getattr(material, 'code', None) else '') or '',
            (material.brand if material is not None and getattr(material, 'brand', None) else '') or '',
            (material.name if material is not None and getattr(material, 'name', None) else '') or '',
            (material.spec if material is not None and getattr(material, 'spec', None) else '') or '',
        ]
        unit = ''
        if material is not None and getattr(material, 'unit', None):
            unit = material.unit.name or ''
        for col, value in enumerate(vals, start=1):
            ws.cell(row=row, column=col, value=_sanitize_excel_cell(value))
        ws.cell(row=row, column=5, value=_sanitize_excel_cell(unit))
        ws.cell(row=row, column=6, value=float(getattr(item, 'quantity', None) or 0)).number_format = '0.##'
        if show_price:
            ws.cell(row=row, column=7, value=float(getattr(item, 'price', None) or 0)).number_format = '0.00'
            ws.cell(row=row, column=8, value=float(getattr(item, 'amount', None) or 0)).number_format = '0.00'
        else:
            ws.cell(row=row, column=7, value=_sanitize_excel_cell(getattr(item, 'project_name', None) or ''))
            ws.cell(row=row, column=8, value=_sanitize_excel_cell(getattr(item, 'remark', None) or ''))
        ws.cell(row=row, column=9, value=_sanitize_excel_cell(getattr(item, 'contract_no', None) or contract_no or ''))
        for col in range(1, 10):
            c = ws.cell(row=row, column=col)
            c.font = body_font
            c.border = border
            c.alignment = right_align if col == 6 or (show_price and col in (7, 8)) else center
        row += 1

    # 预留空白明细行（至少补到第 11 行结束，便于打印/手写补录）
    while row < 12:
        for col in range(1, 10):
            c = ws.cell(row=row, column=col)
            c.border = border
            c.font = body_font
        row += 1

    # 「收货：」签名行：起点对齐「单价」列（G 列），向右延伸留出签字空间
    ws.merge_cells(f'G{row}:I{row}')
    ws.cell(row=row, column=7, value='收货：').alignment = Alignment(
        horizontal='left', vertical='center')
    for col in range(7, 10):
        ws.cell(row=row, column=col).font = body_font
    ws.row_dimensions[row].height = 22

    if getattr(order, 'business_type', None) == '销售退货入库':
        ws.merge_cells(start_row=row + 1, start_column=1, end_row=row + 1, end_column=9)
        ws.cell(row=row + 1, column=1, value=_sanitize_excel_cell('原销售订单：' + '、'.join(
            source['order_no'] for source in _in_order_sales_sources(order)))).font = body_font

    output = _io.BytesIO()
    from services.excel_print_layout import fit_print_rows
    fit_print_rows(ws)
    wb.save(output)
    output.seek(0)
    return output


def _notify_completed_in_order(order_id, order_no):
    # The business transaction is final. Keep configuration reads off its session.
    from flask import current_app
    app_ref = current_app._get_current_object()
    try:
        from app import WechatShareConfig, _async_wechat_share_on_complete
        with app_ref.app_context():
            config = WechatShareConfig.query.filter_by(
                enabled=True, immediate_on_complete=True, share_in_order=True,
            ).first()
            if config:
                _async_wechat_share_on_complete(app_ref, config.id, order_id, order_no)
    except Exception as exc:
        try:
            app_ref.logger.warning('入库已完成，即时分享未启动 order_id=%s error=%s',
                                   order_id, type(exc).__name__)
        except Exception:
            # A broken diagnostic handler cannot change a committed receipt.
            import sys
            try:
                sys.stderr.write(f'WMS notification and logger failed: order_id={order_id}\n')
            except Exception:
                # Service processes may have no stderr. Never retry a completed document.
                return False
        return False
    return True


def register_in_order_routes(app):
    @app.route('/debug/in_order/<order_no>')
    @login_required
    def debug_in_order(order_no):
        """Disabled production debug endpoint."""
        abort(404)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/api/purchase_in_order/selectable')
    @require_role('warehouse', 'purchase')
    @login_required
    def api_purchase_in_order_selectable():
        from app import price_dimension_enabled
        prices_visible = price_dimension_enabled()
        """P1-7 采购退货出库：按单号/供应商搜索**已完成**的采购入库单，供退货选源。

        只返回 status='completed' 的采购入库单——采购退货只能退已实际入账的货
        （未完成的入库单尚未形成库存，退回无从谈起）。
        每行带上「可退数量 = 原行数量 − 已完成采购退货出库聚合量」，前端据此提示，
        后端在保存/完成时还会再校验一次（真闸）。
        """
        from sqlalchemy.orm import joinedload
        from app import (InOrder, InOrderItem, Material, Supplier,
                         STOCK_COMPARE_EPSILON, _purchase_returned_quantity_by_source_item,
                         round_to_2_decimals)
        from services.warehouse_identity import resolve_warehouse_text
        in_order_id = request.args.get('in_order_id', type=int) or 0
        supplier_id = request.args.get('supplier_id', type=int) or 0
        keyword = (request.args.get('search') or '').strip()
        keyword_lower = keyword.lower()
        limit = request.args.get('limit', 80, type=int)
        limit = min(max(limit, 1), 200)

        query = InOrder.query.options(
            joinedload(InOrder.supplier),
            joinedload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit),
        ).filter(InOrder.business_type == '采购入库', InOrder.status == 'completed')
        if in_order_id:
            query = query.filter(InOrder.id == in_order_id)
        if supplier_id:
            query = query.filter(InOrder.supplier_id == supplier_id)
        if keyword_lower:
            query = query.outerjoin(Supplier, InOrder.supplier_id == Supplier.id).filter(db.or_(
                db.func.lower(InOrder.order_no).like(f'%{keyword_lower}%'),
                db.func.lower(Supplier.name).like(f'%{keyword_lower}%'),
            ))
        orders = query.order_by(InOrder.date.desc(), InOrder.id.desc()).limit(limit).all()

        item_ids = [item.id for order in orders for item in order.items]
        returned_map = _purchase_returned_quantity_by_source_item(item_ids)

        result_orders = []
        flat_items = []
        for order in orders:
            order_items = []
            supplier_name = order.supplier.name if order.supplier else ''
            wh_obj = resolve_warehouse_text(order.warehouse or '') if (order.warehouse or '').strip() else None
            warehouse_id = wh_obj.id if wh_obj else None
            warehouse_name = wh_obj.name if wh_obj else (order.warehouse or '')
            for item in order.items:
                material = item.material
                returned = round_to_2_decimals(returned_map.get(item.id, 0))
                remaining = round_to_2_decimals((item.quantity or 0) - returned)
                if remaining <= STOCK_COMPARE_EPSILON:
                    continue
                row = {
                    'in_order_id': order.id,
                    'in_order_no': order.order_no,
                    'in_order_item_id': item.id,
                    'supplier_id': order.supplier_id,
                    'supplier_name': supplier_name,
                    'date': order.date.strftime('%Y-%m-%d') if order.date else '',
                    'warehouse': warehouse_name,
                    'warehouse_id': warehouse_id,
                    'material_id': item.material_id,
                    'material_code': material.code if material else '',
                    'material_name': material.name if material else '',
                    'spec': material.spec if material else '',
                    'unit': material.unit.name if material and material.unit else '',
                    'quantity': round_to_2_decimals(item.quantity or 0),
                    'returned_quantity': returned,
                    'remaining_quantity': remaining,
                    **({'price': round_to_2_decimals(item.price or 0)} if prices_visible else {}),
                }
                order_items.append(row)
                flat_items.append(row)
            if order_items:
                result_orders.append({
                    'id': order.id,
                    'order_no': order.order_no,
                    'supplier_id': order.supplier_id,
                    'supplier_name': supplier_name,
                    'date': order.date.strftime('%Y-%m-%d') if order.date else '',
                    'warehouse': warehouse_name,
                    'warehouse_id': warehouse_id,
                    'items': order_items,
                })
        return jsonify({'status': 'success', 'orders': result_orders, 'items': flat_items})

    @app.route('/in_order')
    @app.route('/other_in_order')
    @login_required
    def in_order_list():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (InOrder, InOrderItem, Material, PurchaseOrderItem, SalesOrderItem, Supplier,
                         _apply_header_or_item_contract_filters, _apply_in_order_search,
                         _apply_order_partner_text_filter,
                         _apply_status_date_filters, _get_order_list_filters,
                         _warehouse_document_match_clause,
                         get_default_warehouse, get_warehouse_query_options,
                         purchase_order_status_label, resolve_request_warehouse)
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        # per_page 必须有下限保护，传入 0 或负数会让 paginate 抛 ValueError 导致接口 500
        per_page = max(1, per_page)
        if per_page not in [10, 20, 50, 100, 200]:
            per_page = 20
        # 支持 ?type=purchase_in / ?type=product_in 英文简写参数，
        # 避免中文参数在 URL 中未经编码导致 Waitress Bad Request。
        # 同时向后兼容 ?business_type=采购入库（经正确编码的请求）。
        _type_alias = {
            'purchase_in': '采购入库',
            'product_in': '产品入库',
            'other_in': '其他入库',
            'sales_return': '销售退货入库',
        }
        business_type_filter = ''
        raw_type = 'other_in' if request.path == '/other_in_order' else (request.args.get('type') or '').strip()
        if raw_type in _type_alias:
            business_type_filter = _type_alias[raw_type]
        else:
            business_type_filter = (request.args.get('business_type') or '').strip()
            if business_type_filter not in ('采购入库', '产品入库', '其他入库', '销售退货入库'):
                business_type_filter = ''
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        allowed_sorts = {'order_no', 'date', 'supplier_id', 'business_type', 'purpose', 'status', 'created_at', 'total_amount'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        # BUG-2026-09-23-004（A-2）：本页是「明细表」——query 已 outerjoin(InOrderItem)
        # 按明细行展开，模板「金额」列渲染的是明细行金额 item.amount；但排序键此前写成
        # getattr(InOrder, 'total_amount')，打到的是**单据头**的冗余汇总列（页面根本不展示）。
        # 一个单据的多行共享同一个 total_amount，该键无法在行间区分先后，ORDER BY 实际退化成
        # 按主键序 —— 用户点「金额 ⇅」后可见的金额列完全无序（实测 asc 得到 5,20,10,40,…），
        # 且与 sort=order_no 的结果序列**完全相同**，证明行金额没参与比较。
        # 修复：金额排序落回与展示同口径的 InOrderItem.amount。
        # 无明细的单据该列为 NULL，按其原本的单据头 total_amount 兜底，避免排序结果中出现
        # 「无明细行莫名排最前/最后」的观感异常。
        if sort_by == 'total_amount':
            sort_col = db.func.coalesce(InOrderItem.amount, InOrder.total_amount)
        else:
            sort_col = getattr(InOrder, sort_by, InOrder.created_at)
        # 按单据左连接明细展示，待完成但没有明细的单据也能查到。
        query = db.session.query(InOrder, InOrderItem).outerjoin(InOrderItem, InOrderItem.in_order_id == InOrder.id).options(
            joinedload(InOrder.supplier),
            joinedload(InOrder.customer),
            joinedload(InOrder.source_purchase_order),
            joinedload(InOrder.source_sales_order),
            selectinload(InOrder.items),
            joinedload(InOrderItem.material).joinedload(Material.unit),
            joinedload(InOrderItem.source_purchase_order_item).joinedload(PurchaseOrderItem.purchase_order),
            joinedload(InOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order),
        )
        query = _apply_status_date_filters(query, InOrder, status_filter, date_start, date_end)
        warehouse, warehouse_error = resolve_request_warehouse(request.args, include_inactive=True)
        if warehouse:
            # BUG-2026-09-22-014：兼容仓库名/编码两种历史写法（R6 同根因收敛）
            query = query.filter(
                _warehouse_document_match_clause(InOrder.warehouse, warehouse))
        elif warehouse_error:
            query = query.filter(db.false())
        supplier_id = request.args.get('supplier_id', type=int) or 0
        # BUG-2026-08-29-003：供应商筛选此前只能「全名精确匹配或点选下拉」，
        # 手工输入部分名称时 supplier_id 为空、条件整体失效；改为 id 优先、
        # 否则按文本模糊匹配往来单位（名称/编码，大小写不敏感）。
        supplier_name_filter = (request.args.get('supplier_name') or '').strip()
        if supplier_id:
            query = query.filter(InOrder.supplier_id == supplier_id)
        else:
            query = _apply_order_partner_text_filter(query, InOrder, supplier_name_filter)
        if business_type_filter:
            query = query.filter(InOrder.business_type == business_type_filter)
        query = _apply_in_order_search(query, search)
        contract_no_filter = (request.args.get('contract_no') or '').strip()
        project_name_filter = (request.args.get('project_name') or '').strip()
        query = _apply_header_or_item_contract_filters(
            query, InOrder, InOrderItem, 'in_order_id',
            contract_no_filter=contract_no_filter,
            project_name_filter=project_name_filter,
            # BUG-2026-09-18-012：入库明细表按明细行展开，筛选须落到明细行
            item_level=True,
        )
        if sort_order == 'asc':
            query = query.order_by(sort_col.asc(), InOrder.id, InOrderItem.id)
        else:
            query = query.order_by(sort_col.desc(), InOrder.id, InOrderItem.id)
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        items = [
            type('InOrderListRow', (), {
                'in_order': order,
                'material': item.material if item else None,
                'source_purchase_order': (
                    item.source_purchase_order_item.purchase_order
                    if item and item.source_purchase_order_item and item.source_purchase_order_item.purchase_order
                    else order.source_purchase_order
                ),
                'source_sales_order': (
                    item.source_sales_order_item.sales_order
                    if item and item.source_sales_order_item and item.source_sales_order_item.sales_order
                    else order.source_sales_order
                ),
                'quantity': item.quantity if item else 0,
                'price': item.price if item else 0,
                'amount': item.amount if item else 0,
                'contract_no': item.contract_no if item else '',
                'project_name': item.project_name if item else '',
            })()
            for order, item in pagination.items
        ]
        # 序列化为可 JSON 的 dict，供 in_order.html 的 {{ suppliers|tojson }} 快速匹配下拉使用
        suppliers = [
            {'id': s.id, 'name': s.name, 'code': s.code}
            for s in Supplier.query.order_by(Supplier.name.asc(), Supplier.id.asc()).all()
        ]
        # 反向映射：中文业务类型 -> 英文 URL 参数，供模板生成分页/清除链接
        _type_reverse = {'采购入库': 'purchase_in', '产品入库': 'product_in', '其他入库': 'other_in', '销售退货入库': 'sales_return'}
        filters = {
            'status': status_filter,
            'search': search,
            'business_type': business_type_filter,
            'type_param': _type_reverse.get(business_type_filter, ''),
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
            'contract_no': contract_no_filter,
            'project_name': project_name_filter,
            'warehouse_id': warehouse.id if warehouse else '',
            'supplier_id': supplier_id,
            'supplier_name': supplier_name_filter,
        }
        page_title = f'{business_type_filter}明细表' if business_type_filter else '全部入库明细表'
        # 反提交草稿身份与采购预留分开判定；无采购来源时仅提示库存已回退。
        reverted_in_order_ids = get_reverted_in_order_ids(
            [row.in_order.id for row in items if row.in_order and row.in_order.id]
        )
        purchase_reservation_ids = get_in_order_purchase_reservation_ids(reverted_in_order_ids)
        # BUG-2026-09-23-003：本视图同时挂在 /in_order 与 /other_in_order 两个规则上，
        # Flask 的 url_for('in_order_list') 只会稳定解析到「后注册」的那个（/other_in_order），
        # 模板分页若走 url_for 会把采购入库明细表的翻页链接全部指到其他入库明细表；
        # 而 in_order_list 对 request.path == '/other_in_order' 会强制 type=other_in，
        # 连 type=purchase_in 也被丢弃。故把当前生效路径显式传给模板，分页按它拼绝对路径。
        list_base_path = request.path
        return render_template(
            'in_order.html',
            items=items,
            suppliers=suppliers,
            pagination=pagination,
            sort_by=sort_by,
            sort_order=sort_order,
            per_page=per_page,
            filters=filters,
            page_title=page_title,
            list_base_path=list_base_path,
            source_list_url=document_list_return(request.full_path, (list_base_path,)),
            reverted_in_order_ids=reverted_in_order_ids,
            purchase_reservation_ids=purchase_reservation_ids,
            purchase_order_status_label=purchase_order_status_label,
            warehouses=get_warehouse_query_options(),
            default_warehouse=get_default_warehouse(),
        )

    @app.route('/in_order/<int:id>')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def in_order_detail(id):
        from datetime import date
        from sqlalchemy.orm import joinedload
        from app import (Customer, InOrder, InOrderItem, Material, PurchaseOrder, PurchaseOrderItem,
                         SalesOrderItem, Supplier, _in_order_push_history, _in_order_push_source_type,
                         _in_order_push_quantities, build_purchase_order_execution, get_active_warehouses,
                         get_default_warehouse, get_recent_operation_logs,
                         location_management_enabled, validate_inventory_warehouse,
                         get_warehouse_stock_quantities_for_materials)
        order = InOrder.query.options(
            joinedload(InOrder.supplier),
            joinedload(InOrder.customer),
            joinedload(InOrder.operator),
            joinedload(InOrder.source_sales_order),
            joinedload(InOrder.items).joinedload(InOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order),
            joinedload(InOrder.source_purchase_order).joinedload(PurchaseOrder.supplier),
            joinedload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit),
            joinedload(InOrder.items).joinedload(InOrderItem.source_purchase_order_item).joinedload(PurchaseOrderItem.purchase_order),
        ).get_or_404(id)
        source_purchase_orders = {}
        for item in order.items:
            source_item = item.source_purchase_order_item
            if source_item and source_item.purchase_order:
                source_purchase_orders[source_item.purchase_order.id] = source_item.purchase_order
        return_shipment_lines = {}
        if order.business_type == '销售退货入库':
            from services.sales_returns import sales_return_links
            return_shipment_lines = {link.target_item_id: link for link in sales_return_links(order)}
        purchase_order_execution = {
            purchase_order_id: build_purchase_order_execution(purchase_order)
            for purchase_order_id, purchase_order in source_purchase_orders.items()
        }
        can_edit_header = order.status == 'pending' and current_user.role in ('admin', 'warehouse')
        suppliers = Supplier.query.order_by(Supplier.name.asc(), Supplier.id.asc()).all() if can_edit_header else []
        customers = Customer.query.order_by(Customer.name.asc(), Customer.id.asc()).all() if can_edit_header else []
        warehouses = get_active_warehouses() if can_edit_header else []
        warehouse_names = [warehouse.name for warehouse in warehouses]
        default_warehouse = get_default_warehouse() if can_edit_header else None
        stock_warehouse, _stock_error = validate_inventory_warehouse(order.warehouse or '')
        item_material_ids = [item.material_id for item in order.items if item.material_id]
        warehouse_stock = (
            get_warehouse_stock_quantities_for_materials(stock_warehouse, material_ids=item_material_ids)
            if stock_warehouse else None
        )
        # 先判定反提交身份，再按有效采购行及预留计数决定是否显示采购警示。
        is_reverted_draft = (
            order.status == 'pending' and order.id in get_reverted_in_order_ids([order.id])
        )
        has_purchase_reservation = (
            (is_reverted_draft or order.status == 'completed')
            and order.id in get_in_order_purchase_reservation_ids([order.id])
        )
        from services.work_order_sales import resolve_work_order_receipt_sales_line, work_order_receipt_sales_url
        sales_line, finished_sales_error = resolve_work_order_receipt_sales_line(order)
        finished_sales_url = (
            work_order_receipt_sales_url(order, sales_line)
            if sales_line and order.status == 'completed' and current_user.role in ('admin', 'warehouse') else None
        )
        return render_template(
            'in_order_detail.html',
            order=order,
            return_list_url=_IN_ORDER_LIST_URLS.get(order.business_type, '/in_order'),
            source_list_url=document_list_return(request.args.get('from_list'), ('/in_order', '/other_in_order')),
            is_reverted_draft=is_reverted_draft,
            has_purchase_reservation=has_purchase_reservation,
            suppliers=suppliers,
            push_history=_in_order_push_history(order),
            product_allocations=(_in_order_push_quantities(order)
                                 if order.business_type == '产品入库' and order.status == 'completed' else {}),
            can_push=order.status == 'completed' and _in_order_push_source_type(order) is not None,
            finished_sales_line=sales_line,
            finished_sales_url=finished_sales_url,
            finished_sales_error=finished_sales_error,
            customers=customers,
            warehouses=warehouses,
            warehouse_names=warehouse_names,
            default_warehouse=default_warehouse,
            location_management_enabled=location_management_enabled(),
            purchase_order_execution=purchase_order_execution,
            return_shipment_lines=return_shipment_lines,
            sales_return_sources=_in_order_sales_sources(order),
            today=date.today(),
            operation_logs=get_recent_operation_logs('in_order', id, document_created_at=order.created_at),
            warehouse_stock=warehouse_stock,
        )

    @app.route('/in_order/<int:id>/push')
    @require_role('warehouse')
    @login_required
    def in_order_push_page(id):
        from sqlalchemy.orm import joinedload
        from app import (Customer, Department, INBOUND_PUSH_TARGETS, InOrder, InOrderItem, Material,
                         _in_order_push_quantities, _in_order_push_source_type,
                         get_active_warehouses, normalize_stock_quantity)
        order = InOrder.query.options(
            joinedload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit)
        ).get_or_404(id)
        if order.status != 'completed':
            flash('仅已完成的采购入库单或其他入库单允许下推。', 'warning')
            return redirect(url_for('in_order_detail', id=id))
        if not _in_order_push_source_type(order):
            flash('当前入库业务类型不支持下推出库类单据。', 'warning')
            return redirect(url_for('in_order_detail', id=id))
        is_exchange = order.business_type == '销售退货入库'
        if is_exchange:
            from services.sales_returns import sales_return_links
            if len(sales_return_links(order).all()) != len(order.items):
                flash('退货来源和合同待核对，无法生成售后补发单', 'warning')
                return redirect(url_for('in_order_detail', id=id))
        pushed = _in_order_push_quantities(order)
        lines = []
        for item in order.items:
            pushed_quantity = pushed.get(item.id, 0)
            is_customer_supplied = bool(item.is_customer_supplied)
            # 客供料业务规则（CS-RULE-001）：客供料**不可下推**为出库类单据，
            # 因此对客供行把可下推量恒定为 0。
            #
            # 这不是"没实现的半成品"，而是一条**已确定的业务规则**：
            #   客供料是客户资产，只做「入多少、出多少」的过手登记，
            #   不得转为公司自有出库（领料/销售等）消耗。
            # 注意：本规则**不是**库存所有权隔离——系统仍不建立 owner_type
            # 余额账（见 WMS_BUSINESS_SCOPE.md §3.3 明确不做），
            # 客供与自购的库存数量仍合并在同一仓库账内。
            # 规则边界见 WMS_BUSINESS_SCOPE.md §3.3 与 INVENTORY_TRUTH.md。
            lines.append({
                'item': item,
                'in_quantity': normalize_stock_quantity(item.quantity or 0),
                'pushed_quantity': pushed_quantity,
                'available_quantity': 0 if is_customer_supplied else max(0, normalize_stock_quantity((item.quantity or 0) - pushed_quantity)),
                'is_customer_supplied': is_customer_supplied,
            })
        return render_template(
            'in_order_push.html', order=order, lines=lines,
            target_types={'after_sale_out': INBOUND_PUSH_TARGETS['after_sale_out']} if is_exchange else INBOUND_PUSH_TARGETS,
            customers=([order.customer] if order.customer else []) if is_exchange else Customer.query.order_by(Customer.code.asc()).all(),
            is_exchange=is_exchange, exchange_warehouses=get_active_warehouses() if is_exchange else [],
            departments=Department.query.filter(Department.status.in_(('active', '启用'))).order_by(Department.code.asc(), Department.id.asc()).all(),
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/push', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def create_in_order_push(id):
        from datetime import date
        import math
        from flask_login import current_user
        from sqlalchemy.orm import selectinload
        from app import (AfterSaleOutOrder, AfterSaleOutOrderItem, Customer,
                         Department, DocumentPushLine, INBOUND_PUSH_TARGETS,
                         InOrder, OperationLog, OutOrder, OutOrderItem,
                         _acquire_order_write_lock, _clean_int,
                         _in_order_push_quantities, _in_order_push_source_type,
                         _push_target_url, generate_order_no, get_request_ip, Material, normalize_stock_quantity,
                         round_to_2_decimals, validate_inventory_warehouse, location_management_enabled)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({'status': 'error', 'msg': '请求数据格式不正确'}), 400
        target_type = (payload.get('target_type') or '').strip()
        request_id = (payload.get('request_id') or '').strip()
        if target_type not in INBOUND_PUSH_TARGETS:
            return jsonify({'status': 'error', 'msg': '请选择有效的下推目标单据'}), 400
        if not request_id or len(request_id) > 100:
            return jsonify({'status': 'error', 'msg': '请求编号不能为空或过长'}), 400

        existing = DocumentPushLine.query.filter_by(
            created_by=current_user.id, source_document_id=id, request_id=request_id
        ).filter(DocumentPushLine.source_document_type.in_(('purchase_in_order', 'other_in_order', 'sales_return'))).first()
        if existing:
            return jsonify({
                'status': 'success', 'msg': '该请求已处理，未重复创建草稿',
                'id': existing.target_document_id,
                'order_no': existing.target_document_no,
                'url': _push_target_url(existing.target_document_type, existing.target_document_id),
                'replayed': True,
            })

        raw_items = payload.get('items')
        if not isinstance(raw_items, list) or not raw_items:
            return jsonify({'status': 'error', 'msg': '请至少选择一条可下推明细'}), 400
        try:
            requested = {}
            raw_quantities = {}
            replacement_codes = {}
            replacement_boxes = {}
            for raw in raw_items:
                if not isinstance(raw, dict):
                    raise ValueError
                item_id = int(raw.get('source_item_id'))
                quantity = float(raw.get('quantity'))
                if not math.isfinite(quantity) or quantity <= 0:
                    raise ValueError
                if item_id in requested:
                    return jsonify({'status': 'error', 'msg': f'来源明细 {item_id} 重复提交'}), 400
                raw_quantities[item_id] = raw.get("quantity")
                requested[item_id] = normalize_stock_quantity(quantity)
                box = raw.get('replacement_box_no', '')
                if not isinstance(box, str) or len(box.strip()) > 100 or any(ord(c) < 32 for c in box):
                    return jsonify(status='error', msg=f'明细 {item_id} 的补发箱号无效，请核对后重填'), 400
                replacement_boxes[item_id] = box.strip()
                replacement_code = raw.get('replacement_code') or ''
                if not isinstance(replacement_code, str) or len(replacement_code) > 50:
                    raise ValueError
                if replacement_code.strip():
                    replacement_codes[item_id] = replacement_code.strip()
        except (TypeError, ValueError, OverflowError):
            return jsonify({'status': 'error', 'msg': '下推数量必须是大于 0 的有效数字'}), 400

        try:
            locked, ok = _acquire_order_write_lock(InOrder, id, 'completed', selectinload(InOrder.items))
            if not ok:
                return jsonify({'status': 'error', 'msg': '来源单状态已变化，仅已完成单据允许下推'}), 409
            order = locked
            # P1-1：来源单未指定仓库时拒绝下推。下推目标草稿直接继承
            # order.warehouse（见下方两处 warehouse=order.warehouse），空仓库的
            # 出库/售后出库草稿后续无法完成（完成时仓库必填），只会成为死单。
            # 提前拦截并说明原因，不允许静默写空仓库。
            if not (order.warehouse or '').strip():
                db.session.rollback()
                return jsonify({
                    'status': 'error',
                    'msg': '来源入库单未指定仓库，无法下推；请先在来源单补充仓库归属',
                }), 400
            source_type = _in_order_push_source_type(order)
            if not source_type:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '仅采购入库单和其他入库单允许下推'}), 400
            is_exchange = source_type == 'sales_return'
            exchange_shipment = None
            outbound_warehouse = order.warehouse
            if replacement_codes and not is_exchange:
                db.session.rollback()
                return jsonify(status='error', msg='只有销售退货转售后补发允许选择替换物料'), 400
            if is_exchange:
                from services.sales_returns import exchange_return_error, sales_return_links
                links = sales_return_links(order).all()
                if (target_type != 'after_sale_out' or not links or len(links) != len(order.items)
                        or not all(item.contract_no for item in order.items)):
                    db.session.rollback()
                    return jsonify(status='error', msg='请核对原出库和合同，销售退货只能下推售后补发'), 409
                reason = exchange_return_error(order, order.items, order.customer_id)
                if reason:
                    db.session.rollback()
                    return jsonify(status='error', msg=reason), 409
                exchange_shipment = links[0].source_document_id
                warehouse, reason = validate_inventory_warehouse(warehouse_id=payload.get('warehouse_id'))
                if not warehouse:
                    db.session.rollback()
                    return jsonify(status='error', msg=reason or '请选择补发仓库'), 400
                outbound_warehouse = warehouse.name
            duplicate = DocumentPushLine.query.filter_by(
                created_by=current_user.id, source_document_type=source_type,
                source_document_id=id, request_id=request_id,
            ).first()
            if duplicate:
                db.session.rollback()
                return jsonify({
                    'status': 'success', 'msg': '该请求已处理，未重复创建草稿',
                    'id': duplicate.target_document_id, 'order_no': duplicate.target_document_no,
                    'url': _push_target_url(duplicate.target_document_type, duplicate.target_document_id),
                    'replayed': True,
                })

            source_items = {item.id: item for item in order.items}
            pushed = _in_order_push_quantities(order)
            selected = []
            for item_id, quantity in requested.items():
                item = source_items.get(item_id)
                if not item:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': f'来源明细 {item_id} 不属于当前入库单'}), 400
                if item.is_customer_supplied:
                    code = item.material.code if item.material else str(item.material_id)
                    db.session.rollback()
                    # 客供料业务规则（CS-RULE-001）：客供料是客户资产，只做
                    # 「入多少、出多少」的过手登记，不得下推为普通出库单消耗。
                    # 这是**已确定的业务规则**，不是"待补功能"；系统按
                    # WMS_BUSINESS_SCOPE.md §3.3 明确不做所有权隔离余额账。
                    return jsonify({'status': 'error', 'msg': f'物料 {code} 为客供料，按客供料规则不可下推为普通出库单；如需从客供仓出库，请在出库单中直接选择客供仓并关联对应合同/工程。'}), 409
                try:
                    check_device_quantity(item.material, raw_quantities[item_id], serialized=bool(item.box_no))
                except ValueError as error:
                    db.session.rollback()
                    return jsonify(status='error', msg=str(error)), 400
                source_quantity = normalize_stock_quantity(item.quantity or 0)
                used_quantity = pushed.get(item_id, 0)
                available = max(0, normalize_stock_quantity(source_quantity - used_quantity))
                if quantity > available + 1e-6:
                    code = item.material.code if item.material else str(item.material_id)
                    db.session.rollback()
                    return jsonify({
                        'status': 'error',
                        'msg': f'物料 {code} 超出可下推数量：入库 {source_quantity:g}，已下推 {used_quantity:g}，可下推 {available:g}，本次 {quantity:g}',
                    }), 409
                selected.append((item, quantity))

            target_definition = INBOUND_PUSH_TARGETS[target_type]
            if target_type == 'after_sale_out' and order.business_type == '销售退货入库':
                target_definition = dict(target_definition, label='售后补发单')
            source_label = {'purchase_in_order': '采购入库单', 'other_in_order': '其他入库单',
                            'sales_return': '销售退货入库单'}[source_type]
            remark = f'由{source_label} {order.order_no} 下推生成'
            target_items = []
            if target_type in ('requisition', 'other_out'):
                if target_type == 'requisition':
                    department_id = _clean_int(payload.get('department_id'))
                    department = db.session.get(Department, department_id) if department_id else None
                else:
                    department = None
                target = OutOrder(
                    # Both outbound business types share the proven OU sequence;
                    # business_type, not an untracked prefix, distinguishes them.
                    order_no=generate_order_no('OUT'),
                    date=date.today(), business_type=target_definition['business_type'],
                    warehouse=order.warehouse, purpose=(payload.get('purpose') or '').strip() or None,
                    picker=(payload.get('picker') or '').strip() or None,
                    department_id=department.id if department else None,
                    customer=(payload.get('party') or '').strip() or None,
                    status='pending', operator_id=current_user.id, remark=remark,
                )
                if target_type == 'other_out' and not target.purpose:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '下推其他出库单必须填写出库原因或用途'}), 400
                db.session.add(target)
                db.session.flush()
                for source_item, quantity in selected:
                    price = round_to_2_decimals(source_item.material.price or 0) if source_item.material else 0
                    target_item = OutOrderItem(
                        out_order_id=target.id, material_id=source_item.material_id,
                        quantity=quantity, price=price,
                        amount=round_money_product(quantity, price),
                        contract_id=source_item.contract_id, contract_no=source_item.contract_no,
                        project_name=source_item.project_name, remark=source_item.remark,
                    )
                    db.session.add(target_item)
                    db.session.flush()
                    target_items.append((source_item, quantity, target_item.id))
                target.total_amount = round_to_2_decimals(sum(round_money_product(quantity, round_to_2_decimals(source_item.material.price or 0) if source_item.material else 0) for source_item, quantity in selected))
            else:
                customer_id = order.customer_id if is_exchange else _clean_int(payload.get('customer_id'))
                customer = db.session.get(Customer, customer_id) if customer_id else None
                if not customer:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '下推售后出库单必须选择有效客户'}), 400
                reason = (payload.get('reason') or '').strip()
                if not reason:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': '下推售后出库单必须填写售后原因'}), 400
                location = payload.get('location') or ''
                if not isinstance(location, str) or len(location.strip()) > 100:
                    db.session.rollback()
                    return jsonify(status='error', msg='库位格式不正确或长度超过100字'), 400
                if location_management_enabled() and not location.strip():
                    db.session.rollback()
                    return jsonify(status='error', msg='请选择售后出库库位'), 400
                target = AfterSaleOutOrder(
                    order_no=generate_order_no('ASO'), date=date.today(), customer_id=customer.id,
                    customer=customer.name, contact=customer.contact, phone=customer.phone,
                    warehouse=outbound_warehouse, reason=reason, remark=remark,
                    location=location.strip(),
                    source_out_order_id=exchange_shipment,
                    source_sales_order_id=order.source_sales_order_id if is_exchange else None,
                    status='pending', operator_id=current_user.id,
                )
                db.session.add(target)
                db.session.flush()
                for source_item, quantity in selected:
                    material = source_item.material
                    if is_exchange and source_item.id in replacement_codes:
                        material = Material.query.filter_by(code=replacement_codes[source_item.id]).first()
                    if is_exchange and (not material or material.status == 'inactive'):
                        db.session.rollback()
                        return jsonify(status='error', msg='补发物料不存在或已停用，请核对物料编码'), 400
                    box = replacement_boxes[source_item.id] if is_exchange else ''
                    if is_exchange and source_item.box_no and not box:
                        db.session.rollback()
                        return jsonify(status='error', msg=f'原退箱号 {source_item.box_no}，请选择原机返还或填写实际补发箱号'), 400
                    try:
                        check_device_quantity(material, raw_quantities[source_item.id], serialized=bool(box))
                        if box:
                            from services.sales_returns import check_replacement_box
                            check_replacement_box(source_item, material.id, box)
                    except ValueError as error:
                        db.session.rollback()
                        return jsonify(status='error', msg=str(error)), 409
                    price = round_to_2_decimals(material.price or 0) if material else 0
                    target_item = AfterSaleOutOrderItem(
                        replacement_box_no=box or None,
                        after_sale_out_order_id=target.id, material_id=material.id if material else source_item.material_id,
                        quantity=quantity, price=price,
                        amount=round_money_product(quantity, price),
                        contract_id=source_item.contract_id, contract_no=source_item.contract_no,
                        project_name=source_item.project_name, remark=source_item.remark,
                    )
                    db.session.add(target_item)
                    db.session.flush()
                    target_items.append((source_item, quantity, target_item.id))
                target.total_amount = round_to_2_decimals(sum(item.amount for item in target.items))

            for source_item, quantity, target_item_id in target_items:
                db.session.add(DocumentPushLine(
                    source_document_type=source_type, source_document_id=order.id,
                    source_document_no=order.order_no, source_item_id=source_item.id,
                    target_document_type=target_type, target_document_id=target.id,
                    target_document_no=target.order_no, target_item_id=target_item_id,
                    pushed_quantity=quantity, status='active', request_id=request_id,
                    created_by=current_user.id,
                ))
            db.session.add(OperationLog(
                user_id=current_user.id, operation_type='单据下推',
                operation_content=f'{source_label} {order.order_no} 下推{target_definition["label"]} {target.order_no}（草稿）',
                target_type=target_type, target_id=target.id, ip_address=get_request_ip(),
            ))
            db.session.commit()
            return jsonify({
                'status': 'success', 'msg': f'{target_definition["label"]}草稿创建成功，库存未发生变化',
                'id': target.id, 'order_no': target.order_no,
                'url': _push_target_url(target_type, target.id), 'replayed': False,
            })
        except Exception as exc:
            db.session.rollback()
            app.logger.exception('入库单下推失败: %s', exc)
            return jsonify({'status': 'error', 'msg': '下推失败，请稍后重试'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/update', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def update_in_order(id):
        """Update the header fields of a draft inbound order."""
        from app import (Customer, InOrder, Supplier, _clean_int, api_error, assert_warehouse_active,
                         get_default_warehouse, is_future_date, location_management_enabled,
                         log_operation, parse_date_value, recalculate_order_total,
                         validate_inventory_warehouse)
        def fail(message, code=400):
            db.session.rollback()
            return api_error(message, code)

        order = InOrder.query.get_or_404(id)
        if order.status != 'pending':
            return fail('只有草稿状态的入库单可以编辑')

        payload = request.get_json(silent=True)
        data = payload if isinstance(payload, dict) else request.form

        order_date = parse_date_value(data.get('date'), None)
        if not order_date:
            return fail('日期格式不正确，请重新选择日期')
        if is_future_date(order_date):
            return fail('入库日期不能晚于今天')

        new_supplier_id = None
        supplier_id = _clean_int(data.get('supplier_id'))
        if supplier_id:
            supplier = db.session.get(Supplier, supplier_id)
            if not supplier:
                return fail('请选择有效的供应商')
            new_supplier_id = supplier.id
        new_customer_id = None
        customer_id = _clean_int(data.get('customer_id'))
        if customer_id:
            customer = db.session.get(Customer, customer_id)
            if not customer:
                return fail('请选择有效的客户')
            new_customer_id = customer.id

        business_type = (data.get('business_type') or order.business_type or '').strip()
        new_business_type = (
            business_type
            if business_type in ('采购入库', '产品入库', '其他入库', '销售退货入库')
            else order.business_type
        )
        if '销售退货入库' in (order.business_type, new_business_type):
            return fail('销售退货请从原出库明细编辑', 409)
        prospective = type('_ProspectiveInOrder', (), {
            'items': order.items,
            'business_type': new_business_type,
            'customer_id': new_customer_id,
        })()
        ownership_error = _supplied_receipt_error(prospective)
        if ownership_error:
            return fail(ownership_error)

        warehouse = (data.get('warehouse') or '').strip()
        raw_warehouse_id = data.get('warehouse_id')
        if not warehouse and not raw_warehouse_id:
            default_wh = get_default_warehouse()
            if default_wh:
                warehouse = default_wh.name
        if not warehouse and not raw_warehouse_id:
            return fail('请选择仓库')
        wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
        if wh_err:
            return fail(wh_err)
        warehouse = wh_obj.name
        location = (data.get('location') or '').strip()
        if location_management_enabled() and not location:
            return fail('请选择库位')
        ok, wh_msg = assert_warehouse_active(warehouse, allow_empty=False)
        if not ok:
            return fail(wh_msg)

        if order.source_purchase_order_id or any(item.source_purchase_order_item_id for item in order.items):
            from services.in_order_completion import check_purchase_order_not_closed_for_inbound
            order.supplier_id = new_supplier_id
            valid, message = check_purchase_order_not_closed_for_inbound(order)
            if not valid:
                return fail(message)

        # 全部校验通过后再统一写回 ORM 对象，杜绝中途失败脏字段残留
        order.supplier_id = new_supplier_id
        order.customer_id = new_customer_id
        order.business_type = new_business_type
        order.date = order_date
        if (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 ') and order.purpose != (data.get('purpose') or '').strip():
            return fail('委外退料不能修改原单用途')
        order.purpose = (data.get('purpose') or '').strip()
        order.contract_no = (data.get('contract_no') or '').strip() or None
        order.project_name = _product_header_project(
            order.business_type, order.contract_no, (data.get('project_name') or '').strip()) or None
        order.warehouse = warehouse
        order.location = location
        order.remark = (data.get('remark') or '').strip()
        if (getattr(order, 'source_work_order_id', None)
                or getattr(order, 'source_project_requisition_id', None)
                or (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 ')):
            finish_error = _production_draft_error(order)
            if finish_error:
                return fail(finish_error)
        recalculate_order_total(order)

        try:
            db.session.commit()
            log_operation('编辑入库单', f'入库单：{order.order_no}', 'in_order', id)
            return jsonify({'status': 'success', 'msg': '保存成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'编辑入库单失败: {e}')
            return api_error('保存失败，请稍后重试')

    @app.route('/in_order/add')
    @app.route('/other_in_order/add')
    @require_role('warehouse', 'production')
    @login_required
    def in_order_add_page():
        from datetime import date, datetime
        from sqlalchemy.orm import joinedload
        from app import (Contract, Customer, Material, Supplier, Unit, generate_order_no,
                         get_active_warehouses, get_default_warehouse,
                         get_warehouse_stock_quantities_for_materials, location_management_enabled,
                         serialize_customer, serialize_material_with_stock, serialize_supplier,
                         serialize_unit, validate_inventory_warehouse)
        from app import InOrder, InOrderItem
        # P2 物料选择改服务端搜索：首屏不再把全部物料内联进页面（物料上万时
        # 首屏 HTML 体积与解析耗时随物料数线性增长）。只内联「初始缓存」：
        #   ① 编辑草稿单时，单据已有明细引用的物料必须在内（否则渲染不出名称）；
        #   ② 按编码升序的前 MATERIAL_INITIAL_CACHE_LIMIT 条，保证空关键词时
        #      下拉有内容可展示。
        # 其余物料由前端联想走 /api/material/search 按需拉取。
        MATERIAL_INITIAL_CACHE_LIMIT = 300
        order_id = request.args.get('order_id', type=int)
        order = None
        if order_id:
            order = InOrder.query.options(
                joinedload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit)
            ).get_or_404(order_id)
            if order.status != 'pending':
                abort(409, '只有反提交后的草稿入库单可以编辑')

        if (order and order.business_type == '销售退货入库') or request.args.get('type') in ('sales_return', 'return'):
            return redirect(url_for('sales_return_new', order_id=order_id))

        # 初始缓存组装：单据已有物料（编辑场景）优先，再补足前 N 条
        _preset_materials = []
        _preset_ids = set()
        if order is not None:
            for _item in order.items:
                if _item.material is not None and _item.material.id not in _preset_ids:
                    _preset_ids.add(_item.material.id)
                    _preset_materials.append(_item.material)
        if len(_preset_materials) < MATERIAL_INITIAL_CACHE_LIMIT:
            _extra = (
                Material.query.options(joinedload(Material.unit))
                .filter(~Material.id.in_(_preset_ids) if _preset_ids else db.true(),
                        db.or_(Material.status.is_(None), Material.status != 'inactive'))
                .order_by(Material.code.asc())
                .limit(MATERIAL_INITIAL_CACHE_LIMIT - len(_preset_materials))
                .all()
            )
            _preset_materials.extend(_extra)
        materials = _preset_materials
        units = Unit.query.all()
        order_type = 'other_in' if request.path == '/other_in_order/add' else (request.args.get('type') or '').strip().lower()
        source_purchase_order_id = request.args.get('source_purchase_order_id', type=int) or None
        source_sales_order_id = request.args.get('source_sales_order_id', type=int) or None
        is_product_in = order.business_type == '产品入库' if order else order_type in ('product', 'product_in')
        is_other_in = order.business_type == '其他入库' if order else order_type in ('other', 'other_in')
        # P1-5 销售退货入库：type=sales_return 进入；形态与其他入库一致（客户归属），
        # 但不启用"保存并完成"工具栏（退货高敏，两步走：先草稿后完成）
        is_sales_return = order.business_type == '销售退货入库' if order else order_type in ('sales_return', 'return')
        business_type = order.business_type if order else ('销售退货入库' if is_sales_return else ('其他入库' if is_other_in else ('产品入库' if is_product_in else '采购入库')))
        order_no = order.order_no if order else generate_order_no('OI' if is_other_in else ('PI' if is_product_in else ('SR' if is_sales_return else 'IN')))
        parties = Customer.query.order_by(Customer.code.asc()).all() if (is_other_in or is_sales_return) else Supplier.query.all()
        warehouses = get_active_warehouses()
        default_warehouse = get_default_warehouse()
        # BUG-2026-10-17-015-F07：单据页库存按单据仓库口径；新增页用默认仓。
        stock_warehouse = default_warehouse
        prefill_warehouse = (order.warehouse if order else request.args.get('warehouse')) or ''
        if prefill_warehouse.strip():
            stock_warehouse, _wh_err = validate_inventory_warehouse(prefill_warehouse.strip())
            if stock_warehouse:
                prefill_warehouse = stock_warehouse.name
        stock_map = (
            get_warehouse_stock_quantities_for_materials(stock_warehouse, [m.id for m in materials])
            if stock_warehouse else None
        )
        order_date = datetime.now().strftime('%Y-%m-%d')
        from app import price_dimension_enabled
        prices_visible = price_dimension_enabled()
        return render_template('in_order_add.html',
                             receipt_contracts=[dict(row._mapping) for row in db.session.query(
                                 Contract.contract_no, Contract.project_name, Contract.remark
                             ).filter(Contract.status == 'active').order_by(Contract.contract_no)] if business_type == '采购入库' else None,
                             materials=[serialize_material_with_stock(material, stock_warehouse, stock_map, quantity_only=not prices_visible)
                                        for material in materials],
                             units=[serialize_unit(unit) for unit in units],
                             suppliers=[serialize_customer(p) if (is_other_in or is_sales_return) else serialize_supplier(p) for p in parties],
                             customers=Customer.query.order_by(Customer.name).all() if is_product_in else [],
                             warehouses=warehouses,
                             default_warehouse=default_warehouse,
                             location_management_enabled=location_management_enabled(),
                             is_product_in=is_product_in,
                             is_other_in=is_other_in,
                             is_sales_return=is_sales_return,
                             business_type=business_type,
                             default_purpose=order.purpose if order else ('客户退货' if is_sales_return else ('其他入库' if is_other_in else ('生产完工入库' if is_product_in else '采购到货入库'))),
                             page_title=('编辑' if order else '新增') + business_type + '单',
                             supplier_required=not (is_product_in or is_other_in),
                             party_field='customer_id' if (is_other_in or is_sales_return) else 'supplier_id',
                             party_label='退货客户' if is_sales_return else ('客户' if is_other_in else ('生产来源' if is_product_in else '供应商')),
                             return_list_url=_IN_ORDER_LIST_URLS[business_type],
                             return_add_url='/other_in_order/add' if is_other_in else ('/in_order/add?type=product' if is_product_in else ('/in_order/add?type=sales_return' if is_sales_return else '/in_order/add')),
                             source_purchase_order_id=source_purchase_order_id,
                             source_sales_order_id=source_sales_order_id,
                             prefill={
                                 'auto_push_requisition': order.auto_push_requisition if order else False,
                                 'warehouse': prefill_warehouse,
                                 'location': order.location if order else (request.args.get('location') or '').strip(),
                                 'purpose': order.purpose if order else (request.args.get('purpose') or '').strip(),
                                 'contract_id': str(order.contract_id or '') if order else (request.args.get('contract_id') or '').strip(),
                                 'contract_no': order.contract_no if order else (request.args.get('contract_no') or '').strip(),
                                 'project_name': order.project_name if order else (request.args.get('project_name') or '').strip(),
                                 'remark': order.remark if order else (request.args.get('remark') or '').strip(),
                                 'customer': (request.args.get('customer') or '').strip(),
                                 'department_id': (request.args.get('department_id') or '').strip(),
                                 'supplier_id': str(order.supplier_id or '') if order else (request.args.get('supplier_id') or '').strip(),
                                 'customer_id': str(order.customer_id or '') if order else (request.args.get('customer_id') or '').strip(),
                             },
                             order_id=order.id if order else None,
                             order_no=order_no,
                             order_date=order.date.strftime('%Y-%m-%d') if order and order.date else order_date,
                             edit_items=[{
                                 'line_id': item.id,
                                 'is_customer_supplied': bool(item.is_customer_supplied),
                                 'material_code': item.material.code,
                                 'source_purchase_order_item_id': item.source_purchase_order_item_id,
                                 'quantity': item.quantity,
                                 **({'price': item.price} if prices_visible else {}),
                                 # BUG-2026-09-21-003：行级批次号/有效期必须随编辑回填，
                                 # 否则编辑保存时旧明细被整批删除重建，两字段被静默清空。
                                 'box_no': item.box_no or '',
                                 'batch_no': item.batch_no or '',
                                 'expiry_date': item.expiry_date.strftime('%Y-%m-%d') if item.expiry_date else '',
                                 'contract_id': item.contract_id,
                                 'contract_no': item.contract_no or '',
                                 'project_name': item.project_name or '',
                                 'remark': item.remark or '',
                             } for item in order.items] if order else [],
                             today=date.today())

    @app.route('/in_order/save-result')
    @require_role('warehouse')
    @login_required
    def in_order_save_result():
        from app import InOrder
        return web_document_save_result('add_in_order', InOrder)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/add', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_idempotent
    def add_in_order():
        from datetime import date, datetime
        from flask_login import current_user
        from app import (_clean_int, _purchase_reservation_error, Customer, InOrder, InOrderItem, Material, PurchaseOrder,
                         PurchaseOrderItem, SalesOrder, SalesOrderItem,
                         api_error, assert_warehouse_active,
                         generate_order_no, get_default_warehouse,
                         is_future_date,
                         location_management_enabled, log_operation,
                         purchase_in_order_requires_order, recalculate_order_total,
                         round_to_2_decimals, update_purchase_order_status,
                         validate_inventory_warehouse,
                         validate_purchase_receive_quantity,
                         validate_sales_return_quantity)
        def fail(message, code=400):
            db.session.rollback()
            return api_error(message, code)

        # Support both form data and JSON
        if request.is_json:
            data = request.get_json(silent=True) or {}
            order_id = data.get('order_id')
            order_no = (data.get('order_no') or '').strip()
            supplier_id = data.get('supplier_id')
            customer_id = data.get('customer_id')
            date_str = (data.get('date') or '').strip()
            business_type = (data.get('business_type') or '').strip()
            purpose = (data.get('purpose') or data.get('business_type') or '').strip()
            warehouse = (data.get('warehouse') or '').strip()
            # P1-6：JSON 模式同样收 warehouse_id（ID 优先，名称为旧客户端兜底）。
            # 注意 JSON 里 warehouse_id 是 int，不能 .strip()（会 AttributeError）。
            raw_warehouse_id = data.get('warehouse_id')
            location = (data.get('location') or '').strip()
            auto_push_requisition = data.get('auto_push_requisition') in (True, 1, '1', 'true', 'True', 'yes', 'on')
            remark = (data.get('remark') or '').strip()
            items_data = data.get('items', [])
        else:
            data = request.form
            order_id = data.get('order_id')
            order_no = (data.get('order_no') or '').strip()
            supplier_id = request.form.get('supplier_id')
            customer_id = request.form.get('customer_id')
            date_str = (request.form.get('date') or '').strip()
            business_type = (request.form.get('business_type') or '').strip()
            purpose = (request.form.get('purpose') or '').strip()
            warehouse = (request.form.get('warehouse') or '').strip()
            # P1-6：表单模式同样收 warehouse_id（ID 优先，名称为旧客户端兜底）。
            # 表单值是字符串，validate_inventory_warehouse 内部 int() 能处理。
            raw_warehouse_id = request.form.get('warehouse_id')
            location = (request.form.get('location') or '').strip()
            auto_push_requisition = request.form.get('auto_push_requisition') in ('1', 'true', 'True', 'yes', 'on')
            remark = (request.form.get('remark') or '').strip()
            items_data = []

        if business_type in ('销售退货入库', '销售退货', 'sales_return'):
            return fail('请从已完成的销售出库单选择退货明细和合同', 409)
        existing_id = _clean_int(order_id)
        existing = db.session.get(InOrder, existing_id) if existing_id else None
        if existing and existing.business_type == '销售退货入库':
            return fail('销售退货请从原出库明细编辑', 409)

        # 合同/工程字段（JSON 与表单两种模式统一提取）
        contract_id = (data.get('contract_id') if request.is_json else request.form.get('contract_id'))
        contract_no = ((data.get('contract_no') if request.is_json else request.form.get('contract_no')) or '').strip()
        project_name = ((data.get('project_name') if request.is_json else request.form.get('project_name')) or '').strip()
        project_name = _product_header_project(business_type, contract_no, project_name)

        # BUG-2026-08-02-001 修复：仓库是入库单必填字段，与库位管理是否启用无关。
        # 未填写时若开启“录单优先取默认仓库”，自动带入默认仓库。
        # P1-6：ID 与名称任一有值即视为已指定，不再回退默认仓。
        if not warehouse and not raw_warehouse_id:
            default_wh = get_default_warehouse()
            if default_wh:
                warehouse = default_wh.name
        if not warehouse and not raw_warehouse_id:
            return fail('请选择仓库', 400)
        # BUG-2026-09-22-014：仓库原文落库是编码/名称混写的写入源头——
        # 客户端传什么存什么（脚本/旧版 App 传编码 WH-TEST、Web 表单传名称），
        # 下游按仓库过滤的列表/报表/导出被迫到处做双匹配兜底。此处与全仓
        # 写侧约定（INV-AUDIT-005）对齐：校验存在且启用后统一写规范化仓库名，
        # 名称/编码输入均可，未知仓库直接拒绝。
        # P1-6：ID 优先解析（前端已改为传 warehouse_id），名称作为旧客户端兜底。
        wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
        if wh_err:
            return fail(wh_err, 400)
        warehouse = wh_obj.name

        # AGENTS.md 规则二：开启库位管理时，库位为必填项
        if location_management_enabled() and not location:
            return fail('请选择库位', 400)

        materials_by_code = {}
        if request.is_json:
            if not isinstance(items_data, list) or not items_data:
                return fail('入库单至少需要一条明细', 400)
            requested_codes = {(it.get('code') or '').strip() for it in items_data if isinstance(it, dict) and (it.get('code') or '').strip()}
            if requested_codes:
                materials_by_code = {m.code: m for m in Material.query.filter(Material.code.in_(requested_codes)).all()}
            for index, item_data in enumerate(items_data, 1):
                if not isinstance(item_data, dict):
                    return fail(f'第 {index} 行入库明细格式不正确', 400)
                material_code = (item_data.get('code') or '').strip()
                if not material_code and not (business_type == '产品入库' and item_data.get('name')):
                    message = '请填写物料名称或物料编码' if business_type == '产品入库' else '请选择物料'
                    return fail(f'第 {index} 行{message}', 400)
                material = materials_by_code.get(material_code) if material_code else None
                if not material and business_type != '产品入库':
                    return fail(f'第 {index} 行物料 {material_code} 不存在', 400)
                try:
                    check_device_quantity(materials_by_code.get(material_code), item_data.get('quantity', 0),
                                          unit_hint=item_data.get('unit'),
                                          serialized=business_type == '产品入库' and bool((item_data.get('box_no') or '').strip()))
                except ValueError as error:
                    return fail(f'第 {index} 行 {material_code}：{error}', 400)
                try:
                    quantity = round_to_2_decimals(item_data.get('quantity', 0))
                except (TypeError, ValueError):
                    quantity = 0
                if quantity <= 0:
                    return fail(f'第 {index} 行物料 {material_code} 的数量必须大于0', 400)
        else:
            # 表单模式：新建必填往来方与明细；编辑草稿若携带 items_json 同样解析校验并替换原明细
            if not order_id:
                if business_type == '采购入库' and not supplier_id:
                    return fail('采购入库单必须选择供应商', 400)
                if business_type == '销售退货入库' and not customer_id:
                    return fail('销售退货入库单必须选择退货客户', 400)
            items_json = (request.form.get('items_json') or '').strip()
            if items_json:
                try:
                    items_data = json.loads(items_json)
                except (ValueError, TypeError):
                    return fail('明细 JSON 格式错误', 400)
                if not isinstance(items_data, list) or not items_data:
                    return fail('入库单至少需要一条明细', 400)
                requested_codes = {(it.get('code') or '').strip() for it in items_data if isinstance(it, dict) and (it.get('code') or '').strip()}
                if requested_codes:
                    materials_by_code = {m.code: m for m in Material.query.filter(Material.code.in_(requested_codes)).all()}
                for index, item_data in enumerate(items_data, 1):
                    if not isinstance(item_data, dict):
                        return fail(f'第 {index} 行入库明细格式不正确', 400)
                    material_code = (item_data.get('code') or '').strip()
                    if not material_code and not (business_type == '产品入库' and item_data.get('name')):
                        message = '请填写物料名称或物料编码' if business_type == '产品入库' else '请选择物料'
                        return fail(f'第 {index} 行{message}', 400)
                    try:
                        check_device_quantity(materials_by_code.get(material_code), item_data.get('quantity', 0),
                                              unit_hint=item_data.get('unit'),
                                              serialized=business_type == '产品入库' and bool((item_data.get('box_no') or '').strip()))
                    except ValueError as error:
                        return fail(f'第 {index} 行 {material_code}：{error}', 400)
                    try:
                        quantity = round_to_2_decimals(item_data.get('quantity', 0))
                    except (TypeError, ValueError):
                        quantity = 0
                    if quantity <= 0:
                        return fail(f'第 {index} 行物料 {material_code} 的数量必须大于0', 400)
            elif not order_id:
                return fail('入库单至少需要一条明细', 400)

        if order_id and order_id not in ('None', '', 'null'):
            try:
                order_id = int(order_id)
            except (ValueError, TypeError):
                order_id = None
        else:
            order_id = None

        if business_type not in ('采购入库', '产品入库', '其他入库', '销售退货入库'):
            business_type = '产品入库' if order_no.startswith('PI') or purpose == '产品入库' else '采购入库'

        try:
            if order_id:
                order = db.session.get(InOrder, order_id)
                if not order:
                    return fail('入库单不存在，请刷新后重试')
                if order.status != 'pending':
                    return fail('只有待处理的入库单可以修改')
            else:
                prefix = {'采购入库': 'IN', '产品入库': 'PI', '其他入库': 'OI', '销售退货入库': 'SR'}[business_type]
                order_no = generate_order_no(prefix)

                order = InOrder.query.filter_by(order_no=order_no).first()
                if order:
                    # 新建不能凭预览单号复用草稿；编辑必须显式携带 order_id。
                    db.session.rollback()
                    return fail('入库单号已存在，不能覆盖原单据。请刷新新增页面后重试；编辑原单请从原单据打开。', 409)
                else:
                    order = InOrder(
                        order_no=order_no,
                        date=date.today(),
                        business_type=business_type,
                        operator_id=current_user.id
                    )
                    db.session.add(order)
                    db.session.flush()

            if supplier_id:
                try:
                    parsed_supplier_id = int(supplier_id)
                except (TypeError, ValueError):
                    return fail('请选择有效的供应商')
                from app import Supplier
                supplier_cls = locals().get('Supplier') or globals().get('Supplier')
                if supplier_cls is not None:
                    supplier = db.session.get(supplier_cls, parsed_supplier_id)
                    if not supplier:
                        return fail('请选择有效的供应商')
                    order.supplier_id = supplier.id
                else:
                    order.supplier_id = parsed_supplier_id
            else:
                order.supplier_id = None
            if customer_id:
                try:
                    customer = db.session.get(Customer, int(customer_id))
                except (TypeError, ValueError):
                    customer = None
                if not customer:
                    return fail('请选择有效的客户')
                order.customer_id = customer.id
            else:
                order.customer_id = None
            # P1-5：销售退货入库单必须归属退货客户（JSON 与表单两模式统一在此拦截）
            if business_type == '销售退货入库' and not order.customer_id:
                return fail('销售退货入库单必须选择退货客户')

            if date_str:
                try:
                    order.date = datetime.strptime(date_str, '%Y-%m-%d').date()
                except ValueError:
                    return fail('日期格式不正确，请重新选择日期')
            if is_future_date(order.date):
                return fail('入库日期不能晚于今天', 400)

            order.business_type = business_type
            order.auto_push_requisition = bool(auto_push_requisition and business_type == '采购入库')
            if (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 ') and order.purpose != purpose:
                return fail('委外退料不能修改原单用途')
            order.purpose = purpose
            order.warehouse = warehouse
            order.location = location
            order.remark = remark
            if contract_id not in (None, '', 'None', 'null'):
                try:
                    order.contract_id = int(contract_id)
                except (TypeError, ValueError):
                    return fail('合同ID格式不正确', 400)
            else:
                order.contract_id = None
            order.contract_no = contract_no or None
            order.project_name = project_name or None
            # BUG-2026-08-02-001 修复：仓库必填且必须有效（与库位管理是否启用无关）
            ok, wh_msg = assert_warehouse_active(order.warehouse, allow_empty=False)
            if not ok:
                return fail(wh_msg, 400)

            if business_type == '产品入库' and items_data:
                from services.product_receipt_materials import resolve_product_receipt_materials
                try:
                    items_data = resolve_product_receipt_materials(items_data)
                except ValueError as exc:
                    db.session.rollback()
                    return fail(str(exc))

            if order_id and not items_data:
                ownership_error = _supplied_receipt_error(order)
                if ownership_error:
                    return fail(ownership_error)
            source_item_updates = []
            source_purchase_order_ids = set()
            # P1-5：销售退货来源聚合（len==1 时回填单头 source_sales_order_id/no）
            source_sales_order_ids = set()
            existing_affected_purchase_order_ids = set()
            existing_material_counts = Counter(item.material_id for item in order.items) if order_id else Counter()
            from app import price_dimension_enabled
            prices_visible = price_dimension_enabled()
            previous_prices = {str(row.id): (row.material_id, row.price, row.source_purchase_order_item_id)
                               for row in order.items} if order_id and not prices_visible else {}
            original_batches = {str(row.id): (row.material_id, row.batch_no)
                                for row in order.items if row.batch_no} if order_id else {}
            original_contracts = {
                str(row.id): (row.material_id, (row.contract_id, row.contract_no or None, row.project_name or None))
                for row in order.items
            } if order_id and business_type == '采购入库' else {}
            if items_data and order.id:
                for old_item in list(order.items):
                    if old_item.source_purchase_order_item:
                        source_item = old_item.source_purchase_order_item
                        reservation_error = _purchase_reservation_error(source_item, old_item.quantity)
                        if reservation_error:
                            return fail(reservation_error)
                        source_item.received_quantity = max(
                            0,
                            round_to_2_decimals((source_item.received_quantity or 0) - (old_item.quantity or 0))
                        )
                        if source_item.purchase_order:
                            existing_affected_purchase_order_ids.add(source_item.purchase_order.id)
                    db.session.delete(old_item)
                db.session.flush()

            # Process items if provided (JSON or form items_json mode)
            if items_data:
                missing_codes = {
                    (it.get('code') or '').strip()
                    for it in items_data
                    if isinstance(it, dict) and (it.get('code') or '').strip() and (it.get('code') or '').strip() not in materials_by_code
                }
                if missing_codes:
                    for m in Material.query.filter(Material.code.in_(missing_codes)).all():
                        materials_by_code[m.code] = m
                for index, item_data in enumerate(items_data, 1):
                    material_code = (item_data.get('code') or '').strip()
                    if not material_code:
                        return fail('请选择物料后再保存', 400)
                    material = materials_by_code.get(material_code)
                    if not material:
                        return fail(f'物料 {material_code} 不存在', 400)
                    if material.status == 'inactive' and not existing_material_counts[material.id]:
                        return fail(f'物料 {material_code} 已停用，不能新增明细', 400)
                    if material.status == 'inactive':
                        existing_material_counts[material.id] -= 1
                    try:
                        quantity = round_to_2_decimals(item_data.get('quantity', 0))
                    except (TypeError, ValueError):
                        return fail(f'物料 {material_code} 的数量格式不正确', 400)
                    if quantity <= 0:
                        return fail(f'物料 {material_code} 的数量必须大于0', 400)
                    raw_price = item_data.get('price', 0)
                    if not prices_visible:
                        previous = previous_prices.pop(str(item_data.get('line_id') or ''), None)
                        if item_data.get('line_id') and not previous:
                            return fail(f'第 {index} 行已变化，请刷新原单后重试', 409)
                        same_line = bool(previous and previous[0] == material.id)
                        raw_price = previous[1] if same_line else material.price or 0
                    if raw_price in (None, ''):
                        parsed_price = 0.0
                    else:
                        try:
                            parsed_price = float(raw_price)
                        except (TypeError, ValueError):
                            return fail(f'物料 {material_code} 的单价格式不正确', 400)
                    if not math.isfinite(parsed_price) or parsed_price < 0:
                        return fail(f'物料 {material_code} 的单价不能小于0', 400)
                    price = round_to_2_decimals(parsed_price)
                    is_customer_supplied = item_data.get('is_customer_supplied') in (True, 1, '1', 'true', 'True', 'yes', 'on')
                    if is_customer_supplied and business_type != '其他入库':
                        return fail(f'物料 {material.code} 只有其他入库单可以标记为客供料', 400)
                    if is_customer_supplied and not order.customer_id:
                        return fail(f'物料 {material.code} 已勾选客供，请先选择客户', 400)
                    source_purchase_order_item_id = None
                    source_item_id = item_data.get('source_purchase_order_item_id')
                    if source_item_id:
                        try:
                            source_item = db.session.get(PurchaseOrderItem, int(source_item_id))
                        except (TypeError, ValueError):
                            source_item = None
                        if not source_item or source_item.material_id != material.id:
                            return fail(f'采购单来源明细无效：{material.code}')
                        source_order = source_item.purchase_order
                        if not source_order or source_order.status not in ('pending', 'partial'):
                            return fail('只能选择未入库或部分入库的采购单明细')
                        if not source_order or not source_order.supplier:
                            return fail('来源采购订单缺少有效供应商，请先核对原单')
                        if order.supplier_id and order.supplier_id != source_order.supplier_id:
                            return fail('采购入库单供应商与来源采购订单不一致，请先核对原单')
                        order.supplier_id = source_order.supplier_id
                        reservation_error = _purchase_reservation_error(source_item)
                        if reservation_error:
                            return fail(reservation_error)
                        valid_qty, qty_msg = validate_purchase_receive_quantity(source_item, quantity, material.code)
                        if not valid_qty:
                            return fail(qty_msg)
                        source_purchase_order_item_id = source_item.id
                        if not prices_visible and (not same_line or previous[2] != source_item.id):
                            price = source_item.price or 0
                        source_item_updates.append((source_item, quantity))
                        source_purchase_order_ids.add(source_order.id)
                    elif business_type == '采购入库' and purchase_in_order_requires_order():
                        return fail(f'采购入库物料 {material.code} 必须关联采购订单明细')
                    amount = round_money_product(quantity, price)
                    # P1-5 销售退货入库：来源销售订单行（可选关联，有则防超退）
                    source_sales_order_item_id = None
                    sales_source_item_id = item_data.get('source_sales_order_item_id')
                    if sales_source_item_id:
                        if business_type != '销售退货入库':
                            return fail(f'物料 {material.code} 仅销售退货入库单可关联销售订单来源')
                        try:
                            source_si = db.session.get(SalesOrderItem, int(sales_source_item_id))
                        except (TypeError, ValueError):
                            source_si = None
                        if not source_si or source_si.material_id != material.id:
                            return fail(f'销售订单来源明细无效：{material.code}')
                        if not source_si.sales_order:
                            return fail(f'销售订单来源明细无效：{material.code}')
                        if not order.customer_id or source_si.sales_order.customer_id != order.customer_id:
                            return fail(f'退货客户与销售订单 {source_si.sales_order.order_no} 所属客户不一致，不能跨客户退货')
                        valid_ret, ret_msg = validate_sales_return_quantity(source_si, quantity, material.code)
                        if not valid_ret:
                            return fail(ret_msg)
                        source_sales_order_item_id = source_si.id
                        source_sales_order_ids.add(source_si.sales_order_id)
                    # BUG-2026-09-18-013：不再按物料合并/去重，逐行无条件落库。
                    # 同一物料按不同合同编号分批入库是常见业务，按 (物料, 来源行)
                    # 判重会把「编号/名称/规格相同但合同号不同」的明细合并成一行，
                    # 破坏合同归属与金额溯源。原按物料判重并合并的逻辑已删除。
                    # P0 批次/有效期捕获：行级批次号与有效期（可选）。
                    line_id = str(item_data.get('line_id') or '')
                    if not line_id and original_batches:
                        # 旧页面未传行 ID，但已回传原批号。只复用当前单同物料的匹配行。
                        old_key = (material.id, item_data.get('batch_no'))
                        line_id = next((key for key, pair in original_batches.items() if pair == old_key), '')
                        if not line_id and not item_data.get('batch_no') and 'line_id' not in item_data:
                            from app import get_system_setting_bool
                            if any(mid == material.id for mid, _ in original_batches.values()) and not get_system_setting_bool('batch_management_enabled'):
                                return fail('原入库明细有批次号，请刷新后再保存', 409)
                    old_material, old_batch = original_batches.pop(line_id, (None, None))
                    batch_no, batch_err = _resolve_item_batch_no(
                        item_data.get('batch_no', old_batch if old_material == material.id else None),
                        old_batch if old_material == material.id else None)
                    if batch_err:
                        return fail(f'物料 {material.code} 的{batch_err}')
                    expiry_date, expiry_err = _parse_item_expiry_date(item_data.get('expiry_date'))
                    if expiry_err:
                        return fail(f'物料 {material.code} 的{expiry_err}')
                    if business_type == '采购入库':
                        try:
                            previous_material, previous_contract = original_contracts.pop(line_id, (None, None))
                            line_contract = resolve_purchase_receipt_contract(
                                item_data.get('contract_no'), item_data.get('project_name'), item_data.get('contract_id'),
                                original_contract=previous_contract if previous_material == material.id else None)
                        except ValueError as exc:
                            return fail(f'第 {index} 行：{exc}')
                    else:
                        raw_line_cid = item_data.get('contract_id')
                        if raw_line_cid not in (None, '', 'None', 'null'):
                            try:
                                line_cid = int(raw_line_cid)
                            except (TypeError, ValueError):
                                return fail(f'第 {index} 行合同ID格式不正确', 400)
                        else:
                            line_cid = None
                        line_contract = (line_cid,
                                         (item_data.get('contract_no') or '').strip() or None,
                                         (item_data.get('project_name') or '').strip() or None)
                    item = InOrderItem(
                        in_order_id=order.id,
                        material_id=material.id,
                        source_purchase_order_item_id=source_purchase_order_item_id,
                        source_sales_order_item_id=source_sales_order_item_id,
                        quantity=quantity,
                        price=price,
                        amount=amount,
                        batch_no=batch_no,
                        box_no=(item_data.get('box_no') or '').strip() or None,
                        expiry_date=expiry_date,
                        remark=(item_data.get('remark') or '').strip() or None,
                        contract_id=line_contract[0], contract_no=line_contract[1], project_name=line_contract[2],
                        is_customer_supplied=is_customer_supplied,
                    )
                    db.session.add(item)
                    # 本事务立刻占用本行的规范数量，后续同来源行校验读取新余额，
                    # 避免逐行都拿保存前的相同remaining而累计超收。
                    if source_purchase_order_item_id:
                        source_item.received_quantity = round_to_2_decimals((source_item.received_quantity or 0) + quantity)

            recalculate_order_total(order)
            if (getattr(order, 'source_work_order_id', None)
                    or getattr(order, 'source_project_requisition_id', None)
                    or (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 ')):
                finish_error = _production_draft_error(order)
                if finish_error:
                    return fail(finish_error)
            if business_type == '其他入库' and items_data and purpose in (
                    '', '其他入库', '客供料入库', '含客供料的其他入库'):
                supplied = [item.is_customer_supplied for item in order.items]
                if not any(supplied):
                    order.purpose = '其他入库'
                else:
                    order.purpose = '客供料入库' if all(supplied) else '含客供料的其他入库'
            if business_type == '销售退货入库':
                from app import sales_return_remaining_check
                db.session.flush()
                db.session.expire(order, ['items'])
                valid, message = sales_return_remaining_check(order)
                if not valid:
                    db.session.rollback()
                    return fail(message)
            if source_purchase_order_ids and len(source_purchase_order_ids) == 1:
                order.source_purchase_order_id = next(iter(source_purchase_order_ids))
            elif not source_purchase_order_ids:
                # AUD-030：编辑移除全部采购来源行时同步清空单头来源指针
                order.source_purchase_order_id = None
            # P1-5 销售退货入库：单头聚合来源销售订单 + 冗余单号（原单变更后历史单据不变）
            if source_sales_order_ids and len(source_sales_order_ids) == 1:
                source_so = db.session.get(SalesOrder, next(iter(source_sales_order_ids)))
                if source_so:
                    order.source_sales_order_id = source_so.id
                    order.source_sales_order_no = source_so.order_no
            elif not source_sales_order_ids:
                order.source_sales_order_id = None
                order.source_sales_order_no = None
            if not order_id and business_type == '采购入库':
                db.session.flush()
                db.session.expire(order, ['items'])
                duplicates = new_document_duplicate_warnings(order, InOrder)
                if duplicates and not duplicate_warnings_confirmed(duplicates, data):
                    db.session.rollback()
                    return jsonify(status='warning', code='DUPLICATE_DOCUMENT',
                                   msg='发现内容相同的单据，请先核对', anomalies=duplicates)

            affected_orders = set()
            for source_item, quantity in source_item_updates:
                if source_item.purchase_order:
                    affected_orders.add(source_item.purchase_order)
            for purchase_order in PurchaseOrder.query.filter(PurchaseOrder.id.in_(existing_affected_purchase_order_ids)).all():
                affected_orders.add(purchase_order)
            for purchase_order in affected_orders:
                update_purchase_order_status(purchase_order)
            try:
                db.session.flush()
                response_payload = {'status': 'success', 'msg': '保存成功', 'id': order.id, 'order_no': order.order_no}
                if (request.get_json(silent=True) or {}).get('save_and_complete') is True:
                    from services.web_document_idempotency import _post_saved_stock
                    return _post_saved_stock(order, response_payload, 'complete_in_order')
                stage_document_response(response_payload, stock_family='in_order', stock_document=order)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return fail('保存失败，请稍后重试')

            log_operation('保存入库单', f'入库单：{order.order_no}', 'in_order', order.id)
            app.logger.info(f'入库单创建成功：{order.order_no}')
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.exception(f'保存入库单失败: {e}')
            return fail('保存失败，请稍后重试')
    # Inbound detail operations
    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/item/add', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def add_in_order_item(id):
        """Add a detail row to a pending inbound order."""
        from app import (_acquire_order_write_lock, _purchase_reservation_error, InOrder, InOrderItem, Material,
                         PurchaseOrderItem, api_error, is_purchase_in_order, log_operation,
                         purchase_in_order_requires_order, recalculate_order_total, resolve_item_contract,
                         round_to_2_decimals, update_purchase_order_status, validate_purchase_receive_quantity)
        order = InOrder.query.get_or_404(id)
        if order.business_type == '销售退货入库':
            return api_error('销售退货请从原出库明细编辑', 409)
        if order.status != 'pending':
            return api_error('只有待处理的入库单可以添加明细')

        material_code = (request.form.get('material_code') or '').strip()
        if not material_code:
            return api_error('请选择物料后再添加')

        box_no = (request.form.get('box_no') or '').strip()
        if len(box_no) > 100:
            return api_error('箱体编号不能超过100个字符')
        remark = (request.form.get('remark') or '').strip()
        if len(remark) > 500:
            return api_error('备注不能超过500个字符')

        material = Material.query.filter_by(code=material_code).first()
        if not material:
            return api_error(f'物料 {material_code} 不存在')

        if material.status == 'inactive':
            return api_error(f'物料 {material_code} 已停用，不能新增明细')

        try:
            check_device_quantity(material, request.form.get('quantity', 0),
                                  serialized=order.business_type == '产品入库' and bool(box_no))
        except ValueError as error:
            return api_error(str(error))
        try:
            quantity = round_to_2_decimals(request.form.get('quantity', 0))
        except (TypeError, ValueError):
            return api_error('数量必须是数字')
        if quantity <= 0:
            return api_error('数量必须大于0')

        from app import price_dimension_enabled
        raw_price = request.form.get('price', 0) if price_dimension_enabled() else material.price or 0
        if raw_price in (None, ''):
            parsed_price = 0.0
        else:
            try:
                parsed_price = float(raw_price)
            except (TypeError, ValueError):
                return api_error('单价必须是数字')
        if not math.isfinite(parsed_price) or parsed_price < 0:
            return api_error('单价不能小于0')
        price = round_to_2_decimals(parsed_price)
        amount = round_money_product(quantity, price)

        # P0 批次/有效期捕获：追加明细行同样接收行级批次号与有效期。
        batch_no, batch_err = _resolve_item_batch_no(request.form.get('batch_no'))
        if batch_err:
            return api_error(batch_err)
        expiry_date, expiry_err = _parse_item_expiry_date(request.form.get('expiry_date'))
        if expiry_err:
            return api_error(expiry_err)

        locked, ok = _acquire_order_write_lock(InOrder, id, 'pending')
        if not ok:
            return api_error('入库单状态已变更，请刷新后重试', 409)
        order = locked

        def fail(message, code=400):
            db.session.rollback()
            return api_error(message, code)

        source_purchase_order_item_id = None
        source_item = None
        source_item_id = request.form.get('source_purchase_order_item_id', type=int)
        if source_item_id:
            source_item = db.session.get(PurchaseOrderItem, source_item_id)
            if not source_item or source_item.material_id != material.id:
                return fail(f'采购单来源明细无效：{material.code}')
            if source_item.purchase_order and source_item.purchase_order.status in ('closed', 'cancelled'):
                return fail('来源采购订单已关闭或取消，不能新增入库明细')
            if not source_item.purchase_order or not source_item.purchase_order.supplier:
                return fail('来源采购订单缺少有效供应商，请先核对原单')
            if order.supplier_id and order.supplier_id != source_item.purchase_order.supplier_id:
                return fail('采购入库单供应商与来源采购订单不一致，请先核对原单')
            order.supplier_id = source_item.purchase_order.supplier_id
            reservation_error = _purchase_reservation_error(source_item)
            if reservation_error:
                return fail(reservation_error)
            valid_qty, qty_msg = validate_purchase_receive_quantity(source_item, quantity, material.code)
            if not valid_qty:
                return fail(qty_msg)
            source_purchase_order_item_id = source_item.id
        elif is_purchase_in_order(order) and purchase_in_order_requires_order():
            return fail('采购入库必须关联采购订单，请从采购订单下推或选单生成入库单')

        # BUG-2026-09-18-013：不再按物料做任何合并/去重。
        # 同一物料在本单内重复录入时**无条件新增一行** —— 因为不同行可能属于
        # 不同合同编号（同一物料按不同合同分批入库是常见业务），合并会把
        # 「物料编号/名称/规格相同但合同编号不同」的明细混成一行，
        # 导致合同归属与金额溯源全部错误。
        # 原实现按 (material_id, source_purchase_order_item_id) 判重后合并，
        # 完全不看合同编号；配置项 in_order_duplicate_material_mode 已一并删除。
        #
        # 合同号来源优先级（resolve_item_contract）：用户本行输入 > 采购来源行 > 表头
        contract_id, contract_no, project_name = resolve_item_contract(
            order,
            source_purchase_order_item=source_item,
            user_contract_no=request.form.get('contract_no'),
            user_project_name=request.form.get('project_name'),
            user_contract_id=request.form.get('contract_id'),
        )

        try:
            if is_purchase_in_order(order) and any(request.form.get(key, '').strip()
                                                   for key in ('contract_no', 'project_name', 'contract_id')):
                try:
                    contract_id, contract_no, project_name = resolve_purchase_receipt_contract(
                        request.form.get('contract_no'), request.form.get('project_name'), request.form.get('contract_id'))
                except ValueError as exc:
                    return fail(str(exc))
            item = InOrderItem(
                in_order_id=id,
                material_id=material.id,
                source_purchase_order_item_id=source_purchase_order_item_id,
                quantity=quantity,
                price=price,
                amount=amount,
                batch_no=batch_no,
                expiry_date=expiry_date,
                box_no=box_no or None,
                remark=remark or None,
                contract_id=contract_id,
                contract_no=contract_no,
                project_name=project_name,
            )
            db.session.add(item)
            if source_item:
                source_item.received_quantity = round_to_2_decimals((source_item.received_quantity or 0) + quantity)
                update_purchase_order_status(source_item.purchase_order)
            if (getattr(order, 'source_work_order_id', None)
                    or getattr(order, 'source_project_requisition_id', None)
                    or (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 ')):
                finish_error = _production_draft_error(order)
                if finish_error:
                    return fail(finish_error)
            recalculate_order_total(order)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '明细添加失败，请稍后重试'}), 500

            log_operation('编辑入库单', f'入库单新增物料：{material_code}', 'in_order', id)
            return jsonify({'status': 'success', 'msg': '明细添加成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('明细添加失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/batch_add_items', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_add_in_order_items(id):
        """Batch add inbound detail rows. Format per line: code,quantity,price."""
        import zipfile
        from openpyxl.utils.exceptions import InvalidFileException
        from app import (_acquire_order_write_lock, InOrder, InOrderItem, Material, api_error, is_purchase_in_order,
                         log_operation, parse_float_value, purchase_in_order_requires_order,
                         recalculate_order_total, round_to_2_decimals, resolve_item_contract)
        order = InOrder.query.get_or_404(id)
        if order.business_type == '销售退货入库':
            return api_error('销售退货请从原出库明细编辑', 409)
        if order.status != 'pending':
            return api_error('只有草稿状态的入库单可以添加明细')
        if is_purchase_in_order(order) and purchase_in_order_requires_order():
            return api_error('采购入库必须关联采购订单，不能批量添加无来源明细')

        data = request.get_json(silent=True) or {}
        content = (data.get('content') or request.form.get('content') or '').strip()
        file = request.files.get('file')
        if not content and not file:
            return api_error('请输入物料信息')

        added = 0
        errors = []
        try:
            if file:
                from app import _read_import_sheet, _get_excel_cell, import_max_rows
                fields = ('code', 'quantity', 'price', 'batch', 'expiry', 'remark', 'box_no')
                try:
                    sheet, columns, _ = _read_import_sheet(file, {
                        'code':['物料编码', '材料编码'], 'quantity':['数量'],
                        'price':['单价', '价格'], 'batch':['批次号', '批次'],
                        'expiry':['有效期', '到期日期'], 'remark':['备注'], 'box_no':['箱体编号'],
                    })
                except (zipfile.BadZipFile, InvalidFileException):
                    return api_error('文件格式无效或为旧版 .xls，请另存为标准 .xlsx 文件后重新导入')
                if not {'code', 'quantity'}.issubset(columns):
                    return api_error('明细文件必须包含物料编码和数量列')
                if sheet.max_row - 1 > import_max_rows():
                    return api_error('明细文件超过系统导入行数上限，请拆分文件')
                import_lines = [
                    [_get_excel_cell(row, columns, field) for field in fields]
                    for row in sheet.iter_rows(min_row=2, values_only=True) if any(value is not None for value in row)
                ]
            else:
                import_lines = [[part.strip() for part in line.replace('\t', ',').split(',')]
                                for line in content.splitlines() if line.strip()]
            locked, ok = _acquire_order_write_lock(InOrder, id, 'pending')
            if not ok:
                return api_error('入库单状态已变更，请刷新后重试', 409)
            order = locked
            requested_codes = {str(parts[0]).strip() for parts in import_lines if parts and str(parts[0] or '').strip()}
            materials_by_code = (
                {m.code: m for m in Material.query.filter(Material.code.in_(requested_codes)).all()}
                if requested_codes else {}
            )
            for line_no, parts in enumerate(import_lines, start=1):
                material_code = str(parts[0] or '').strip() if parts else ''
                quantity = round_to_2_decimals(parse_float_value(parts[1] if len(parts) > 1 else None, 0))
                if not material_code or quantity <= 0:
                    errors.append(f'第 {line_no} 行格式不正确')
                    continue

                material = materials_by_code.get(material_code)
                if not material:
                    errors.append(f'第 {line_no} 行物料不存在：{material_code}')
                    continue
                if material.status == 'inactive':
                    errors.append(f'第 {line_no} 行物料 {material_code} 已停用')
                    continue

                try:
                    check_device_quantity(material, parts[1], serialized=len(parts) > 6 and bool(parts[6]))
                except ValueError as error:
                    errors.append(f'第 {line_no} 行 {material.code} {material.name} 数量 {parts[1]}：{error}')
                    continue
                default_price = max(0.0, float(material.price or 0))
                raw_price_cell = parts[2] if len(parts) > 2 else None
                if raw_price_cell in (None, ''):
                    price = round_to_2_decimals(default_price)
                else:
                    try:
                        parsed_price = float(raw_price_cell)
                    except (TypeError, ValueError):
                        errors.append(f'第 {line_no} 行单价格式不正确')
                        continue
                    if not math.isfinite(parsed_price) or parsed_price < 0:
                        errors.append(f'第 {line_no} 行单价不能小于0')
                        continue
                    price = round_to_2_decimals(parsed_price)
                # BUG-2026-09-18-013：此入口无来源采购行，合同号用单据表头兜底。
                # 走统一收口函数而非直接读 order.contract_*，避免日后收口规则变化
                # （如新增"按物料族映射合同"）时此处被漏改。
                # 合同号不进 CSV 第 4 列（合同号本身可能含逗号，CSV 会歧义）；
                # 需要逐行合同时用行内新增或添加弹窗。
                # P0 批次/有效期捕获：CSV 第 4/5 列支持批次号与有效期
                # （批次号是简短标识不含逗号，无歧义；格式非法整行报错跳过）。
                batch_no, batch_err = _resolve_item_batch_no(parts[3] if len(parts) > 3 else None)
                if batch_err:
                    errors.append(f'第 {line_no} 行{batch_err}')
                    continue
                expiry_date, expiry_err = _parse_item_expiry_date(parts[4] if len(parts) > 4 else None)
                if expiry_err:
                    errors.append(f'第 {line_no} 行{expiry_err}')
                    continue
                remark_text = str(parts[5] or '').strip() if len(parts) > 5 else ''
                if len(remark_text) > 500:
                    errors.append(f'第 {line_no} 行备注不能超过500个字符')
                    continue
                box_no = str(parts[6] or '').strip() if len(parts) > 6 else ''
                if len(box_no) > 100:
                    errors.append(f'第 {line_no} 行箱体编号不能超过100个字符')
                    continue
                _c_id, _c_no, _p_name = resolve_item_contract(order)
                db.session.add(InOrderItem(
                    in_order_id=id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                    batch_no=batch_no,
                    expiry_date=expiry_date,
                    contract_id=_c_id,
                    contract_no=_c_no,
                    project_name=_p_name,
                    box_no=box_no or None,
                    remark=remark_text or '',
                ))
                added += 1

            if added == 0:
                db.session.rollback()
                return api_error(errors[0] if errors else '未添加任何明细')
            if (getattr(order, 'source_work_order_id', None)
                    or getattr(order, 'source_project_requisition_id', None)
                    or (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 ')):
                finish_error = _production_draft_error(order)
                if finish_error:
                    db.session.rollback()
                    return api_error(finish_error)
            recalculate_order_total(order)
            db.session.commit()
            log_operation('编辑入库单', f'批量添加入库单明细：{order.order_no}', 'in_order', id)
            msg = f'成功添加 {added} 条'
            if errors:
                msg += '，部分行失败：' + '；'.join(errors[:3])
            return jsonify({'status': 'success', 'msg': msg, 'count': added, 'warnings': errors})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量添加入库明细失败: {e}')
            return api_error('添加失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/delete_item/<int:item_id>', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_in_order_item(id, item_id):
        """Delete a detail row from a pending inbound order."""
        from app import (_acquire_order_write_lock, _purchase_reservation_error, InOrder, InOrderItem, api_error,
                         log_operation, recalculate_order_total, round_to_2_decimals, update_purchase_order_status)
        order = InOrder.query.get_or_404(id)
        if order.business_type == '销售退货入库':
            return api_error('销售退货请从原出库明细编辑', 409)
        if order.status != 'pending':
            return api_error('只有待处理的入库单可以删除明细')

        if '_acquire_order_write_lock' in locals() or '_acquire_order_write_lock' in globals():
            locked, ok = _acquire_order_write_lock(InOrder, id, 'pending')
            if not ok:
                return api_error('入库单状态已变更，请刷新后重试', 409)
            order = locked

        item = db.session.get(InOrderItem, item_id) if hasattr(db.session, 'get') else InOrderItem.query.get_or_404(item_id)
        if item is None:
            db.session.rollback()
            abort(404)
        if item.in_order_id != id:
            db.session.rollback()
            return api_error('明细不属于当前入库单')

        material_name = item.material.name if item.material else ''

        # BUG-2026-08-30-007：删除明细必须回退来源采购单行的 received_quantity，
        # 否则未入库余量被永久吞掉、后续足额收货被误拒（与 add/update 明细对称）。
        source_item = item.source_purchase_order_item
        if source_item:
            reservation_error = _purchase_reservation_error(source_item, item.quantity)
            if reservation_error:
                db.session.rollback()
                return api_error(reservation_error)
            source_item.received_quantity = max(
                0,
                round_to_2_decimals((source_item.received_quantity or 0) - (item.quantity or 0))
            )
            if source_item.purchase_order:
                update_purchase_order_status(source_item.purchase_order)

        db.session.delete(item)
        try:
            if (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 '):
                error = _production_draft_error(order)
                if error:
                    db.session.rollback()
                    return api_error(error)
            recalculate_order_total(order)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'数据库操作失败: {e}')
            return jsonify({'status': 'error', 'msg': '删除失败，请稍后重试'}), 500

        log_operation('编辑入库单', f'删除入库单明细：{material_name}', 'in_order', id)
        return jsonify({'status': 'success', 'msg': '删除成功'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/item/<int:item_id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def in_order_item_delete_alias(id, item_id):
        """Alias endpoint for deleting an inbound order item（委托主接口，保持同一修复）。"""
        return delete_in_order_item(id, item_id)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/item/update', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def update_in_order_item():
        """Update an inbound order item."""
        from app import (_acquire_order_write_lock, _purchase_reservation_error, InOrder, InOrderItem,
                         STOCK_COMPARE_EPSILON, api_error, is_purchase_in_order, log_operation,
                         purchase_in_order_requires_order, recalculate_order_total, round_to_2_decimals,
                         should_block_purchase_over_receive, update_purchase_order_status)
        from services.warehouse_stock_service import _recorded_quantity_matches
        item_id = request.form.get('id', type=int)
        if not item_id:
            return api_error('缺少明细ID')
        item = InOrderItem.query.get_or_404(item_id)
        if item.in_order.business_type == '销售退货入库':
            return api_error('销售退货请从原出库明细编辑', 409)
        if item.in_order.status != 'pending':
            return api_error('只有待处理的入库单可以修改明细')
        if 'box_no' in request.form and len((request.form.get('box_no') or '').strip()) > 100:
            return api_error('箱体编号不能超过100个字符')
        if 'remark' in request.form and len((request.form.get('remark') or '').strip()) > 500:
            return api_error('备注不能超过500个字符')

        locked, ok = _acquire_order_write_lock(InOrder, item.in_order_id, 'pending')
        if not ok:
            return api_error('入库单状态已变更，请刷新后重试', 409)
        item = db.session.get(InOrderItem, item_id) if hasattr(db.session, 'get') else InOrderItem.query.get_or_404(item_id)
        if item is None:
            db.session.rollback()
            abort(404)

        def fail(message, code=400):
            db.session.rollback()
            return api_error(message, code)

        old_quantity = item.quantity or 0
        old_price = item.price or 0
        try:
            try:
                check_device_quantity(item.material, request.form.get('quantity', old_quantity), serialized=bool(item.box_no))
            except ValueError as error:
                return fail(str(error))
            requested_quantity = float(request.form.get('quantity', old_quantity))
            from app import price_dimension_enabled
            requested_price = float(request.form.get('price', old_price)) if price_dimension_enabled() else old_price
            if not math.isfinite(requested_quantity) or not math.isfinite(requested_price):
                return fail('数量和单价必须是有限数字')
            if requested_price < 0:
                return fail('单价不能小于 0')
            quantity_changed = not _recorded_quantity_matches(requested_quantity, old_quantity)
            new_quantity = round_to_2_decimals(requested_quantity) if quantity_changed else old_quantity
            quantity_changed = not _recorded_quantity_matches(new_quantity, old_quantity)
            if not quantity_changed:
                new_quantity = old_quantity
            # P0-BUGFIX: 数量必须为有限正数，规范后为0仍然拒绝。
            if not math.isfinite(new_quantity) or new_quantity <= 0:
                return fail('数量必须大于 0')
            price_changed = not _recorded_quantity_matches(requested_price, old_price)
            new_price = round_to_2_decimals(requested_price) if price_changed else old_price
            price_changed = not _recorded_quantity_matches(new_price, old_price)
            if not price_changed:
                new_price = old_price
            new_amount = round_money_product(new_quantity, new_price) if quantity_changed or price_changed else item.amount
        except (TypeError, ValueError, ArithmeticError):
            return fail('数量或单价必须是有效数字且能计算金额')
        if is_purchase_in_order(locked) and purchase_in_order_requires_order() and not item.source_purchase_order_item:
            return fail('采购入库必须关联采购订单，请从采购订单下推或选单生成入库单')
        source_item = item.source_purchase_order_item
        if source_item and quantity_changed:
            from app import PurchaseOrder
            source_po = (
                db.session.get(PurchaseOrder, source_item.purchase_order_id, populate_existing=True)
                if source_item.purchase_order_id else None
            )
            if source_po and (source_po.status or '').strip() == 'closed':
                return fail(f'关联采购订单 {source_po.order_no or f"PO#{source_po.id}"} 已关闭，请先重新打开采购单后再修改入库数量')
            reservation_error = _purchase_reservation_error(source_item, old_quantity)
            if reservation_error:
                return fail(reservation_error)
        if source_item and quantity_changed and should_block_purchase_over_receive():
            available_qty = round_to_2_decimals((source_item.quantity or 0) - ((source_item.received_quantity or 0) - old_quantity))
            if new_quantity - available_qty > STOCK_COMPARE_EPSILON:
                material_code = item.material.code if item.material else item.material_id
                return fail(f'物料 {material_code} 入库数量不能大于采购单未入库数量')
        if source_item and quantity_changed:
            source_item.received_quantity = round_to_2_decimals((source_item.received_quantity or 0) - old_quantity + new_quantity)
            update_purchase_order_status(source_item.purchase_order)
        item.quantity = new_quantity
        if quantity_changed and (getattr(locked, 'source_work_order_id', None)
                or getattr(locked, 'source_project_requisition_id', None)
                or (getattr(locked, 'purpose', '') or '').startswith('委外余料退回：原委外单 ')):
            finish_error = _production_draft_error(locked)
            if finish_error:
                return fail(finish_error)
        item.price = new_price
        if quantity_changed or price_changed:
            item.amount = new_amount
            recalculate_order_total(locked)
        if 'box_no' in request.form:
            item.box_no = (request.form.get('box_no') or '').strip() or None
        if 'remark' in request.form:
            item.remark = (request.form.get('remark') or '').strip() or None
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"数据库操作失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500
        log_operation('编辑入库单', f'修改入库单明细：{locked.order_no}', 'in_order', item.in_order_id)
        return jsonify({'status': 'success', 'msg': '保存成功'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/copy_to_out', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def copy_in_order_to_out(id):
        """Copy an inbound order into a draft outbound order."""
        from datetime import date
        from app import (InOrder, OutOrder, OutOrderItem, api_error, generate_order_no,
                         log_operation, recalculate_order_total)
        in_order = InOrder.query.get_or_404(id)
        if in_order.business_type == '产品入库':
            return convert_in_order_to_out_order(id)
        @web_document_command_idempotent
        def _copy_in_order_to_out_command():
            in_order = InOrder.query.get_or_404(id)
            if in_order.business_type == '产品入库':
                return api_error('来源单据已变化，请刷新后重试', 409)
            if not in_order.items:
                return api_error('入库单没有明细，无法转为领料出库单')
            for item in in_order.items:
                if bool(getattr(item, 'is_customer_supplied', False)):
                    return api_error('客供料明细不能转为领料出库单，请按客供出库流程处理')
                if getattr(item.material, 'status', None) == 'inactive':
                    return api_error(f'物料 {item.material.code} 已停用，不能转为领料出库单')
            order_no = generate_order_no('OU')
            out_order = OutOrder(
                order_no=order_no,
                date=date.today(),
                customer='',
                purpose=in_order.purpose or '',
                contract_id=in_order.contract_id,
                contract_no=in_order.contract_no,
                project_name=in_order.project_name,
                business_type='领料单',
                warehouse=in_order.warehouse or '',
                status='pending'
            )
            db.session.add(out_order)
            db.session.flush()
            for item in in_order.items:
                out_item = OutOrderItem(
                    out_order_id=out_order.id,
                    material_id=item.material_id,
                    quantity=item.quantity,
                    price=item.price,
                    amount=item.amount,
                    contract_id=item.contract_id,
                    contract_no=item.contract_no,
                    project_name=item.project_name,
                    remark=item.remark
                )
                db.session.add(out_item)
            recalculate_order_total(out_order)
            try:
                response_payload = {'status': 'success', 'msg': '操作完成', 'out_order_id': out_order.id}
                stage_document_response(response_payload)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f"数据库操作失败: {e}")
                return jsonify({"status": "error", "msg": "操作失败"}), 500
            log_operation('入库单转领料单', f'{in_order.order_no} -> {out_order.order_no}', 'out_order', out_order.id)
            return jsonify(response_payload)
        return _copy_in_order_to_out_command()

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/copy', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_command_idempotent
    def copy_in_order(id):
        """Copy an inbound order into a new draft inbound order."""
        from app import get_system_setting_bool
        from datetime import date
        from flask_login import current_user
        from sqlalchemy.orm import joinedload
        from app import (_locked_purchase_push_items, _purchase_reservation_error,
                         InOrder, InOrderItem, Material, PurchaseOrderItem, api_error,
                         assert_warehouse_active, generate_order_no, log_operation,
                         recalculate_order_total, round_to_2_decimals,
                         update_purchase_order_status, validate_purchase_receive_quantity)
        source = InOrder.query.options(
            joinedload(InOrder.items).joinedload(InOrderItem.material),
            joinedload(InOrder.items).joinedload(InOrderItem.source_purchase_order_item).joinedload(PurchaseOrderItem.purchase_order),
        ).get_or_404(id)
        if not source.items:
            return api_error('原入库单没有明细，不能复制')
        if source.source_work_order_id or (source.purpose or '').startswith('委外余料退回：原委外单 '):
            return api_error('工单入库或委外退料不能复制，请从原单重新下推', 409)
        # AUD-018：停用物料禁止复制生成新入库草稿
        for _src_item in source.items:
            if _src_item.material and (getattr(_src_item.material, 'status', 'active') or 'active') != 'active':
                return api_error(f'物料 {_src_item.material.code} 已停用，不能复制入库单')

        business_type = source.business_type or '采购入库'
        if business_type == '销售退货入库':
            return api_error('请从原销售订单发起销售退货，不能直接复制销售退货单', 409)
        if (source.source_sales_order_id
                or source.source_sales_order_no
                or any(row.source_sales_order_item_id for row in source.items)
                or (business_type == '销售退货入库' and '来源销售订单' in (source.purpose or ''))):
            return api_error('请从原销售订单发起销售退货，不能直接复制已关联的销售退货单', 409)
        wh_ok, wh_msg = assert_warehouse_active(source.warehouse or '', allow_empty=False)
        if not wh_ok:
            return api_error(wh_msg or '原入库单仓库无效或已停用，不能复制')
        source_item_updates = []
        copied_quantity_by_source = {}
        affected_purchase_orders = set()
        try:
            source_po_item_ids = sorted({
                item.source_purchase_order_item_id
                for item in source.items
                if item.source_purchase_order_item_id and round_to_2_decimals(item.quantity or 0) > 0
            })
            locked_po_items_by_id = {}
            if source_po_item_ids:
                locked_rows = _locked_purchase_push_items(PurchaseOrderItem.id.in_(source_po_item_ids))
                locked_po_items_by_id = {row.id: row for row in locked_rows}
            for item in source.items:
                quantity = round_to_2_decimals(item.quantity or 0)
                if quantity <= 0:
                    continue
                if item.material and getattr(item.material, 'status', None) == 'inactive':
                    db.session.rollback()
                    return api_error(f'物料 {item.material.code} 已停用，不能复制生成新入库单')
                if item.source_purchase_order_item_id:
                    source_item = locked_po_items_by_id.get(item.source_purchase_order_item_id)
                    source_order = source_item.purchase_order if source_item else None
                    if not source_item or not source_order or source_order.status not in ('pending', 'partial'):
                        db.session.rollback()
                        return api_error('原入库单的采购来源已完成或关闭，请从采购订单重新下推生成入库单')
                    if not source_order.supplier or source.supplier_id != source_order.supplier_id:
                        db.session.rollback()
                        return api_error('原入库单的采购来源缺少有效供应商或供应商不一致，请先核对原单')
                    reservation_error = _purchase_reservation_error(source_item)
                    if reservation_error:
                        db.session.rollback()
                        return api_error(reservation_error)
                    cumulative_quantity = round_to_2_decimals(copied_quantity_by_source.get(source_item.id, 0) + quantity)
                    valid_qty, qty_msg = validate_purchase_receive_quantity(
                        source_item,
                        cumulative_quantity,
                        item.material.code if item.material else item.material_id,
                    )
                    if not valid_qty:
                        db.session.rollback()
                        return api_error(f'{qty_msg}。请从采购订单按剩余未入库数量重新下推。')
                    copied_quantity_by_source[source_item.id] = cumulative_quantity
                    source_item_updates.append((source_item, quantity))
                    affected_purchase_orders.add(source_order)
            prefix = {'采购入库': 'IN', '产品入库': 'PI', '其他入库': 'OI', '销售退货入库': 'SR'}.get(business_type, 'IN')
            new_order = InOrder(
                order_no=generate_order_no(prefix),
                date=date.today(),
                supplier_id=source.supplier_id,
                customer_id=getattr(source, 'customer_id', None),
                business_type=business_type,
                purpose=source.purpose or business_type,
                warehouse=source.warehouse or '',
                location=getattr(source, 'location', '') or '',
                source_purchase_order_id=source.source_purchase_order_id if source_item_updates else None,
                contract_id=source.contract_id,
                contract_no=source.contract_no,
                project_name=source.project_name,
                remark=f'由入库单 {source.order_no} 复制生成' + (f'；原备注：{source.remark}' if source.remark else ''),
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
                price = round_to_2_decimals(item.price or 0)
                db.session.add(InOrderItem(
                    in_order_id=new_order.id,
                    material_id=item.material_id,
                    source_purchase_order_item_id=item.source_purchase_order_item_id if source_item_updates else None,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                    box_no=item.box_no,
                    batch_no=item.batch_no if get_system_setting_bool('batch_management_enabled') else None,
                    expiry_date=getattr(item, 'expiry_date', None),
                    remark=item.remark,
                    contract_id=item.contract_id,
                    contract_no=item.contract_no,
                    project_name=item.project_name,
                    is_customer_supplied=bool(getattr(item, 'is_customer_supplied', False)),
                ))
                copied_count += 1

            if copied_count <= 0:
                db.session.rollback()
                return api_error('原入库单没有有效数量，不能复制')

            for source_item, quantity in source_item_updates:
                source_item.received_quantity = round_to_2_decimals((source_item.received_quantity or 0) + quantity)
            for purchase_order in affected_purchase_orders:
                update_purchase_order_status(purchase_order)
            recalculate_order_total(new_order)
            response_payload = {
                'status': 'success',
                'msg': '复制成功，已生成新的入库草稿',
                'id': new_order.id,
                'order_no': new_order.order_no,
                'redirect_url': url_for('in_order_detail', id=new_order.id),
            }
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('复制入库单', f'{source.order_no} -> {new_order.order_no}', 'in_order', new_order.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'复制入库单失败: {e}')
            return api_error('复制失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/check_anomalies', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def check_in_order_anomalies(id):
        """检查入库单异常，返回异常列表供前端确认。"""
        from app import (InOrder, _ai_call_llm_chat, _ai_llm_configured,
                         _check_in_order_anomalies, api_error)
        order = InOrder.query.get_or_404(id)
        if order.status != 'pending':
            return api_error('该入库单已提交，不能检查异常')

        anomalies = _check_in_order_anomalies(order)

        # 如果有异常且启用了AI，添加AI原因分析
        if anomalies and _ai_llm_configured():
            for anomaly in anomalies:
                # 生成AI分析提示（FEAT-2026-10-03-001：异常检测仅保留重复单据，
                # anomaly 只有 type/material/msg 等通用键；原 current/average/
                # deviation 三键仅偏离类异常才有，重复单据直接索引会 KeyError）
                prompt = f"作为仓库管理专家，请分析以下异常情况并给出简短建议（50字内）：\n"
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
    @app.route('/in_order/<int:id>/complete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def complete_in_order(id, *, saved_payload=None):
        """Complete an inbound order and add stock."""
        from sqlalchemy.orm import selectinload
        from app import (DocumentPushLine, InOrder, InOrderItem, OutOrder, OutOrderItem,
                         PurchaseOrder, PurchaseOrderItem,
                         _acquire_order_write_lock, _check_in_order_anomalies, _source_has_active_push,
                         _wechat_share_order, api_error,
                         assert_warehouse_active,
                         generate_order_no, get_default_warehouse, is_future_date,
                         location_management_enabled, log_operation,
                         recalculate_order_total,
                         round_to_2_decimals, sales_return_remaining_check,
                         update_purchase_order_status, validate_purchase_in_order_source)
        # P2-3 收敛：库存三账（总账+流水+库位账）写入唯一入口，替代裸调
        # add_stock / deduct_stock_atomic + update_location_inventory 双写。
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta
        from flask_login import current_user
        # 预加载 items + material，消除 _check_in_order_anomalies 中的 N+1 查询
        order = InOrder.query.options(
            selectinload(InOrder.items).selectinload(InOrderItem.material)
        ).get_or_404(id)
        if order.status != 'pending':
            return jsonify(status='error', code='DOCUMENT_STATE_CHANGED', msg='该入库单已提交，不能重复操作'), 400

        if is_future_date(order.date):
            return jsonify({'status': 'error', 'msg': '入库日期不能晚于今天，请先修改单据日期'}), 400
        if not order.items:
            return api_error('请至少添加一条入库明细')
        # 锁内统一复核停用物料及销售退货来源，普通入库仍提前拦截。
        if order.business_type != '销售退货入库':
            for _in_item in order.items:
                if _in_item.material and (getattr(_in_item.material, 'status', 'active') or 'active') != 'active':
                    return api_error(f'物料 {_in_item.material.code} 已停用，禁止完成入库')
        # BUG-2026-08-02-009 修复：仓库是入库单必填字段，与库位管理是否启用无关。
        # 锁前只做 fast-path 读校验（不修改 order 对象），实际赋值放到加锁后完成。
        # 因为 _acquire_order_write_lock 在 SQLite 分支会 db.session.rollback()，
        # 锁前的 order.warehouse 修改会被丢弃，导致存量无仓库 pending 单据完成时
        # 以 warehouse=NULL 落库 + 库位库存不同步。
        if not order.warehouse and not get_default_warehouse():
            return api_error('入库单必须填写仓库')
        valid_source, source_msg = validate_purchase_in_order_source(order)
        if not valid_source:
            return api_error(source_msg)
        from services.in_order_completion import check_purchase_order_not_closed_for_inbound
        po_open_ok, po_open_msg = check_purchase_order_not_closed_for_inbound(order, lock_purchase_orders=False)
        if not po_open_ok:
            return api_error(po_open_msg)

        force_submit = request.args.get('force', '').lower() in ('true', '1', 'yes')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发重复入库。
            # 预加载 items.material + items.source_purchase_order_item.purchase_order，
            # 消除循环内逐条 lazy-load 导致的 N+1 查询（每条明细省 3 次查询）。
            locked, ok = _acquire_order_write_lock(InOrder, id, 'pending', [
                selectinload(InOrder.items).selectinload(InOrderItem.material),
                selectinload(InOrder.items).selectinload(InOrderItem.source_purchase_order_item).selectinload(PurchaseOrderItem.purchase_order),
            ])
            if not ok:
                return jsonify(status='error', code='DOCUMENT_STATE_CHANGED', msg='该入库单已提交，不能重复操作'), 400
            order = locked
            if not force_submit:
                anomalies = _check_in_order_anomalies(order)
                payload = request.get_json(silent=True)
                force_submit = duplicate_warnings_confirmed(anomalies, payload if isinstance(payload, dict) else {})
                if anomalies and not force_submit:
                    db.session.rollback()
                    return jsonify(status='warning', msg='检测到异常，请确认是否继续提交',
                                   anomalies=anomalies, order_status='pending')
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import check_work_order_allows_execution_change
                wo_ok, wo_msg = check_work_order_allows_execution_change(order.source_work_order_id, action_label='完成入库')
                if not wo_ok:
                    db.session.rollback()
                    return api_error(wo_msg, 400)
            audit_checkpoint = stock_document_audit_checkpoint(order)
            if not order.items:
                db.session.rollback()
                return api_error('请至少添加一条入库明细')
            from services.device_quantities import equipment_document_error
            from services.in_order_completion import check_inbound_materials
            ownership_error = check_inbound_materials(order) or _supplied_receipt_error(order) or equipment_document_error(order)
            if ownership_error:
                db.session.rollback()
                return api_error(ownership_error)
            # 加锁后再做仓库赋值与必填校验，避免锁前修改被 rollback 丢弃。
            # 未填写时若开启“录单优先取默认仓库”，自动带入默认仓库。
            if not order.warehouse:
                default_wh = get_default_warehouse()
                if default_wh:
                    order.warehouse = default_wh.name
            if not order.warehouse:
                db.session.rollback()
                return api_error('入库单必须填写仓库')
            # PUR-AUDIT-003：草稿保存后仓库可能被停用，完成前必须复核 active 状态
            wh_ok, wh_msg = assert_warehouse_active(order.warehouse, allow_empty=False)
            if not wh_ok:
                db.session.rollback()
                return api_error(wh_msg)
            # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
            if location_management_enabled() and not (order.location or '').strip():
                db.session.rollback()
                return api_error('库位管理已启用，请选择库位')
            # P1-5 销售退货入库：防超退真闸（加锁后校验，关闭"两单并发完成同一
            # 原行都通过锁前校验"的竞态窗口。pending 单不在已退量聚合内，不自斥）
            if order.business_type == '销售退货入库':
                ret_ok, ret_msg = sales_return_remaining_check(order, require_shipment=True)
                if not ret_ok:
                    db.session.rollback()
                    return api_error(ret_msg)
            if (getattr(order, 'source_work_order_id', None) or getattr(order, 'source_project_requisition_id', None)
                    or (getattr(order, 'purpose', '') or '').startswith('生产退料：原领料单 ')):
                from services.work_order_sync import check_work_order_return_remaining
                wo_ret_ok, wo_ret_msg = check_work_order_return_remaining(order)
                if not wo_ret_ok:
                    db.session.rollback()
                    return api_error(wo_ret_msg)
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import check_work_order_finished_receipt

                finish_error = check_work_order_finished_receipt(order)
                if finish_error:
                    db.session.rollback()
                    return api_error(finish_error)
            from services.in_order_completion import (
                check_purchase_order_not_closed_for_inbound,
                check_purchase_over_receive_for_order,
            )
            po_open_ok, po_open_msg = check_purchase_order_not_closed_for_inbound(order, lock_purchase_orders=True)
            if not po_open_ok:
                db.session.rollback()
                return api_error(po_open_msg)
            po_ok, po_msg = check_purchase_over_receive_for_order(order)
            if not po_ok:
                db.session.rollback()
                return api_error(po_msg)
            # BUG-2026-08-04-015 修复：移除 is_recompleted 递增。
            # 反提交（revert_in_order）不再释放 received_quantity 预留，
            # 因此重新完成时无需再次递增，避免 反提交→编辑→重新完成 双计数。
            # 采购单 received_quantity 由 /in_order/add 保存、update_completed、
            # delete_in_order 处维护，完成仅代表库存入账，不改变接收数量。
            affected_purchase_order_ids = set()
            # P2-3 收敛：库位开关判定下沉到 apply_stock_delta 内部（请求级缓存，
            # 与 BUG-2026-08-23-002 提升开关到循环外的优化等效）。
            for item in order.items:
                if item.material:
                    ok, err = apply_stock_delta(
                        item.material, item.quantity or 0,
                        transaction_type='in',
                        reference_type='in_order',
                        reference_id=order.id,
                        warehouse=order.warehouse,
                        location=order.location,
                    )
                    if not ok:
                        db.session.rollback()
                        return api_error(err or '库存增加失败')
                if item.source_purchase_order_item:
                    if item.source_purchase_order_item.purchase_order:
                        affected_purchase_order_ids.add(item.source_purchase_order_item.purchase_order.id)

            order.status = 'completed'
            order.total_amount = round_to_2_decimals(sum((item.amount or 0) for item in order.items))
            from services.in_order_completion import (
                execute_auto_push_requisition,
                sync_in_order_purchase_order_statuses,
            )
            sync_in_order_purchase_order_statuses(order)
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import sync_work_order_execution_from_db
                sync_work_order_execution_from_db(order.source_work_order_id)
            auto_requisition, req_err = execute_auto_push_requisition(
                order, actor=current_user, reason='采购入库自动完成领料',
            )
            if req_err:
                db.session.rollback()
                return api_error(req_err)
            try:
                audit_reason = '完成入库单'
                if force_submit:
                    ignored_dups = [a.get('existing_order') for a in _check_in_order_anomalies(order) if a.get('existing_order')]
                    if ignored_dups:
                        audit_reason = f'完成入库单（人工确认忽略疑似重复提醒：{"、".join(ignored_dups[:3])}）'
                stage_stock_document_snapshot(
                    order, deleting=False, operation='complete_in_order',
                    checkpoint=audit_checkpoint, reason=audit_reason,
                )
                order_no = order.order_no
                log_operation('入库', f'入库单：{order_no}', 'in_order', id, commit=False)
                if auto_requisition:
                    log_operation('自动完成领料单', f'采购入库单：{order_no} 自动下推领料单：{auto_requisition.order_no}',
                                  'out_order', auto_requisition.id, commit=False)
                result = {
                    'status': 'success',
                    'msg': '提交成功' if not auto_requisition else f'提交成功，已自动下推并完成领料单 {auto_requisition.order_no}',
                    'auto_requisition_id': auto_requisition.id if auto_requisition else None,
                    'auto_requisition_no': auto_requisition.order_no if auto_requisition else None,
                }
                if saved_payload is not None:
                    # Server-owned payload. The receipt and stock share this one commit.
                    if auto_requisition:
                        result['msg'] = f'已保存并办理，已自动下推并完成领料单 {auto_requisition.order_no}'
                    merge_staged_document_response(result, payload=saved_payload)
                    result = saved_payload
                response = jsonify(result)
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败'}), 500

            _notify_completed_in_order(id, order_no)
            return response
        except Exception as e:
            db.session.rollback()
            app.logger.exception(f'入库单完成异常: order_id={id}, order_no={order.order_no}')
            return api_error('提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/update_completed', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def update_completed_in_order(id):
        """Update a completed inbound order and adjust stock differences."""
        from sqlalchemy.orm import selectinload
        from app import (DocumentPushLine, InOrder, InOrderItem, Material, OutOrderItem, PurchaseOrder, PurchaseOrderItem,
                         STOCK_COMPARE_EPSILON, Warehouse, _acquire_order_write_lock,
                         _active_in_order_push_lines, _material_stock_unattributed,
                         _purchase_returned_quantity_by_source_item,
                         allow_negative_stock, api_error,
                         get_default_warehouse, get_warehouse_stock_quantities,
                         is_stock_sufficient,
                         log_operation,
                         recalculate_order_total, resolve_item_contract,
                         normalize_stock_quantity, round_to_2_decimals,
                         update_purchase_order_status)
        # P2-3 收敛：库存三账写入唯一入口（新增/减量/删除明细三路统一）。
        from services.warehouse_stock_service import apply_stock_delta, _recorded_quantity_matches
        order = InOrder.query.get_or_404(id)
        if order.status != 'completed':
            return api_error('只有已完成的入库单可以修改已入库明细')

        # BUG-2026-09-22-015：本函数在 try 块内是「边写边校验」——库存已通过
        # apply_stock_delta 落账、item.quantity/price/amount 已改之后，仍会撞到
        # 后续校验（典型：行级批次号 / 有效期格式非法）。这些分支此前写的是裸
        # `return api_error(...)`，而 `api_error` **只返回 JSON、不做 rollback**，
        # 于是报错的同一个请求里，库存变动与明细改动**留在未提交事务中**：
        #   - 若后续还有请求内其它写操作后提交 → 脏数据入库；
        #   - 若连接被复用/会话未清理 → 表现为「报错说没保存，库存却变了」。
        # 实测确认 `api_error` 无 rollback 副作用（app.py:205 仅 jsonify）。
        # 修法：定义本地 `fail()` 统一回滚后返回，本函数内所有错误出口一律经由它，
        # 而非逐个补 `db.session.rollback()`——后者无法防止**将来新增**校验时再漏
        # （本函数 20 个出口里此前只有 3 个带 rollback，正是逐个补的后果）。
        def fail(message, code=400):  # no-test:reason=函数内闭包（统一错误出口），非业务函数；其行为由 tests/test_bug_2026_09_22_015_update_completed_fail_rollback.py 的 T1/T2/T3/T5 覆盖
            db.session.rollback()
            return api_error(message, code)

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return fail('请求数据格式不正确，请刷新后重试')
        items_data = data.get('items', [])
        deleted_items = data.get('deleted_items', [])
        from services.document_stock_audit import stage_order_audit
        raw_reason = data.get('reason')
        audit_reason = raw_reason.strip()[:200] if isinstance(raw_reason, str) else ''

        try:
            # BUG-2026-08-04-003 修复：原代码缺少 _acquire_order_write_lock，
            # 并发编辑已完成入库单或同时反提交（revert_in_order 已加锁）时，
            # 库存调整可能重复执行或对 pending 单据做库存操作。
            # 加锁后重新读取状态并做仓库赋值，与 complete_in_order 对称。
            # 预加载 items.material + items.source_purchase_order_item.purchase_order，
            # 消除循环内逐条 lazy-load 导致的 N+1 查询。
            locked, ok = _acquire_order_write_lock(InOrder, id, 'completed', [
                selectinload(InOrder.items).selectinload(InOrderItem.material),
                selectinload(InOrder.items).selectinload(InOrderItem.source_purchase_order_item).selectinload(PurchaseOrderItem.purchase_order),
            ])
            if not ok:
                return fail('该入库单状态已变更，不能修改已入库明细')
            order = locked
            if order.business_type == '销售退货入库':
                from services.sales_returns import sales_return_links
                if sales_return_links(order).first():
                    return fail('关联出库的已完成退货请先反提交，再通过原出库明细编辑', 409)
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import check_work_order_allows_execution_change
                wo_ok, wo_msg = check_work_order_allows_execution_change(order.source_work_order_id, action_label='修改已完成入库单')
                if not wo_ok:
                    return fail(wo_msg, 400)
            # BUG-2026-08-02-001 修复：已完成的入库单也必须有仓库。
            # 未填写时若开启“录单优先取默认仓库”，自动带入默认仓库。
            if not order.warehouse:
                default_wh = get_default_warehouse()
                if default_wh:
                    order.warehouse = default_wh.name
            if not order.warehouse:
                return fail('入库单必须填写仓库')

            # BUG-2026-08-16-009：删除/减量已完成入库单明细的库存充足校验改仓库级口径，
            # 避免多仓库下 A 仓库存掩护 B 仓明细回退、打穿 B 仓账面。
            wh_obj = None
            if (order.warehouse or '').strip():
                wh_key = order.warehouse.strip()
                from services.warehouse_identity import resolve_warehouse_text
                wh_obj = resolve_warehouse_text(wh_key, strict=True)
            # F2.12 BUG-C（审计 §1.4）：仓库级库存快照**按行现取**，不在循环外只算一次。
            # 原实现 `warehouse_stock = get_warehouse_stock_quantities(wh_obj)` 在删除/
            # 新增/改量三路写入之间复用同一份陈旧快照——同一张单里同物料多行时，前一行
            # 已经 apply_stock_delta 落账的扣减不会被后一行的校验看见，导致"删得动、
            # 却算错"的放行（与 INVENTORY_TRUTH.md 仓库级严格口径相悖）。

            affected_purchase_order_ids = set()
            financial_change = False
            # G-01（2026-11-11 体检缺口）：已完成入库单「改数量 / 改价格 / 删行」
            # 改的是**已经入账**的库存与金额，改完账面自洽、肉眼查不出异常，
            # 而本接口此前不留任何痕迹。审计的 old 值必须在这里快照——
            # 进入任何写入循环之前：循环里 item 会被 db.session.delete、
            # quantity/price 会被就地改写，事后再取只能拿到新值，
            # 等于造一条"新值等于新值"的自证为空的审计。
            # 失败分支（所有 fail()）不写审计：它们都 rollback 了，无可记的变更。
            before_warehouse = order.warehouse or ''
            before_items = {
                it.id: {'material_id': it.material_id, 'qty': float(it.quantity or 0), 'price': float(it.price or 0)}
                for it in order.items
            }
            # 在删行触发ORM autoflush前解析真实主键，数字/字符串别名也不能
            # 把同一行同时放进删除和修改；不据客户端原始ID猜行归属。
            active_pushes = _active_in_order_push_lines(order.id)
            pushed_by_item = {}
            for _pl in active_pushes.all():
                if _pl.source_item_id:
                    pushed_by_item[_pl.source_item_id] = round_to_2_decimals(
                        pushed_by_item.get(_pl.source_item_id, 0) + float(_pl.pushed_quantity or 0)
                    )
            equipment_pushes = {}
            if order.business_type == '产品入库':
                for source_id, quantity in active_pushes.join(
                    OutOrderItem, (OutOrderItem.id == DocumentPushLine.target_item_id)
                    & (OutOrderItem.out_order_id == DocumentPushLine.target_document_id),
                ).filter(
                    DocumentPushLine.source_document_type == 'product_in_order',
                    DocumentPushLine.target_document_type == 'sales_out',
                    OutOrderItem.sales_equipment_id.isnot(None),
                ).with_entities(DocumentPushLine.source_item_id, DocumentPushLine.pushed_quantity):
                    equipment_pushes[source_id] = round_to_2_decimals(equipment_pushes.get(source_id, 0) + quantity)
            returned_by_item = _purchase_returned_quantity_by_source_item([row.id for row in order.items])
            if deleted_items and active_pushes.filter(
                    DocumentPushLine.source_item_id.in_(deleted_items)).first():
                return fail('该明细已关联出库，请先处理关联出库单后再删除入库行', 409)
            modified_item_ids = set()
            for item_data in items_data:
                if not item_data.get('is_new') and item_data.get('id'):
                    modified_item = db.session.get(InOrderItem, item_data['id'])
                    if modified_item and modified_item.in_order_id == id:
                        modified_item_ids.add(modified_item.id)
            # 1. Delete detail rows and reverse their stock changes
            deleted_item_ids = set()
            for item_id in deleted_items:
                item = db.session.get(InOrderItem, item_id)
                if item and item.in_order_id == id:
                    if item.id in modified_item_ids:
                        return fail('同一明细不能同时删除和修改，请刷新后重试')
                    if item.id in deleted_item_ids:
                        continue
                    if returned_by_item.get(item.id, 0) > STOCK_COMPARE_EPSILON:
                        return fail('该入库明细存在已完成采购退货，请先反提交对应退货单，再删除原入库明细', 409)
                    deleted_item_ids.add(item.id)
                    saved_quantity = float(item.quantity or 0)
                    if not _recorded_quantity_matches(saved_quantity, normalize_stock_quantity(saved_quantity)):
                        return fail('历史入库明细数量超过两位精度，无法证明本行原库存及采购预留；请核对原始流水后再处理，不能直接删除')
                    if not allow_negative_stock():
                        required = item.quantity or 0
                        # BUG-2026-08-17-002：与 revert_in_order 同根因，仓库解析
                        # 失败时回退全局 Material.stock 口径。
                        if wh_obj is not None:
                            # F2.12 BUG-C：按行现取仓库快照（同单多行同物料时前一行已落账）
                            current_stock = get_warehouse_stock_quantities(wh_obj).get(item.material_id, 0)
                            # BUG-2026-08-18-002：仓库级聚合查不到该物料且其库存
                            # 全部为历史未归属流水（location 为空）时回退全局口径，
                            # 避免“明明有库存却拒绝删除明细/反提交”。
                            if not is_stock_sufficient(current_stock, required) and _material_stock_unattributed(item.material_id):
                                # stock-truth:reason=仓库级聚合查不到且库存全部为历史未归属流水时回退全局总账（BUG-2026-08-18-002 登记的兼容兜底）
                                current_stock = item.material.stock if item.material else 0
                        else:
                            # stock-truth:reason=仓库解析失败时回退全局总账（BUG-2026-08-17-002 登记的兼容兜底，与 deduct_stock 实际回退口径一致）
                            current_stock = item.material.stock if item.material else 0
                        if not is_stock_sufficient(current_stock, required):
                            return fail(f'物料 {item.material.code if item.material else "-"} 库存不足，当前库存：{current_stock:.2f}，需要：{required:.2f}')
                    # P2-3 收敛：删除明细回退经单点入口，delta 取负（与入库方向对称）。
                    ok, err = apply_stock_delta(
                        item.material, -(item.quantity or 0),
                        transaction_type='delete_in_item',
                        reference_type='in_order',
                        reference_id=order.id,
                        remark=f'删除已完成入库单 {order.order_no} 明细回退库存',
                        warehouse=order.warehouse,
                        location=order.location,
                    )
                    if not ok:
                        return fail(err or '库存回退失败')
                    if item.source_purchase_order_item:
                        source_item = item.source_purchase_order_item
                        if source_item.purchase_order and source_item.purchase_order.status in ('closed', 'cancelled'):
                            return fail('来源采购单已关闭或取消，不能删除关联入库明细')
                        reserved = float(source_item.received_quantity or 0)
                        if not _recorded_quantity_matches(reserved, normalize_stock_quantity(reserved)):
                            return fail('历史采购预留数量超过两位精度，无法证明本次释放数量，请先核对原始单据')
                        source_item.received_quantity = max(
                            0,
                            round_to_2_decimals((source_item.received_quantity or 0) - (item.quantity or 0))
                        )
                        if source_item.purchase_order:
                            affected_purchase_order_ids.add(source_item.purchase_order.id)
                    db.session.delete(item)
                    financial_change = True

            # 2. Modify detail rows
            for item_data in items_data:
                item_id = item_data.get('id')
                is_new = item_data.get('is_new', False)

                if is_new:
                    # Add new detail row and apply stock change
                    material_code = (item_data.get('code') or item_data.get('material_code') or '').strip()
                    if not material_code:
                        return fail('请选择物料后再添加')
                    material = Material.query.filter_by(code=material_code).first()
                    if not material:
                        return fail(f'物料 {material_code} 不存在')

                    if material.status == 'inactive':
                        return fail(f'物料 {material_code} 已停用，不能新增明细')

                    try:
                        check_device_quantity(material, item_data['quantity'], serialized=bool(item_data.get('box_no')))
                    except ValueError as error:
                        return fail(str(error))
                    quantity = float(item_data['quantity'])
                    if not math.isfinite(quantity) or quantity <= 0:
                        return fail(f'物料 {material_code} 的数量必须大于0')
                    quantity = normalize_stock_quantity(quantity)
                    if quantity <= 0:
                        return fail(f'物料 {material_code} 的数量按两位小数计算后必须大于0')
                    from app import price_dimension_enabled
                    raw_new_price = item_data.get('price', 0) if price_dimension_enabled() else material.price or 0
                    if raw_new_price in (None, ''):
                        price = 0.0
                    else:
                        try:
                            price = float(raw_new_price)
                        except (TypeError, ValueError):
                            return fail(f'物料 {material_code} 的单价格式不正确')
                    if not math.isfinite(price) or price < 0:
                        return fail(f'物料 {material_code} 的单价不能小于0')
                    amount = round_money_product(quantity, price)
                    source_purchase_order_item_id = None
                    source_item_id = item_data.get('source_purchase_order_item_id')
                    if source_item_id:
                        try:
                            source_item_id = int(source_item_id)
                        except (TypeError, ValueError):
                            return fail('来源采购单明细格式不正确')
                        source_item = db.session.get(PurchaseOrderItem, source_item_id)
                        if not source_item or source_item.material_id != material.id:
                            return fail('来源采购单明细与物料不匹配')
                        if source_item.purchase_order and source_item.purchase_order.status in ('closed', 'cancelled'):
                            return fail('来源采购单已关闭或取消，不能新增入库明细')
                        reserved = float(source_item.received_quantity or 0)
                        if not _recorded_quantity_matches(reserved, normalize_stock_quantity(reserved)):
                            return fail('历史采购预留数量超过两位精度，无法证明本次新增数量，请先核对原始单据')
                        remain_qty = round_to_2_decimals((source_item.quantity or 0) - (source_item.received_quantity or 0))
                        if quantity - remain_qty > STOCK_COMPARE_EPSILON:
                            return fail('新增明细数量不能大于来源采购单未下推数量')
                        source_item.received_quantity = round_to_2_decimals((source_item.received_quantity or 0) + quantity)
                        source_purchase_order_item_id = source_item.id
                        if source_item.purchase_order:
                            affected_purchase_order_ids.add(source_item.purchase_order.id)

                    # BUG-2026-09-18-013：明细行合同号按「用户输入 > 采购来源行 > 表头」解析，
                    # 与逐行新增（add_in_order_item）保持同一口径。
                    contract_id, contract_no, project_name = resolve_item_contract(
                        order,
                        item_data=item_data,
                        source_purchase_order_item=source_item if source_purchase_order_item_id else None,
                    )
                    # P0 批次/有效期捕获：编辑保存新增行接收行级批次号与有效期。
                    batch_no, batch_err = _resolve_item_batch_no(item_data.get('batch_no'))
                    if batch_err:
                        return fail(f'物料 {material_code} 的{batch_err}')
                    expiry_date, expiry_err = _parse_item_expiry_date(item_data.get('expiry_date'))
                    if expiry_err:
                        return fail(f'物料 {material_code} 的{expiry_err}')
                    new_item = InOrderItem(
                        in_order_id=id,
                        material_id=material.id,
                        quantity=quantity,
                        price=price,
                        amount=amount,
                        source_purchase_order_item_id=source_purchase_order_item_id,
                        contract_id=contract_id,
                        contract_no=contract_no,
                        project_name=project_name,
                        batch_no=batch_no,
                        box_no=(item_data.get('box_no') or '').strip() or None,
                        expiry_date=expiry_date,
                        remark=(item_data.get('remark') or '').strip() or None
                    )
                    db.session.add(new_item)
                    financial_change = True
                    # AUD-004：已完成入库单增行前校验原仓仍处于启用状态（直接基于 wh_obj/Warehouse 校验，零新增 app 符号依赖）
                    _wh_check = wh_obj or (Warehouse.query.filter_by(name=(order.warehouse or '').strip()).first() if (order.warehouse or '').strip() else None)
                    if _wh_check is not None and (getattr(_wh_check, 'status', 'active') or 'active') != 'active':
                        return fail(f'仓库 {_wh_check.name} 已停用，不能新增入库明细')
                    # P2-3 收敛：新增明细入账经单点入口。
                    ok, err = apply_stock_delta(
                        material, quantity,
                        transaction_type='add_in_item',
                        reference_type='in_order',
                        reference_id=order.id,
                        remark=f'已完成入库单 {order.order_no} 新增明细',
                        warehouse=order.warehouse,
                        location=order.location,
                    )
                    if not ok:
                        return fail(err or '库存增加失败')

                elif item_id:
                    item = db.session.get(InOrderItem, item_id)
                    if item and item.in_order_id == id:
                        old_qty = item.quantity
                        try:
                            check_device_quantity(item.material, item_data['quantity'], serialized=bool(item.box_no))
                        except ValueError as error:
                            return fail(str(error))
                        new_qty = float(item_data['quantity'])
                        if not math.isfinite(new_qty) or new_qty <= 0:
                            material_code = item.material.code if item.material else ''
                            return fail(f'物料 {material_code} 的数量必须大于0')
                        # 已存高精度数量只允许原量不变的编辑；流水没有item外键，
                        # 单据净额无法证明同料某一行的原落数或采购预留，不能猜测回冲。
                        quantity_changed = not _recorded_quantity_matches(new_qty, old_qty)
                        if quantity_changed:
                            if not _recorded_quantity_matches(old_qty, normalize_stock_quantity(old_qty)):
                                return fail('历史入库明细数量超过两位精度，无法证明本行原库存及采购预留；请核对原始流水后再处理，不能直接改量')
                            new_qty = normalize_stock_quantity(new_qty)
                            if new_qty <= 0:
                                return fail('数量按两位小数计算后必须大于0')
                        else:
                            # Pure Float representation differences are not stock edits.
                            # Keep the original line and reservation instead of rounding
                            # a tiny delta to zero inside the inventory write service.
                            new_qty = old_qty
                        old_price = float(item.price or 0)
                        from app import price_dimension_enabled
                        raw_edit_price = item_data.get('price', old_price) if price_dimension_enabled() else old_price
                        if raw_edit_price in (None, ''):
                            new_price = 0.0
                        else:
                            try:
                                new_price = float(raw_edit_price)
                            except (TypeError, ValueError):
                                return fail('单价格式不正确')
                        if not math.isfinite(new_price) or new_price < 0:
                            return fail('单价不能小于0')

                        if equipment_pushes.get(item.id, 0):
                            if ('box_no' in item_data and (item_data.get('box_no') or '').strip() != (item.box_no or '').strip()):
                                return fail('该完工箱号已被出库单占用，请先处理关联出库单', 409)
                            if new_qty < equipment_pushes[item.id]:
                                return fail('入库数量不能小于已占用的完工设备数量，请先处理关联出库单', 409)
                        qty_diff = new_qty - old_qty
                        if qty_diff > 0:
                            _wh_check = wh_obj or (Warehouse.query.filter_by(name=(order.warehouse or '').strip()).first() if (order.warehouse or '').strip() else None)
                            if _wh_check is not None and (getattr(_wh_check, 'status', 'active') or 'active') != 'active':
                                return fail(f'仓库 {_wh_check.name} 已停用，不能增加入库数量')
                        if qty_diff < 0:
                            if order.business_type != '产品入库':
                                pushed_qty = pushed_by_item.get(item.id, 0)
                                if pushed_qty > STOCK_COMPARE_EPSILON and pushed_qty - new_qty > STOCK_COMPARE_EPSILON:
                                    return fail(f'修改后的入库数量 {new_qty:.2f} 小于已下推数量 {pushed_qty:.2f}，请先处理关联下游单据', 409)
                            returned_qty = returned_by_item.get(item.id, 0)
                            if returned_qty > STOCK_COMPARE_EPSILON and returned_qty - new_qty > STOCK_COMPARE_EPSILON:
                                return fail(f'修改后的入库数量 {new_qty:.2f} 小于已完成采购退货数量 {returned_qty:.2f}，请先反提交对应退货单', 409)
                            deduct_qty = abs(qty_diff)
                            if not allow_negative_stock():
                                # F2.12 BUG-B（审计 §1.4）：改量减库存分支补齐与「删除
                                # 明细」分支同口径的两级兜底——① 仓库解析失败回退全局总账；
                                # ② 仓库级聚合查不到但该物料库存全部为历史未归属流水时回退
                                # 全局，避免同一张单"删行能过、改小被拒"的不对称（BUG-A/B
                                # 同根因：同一校验在多个消费点写法不一致）。
                                if wh_obj is not None:
                                    # F2.12 BUG-C：按行现取仓库快照（前一行已落账）
                                    current_stock = get_warehouse_stock_quantities(wh_obj).get(item.material_id, 0)
                                    if not is_stock_sufficient(current_stock, deduct_qty) and _material_stock_unattributed(item.material_id):
                                        # stock-truth:reason=仓库级聚合查不到且库存全部为历史未归属流水时回退全局总账（BUG-2026-08-18-002 登记的兼容兜底）
                                        current_stock = item.material.stock if item.material else 0
                                else:
                                    # stock-truth:reason=仓库解析失败时回退全局总账（BUG-2026-08-17-002 登记的兼容兜底，与删除明细分支一致）
                                    current_stock = item.material.stock if item.material else 0
                                if not is_stock_sufficient(current_stock, deduct_qty):
                                    return fail(f'物料 {item.material.code if item.material else "-"} 库存不足，当前库存：{current_stock:.2f}，需要：{deduct_qty:.2f}')
                        if item.source_purchase_order_item and abs(qty_diff) > STOCK_COMPARE_EPSILON:
                            source_item = item.source_purchase_order_item
                            if source_item.purchase_order and source_item.purchase_order.status in ('closed', 'cancelled'):
                                return fail('来源采购单已关闭或取消，不能修改关联入库数量')
                            reserved = float(source_item.received_quantity or 0)
                            if not _recorded_quantity_matches(reserved, normalize_stock_quantity(reserved)):
                                return fail('历史采购预留数量超过两位精度，无法证明本次调整数量，请先核对原始单据')
                            effective_received_before = round_to_2_decimals((source_item.received_quantity or 0) - (old_qty or 0))
                            allowed_qty = round_to_2_decimals(max((source_item.quantity or 0) - effective_received_before, 0))
                            if new_qty - allowed_qty > STOCK_COMPARE_EPSILON:
                                return fail('明细数量不能大于来源采购单未下推数量')
                            source_item.received_quantity = max(
                                0,
                                round_to_2_decimals((source_item.received_quantity or 0) + qty_diff)
                            )
                            if source_item.purchase_order:
                                affected_purchase_order_ids.add(source_item.purchase_order.id)
                        # P2-3 收敛：数量增减统一走单点入口，delta 自带符号
                        # （原 add_stock/deduct_stock 二分支合并为一次调用；
                        # qty_diff == 0 时入口不写任何账，与原「跳过」语义等价）。
                        if qty_diff != 0:
                            ok, err = apply_stock_delta(
                                item.material, qty_diff,
                                transaction_type='adjust_in_item',
                                reference_type='in_order',
                                reference_id=order.id,
                                remark=f'修改已完成入库单 {order.order_no} 明细数量{"增加" if qty_diff > 0 else "减少"}',
                                warehouse=order.warehouse,
                                location=order.location,
                            )
                            if not ok:
                                return fail(err or ('库存增加失败' if qty_diff > 0 else '库存回退失败'))

                        item.quantity = new_qty
                        item.price = new_price
                        # 原量/原价未变时保留已存金额（包括0和历史尾差）。
                        if new_qty != old_qty or new_price != old_price:
                            financial_change = True
                            item.amount = round_money_product(new_qty, new_price)
                        if 'box_no' in item_data:
                            item.box_no = (item_data.get('box_no') or '').strip() or None
                        if 'remark' in item_data:
                            item.remark = (item_data.get('remark') or '').strip() or None
                        # P0 批次/有效期捕获：已有行支持按需更新批次/有效期
                        # （字段在 item_data 里才更新，兼容逐字段编辑的调用方）。
                        if 'batch_no' in item_data:
                            _b_no, _b_err = _resolve_item_batch_no(item_data.get('batch_no'), item.batch_no)
                            if _b_err:
                                return fail(_b_err)
                            item.batch_no = _b_no
                        if 'expiry_date' in item_data:
                            _e_date, _e_err = _parse_item_expiry_date(item_data.get('expiry_date'))
                            if _e_err:
                                return fail(_e_err)
                            item.expiry_date = _e_date

            db.session.flush()
            db.session.expire(order, ['items'])
            # BUG-2026-09-22-006: completed-edit was a missing return-gate consumer.
            if order.business_type == '销售退货入库':
                from services.document_return_guard import completed_sales_return_check
                valid, message = completed_sales_return_check(order)
                if not valid:
                    return fail(message)
            if (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 '):
                from services.subcontract_returns import _return_error
                db.session.flush()
                db.session.expire(order, ['items'])
                reason = _return_error(order)
                if reason:
                    return fail(reason)
            if (getattr(order, 'source_work_order_id', None) or getattr(order, 'source_project_requisition_id', None)
                    or (getattr(order, 'purpose', '') or '').startswith('生产退料：原领料单 ')):
                from services.work_order_sync import check_work_order_return_remaining
                wo_ret_ok, wo_ret_msg = check_work_order_return_remaining(order)
                if not wo_ret_ok:
                    return fail(wo_ret_msg)
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import check_work_order_finished_receipt

                finish_error = check_work_order_finished_receipt(order)
                if finish_error:
                    return fail(finish_error)
            if financial_change or order.total_amount is None:
                recalculate_order_total(order)
            for purchase_order in PurchaseOrder.query.filter(PurchaseOrder.id.in_(affected_purchase_order_ids)).all():
                update_purchase_order_status(purchase_order)
            db.session.flush()
            after_items = {
                row.id: {'material_id': row.material_id, 'qty': float(row.quantity or 0), 'price': float(row.price or 0)}
                for row in InOrderItem.query.filter_by(in_order_id=id).all()
            }
            added_rows = [{'item_id': k, **v} for k, v in after_items.items()
                          if k not in before_items]
            removed_rows = [{'item_id': k, **v} for k, v in before_items.items()
                            if k not in after_items]
            changed_rows = [
                {'item_id': k, 'old': before_items[k], 'new': after_items[k]}
                for k in after_items
                if k in before_items and after_items[k] != before_items[k]
            ]
            after_warehouse = order.warehouse or ''
            quantity_changed = added_rows or removed_rows or any(
                row['old']['qty'] != row['new']['qty'] for row in changed_rows)
            if quantity_changed and not audit_reason:
                return fail('修改已入库数量或增删明细时请填写原因')
            changed = added_rows or removed_rows or changed_rows or after_warehouse != before_warehouse
            if changed:
                reason = audit_reason or '修改已完成入库单资料'
                stage_order_audit(
                    'update_completed_in_order', order,
                    old={'warehouse': before_warehouse, 'items': before_items},
                    new={'warehouse': after_warehouse, 'items': after_items, 'added': added_rows,
                         'removed': removed_rows, 'changed': changed_rows, 'reason': reason},
                    reason=reason,
                )
            message = '保存成功'
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import sync_work_order_execution_from_db
                sync_work_order_execution_from_db(order.source_work_order_id)
            if quantity_changed and order.business_type == '产品入库' and active_pushes.first():
                message = '入库已更正，请核对关联销售出库单的物料与数量。'
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
                app.logger.exception('已完成入库单与审计提交失败: order_id=%s', id)
                return jsonify({'status': 'error', 'msg': '操作失败'}), 500
            if changed:
                log_operation('修改已完成入库单', f'入库单：{order.order_no}', 'in_order', id)
            return jsonify({'status': 'success', 'msg': message})
        except Exception as e:
            db.session.rollback()
            app.logger.exception(f'更新入库单失败: {e}')
            return fail('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_in_order(id):
        from services.draft_stock_guard import DraftStockConflict
        from sqlalchemy.orm import selectinload
        from app import (_purchase_reservation_error, InOrder, InOrderItem, PurchaseOrder, PurchaseOrderItem, StockTransaction,
                         _acquire_order_write_lock,
                         _source_has_active_push, api_error, log_operation,
                         round_to_2_decimals, update_purchase_order_status)
        order = InOrder.query.get_or_404(id)
        if _source_has_active_push(id):
            return jsonify({'status': 'error', 'msg': '该入库单存在有效下推单据，不能删除；请先处理下游草稿。'}), 409
        if order.status != 'pending':
            return jsonify({
                'status': 'error',
                'msg': '已完成入库单不能直接删除，请先反提交回到草稿后再删除'
            }), 409

        try:
            # 重新锁定并校验草稿状态，防止并发完成后仍被物理删除。
            # 预加载 items.source_purchase_order_item.purchase_order，消除 N+1 查询。
            locked, ok = _acquire_order_write_lock(InOrder, id, 'pending', [
                selectinload(InOrder.items).selectinload(InOrderItem.source_purchase_order_item).selectinload(PurchaseOrderItem.purchase_order),
            ])
            if not ok:
                return jsonify({'status': 'error', 'msg': '该入库单状态已变更；已完成单请先反提交后再删除'}), 409
            order = locked
            if _source_has_active_push(order.id):
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '该入库单存在有效下推单据，不能删除；请先处理下游草稿。'}), 409
            from services.document_stock_audit import stage_stock_document_snapshot
            stage_stock_document_snapshot(order, deleting=True)

            affected_purchase_order_ids = set()
            for item in order.items:
                if item.source_purchase_order_item:
                    source_item = item.source_purchase_order_item
                    reservation_error = _purchase_reservation_error(source_item, item.quantity)
                    if reservation_error:
                        db.session.rollback()
                        return api_error(reservation_error)
                    source_item.received_quantity = max(
                        0,
                        round_to_2_decimals((source_item.received_quantity or 0) - (item.quantity or 0))
                    )
                    if source_item.purchase_order:
                        affected_purchase_order_ids.add(source_item.purchase_order.id)

            for item in list(order.items):
                db.session.delete(item)
            # 已反提交的单据可物理删除；同步清理完成与反提交产生的库存流水，
            # 避免库存台账保留指向已删除入库单的悬挂引用。
            StockTransaction.query.filter_by(
                reference_type='in_order', reference_id=order.id
            ).delete(synchronize_session=False)
            try:
                from document_evidence import DocumentEvidence
            except ModuleNotFoundError:
                DocumentEvidence = globals().get('DocumentEvidence')
            if DocumentEvidence is not None:
                DocumentEvidence.query.filter_by(
                    in_order_id=order.id
                ).delete(synchronize_session=False)
            if order.business_type == '销售退货入库':
                from app import _release_document_push_lines
                _release_document_push_lines('sales_return', order.id, '删除销售退货草稿')
            if (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 '):
                from app import _release_document_push_lines
                _release_document_push_lines('subcontract_return', order.id, '删除委外退料草稿')
            db.session.delete(order)
            for purchase_order in PurchaseOrder.query.filter(PurchaseOrder.id.in_(affected_purchase_order_ids)).all():
                update_purchase_order_status(purchase_order)
            deleted_at = datetime.now()
            db.session.commit()
            log_operation('删除入库单', f'入库单：{order.order_no}', 'in_order', id, occurred_at=deleted_at)
            app.logger.info(f'入库单删除：{order.order_no}')
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except DraftStockConflict as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except Exception as e:
            db.session.rollback()
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/<int:id>/revert', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def revert_in_order(id):
        from sqlalchemy.orm import selectinload
        from app import (InOrder, InOrderItem, PurchaseOrder, PurchaseOrderItem, StockTransaction,
                         Warehouse, _acquire_order_write_lock, _material_stock_unattributed,
                         _source_has_active_push, allow_negative_stock, api_error,
                         get_warehouse_stock_quantities,
                         is_stock_sufficient,
                         log_operation, normalize_stock_quantity, recalculate_order_total,
                         update_purchase_order_status)
        # P2-3 收敛：反提交经同一入口，delta 取负与 complete 严格对称。
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta, _reverse_recorded_order_stock
        order = InOrder.query.get_or_404(id)
        if _source_has_active_push(id):
            return jsonify({'status': 'error', 'msg': '该入库单存在有效下推单据，不能反提交；请先处理下游单据。'}), 409
        if order.status != 'completed':
            return api_error('只有已完成的入库单可以反提交')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发反提交导致库存重复回退。
            # 预加载 items.material + items.source_purchase_order_item.purchase_order，
            # 消除循环内逐条 lazy-load 导致的 N+1 查询。
            locked, ok = _acquire_order_write_lock(InOrder, id, 'completed', [
                selectinload(InOrder.items).selectinload(InOrderItem.material),
                selectinload(InOrder.items).selectinload(InOrderItem.source_purchase_order_item).selectinload(PurchaseOrderItem.purchase_order),
            ])
            if not ok:
                return api_error('该入库单已反提交，不能重复操作')
            order = locked
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import check_work_order_allows_execution_change
                wo_ok, wo_msg = check_work_order_allows_execution_change(order.source_work_order_id, action_label='反提交入库')
                if not wo_ok:
                    db.session.rollback()
                    return api_error(wo_msg, 400)
            if _source_has_active_push(order.id):
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '该入库单存在有效下推单据，不能反提交；请先处理下游单据。'}), 409
            audit_checkpoint = stock_document_audit_checkpoint(order)
            from services.document_return_guard import purchase_inbound_revert_check
            valid, message = purchase_inbound_revert_check(order)
            if not valid:
                db.session.rollback()
                return api_error(message)

            recorded_result = _reverse_recorded_order_stock(order)
            if recorded_result is not None and not recorded_result[0]:
                db.session.rollback()
                return api_error(recorded_result[1])
            if recorded_result is None:
                # F2.12 BUG-A（审计 §1.4）：库存充足校验与「未归属流水归属修正」必须放在
                # **加锁之后**。原实现把这段写在 _acquire_order_write_lock 之前，而该锁在
                # SQLite 分支第一步就是 db.session.rollback()（app.py:25920）——锁前的
                # UPDATE 归属修正被整段丢弃，成为**死代码**（批量版 batch_revert_in_order
                # 同一段写在加锁后，是有效的）。移动后单张反提交与批量反提交行为一致。
                #
                # BUG-2026-08-16-009：反提交库存充足校验改仓库级口径（get_warehouse_stock_quantities），
                # 避免多仓库下 A 仓库存掩护 B 仓入库单反提交、打穿 B 仓账面。
                # OFF 模式按流水 location 聚合，ON 模式按 LocationInventory 聚合。
                wh_obj = None
                if (order.warehouse or '').strip():
                    wh_key = order.warehouse.strip()
                    from services.warehouse_identity import resolve_warehouse_text
                    wh_obj = resolve_warehouse_text(wh_key, strict=True)
                warehouse_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj else {}
                # BUG-2026-10-17-013-F01：同一物料同单多行时，必须按物料合计校验，
                # 否则每行都拿扣减前快照判"够不够"，多行合计可把单仓扣成负账（审计 I2）。
                required_by_material = {}
                material_by_id = {}
                for _item in order.items:
                    required_by_material[_item.material_id] = (
                        required_by_material.get(_item.material_id, 0)
                        + normalize_stock_quantity(_item.quantity or 0))
                    material_by_id[_item.material_id] = _item.material
                for material_id, quantity in required_by_material.items():
                    material = material_by_id.get(material_id)
                    if not allow_negative_stock():
                        if wh_obj is not None:
                            current_stock = warehouse_stock.get(material_id, 0)
                            # BUG-2026-08-18-002：仓库级聚合查不到该物料且其库存
                            # 全部为历史未归属流水（location 为空）时回退全局口径。
                            if not is_stock_sufficient(current_stock, quantity) and _material_stock_unattributed(material_id):
                                # stock-truth:reason=仓库级聚合查不到且库存全部为历史未归属流水时回退全局总账（BUG-2026-08-18-002 登记的兼容兜底）
                                current_stock = material.stock if material else 0
                            # BUG-2026-08-18-002-fix：仓库级不足但全局充足且存在未归属流水时，
                            # 把本单关联流水修正到本单仓库后放行。
                            if not is_stock_sufficient(current_stock, quantity):
                                # stock-truth:reason=BUG-2026-08-18-002-fix：全局充足且存在未归属流水时修正流水归属后放行，全局总账仅作兜底判据
                                global_stock = material.stock if material else 0
                                if is_stock_sufficient(global_stock, quantity):
                                    unattributed = StockTransaction.query.filter(
                                        StockTransaction.material_id == material_id,
                                        StockTransaction.warehouse_id.is_(None),
                                        db.or_(StockTransaction.location.is_(None), StockTransaction.location == ''),
                                    ).count()
                                    if unattributed > 0:
                                        StockTransaction.query.filter_by(
                                            reference_type='in_order', reference_id=order.id,
                                            material_id=material_id,
                                        ).filter(
                                            db.or_(StockTransaction.location.is_(None), StockTransaction.location == '')
                                        ).update({'location': order.warehouse.strip()}, synchronize_session=False)
                                        current_stock = global_stock
                        else:
                            # stock-truth:reason=老数据无仓库/仓库解析失败时回退全局总账（BUG-2026-08-17-002 登记的兼容兜底，与 deduct_stock 口径一致）
                            current_stock = material.stock if material else 0
                        if not is_stock_sufficient(current_stock, quantity):
                            # 已加锁（BEGIN IMMEDIATE），错误出口必须先 rollback 释放写锁
                            db.session.rollback()
                            return api_error(f'物料 {material.code if material else "-"} 库存不足，不能反提交', 409)

            affected_purchase_order_ids = set()
            for item in order.items:
                # P2-3 收敛：反提交经单点入口，delta 取负（与 complete 对称），
                # 库位还原由入口内部按开关自动完成。
                if recorded_result is None:
                    ok, error_msg = apply_stock_delta(
                        item.material, -(item.quantity or 0),
                        transaction_type='revert_in',
                        reference_type='in_order',
                        reference_id=order.id,
                        warehouse=order.warehouse,
                        location=order.location,
                    )
                    if not ok:
                        db.session.rollback()
                        return api_error(error_msg or '库存回退失败')
                # BUG-2026-08-04-015 修复（received_quantity 双计数）：
                # 反提交只回退库存，不释放采购单 received_quantity 预留。
                # 该入库单仍为 pending，仍占用采购单“已下推”数量；
                # 只有删除该草稿（delete_in_order）才会释放预留。
                # 若此处释放，则与 batch_revert_in_order（不释放）行为不一致，
                # 且重新完成时 complete_in_order 的 is_recompleted 递增会导致重复计数。
                if item.source_purchase_order_item:
                    if item.source_purchase_order_item.purchase_order:
                        affected_purchase_order_ids.add(item.source_purchase_order_item.purchase_order.id)
            order.status = 'pending'
            recalculate_order_total(order)
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import sync_work_order_execution_from_db
                sync_work_order_execution_from_db(order.source_work_order_id)
            for purchase_order in PurchaseOrder.query.filter(PurchaseOrder.id.in_(affected_purchase_order_ids)).all():
                update_purchase_order_status(purchase_order)
            stage_stock_document_snapshot(
                order, deleting=False, operation='revert_in_order',
                checkpoint=audit_checkpoint, reason='反提交入库单',
            )
            has_po_reservation = any(
                item.source_purchase_order_item
                and (item.source_purchase_order_item.received_quantity or 0) > 0
                for item in order.items
            )
            db.session.commit()
            log_operation('反提交入库单', f'入库单：{order.order_no}', 'in_order', id)
            msg = (
                '反提交成功，库存已回退，单据已回到草稿。关联采购明细的收货预留仍由本草稿占用，如需释放请删除草稿。'
                if has_po_reservation
                else '操作完成'
            )
            return jsonify({'status': 'success', 'msg': msg})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=既有无请求体操作，路径ID由Flask int校验，保留单据版本及角色保护
    @app.route('/in_order/<int:id>/convert_to_out_order', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def convert_in_order_to_out_order(id):
        """Convert completed finished goods into one linked sales-outbound draft."""
        from datetime import date
        from flask_login import current_user
        from sqlalchemy.orm import selectinload
        from app import (DocumentPushLine, InOrder, InOrderItem, OutOrder, OutOrderItem,
                         _acquire_order_write_lock, api_error, generate_order_no,
                         get_default_warehouse, location_management_enabled,
                         log_operation, round_to_2_decimals, validate_sales_warehouse)
        in_order = InOrder.query.get_or_404(id)

        if in_order.status != 'completed':
            return api_error('只有已完成的产品入库单才能转为销售出库单')
        if in_order.business_type != '产品入库':
            return api_error('只有产品入库单可以转为销售出库单')

        try:
            operator_id = current_user.id
            locked, ok = _acquire_order_write_lock(InOrder, id, 'completed', selectinload(InOrder.items))
            if not ok or locked.business_type != '产品入库':
                db.session.rollback()
                return api_error('来源单状态已变化，请刷新产品入库单后重试')
            in_order = locked
            if in_order.source_work_order_id:
                from services.work_order_sales import resolve_work_order_receipt_sales_line, work_order_receipt_sales_url
                sales_line, error = resolve_work_order_receipt_sales_line(in_order)
                if error:
                    db.session.rollback()
                    return api_error(error, 409)
                if sales_line:
                    redirect_url = work_order_receipt_sales_url(in_order, sales_line)
                    db.session.rollback()
                    return jsonify(status='success', redirect_url=redirect_url, msg='请从原销售订单发货')
            # Serializing on the source also makes double clicks and two-account
            # retries open the existing target, without allocating another draft.
            links = DocumentPushLine.query.filter_by(source_document_type='product_in_order',
                source_document_id=id, target_document_type='sales_out', status='active').all()
            if links:
                target_ids = {line.target_document_id for line in links}
                target = db.session.get(OutOrder, next(iter(target_ids))) if len(target_ids) == 1 else None
                if target is None or target.business_type != '销售出库':
                    db.session.rollback()
                    return api_error('关联销售出库单异常，请核对已有下游单据', 409)
                response = dict(status='success', msg='已存在销售出库单，正在打开原单据',
                                out_order_id=target.id, out_order_no=target.order_no, replayed=True)
                db.session.rollback()
                return jsonify(response)
            if not in_order.customer:
                db.session.rollback()
                return api_error('请先为产品入库单填写客户名称，再转为销售出库单')
            if not in_order.items:
                db.session.rollback()
                return api_error('产品入库单没有明细，不能生成销售出库草稿')
            warehouse_value = (in_order.warehouse or '').strip()
            if not warehouse_value:
                default_warehouse = get_default_warehouse()
                warehouse_value = default_warehouse.name if default_warehouse else ''
            warehouse, error = validate_sales_warehouse(warehouse_value)
            if error:
                db.session.rollback()
                return api_error(error)
            if location_management_enabled() and not (in_order.location or '').strip():
                db.session.rollback()
                return api_error('来源产品入库单缺少库位，请先核对库位后再转单')
            for item in in_order.items:
                if not math.isfinite(item.quantity) or item.quantity <= 0 or not math.isfinite(item.price) or item.price < 0:
                    db.session.rollback()
                    return api_error('产品入库明细数量或单价异常，请核对来源单据')
            today = date.today()
            order_no = generate_order_no('SO')

            # A draft does not consume stock or complete the sales shipment.
            out_order = OutOrder(
                order_no=order_no,
                date=today,
                purpose=f'由产品入库单 {in_order.order_no} 转为销售出库',
                business_type='销售出库',
                customer=in_order.customer.name,
                warehouse=warehouse.name,
                location=in_order.location or '',
                contract_id=in_order.contract_id,
                contract_no=in_order.contract_no,
                project_name=in_order.project_name,
                operator_id=operator_id,
                status='pending',
                remark=in_order.remark or ''
            )
            db.session.add(out_order)
            db.session.flush()

            request_id = uuid4().hex
            for in_item in in_order.items:
                out_item = OutOrderItem(
                    out_order_id=out_order.id,
                    material_id=in_item.material_id,
                    quantity=in_item.quantity,
                    price=in_item.price,
                    amount=round_money_product(in_item.quantity, in_item.price),
                    remark=in_item.remark,
                    contract_id=in_item.contract_id or in_order.contract_id,
                    contract_no=in_item.contract_no or in_order.contract_no,
                    project_name=in_item.project_name or in_order.project_name,
                )
                db.session.add(out_item)
                db.session.flush()
                # The generic line allocation retains each cabinet's source row;
                # purchase-return foreign keys must not be used for finished goods.
                db.session.add(DocumentPushLine(source_document_type='product_in_order',
                    source_document_id=in_order.id, source_document_no=in_order.order_no,
                    source_item_id=in_item.id, target_document_type='sales_out',
                    target_document_id=out_order.id, target_document_no=out_order.order_no,
                    target_item_id=out_item.id, pushed_quantity=in_item.quantity,
                    request_id=request_id, created_by=operator_id))

            out_order.total_amount = round_to_2_decimals(sum(item.amount for item in out_order.items))

            db.session.commit()

            # 记录操作日志（放在commit之后，避免影响主事务）
            try:
                log_operation('产品入库转销售出库', f'产品入库单 {in_order.order_no} 转为销售出库单 {out_order.order_no}', 'out_order', out_order.id)
            except Exception as log_err:
                app.logger.error(f'记录日志失败: {log_err}')

            return jsonify({
                'status': 'success',
                'msg': '已生成销售出库草稿，请核对后手工完成出库',
                'out_order_id': out_order.id,
                'out_order_no': out_order.order_no
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'产品入库转销售出库失败: {e}')
            return api_error(f'转换失败，请稍后重试或联系管理员')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/batch_delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_delete_in_order():
        from services.draft_stock_guard import DraftStockConflict
        from sqlalchemy.orm import joinedload, selectinload
        from app import (_purchase_reservation_error, InOrder, PurchaseOrder, StockTransaction, _acquire_order_write_lock,
                         _source_has_active_push, api_error, log_operation,
                         round_to_2_decimals, update_purchase_order_status)
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的入库单')
        if len(ids) > 100:
            return jsonify({'status': 'error', 'msg': '单次批量操作不能超过 100 条，请分批处理'}), 400

        orders = InOrder.query.options(joinedload(InOrder.supplier), joinedload(InOrder.items)).filter(InOrder.id.in_(ids)).all()
        # BUG-2026-08-02-011 修复：fast-path 校验非草稿单据，与 delete_in_order 对齐。
        # 已完成单必须先反提交回草稿再删除，禁止批量直接物理删除已完成单。
        blocked = [order.order_no for order in orders if order.status != 'pending']
        if blocked:
            return api_error('以下入库单已完成，不能删除：' + ', '.join(blocked))

        deleted_count = 0
        skipped = []
        affected_purchase_order_ids = set()
        # 逐条加写锁并独立提交，单点失败仅回滚自身，不影响其余单据。
        # 与 delete_in_order / batch_complete_in_order 实现保持对称。
        for order in list(orders):
            order_id = order.id
            order_no = order.order_no
            # 校验下推占用：存在有效下游草稿时不能删除，与 delete_in_order 一致
            if _source_has_active_push(order_id):
                skipped.append(f'{order_no}(存在下游单据)')
                continue
            try:
                # 重新加锁并校验草稿状态，防止并发完成/反提交后状态已变更。
                locked, ok = _acquire_order_write_lock(
                    InOrder, order_id, 'pending', selectinload(InOrder.items)
                )
                if not ok or locked is None:
                    skipped.append(f'{order_no}(状态已变更)')
                    db.session.rollback()
                    continue
                order = locked
                # AUD-012：锁内再次复核下游单据引用，彻底消除 TOCTOU 越闸
                if _source_has_active_push(order_id):
                    db.session.rollback()
                    skipped.append(f'{order_no}(存在下游单据)')
                    continue
                from services.document_stock_audit import stage_stock_document_snapshot
                stage_stock_document_snapshot(order, deleting=True)
                # 先整单核对，缺证时不写任何来源；仍保持原来的逐单部分成功语义。
                reservation_error = next((error for item in order.items
                    if item.source_purchase_order_item
                    for error in [_purchase_reservation_error(item.source_purchase_order_item, item.quantity)]
                    if error), None)
                if reservation_error:
                    db.session.rollback()
                    skipped.append(f'{order_no}({reservation_error})')
                    continue
                order_purchase_order_ids = set()
                # 回退采购订单来源进度（与 delete_in_order 对齐）
                for item in list(order.items):
                    if item.source_purchase_order_item:
                        source_item = item.source_purchase_order_item
                        source_item.received_quantity = max(
                            0,
                            round_to_2_decimals((source_item.received_quantity or 0) - (item.quantity or 0))
                        )
                        if source_item.purchase_order:
                            order_purchase_order_ids.add(source_item.purchase_order.id)
                    db.session.delete(item)
                StockTransaction.query.filter_by(
                    reference_type='in_order', reference_id=order.id
                ).delete(synchronize_session=False)
                try:
                    from document_evidence import DocumentEvidence
                except ModuleNotFoundError:
                    DocumentEvidence = globals().get('DocumentEvidence')
                if DocumentEvidence is not None:
                    DocumentEvidence.query.filter_by(
                        in_order_id=order.id
                    ).delete(synchronize_session=False)
                if order.business_type == '销售退货入库':
                    from app import _release_document_push_lines
                    _release_document_push_lines('sales_return', order.id, '删除销售退货草稿')
                if (getattr(order, 'purpose', '') or '').startswith('委外余料退回：原委外单 '):
                    from app import _release_document_push_lines
                    _release_document_push_lines('subcontract_return', order.id, '删除委外退料草稿')
                db.session.delete(order)
                # 每张单据独立提交，保证单点失败仅回滚自身
                deleted_at = datetime.now()
                db.session.commit()
                affected_purchase_order_ids.update(order_purchase_order_ids)
                deleted_count += 1
                log_operation('批量删除入库单', f'入库单：{order_no}', 'in_order', order_id, occurred_at=deleted_at)
            except DraftStockConflict as exc:
                db.session.rollback()
                skipped.append(f'{order_no}({exc})')
            except Exception:
                db.session.rollback()
                skipped.append(f'{order_no}(错误)')
                app.logger.exception('批量删除入库单失败: %s', order_no)

        # 更新受影响的采购订单状态（已提交的单据不受后续 rollback 影响）
        po_update_failed = False
        try:
            for po_id in affected_purchase_order_ids:
                po = db.session.get(PurchaseOrder, po_id)
                if po:
                    update_purchase_order_status(po)
            db.session.commit()
        except Exception:
            db.session.rollback()
            po_update_failed = True
            app.logger.exception('批量删除入库单后更新采购订单状态失败')

        msg = f'批量删除完成，共删除 {deleted_count} 张入库单' if deleted_count else '未删除任何入库单'
        if skipped:
            msg += f'，跳过 {len(skipped)} 张：{", ".join(skipped[:10])}'
        if po_update_failed:
            msg += '；但部分采购订单状态更新失败，请人工核对采购订单执行进度'
        if deleted_count == 0:
            if not orders:
                return jsonify({
                    'status': 'error',
                    'msg': '未找到符合条件的入库单',
                    'deleted': 0,
                    'skipped': skipped,
                    'po_update_failed': po_update_failed,
                }), 400
            return jsonify({
                'status': 'error',
                'msg': msg,
                'deleted': 0,
                'skipped': skipped,
                'po_update_failed': po_update_failed,
            }), 400
        return jsonify({
            'status': 'success',
            'msg': msg,
            'deleted': deleted_count,
            'skipped': skipped,
            'po_update_failed': po_update_failed,
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/batch_complete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_complete_in_order():
        from sqlalchemy.orm import joinedload, selectinload
        from flask_login import current_user
        from app import (InOrder, InOrderItem, PurchaseOrder,
                         _acquire_order_write_lock, _check_in_order_anomalies,
                         _wechat_share_order, api_error, assert_warehouse_active,
                         get_default_warehouse, is_future_date,
                         location_management_enabled, log_operation, round_to_2_decimals,
                         sales_return_remaining_check,
                         update_purchase_order_status,
                         validate_purchase_in_order_source,
                         validate_purchase_receive_quantity)
        # P2-3 收敛：批量完成与 complete_in_order 共用同一写入入口。
        from services.document_edit_guard import verify_document_revision
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        raw_revisions = payload.get('revisions')
        revisions = raw_revisions if isinstance(raw_revisions, dict) else {}
        select_all = payload.get('select_all', False)
        status_filter = payload.get('status', None)

        if select_all:
            query, filter_err = _build_batch_in_order_select_all_query(
                payload, forced_status=status_filter or 'pending'
            )
            if filter_err:
                return api_error(filter_err)
            # BUG-2026-10-17-015-F03：select_all 无上限会把整表 pending 单据一次性
            # 载入并逐张加锁，内存/锁竞争不可控；与显式 ids 的 100 条上限对齐。
            total = query.count()
            if total > 500:
                return jsonify({'status': 'error',
                                'msg': f'筛选结果 {total} 条，超过单次批量 500 条上限，请加筛选条件后分批处理'}), 400
            orders = query.options(joinedload(InOrder.items)).all()
        else:
            ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
            if not ids:
                return api_error('请选择要审核的入库单')
            if len(ids) > 100:
                return jsonify({'status': 'error', 'msg': '单次批量操作不能超过 100 条，请分批处理'}), 400
            orders = InOrder.query.options(joinedload(InOrder.items)).filter(InOrder.id.in_(ids)).all()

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
            # 重新加锁并校验状态，避免并发批量/单据完成请求重复审核同一张单据。
            # 预加载 items.material 与来源采购单链，消除循环内逐条 lazy-load 的 N+1 查询。
            locked, lock_ok = _acquire_order_write_lock(
                InOrder, order_id, 'pending',
                [
                    selectinload(InOrder.items).selectinload(InOrderItem.material),
                    selectinload(InOrder.items).selectinload(InOrderItem.source_purchase_order_item),
                ]
            )
            if not lock_ok or locked is None:
                skipped.append(f'{order.order_no}(状态已变更)')
                db.session.rollback()
                continue
            order = locked
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import check_work_order_allows_execution_change
                wo_ok, wo_msg = check_work_order_allows_execution_change(order.source_work_order_id, action_label='批量完成入库')
                if not wo_ok:
                    skipped.append(f'{order.order_no}({wo_msg})')
                    db.session.rollback()
                    continue
            order_rev = revisions.get(str(order_id))
            if order_rev is None and order_id in revisions:
                order_rev = revisions.get(order_id)
            if order_rev is not None:
                rev_ok, rev_err = verify_document_revision('in_order', order, order_rev)
                if not rev_ok:
                    skipped.append(f'{order.order_no}({rev_err})')
                    conflicts.append({'id': order.id, 'order_no': order.order_no, 'msg': rev_err})
                    db.session.rollback()
                    continue
            from services.device_quantities import equipment_document_error
            from services.in_order_completion import check_inbound_materials
            ownership_error = check_inbound_materials(order) or _supplied_receipt_error(order) or equipment_document_error(order)
            if ownership_error:
                skipped.append(f'{order.order_no}({ownership_error})')
                db.session.rollback()
                continue
            # BUG-2026-08-16-005 修复：批量完成补齐与单据版 complete_in_order
            # 一致的业务校验，防止批量入口绕过单据完成门禁。
            # ① 未来日期拒绝（BUG-DATE-2026-07-27-001 同款规则）
            if is_future_date(order.date):
                skipped.append(f'{order.order_no}(入库日期晚于今天)')
                db.session.rollback()
                continue
            # ② 采购入库须关联采购订单（开关开启时）
            valid_source, source_msg = validate_purchase_in_order_source(order)
            if not valid_source:
                skipped.append(f'{order.order_no}({source_msg})')
                db.session.rollback()
                continue
            # BUG-2026-08-02-001 修复：批量完成时入库单也必须有仓库。
            # 未填写时若开启“录单优先取默认仓库”，自动带入默认仓库。
            if not order.warehouse:
                default_wh = get_default_warehouse()
                if default_wh:
                    order.warehouse = default_wh.name
            if not order.warehouse:
                skipped.append(f'{order.order_no}(未填写仓库)')
                db.session.rollback()
                continue
            # PUR-AUDIT-003：草稿保存后仓库可能被停用，完成前必须复核 active 状态
            wh_ok, wh_msg = assert_warehouse_active(order.warehouse, allow_empty=False)
            if not wh_ok:
                skipped.append(f'{order.order_no}(仓库已停用)')
                db.session.rollback()
                continue
            # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
            if location_management_enabled() and not (order.location or '').strip():
                skipped.append(f'{order.order_no}(未填写库位)')
                db.session.rollback()
                continue
            # ③ 关联采购订单关闭与超收复核：复用共享校验函数。
            from services.in_order_completion import (
                check_purchase_order_not_closed_for_inbound,
                check_purchase_over_receive_for_order,
                execute_auto_push_requisition,
                sync_in_order_purchase_order_statuses,
            )
            po_open_ok, po_open_msg = check_purchase_order_not_closed_for_inbound(order, lock_purchase_orders=True)
            if not po_open_ok:
                skipped.append(f'{order.order_no}({po_open_msg})')
                db.session.rollback()
                continue
            over_ok, over_msg = check_purchase_over_receive_for_order(order)
            if not over_ok:
                skipped.append(f'{order.order_no}({over_msg})')
                db.session.rollback()
                continue
            # ③-b 销售退货入库防超退真闸（BUG-2026-09-22-006）：单据版
            # complete_in_order 已有 P1-5 真闸，批量入口此前漏配，草稿改大后
            # 批量放行会超量退货入库（凭空增库存 + 销售单可退量被穿透）。
            # 有来源明细逐行校验 退货量 ≤ 原销售订单行 shipped_quantity −
            # 已退量聚合；无来源跳过，与单据版语义一致。
            if order.business_type == '销售退货入库':
                ret_ok, ret_msg = sales_return_remaining_check(order, require_shipment=True)
                if not ret_ok:
                    skipped.append(f'{order.order_no}({ret_msg})')
                    db.session.rollback()
                    continue
            if (getattr(order, 'source_work_order_id', None) or getattr(order, 'source_project_requisition_id', None)
                    or (getattr(order, 'purpose', '') or '').startswith('生产退料：原领料单 ')):
                from services.work_order_sync import check_work_order_return_remaining
                wo_ret_ok, wo_ret_msg = check_work_order_return_remaining(order)
                if not wo_ret_ok:
                    skipped.append(f'{order.order_no}({wo_ret_msg})')
                    db.session.rollback()
                    continue
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import check_work_order_finished_receipt

                finish_error = check_work_order_finished_receipt(order)
                if finish_error:
                    skipped.append(f'{order.order_no}({finish_error})')
                    db.session.rollback()
                    continue
            # ④ 异常检测：批量无 force 交互通道，异常单一律跳过转人工单独审核
            anomalies = _check_in_order_anomalies(order)
            if anomalies:
                skipped.append(f'{order.order_no}(检测到异常，请单独审核)')
                db.session.rollback()
                continue
            try:
                audit_checkpoint = stock_document_audit_checkpoint(order)
                for item in order.items:
                    if item.material:
                        # P2-3 收敛：与 complete_in_order 同一入口，单张失败经
                        # ValueError 只回滚本单（批量「单点失败不影响后续」语义不变）。
                        ok, err = apply_stock_delta(
                            item.material, item.quantity or 0,
                            transaction_type='in',
                            reference_type='in_order',
                            reference_id=order.id,
                            warehouse=order.warehouse,
                            location=order.location,
                        )
                        if not ok:
                            raise ValueError(err or '库存增加失败')
                order.status = 'completed'
                order.total_amount = round_to_2_decimals(sum((item.amount or 0) for item in order.items))
                # BUG-2026-10-17-012-F01：批量完成必须与单张一致地回写来源采购订单状态，
                # 否则采购执行报表/待办长期停留在旧状态（审计 §5.1）。
                sync_in_order_purchase_order_statuses(order)
                if getattr(order, 'source_work_order_id', None):
                    from services.work_order_sync import sync_work_order_execution_from_db
                    sync_work_order_execution_from_db(order.source_work_order_id)
                auto_requisition, req_err = execute_auto_push_requisition(
                    order, actor=current_user, reason='批量采购入库自动完成领料',
                )
                if req_err:
                    raise ValueError(req_err)
                # 每张单据独立 commit，保证单点失败仅回滚自身，不影响后续单据
                stage_stock_document_snapshot(
                    order, deleting=False, operation='complete_in_order',
                    checkpoint=audit_checkpoint, reason='批量完成入库单',
                )
                order_id, order_no = order.id, order.order_no
                log_operation('入库', f'批量完成入库单：{order_no}', 'in_order', order_id, commit=False)
                if auto_requisition is not None:
                    log_operation('自动完成领料单', f'采购入库单：{order_no} 自动下推领料单：{auto_requisition.order_no}',
                                  'out_order', auto_requisition.id, commit=False)
                db.session.commit()
                completed += 1
                completed_orders.append(order_no)
                _notify_completed_in_order(order_id, order_no)
            except ValueError as e:
                db.session.rollback()
                skipped.append(f'{order.order_no}({e})')
            except Exception as e:
                db.session.rollback()
                skipped.append(f'{order.order_no}(错误)')
        msg = f'批量审核完成，共审核 {completed} 张入库单'
        if completed and skipped and completed_orders:
            msg += f'（成功：{", ".join(completed_orders[:10])}）'
        if skipped:
            msg += f'，跳过 {len(skipped)} 张：{", ".join(skipped[:10])}'
        # BUG-2026-09-23-004（A-5）：此前只要请求走到这里就回 status=success，
        # 于是传入一批**根本不存在**的 id（orders 为空、completed=0）也会得到
        # 「批量审核完成，共审核 0 张入库单」+ 前端绿色成功弹窗 + location.reload()，
        # 用户完全察觉不到自己选的东西一张都没生效。
        # 「一张都没成功」不是成功：0 张时返回 **error 契约**，并区分「未匹配到单据」
        # 与「匹配到但全部被跳过」，让用户知道到底是选错了还是业务上不允许。
        # 与 batch_print / batch_export 同族口径保持一致（未找到时同为 400 + status=error）。
        #
        # 契约细节（R6 口径一致性的正确做法）：错误分支必须继续携带 completed，
        # 因为本仓库既有回归锁（tests/test_bug_2026_08_16_005_batch_complete_in_guards.py
        # 的 T1/T2/T4）正是通过「completed == 0」判断「单据被业务校验跳过、库存未入账」。
        # 只把 status 改成 error、同时保留 completed 与逐单跳过原因（msg），既让前端按
        # 失败处理（不再弹绿色成功并 reload），又不破坏既有消费点——两边都满足，无人需要让步。
        if completed == 0:
            if not orders:
                return jsonify({
                    'status': 'error',
                    'msg': '未找到符合条件的入库单',
                    'completed': 0,
                }), 400
            # msg 必须把每一张被跳过的**具体原因**带出去（如「入库日期晚于今天」
            # 「未入库数量…」）：既有回归锁 T1/T2 直接断言原因子串，前端也要靠它
            # 告诉用户到底为什么没生效。故此处复用与成功分支同源的 msg 构造。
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

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order/batch_revert', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_revert_in_order():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (InOrder, PurchaseOrder, StockTransaction, Warehouse,
                         _acquire_order_write_lock, _material_stock_unattributed,
                         _source_has_active_push, allow_negative_stock, api_error,
                         get_warehouse_stock_quantities, is_stock_sufficient,
                         log_operation, normalize_stock_quantity, recalculate_order_total,
                         update_purchase_order_status)
        # P2-3 收敛：批量反审与 revert_in_order 共用同一写入入口。
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta, _reverse_recorded_order_stock
        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        select_all = payload.get('select_all', False)

        if select_all:
            query, filter_err = _build_batch_in_order_select_all_query(
                payload, forced_status='completed'
            )
            if filter_err:
                return api_error(filter_err)
            total = query.count()
            if total > 500:
                return jsonify({'status': 'error',
                                'msg': f'筛选结果 {total} 条，超过单次批量 500 条上限，请加筛选条件后分批处理'}), 400
            orders = query.options(joinedload(InOrder.items)).all()
        else:
            ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
            if not ids:
                return api_error('请选择要反审的入库单')
            if len(ids) > 100:
                return jsonify({'status': 'error', 'msg': '单次批量操作不能超过 100 条，请分批处理'}), 400
            orders = InOrder.query.options(joinedload(InOrder.items)).filter(InOrder.id.in_(ids)).all()

        reverted = 0
        reverted_with_po_reservation = 0
        skipped = []
        for order in list(orders):
            # 防止列表中重复 id 触发同一单据被处理两次
            order_id = order.id
            if order.status != 'completed':
                skipped.append(order.order_no)
                continue
            # BUG-2026-10-17-012-F02：批量反审必须与单张一致，存在有效下推单据时拒绝，
            # 否则会把自动下推领料单的入库单拉回 pending，之后再也无法完成（审计 §5.2）。
            if _source_has_active_push(order_id):
                skipped.append(f'{order.order_no}(存在下游单据)')
                continue
            # 重新加锁并校验状态，避免并发批量/单据反审请求重复回退同一张入库单
            # （重复反审会重复扣减库存）
            locked, lock_ok = _acquire_order_write_lock(
                InOrder, order_id, 'completed', selectinload(InOrder.items)
            )
            if not lock_ok or locked is None:
                skipped.append(f'{order.order_no}(状态已变更)')
                db.session.rollback()
                continue
            order = locked
            if getattr(order, 'source_work_order_id', None):
                from services.work_order_sync import check_work_order_allows_execution_change
                wo_ok, wo_msg = check_work_order_allows_execution_change(order.source_work_order_id, action_label='批量反提交入库')
                if not wo_ok:
                    skipped.append(f'{order.order_no}({wo_msg})')
                    db.session.rollback()
                    continue
            # AUD-012：锁内再次复核下游单据引用，彻底消除 TOCTOU 越闸
            if _source_has_active_push(order_id):
                db.session.rollback()
                skipped.append(f'{order.order_no}(存在下游单据)')
                continue
            from services.document_return_guard import purchase_inbound_revert_check
            valid, message = purchase_inbound_revert_check(order)
            if not valid:
                skipped.append(f'{order.order_no}({message})')
                db.session.rollback()
                continue
            try:
                audit_checkpoint = stock_document_audit_checkpoint(order)
                recorded_result = _reverse_recorded_order_stock(order)
            except Exception:
                db.session.rollback()
                skipped.append(f'{order.order_no}(历史库存核验失败)')
                continue
            if recorded_result is not None and not recorded_result[0]:
                db.session.rollback()
                skipped.append(f'{order.order_no}({recorded_result[1]})')
                continue
            if recorded_result is None:
                wh_obj = None
                if (order.warehouse or '').strip():
                    wh_key = order.warehouse.strip()
                    from services.warehouse_identity import resolve_warehouse_text
                    wh_obj = resolve_warehouse_text(wh_key, strict=True)
                warehouse_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj else {}
                stock_insufficient = False
                # BUG-2026-10-17-013-F01：按物料合计校验，避免多行同物料各拿一次快照
                # 逐行通过、合计却超过单仓库存（审计 I2）。
                required_by_material = {}
                material_by_id = {}
                for _item in order.items:
                    required_by_material[_item.material_id] = (
                        required_by_material.get(_item.material_id, 0)
                        + normalize_stock_quantity(_item.quantity or 0))
                    material_by_id[_item.material_id] = _item.material
                for material_id, quantity in required_by_material.items():
                    material = material_by_id.get(material_id)
                    if wh_obj is not None:
                        stock = normalize_stock_quantity(warehouse_stock.get(material_id, 0))
                        # stock-truth:reason=仓库级聚合查不到且库存全部为历史未归属流水时回退全局总账（BUG-2026-08-18-002 登记的兼容兜底）
                        if not is_stock_sufficient(stock, quantity) and material and _material_stock_unattributed(material_id):
                            stock = normalize_stock_quantity(material.stock or 0)  # stock-truth:reason=仓库级查不到且全部为历史未归属流水时回退全局总账（BUG-2026-08-18-002 兼容兜底）
                        # stock-truth:reason=BUG-2026-08-18-002-fix：全局充足且存在未归属流水时修正流水归属后放行，全局总账仅作兜底判据
                        if not is_stock_sufficient(stock, quantity) and material:
                            global_stock = normalize_stock_quantity(material.stock or 0)  # stock-truth:reason=BUG-2026-08-18-002-fix：仅作未归属流水兜底判据，不放宽仓库级口径
                            if is_stock_sufficient(global_stock, quantity):
                                unattributed = StockTransaction.query.filter(
                                    StockTransaction.material_id == material_id,
                                    StockTransaction.warehouse_id.is_(None),
                                    db.or_(StockTransaction.location.is_(None), StockTransaction.location == ''),
                                ).count()
                                if unattributed > 0:
                                    StockTransaction.query.filter_by(
                                        reference_type='in_order', reference_id=order.id,
                                        material_id=material_id,
                                    ).filter(
                                        db.or_(StockTransaction.location.is_(None), StockTransaction.location == '')
                                    ).update({'location': order.warehouse.strip()}, synchronize_session=False)
                                    stock = global_stock
                    else:
                        # stock-truth:reason=仓库解析失败时回退全局总账（与 BUG-2026-08-17-002 同一兜底，避免有库存却被批量反提交跳过）
                        stock = normalize_stock_quantity(material.stock if material else 0)
                    if material and not allow_negative_stock() and not is_stock_sufficient(stock, quantity):
                        skipped.append(f'{order.order_no}(库存不足)')
                        stock_insufficient = True
                        break
                if stock_insufficient:
                    db.session.rollback()
                    continue
            try:
                for item in order.items:
                    if item.material:
                        # P2-3 收敛：与 revert_in_order 同一入口，原子扣减与
                        # 库位还原由入口内部完成（并发超扣防护保持不变）。
                        if recorded_result is None:
                            ok, error_msg = apply_stock_delta(
                                item.material, -(item.quantity or 0),
                                transaction_type='revert_in',
                                reference_type='in_order',
                                reference_id=order.id,
                                warehouse=order.warehouse,
                                location=order.location,
                            )
                            if not ok:
                                raise ValueError(error_msg or '库存回退失败')
                order.status = 'pending'
                recalculate_order_total(order)
                if getattr(order, 'source_work_order_id', None):
                    from services.work_order_sync import sync_work_order_execution_from_db
                    sync_work_order_execution_from_db(order.source_work_order_id)
                # BUG-2026-10-17-012-F01：反审同样要回写来源采购订单状态。
                affected_pos = {
                    item.source_purchase_order_item.purchase_order
                    for item in order.items
                    if item.source_purchase_order_item
                    and item.source_purchase_order_item.purchase_order
                }
                for po in affected_pos:
                    update_purchase_order_status(po)
                # 每张单据独立 commit，保证单点失败仅回滚自身，不影响后续单据
                stage_stock_document_snapshot(
                    order, deleting=False, operation='revert_in_order',
                    checkpoint=audit_checkpoint, reason='批量反提交入库单',
                )
                has_po_reservation = any(
                    item.source_purchase_order_item
                    and (item.source_purchase_order_item.received_quantity or 0) > 0
                    for item in order.items
                )
                db.session.commit()
                reverted += 1
                log_operation('批量反提交入库单', f'入库单：{order.order_no}', 'in_order', order.id)
                if has_po_reservation:
                    reverted_with_po_reservation += 1
            except Exception:
                db.session.rollback()
                app.logger.exception('批量反提交入库单失败: %s', order.order_no)
                skipped.append(f'{order.order_no}(操作失败)')
        msg = f'批量反审完成，共反审 {reverted} 张入库单' if reverted else '未反审任何入库单'
        if reverted_with_po_reservation:
            msg += f'（其中 {reverted_with_po_reservation} 张关联采购明细的收货预留仍由草稿占用，如需释放请删除草稿）'
        if skipped:
            msg += f'，跳过 {len(skipped)} 张：{", ".join(skipped[:10])}'
        if not orders:
            return jsonify({'status': 'error', 'msg': '未找到符合条件的入库单', 'reverted': 0, 'skipped': skipped}), 400
        return jsonify({'status': 'success', 'msg': msg, 'reverted': reverted, 'skipped': skipped})

    @app.route('/in_order/batch_print', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_print_in_order():
        from app import api_error
        from pydantic import ValidationError
        from services.lookup_input import InboundSelection
        payload = request.get_json(silent=True) if request.is_json else {'ids': request.form.getlist('ids')}
        try:
            selection = InboundSelection.model_validate(payload)
        except ValidationError:
            return api_error('入库单编号无效，请重新选择')
        ids = list(dict.fromkeys(int(i) for i in selection.ids))
        # BUG-2026-09-23-004（A-4/A-5）：本接口此前对「空选」「未找到」返回裸 jsonify
        # （HTTP 200），而同族的 batch_complete / batch_delete 走 api_error（HTTP 400）。
        # 同一类前置校验出现两种契约：前端 batchInOrderAction 恰好只看 body 不看状态码，
        # 所以暂时没暴露；但任何统一拦截器 / 网关 / 「非 2xx 即报错」的封装都会让打印与
        # 导出静默失败。此处统一为 api_error（400），与同族接口对齐。
        if not ids:
            return api_error('请选择要打印的入库单')
        if len(ids) > 100:
            return api_error('单次批量打印不能超过 100 条')
        from app import InOrder
        orders = InOrder.query.filter(InOrder.id.in_(ids)).all()
        if not orders:
            return api_error('未找到符合条件的入库单')
        if len(orders) != len(ids):
            return api_error('部分入库单已不存在，请刷新后重新选择')
        by_id = {order.id: order for order in orders}
        orders = [by_id[key] for key in ids]
        documents = [{'id': order.id, 'number': order.order_no,
                      'url': f'/in_order/{order.id}/print?format=html'} for order in orders]
        order_nos = ', '.join([o.order_no for o in orders[:5]])
        if len(orders) > 5:
            order_nos += f' 等 {len(orders)} 张'
        return jsonify({
            'status': 'success',
            'msg': f'已选择 {len(orders)} 张入库单进行打印：{order_nos}',
            'count': len(orders),
            'documents': documents,
            'redirect': f'/in_order/{orders[0].id}/print' if len(orders) == 1 else None
        })

    @app.route('/in_order/batch_export', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_export_in_order():
        from services.document_contracts import line_terms
        import io
        from openpyxl import Workbook
        from flask import send_file
        from app import api_error
        from pydantic import ValidationError
        from services.lookup_input import InboundSelection
        payload = request.get_json(silent=True) if request.is_json else {'ids': request.form.getlist('ids')}
        try:
            selection = InboundSelection.model_validate(payload)
        except ValidationError:
            return api_error('入库单编号无效，请重新选择')
        ids = [int(i) for i in selection.ids]
        # BUG-2026-09-23-004（A-4/A-5）：同 batch_print，统一走 api_error（400）契约。
        if not ids:
            return api_error('请选择要导出的入库单')
        if len(ids) > 1000:
            return api_error('单次批量导出不能超过 1000 条')
        from sqlalchemy.orm import joinedload
        from app import InOrder, InOrderItem, Material, price_dimension_enabled
        from utils import _sanitize_excel_cell
        show_price = price_dimension_enabled()
        query = db.session.query(InOrder, InOrderItem).outerjoin(
            InOrderItem, InOrderItem.in_order_id == InOrder.id,
        ).options(
            joinedload(InOrder.supplier),
            joinedload(InOrderItem.material).joinedload(Material.unit),
        ).filter(InOrder.id.in_(ids))
        amount_order = payload.get('amount_order')
        if amount_order in ('asc', 'desc'):
            amount = db.func.coalesce(InOrderItem.amount, InOrder.total_amount)
            query = query.order_by(amount.asc() if amount_order == 'asc' else amount.desc())
        rows = query.order_by(InOrder.id, InOrderItem.id).all()
        if not rows:
            return api_error('未找到符合条件的入库单')
        if amount_order not in ('asc', 'desc'):
            position = {order_id: i for i, order_id in enumerate(dict.fromkeys(ids))}
            rows.sort(key=lambda row: position[row[0].id])
        wb = Workbook()
        ws = wb.active
        ws.title = '入库单批量导出'
        ws.append(['单据编号', '日期', '业务类型', '供应商', '仓库', '物料编码', '物料名称', '规格', '合同单号', '工程名称', '单位', '数量', '单价', '金额', '状态', '备注'])
        for order, item in rows:
            _, contract_no, project_name = line_terms(item, order)
            if item is not None:
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.order_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.business_type or '采购入库',
                    order.supplier.name if order.supplier else '',
                    order.warehouse or '',
                    item.material.code if item.material else '',
                    item.material.name if item.material else '',
                    item.material.spec if item.material else '',
                    contract_no, project_name,
                    item.material.unit.name if item.material and item.material.unit else '',
                    float(item.quantity or 0),
                    float(item.price or 0) if show_price else '',
                    float(item.amount or 0) if show_price else '',
                    '已完成' if order.status == 'completed' else '草稿',
                    order.remark or ''
                ]])
            else:
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.order_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.business_type or '采购入库',
                    order.supplier.name if order.supplier else '',
                    order.warehouse or '',
                    '', '', '', '', '', '', 0, 0 if show_price else '', 0 if show_price else '',
                    '已完成' if order.status == 'completed' else '草稿',
                    order.remark or ''
                ]])
        if not show_price:
            ws.delete_cols(13, 2)
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        from datetime import datetime
        filename = f'入库单批量导出_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
        return send_file(output, download_name=filename, as_attachment=True,
                        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    @app.route('/in_order/<int:id>/preview_template')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def preview_in_order_template(id):
        from app import (InOrderPrintTemplate,
                         get_default_print_template)
        order = _load_in_order_for_print(id)
        if order.business_type == '产品入库':
            from app import price_dimension_enabled
            from services.product_receipt_print import product_receipt_pages
            return jsonify({'status': 'success', 'type': 'html', 'content': render_template(
                'product_receipt_print.html', order=order, pages=product_receipt_pages(order, show_price=price_dimension_enabled()))})
        if order.business_type == '销售退货入库':
            return jsonify({'status': 'success', 'type': 'html', 'content': _render_in_order_print(id)})
        template = get_default_print_template(InOrderPrintTemplate)

        if template and template.template_type == 'excel' and template.excel_template_path:
            return jsonify({
                'status': 'success',
                'msg': '操作完成',
                'type': 'excel',
                'template_path': template.excel_template_path
            })

        # 打印模板仅允许 Excel：无 Excel 模板时预览内置打印页
        return jsonify({'status': 'success', 'msg': '操作完成', 'type': 'html',
                        'content': render_template('print_in.html', order=order,
                                                   sales_return_sources=_in_order_sales_sources(order))})

    def _render_in_order_print(id):
        # PRINT-ROUTING-F01-P3：抽出的未装饰实现，供 /print（ptoken 免登录）复用，
        # 避免直接调用带 @login_required 的视图函数导致 ptoken 通过外层仍被内层重定向。
        from app import (InOrderPrintTemplate,
                         get_default_print_template)
        order = _load_in_order_for_print(id)
        if order.business_type == '产品入库':
            from app import price_dimension_enabled
            from services.product_receipt_print import product_receipt_pages
            return render_template('product_receipt_print.html', order=order, pages=product_receipt_pages(order, show_price=price_dimension_enabled()))
        template = get_default_print_template(InOrderPrintTemplate)
        sales_return_sources = _in_order_sales_sources(order)
        # 打印模板仅允许 Excel：历史 HTML 模板不再渲染，一律回退内置打印页
        if request.args.get('format') != 'html' and template and template.template_type == 'excel':
            return render_template('print_in_with_excel.html', order=order, template=template,
                                   sales_return_sources=sales_return_sources)
        return render_template('print_in.html', order=order, sales_return_sources=sales_return_sources)

    @app.route('/in_order/<int:id>/print_with_template')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def print_in_order_with_template(id):
        return _render_in_order_print(id)

    @app.route('/in_order/<int:id>/print')
    @print_token_or_login_required(job_type='in_order', roles=('warehouse', 'finance', 'purchase', 'production', 'sales'))  # PRINT-ROUTING-F01-P3 + BUG-2026-08-24-002 + D-08
    def print_in_order(id):
        return _render_in_order_print(id)

    @app.route('/in_order/<int:id>/print_excel')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def print_in_order_excel(id):
        """按用户选定（或默认）Excel 打印模板填充并下载；无模板时回退内置版式。"""
        from app import ExcelPrintTemplate, InOrderPrintTemplate, api_error, price_dimension_enabled
        from doc_print_excel import get_disabled_print_template_ids
        from print_display import PrintFieldError, _field_paths, _project
        from utils import resolve_print_template
        order = _load_in_order_for_print(id)
        raw_tid = (request.args.get('template_id') or '').strip()
        center_tpl = None
        if raw_tid.startswith('center:') and raw_tid[7:].isdigit():
            center_tpl = ExcelPrintTemplate.query.filter_by(
                id=int(raw_tid[7:]), target_type='document', target_code='in_order', template_type='excel'
            ).first()
        elif not raw_tid:
            disabled_ids = get_disabled_print_template_ids()
            cq = ExcelPrintTemplate.query.filter_by(
                target_type='document', target_code='in_order', template_type='excel', is_default=True
            )
            if disabled_ids:
                cq = cq.filter(~ExcelPrintTemplate.id.in_(disabled_ids))
            center_tpl = cq.order_by(ExcelPrintTemplate.updated_at.desc()).first()
        if order.business_type == '产品入库' and not raw_tid and center_tpl is None:
            from services.product_receipt_print import build_product_receipt_excel
            return send_file(build_product_receipt_excel(order, show_price=price_dimension_enabled()),
                             download_name=f'产品入库单_{order.order_no}.xlsx', as_attachment=True,
                             mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        template = center_tpl if center_tpl is not None else resolve_print_template(
            InOrderPrintTemplate, int(raw_tid) if raw_tid.isdigit() else None
        )
        if (template and not price_dimension_enabled() and
                (template.excel_template_path or '').replace('\\', '/').split('/')[-1] == 'builtin_in_order_default_v2.xlsx'):
            template = None  # 内置数量版按当前单据生成，保留用户自定义模板。
        if template and template.excel_template_path:
            import os
            from print_fill import build_filled_print_excel, template_file_abspath
            template_path = template_file_abspath(template.excel_template_path, app.static_folder)
            if template_path and os.path.exists(template_path):
                from datetime import datetime
                from flask import g
                try:
                    show_price = price_dimension_enabled()
                    print_order = order if show_price else _project(order, _field_paths('order'), {'total_amount': '', 'amount_words': ''})
                    print_items = None if show_price else [
                        _project(item, _field_paths('item'), {'price': '', 'amount': ''}) for item in order.items
                    ]
                    output = build_filled_print_excel(
                        template_path, print_order, items=print_items,
                        date_str=datetime.now().strftime('%Y-%m-%d'),
                        preserve_layout=bool(getattr(g, 'document_excel_layout', False)),
                    )
                except PrintFieldError as error:
                    return api_error(str(error), 400)
                if os.path.basename(template_path) == 'builtin_in_order_default_v2.xlsx':
                    output = _retitle_builtin_in_order_excel(output, order)
                filename = f'{template.name or _in_order_print_title(order)}_{order.order_no or id}.xlsx'
                return send_file(
                    output,
                    download_name=filename,
                    as_attachment=True,
                    mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                )
        output = _build_in_order_excel(order)
        filename = f'{_in_order_print_title(order)}_{order.order_no or id}.xlsx'
        return send_file(
            output,
            download_name=filename,
            as_attachment=True,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

    @app.route('/in_order_print_templates.json')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def in_order_print_templates_json():
        """返回可选的 Excel 打印模板列表（用于打印时选择模板）。"""
        from app import InOrderPrintTemplate
        templates = InOrderPrintTemplate.query.filter_by(template_type='excel').order_by(
            InOrderPrintTemplate.is_default.desc(), InOrderPrintTemplate.updated_at.desc()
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

    @app.route('/in_order_print_template/<int:template_id>/download')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def download_in_order_print_template(template_id):
        """下载指定打印模板的 Excel 文件。"""
        import os
        from app import InOrderPrintTemplate, api_error
        from print_fill import template_file_abspath
        template = InOrderPrintTemplate.query.get_or_404(template_id)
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

    @app.route('/in_order/<int:id>/print_direct')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def print_in_order_direct(id):
        order = _load_in_order_for_print(id)
        if order.business_type == '产品入库':
            from app import price_dimension_enabled
            from services.product_receipt_print import product_receipt_pages
            return render_template('product_receipt_print.html', order=order, pages=product_receipt_pages(order, show_price=price_dimension_enabled()))
        return render_template('print_in.html', order=order, sales_return_sources=_in_order_sales_sources(order))

    @app.route('/print_in_order_labels')
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    @login_required
    def print_in_order_labels():
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from app import InOrderItem, Material, price_dimension_enabled
        from services.material_label import material_label_qr, resolve_label_material_stocks
        show_price = price_dimension_enabled()
        ids = request.args.get('ids', '').split(',')
        item_ids = [int(item_id) for item_id in ids if item_id.strip().isdigit()]
        items = (
            InOrderItem.query.options(
                joinedload(InOrderItem.in_order),
                joinedload(InOrderItem.material).joinedload(Material.unit),
                joinedload(InOrderItem.material).joinedload(Material.category),
                joinedload(InOrderItem.material).joinedload(Material.supplier),
            ).filter(InOrderItem.id.in_(item_ids)).all()
            if item_ids else []
        )
        materials = [item.material for item in items if item.material]
        warehouse_by_material = {
            item.material.id: item.in_order.warehouse
            for item in items
            if item.material and item.in_order and item.in_order.warehouse
        }
        warehouse_param = (request.args.get('warehouse_id') or request.args.get('warehouse') or '').strip() or None
        stock_by_material = resolve_label_material_stocks(
            materials, warehouse=warehouse_param, warehouse_by_material=warehouse_by_material,
        )
        # 与 print_batch_labels 保持一致：传入 materials_data 以便前端 MATERIALS 正确初始化。
        materials_data = [
            {
                'id': m.id,
                'code': m.code or '',
                'brand': m.brand or '',
                **material_label_qr(m.code),
                'name': m.name or '',
                'spec': m.spec or '',
                'storage_location': getattr(m, 'storage_location', None) or '',
                'unit_name': m.unit.name if m.unit else '',
                'category_name': m.category.name if m.category else '',
                'stock': format_quantity(stock_by_material.get(m.id, 0.0)),
                'price': (str(m.price) if m.price else '') if show_price else '',
                'barcode': m.code or '',
                'date': datetime.now().strftime('%Y-%m-%d'),
                'supplier_name': m.supplier.name if m.supplier else '',
            }
            for m in materials
        ]
        return render_template('print_batch_labels.html', materials=materials, materials_data=materials_data,
                               show_qr_base_controls=True,
                               qr_public_base=materials_data[0]['qrcode'].split('/mobile/material?')[0] if materials_data else '')

    @app.route('/in_order_print_template')
    @login_required
    def in_order_print_template_list():
        # 全系统统一收口至唯一「打印模板中心」（显式 ?legacy=1 保留历史模板只读/兼容回退）
        if (request.args.get('legacy') or '').strip() != '1':
            from flask import redirect, url_for
            params = {'target_type': 'document', 'target_code': 'in_order'}
            if (request.args.get('embedded') or '').strip() == '1':
                params['embedded'] = '1'
            return redirect(url_for('print_templates', **params))
        from app import InOrderPrintTemplate, _print_template_query_from_args
        from utils import get_default_print_template
        query, filters, sort_by, sort_order = _print_template_query_from_args(InOrderPrintTemplate)
        templates = query.all()
        default_template = get_default_print_template(InOrderPrintTemplate)
        return render_template('in_order_print_template.html', templates=templates, filters=filters, sort_by=sort_by, sort_order=sort_order, default_template=default_template)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order_print_template/add', methods=['POST'])
    @login_required
    def add_in_order_print_template():
        from app import InOrderPrintTemplate, create_print_template
        return create_print_template(InOrderPrintTemplate, 'in_order_template')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order_print_template/<int:template_id>/set_default', methods=['POST'])
    @login_required
    @require_role('warehouse')
    def set_default_in_order_print_template(template_id):
        from app import InOrderPrintTemplate, log_audit, log_operation, set_default_print_template
        tpl = db.session.get(InOrderPrintTemplate, template_id)
        resp = set_default_print_template(InOrderPrintTemplate, template_id)
        if tpl is not None:
            log_operation('设置入库单默认打印模板', f'模板：{tpl.name}', 'in_order_print_template', tpl.id)
            log_audit('set_default_in_order_print_template', 'in_order_print_template', tpl.id, target_name=tpl.name, new_data={'is_default': True})
        return resp

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/in_order_print_template/<int:template_id>/delete', methods=['POST'])
    @login_required
    @require_role('warehouse')
    def delete_in_order_print_template(template_id):
        from app import InOrderPrintTemplate, delete_print_template, log_audit, log_operation
        tpl = db.session.get(InOrderPrintTemplate, template_id)
        tpl_name = tpl.name if tpl else str(template_id)
        resp = delete_print_template(InOrderPrintTemplate, template_id)
        if tpl is not None:
            log_operation('删除入库单打印模板', f'模板：{tpl_name}', 'in_order_print_template', template_id)
            log_audit('delete_in_order_print_template', 'in_order_print_template', template_id, target_name=tpl_name, old_data={'name': tpl_name})
        return resp

    @app.route('/in_order/<int:id>/export')
    @require_role('warehouse', 'finance', 'purchase')
    @login_required
    def export_single_in_order(id):
        from services.document_contracts import line_terms
        import io
        from openpyxl import Workbook
        from sqlalchemy.orm import joinedload, selectinload
        from app import InOrder, InOrderItem, Material, price_dimension_enabled
        from utils import _sanitize_excel_cell
        show_price = price_dimension_enabled()
        order = InOrder.query.options(
            joinedload(InOrder.supplier),
            joinedload(InOrder.customer),
            selectinload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        wb = Workbook()
        ws = wb.active
        ws.title = '入库单'
        ws.append(['单据编号', '日期', '用途', '供应商', '仓库', '物料编码', '物料名称', '规格', '合同单号', '工程名称', '单位', '数量', '单价', '金额', '备注'])
        if order.business_type in ('产品入库', '销售退货入库'):
            ws.cell(1, 16, '客户名称')
            ws.cell(1, 17, '箱体编号')
        if order.items:
            for item in order.items:
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.order_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.purpose or '',
                    order.supplier.name if order.supplier else '',
                    order.warehouse or '',
                    item.material.code if item.material else '',
                    item.material.name if item.material else '',
                    item.material.spec if item.material else '',
                    *line_terms(item, order)[1:],
                    item.material.unit.name if item.material and item.material.unit else '',
                    item.quantity or 0,
                    (item.price or 0) if show_price else '',
                    (item.amount or 0) if show_price else '',
                    order.remark or ''
                ]])
                if order.business_type in ('产品入库', '销售退货入库'):
                    ws.cell(ws.max_row, 16, _sanitize_excel_cell(order.customer.name if order.customer else ''))
                    ws.cell(ws.max_row, 17, _sanitize_excel_cell(item.box_no or ''))
        if not show_price:
            ws.delete_cols(13, 2)
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name=f'in_order_{order.order_no}.xlsx', as_attachment=True)
