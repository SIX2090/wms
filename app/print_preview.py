# -*- coding: utf-8 -*-
"""打印模板预览示例数据（PRINT-TEMPLATE-F05-A5）。

为模板编辑器的「打印预览」生成类型感知的示例数据：按注册表
（DOC_EXCEL_PRINT_TYPES / TABLE_EXCEL_PRINT_TYPES / LABEL_EXCEL_PRINT_TYPES）
的表头字段与明细列属性路径生成嵌套 dict，叶子值按路径启发式取值；
入库单/出库单（旧模板模型）使用硬编码示例上下文。

返回结构：
    {'order': {...}, 'items': [x3],
     'total_quantity': 30, 'total_amount': 375.0,
     'print_date': 'YYYY-MM-DD', 'today': 'YYYY-MM-DD'}
"""
from __future__ import annotations

from datetime import datetime


_LEGACY_HEADER_FIELDS = {
    'in_order': (
        ('入库单号', 'order_no'), ('日期', 'date'), ('供应商', 'supplier.name'),
        ('供应商联系人', 'supplier.contact'), ('供应商电话', 'supplier.phone'),
        ('供应商地址', 'supplier.address'), ('客户', 'customer'),
        ('仓库', 'warehouse'), ('库位', 'location'), ('用途', 'purpose'),
        ('备注', 'remark'), ('制单人', 'operator.username'),
    ),
    'out_order': (
        ('出库单号', 'order_no'), ('日期', 'date'), ('客户／领用单位', 'customer'),
        ('仓库', 'warehouse'), ('库位', 'location'), ('用途', 'purpose'),
        ('领料人', 'picker'), ('备注', 'remark'), ('制单人', 'operator.username'),
    ),
}
_LEGACY_ITEM_FIELDS = (
    ('物料编码', 'material.code'), ('物料名称', 'material.name'),
    ('规格', 'material.spec'), ('品牌', 'material.brand'), ('单位', 'material.unit.name'),
    ('数量', 'quantity'), ('单价', 'price'), ('金额', 'amount'),
    ('合同编号', 'contract_no'), ('工程名称', 'project_name'), ('明细备注', 'remark'),
)
_INBOUND_ITEM_FIELDS = (('批次号', 'batch_no'), ('有效期', 'expiry_date'), ('箱号', 'box_no'))

# Optional print fields are not additional columns in the existing built-in layouts.
_EXTRA_DOCUMENT_FIELDS = {
    'after_sale_out': ((('库位', 'location'), ('制单人', 'operator.username')),
                       (('工程名称', 'project_name'),)),
    'purchase_request': ((), (('工程名称', 'project_name'),)),
}


def _document_fields(target_code, spec):
    extra_header, extra_items = _EXTRA_DOCUMENT_FIELDS.get(target_code, ((), ()))
    detail_fields = tuple((label, path) for label, path, _ in spec['columns'])
    return tuple(spec['header']) + extra_header, detail_fields + extra_items


def _table_fields(spec):
    fields = {}
    for sheet in spec['sheets']:
        for label, path, _ in sheet['columns']:
            fields.setdefault(path, label)
    return [(label, path) for path, label in fields.items()]


def _dynamic_report_fields(columns):
    from print_display import _field_paths

    allowed = _field_paths('item')
    return [(column['title'], column['field']) for column in columns if column['field'] in allowed]


def build_field_catalog(target_type: str, target_code: str, *, report_columns=()) -> list[dict]:
    """Suggest public fields used by this template type, without changing legacy validation."""
    from doc_print_excel import (DOC_EXCEL_PRINT_TYPES, LABEL_EXCEL_PRINT_TYPES,
                                 TABLE_EXCEL_PRINT_TYPES)
    order_fields, item_fields, totals = (), (), ()
    group = '明细'
    image_fields = []
    if target_type in _LEGACY_HEADER_FIELDS:
        order_fields = _LEGACY_HEADER_FIELDS[target_type]
        item_fields = _LEGACY_ITEM_FIELDS + (_INBOUND_ITEM_FIELDS if target_type == 'in_order' else ())
        totals = ('quantity', 'amount')
    elif target_type == 'document' and target_code in DOC_EXCEL_PRINT_TYPES:
        spec = DOC_EXCEL_PRINT_TYPES[target_code]
        order_fields, item_fields = _document_fields(target_code, spec)
        totals = spec['totals']
    elif target_type in ('report', 'list'):
        spec = TABLE_EXCEL_PRINT_TYPES.get(target_code)
        group = '报表' if target_type == 'report' else '明细'
        if spec and spec['target_type'] == target_type:
            item_fields = _table_fields(spec)
        elif target_type == 'report':
            item_fields = _dynamic_report_fields(report_columns)
    elif target_type == 'label' and target_code in LABEL_EXCEL_PRINT_TYPES:
        spec = LABEL_EXCEL_PRINT_TYPES[target_code]
        group = '标签'
        item_fields = [(label, path) for label, path, _ in spec['columns']]
        barcode_label, barcode_path, _ = spec['barcode_column']
        item_fields.append((barcode_label + '文字', barcode_path))
        image_fields.append({'label': barcode_label + '图片', 'value': '{img_barcode:item.' + barcode_path + '}',
                             'group': group})
        if spec.get('qrcode_column'):
            qr_label, qr_path, _ = spec['qrcode_column']
            image_fields.append({'label': qr_label + '图片', 'value': '{img_qrcode:item.' + qr_path + '}',
                                 'group': group})

    catalog = [{'label': label, 'value': f'{{{scope}.{path}}}', 'group': section}
               for scope, section, fields in (('order', '单据', order_fields), ('item', group, item_fields))
               for label, path in fields]
    catalog.extend(image_fields)
    if 'quantity' in totals:
        catalog.append({'label': '合计数量', 'value': '{total_quantity}', 'group': '汇总'})
    if 'amount' in totals:
        catalog.append({'label': '合计金额', 'value': '{total_amount}', 'group': '汇总'})
    catalog.append({'label': '打印日期', 'value': '{print_date}', 'group': '汇总'})
    return catalog


