# -*- coding: utf-8 -*-
"""Excel 打印模板填充引擎（PRINT-TEMPLATE-F01）。

打印模板仅允许 Excel：用户上传带 `{占位符}` 的 .xlsx 模板，打印时选择模板后，
本模块把单据数据填充进模板并生成可下载的 .xlsx。

支持的占位符：
- 单据级：{order.order_no}、{order.date}、{order.supplier.name}、
  {order.supplier.contact}、{order.supplier.phone}、{order.supplier.address}、
  {order.customer}、{order.purpose}、{order.remark}、{order.picker}、
  {order.operator.username}、{total_quantity}、{total_amount}、{print_date}
- 明细级：{item.material.code}、{item.material.name}、{item.material.spec}、
  {item.material.brand}、{item.material.unit.name}、{item.quantity}、
  {item.price}、{item.amount}、{item.contract_no}、{item.project_name}、
  {item.remark}
- 图片级（PRINT-TEMPLATE-F04，标签/单据条码）：
  {img_barcode:item.barcode}、{img_qrcode:item.code}、{img_barcode:order.order_no}
  ——单元格内容恰好是图片占位符时，填充为 600DPI 条码/二维码 PNG 图片；
  数据为空或图片生成失败时回退为数据文本，绝不输出占位符原文

模板内第一处含 `{item.` 的行视为"明细模板行"，其下方到首个含订单级占位符
（如 {total_*} / {order.} / {print_date}）之前的行为"示例数据行"。填充时按实际
明细条数在明细块上复制/删除行，并从明细模板行复制样式与会合计性保证版式一致。
"""
from __future__ import annotations

import io
import os
import re
import zipfile
from copy import copy, deepcopy
from datetime import datetime

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from print_display import PrintFieldError, _PrintFields, _field_paths, _project
from services.excel_cell_presentation import _color_to_hex, _print_bounds
from services.print_report_values import _report_print_quantity

_PLACEHOLDER_RE = re.compile(r'\{([^{}]+)\}')
# 明细扩展时判断"明细块结束边界"用到的订单级占位符前缀
_ORDER_LEVEL_HINTS = ('{total_', '{order.', '{print_date}', '{today}')

# 字段路径必须属于展示白名单；不允许 ORM 属性或方法遍历。
_EXPLICIT_TOKENS = ('total_quantity', 'total_amount', 'print_date', 'today')

# 图片占位符（PRINT-TEMPLATE-F04）：{img_barcode:item.barcode} /
# {img_qrcode:item.code} / {img_barcode:order.order_no}，填充时嵌入 PNG 图片
_IMG_PLACEHOLDER_RE = re.compile(
    r'^img_(barcode|qrcode):(item|order)\.[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$')
_IMG_ITEM_HINTS = ('{img_barcode:item.', '{img_qrcode:item.')

# 上传时防超大/解压炸弹/畸形文件的安全阈值
_MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50MB 解压后上限
_MAX_TEMPLATE_ROWS = 2000
_MAX_TEMPLATE_COLS = 100


def _is_supported_placeholder(token, *, order_fields=None, item_fields=None):
    if token in _EXPLICIT_TOKENS:
        return True
    image = _IMG_PLACEHOLDER_RE.fullmatch(token)
    if image:
        token = token.split(':', 1)[1]
    scope, separator, path = token.partition('.')
    if not separator or scope not in ('order', 'item'):
        return False
    fields = order_fields if scope == 'order' else item_fields
    return path in (fields if fields is not None else _field_paths(scope))


def _has_item_placeholder(text):
    """文本是否含明细级占位符（含图片型），用于定位明细模板行。"""
    if not isinstance(text, str):
        return False
    if '{item.' in text:
        return True
    return any(hint in text for hint in _IMG_ITEM_HINTS)


def _match_image_cell(text):
    """单元格内容恰好是一个图片占位符时返回 (kind, scope, attr_path)，否则 None。"""
    if not isinstance(text, str):
        return None
    full = _PLACEHOLDER_RE.fullmatch(text.strip())
    if not full:
        return None
    match = _IMG_PLACEHOLDER_RE.match(full.group(1))
    if not match:
        return None
    path = full.group(1).split(':', 1)[1].split('.', 1)[1]
    return match.group(1), match.group(2), path


def _render_placeholder_image(kind, data):
    """把图片占位符的数据渲染为 PIL Image；数据为空/生成失败返回 None。"""
    text = str(data or '').strip()
    if not text:
        return None
    try:
        buf = io.BytesIO()
        if kind == 'barcode':
            import barcode
            from barcode.writer import ImageWriter
            code128 = barcode.get_barcode_class('code128')
            code128(text, writer=ImageWriter()).write(buf, {
                'module_width': 0.33, 'module_height': 15.0, 'font_size': 10,
                'text_distance': 5, 'quiet_zone': 2, 'dpi': 600})
        else:
            import qrcode
            qrcode.make(text).save(buf, format='PNG')
        buf.seek(0)
        from PIL import Image as PILImage
        return PILImage.open(buf)
    except Exception:  # noqa: BLE001 图片生成失败一律回退文本
        return None


def _embed_placeholder_image(ws, row, col, kind, data, fallback_text):
    """在指定单元格嵌入条码/二维码图片；失败时回退写入数据文本。"""
    cell = ws.cell(row, col)
    image = _render_placeholder_image(kind, data)
    if image is None:
        cell.value = fallback_text
        return
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.utils import get_column_letter
    xl_image = XLImage(image)
    if kind == 'barcode':
        xl_image.width, xl_image.height = 180, 48
    else:
        xl_image.width = xl_image.height = 72
    cell.value = None
    ws.add_image(xl_image, f'{get_column_letter(col)}{row}')
    if ws.row_dimensions[row].height is None:
        ws.row_dimensions[row].height = 40 if kind == 'barcode' else 58


_MAX_UPLOAD_RAW_BYTES = 10 * 1024 * 1024
_MAX_ZIP_ENTRIES = 500
_FORMULA_TRIGGER_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def sanitize_excel_text(value: str) -> str:
    """AUD-021：防止业务数据以 =/+/-/@/Tab/CR 开头导出到 Excel 触发公式注入。"""
    if not isinstance(value, str) or not value:
        return value
    if value[0] in _FORMULA_TRIGGER_PREFIXES:
        return "'" + value
    return value


_MAX_SHEETS = 20
_MAX_IMAGE_PIXELS = 25_000_000  # 单张内嵌图片解压像素上限（2500 万像素防图片炸弹）
_DANGEROUS_XML_MARKERS = (b'<!doctype', b'<!entity')
_DANGEROUS_ZIP_PATTERNS = (
    'xl/macrosheets/',
    'xl/dialogsheets/',
    'xl/embeddings/',
    'xl/activex/',
    'xl/connections.xml',
    'xl/querytables/',
    'xl/webextensions/',
)
_DANGEROUS_FORMULA_RE = re.compile(
    r'^\s*=\s*(?:'
    r'(?:cmd|powershell|wscript|cscript|mshta|rundll32|regsvr32|bash|sh)\s*[|!]'
    r'|(?:webservice|hyperlink|importxml|importhtml|importdata|importfeed|importrange|rtd|call|register\.id|exec|shell|system)\s*\('
    r')',
    re.IGNORECASE,
)


