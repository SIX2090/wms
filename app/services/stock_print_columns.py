"""Output-only removal of built-in stock price columns."""
from pathlib import Path


def remove_builtin_stock_price_columns(workbook, template_path):
    """Filter only the built-in output copy, retaining custom layouts and valid merges."""
    if not template_path or Path(template_path).name != 'builtin_stock_query_default.xlsx':
        return
    for sheet in workbook.worksheets:
        columns = {cell.column for row in sheet for cell in row
                   if isinstance(cell.value, str) and
                   any(token in cell.value for token in ('{item.price}', '{item.amount}'))}
        if not columns:
            continue
        merges = [merged.bounds for merged in sheet.merged_cells.ranges]
        for merged in list(sheet.merged_cells.ranges):
            sheet.unmerge_cells(str(merged))
        for column in sorted(columns, reverse=True):
            sheet.delete_cols(column)
        for left, top, right, bottom in merges:
            remaining = [column for column in range(left, right + 1) if column not in columns]
            if not remaining:
                continue
            new_left = remaining[0] - sum(column < remaining[0] for column in columns)
            new_right = remaining[-1] - sum(column < remaining[-1] for column in columns)
            if new_left != new_right or top != bottom:
                sheet.merge_cells(start_row=top, end_row=bottom, start_column=new_left, end_column=new_right)
