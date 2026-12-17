"""Shared spreadsheet cell formatting and print-area interpretation."""
import math
import re
from datetime import date, datetime

from openpyxl.styles.numbers import is_date_format
from openpyxl.utils import range_boundaries


_GRID_COLOR_RE = re.compile(r'^[0-9A-Fa-f]{6}$')


def _color_to_hex(color):
    """openpyxl Color → '#RRGGBB'；theme/indexed/非法值返回 None。"""
    if color is None or getattr(color, 'type', None) != 'rgb':
        return None
    rgb = color.rgb
    if not isinstance(rgb, str):
        return None
    if len(rgb) == 8:
        rgb = rgb[2:]
    if not _GRID_COLOR_RE.match(rgb):
        return None
    return '#' + rgb.upper()


def _number(value, default=0, minimum=0, maximum=1000):
    try:
        result = float(value)
        return min(maximum, max(minimum, result)) if math.isfinite(result) else default
    except (ValueError, TypeError):
        return default


def _cell_css(cell):
    font, alignment = cell.font, cell.alignment
    # Font names are data from uploaded workbooks; allow names, never CSS syntax.
    font_name = re.sub(r'[^\w \-]', '', str(font.name or 'Arial'))[:80]
    parts = ['font-family:"%s",Arial,"Microsoft YaHei",sans-serif' % font_name,
             'font-size:%gpt' % _number(font.sz, 11, 6, 72),
             'font-weight:' + ('bold' if font.bold else 'normal'),
             'font-style:' + ('italic' if font.italic else 'normal')]
    if font.underline:
        parts.append('text-decoration:underline')
    for prop, color in (('color', font.color),
                        ('background-color', cell.fill.fgColor if cell.fill.patternType == 'solid' else None)):
        value = _color_to_hex(color)
        if value:
            parts.append('%s:%s' % (prop, value))
    horizontal = alignment.horizontal
    if horizontal not in ('left', 'center', 'right', 'justify'):
        horizontal = 'right' if isinstance(cell.value, (int, float)) else 'left'
    parts.append('text-align:' + horizontal)
    parts.append('vertical-align:' + {'center': 'middle', 'top': 'top', 'bottom': 'bottom'}.get(alignment.vertical, 'middle'))
    parts.append('--excel-vertical-align:' + {'top': 'flex-start', 'bottom': 'flex-end'}.get(alignment.vertical, 'center'))
    parts.append('white-space:' + ('pre-wrap' if alignment.wrap_text else 'pre'))
    for edge in ('top', 'bottom', 'left', 'right'):
        side = getattr(cell.border, edge)
        if side is not None and side.style:
            style = 'dashed' if 'dash' in side.style.lower() else ('dotted' if side.style == 'dotted' else 'solid')
            width = 2 if side.style in ('medium', 'thick', 'double') else 1
            parts.append('border-%s:%dpx %s %s' % (edge, width, style, _color_to_hex(side.color) or '#333333'))
    return ';'.join(parts)


def _display_value(cell):
    value = cell.value
    if value is None:
        return ''
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=' ') if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, bool):
        return '是' if value else '否'
    if not isinstance(value, (int, float)):
        return str(value)
    if not math.isfinite(value):
        raise ValueError('模板数据包含无效数值，无法打印')
    fmt = cell.number_format or 'General'
    if fmt in ('General', '@'):
        # Excel General displays at most 15 significant digits, hiding binary tails.
        return format(value, '.15g') if isinstance(value, float) else str(value)
    if is_date_format(fmt):
        raise ValueError('模板日期格式与数值数据不匹配，请修正模板')
    section = fmt.split(';')[1 if value < 0 and ';' in fmt else 0]
    section = re.sub(r'\[[^]]*\]', '', section)
    decimals = re.search(r'\.([0#]+)', section)
    if not re.search(r'[0#]', section) or re.search(r'[Ee][+-]|[?]|/', section):
        raise ValueError('模板包含浏览器暂不支持的数字格式，请使用 Excel 模板文件打印')
    number = value * (100 if '%' in section else 1)
    digits = len(decimals.group(1)) if decimals else 0
    rendered = format(abs(number) if '(' in section and value < 0 else number,
                      (',' if ',' in section else '') + '.' + str(digits) + 'f')
    if value < 0 and '(' in section:
        rendered = '(' + rendered + ')'
    if '%' in section:
        rendered += '%'
    if '¥' in section or '￥' in section:
        rendered = '¥' + rendered
    elif '$' in section:
        rendered = '$' + rendered
    return rendered


def _print_bounds(sheet):
    # openpyxl 3.0 returns a list, 3.1 returns a sheet-qualified string.
    area = sheet.print_area
    if not area:
        return []
    refs = re.findall(r'\$?[A-Z]+\$?\d+:\$?[A-Z]+\$?\d+', str(area))
    if not refs:
        raise ValueError('模板打印区域无法识别，请检查模板')
    return [range_boundaries(ref) for ref in refs]