def sanitize_download_filename(name: str, default: str = 'template') -> str:
    """清洗模板下载文件名，移除路径分隔符与控制字符。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t\x00-\x1f]+', '_', str(name or '')).strip(' .')
    return (cleaned[:100] or default)


def read_stream_limited(stream, max_bytes: int = _MAX_UPLOAD_RAW_BYTES) -> bytes | None:
    """流式读取上传字节，超出 max_bytes 立即中止返回 None，防止内存 DoS。"""
    chunks = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)
    return b''.join(chunks)


def atomic_write_bytes(target_path: str, data: bytes) -> None:
    """通过同目录临时文件 + os.replace 原子写入文件，防止半写或损坏。"""
    import tempfile
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix='.tpl_', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _check_dangerous_formula(text: str) -> str:
    if not isinstance(text, str):
        return ''
    if _DANGEROUS_FORMULA_RE.match(text):
        return '安全限制：打印模板禁止包含命令执行或外链公式（如 WEBSERVICE/HYPERLINK/CMD）'
    return ''


def _check_media_image_pixels(raw_img: bytes, filename: str) -> str:
    try:
        from PIL import Image as PILImage
        with PILImage.open(io.BytesIO(raw_img)) as im:
            w, h = im.size
            if w * h > _MAX_IMAGE_PIXELS:
                return f'安全限制：模板内嵌图片「{os.path.basename(filename)}」像素过大（>{_MAX_IMAGE_PIXELS}）'
    except Exception:
        return ''
    return ''


def validate_template_file(raw: bytes, *, order_fields=None, item_fields=None) -> str:
    """校验上传的打印模板原始字节，返回错误信息；合法则返回空串。

    覆盖安全与格式校验（含 XXE/宏/OLE/外部连接/像素炸弹/危险公式拦截）。
    """
    if not raw:
        return '打印模板文件为空'
    if len(raw) > _MAX_UPLOAD_RAW_BYTES:
        return '打印模板文件不能超过 10MB'
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                return '打印模板结构过于复杂，请精简后重新上传'
            declared_total = 0
            actual_total = 0
            for info in infos:
                lower_name = (info.filename or '').replace('\\', '/').lower()
                if 'vbaproject' in lower_name or (lower_name.endswith('.bin') and 'vba' in lower_name):
                    return '安全限制：打印模板禁止包含 VBA 宏（请另存为无宏 .xlsx）'
                if 'externallinks/' in lower_name or 'externallink' in lower_name:
                    return '安全限制：打印模板禁止包含外部工作簿链接'
                if any(pat in lower_name for pat in _DANGEROUS_ZIP_PATTERNS):
                    return '安全限制：打印模板禁止包含宏表、嵌入对象（OLE/ActiveX）或外部数据连接'
                declared_total += info.file_size
                if declared_total > _MAX_UNCOMPRESSED_BYTES:
                    return '打印模板文件解压后过大，请压缩后重新上传'
                buf_parts = []
                is_xml = lower_name.endswith('.xml') or lower_name.endswith('.rels')
                is_media = lower_name.startswith('xl/media/')
                with zf.open(info, 'r') as entry:
                    while True:
                        chunk = entry.read(65536)
                        if not chunk:
                            break
                        actual_total += len(chunk)
                        if actual_total > _MAX_UNCOMPRESSED_BYTES:
                            return '打印模板文件解压后过大，请压缩后重新上传'
                        if is_xml or is_media:
                            buf_parts.append(chunk)
                if is_xml and buf_parts:
                    xml_lower = b''.join(buf_parts).lower()
                    if any(marker in xml_lower for marker in _DANGEROUS_XML_MARKERS):
                        return '安全限制：打印模板 XML 禁止包含 DOCTYPE/ENTITY 声明'
                elif is_media and buf_parts:
                    img_err = _check_media_image_pixels(b''.join(buf_parts), lower_name)
                    if img_err:
                        return img_err
    except zipfile.BadZipFile:
        return '不是有效的 Excel 文件（仅支持 .xlsx）'
    try:
        workbook = load_workbook(io.BytesIO(raw), read_only=False)
    except zipfile.BadZipFile:
        return '不是有效的 Excel 文件（仅支持 .xlsx）'
    except Exception:  # noqa: BLE001 开放异常：解析层面的任何失败都按坏文件处理
        return 'Excel 文件损坏或无法解析，请重新上传有效的 .xlsx 模板'
    try:
        if len(workbook.worksheets) > _MAX_SHEETS:
            return f'安全限制：打印模板工作表数量不能超过 {_MAX_SHEETS} 个'
        for ws in workbook.worksheets:
            if (ws.max_row or 0) > _MAX_TEMPLATE_ROWS or (ws.max_column or 0) > _MAX_TEMPLATE_COLS:
                return f'工作表「{ws.title}」规模过大（行>%d 或列>%d），请精简模板' % (
                    _MAX_TEMPLATE_ROWS, _MAX_TEMPLATE_COLS)
            for row in ws.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str):
                        formula_err = _check_dangerous_formula(cell.value)
                        if formula_err:
                            return formula_err
                        for token in _PLACEHOLDER_RE.findall(cell.value):
                            if not _is_supported_placeholder(token, order_fields=order_fields, item_fields=item_fields):
                                return '模板包含不支持的占位符 {%s}，请使用模板中心列出的展示字段或 %s' % (
                                    token, ' / '.join(_EXPLICIT_TOKENS))
    finally:
        workbook.close()
    return ''


from print_template_files import template_file_abspath


def _num(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _fmt(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, (int, float)):
        # 保留数值，供 Excel 计算与对齐
        return value
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d %H:%M')
    if hasattr(value, 'strftime'):
        return value.strftime('%Y-%m-%d')
    return str(value)


def _resolve_path(obj, parts):
    if not isinstance(obj, _PrintFields):
        raise PrintFieldError('模板只能读取批准的展示字段快照')
    return obj.resolve('.'.join(parts))


class _Filler:
    """对单个工作表执行占位符填充与明细行扩展。"""

    def __init__(self, order, items, date_str, *, order_fields=None, item_fields=None, total_quantity=None):
        self.total_quantity = total_quantity
        self.order_fields = order_fields if order_fields is not None else (
            order.fields if isinstance(order, _PrintFields) else _field_paths('order'))
        self.item_fields = item_fields if item_fields is not None else _field_paths('item')
        self.order = _project(order, self.order_fields)
        self.items = tuple(_project(item, self.item_fields) for item in (items or []))
        self.date_str = date_str or datetime.now().strftime('%Y-%m-%d')

    # ---------- 解析 ----------
    def order_value(self, token):
        """解析订单级占位符；明细/图片占位符返回 _KEEP 哨兵。"""
        if token.startswith('item.'):
            return _KEEP
        if _IMG_PLACEHOLDER_RE.match(token):
            return _KEEP  # 图片占位符由 _embed 阶段单独处理
        if token == 'total_quantity':
            if self.total_quantity is not None:
                return self.total_quantity
            if not self.items:
                return 0
            # 仅使用模板已获准的快照字段。报表显式传入的合计仍优先。
            units = ('unit.name', 'unit_name', 'unit', 'material.unit.name')
            return _report_print_quantity({
                'unit': next((item.resolve(key) for key in units
                              if key in item.fields and item.resolve(key)), None),
                'quantity': _num(item.resolve('quantity')),
            } for item in self.items if item.resolve('quantity') not in (None, ''))
        if token == 'total_amount':
            return _fmt(_resolve_path(self.order, ['total_amount']))
        if token in ('print_date', 'today'):
            return self.date_str
        if token.startswith('order.'):
            return _fmt(_resolve_path(self.order, token.split('.')[1:]))
        return _fmt(_resolve_path(self.order, [token]))

    def item_value(self, token, item):
        if token.startswith('item.'):
            return _fmt(_resolve_path(_project(item, self.item_fields), token.split('.')[1:]))
        if _IMG_PLACEHOLDER_RE.match(token):
            return _KEEP  # 图片占位符由 _embed 阶段单独处理
        return self.order_value(token)

    @staticmethod
    def _replace_cell(text, resolver):
        """替换一个单元格中的占位符。

        整个单元格恰好是一个占位符时返回原始解析值，保留数值类型；
        否则在文本中逐个替换，未命中的 (item 或缺失) 保留原占位符文本。
        """
        if not isinstance(text, str):
            return text
        stripped = text.strip()
        full = _PLACEHOLDER_RE.fullmatch(stripped)
        if full:
            value = resolver(full.group(1))
            if value is _KEEP or value is None:
                return text
            return value

        def _repl(m):
            value = resolver(m.group(1))
            if value is _KEEP or value is None:
                return m.group(0)
            return str(value)

        return _PLACEHOLDER_RE.sub(_repl, text)

    def _set_filled_cell(self, cell, orig, resolver):
        """填充单元格占位符；公式内占位符做双引号转义防逃逸，非公式文本标纯字符串。"""
        if not isinstance(orig, str) or not _PLACEHOLDER_RE.search(orig):
            if cell.value != orig:
                cell.value = orig
            return
        if orig.startswith('='):
            def _formula_safe_resolver(token):
                val = resolver(token)
                if val is _KEEP or val is None:
                    return val
                if isinstance(val, str):
                    return val.replace('\r', ' ').replace('\n', ' ').replace('"', '""')
                return val

            cell.value = self._replace_cell(orig, _formula_safe_resolver)
            return
        cell.value = self._replace_cell(orig, resolver)
        if isinstance(cell.value, str):
            cell.data_type = 's'
            if cell.value and cell.value[0] in _FORMULA_TRIGGER_PREFIXES:
                cell.quotePrefix = True

    # ---------- 填充 ----------
    def fill(self, ws):
        # Validate even empty detail blocks before they can erase a bad token.
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    for token in _PLACEHOLDER_RE.findall(cell.value):
                        if not _is_supported_placeholder(token, order_fields=self.order_fields, item_fields=self.item_fields):
                            raise PrintFieldError('模板包含不支持的占位符 {%s}，请使用模板中心列出的展示字段' % token)
        max_row = ws.max_row or 1
        max_col = ws.max_column or 1

        # 1) 定位"明细模板行"
        template_row = None
        col_cells = {}
        for r in range(1, max_row + 1):
            has_item = any(
                _has_item_placeholder(ws.cell(r, c).value)
                for c in range(1, max_col + 1)
            )
            if has_item:
                template_row = r
                break

        # 无明细占位符：纯订单级模板
        if template_row is None:
            for r in range(1, max_row + 1):
                for c in range(1, max_col + 1):
                    cell = ws.cell(r, c)
                    if isinstance(cell.value, str):
                        self._set_filled_cell(cell, cell.value, self.order_value)
            self._embed_order_images(ws)
            return

        for c in range(1, max_col + 1):
            v = ws.cell(template_row, c).value
            if _has_item_placeholder(v):
                col_cells[c] = v

        # 边界须在订单级填充（step 2）之前基于原始模板计算：
        # 因为 step 2 会先把边界行的 {total_*}/{order.} 占位符替换成数值，
        # 若之后才探测边界，原始占位符已消失，无法识别明细块的结束行。
        boundary = self._find_boundary(ws, template_row, max_row, max_col)

        # 2) 订单级填充（跳过明细模板行；含 item 占位符的单元格仍可填充其中的订单级占位符）
        for r in range(1, max_row + 1):
            if r == template_row:
                continue
            for c in range(1, max_col + 1):
                cell = ws.cell(r, c)
                if isinstance(cell.value, str):
                    self._set_filled_cell(cell, cell.value, self.order_value)

        # 3) 明细行扩展
        sample_count = max(0, boundary - template_row - 1 if boundary else 0)
        item_count = len(self.items)

        if item_count == 0:
            for c, orig in col_cells.items():
                self._set_filled_cell(ws.cell(template_row, c), orig, lambda t: '')
            self._embed_order_images(ws)
            return

        capacity = sample_count + 1
        if item_count < capacity:
            # 删除多余的示例行
            ws.delete_rows(template_row + item_count, capacity - item_count)
        elif item_count > capacity:
            # 在示例块之后（边界行之前）插入缺失行
            ws.insert_rows(template_row + sample_count + 1, item_count - capacity)

        self._write_items(ws, template_row, col_cells, item_count)
        self._embed_order_images(ws)

    def _embed_order_images(self, ws):
        """嵌入工作表中残留的订单级图片占位符（行扩展完成后调用）。"""
        for row in ws.iter_rows():
            for cell in row:
                parsed = _match_image_cell(cell.value)
                if not parsed or parsed[1] != 'order':
                    continue
                kind, _, path = parsed
                data = _resolve_path(self.order, path.split('.'))
                _embed_placeholder_image(
                    ws, cell.row, cell.column, kind, data, _fmt(data))

    def _find_boundary(self, ws, template_row, max_row, max_col):
        """返回明细块结束边界的第一个订单级占位符行号（不含）；找不到返回 None。"""
        for r in range(template_row + 1, max_row + 1):
            for c in range(1, max_col + 1):
                v = ws.cell(r, c).value
                if not isinstance(v, str):
                    continue
                lowered = v
                if any(hint in lowered for hint in _ORDER_LEVEL_HINTS):
                    return r
                # 含非 item 占位符也算边界（更低优先，避免误吞纯文本示例行）
                if _contains_order_placeholder(v):
                    return r
        return None

    def _write_items(self, ws, template_row, col_cells, item_count):
        template_height = ws.row_dimensions[template_row].height
        max_col = ws.max_column or max(col_cells.keys(), default=1)
        for index in range(item_count):
            item = self.items[index]
            row_idx = template_row + index
            if template_height:
                ws.row_dimensions[row_idx].height = template_height
            if index > 0:
                for c in range(1, max_col + 1):
                    if c not in col_cells:
                        source = ws.cell(template_row, c)
                        dst = ws.cell(row_idx, c)
                        dst._style = copy(source._style)
            for c, orig in col_cells.items():
                cell = ws.cell(row_idx, c)
                parsed = _match_image_cell(orig)
                if parsed and parsed[1] == 'item':
                    # 明细级图片占位符：按本行明细数据嵌入条码/二维码
                    kind, _, path = parsed
                    data = _resolve_path(item, path.split('.'))
                    _embed_placeholder_image(
                        ws, row_idx, c, kind, data, _fmt(data))
                else:
                    self._set_filled_cell(
                        cell, orig, lambda t, item=item: self.item_value(t, item)
                    )
                source = ws.cell(template_row, c)
                cell._style = copy(source._style)


def _shift_rows_safely(ws, start_row, delta):
    """在 start_row 处插入（delta>0）或删除（delta<0）行，并同步平移下方合并区、行高与 print_area。"""
    if not delta:
        return
    from openpyxl.utils import get_column_letter

    saved_merges = []
    for rng in list(ws.merged_cells.ranges):
        if delta > 0:
            if rng.min_row >= start_row:
                saved_merges.append((rng.min_row + delta, rng.min_col, rng.max_row + delta, rng.max_col))
                ws.unmerge_cells(str(rng))
        else:
            del_end = start_row + (-delta) - 1
            if rng.min_row > del_end:
                saved_merges.append((rng.min_row + delta, rng.min_col, rng.max_row + delta, rng.max_col))
                ws.unmerge_cells(str(rng))
            elif rng.max_row >= start_row:
                ws.unmerge_cells(str(rng))

    saved_heights = {}
    for r, dim in list((ws.row_dimensions or {}).items()):
        if dim.height is None:
            continue
        if delta > 0 and r >= start_row:
            saved_heights[r + delta] = dim.height
            dim.height = None
        elif delta < 0:
            del_end = start_row + (-delta) - 1
            if r > del_end:
                saved_heights[r + delta] = dim.height
                dim.height = None
            elif r >= start_row:
                dim.height = None

    pa_bounds = _print_bounds(ws)
    orig_pa = pa_bounds[0] if len(pa_bounds) == 1 else None

    if delta > 0:
        ws.insert_rows(start_row, delta)
    else:
        ws.delete_rows(start_row, -delta)

    for r1, c1, r2, c2 in saved_merges:
        if r1 >= 1 and r2 >= r1:
            ws.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)
    for r, h in saved_heights.items():
        if r >= 1:
            ws.row_dimensions[r].height = h

    if orig_pa is not None:
        left, top, right, bottom = orig_pa
        if bottom >= start_row:
            new_bottom = max(top, bottom + delta)
            ws.print_area = f'{get_column_letter(left)}{top}:{get_column_letter(right)}{new_bottom}'


def _contains_order_placeholder(text):
    """文本是否含非 item 的占位符（用于边界探测的兜底）。"""
    if not isinstance(text, str):
        return False
    for token in _PLACEHOLDER_RE.findall(text):
        if not token.startswith('item.'):
            return True
    return False


_KEEP = object()


def _hide_item_brand_column(ws):
    """Hide dedicated brand columns without shifting custom merges or formulas."""
    from openpyxl.utils import get_column_letter

    detail_row = next((row for row in ws.iter_rows()
                       if any(_has_item_placeholder(cell.value) for cell in row)), ())
    for cell in detail_row:
        value = cell.value if isinstance(cell.value, str) else ''
        tokens = _PLACEHOLDER_RE.findall(value)
        brand_placeholder = bool(tokens) and all(
            token in ('item.brand', 'item.material.brand') for token in tokens
        )
        header = ws.cell(cell.row - 1, cell.column) if cell.row > 1 else None
        brand_header = header is not None and str(header.value).strip() == '品牌'
        if not brand_placeholder and not (brand_header and not tokens):
            continue
        if brand_header:
            header.value = None
        if not tokens:
            cell.value = None
        _editable_column_dimension(ws, cell.column)
        ws.column_dimensions[get_column_letter(cell.column)].hidden = True


def build_filled_print_excel(template_path, order, items=None, date_str=None, *, preserve_layout=False,
                             order_fields=None, item_fields=None, hide_item_brand_column=False):
    """按订单数据填充 Excel 模板，返回可下载的 BytesIO。

    template_path：模板 .xlsx 的绝对路径；
    order：InOrder 或 OutOrder（含 items / supplier / operator 等关系）；
    items：默认取 order.items，也可显式传入。
    """
    workbook = load_workbook(template_path)
    try:
        filler = _Filler(order, items if items is not None else order.items, date_str,
                         order_fields=order_fields, item_fields=item_fields)
        for ws in workbook.worksheets:
            if hide_item_brand_column:
                _hide_item_brand_column(ws)
            if preserve_layout:
                _fill_sheet(ws, filler)
            else:
                filler.fill(ws)
                from services.excel_print_layout import fit_print_rows
                fit_print_rows(ws)
        output = io.BytesIO()
        workbook.save(output)
    finally:
        workbook.close()
    output.seek(0)
    return output


# ==================== 在线网格编辑（PRINT-TEMPLATE-F02） ====================
#
# 浏览器"在线修改打印模板"：把 .xlsx 模板序列化为 JSON 网格供前端编辑，
# 前端改完单元格值后回写。合并单元格只在左上角锚点处可编辑，样式/合并保持
# 原样，不在此处增删——避免前端破坏版式。

_SCALAR_TYPES = (str, int, float, bool)


def _cell_to_json(value):
    """把单元格值转为可 JSON 序列化的标量；其他类型（公式对象等）转字符串。"""
    if isinstance(value, _SCALAR_TYPES) and value is not None:
        if isinstance(value, bool):
            return value
        if isinstance(value, float):
            from math import isfinite
            return value if isfinite(value) else None
        return value
    if value is None:
        return None
    return str(value)


def _sheet_merge_anchors(ws):
    """返回该工作表所有合并区域的锚点（左上角单元格）集合 {(min_row, min_col)}。"""
    anchors = set()
    for rng in ws.merged_cells.ranges:
        anchors.add((rng.min_row, rng.min_col))
    return anchors


# ==================== 网格样式序列化（PRINT-TEMPLATE-F05-A1） ====================

_GRID_H_ALIGN = ('left', 'center', 'right')
_GRID_V_ALIGN = ('top', 'center', 'bottom')
_GRID_BORDER_EDGES = ('top', 'right', 'bottom', 'left')


def _cell_style_to_json(cell):
    """提取单元格样式为网格 JSON style 对象；无显式样式返回 None。

    输出键（全可选）：bold/italic/underline、font_name、font_size、
    font_color/bg_color（#RRGGBB）、h_align/v_align、wrap、
    border={top/right/bottom/left: 边样式}。
    """
    if not getattr(cell, 'has_style', False):
        return None
    style = {}
    font = cell.font
    if font is not None:
        if font.bold:
            style['bold'] = True
        if font.italic:
            style['italic'] = True
        if font.underline:
            style['underline'] = True
        if font.name:
            style['font_name'] = str(font.name)
        if font.size:
            try:
                style['font_size'] = float(font.size)
            except (TypeError, ValueError):
                pass
        font_color = _color_to_hex(font.color)
        if font_color:
            style['font_color'] = font_color
    fill = cell.fill
    if fill is not None and getattr(fill, 'patternType', None) == 'solid':
        bg_color = _color_to_hex(fill.fgColor)
        if bg_color:
            style['bg_color'] = bg_color
    alignment = cell.alignment
    if alignment is not None:
        if alignment.horizontal in _GRID_H_ALIGN:
            style['h_align'] = alignment.horizontal
        if alignment.vertical in _GRID_V_ALIGN:
            style['v_align'] = alignment.vertical
        if alignment.wrap_text:
            style['wrap'] = True
    border = cell.border
    if border is not None:
        edges = {}
        for edge in _GRID_BORDER_EDGES:
            side = getattr(border, edge, None)
            side_style = getattr(side, 'style', None) if side is not None else None
            if side_style:
                edges[edge] = side_style
        if edges:
            style['border'] = edges
    return style or None


def _sheet_page_setup(ws):
    from services.excel_print_layout import worksheet_print_paper
    orientation = 'landscape' if ws.page_setup.orientation == 'landscape' else 'portrait'
    try:
        size, _, width, height = worksheet_print_paper(ws)
        if orientation == 'landscape':
            width, height = height, width
        if size not in {'A4', 'A5', 'B5'}:
            size = 'custom'
    except ValueError:
        # Existing unsupported formats must still open for correction in the editor.
        size, width, height = 'A4', 210, 297
    cfg = {'size': size, 'orient': orientation, 'w': width, 'h': height,
           'scale': ws.page_setup.scale or 100}
    for key, side in [('mt','top'), ('mb','bottom'), ('ml','left'), ('mr','right')]:
        value = getattr(ws.page_margins, side)
        cfg[key] = round(float(value) * 25.4, 4) if value is not None else 12
    return cfg


def _apply_sheet_page_setup(ws, data):
    # Revalidate at the engine boundary too; invalid input must never reach disk.
    from services.print_page_setup import _PageSetupModel
    cfg = _PageSetupModel.model_validate(data)
    ws.page_setup.orientation = cfg.orient
    ws.page_setup.paperSize = {'A4':'9', 'A5':'11', 'B5':'13'}.get(cfg.size)
    ws.page_setup.paperWidth = f'{cfg.w}mm' if cfg.size == 'custom' else None
    ws.page_setup.paperHeight = f'{cfg.h}mm' if cfg.size == 'custom' else None
    ws.page_setup.scale = cfg.scale
    ws.sheet_properties.pageSetUpPr.fitToPage = False
    ws.page_setup.fitToWidth = None
    ws.page_setup.fitToHeight = None
    for key, side in [('mt','top'), ('mb','bottom'), ('ml','left'), ('mr','right')]:
        setattr(ws.page_margins, side, getattr(cfg, key) / 25.4)


def _sheet_dimensions_to_json(ws):
    """提取显式设置的列宽/行高：{列号: 宽} / {行号: 高}（仅 customWidth/显式行高）。"""
    from openpyxl.utils import column_index_from_string
    col_widths = {}
    explicit_widths = {}
    for letter, dim in (ws.column_dimensions or {}).items():
        width = getattr(dim, 'width', None)
        if width is None or not getattr(dim, 'customWidth', False):
            continue
        try:
            col = column_index_from_string(letter)
            if col <= _MAX_TEMPLATE_COLS:
                explicit_widths[str(col)] = float(width)
            for covered in range(dim.min or col, min(dim.max or col, _MAX_TEMPLATE_COLS) + 1):
                col_widths[str(covered)] = float(width)
        except (TypeError, ValueError):
            continue
    col_widths.update(explicit_widths)
    row_heights = {}
    for row, dim in (ws.row_dimensions or {}).items():
        height = getattr(dim, 'height', None)
        if height is None:
            continue
        try:
            if int(row) <= _MAX_TEMPLATE_ROWS:
                row_heights[str(int(row))] = float(height)
        except (TypeError, ValueError):
            continue
    return col_widths, row_heights


def _sheet_print_area_str(ws):
    """返回工作表单区域打印范围（如 A1:B3）；无或多区域返回 None。"""
    from openpyxl.utils import get_column_letter
    bounds = _print_bounds(ws)
    if len(bounds) != 1:
        return None
    left, top, right, bottom = bounds[0]
    return f'{get_column_letter(left)}{top}:{get_column_letter(right)}{bottom}'


def _normalize_print_area(raw):
    """校验并返回标准单区域打印范围（如 A1:B3）；空返回 None。"""
    from openpyxl.utils import column_index_from_string, get_column_letter
    if raw is None:
        return None
    text = str(raw).strip().upper().replace('$', '')
    if not text:
        return None
    m = re.fullmatch(r'([A-Z]{1,3})([1-9]\d*):([A-Z]{1,3})([1-9]\d*)', text)
    if not m:
        raise ValueError('打印区域格式无效，请使用如 A1:B3 的区域坐标')
    c1, r1 = column_index_from_string(m.group(1)), int(m.group(2))
    c2, r2 = column_index_from_string(m.group(3)), int(m.group(4))
    if r1 > r2:
        r1, r2 = r2, r1
    if c1 > c2:
        c1, c2 = c2, c1
    if r2 > _MAX_TEMPLATE_ROWS or c2 > _MAX_TEMPLATE_COLS:
        raise ValueError('打印区域超出模板允许范围')
    return f'{get_column_letter(c1)}{r1}:{get_column_letter(c2)}{r2}'


def _expand_print_area_if_needed(ws):
    """工作表存在单区域 print_area 时，自动扩展以覆盖所有非空单元格与合并区，防截断/报错。"""
    from openpyxl.utils import get_column_letter
    bounds = _print_bounds(ws)
    if len(bounds) != 1:
        return
    left, top, right, bottom = bounds[0]
    new_left, new_top, new_right, new_bottom = left, top, right, bottom
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is not None and (not isinstance(cell.value, str) or cell.value.strip() != ''):
                new_left = min(new_left, cell.column)
                new_top = min(new_top, cell.row)
                new_right = max(new_right, cell.column)
                new_bottom = max(new_bottom, cell.row)
    for rng in ws.merged_cells.ranges:
        new_left = min(new_left, rng.min_col)
        new_top = min(new_top, rng.min_row)
        new_right = max(new_right, rng.max_col)
        new_bottom = max(new_bottom, rng.max_row)
    if (new_left, new_top, new_right, new_bottom) != (left, top, right, bottom):
        ws.print_area = (
            f'{get_column_letter(new_left)}{new_top}:'
            f'{get_column_letter(new_right)}{new_bottom}'
        )


def serialize_print_template_grid(template_path):
    """把打印模板 .xlsx 序列化为浏览器网格 JSON。

    返回：{sheets: [{name, max_row, max_col, merges, cells, col_widths, row_heights}]}
    - merges: [{row, col, rowspan, colspan}]（仅给前端展示只读提示，编辑锚点=左上角）
    - cells: [{row, col, value, merged, style?}]，含非空单元格与带显式样式的
      单元格（如合计行的空值边框格）；合并区仅在锚点给出。
    - col_widths/row_heights: {列号/行号: 数值}，仅显式设置过的尺寸。
    style 结构见 `_cell_style_to_json`（PRINT-TEMPLATE-F05-A1 新增，向后兼容：
    旧前端不读 style/col_widths/row_heights 字段即忽略）。
    """
    workbook = load_workbook(template_path, data_only=False)
    try:
        sheets = []
        for ws in workbook.worksheets:
            anchors = _sheet_merge_anchors(ws)
            merges = []
            for rng in ws.merged_cells.ranges:
                merges.append({
                    'row': rng.min_row,
                    'col': rng.min_col,
                    'rowspan': rng.max_row - rng.min_row + 1,
                    'colspan': rng.max_col - rng.min_col + 1,
                })
            cells = []
            for r in range(1, (ws.max_row or 1) + 1):
                for c in range(1, (ws.max_column or 1) + 1):
                    if (r, c) in anchors:
                        continue  # 非锚点合并格，值在锚点处读取
                    cell = ws.cell(r, c)
                    value = _cell_to_json(cell.value)
                    style = _cell_style_to_json(cell)
                    if (value is None or value == '') and not style:
                        continue
                    item = {
                        'row': r, 'col': c, 'value': value,
                        'merged': False,
                    }
                    if style:
                        item['style'] = style
                    cells.append(item)
            # 合并锚点单元格（值为本身就是该区域的值）
            for (r, c) in sorted(anchors):
                anchor_cell = ws.cell(r, c)
                value = _cell_to_json(anchor_cell.value)
                item = {'row': r, 'col': c,
                        'value': value if value is not None else '',
                        'merged': True}
                style = _cell_style_to_json(anchor_cell)
                if style:
                    item['style'] = style
                cells.append(item)
            cells.sort(key=lambda x: (x['row'], x['col']))
            col_widths, row_heights = _sheet_dimensions_to_json(ws)
            sheets.append({
                'name': ws.title,
                'page_setup': _sheet_page_setup(ws),
                'print_area': _sheet_print_area_str(ws),
                'max_row': max(ws.max_row or 1, max(map(int, row_heights), default=1)),
                'max_col': max(ws.max_column or 1, max(map(int, col_widths), default=1)),
                'merges': merges,
                'cells': cells,
                'col_widths': col_widths,
                'row_heights': row_heights,
                'default_col_width': ws.sheet_format.defaultColWidth or 8.43,
                'default_row_height': ws.sheet_format.defaultRowHeight or 15,
            })
        return {'sheets': sheets}
    finally:
        workbook.close()


def _validate_grid_value(value):
    """校验网格待回写值，返回错误信息；合法返回空串。"""
    if value is None:
        return ''
    if isinstance(value, bool):
        return ''
    if isinstance(value, (int, float)):
        return ''
    if isinstance(value, str):
        if len(value) > 32767:
            return '单元格文本过长，单格最多 32767 字符'
        formula_err = _check_dangerous_formula(value)
        if formula_err:
            return formula_err
        for token in _PLACEHOLDER_RE.findall(value):
            if not _is_supported_placeholder(token):
                return '模板包含不支持的占位符 {%s}，请使用模板中心列出的展示字段或 %s' % (
                    token, ' / '.join(_EXPLICIT_TOKENS))
        return ''
    return '不支持的单元格值类型'


# ==================== 网格样式回写（PRINT-TEMPLATE-F05-A2） ====================

_GRID_STYLE_KEYS = frozenset({
    'bold', 'italic', 'underline', 'font_name', 'font_size',
    'font_color', 'bg_color', 'h_align', 'v_align', 'wrap', 'border',
})
_GRID_STYLE_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')
_GRID_BORDER_VALUES = frozenset({
    'thin', 'medium', 'thick', 'dashed', 'double', 'hair', 'dotted',
})


def _validate_grid_style(style):
    """校验单个单元格样式对象，返回错误信息；合法返回空串。

    语义：键存在且有值=设置；键存在且值为 None=清除；键不存在=保持不变。
    """
    if not isinstance(style, dict):
        return '样式必须是对象'
    unknown = set(style) - _GRID_STYLE_KEYS
    if unknown:
        return '不支持的样式键：%s' % '、'.join(sorted(unknown))
    for key in ('bold', 'italic', 'underline', 'wrap'):
        if key in style and style[key] is not None \
                and not isinstance(style[key], bool):
            return '%s 必须是布尔值' % key
    if 'font_name' in style and style['font_name'] is not None:
        name = style['font_name']
        if not isinstance(name, str) or not name.strip() or len(name) > 30:
            return 'font_name 必须是 1-30 字符的字体名'
    if 'font_size' in style and style['font_size'] is not None:
        size = style['font_size']
        if isinstance(size, bool) or not isinstance(size, (int, float)) \
                or not (6 <= size <= 72):
            return 'font_size 必须在 6-72 之间'
    for key in ('font_color', 'bg_color'):
        if key in style and style[key] is not None:
            color = style[key]
            if not isinstance(color, str) or not _GRID_STYLE_COLOR_RE.match(color):
                return '%s 必须是 #RRGGBB 格式' % key
    if 'h_align' in style and style['h_align'] is not None \
            and style['h_align'] not in _GRID_H_ALIGN:
        return 'h_align 只支持 left/center/right'
    if 'v_align' in style and style['v_align'] is not None \
            and style['v_align'] not in _GRID_V_ALIGN:
        return 'v_align 只支持 top/center/bottom'
    if 'border' in style and style['border'] is not None:
        border = style['border']
        if not isinstance(border, dict):
            return 'border 必须是对象'
        unknown_edges = set(border) - set(_GRID_BORDER_EDGES)
        if unknown_edges:
            return '不支持的边框边：%s' % '、'.join(sorted(unknown_edges))
        for edge, edge_style in border.items():
            if edge_style is None or edge_style == 'none':
                continue
            if edge_style not in _GRID_BORDER_VALUES:
                return '边框样式 %s 不受支持' % edge_style
    return ''


def _hex_to_argb(color):
    """'#RRGGBB' → 'FFRRGGBB'。"""
    return 'FF' + color[1:].upper()


def _apply_grid_style(cell, style):
    """把校验过的样式对象应用到单元格（None 值=清除，缺省=保持）。"""
    from copy import copy as _copy
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    font_keys = ('bold', 'italic', 'underline', 'font_name',
                 'font_size', 'font_color')
    if any(k in style for k in font_keys):
        font = _copy(cell.font)
        if 'bold' in style:
            font.bold = style['bold'] or None
        if 'italic' in style:
            font.italic = style['italic'] or None
        if 'underline' in style:
            font.underline = 'single' if style['underline'] else None
        if 'font_name' in style:
            font.name = style['font_name'] or None
        if 'font_size' in style:
            font.size = style['font_size'] or None
        if 'font_color' in style:
            font.color = (_hex_to_argb(style['font_color'])
                          if style['font_color'] else None)
        cell.font = font

    if 'bg_color' in style:
        if style['bg_color']:
            cell.fill = PatternFill(patternType='solid',
                                    fgColor=_hex_to_argb(style['bg_color']))
        else:
            cell.fill = PatternFill(fill_type=None)

    align_keys = ('h_align', 'v_align', 'wrap')
    if any(k in style for k in align_keys):
        alignment = _copy(cell.alignment)
        if 'h_align' in style:
            alignment.horizontal = style['h_align'] or None
        if 'v_align' in style:
            alignment.vertical = style['v_align'] or None
        if 'wrap' in style:
            alignment.wrap_text = bool(style['wrap']) or None
        cell.alignment = alignment

    if 'border' in style and style['border'] is not None:
        border = _copy(cell.border)
        for edge, edge_style in style['border'].items():
            side = Side(style=None) if edge_style in (None, 'none') \
                else Side(style=edge_style)
            setattr(border, edge, side)
        cell.border = border


def _validate_grid_dimension(value, label, low, high):
    """校验列宽/行高数值，返回错误信息；合法返回空串。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not (low <= value <= high):
        return '%s 必须在 %s-%s 之间' % (label, low, high)
    return ''


