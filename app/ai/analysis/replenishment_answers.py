"""AI-C12 补货页面、建议卡片和查询工具共用净需求服务。"""
from ai.analysis.consumption import _ai_net_consumption_by_material, _ai_sales_committed_qty_by_material
from ai.analysis.replenishment import _ai_smart_replenishment_report as _service_smart_replenishment_report
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from ai.workbench_intents import _ai_replenishment_triggered
from flask import current_app, url_for
from utils import normalize_stock_quantity


# AI-SUGG-CONF-001（P0-3）：规则型建议的可解释置信度复核阈值。
# 置信度 < 该阈值 → needs_review=True（前端标黄"待复核"）。
# 注意：第一版置信度只用于标黄提示，不用于自动阻断（AGENTS.md R5 低置信回落人工）。
AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD = 0.6


def _ai_smart_replenishment_report(days=30, coverage_days=30, limit=200, only_action=False, warehouse=None):
    """保留路由、旧版适配层和测试入口，每次调用按当前配置解析价格、占用和复核阈值。"""
    return _service_smart_replenishment_report(
        days, coverage_days, limit, only_action, warehouse,
        price_dimension_enabled=current_app.extensions['wms_replenishment_prices'],
        _ai_replenishment_out_qty_by_material=current_app.extensions['wms_replenishment_out'],
        _ai_net_consumption_by_material=_ai_net_consumption_by_material,
        _ai_sales_committed_qty_by_material=_ai_sales_committed_qty_by_material,
        confidence_threshold=current_app.extensions['wms_replenishment_threshold'](),
    )


def _ai_replenishment_planning_response(message, context=None, force=False):
    if not force and not _ai_replenishment_triggered(message):
        return None
    if not _ai_capability_allowed('replenishment_planning'):
        return _ai_permission_denied_response('replenishment_planning')
    report = _ai_smart_replenishment_report(days=30, coverage_days=30, limit=8, only_action=True)
    summary = report['summary']
    cards = []
    for row in report['rows'][:6]:
        days_text = '-' if row['days_of_supply'] is None else normalize_stock_quantity(row['days_of_supply'])
        cards.append({
            'title': f'{row["risk_label"]} {row["code"]} {row["name"]}',
            'meta': (
                f'现存 {normalize_stock_quantity(row["current_stock"])}{row["unit"]}，'
                f'近30天出库 {normalize_stock_quantity(row["outbound_qty"])}{row["unit"]}，'
                f'可用天数 {days_text}，建议补货 {normalize_stock_quantity(row["suggested_qty"])}{row["unit"]}。'
            ),
            'url': url_for('material_list', search=row['code'] or row['name'] or ''),
        })
    estimate = f'，建议金额 {summary["suggested_amount"]:,.2f}' if summary['price_enabled'] else ''
    reply = (
        f'PC端AI补货预测已计算：需要处理 {summary["action_required"]} 项，'
        f'高风险以上 {summary["critical"] + summary["high"]} 项{estimate}。'
        '该结果只读，不会自动生成采购单或改变库存。'
    )
    return _ai_json_response(
        reply,
        cards,
        [
            {'label': '打开补货建议（规则）', 'url': url_for('ai_replenishment_page')},
            {'label': '生成请购草稿', 'url': '#', 'prompt': '生成补货采购申请草稿'},
            {'label': '采购申请列表', 'url': url_for('purchase_request_list')},
        ],
    )
