# -*- coding: utf-8 -*-
"""销售送货单（6 行短版 & A4 整页 25 行版）内置模板生成与固定格分页填充引擎（2026-12-15）。

已确认业务口径：
1. 两套内置版式挂在独立编码 sales_out 下：
   - 送货单（6行短版）：6 行固定格，适配一式四联半页针打联单纸（241×140mm）；
   - 送货单（A4整页25行）：25 行固定格，适配 A4 整页工程批量出货。
2. 精确映射：
   - 客户名称 -> order.customer；NO： -> order.contract_no（合同编号）；工程名称 -> order.project_name；
   - 设备名称 -> material.name（物料名称）；型号规格 -> material.spec（规格）；箱体编号 -> box_no；
   - 制单人 -> 当前单据操作人；日期 -> YYYY年MM月DD日；复核人(陈晓辉)/送货人/收货人沿用模板文本（可在线编辑）。
3. 价格规则：
   - 保留单价、金额与大写人民币金额栏目；
   - 明细无单价/金额（空或 0）或关闭系统价格维度时，全部留空，严禁输出 0 / 0.00 / 零元整。
"""
from __future__ import annotations

import io
import re
from copy import copy
from decimal import Decimal
from types import SimpleNamespace

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins

from print_fill import _PLACEHOLDER_RE
from services.product_receipt_print import amount_in_words

DELIVERY_NOTE_BUILTIN_SPECS = (
    {
        'variant': '6rows',
        'name': '送货单（6行短版）',
        'filename': 'builtin_sales_out_6rows_v1.xlsx',
        'rows_per_page': 6,
        'is_default': True,
    },
    {
        'variant': '25rows',
        'name': '送货单（A4整页25行）',
        'filename': 'builtin_sales_out_25rows_v1.xlsx',
        'rows_per_page': 25,
        'is_default': False,
    },
)

_DEFAULT_COMPANY_CN = '广东惠电科技发展有限公司'
_DEFAULT_COMPANY_EN = 'GUANGDONG HUIDIAN SCIENCE AND TECHNOLOGY DEVELOPMENT CO.,LTD.'
_DEFAULT_COMPANY_ADDR = '地址：惠州市博罗县石湾镇永石大道科技产业园     电话：0752-6222305     传真：0752-6928988'
_DEFAULT_COPIES_NOTE = '注：  此单一式四联：  第一联：白(存根)  第二联：红(客户)  第三联：蓝(请款联)  第四联：黄(财务)'

_THIN_SIDE = Side(style='thin', color='333333')
_THIN_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)


def _format_num(val):
    """格式化数量/金额：整数去掉 .0，小数保留有效精度不强行截断 3 位小数。"""
    dec = Decimal(str(val or 0))
    if dec == dec.to_integral_value():
        return int(dec)
    return float(dec.normalize())


def _format_page_quantity(chunk) -> object:
    """按单位统计本页数量合计；单单位返回数值，跨单位按单位拼接不盲加。"""
    by_unit: dict[str, Decimal] = {}
    order_units: list[str] = []
    for item in chunk:
        mat = getattr(item, 'material', None)
        unit_obj = getattr(mat, 'unit', None) if mat is not None else getattr(item, 'unit', None)
        unit_name = (getattr(unit_obj, 'name', None) if unit_obj is not None else '') or ''
        qty = Decimal(str(getattr(item, 'quantity', 0) or 0))
        if unit_name not in by_unit:
            by_unit[unit_name] = Decimal(0)
            order_units.append(unit_name)
        by_unit[unit_name] += qty
    if not order_units:
        return ''
    if len(order_units) == 1:
        return _format_num(by_unit[order_units[0]])
    parts = []
    for u in order_units:
        num = _format_num(by_unit[u])
        parts.append(f'{num} {u}'.strip())
    return ' / '.join(parts)


def _format_cn_date(value) -> str:
    if value is None:
        return ''
    if hasattr(value, 'strftime'):
        return f'{value.year}年{value.month:02d}月{value.day:02d}日'
    text = str(value).strip()
    m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})', text)
    if m:
        return f'{m.group(1)}年{int(m.group(2)):02d}月{int(m.group(3)):02d}日'
    return text


