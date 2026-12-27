from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ai.tools.registry import get_ai_tool_spec, validate_ai_tool_input


ToolHandler = Callable[[str, dict[str, Any] | None], Any]


def dispatch_registered_tool(
    tool_name: str,
    message: str,
    context: dict[str, Any] | None,
    dispatchers: Mapping[str, ToolHandler],
    logger: Any | None = None,
    manual_confirmation: bool = False,
) -> Any | None:
    if not isinstance(tool_name, str):
        return None
    spec = get_ai_tool_spec(tool_name)
    handler = dispatchers.get(tool_name)
    if not spec or not handler:
        return None
    if spec.confirmation_required and not manual_confirmation:
        if logger is not None:
            logger.warning('AI tool requires manual confirmation before dispatch: %s', tool_name)
        return None
    # None means no page context. Other falsy roots must still be validated.
    context = {} if context is None else context
    validation = validate_ai_tool_input(tool_name, context)
    if not validation.valid:
        if logger is not None:
            logger.warning(
                'AI tool input rejected: %s errors=%s',
                tool_name,
                '; '.join(validation.errors),
            )
        return None
    if spec.handler_name and spec.handler_name != handler.__name__:
        if logger is not None:
            logger.warning(
                'AI tool handler mismatch: %s registry=%s runtime=%s',
                tool_name,
                spec.handler_name,
                handler.__name__,
            )
        return None
    return handler(message, context)


def _bind_registered_tools(dispatchers, logger):
    """AI-C02 绑定当前应用的注册表，保持调度入口和确认策略。"""
    def _ai_dispatch_registered_tool(tool_name, message, context=None):
        return dispatch_registered_tool(tool_name, message, context, dispatchers, logger)

    return _ai_dispatch_registered_tool


def _build_tool_dispatchers(
    *,
    stock_query_response,
    flow_query_response,
):
    """AI-C02 仅登记可执行工具。授权和人工确认仍由分派器核验。"""
    from ai.analysis.master_data_answers import _ai_master_data_insights_response
    from ai.analysis.replenishment_answers import _ai_replenishment_planning_response
    from ai.insights import (
        _ai_warehouse_insights_response,
        _ai_purchase_insights_response,
        _ai_sales_insights_response,
        _ai_admin_insights_response,
    )

    return {
        'warehouse_insights': _ai_warehouse_insights_response,
        'purchase_insights': _ai_purchase_insights_response,
        'sales_insights': _ai_sales_insights_response,
        'replenishment_planning': _ai_replenishment_planning_response,
        'master_data_insights': _ai_master_data_insights_response,
        'admin_insights': _ai_admin_insights_response,
        'stock_query': stock_query_response,  # 独立查库存工具
        'stock_flow_query': flow_query_response,  # 独立流水查询工具（FIX-2026-10-10-F2）
    }
