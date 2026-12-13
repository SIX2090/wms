"""Excel 同号单据可合并明细，不能覆盖首行的单头信息。"""
from datetime import datetime


def import_header_conflict(headers, number, row_number, fields):
    """允许续行省略单头字段。首行为空、后续新增单头字段时也防止静默丢值。"""
    values = {}
    for label, text in fields.items():
        if text and label in ("日期", "预计到货", "期望到货", "交货期限"):
            for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
                try:
                    text = datetime.strptime(text.replace("/", "-"), fmt).date().isoformat()
                    break
                except ValueError:
                    continue
        values[label] = text
    first_row, original = headers.setdefault(number, (row_number, values))
    for label, value in values.items():
        if value and value != original[label]:
            return f"第{row_number}行：单号 {number} 的{label}与第{first_row}行不一致，请统一或分单导入"
    return None
