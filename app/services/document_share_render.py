"""入出库单分享文件渲染。只返回内存文件，不查询单据或触发发送。"""
import io
from datetime import date, datetime

from services.document_watch import _share_pdf_status_label
from utils import format_quantity


def _share_pdf_font_name():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    font_name = 'STSong-Light'
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(font_name))
    return font_name


def _share_pdf_text(value, default='-'):
    if value is None:
        return default
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d %H:%M')
    if isinstance(value, date):
        return value.strftime('%Y-%m-%d')
    text = str(value).strip()
    return text if text else default


def _share_pdf_money(value):
    try:
        return f'¥{float(value or 0):.2f}'
    except (TypeError, ValueError):
        return '¥0.00'


def _share_pdf_qty(value):
    return format_quantity(value, min_decimals=2) or '0.00'


def _share_pdf_paragraph(value, style):
    from xml.sax.saxutils import escape
    from reportlab.platypus import Paragraph

    return Paragraph(escape(_share_pdf_text(value)), style)


def _share_quantity_summary(items):
    from services.report_quantity_units import format_quantities

    quantities = {}
    for item in items:
        unit = item.material.unit if item.material else None
        name = (unit.name if unit else None) or '未设单位'
        quantities[name] = quantities.get(name, 0) + (item.quantity or 0)
    if len(quantities) > 1:
        return format_quantities(quantities)
    return _share_pdf_qty(next(iter(quantities.values()), 0))


