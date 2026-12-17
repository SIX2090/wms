"""通用单据打印所需的只读明细、状态与展示上下文。"""

from datetime import date, datetime

from flask import render_template

from core.settings import price_dimension_enabled


def _subcontract_status_label(status):
    labels = {
        'pending': '待处理',
        'processing': '加工中',
        'completed': '已完成',
        'cancelled': '已取消',
    }
    return labels.get(status, status or '')


def _subcontract_issue_status_label(status):
    return '待发料' if status == 'pending' else ('已发料' if status == 'completed' else (status or ''))


def _subcontract_receive_status_label(status):
    return '待入库' if status == 'pending' else ('已入库' if status == 'completed' else (status or ''))


def _fmt_date(value):
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d %H:%M')
    if isinstance(value, date):
        return value.strftime('%Y-%m-%d')
    return value or ''


def _operator_name(obj):
    operator = getattr(obj, 'operator', None)
    return operator.username if operator else ''


def _material_unit_name(item):
    material = getattr(item, 'material', None)
    unit = getattr(item, 'unit', None) or (material.unit if material and material.unit else None)
    return unit.name if unit else ''


def _material_row_common(item, quantity=None, price=None, amount=None, remark=None, extra=None):
    material = getattr(item, 'material', None)
    row = {
        'code': material.code if material else getattr(item, 'material_code', '') or '',
        'name': material.name if material else getattr(item, 'material_name', '') or '',
        'spec': material.spec if material else getattr(item, 'spec', '') or '',
        'unit': _material_unit_name(item),
        'quantity': quantity if quantity is not None else getattr(item, 'quantity', 0) or 0,
        'price': price if price is not None else getattr(item, 'price', 0) or 0,
        'amount': amount if amount is not None else getattr(item, 'amount', 0) or 0,
        'remark': remark if remark is not None else getattr(item, 'remark', '') or '',
    }
    if extra:
        row.update(extra)
    return row


def _print_status_label(status):
    labels = {
        'draft': '草稿', 'pending': '草稿', 'confirmed': '已确认',
        'approved': '已审批',
        'rejected': '已驳回',
        'reverted': '已反审', 'reversed': '已撤回', 'shipped': '已发完', 'partial': '部分完成',
        'processing': '加工中',
        'completed': '已完成',
        'closed': '已关闭',
        'cancelled': '已取消', 'void': '已作废',
        'active': '启用',
        'inactive': '停用',
    }
    return labels.get(status, status or '')


def _render_generic_document_print(payload):
    payload.setdefault('print_time', datetime.now())
    payload.setdefault('status_label', _print_status_label(payload.get('status')))
    payload.setdefault('total_quantity', sum(row.get('quantity', 0) or 0 for row in payload.get('rows', [])))
    payload.setdefault('total_amount', sum(row.get('amount', 0) or 0 for row in payload.get('rows', [])))
    if not price_dimension_enabled():
        money = ('单价', '金额', '成本', '加工费', '参考价', '税额', '含税价', '未税价')
        payload['columns'] = [col for col in payload.get('columns', ())
                              if 'money' not in col[2] and not any(word in col[1] for word in money)]
        payload['info'] = [pair for pair in payload.get('info', ()) if not any(word in pair[0] for word in money)]
        payload['total_amount'] = None
    return render_template('document_print.html', doc=payload)
