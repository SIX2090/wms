"""通用单据打印所需的只读明细、状态与展示上下文。"""

from datetime import date, datetime
import logging
import re

from flask import render_template
from markupsafe import escape

from core.settings import price_dimension_enabled
from utils import sanitize_print_html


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
    from services.packing import _pack_note
    row['remark'] = _pack_note(item, row['remark'])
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


def _normalize_html_template_content(content):
    content = (content or '').strip()
    if not content:
        return ''
    # Older help text documented {order.order_no}; support it while also accepting Jinja {{ ... }} and {% ... %}.
    return re.sub(
        r'(?<!\{)\{(?![%#\{])\s*((?:order|item|template|now)\b[\w\.\|\'"\(\), =+\-*/%]*)\s*\}(?!\})',
        r'{{ \1 }}',
        content,
    )


def _render_html_print_content(content, **context):
    content = _normalize_html_template_content(content)
    if not content:
        return ''
    try:
        # 使用沙箱环境渲染用户自定义模板，阻止访问 config、request 等 Flask 上下文敏感对象，
        # 防 SSTI 攻击（仅允许 order/item/template/now 等业务上下文变量）
        from jinja2.sandbox import SandboxedEnvironment
        env = SandboxedEnvironment(autoescape=True, trim_blocks=True, lstrip_blocks=True)
        # 仅暴露业务上下文，不暴露 Flask 全局（config/request/url_for 等）
        template = env.from_string(content)
        rendered = template.render(**context)
        # 渲染后用白名单净化器二次过滤，移除 <script>/<iframe>/on* 事件属性等
        # 危险内容，防止管理员账号被攻破后通过打印模板注入存储型 XSS
        return sanitize_print_html(rendered)
    except Exception as exc:
        logging.getLogger('app').warning(f'打印HTML模板渲染失败: {exc}')
        return f'<div style="color:#b91c1c;border:1px solid #fecaca;padding:12px;">打印模板渲染失败：{escape(str(exc))}</div>'
