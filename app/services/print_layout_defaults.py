"""标签模板布局规范化。"""


DEFAULT_LABEL_CELLS = [
    {'row': 0, 'col': 0, 'field': 'name', 'style': {'fontSize': 13, 'fontWeight': 'bold', 'textAlign': 'center', 'color': '#111827'}},
    {'row': 1, 'col': 0, 'field': 'barcode', 'barcodeWidth': 55, 'barcodeHeight': 14, 'style': {'fontSize': 10, 'textAlign': 'center', 'color': '#111827'}},
    {'row': 2, 'col': 0, 'field': 'code', 'style': {'fontSize': 10, 'textAlign': 'center', 'color': '#111827'}},
    {'row': 3, 'col': 0, 'field': 'spec', 'style': {'fontSize': 10, 'textAlign': 'left', 'color': '#374151'}},
    {'row': 4, 'col': 0, 'field': 'unit', 'style': {'fontSize': 10, 'textAlign': 'left', 'color': '#374151'}},
]

DEFAULT_LABEL_LAYOUT = {
    'cells': DEFAULT_LABEL_CELLS,
    'rowHeights': [24, 36, 22, 22, 22],
}
for cell in DEFAULT_LABEL_CELLS:
    DEFAULT_LABEL_LAYOUT[f"{cell['row']}-{cell['col']}"] = {
        'field': cell['field'],
        'label': {
            'name': '物料名称',
            'barcode': '条码',
            'code': '物料编码',
            'spec': '规格',
            'unit': '单位',
        }.get(cell['field'], cell['field']),
        'style': cell.get('style', {}),
    }


def _normalize_label_template_layout(layout):
    if not isinstance(layout, dict):
        return {}

    normalized = dict(layout)
    keyed_cells = []
    for key, cell in layout.items():
        if not isinstance(key, str) or '-' not in key or not isinstance(cell, dict):
            continue
        row_text, col_text = key.split('-', 1)
        if not row_text.isdigit() or not col_text.isdigit():
            continue
        field = cell.get('field')
        if not field:
            continue
        keyed_cells.append({
            'row': int(row_text),
            'col': int(col_text),
            'field': field,
            'label': cell.get('label') or field,
            'style': cell.get('style') or {},
            'barcodeWidth': cell.get('barcodeWidth'),
            'barcodeHeight': cell.get('barcodeHeight'),
            'colSpan': cell.get('colSpan') or 1,
        })

    list_cells = normalized.get('cells')
    if keyed_cells and isinstance(list_cells, list) and list_cells:
        # BUG-2026-09-08-001：Excel 风格设计器（material.html）把布局存为 cells 列表，
        # 旧模板设计页（label_template_detail.html）存为 "行-列" 键控条目。
        # 模板若被两个设计器先后编辑，layout 会两种格式并存——此前一旦发现键控
        # 条目就整体丢弃 cells 列表，新设计器摆放的字段（如物料名称）被静默
        # 丢弃、打印不出来。改为合并：列表单元格全部保留（新设计器为当前主用
        # 格式，同坐标冲突时列表优先），键控条目仅补充列表未占用的坐标。
        occupied = {
            (str(cell.get('row')), str(cell.get('col')))
            for cell in list_cells if isinstance(cell, dict)
        }
        merged = list(list_cells)
        for keyed in keyed_cells:
            if (str(keyed['row']), str(keyed['col'])) in occupied:
                continue
            merged.append({
                'row': keyed['row'],
                'col': keyed['col'],
                'text': '[{}]'.format(keyed['label']),
                'field': keyed['field'],
                'label': keyed['label'],
                'style': keyed['style'],
                'barcodeWidth': keyed.get('barcodeWidth'),
                'barcodeHeight': keyed.get('barcodeHeight'),
                'colSpan': keyed.get('colSpan') or 1,
            })
        normalized['cells'] = merged
    elif keyed_cells:
        normalized['cells'] = sorted(keyed_cells, key=lambda item: (item['row'], item['col']))
    elif not isinstance(list_cells, list):
        normalized['cells'] = []
    return normalized