def _editable_column_dimension(ws, col):
    """Isolate one column in a grouped Excel width range before changing it."""
    from openpyxl.utils import get_column_letter
    key = get_column_letter(col)
    dimensions = ws.column_dimensions
    dimension = dimensions.get(key)
    for group_key, group in list(dimensions.items()):
        start, end = group.min, group.max
        if not start or not end or start == end or not start <= col <= end:
            continue
        if dimension is None or group_key == key:
            dimension = copy(group)
            dimension.index = key
            dimension.min = dimension.max = col
        del dimensions[group_key]
        for first, last in ((start, col - 1), (col + 1, end)):
            # A worksheet may have an independent dimension inside a width range.
            while first <= last and get_column_letter(first) in dimensions:
                first += 1
            if first <= last:
                section = copy(group)
                section.index = get_column_letter(first)
                section.min, section.max = first, last
                dimensions[section.index] = section
    if dimension is not None:
        dimensions[key] = dimension
    return dimension


# ==================== 网格合并区回写（PRINT-TEMPLATE-F05-A3） ====================

def _rects_intersect(r1, c1, r2, c2, R1, C1, R2, C2):
    """两个矩形区域 [r1..r2]x[c1..c2] 是否相交。"""
    return not (r2 < R1 or R2 < r1 or c2 < C1 or C2 < c1)


