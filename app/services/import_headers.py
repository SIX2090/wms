"""Excel 同号单据可合并明细，不能覆盖首行的单头信息。"""
from datetime import date, datetime


EXPIRY_LABELS = ("有效期", "有效日期", "失效日期", "到期", "有效截止日期")


def is_document_date_header(label):
    """交期、生产日期与批次有效期均不能占用单据日期列。"""
    return "日期" in label and not any(part in label for part in EXPIRY_LABELS + (
        "生产日期", "制造日期", "预计到货", "期望日期", "期望到货", "交货", "交期", "交付",
    ))


def parse_import_date(value):
    """仅空单元格返回 None。日期存在但无效时，由入口标明具体的行和列。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = "" if value is None else str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S",
                "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError("日期格式不正确，请使用 YYYY-MM-DD")


def import_header_conflict(headers, number, row_number, fields):
    """允许续行省略单头字段。首行为空、后续新增单头字段时也防止静默丢值。"""
    values = {}
    for label, text in fields.items():
        if text and label in ("日期", "预计到货", "期望到货", "交货期限"):
            try:
                day = parse_import_date(text)
            except ValueError:
                return f"第{row_number}行：{label}格式不正确，请使用 YYYY-MM-DD"
            text = day.isoformat() if day else ""
        values[label] = text
    first_row, original = headers.setdefault(number, (row_number, values))
    for label, value in values.items():
        if value and value != original[label]:
            return f"第{row_number}行：单号 {number} 的{label}与第{first_row}行不一致，请统一或分单导入"
    return None


def _sales_import_dates(headers, number, row_number, fields):
    """销售单的交期允许为空，订单日期缺省为今天。同一来源不能混用不同的单头。"""
    try:
        ordered = parse_import_date(fields['订单日期']) or date.today()
    except ValueError:
        return None, None, f'第{row_number}行：订单日期格式不正确，请使用 YYYY-MM-DD'
    try:
        delivery = parse_import_date(fields['交期'])
    except ValueError:
        return None, None, f'第{row_number}行：交货日期格式不正确，请使用 YYYY-MM-DD'
    if number:
        current = {**fields, '订单日期': ordered, '交期': delivery or ''}
        first, original = headers.setdefault(number, (row_number, current))
        conflicts = [f'{key}「{original[key]}」与「{value}」' for key, value in current.items()
                     if original[key] != value]
        if conflicts:
            return None, None, (f'销售订单 {number} 第 {first} 行与第 {row_number} 行'
                                f'单头冲突：{"；".join(conflicts)}，请核对或拆分订单号')
    return ordered, delivery, None
