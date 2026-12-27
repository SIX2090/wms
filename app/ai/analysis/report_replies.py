"""AI-C12 组装只读库存、供应商和差异分析。价格按请求读取。"""
from flask import url_for

from ai.analysis.consumption import _ai_net_consumption_by_material, _ai_recent_inbound_material_ids
from ai.analysis.inventory_health import (
    _ai_analyze_out_order_anomalies as _service_analyze_out_order_anomalies,
    _ai_inventory_health_report as _service_inventory_health_report,
)
from ai.analysis.stock_reports import (
    _ai_stage4_days_of_supply_report, _ai_stage4_shortage_report,
    _ai_stage4_stocktake_variance_report, _ai_stage4_supplier_performance_report,
)
from ai.inventory_intents import _ai_is_stage4_deep_analysis_question
from ai.reply_cards import _ai_append_data_source, _ai_json_response, _ai_permission_denied_response
from core.settings import get_system_setting_int


def _bind_reports(*, price_dimension_enabled, _ai_capability_allowed):
    def _ai_report_prices_visible():
        from services.price_visibility import PricePurpose, can_expose_price
        return can_expose_price(PricePurpose.REPORT_DISPLAY, price_enabled=price_dimension_enabled())

    def _ai_inventory_health_report(days=30, limit=200, risk_filter='all', warehouse=None):
        return _service_inventory_health_report(
            days, limit, risk_filter, warehouse,
            price_dimension_enabled=price_dimension_enabled,
            _ai_net_consumption_by_material=_ai_net_consumption_by_material,
            _ai_recent_inbound_material_ids=_ai_recent_inbound_material_ids,
        )

    def _ai_analyze_out_order_anomalies(order_id):
        return _service_analyze_out_order_anomalies(order_id, price_dimension_enabled=price_dimension_enabled)

    def _ai_stage4_slow_moving_report(days=None, limit=12):
        from ai.business_reads import _idle_summary
        days = max(1, int(days or get_system_setting_int('stock_idle_days', 90)))
        return '**滞销/呆滞库存分析**\n' + _idle_summary(days, limit=limit)

    def _ai_stage4_deep_analysis_response(message, context=None, force=False):
        if not force and not _ai_is_stage4_deep_analysis_question(message):
            return None
        compact = (message or '').replace(' ', '').lower()
        reports = []
        actions = []
        tables = set()
        source_scope = []

        if any(word in compact for word in ('供应商履约', '供应商交付', '供应商到货', '采购履约', 'supplier_performance')):
            if not _ai_capability_allowed('purchase_insights'):
                return _ai_permission_denied_response('purchase_insights')
            reports.append(_ai_stage4_supplier_performance_report(days=90))
            actions.append({'label': '采购订单', 'url': url_for('purchase_order_list')})
            tables.update(('supplier', 'purchase_order', 'purchase_order_item'))
            source_scope.append('最近90天采购履约')
        else:
            if not _ai_capability_allowed('warehouse_insights'):
                return _ai_permission_denied_response('warehouse_insights')
            if any(word in compact for word in ('可用天数', '预计可用', '还能用几天', '库存覆盖', 'supply_days', 'days_of_supply')):
                reports.append(_ai_stage4_days_of_supply_report(days=30))
                source_scope.append('最近30天消耗和当前库存')
            if any(word in compact for word in ('滞销', '呆滞', '慢动销', '长期未出库', 'slow_moving')):
                reports.append(_ai_stage4_slow_moving_report())
                source_scope.append('按系统呆滞天数核对最后出库和当前库存')
            if any(word in compact for word in ('缺料', '缺货', '短缺', '补货缺口', 'shortage')):
                reports.append(_ai_stage4_shortage_report())
                source_scope.append('当前低库存、在途采购和补货缺口')
            if any(word in compact for word in ('盘点差异', '盘盈盘亏', '差异分析', 'stocktake_variance')):
                reports.append(_ai_stage4_stocktake_variance_report(days=90))
                actions.append({'label': '盘点单', 'url': url_for('check_list')})
                source_scope.append('最近90天盘点差异')
            if not reports:
                reports.extend([
                    _ai_stage4_days_of_supply_report(days=30),
                    _ai_stage4_slow_moving_report(),
                    _ai_stage4_shortage_report(),
                    _ai_stage4_stocktake_variance_report(days=90),
                ])
                source_scope.append('阶段4库存深度分析组合')
            actions.append({'label': '库存查询', 'url': url_for('stock_query')})
            actions.append({'label': '物料档案', 'url': url_for('material_list')})
            tables.update(('material', 'stock_transaction', 'purchase_order', 'purchase_order_item', 'inventory_check', 'inventory_check_item'))

        reply = '\n\n'.join(reports)
        reply += '\n\nAI只做只读分析和入口定位，不自动提交、审核、完成、调整库存或修改主数据。'
        reply = _ai_append_data_source(
            reply,
            '实时数据库查询',
            '；'.join(source_scope) if source_scope else '阶段4深度分析',
            sorted(tables),
        )
        return _ai_json_response(reply, [], actions[:4])

    return (
        _ai_report_prices_visible, _ai_inventory_health_report, _ai_analyze_out_order_anomalies,
        _ai_stage4_slow_moving_report, _ai_stage4_deep_analysis_response,
    )