def _parse_grid_merges(raw_merges):
    """校验并解析 merges 载荷，返回 [(row, col, rowspan, colspan)]。

    坐标/跨度必须为正整数且不超出模板上限；merges 使用「删除行之前」的
    原始行号（与前端网格一致），删除平移在执行阶段统一处理。
    """
    parsed = []
    for item in (raw_merges or []):
        if not isinstance(item, dict):
            raise ValueError('每个合并项必须是对象 {row, col, rowspan, colspan}')
        try:
            r = int(item['row'])
            c = int(item['col'])
            rowspan = int(item['rowspan'])
            colspan = int(item['colspan'])
        except (KeyError, TypeError, ValueError):
            raise ValueError('合并项缺少有效的 row/col/rowspan/colspan') from None
        if r < 1 or c < 1 or rowspan < 1 or colspan < 1:
            raise ValueError(f'合并区域坐标无效：第{r}行第{c}列')
        if r + rowspan - 1 > _MAX_TEMPLATE_ROWS \
                or c + colspan - 1 > _MAX_TEMPLATE_COLS:
            raise ValueError(f'合并区域超出上限：第{r}行第{c}列 '
                             f'{rowspan}行{colspan}列')
        if rowspan == 1 and colspan == 1:
            raise ValueError(f'合并区域至少跨 2 格：第{r}行第{c}列')
        parsed.append((r, c, rowspan, colspan))
    return parsed


