"""单据表格读取和导入复用。事务边界仍由调用路由掌握。"""

import io
from datetime import date, datetime

from flask import jsonify, send_file

from db import db
from models import Customer, Material, Supplier, Unit
from services.import_headers import is_document_date_header, parse_import_date
from services.import_validation import InactiveMaterialImportError
from services.material_lookup import find_material_by_name_spec_brand
from utils import parse_float_value, round_to_2_decimals, validate_excel_extension, validate_excel_size


def reuse_material_by_name_spec(code, name, spec=None, brand=None, warnings=None):
    """自动建档兜底：编码查不到时，按「名称 + 规格 + 品牌」复用已有物料。

    命中返回 Material，未命中返回 None（调用方再走新建分支）。

    为什么是「复用 + 提示」而不是「拒绝」或「静默新建」：
      同一张 Excel 里同一个物料被写成两个编码是现场常态 —— 生产库实测 5 组一物
      多码里 4 组的 created_at 相差 0~3 毫秒，就是同一次导入写进去的；最典型的
      一条是入库单 IN26090112 里 115021 入 28、115022 入 2，同一个物料在同一张
      单上被拆成两行、数量也被拆开，按物料统计用量永远加不到一起。
      拒绝整批 → 现场每次导入都要回头改表，实际会逼人放弃导入；
      静默新建 → 继续造一物多码，等于没修。
      复用 + 显式提示是唯一两头都不丢的做法：数量并到同一条物料上，导入结果页
      看得见发生了什么。

    active_only=True：已停用的往往是弃用的重复件，不该被自动匹配带回新单据。
    """
    material = find_material_by_name_spec_brand(
        name, spec, brand=brand, active_only=True)
    if material is None:
        return None
    if warnings is not None:
        warnings.append(
            f'物料编码 {code} 不存在，已按名称+规格复用已有物料 '
            f'{material.code}（{material.name}）')
    return material


def _parse_form_date(value, default=None):
    value = (value or '').strip()
    if not value:
        return default or date.today()
    return datetime.strptime(value, '%Y-%m-%d').date()


def _parse_excel_date(value, default=None):
    """默认值仅用于未填写的日期，禁止用今天替换非法输入。"""
    return parse_import_date(value) or default or date.today()


def _get_excel_cell(row, col_map, key, default=''):
    idx = col_map.get(key)
    if idx is None or idx >= len(row) or row[idx] is None:
        return default
    value = row[idx]
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, date):
        return value.strftime('%Y-%m-%d')
    return str(value).strip()


def _get_excel_number(row, col_map, key, default=0):
    idx = col_map.get(key)
    if idx is None or idx >= len(row) or row[idx] in (None, ''):
        return default
    return round_to_2_decimals(parse_float_value(row[idx], default))


def _find_or_create_unit(name):
    name = (name or '').strip()
    if not name:
        return None
    unit = Unit.query.filter_by(name=name).first() or Unit.query.filter_by(code=name).first()
    if not unit:
        unit = Unit(code=name, name=name)
        db.session.add(unit)
        db.session.flush()
    return unit


def _find_or_create_supplier(name):
    name = (name or '').strip()
    if not name:
        return None
    supplier = Supplier.query.filter_by(name=name).first() or Supplier.query.filter_by(code=name).first()
    if not supplier:
        supplier = Supplier(code=name, name=name)
        db.session.add(supplier)
        db.session.flush()
    return supplier


def _find_or_create_customer(name, contact='', phone=''):
    name = (name or '').strip()
    if not name:
        return None
    customer = Customer.query.filter_by(name=name).first() or Customer.query.filter_by(code=name).first()
    if not customer:
        code_base = name if len(name) <= 50 else f'CUS-{Customer.query.count() + 1:03d}'
        code = code_base
        if Customer.query.filter_by(code=code).first():
            code = f'CUS-{Customer.query.count() + 1:03d}'
        customer = Customer(code=code, name=name, contact=contact or '', phone=phone or '')
        db.session.add(customer)
        db.session.flush()
    else:
        if contact and not customer.contact:
            customer.contact = contact
        if phone and not customer.phone:
            customer.phone = phone
    return customer