def _resolve_order_contract_and_project(order):
    contract_no = (getattr(order, 'contract_no', None) or '').strip()
    project_name = (getattr(order, 'project_name', None) or '').strip()
    items = list(getattr(order, 'items', None) or [])
    if not contract_no and items:
        c_set = {(getattr(it, 'contract_no', None) or '').strip() for it in items}
        c_set.discard('')
        if len(c_set) == 1:
            contract_no = next(iter(c_set))
    if not project_name and items:
        p_set = {(getattr(it, 'project_name', None) or '').strip() for it in items}
        p_set.discard('')
        if len(p_set) == 1:
            project_name = next(iter(p_set))
    return contract_no, project_name


def generate_delivery_note_template(rows_per_page: int = 6) -> io.BytesIO:
    """生成标准送货单 Excel 模板（6 行短版或 A4 25 行整页版），可直接在线编辑。"""
    rows_per_page = 25 if int(rows_per_page or 6) >= 20 else 6
    wb = Workbook()
    ws = wb.active
    ws.title = '送货单'

    col_widths = [5.5, 13, 24, 22, 6.5, 9, 10, 11.5, 14]
    for idx, width in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    font_title_cn = Font(name='宋体', size=16, bold=True)
    font_title_en = Font(name='Arial', size=8.5, bold=False)
    font_addr = Font(name='宋体', size=9)
    font_doc = Font(name='宋体', size=14, bold=True)
    font_meta = Font(name='宋体', size=10)
    font_th = Font(name='宋体', size=10, bold=True)
    font_cell = Font(name='宋体', size=9.5)
    font_note = Font(name='宋体', size=8.5)
    head_fill = PatternFill(start_color='F3F4F6', end_color='F3F4F6', fill_type='solid')

    # Row 1-4：公司抬头与单据名称
    ws.merge_cells('A1:I1')
    ws['A1'] = _DEFAULT_COMPANY_CN
    ws['A1'].font = font_title_cn
    ws['A1'].alignment = Alignment(horizontal='center', vertical='center')
    ws.row_dimensions[1].height = 24

    ws.merge_cells('A2:I2')
    ws['A2'] = _DEFAULT_COMPANY_EN
    ws['A2'].font = font_title_en
    ws['A2'].alignment = Alignment(horizontal='center', vertical='center')
    ws.row_dimensions[2].height = 14

    ws.merge_cells('A3:I3')
    ws['A3'] = _DEFAULT_COMPANY_ADDR
    ws['A3'].font = font_addr
    ws['A3'].alignment = Alignment(horizontal='center', vertical='center')
    ws.row_dimensions[3].height = 16

    ws.merge_cells('A4:I4')
    ws['A4'] = '送货单'
    ws['A4'].font = font_doc
    ws['A4'].alignment = Alignment(horizontal='center', vertical='center')
    ws.row_dimensions[4].height = 22

    # Row 5-6：客户名称 / NO（合同编号）/ 工程名称
    ws.merge_cells('A5:F5')
    ws['A5'] = '客户名称：{order.customer}'
    ws['A5'].font = font_meta
    ws['A5'].alignment = Alignment(horizontal='left', vertical='center')

    ws.merge_cells('G5:I5')
    ws['G5'] = 'NO：{order.contract_no}'
    ws['G5'].font = font_meta
    ws['G5'].alignment = Alignment(horizontal='right', vertical='center')
    ws.row_dimensions[5].height = 19

    ws.merge_cells('A6:I6')
    ws['A6'] = '工程名称：{order.project_name}'
    ws['A6'].font = font_meta
    ws['A6'].alignment = Alignment(horizontal='left', vertical='center')
    ws.row_dimensions[6].height = 19

    # Row 7：明细表头
    headers = ['序号', '箱体编号', '设备名称', '型号规格', '单位', '数量', '单价', '金额', '备注']
    ws.row_dimensions[7].height = 21
    for c_idx, title in enumerate(headers, 1):
        cell = ws.cell(7, c_idx, title)
        cell.font = font_th
        cell.fill = head_fill
        cell.border = _THIN_BORDER
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

    # Row 8 .. 7 + rows_per_page：固定明细行
    item_tokens = [
        '{item.number}', '{item.box_no}', '{item.material.name}',
        '{item.material.spec}', '{item.material.unit.name}',
        '{item.quantity}', '{item.price}', '{item.amount}', '{item.remark}',
    ]
    row_h = 20 if rows_per_page == 6 else 18.5
    for i in range(rows_per_page):
        r = 8 + i
        ws.row_dimensions[r].height = row_h
        for c_idx in range(1, 10):
            if i == 0:
                val = item_tokens[c_idx - 1]
            elif c_idx == 1:
                val = i + 1
            else:
                val = ''
            cell = ws.cell(r, c_idx, val)
            cell.font = font_cell
            cell.border = _THIN_BORDER
            if c_idx in (1, 5):
                align_h = 'center'
            elif c_idx in (6, 7, 8):
                align_h = 'right'
            else:
                align_h = 'left'
            cell.alignment = Alignment(horizontal=align_h, vertical='center', wrap_text=True)

    # 合计行
    sum_row = 8 + rows_per_page
    ws.row_dimensions[sum_row].height = 20
    ws.merge_cells(start_row=sum_row, start_column=1, end_row=sum_row, end_column=5)
    ws.cell(sum_row, 1, '合计：').font = font_th
    ws.cell(sum_row, 1).alignment = Alignment(horizontal='center', vertical='center')
    ws.cell(sum_row, 6, '{total_quantity}').font = font_th
    ws.cell(sum_row, 6).alignment = Alignment(horizontal='right', vertical='center')
    ws.cell(sum_row, 8, '{total_amount}').font = font_th
    ws.cell(sum_row, 8).alignment = Alignment(horizontal='right', vertical='center')
    for c_idx in range(1, 10):
        ws.cell(sum_row, c_idx).border = _THIN_BORDER

    # 大写人民币金额行
    words_row = sum_row + 1
    ws.row_dimensions[words_row].height = 20
    ws.merge_cells(start_row=words_row, start_column=1, end_row=words_row, end_column=9)
    ws.cell(words_row, 1, '大写人民币金额：{order.amount_words}').font = font_meta
    ws.cell(words_row, 1).alignment = Alignment(horizontal='left', vertical='center')
    for c_idx in range(1, 10):
        ws.cell(words_row, c_idx).border = _THIN_BORDER

    # 一式四联说明行
    note_row = words_row + 1
    ws.row_dimensions[note_row].height = 17
    ws.merge_cells(start_row=note_row, start_column=1, end_row=note_row, end_column=9)
    ws.cell(note_row, 1, _DEFAULT_COPIES_NOTE).font = font_note
    ws.cell(note_row, 1).alignment = Alignment(horizontal='left', vertical='center')

    # 落款签字行
    sign_row = note_row + 1
    ws.row_dimensions[sign_row].height = 20
    ws.merge_cells(start_row=sign_row, start_column=1, end_row=sign_row, end_column=9)
    ws.cell(
        sign_row, 1,
        '制单人：{order.operator.username}     复核人：陈晓辉     送货人：           收货人：             日期：{order.date_cn}',
    ).font = font_meta
    ws.cell(sign_row, 1).alignment = Alignment(horizontal='left', vertical='center')

    ws.print_area = f'A1:I{sign_row}'
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 1
    ws.page_margins = PageMargins(left=0.25, right=0.25, top=0.25, bottom=0.25)
    if rows_per_page == 6:
        # 半页针打四联单（241mm × 140mm）
        ws.page_setup.paperWidth = '241mm'
        ws.page_setup.paperHeight = '140mm'
        ws.page_setup.orientation = 'portrait'
    else:
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.orientation = 'portrait'

    out = io.BytesIO()
    wb.save(out)
    wb.close()
    out.seek(0)
    return out


