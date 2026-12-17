"""Report quantity and price visibility policies shared by rendering consumers."""
import re


_MONEY = re.compile(r'price|amount|value|cost', re.I)


_PRICE_PLACEHOLDER_RE = re.compile(
    r'\{(?:item|order)\.[^{}]*(?:price|amount|value|cost|tax)[^{}]*\}|\{total_amount\}',
    re.I,
)


def strip_price_placeholders_from_sheet(sheet):
    """Strip price/amount/cost placeholders from a worksheet copy when prices are disabled."""
    for cells in sheet.iter_rows():
        for cell in cells:
            if isinstance(cell.value, str):
                cell.value = _PRICE_PLACEHOLDER_RE.sub('', cell.value)


def visible_report_data(columns, rows, include_prices=True):
    """Hide price dimensions in both default and user-supplied template inputs."""
    if include_prices:
        return columns, rows
    columns = [column for column in columns if column.get('type') != 'money'
               and not _MONEY.search(column.get('field', ''))]
    rows = [{key: value for key, value in row.items() if not _MONEY.search(key)}
            for row in rows]
    return columns, rows


def _report_print_quantity(rows):
    """明细模板的数量合计沿用报表行的单位，单单位仍是 Excel 数值。"""
    from decimal import Decimal
    totals = {}
    for row in rows:
        unit = row.get('unit') or '未设单位'
        totals[unit] = totals.get(unit, Decimal(0)) + Decimal(str(row.get('quantity') or 0))
    if len(totals) <= 1:
        return float(next(iter(totals.values()), 0))
    return ' / '.join(f'{format(totals[u].normalize(), "f")} {u}' for u in sorted(totals))