def _render_order_pdf(order, module_key, *, order_labels, price_dimension_enabled):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Spacer, Table, TableStyle

    font_name = _share_pdf_font_name()
    output = io.BytesIO()
    doc = SimpleDocTemplate(
        output,
        pagesize=landscape(A4),
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title=f'{_share_pdf_text(order.order_no)} PDF'
    )

    base = ParagraphStyle('ShareBase', fontName=font_name, fontSize=9, leading=12)
    small = ParagraphStyle('ShareSmall', parent=base, fontSize=8, leading=10)
    title_style = ParagraphStyle(
        'ShareTitle',
        parent=base,
        fontSize=18,
        leading=24,
        alignment=TA_CENTER,
        textColor=colors.HexColor('#1f2937'),
        spaceAfter=8
    )
    section_style = ParagraphStyle(
        'ShareSection',
        parent=base,
        fontSize=11,
        leading=15,
        textColor=colors.HexColor('#111827'),
        spaceBefore=6,
        spaceAfter=5
    )
    right = ParagraphStyle('ShareRight', parent=base, alignment=TA_RIGHT)

    is_in_order = module_key == 'in_order'
    document_name, detail_title, party_label, party_value, date_label = order_labels(order, module_key)
    order_title = document_name + '：' + _share_pdf_text(order.order_no)
    business_label = '用途' if is_in_order else '业务类型'
    business_value = order.purpose if is_in_order else (order.business_type or order.purpose)
    show_price = price_dimension_enabled()
    total_amount = sum((item.amount or 0) for item in order.items) if show_price else None

    story = [
        _share_pdf_paragraph(order_title, title_style),
        _share_pdf_paragraph(f'状态：{_share_pdf_status_label(order.status)}', right),
        Spacer(1, 4)
    ]

    summary = ('总金额', _share_pdf_money(total_amount)) if show_price else ('明细行数', str(len(order.items)))
    info_rows = [
        ('单据编号', order.order_no, date_label, order.date, party_label, party_value),
        (business_label, business_value, '仓库', order.warehouse, '操作人', order.operator.username if order.operator else '-'),
        (*summary, '备注', order.remark, '创建时间', order.created_at),
    ]
    info_data = []
    for row in info_rows:
        info_data.append([
            _share_pdf_paragraph(row[0], small),
            _share_pdf_paragraph(row[1], base),
            _share_pdf_paragraph(row[2], small),
            _share_pdf_paragraph(row[3], base),
            _share_pdf_paragraph(row[4], small),
            _share_pdf_paragraph(row[5], base),
        ])

    info_table = Table(info_data, colWidths=[22 * mm, 52 * mm, 22 * mm, 52 * mm, 22 * mm, 52 * mm])
    info_table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_name),
        ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#d1d5db')),
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('BACKGROUND', (0, 0), (0, -1), colors.HexColor('#f3f4f6')),
        ('BACKGROUND', (2, 0), (2, -1), colors.HexColor('#f3f4f6')),
        ('BACKGROUND', (4, 0), (4, -1), colors.HexColor('#f3f4f6')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))

    story.extend([
        _share_pdf_paragraph('单据信息', section_style),
        info_table,
        Spacer(1, 8),
        _share_pdf_paragraph(detail_title, section_style),
    ])

    headers = ['序', '物料编码', '物料名称', '规格', '单位', '当前库存', '数量']
    if show_price:
        headers.extend(['单价', '金额'])
    detail_data = [[_share_pdf_paragraph(label, base) for label in headers]]
    for index, item in enumerate(order.items, 1):
        material = item.material
        unit_name = material.unit.name if material and material.unit else '-'
        detail_data.append([
            _share_pdf_paragraph(index, base),
            _share_pdf_paragraph(material.code if material else '-', base),
            _share_pdf_paragraph(material.name if material else '-', base),
            _share_pdf_paragraph(material.spec if material else '-', base),
            _share_pdf_paragraph(unit_name, base),
            _share_pdf_paragraph(_share_pdf_qty(material.stock if material else 0), base),
            _share_pdf_paragraph(_share_pdf_qty(item.quantity), base),
        ])
        if show_price:
            detail_data[-1].extend([
                _share_pdf_paragraph(_share_pdf_money(item.price), base),
                _share_pdf_paragraph(_share_pdf_money(item.amount), base),
            ])
    if not order.items:
        detail_data.append([_share_pdf_paragraph('暂无明细', base)] + [''] * (len(headers) - 1))
    summary_text = '合计  ' + _share_quantity_summary(order.items)
    detail_data.append([_share_pdf_paragraph(summary_text, base)] + [''] * 6)
    if show_price:
        detail_data[-1].extend(['', _share_pdf_paragraph(_share_pdf_money(total_amount), base)])

    detail_table = Table(
        detail_data,
        colWidths=[10 * mm, 26 * mm, 48 * mm, 42 * mm, 16 * mm, 25 * mm, 22 * mm, 24 * mm, 26 * mm][:len(headers)],
        repeatRows=1
    )
    last_row = len(detail_data) - 1
    detail_table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), font_name),
        ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#d1d5db')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#eef2ff')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#111827')),
        ('BACKGROUND', (0, last_row), (-1, last_row), colors.HexColor('#fff7ed')),
        ('SPAN', (0, last_row), (6, last_row)),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (0, 0), (0, -1), 'CENTER'),
        ('ALIGN', (5, 1), (-1, -1), 'RIGHT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 5),
        ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    if not order.items:
        detail_table.setStyle(TableStyle([('SPAN', (0, 1), (-1, 1)), ('ALIGN', (0, 1), (-1, 1), 'CENTER')]))
    story.append(detail_table)

    doc.build(story)
    output.seek(0)
    filename = f'{_share_pdf_text(order.order_no, "document")}.pdf'
    return output, filename


def _image_text_width(draw, text, font):
    try:
        box = draw.textbbox((0, 0), str(text), font=font)
        return box[2] - box[0]
    except Exception:
        return len(str(text)) * 10


def _fit_image_text(draw, text, font, width):
    text = _share_pdf_text(text)
    if _image_text_width(draw, text, font) <= width:
        return text
    ellipsis = '...'
    result = ''
    for ch in text:
        if _image_text_width(draw, result + ch + ellipsis, font) > width:
            break
        result += ch
    return (result or text[:1]) + ellipsis


def _wrap_image_text(draw, text, font, width, max_lines=2):
    text = _share_pdf_text(text)
    lines = []
    current = ''
    for ch in text:
        if _image_text_width(draw, current + ch, font) <= width:
            current += ch
            continue
        lines.append(current)
        current = ch
        if len(lines) >= max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
    if len(lines) == max_lines and ''.join(lines) != text:
        lines[-1] = _fit_image_text(draw, lines[-1], font, width)
    return lines or ['-']


def _draw_wrapped_text(draw, xy, lines, font, fill, line_height):
    x, y = xy
    for index, line in enumerate(lines):
        draw.text((x, y + index * line_height), line, font=font, fill=fill)


def _render_order_image(order, module_key, *, order_labels, price_dimension_enabled, _share_image_font):
    from PIL import Image, ImageDraw

    width = 1200
    margin = 56
    content_width = width - margin * 2
    title_font = _share_image_font(34, bold=True)
    section_font = _share_image_font(22, bold=True)
    label_font = _share_image_font(18)
    value_font = _share_image_font(20, bold=True)
    small_font = _share_image_font(17)
    table_font = _share_image_font(18)
    table_bold = _share_image_font(18, bold=True)
    amount_font = _share_image_font(19, bold=True)

    probe = Image.new('RGB', (width, 200), 'white')
    draw = ImageDraw.Draw(probe)

    is_in_order = module_key == 'in_order'
    document_name, detail_title, party_label, party_value, date_label = order_labels(order, module_key)
    title = document_name + '：' + _share_pdf_text(order.order_no)
    business_label = '用途' if is_in_order else '业务类型'
    business_value = order.purpose if is_in_order else (order.business_type or order.purpose)
    show_price = price_dimension_enabled()
    total_amount = sum((item.amount or 0) for item in order.items) if show_price else None

    col_widths = ([48, 118, 210, 214, 66, 110, 92, 110, 120] if show_price
                  else [48, 168, 300, 304, 66, 110, 92])
    headers = ['序', '物料编码', '物料名称', '规格', '单位', '当前库存', '数量']
    if show_price:
        headers.extend(['单价', '金额'])
    line_height = 24
    rows = []
    for index, item in enumerate(order.items, 1):
        material = item.material
        unit_name = material.unit.name if material and material.unit else '-'
        raw_values = [
            index,
            material.code if material else '-',
            material.name if material else '-',
            material.spec if material else '-',
            unit_name,
            _share_pdf_qty(material.stock if material else 0),
            _share_pdf_qty(item.quantity),
        ]
        if show_price:
            raw_values.extend([_share_pdf_money(item.price), _share_pdf_money(item.amount)])
        wrapped = []
        for col_index, value in enumerate(raw_values):
            available = col_widths[col_index] - 16
            max_lines = 2 if col_index in (2, 3) else 1
            # 单位及数值列须保留完整文本，长数量或金额按实际绘制字体换行。
            if col_index >= 4:
                max_lines = max(1, len(str(value)))
            font = amount_font if col_index == 8 else table_font
            wrapped.append(_wrap_image_text(draw, value, font, available, max_lines=max_lines))
        row_height = max(54, 18 + max(len(lines) for lines in wrapped) * line_height)
        rows.append((wrapped, row_height))
    if not rows:
        rows.append(([['暂无明细']] + [['']] * (len(headers) - 1), 58))

    header_height = 118
    info_height = 210
    summary_text = '合计  ' + _share_quantity_summary(order.items)
    summary_lines = _wrap_image_text(draw, summary_text, table_bold, sum(col_widths[:7]) - 32,
                                     max_lines=len(summary_text))
    summary_height = max(58, 30 + len(summary_lines) * line_height)
    table_height = 58 + 52 + sum(row[1] for row in rows) + summary_height
    footer_height = 54
    height = margin + header_height + 28 + info_height + 28 + table_height + footer_height

    image = Image.new('RGB', (width, height), '#f6f8fb')
    draw = ImageDraw.Draw(image)

    def rounded_box(x0, y0, x1, y1, fill, outline=None, radius=18, width_line=1):
        draw.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=fill, outline=outline, width=width_line)

    y = margin
    rounded_box(margin, y, width - margin, y + header_height, '#4338ca', radius=22)
    draw.text((margin + 28, y + 24), title, font=title_font, fill='white')
    status_text = _share_pdf_status_label(order.status)
    status_w = _image_text_width(draw, status_text, value_font) + 34
    draw.rounded_rectangle((width - margin - status_w - 28, y + 28, width - margin - 28, y + 64), radius=18, fill='#dcfce7')
    draw.text((width - margin - status_w - 11, y + 33), status_text, font=value_font, fill='#166534')
    meta = f'{date_label}：{_share_pdf_text(order.date)}    {party_label}：{_share_pdf_text(party_value)}    操作人：{_share_pdf_text(order.operator.username if order.operator else "-")}'
    draw.text((margin + 30, y + 78), _fit_image_text(draw, meta, label_font, content_width - 60), font=label_font, fill='#e0e7ff')
    y += header_height + 28

    rounded_box(margin, y, width - margin, y + info_height, 'white', '#dbe3ef', radius=18)
    draw.text((margin + 28, y + 22), '单据信息', font=section_font, fill='#111827')
    info = [
        ('单据编号', order.order_no),
        (date_label, order.date),
        (party_label, party_value),
        (business_label, business_value),
        ('仓库', order.warehouse),
        ('操作人', order.operator.username if order.operator else '-'),
        ('总金额', _share_pdf_money(total_amount)) if show_price else ('明细行数', str(len(order.items))),
        ('备注', order.remark),
        ('创建时间', order.created_at),
    ]
    grid_top = y + 68
    cell_w = content_width / 3
    for idx, (label, value) in enumerate(info):
        row = idx // 3
        col = idx % 3
        x = margin + 28 + int(col * cell_w)
        yy = grid_top + row * 44
        draw.text((x, yy), label, font=small_font, fill='#64748b')
        value_color = '#dc2626' if label == '总金额' else '#111827'
        draw.text((x, yy + 21), _fit_image_text(draw, value, value_font, int(cell_w) - 34), font=value_font, fill=value_color)
    y += info_height + 28

    rounded_box(margin, y, width - margin, y + table_height, 'white', '#dbe3ef', radius=18)
    draw.text((margin + 28, y + 18), f'{detail_title}  共 {len(order.items)} 项', font=section_font, fill='#111827')
    table_x = margin
    table_y = y + 58
    table_w = sum(col_widths)
    draw.rectangle((table_x, table_y, table_x + table_w, table_y + 52), fill='#eef2ff', outline='#c7d2fe')
    x = table_x
    for idx, header in enumerate(headers):
        draw.text((x + 8, table_y + 15), header, font=table_bold, fill='#1f2937')
        draw.line((x, table_y, x, table_y + table_height - 58), fill='#dbe3ef')
        x += col_widths[idx]
    draw.line((table_x + table_w, table_y, table_x + table_w, y + table_height - 1), fill='#dbe3ef')

    row_y = table_y + 52
    for row_index, (wrapped, row_height) in enumerate(rows):
        fill = '#ffffff' if row_index % 2 == 0 else '#f8fafc'
        draw.rectangle((table_x, row_y, table_x + table_w, row_y + row_height), fill=fill, outline='#e5e7eb')
        x = table_x
        for col_index, lines in enumerate(wrapped):
            font = amount_font if col_index == 8 else table_font
            color = '#dc2626' if col_index == 8 else '#111827'
            text_x = x + 8
            if col_index in (0, 5, 6, 7, 8):
                widest = max((_image_text_width(draw, line, font) for line in lines), default=0)
                text_x = x + col_widths[col_index] - 8 - widest
            _draw_wrapped_text(draw, (text_x, row_y + 13), lines, font, color, line_height)
            x += col_widths[col_index]
        row_y += row_height

    draw.rectangle((table_x, row_y, table_x + table_w, row_y + summary_height), fill='#fff7ed', outline='#fdba74')
    for i, text in enumerate(summary_lines):
        qty_x = table_x + sum(col_widths[:7]) - 8 - _image_text_width(draw, text, table_bold)
        draw.text((qty_x, row_y + 18 + i * line_height), text, font=table_bold, fill='#111827')
    if show_price:
        amount_text = _share_pdf_money(total_amount)
        amount_x = table_x + table_w - 8 - _image_text_width(draw, amount_text, amount_font)
        draw.text((amount_x, row_y + 18), amount_text, font=amount_font, fill='#dc2626')
    y += table_height + 18

    footer = f'生成时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}    仓库管理系统'
    draw.text((margin, y), footer, font=small_font, fill='#94a3b8')

    output = io.BytesIO()
    image.save(output, format='PNG', optimize=True)
    output.seek(0)
    filename = f'{_share_pdf_text(order.order_no, "document")}.png'
    return output, filename
