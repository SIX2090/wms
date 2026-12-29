"""Excel 同号单据可合并明细，不能覆盖首行的单头信息。"""
from datetime import date, datetime


SALES_ORDER_HEADERS = {
    'order_no': ['销售订单号', '订单号', '单据编号'],
    'date': ['订单日期'],
    'customer': ['客户名称', '客户'],
    'delivery_date': ['交货日期', '交期'],
    'line_delivery': ['行交期', '明细交期', '明细交货日期'],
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
