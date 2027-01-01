"""AI-C01 助手应答、物料卡片与数据来源的格式化。"""
from ai.policies import detect_ai_high_risk_operation
from datetime import datetime
from flask import jsonify, url_for
from services.stock_primitives import _material_alert_status_values
from utils import normalize_stock_quantity


def _ai_json_response(reply, cards=None, actions=None):
    return jsonify({
        'status': 'success',
        'reply': reply,
        'cards': cards or [],
        'actions': actions or [],
    })


def _ai_data_source_footer(source, scope='当前可见业务数据', tables=None, query_time=None):
    when = query_time or datetime.now()
    table_text = '、'.join(tables or [])
    lines = [
        '',
        '---',
        f'数据来源：{source}' + (f'（{table_text}）' if table_text else ''),
        f'查询时间：{when.strftime("%Y-%m-%d %H:%M:%S")}',
        f'查询范围：{scope}',
    ]
    return '\n'.join(lines)


def _ai_append_data_source(reply, source, scope='当前可见业务数据', tables=None):
    text = reply or ''
    if '数据来源：' in text and '查询时间：' in text and '查询范围：' in text:
        return text
    return text + _ai_data_source_footer(source, scope, tables)


def _ai_card(title, meta='', url='', **extra):
    card = {'title': title, 'meta': meta, 'url': url}
    card.update(extra)
    return card


# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
def _ai_material_payload(material, *, quantity=None):
    stock, min_stock, safety_stock, alert_status = _material_alert_status_values(material, stock=quantity)
    if quantity is not None:
        stock = quantity  # 关闭预警时也必须保留分仓结存。
    return {
        'id': material.id,
        'code': material.code or '',
        'name': material.name or '',
        'spec': material.spec or '',
        'unit': material.unit.name if material.unit else '',
        'stock': normalize_stock_quantity(stock),
        'min_stock': normalize_stock_quantity(min_stock),
        'safety_stock': normalize_stock_quantity(safety_stock),
        'alert_status': alert_status,
        'url': url_for('material_list', search=material.code or material.name or ''),
    }


def _ai_permission_denied_text(capability):
    return f'当前账号没有权限使用此 AI 能力（{capability}）'


def _ai_permission_denied_response(capability):
    return _ai_json_response(_ai_permission_denied_text(capability))


def _ai_manual_confirmation_required_text(capability):
    return f'AI 能力 {capability} 只能在人工确认后创建草稿，不能由模型、工具编排器或 Agent 直接执行。'


# AI_FIX_TASK: AI-C01-FIX-DELETE-20261229-001
def _ai_high_risk_denied_response(message, *, only=None):
    operation = detect_ai_high_risk_operation(message)
    if not operation or (only is not None and operation != only):
        return None
    operation_labels = {
        'submit': '提交',
        'audit': '审核/审批/反审',
        'complete': '完成业务单据',
        'void': '作废/冲销',
        'delete': '删除业务单据',
        'stock_write': '直接修改库存',
    }
    label = operation_labels.get(operation, operation)
    return _ai_json_response(
        f'已拒绝 AI 执行“{label}”。这类操作会改变单据状态、库存或审计链，必须由有权限的人员进入业务页面手工确认和执行。AI 可以继续协助查询、检查草稿或生成待人工确认的草稿。',
        actions=[
            {'label': '打开待处理中心', 'url': url_for('pending_documents')},
            {'label': '检查当前草稿', 'url': '#', 'prompt': '检查当前草稿'},
        ],
    )