def _parse_grid_unmerges(raw_unmerges):
    """校验并解析 unmerges 载荷，返回 [(row, col)] 锚点列表。"""
    parsed = []
    for item in (raw_unmerges or []):
        if not (isinstance(item, (list, tuple)) and len(item) == 2):
            raise ValueError('每个取消合并项必须是 [行, 列]')
        r, c = int(item[0]), int(item[1])
        if r < 1 or c < 1 or r > _MAX_TEMPLATE_ROWS or c > _MAX_TEMPLATE_COLS:
            raise ValueError(f'取消合并坐标无效：第{r}行第{c}列')
        parsed.append((r, c))
    return parsed


def _apply_grid_merges(ws, unmerges, merges, del_rows):
    """应用取消合并/新增合并；del_rows 与合并区相交时拒绝（防坏文件）。

    执行顺序：unmerges（校验锚点存在）→ 校验 del_rows 不与任何现存/新增
    合并区相交 → 校验新增合并不与现存及互相互交 →（调用方先删行）→
    新增合并按「被删行数 < 锚点行」平移后 merge_cells。
    返回一个闭包 apply_after_delete()，在删行完成后调用以落合并。
    """
    # 1) 取消合并：锚点必须命中现存合并区
    for (r, c) in unmerges:
        hit = None
        for rng in ws.merged_cells.ranges:
            if rng.min_row == r and rng.min_col == c:
                hit = rng
                break
        if hit is None:
            raise ValueError(f'第{r}行第{c}列不是已合并区域的左上角')
        ws.unmerge_cells(str(hit))

    # 2) 现存合并区（unmerge 后）快照
    existing = [(rng.min_row, rng.min_col, rng.max_row, rng.max_col)
                for rng in ws.merged_cells.ranges]

    # 3) 新增合并不与现存合并区相交、互不相交
    for (r, c, rowspan, colspan) in merges:
        r2, c2 = r + rowspan - 1, c + colspan - 1
        for (R1, C1, R2, C2) in existing:
            if _rects_intersect(r, c, r2, c2, R1, C1, R2, C2):
                raise ValueError(
                    f'合并区域与已有合并区重叠：第{r}行第{c}列')
        for (or_, oc, ors, ocs) in merges:
            if (or_, oc, ors, ocs) == (r, c, rowspan, colspan):
                continue
            if _rects_intersect(r, c, r2, c2,
                                or_, oc, or_ + ors - 1, oc + ocs - 1):
                raise ValueError(
                    f'新增合并区域互相重叠：第{r}行第{c}列')

    # 4) del_rows 不与任何现存/新增合并区相交（openpyxl delete_rows 不平移
    #    合并区，直接删会产生错位坏文件）
    for r in del_rows:
        for (R1, C1, R2, C2) in existing:
            if R1 <= r <= R2:
                raise ValueError(
                    f'第{r}行包含合并单元格，请先取消合并再删除')
        for (mr, mc, mrs, mcs) in merges:
            if mr <= r <= mr + mrs - 1:
                raise ValueError(
                    f'第{r}行与新增合并区域重叠，无法删除')

    # AUD-023：删行前先摘除位于被删行下方的所有既有合并区，删行后按位移重建（防 openpyxl 删行错位）
    deleted = sorted(set(del_rows))
    shifted_existing = []
    if deleted:
        for rng in list(ws.merged_cells.ranges):
            shift = sum(1 for d in deleted if d < rng.min_row)
            if shift > 0:
                shifted_existing.append((rng.min_row - shift, rng.min_col, rng.max_row - shift, rng.max_col))
                ws.unmerge_cells(str(rng))

    def apply_after_delete():  # no-test:reason=内部闭包，行为由外层 _apply_grid_merges 的 test_merge_shifted_after_row_delete 等用例覆盖
        for (r1, c1, r2, c2) in shifted_existing:
            ws.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)
        for (r, c, rowspan, colspan) in merges:
            shift = sum(1 for d in deleted if d < r)
            new_row = r - shift
            ws.merge_cells(start_row=new_row, start_column=c,
                           end_row=new_row + rowspan - 1,
                           end_column=c + colspan - 1)

    return apply_after_delete