def _find_or_create_material(code, name='', spec='', unit_name='', warnings=None):
    code = (code or '').strip()
    if not code:
        return None
    material = Material.query.filter_by(code=code).first()
    if material and material.status == 'inactive':
        raise InactiveMaterialImportError(f'物料 {code} 已停用，不能导入新单据')
    unit = _find_or_create_unit(unit_name)
    if not material:
        # 2026-09-25（判重收敛）：编码查不到时先按名称+规格复用已有物料，
        # 避免「同一物料换个编码就再建一条」。口径见 reuse_material_by_name_spec。
        material = reuse_material_by_name_spec(code, name, spec, warnings=warnings)
    if not material:
        material = Material(
            code=code,
            name=(name or '').strip() or code,
            spec=(spec or '').strip(),
            unit_id=unit.id if unit else None,
            stock=0,
            min_stock=0,
            price=0
        )
        db.session.add(material)
        db.session.flush()
    else:
        if name and not material.name:
            material.name = name
        if spec and not material.spec:
            material.spec = spec
        if unit and not material.unit_id:
            material.unit_id = unit.id
    return material


def _build_col_map(header_row, aliases):
    col_map = {}
    # 追加入出库明细时只取明细备注，旧模板没有该列时按原来的备注列读取。
    if '明细备注' in aliases.get('remark', ()) and '明细备注' in header_row:
        col_map['remark'] = header_row.index('明细备注')
    for idx, header in enumerate(header_row):
        label = str(header or '').strip().lower()
        if not label:
            continue
        for key, patterns in aliases.items():
            if key in col_map:
                continue
            if key == 'delivery_date' and any(alias in label for alias in aliases.get('line_delivery', ())):
                continue
            if key == 'date' and not is_document_date_header(label):
                continue
            if key == 'quantity' and 'scrap_quantity' in aliases and any(
                    str(pattern).lower() in label for pattern in aliases['scrap_quantity']):
                continue
            if any(str(pattern).lower() in label for pattern in patterns):
                col_map[key] = idx
    return col_map


def _workbook_response(filename, sheet_title, columns, rows=None):
    from openpyxl import Workbook
    from utils import _sanitize_excel_cell
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    ws.append(columns)
    for row in rows or []:
        ws.append([_sanitize_excel_cell(cell) for cell in row])
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(output, download_name=filename, as_attachment=True)


def _read_import_sheet(file, aliases):
    # 底层防御：即使调用方漏校验，也阻止非 Excel 文件进入 openpyxl 解析
    _ext_ok, _ext_msg = validate_excel_extension(getattr(file, 'filename', '') or '')
    if not _ext_ok:
        raise ValueError(_ext_msg)
    # m-03：底层兜底，限制 Excel 上传 ≤ 5MB
    _size_ok, _size_msg = validate_excel_size(file)
    if not _size_ok:
        raise ValueError(_size_msg)
    from openpyxl import load_workbook
    wb = load_workbook(file)
    ws = wb.active
    header = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None) or []
    header_row = [str(cell).strip() if cell else '' for cell in header]
    return ws, _build_col_map(header_row, aliases), header_row


def _import_result(name, order_count, item_count=0, skip=0, skip_details=None,
                  extra=None, notes=None):
    """导入结果统一返回。

    notes（2026-09-25）：与 skip_details 分开的**非跳过类提示**（如「编码不存在，
    已复用已有物料」）。混进 skip_details 会被UI 渲染成「跳过 N 行」的一部分，
    语义不对；extra 是 dict 且会整体 update 进 payload，也不能承载列表。
    """
    msg = f'{name}导入成功，共导入 {order_count} 张单据'
    if item_count:
        msg += f'，{item_count} 条明细'
    if skip:
        msg += f'，跳过 {skip} 行'
    payload = {'status': 'success', 'msg': msg, 'count': order_count, 'item_count': item_count}
    _warn_parts = list(skip_details[:20]) if skip_details else []
    _warn_parts.extend(list(notes)[:20] if notes else [])
    if _warn_parts:
        payload['warnings'] = '；'.join(_warn_parts)
    if extra:
        payload.update(extra)
    return jsonify(payload)


