"""AI-C02 权限检查、意图分派及业务应答。写入仍由对应草稿服务负责。"""
import re
from datetime import date, timedelta
from urllib.parse import urlencode

from flask import url_for
from sqlalchemy.orm import joinedload

from ai.analysis.discrepancy_answers import _ai_inventory_discrepancy_response
from ai.analysis.material_intent import _material_intent
from ai.analysis.supplier_followup import _ai_supplier_profile_response
from ai.analysis.task_list import _ai_exception_workbench_response, _ai_pending_document_count, _ai_today_summary
from ai.documents.draft_review import _draft_intent_response
from ai.local_replies import _ai_clock_response, _ai_identity_response
from ai.order_lookup import _ai_find_orders, _ai_pending_documents, _partial_order_query
from ai.reply_cards import _ai_json_response, _ai_material_payload, _ai_permission_denied_response
from models import Material
from services.stock_predicates import _material_low_stock_filter


def _bind_intent_dispatch(*, _ai_capability_allowed, _ai_intent_material_params, _ai_supplier_deliveries,
                          _ai_analysis_stock_value, _ai_model_status_text, inventory_alert_enabled,
                          _ai_create_in_order_draft, _ai_create_out_order_draft, _ai_create_check_draft,
                          _ai_create_adjustment_draft, _ai_create_transfer_draft,
                          _ai_agent_patrol_response, _ai_delivery_note_inbound_response):
    def _ai_execute_intent(message, intent_payload, context=None):
        if not intent_payload:
            return None

        intent = intent_payload.get('intent')
        if intent in ('analysis_idle','analysis_turnover','analysis_consumption_trend','query_material','stock_transactions','query_supplier_deliveries'):
            if not _ai_capability_allowed('warehouse_insights'):
                return _ai_permission_denied_response('warehouse_insights')
        if intent == 'analysis_idle':
            from ai.business_reads import _idle_response
            return _idle_response([message])
        identity = _ai_identity_response(message, intent)
        if identity is not None:
            return identity
        params, keyword = _ai_intent_material_params(message, intent, intent_payload)
        context = context or {}

        supplier_profile_response = _ai_supplier_profile_response(message, context)
        if supplier_profile_response:
            return supplier_profile_response

        if intent == 'greeting':
            return _ai_json_response('你好，我是AI助手。你可以问我库存、单据、今日概况、待处理事项，也可以让我生成入库单、领料单、调拨单、盘点单、调整单草稿。')

        if intent == 'model_status':
            return _ai_json_response(_ai_model_status_text())

        if intent == 'current_time':
            return _ai_clock_response(message, intent_payload)

        if intent == 'general_chat':
            return None

        if intent == 'inventory_discrepancy':
            return _ai_inventory_discrepancy_response(message, context)

        if intent == 'today_issued_materials':
            from ai.read_queries import _movement_response
            return _movement_response(message, False)

        if intent == 'today_received_materials':
            from ai.read_queries import is_purchase_arrival_query, today_received_response
            return today_received_response(message, limit=200 if is_purchase_arrival_query(message) else 12)

        if intent == 'query_supplier_deliveries':
            # AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
            from ai.read_queries import _movement_period, today_received_response
            supplier_param = str(params.get('supplier') or '').strip()
            days = params.get('days', 1)
            if type(days) is not int or not 1 <= days <= date.today().toordinal():
                return _ai_json_response('请明确要查最近多少天的供应商送货记录。')
            if not supplier_param or supplier_param not in message:
                return _ai_json_response('请告诉我要查哪个供应商，例如「万通今天送了什么货」。')
            try:
                _, _, period = _movement_period(message)
            except ValueError as exc:
                return _ai_json_response(str(exc))
            # 仅在原话确实指定相同滚动天数时使用旧 days 服务。指定日期、分仓筛选按原话查询。
            if (days == 1 or period != f'最近{days}天'
                    or re.search(r'仓|库房|创建时间|创建日期|完成时间|完成日期|单据日期|业务日期', message)):
                return today_received_response(message, supplier_name=supplier_param, limit=20)
            reply, cards = _ai_supplier_deliveries(supplier_param, days)
            return _ai_json_response(reply, cards, [{'label': '打开入库列表', 'url': '/in_order?' + urlencode({
                'supplier_name': supplier_param, 'status': 'completed', 'date_start': date.today() - timedelta(days=days-1),
                'date_end': date.today()})}])

        if intent == 'today_summary':
            reply, cards = _ai_today_summary()
            return _ai_json_response(reply, cards, [
                {'label': '打开首页看板', 'url': url_for('index')},
                {'label': '查看待处理', 'url': url_for('pending_documents')},
            ])

        draft_handlers = {
            'create_out_order_draft': _ai_create_out_order_draft,
            'create_in_order_draft': _ai_create_in_order_draft,
            'create_transfer_draft': _ai_create_transfer_draft,
            'create_check_draft': _ai_create_check_draft,
            'create_adjustment_draft': _ai_create_adjustment_draft,
        }
        if intent in draft_handlers:
            return _draft_intent_response(intent, *draft_handlers[intent](message))

        if intent == 'find_orders':
            # 模型的推测不能替代用户明确输入的单号。
            if not (_ai_capability_allowed('warehouse_insights') or _ai_capability_allowed('purchase_insights')):
                return _ai_permission_denied_response('warehouse_insights')
            if keyword and keyword.casefold() not in message.casefold():
                return _ai_json_response('请明确要查的单据编号，未采用推测的单号。')
            exact = bool(keyword and re.fullmatch(r'[A-Za-z]+\d{5,}', keyword) and not _partial_order_query(message))
            found_orders, total = _ai_find_orders(keyword or message, exact=exact, with_total=True)
            return _ai_json_response(
                f'找到 {total} 张相关单据，下面列出 {len(found_orders)} 张，可直接打开。' if found_orders else '没有找到相关单据，可以换完整单号再查一次。',
                found_orders,
                [{'label': '全部待处理', 'url': url_for('pending_documents')}],
            )

        if intent == 'stock_alerts':
            low_query = Material.query.options(joinedload(Material.unit)).filter(_material_low_stock_filter())
            negative_query = Material.query.options(joinedload(Material.unit)).filter(Material.stock < 0)
            lows = low_query.order_by(Material.stock.asc()).limit(8).all() if inventory_alert_enabled() else []
            negatives = negative_query.order_by(Material.stock.asc()).limit(8).all()
            low_count = low_query.count() if inventory_alert_enabled() else 0
            negative_count = negative_query.count()
            preview = {item.id: item for item in negatives + lows}
            cards = [_ai_material_payload(item) for item in preview.values()]
            low_text = f'低库存 {low_count} 项' if inventory_alert_enabled() else '库存预警未启用'
            return _ai_json_response(
                f'全仓发现负库存 {negative_count} 项，{low_text}。下面显示前 {len(cards)} 项。',
                cards,
                [{'label': '查看库存预警', 'url': url_for('material_list', stock_filter='low')}],
            )

        if intent == 'pending_documents':
            if not _ai_capability_allowed('warehouse_insights'):
                return _ai_permission_denied_response('warehouse_insights')
            total = _ai_pending_document_count()
            cards = _ai_pending_documents(limit=12)
            return _ai_json_response(
                f'当前找到 {total} 张待处理/待审核单据，按类型预览 {len(cards)} 张。',
                cards,
                [{'label': '打开待处理中心', 'url': url_for('pending_documents')}],
            )

        if intent in {'query_material', 'stock_transactions'}:
            return _material_intent(message, intent, params, keyword, context)

        if intent in (
            'analysis_turnover', 'analysis_stock_value', 'analysis_supplier',
            'analysis_consumption_trend', 'analysis_low_stock', 'analysis_category',
        ):
            from ai.analysis.intent_reply import _analysis_reply
            return _analysis_reply(intent, message, params, keyword, _ai_analysis_stock_value=_ai_analysis_stock_value)

        if intent == 'exception_workbench':
            return _ai_exception_workbench_response(message, context, force=True)

        if intent == 'agent_patrol':
            return _ai_agent_patrol_response(message, context, force=True)

        if intent == 'delivery_note_inbound':
            return _ai_delivery_note_inbound_response(message, context, force=True)

        return None

    return _ai_execute_intent
