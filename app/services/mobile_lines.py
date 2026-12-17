"""网页和手持端统一的数量边界和行解析。"""

import math

from utils import parse_float_value


MAX_TRANSACTION_QUANTITY = 1_000_000_000_000


def parse_bounded_number(value, default=0, *, maximum=MAX_TRANSACTION_QUANTITY):
    """Parse a finite non-negative business number within database-safe bounds."""
    if isinstance(value, bool):
        return None
    parsed = parse_float_value(value, default if (value is None or (isinstance(value, str) and not value.strip())) else None)
    if parsed is None or not math.isfinite(float(parsed)):
        return None
    parsed = float(parsed)
    return None if (parsed < 0 or parsed > maximum) else parsed