def _inventory_line_column(label):
    """进出库整单共用的明细列，按原表头匹配顺序取首项。"""
    if '规格' in label:
        return 'spec'
    if '单位' in label:
        return 'unit'
    if '数量' in label:
        return 'quantity'
    if '单价' in label or '价格' in label:
        return 'price'
    if '金额' in label or '总额' in label:
        return 'amount'
    if '客供' in label:
        return 'customer_supplied'
    return None


class DocumentImportRow:
    """出入库共用的旧表格读取约定；日期在业务路径中解析，不在这里改写。"""

    def __init__(self, row, col_map):
        self.row = row
        self.col_map = col_map

    def _value(self, key):
        idx = self.col_map.get(key)
        return self.row[idx] if idx is not None and 0 <= idx < len(self.row) else None

    def get_val(self, key):
        value = self._value(key)
        return str(value).strip() if value is not None else ''

    def get_num(self, key):
        value = self._value(key)
        if value is None:
            return 0
        try:
            return round_to_2_decimals(value)
        except (ValueError, TypeError):
            return 0


def _inventory_import_dates(rows, col_map, label):
    """按首行锁定业务日。首行日期无效的单号不能由空日期续行另起一张单。"""
    from services.document_line_values import is_future_date

    dates, errors, blocked = {}, {}, {}
    date_col = col_map.get('date')
    for line, row in enumerate(rows, 2):
        number = DocumentImportRow(row, col_map).get_val('order_no')
        if not number or number in dates:
            continue
        if number in blocked:
            errors[line] = f'第{line}行：同单号{number}的第{blocked[number]}行{label}无效，请一起更正'
            continue
        value = row[date_col] if date_col is not None and date_col < len(row) else None
        try:
            day = parse_import_date(value)
        except ValueError:
            blocked[number] = line
            errors[line] = f'第{line}行：{label}格式不正确，请使用 YYYY-MM-DD'
            continue
        if day is not None and is_future_date(day):
            blocked[number] = line
            errors[line] = f'第{line}行：{label}不能晚于今天'
            continue
        dates[number] = day
    return dates, errors


def inbound_date_columns(headers, rows, col_map, dates, errors):
    """整单采购导入在预览和创建主数据前，校验列归属及每行日期。"""
    from openpyxl.utils import get_column_letter
    from services.batch_expiry import _parse_item_expiry_date
    from services.import_headers import EXPIRY_LABELS

    columns = {}
    for index, raw in enumerate(headers):
        name = raw.split('（')[0].split('(')[0].strip(' *＊')
        cell = get_column_letter(index + 1) + '1'
        if name in ('日期', '单据日期', '业务日期', '入库日期', '采购入库日期'):
            key = 'date'
        elif name in EXPIRY_LABELS + ('到期日', '到期日期', '批次有效期', '有效期至', '有效期截止日期'):
            key = 'expiry_date'
        elif name in ('生产日期', '制造日期'):
            key = 'made'
        elif '日期' in raw or any(part in raw for part in EXPIRY_LABELS):
            return f'{cell}：无法识别日期列，请明确入库日期、有效期或生产日期'
        else:
            continue
        if key in columns:
            return f'{cell}：日期列重复，请核对表头'
        columns[key] = index
    for line, row in enumerate(rows, 2):
        number = DocumentImportRow(row, col_map).get_val('order_no')
        for key, column in columns.items():
            value = row[column] if column < len(row) else None
            cell = f'{get_column_letter(column + 1)}{line}'
            if key == 'expiry_date':
                _, error = _parse_item_expiry_date(value)
                if error:
                    return f'{cell}：{error}'
                continue
            if key == 'date' and line in errors:
                return f'{cell}：{errors[line]}'
            try:
                day = parse_import_date(value)
            except ValueError:
                return f'{cell}：{headers[column]}格式不正确，请使用 YYYY-MM-DD'
            if key == 'date' and day and number in dates and day != dates[number]:
                return f'{cell}：同单入库日期与首行不一致'
    return None