def apply_print_template_grid(template_path, sheets_data):
    """把前端编辑后的网格写回 .xlsx 模板。

    sheets_data: [{name, upserts, del_rows, styles?, col_widths?, row_heights?}]
    - upserts 写/覆盖单元格值（'' 或 None 清除单元格）；保留样式与合并。
    - styles（PRINT-TEMPLATE-F05-A2）: [[row, col, style], ...] 回写单元格样式，
      语义「键存在有值=设置 / 键存在为 None=清除 / 键缺失=保持」，白名单校验。
    - col_widths/row_heights（F05-A2）: {列号/行号: 数值} 回写尺寸，None 恢复默认。
    - merges/unmerges（F05-A3）: 新增/取消合并区；坐标用删除前的原始行号，
      删除行后自动平移；del_rows 与任一合并区相交即拒绝（防坏文件）。
    - del_rows 删除指定行（整行，序号由小到大），用于清理多余示例行。
    全程占位符/样式白名单校验，任何非法输入立即报错且不落盘（原子性）；
    旧 payload（仅 upserts/del_rows）保持兼容。
    """
    sheets_data = sheets_data or []
    workbook = load_workbook(template_path)
    try:
        sheets_map = {ws.title: ws for ws in workbook.worksheets}
        for sheet in sheets_data:
            name = (sheet.get('name') or '').strip()
            ws = sheets_map.get(name)
            if ws is None:
                raise ValueError(f'工作表「{name}」不存在')
            # 先做全部合法性校验，确保任一非法输入都不落盘（原子性）
            row_map = {}
            for (r, c, value) in (sheet.get('upserts') or []):
                r = int(r)
                c = int(c)
                if r < 1 or c < 1:
                    raise ValueError(f'单元格坐标无效：第{r}行第{c}列')
                if r > _MAX_TEMPLATE_ROWS or c > _MAX_TEMPLATE_COLS:
                    raise ValueError(f'单元格坐标超出上限：第{r}行第{c}列')
                msg = _validate_grid_value(value)
                if msg:
                    raise ValueError(f'第{r}行第{c}列：{msg}')
                row_map.setdefault(r, {})[c] = value

            style_ops = []
            for item in (sheet.get('styles') or []):
                if not (isinstance(item, (list, tuple)) and len(item) == 3):
                    raise ValueError('每个样式项必须是 [行, 列, 样式]')
                r, c, style = int(item[0]), int(item[1]), item[2]
                if r < 1 or c < 1 or r > _MAX_TEMPLATE_ROWS \
                        or c > _MAX_TEMPLATE_COLS:
                    raise ValueError(f'样式坐标超出上限：第{r}行第{c}列')
                msg = _validate_grid_style(style)
                if msg:
                    raise ValueError(f'第{r}行第{c}列样式：{msg}')
                style_ops.append((r, c, style))

            has_explicit_print_area = 'print_area' in sheet
            normalized_print_area = _normalize_print_area(sheet.get('print_area')) if has_explicit_print_area else None

            del_rows = sorted(set(int(x) for x in (sheet.get('del_rows') or [])),
                              reverse=True)
            del_cols = sorted(set(int(x) for x in (sheet.get('del_cols') or [])),
                              reverse=True)
            unmerges = _parse_grid_unmerges(sheet.get('unmerges'))
            merges = _parse_grid_merges(sheet.get('merges'))
            apply_merges_after_delete = _apply_grid_merges(
                ws, unmerges, merges, [r for r in del_rows if r >= 1])

            from openpyxl.cell.cell import MergedCell
            for r, cols in sorted(row_map.items()):
                for c, value in cols.items():
                    cell = ws.cell(r, c)
                    if isinstance(cell, MergedCell):
                        continue
                    if value is None or (isinstance(value, str) and value.strip() == ''):
                        cell.value = None
                    else:
                        cell.value = value
            for r, c, style in style_ops:
                cell = ws.cell(r, c)
                if isinstance(cell, MergedCell):
                    continue
                _apply_grid_style(cell, style)
            if sheet.get('page_setup') is not None:
                _apply_sheet_page_setup(ws, sheet['page_setup'])
            from openpyxl.utils import get_column_letter
            for col, width in (sheet.get('col_widths') or {}).items():
                c = int(col)
                if c < 1 or c > _MAX_TEMPLATE_COLS:
                    raise ValueError(f'列号超出上限：第{c}列')
                key = get_column_letter(c)
                if width is not None:
                    msg = _validate_grid_dimension(width, '列宽', 0.5, 255)
                    if msg:
                        raise ValueError(f'第{c}列：{msg}')
                    _editable_column_dimension(ws, c)
                    ws.column_dimensions[key].width = float(width)
                else:
                    dimension = _editable_column_dimension(ws, c)
                    if dimension is None:
                        continue
                    if dimension.hidden or dimension.outlineLevel or dimension.collapsed or dimension.has_style or dimension.bestFit:
                        dimension.width = ws.sheet_format.defaultColWidth or 8.43
                    else:
                        del ws.column_dimensions[key]
            for row, height in (sheet.get('row_heights') or {}).items():
                r = int(row)
                if r < 1 or r > _MAX_TEMPLATE_ROWS:
                    raise ValueError(f'行号超出上限：第{r}行')
                if height is None:
                    dimension = ws.row_dimensions.get(r)
                    if dimension is not None:
                        dimension.height = None
                    continue
                msg = _validate_grid_dimension(height, '行高', 1, 409.5)
                if msg:
                    raise ValueError(f'第{r}行：{msg}')
                ws.row_dimensions[r].height = float(height)
            _orig_pa_bounds = _print_bounds(ws)
            _orig_pa = _orig_pa_bounds[0] if len(_orig_pa_bounds) == 1 else None
            for r in del_rows:
                if r < 1:
                    continue
                ws.delete_rows(r, 1)
            apply_merges_after_delete()
            if del_cols:
                saved_col_merges = []
                for rng in list(ws.merged_cells.ranges):
                    saved_col_merges.append((rng.min_row, rng.min_col, rng.max_row, rng.max_col))
                    ws.unmerge_cells(str(rng))
                del_col_set = {c for c in del_cols if c >= 1}
                for c in del_cols:
                    if c < 1:
                        continue
                    ws.delete_cols(c, 1)
                for r1, c1, r2, c2 in saved_col_merges:
                    kept = [c for c in range(c1, c2 + 1) if c not in del_col_set]
                    if not kept:
                        continue
                    nc1 = kept[0] - sum(1 for d in del_col_set if d < kept[0])
                    nc2 = kept[-1] - sum(1 for d in del_col_set if d < kept[-1])
                    if nc1 >= 1 and nc2 >= nc1 and (r2 > r1 or nc2 > nc1):
                        ws.merge_cells(start_row=r1, start_column=nc1, end_row=r2, end_column=nc2)
            if has_explicit_print_area:
                ws.print_area = normalized_print_area
            elif _orig_pa is not None and (del_rows or del_cols):
                left, top, right, bottom = _orig_pa
                del_r_cnt = sum(1 for r in del_rows if top <= r <= bottom)
                del_c_cnt = sum(1 for c in del_cols if left <= c <= right)
                shift_top = sum(1 for r in del_rows if r < top)
                shift_left = sum(1 for c in del_cols if c < left)
                nt = max(1, top - shift_top)
                nl = max(1, left - shift_left)
                nb = max(nt, bottom - shift_top - del_r_cnt)
                nr = max(nl, right - shift_left - del_c_cnt)
                ws.print_area = f'{get_column_letter(nl)}{nt}:{get_column_letter(nr)}{nb}'
            else:
                _expand_print_area_if_needed(ws)
        output = io.BytesIO()
        workbook.save(output)
        output.seek(0)
        return output
    finally:
        workbook.close()