def _detect_fixed_detail_block(ws):
    """定位模板中的明细首行及固定槽位数（支持 6 行、25 行及在线编辑微调后的固定行数）。"""
    max_row = ws.max_row or 1
    max_col = ws.max_column or 9
    detail_row = None
    col_templates: dict[int, str] = {}
    for r in range(1, max_row + 1):
        row_tokens = {}
        for c in range(1, max_col + 1):
            val = ws.cell(r, c).value
            if isinstance(val, str) and '{item.' in val:
                row_tokens[c] = val
        if row_tokens:
            detail_row = r
            col_templates = row_tokens
            break
    if detail_row is None:
        return None, 0, {}

    # 向下探测连续的固定明细行，直到碰到合计/合并汇总行/表尾占位符为止
    merged_rows = set()
    for rng in ws.merged_cells.ranges:
        if rng.min_row > detail_row:
            for mr in range(rng.min_row, rng.max_row + 1):
                merged_rows.add(mr)

    slots = 1
    for r in range(detail_row + 1, max_row + 1):
        if r in merged_rows:
            break
        texts = [str(ws.cell(r, c).value or '').strip() for c in range(1, max_col + 1)]
        joined = ''.join(texts)
        if any(k in joined for k in ('合计', '大写', '{total_', '{order.', '制单', '注：')):
            break
        # 仅含空值、纯序号数字、或 {item.} 占位符的行视为固定明细槽位
        non_empty = [(c, t) for c, t in enumerate(texts, 1) if t]
        if not non_empty:
            slots += 1
            continue
        if all((c == 1 and t.isdigit()) or ('{item.' in t) for c, t in non_empty):
            slots += 1
            continue
        break
    return detail_row, max(slots, 1), col_templates


