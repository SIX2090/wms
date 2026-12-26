"""按既有意图展示库存分析、供应商和分类统计。"""
# AI_TASK: AI-C01
from ai.analysis.inventory_answers import (
    _ai_analysis_category_summary,
    _ai_analysis_consumption_trend,
    _ai_analysis_inventory_turnover,
    _ai_analysis_low_stock_report,
    _ai_analysis_supplier,
)
from ai.material_terms import _ai_guess_keyword
from ai.reply_cards import _ai_append_data_source, _ai_json_response


def _analysis_reply(intent, message, params, keyword, *, _ai_analysis_stock_value):
    if intent == 'analysis_turnover':
        from ai.read_queries import _warehouse
        wh, error = _warehouse(message)
        if error:
            return _ai_json_response(error)
        days = params.get('days')
        warehouse = wh.name if wh else None
        category = str(params.get('category') or '').strip() or None
        return _ai_json_response(_ai_analysis_inventory_turnover(days=days, warehouse=warehouse, category=category))

    if intent == 'analysis_stock_value':
        category = str(params.get('category') or '').strip() or None
        reply = _ai_append_data_source(
            _ai_analysis_stock_value(category=category),
            '实时数据库查询',
            '当前库存' + (f'；分类包含 {category}' if category else ''),
            ['material', 'material_category'],
        )
        return _ai_json_response(reply)

    if intent == 'analysis_supplier':
        days = params.get('days')
        warehouse = str(params.get('warehouse') or '').strip() or None
        scope_days = max(1, int(days or 90))
        reply = _ai_append_data_source(
            _ai_analysis_supplier(days=days, warehouse=warehouse),
            '实时数据库查询',
            f'最近{scope_days}天' + (f'；仓库包含 {warehouse}' if warehouse else ''),
            ['supplier', 'in_order'],
        )
        return _ai_json_response(reply)

    if intent == 'analysis_consumption_trend':
        from ai.read_queries import _warehouse
        wh, error = _warehouse(message)
        if error:
            return _ai_json_response(error)
        kw = keyword or _ai_guess_keyword(message)
        if not kw:
            return _ai_json_response('请告诉我物料编码或名称，例如：查 M001 消耗趋势。')
        days = params.get('days')
        warehouse = wh.name if wh else None
        scope_days = max(1, int(days or 30))
        reply = _ai_append_data_source(
            _ai_analysis_consumption_trend(kw, days=days, warehouse=warehouse),
            '实时数据库查询',
            f'物料 {kw}；最近{scope_days}天' + (f'；仓库/库位包含 {warehouse}' if warehouse else ''),
            ['material', 'stock_transaction'],
        )
        return _ai_json_response(reply)

    if intent == 'analysis_low_stock':
        reply = _ai_append_data_source(
            _ai_analysis_low_stock_report(),
            '实时数据库查询',
            '当前库存预警启用范围',
            ['material', 'system_setting'],
        )
        return _ai_json_response(reply)

    if intent == 'analysis_category':
        category = str(params.get('category') or '').strip() or None
        reply = _ai_append_data_source(
            _ai_analysis_category_summary(category=category),
            '实时数据库查询',
            ('分类包含 ' + category) if category else '全部物料分类',
            ['material_category', 'material'],
        )
        return _ai_json_response(reply)