def _fill_sheet(sheet, filler):
    """Retain merges and styles when the shared filler expands detail rows."""
    detail = next((row[0].row for row in sheet.iter_rows()
                   if any(_has_item_placeholder(cell.value) for cell in row)), None)
    merges = list(sheet.merged_cells.ranges)
    new_merges = []
    if detail is not None:
        boundary = filler._find_boundary(sheet, detail, sheet.max_row, sheet.max_column)
        capacity = boundary - detail if boundary else 1
        count = max(1, len(filler.items))
        delta = count - capacity
        source = [(cell.value, copy(cell._style)) for cell in sheet[detail]]
        dimensions = {row: copy(dimension) for row, dimension in sheet.row_dimensions.items() if row >= detail}
        images = [(image, deepcopy(image.anchor)) for image in sheet._images]
        for merged in merges:
            if merged.min_row < detail <= merged.max_row or (merged.min_row == detail and merged.max_row > detail):
                raise ValueError('明细行跨行合并暂不支持浏览器预览，请使用 Excel 模板文件打印')
            if merged.min_row == merged.max_row == detail:
                new_merges.extend((merged.min_col, detail + offset, merged.max_col, detail + offset)
                                  for offset in range(count))
            elif detail < merged.min_row < detail + capacity:
                if merged.max_row >= detail + capacity:
                    raise ValueError('明细示例区跨行合并到页脚，请调整模板后打印')
            else:
                shift = delta if merged.min_row > detail else 0
                new_merges.append((merged.min_col, merged.min_row + shift,
                                   merged.max_col, merged.max_row + shift))
        for merged in merges:
            sheet.unmerge_cells(str(merged))
        # openpyxl does not update print areas on insert_rows; expand them explicitly.
        original_areas = _print_bounds(sheet)
        filler.fill(sheet)
        if not filler.items and capacity > 1:
            sheet.delete_rows(detail + 1, capacity - 1)
        for image, anchor in images:
            if isinstance(anchor, str):
                match = re.fullmatch(r'([A-Z]+)(\d+)', anchor)
                if match and int(match[2]) >= detail + capacity:
                    anchor = f'{match[1]}{int(match[2]) + delta}'
            else:
                for marker in (getattr(anchor, '_from', None), getattr(anchor, 'to', None)):
                    if marker is not None and marker.row + 1 >= detail + capacity:
                        marker.row += delta
            image.anchor = anchor
        # openpyxl moves cell values, but not row dimensions, on insert/delete.
        for row in list(sheet.row_dimensions):
            if row >= detail:
                del sheet.row_dimensions[row]
        for row, dimension in dimensions.items():
            targets = range(detail, detail + count) if row == detail else (
                [row + delta] if row >= detail + capacity else [])
            for target in targets:
                moved = copy(dimension)
                moved.index = target
                sheet.row_dimensions[target] = moved
        for offset in range(count):
            for index, (value, style) in enumerate(source, 1):
                cell = sheet.cell(detail + offset, index)
                cell._style = copy(style)
                if not _has_item_placeholder(value):
                    filler._set_filled_cell(cell, value, filler.order_value)
        for left, top, right, bottom in new_merges:
            sheet.merge_cells(start_row=top, start_column=left, end_row=bottom, end_column=right)
        if original_areas:
            areas = []
            for left, top, right, bottom in original_areas:
                if top > detail:
                    top += delta
                if bottom >= detail:
                    bottom += delta
                areas.append('%s%d:%s%d' % (get_column_letter(left), top, get_column_letter(right), bottom))
            sheet.print_area = areas
    else:
        filler.fill(sheet)
    from services.excel_print_layout import fit_print_rows
    fit_print_rows(sheet)
