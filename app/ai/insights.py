"""AI-C02 各工作台按原有优先级分派。首个命中的响应终止查找。"""
from ai.analysis.admin_answers import _ai_operation_audit_response, _ai_user_permission_response
from ai.analysis.discrepancy_answers import _ai_exception_explain_response, _ai_inventory_discrepancy_response
from ai.analysis.replenishment_answers import _ai_replenishment_planning_response
from ai.analysis.supplier_followup import _ai_supplier_followup_response, _ai_supplier_profile_response
from ai.analysis.task_list import _ai_exception_workbench_response
from ai.analysis.workbench_answers import (
    _ai_agent_patrol_response, _ai_purchase_workbench_response, _ai_sales_workbench_response,
)
from dataclasses import dataclass
from flask import current_app
from typing import Callable


@dataclass(frozen=True)
class InsightHandlers:
    fast_route: Callable
    tool_call: Callable
    flow: Callable
    stock: Callable
    health: Callable
    fixes: Callable


def _ai_warehouse_insights_response(message, context=None):
    handlers = current_app.extensions['wms_insight_handlers']
    _ai_flow_query_response, _ai_stock_query_response = handlers.flow, handlers.stock
    # P3-2026-10-12：规则快速路径最前（模式化问题零 LLM token、毫秒级；
    # SuperSonic 双路解析器模式）。未命中才走 P2 Tool Calling 调度层，
    # 再落回原有 handler 链路。
    response = handlers.fast_route(message, context)
    if response:
        return response
    # P2-2026-10-11：Tool Calling 调度层（调研结论：结构化工具选择比
    # 自由文本 prompt 更精确）。返回 None（未命中/LLM 不可用/输出非法）时
    # 落回原有链路，F1-F3 行为保持不变。
    response = handlers.tool_call(message, context)
    if response:
        return response
    for handler in (
        _ai_flow_query_response,  # FIX-2026-10-10-F2：流水查询优先（"进了多少/用了多少"）
        _ai_stock_query_response,  # 查库存
        _ai_replenishment_planning_response,
        _ai_agent_patrol_response,
        _ai_exception_workbench_response,
        _ai_inventory_discrepancy_response,
        _ai_exception_explain_response,
    ):
        response = handler(message, context)
        if response:
            return response
    return None


def _ai_purchase_insights_response(message, context=None):
    for handler in (
        _ai_replenishment_planning_response,
        _ai_supplier_profile_response,
        _ai_supplier_followup_response,
        _ai_purchase_workbench_response,
    ):
        response = handler(message, context)
        if response:
            return response
    return None


def _ai_sales_insights_response(message, context=None):
    """AI-SALES-F02 销售 insights 总入口：仅 _ai_sales_workbench_response（含 Agent 路径）。"""
    for handler in (
        _ai_sales_workbench_response,
    ):
        response = handler(message, context)
        if response:
            return response
    return None


def _ai_admin_insights_response(message, context=None):
    handlers = current_app.extensions['wms_insight_handlers']
    _ai_system_health_response, _ai_system_fix_list_response = handlers.health, handlers.fixes
    for handler in (
        _ai_system_health_response,
        _ai_system_fix_list_response,
        _ai_user_permission_response,
        _ai_operation_audit_response,
    ):
        response = handler(message, context)
        if response:
            return response
    return None