def _set_path(target: dict, path: str, value) -> None:
    """按 a.b.c 路径把值写入嵌套 dict。"""
    parts = path.split('.')
    node = target
    for part in parts[:-1]:
        nxt = node.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            node[part] = nxt
        node = nxt
    node[parts[-1]] = value


def _sample_value_for_path(path: str, idx: int):
    """按属性路径启发式生成示例值（idx 为明细行号，从 1 开始）。"""
    leaf = path.rsplit('.', 1)[-1]
    today = datetime.now().strftime('%Y-%m-%d')
    if leaf == 'name' and path.startswith('supplier'):
        return '示例供应商有限公司'
    if path == 'supplier.contact':
        return '王经理'
    if path.endswith('phone') or leaf == 'contact':
        return '13800000000' if 'phone' in path else '王经理'
    if leaf == 'address':
        return '深圳市南山区示例路 1 号'
    if 'customer' in path:
        return '示例客户公司'
    if leaf == 'contract_no':
        return 'HT20260825001'
    if leaf.endswith('_no') or leaf in ('order_no', 'check_no', 'transfer_no',
                                        'req_no', 'issue_no', 'receive_no',
                                        'adjustment_no'):
        return f'DJ20260825{idx:03d}'
    if leaf == 'project_name':
        return '示例工程项目'
    if leaf == 'date_cn':
        return datetime.now().strftime('%Y年%m月%d日')
    if leaf == 'seq':
        return idx
    if leaf == 'box_no':
        return f'AP{idx:02d}'
    if 'date' in leaf or leaf == 'deadline':
        return today
    if leaf == 'username' or leaf == 'picker':
        return '张三'
    if leaf == 'unit' or path.endswith('unit.name') or leaf == 'unit_name':
        return '个'
    if leaf == 'barcode':
        return f'6901234{idx:05d}'
    if leaf == 'code':
        return f'M{idx:04d}'
    if leaf == 'name' and ('material' in path or path == 'name'):
        return f'示例物料{idx}'
    if leaf == 'spec':
        return '6204-2RS'
    if leaf == 'brand':
        return 'SKF'
    if leaf == 'warehouse' or leaf.endswith('warehouse'):
        return '主仓库'
    if leaf in ('location', 'storage_location'):
        return 'A-01-01'
    if leaf == 'status':
        return '已完成'
    if leaf == 'purpose':
        return '生产领用'
    if leaf in ('quantity', 'system_stock', 'actual_stock', 'issued_quantity',
                'received_quantity', 'shipped_quantity', 'returned_quantity',
                'scrap_quantity', 'stock', 'loss', 'difference'):
        return 10
    if leaf == 'price':
        return 12.5
    if leaf == 'amount':
        return 125.0
    if leaf == 'tax_rate':
        return 13
    if leaf == 'category_name':
        return '轴承'
    if leaf == 'supplier_name':
        return '示例供应商有限公司'
    if leaf == 'material_code':
        return f'M{idx:04d}'
    if leaf == 'material_name':
        return f'示例物料{idx}'
    if leaf == 'supplier':
        return '示例供应商有限公司'
    if 'reason' in leaf:
        return '示例原因说明'
    if leaf == 'remark':
        return '示例备注'
    if leaf in ('adjustment_type',):
        return '盘盈'
    if leaf in ('production_order',):
        return 'MO20260825001'
    if leaf in ('contact',):
        return '王经理'
    return f'示例{leaf}{idx}'


def _build_items(paths, count=3):
    """按明细列属性路径生成 count 行示例 item dict。"""
    items = []
    for idx in range(1, count + 1):
        item = {}
        for path in paths:
            _set_path(item, path, _sample_value_for_path(path, idx))
        items.append(item)
    return items