def _resolve_token_value(token: str, order_ctx: dict, item_ctx: dict | None) -> object:
    if token in order_ctx:
        return order_ctx[token]
    if item_ctx is not None and token in item_ctx:
        return item_ctx[token]
    return ''


def _replace_cell_template(template_str: str, order_ctx: dict, item_ctx: dict | None):
    m_full = re.fullmatch(r'\{([a-zA-Z0-9_.]+)\}', template_str.strip())
    if m_full:
        return _resolve_token_value(m_full.group(1), order_ctx, item_ctx)

    def _sub(match):
        val = _resolve_token_value(match.group(1), order_ctx, item_ctx)
        return '' if val is None else str(val)

    return _PLACEHOLDER_RE.sub(_sub, template_str)


def fill_delivery_note_excel(template_path: str, order, box_numbers=None, show_price: bool = True) -> io.BytesIO:
    """按用户选定送货单 Excel 模板填充数据并自动按固定行数分页。"""
    wb = load_workbook(template_path)
    base_ws = wb.active
    detail_row, rows_per_page, col_templates = _detect_fixed_detail_block(base_ws)
    if detail_row is None:
        # 兼容非固定格自定义模板：回退通用填充器
        wb.close()
        from datetime import datetime
        from print_fill import build_filled_print_excel
        return build_filled_print_excel(template_path, order, date_str=datetime.now().strftime('%Y-%m-%d'), preserve_layout=True)

    box_map = box_numbers or {}
    raw_items = sorted(list(getattr(order, 'items', None) or []), key=lambda it: getattr(it, 'id', 0) or 0)
    pages_items = [raw_items[i:i + rows_per_page] for i in range(0, max(len(raw_items), 1), rows_per_page)]

    sheets = [base_ws]
    for _ in pages_items[1:]:
        sheets.append(wb.copy_worksheet(base_ws))

    contract_no, project_name = _resolve_order_contract_and_project(order)
    customer_name = getattr(order, 'customer', None)
    if hasattr(customer_name, 'name'):
        customer_name = customer_name.name
    customer_name = (customer_name or '').strip()
    operator_obj = getattr(order, 'operator', None)
    operator_name = (getattr(operator_obj, 'username', None) or '') if operator_obj else ''
    order_date = getattr(order, 'date', None)
    date_iso = order_date.isoformat() if hasattr(order_date, 'isoformat') else str(order_date or '')
    date_cn = _format_cn_date(order_date)

    for page_idx, (ws, chunk) in enumerate(zip(sheets, pages_items), 1):
        ws.title = f'送货单-{page_idx}' if len(sheets) > 1 else '送货单'
        offset = (page_idx - 1) * rows_per_page

        # 计算本页有效金额：未输单价(0/空)或关价开关时全部留空，绝不印 0 或 零元整
        page_amount = Decimal(0)
        has_positive_amount = False
        if show_price:
            for it in chunk:
                amt = Decimal(str(getattr(it, 'amount', 0) or 0))
                if amt == 0:
                    qty_d = Decimal(str(getattr(it, 'quantity', 0) or 0))
                    prc_d = Decimal(str(getattr(it, 'price', 0) or 0))
                    if prc_d > 0 and qty_d > 0:
                        amt = qty_d * prc_d
                if amt > 0:
                    page_amount += amt
                    has_positive_amount = True

        total_qty_val = _format_page_quantity(chunk) if chunk else ''
        total_amount_val = float(page_amount.quantize(Decimal('0.01'))) if (show_price and has_positive_amount) else ''
        amount_words_val = amount_in_words(page_amount) if (show_price and has_positive_amount) else ''

        order_ctx = {
            'order.order_no': getattr(order, 'order_no', '') or '',
            'order.customer': customer_name,
            'order.customer.name': customer_name,
            'order.customer_name': customer_name,
            'order.contract_no': contract_no,
            'order.project_name': project_name,
            'order.warehouse': getattr(order, 'warehouse', '') or '',
            'order.remark': getattr(order, 'remark', '') or '',
            'order.operator.username': operator_name,
            'order.operator_name': operator_name,
            'order.date': date_iso,
            'order.date_cn': date_cn,
            'order.amount_words': amount_words_val,
            'order.total_amount': total_amount_val,
            'total_quantity': total_qty_val,
            'total_amount': total_amount_val,
            'print_date': date_iso,
            'today': date_iso,
        }

        # 1) 填充非明细区的所有订单/表尾占位符
        detail_end = detail_row + rows_per_page - 1
        max_col = ws.max_column or 9
        for r in range(1, (ws.max_row or 1) + 1):
            if detail_row <= r <= detail_end:
                continue
            for c in range(1, max_col + 1):
                cell = ws.cell(r, c)
                if isinstance(cell.value, str) and _PLACEHOLDER_RE.search(cell.value):
                    cell.value = _replace_cell_template(cell.value, order_ctx, None)

        # 2) 填充固定明细槽位（始终维持 rows_per_page 行，保留边框与空行序号）
        for slot in range(rows_per_page):
            r = detail_row + slot
            seq_no = offset + slot + 1
            if slot < len(chunk):
                it = chunk[slot]
                mat = getattr(it, 'material', None)
                unit_obj = getattr(mat, 'unit', None) if mat else getattr(it, 'unit', None)
                mat_name = (getattr(it, 'equipment_name', None) or (getattr(mat, 'name', '') if mat else '')) or ''
                mat_spec = (getattr(it, 'equipment_spec', None) or (getattr(mat, 'spec', '') if mat else '')) or ''
                mat_code = (getattr(mat, 'code', '') if mat else '') or ''
                unit_name = (getattr(unit_obj, 'name', '') if unit_obj else '') or ''
                box_no = box_map.get(getattr(it, 'id', None), '') or (getattr(it, 'box_no', '') or '')

                qty_val = _format_num(getattr(it, 'quantity', 0))
                raw_price = Decimal(str(getattr(it, 'price', 0) or 0))
                raw_amount = Decimal(str(getattr(it, 'amount', 0) or 0))
                if raw_amount == 0 and raw_price > 0:
                    raw_amount = Decimal(str(getattr(it, 'quantity', 0) or 0)) * raw_price
                price_val = _format_num(raw_price) if (show_price and raw_price > 0) else ''
                amount_val = float(raw_amount.quantize(Decimal('0.01'))) if (show_price and raw_amount > 0) else ''

                item_ctx = {
                    'item.number': seq_no,
                    'item.seq': seq_no,
                    'item.sequence': seq_no,
                    'item.box_no': box_no,
                    'item.material.code': mat_code,
                    'item.material.name': mat_name,
                    'item.name': mat_name,
                    'item.material.spec': mat_spec,
                    'item.spec': mat_spec,
                    'item.material.unit.name': unit_name,
                    'item.unit': unit_name,
                    'item.unit.name': unit_name,
                    'item.quantity': qty_val,
                    'item.price': price_val,
                    'item.amount': amount_val,
                    'item.contract_no': getattr(it, 'contract_no', '') or contract_no,
                    'item.project_name': getattr(it, 'project_name', '') or project_name,
                    'item.remark': getattr(it, 'remark', '') or '',
                }
                for c_idx, tpl_str in col_templates.items():
                    cell = ws.cell(r, c_idx)
                    val = _replace_cell_template(tpl_str, order_ctx, item_ctx)
                    cell.value = val
                    if isinstance(val, str) and c_idx in (2, 3, 4, 5, 9):
                        cell.data_type = 's'
            else:
                # 空槽位：保持序号（若模板第 1 列是序号）并清空其余列，不残留占位符
                for c_idx in col_templates:
                    cell = ws.cell(r, c_idx)
                    cell.value = seq_no if c_idx == 1 else ''

        if len(sheets) > 1:
            ws.oddFooter.center.text = f'第 {page_idx} / {len(sheets)} 页'

    out = io.BytesIO()
    wb.save(out)
    wb.close()
    out.seek(0)
    return out
