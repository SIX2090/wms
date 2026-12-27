"""网页和手持端统一的数量边界和行解析。"""

import math

from utils import parse_float_value


MAX_TRANSACTION_QUANTITY = 1_000_000_000_000
MAX_TRANSACTION_PRICE = 1_000_000_000_000
# BUG-2026-07-29-005: 收紧物料主数据（库存/价格）业务上限到 99999999.99，
# 防止 12 位以上无效值进入下游库存/价格计算。原 1 万亿（1_000_000_000_000）太宽松。
MAX_REASONABLE_STOCK = 99_999_999.99
MAX_REASONABLE_PRICE = 99_999_999.99


def parse_bounded_number(value, default=0, *, maximum=MAX_TRANSACTION_QUANTITY):
    """Parse a finite non-negative business number within database-safe bounds."""
    if isinstance(value, bool):
        return None
    parsed = parse_float_value(value, default if (value is None or (isinstance(value, str) and not value.strip())) else None)
    if parsed is None or not math.isfinite(float(parsed)):
        return None
    parsed = float(parsed)
    return None if (parsed < 0 or parsed > maximum) else parsed