def _inout_order_preview():
    """入库单/出库单（旧模板模型）的硬编码示例上下文。"""
    today = datetime.now().strftime('%Y-%m-%d')
    order = {
        'order_no': 'RK20260825001',
        'date': today,
        'supplier': {'name': '示例供应商有限公司', 'contact': '王经理',
                     'phone': '13800000000', 'address': '深圳市南山区示例路 1 号'},
        'customer': '示例客户公司',
        'purpose': '生产领用',
        'remark': '示例备注',
        'picker': '张三',
        'operator': {'username': 'admin'},
        'warehouse': '主仓库',
        'location': 'A-01-01',
    }
    items = []
    for idx in range(1, 4):
        items.append({
            'material': {'code': f'M{idx:04d}', 'name': f'示例物料{idx}',
                         'spec': '6204-2RS', 'brand': 'SKF',
                         'unit': {'name': '个'}},
            'quantity': 10, 'price': 12.5, 'amount': 125.0,
            'contract_no': 'HT20260825001', 'project_name': '示例工程项目',
            'batch_no': f'PC{idx:04d}', 'expiry_date': today, 'box_no': f'{idx:04d}',
            'remark': '示例备注',
            'barcode': f'6901234{idx:05d}', 'code': f'6901234{idx:05d}',
        })
    return {'order': order, 'items': items,
            'total_quantity': 30, 'total_amount': 375.0,
            'print_date': today, 'today': today}


def build_preview_context(target_type: str, target_code: str, *, report_columns=(), show_price=None) -> dict:
    """按模板归属类型生成打印预览示例上下文。

    target_type: document / list / report / label / in_order / out_order
    未知类型回退为通用空上下文（order/items 仍可用，占位符显示原文）。
    """
    if show_price is None:
        show_price = True
    today = datetime.now().strftime('%Y-%m-%d')
    if target_type in ('in_order', 'out_order'):
        ctx = _inout_order_preview()
        if not show_price:
            ctx['total_amount'] = ''
            for it in ctx.get('items', []):
                it['price'] = ''
                it['amount'] = ''
        return ctx

    order = {}
    item_paths = []
    if target_type == 'document':
        from doc_print_excel import DOC_EXCEL_PRINT_TYPES
        spec = DOC_EXCEL_PRINT_TYPES.get(target_code)
        if spec:
            header_fields, detail_fields = _document_fields(target_code, spec)
            for _, path in header_fields:
                _set_path(order, path, _sample_value_for_path(path, 1))
            item_paths = [path for _, path in detail_fields]
    elif target_type in ('list', 'report'):
        from doc_print_excel import TABLE_EXCEL_PRINT_TYPES
        spec = TABLE_EXCEL_PRINT_TYPES.get(target_code)
        if spec and spec['target_type'] == target_type:
            item_paths = [path for _, path in _table_fields(spec)]
        elif target_type == 'report':
            item_paths = [path for _, path in _dynamic_report_fields(report_columns)]
    elif target_type == 'label':
        from doc_print_excel import LABEL_EXCEL_PRINT_TYPES
        spec = LABEL_EXCEL_PRINT_TYPES.get(target_code)
        if spec:
            item_paths = [path for _, path, _w in spec.get('columns', [])]
            barcode_col = spec.get('barcode_column')
            if barcode_col:
                item_paths.append(barcode_col[1])

    items = _build_items(item_paths) if item_paths else []
    if target_type == 'document' and target_code == 'purchase_request':
        for index, item in enumerate(items, 1):
            item.update(sequence=index, material_name=f'示例物料{index}', project_name='示例工程')
        while len(items) < 15:
            items.append({**dict.fromkeys(item_paths, ''), 'sequence': len(items) + 1, 'quantity': '', 'project_name': ''})
    if order:
        if 'operator' not in order:
            order['operator'] = {'username': '张三'}
        if 'date_cn' not in order:
            order['date_cn'] = datetime.now().strftime('%Y年%m月%d日')
    total_amount_val = sum((it.get('amount') or 0) for it in items) if items else 375.0
    context = {
        'order': order,
        'items': items,
        'total_quantity': sum(
            (it.get('quantity') or 0) for it in items) if items else 30,
        'total_amount': total_amount_val,
        'amount_words': '',
        'print_date': today,
        'today': today,
    }
    if target_type == 'document' and target_code == 'sales_out':
        for it in items:
            it['price'] = ''
            it['amount'] = ''
        context['total_amount'] = ''
        context['amount_words'] = ''
    elif not show_price:
        _price_keys = (
            'price', 'amount', 'unit_cost', 'total_cost', 'estimated_price',
            'estimated_amount', 'unit_fee', 'fee_amount', 'untaxed_price',
            'untaxed_amount', 'tax_amount', 'tax_included_amount', 'tax_rate',
        )
        for k in _price_keys:
            if k in order:
                order[k] = ''
        for it in items:
            for k in _price_keys:
                if k in it:
                    it[k] = ''
        context['total_amount'] = ''
        context['amount_words'] = ''
    return context
