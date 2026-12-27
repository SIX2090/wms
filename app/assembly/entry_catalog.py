"""基础模型、配置及原路由辅助接口。AI-C01、AI-R01。"""

from ai.policies import (
    AI_CAPABILITY_BUSINESS_ENDPOINTS,
    AI_CAPABILITY_ROLES,
    ai_capability_requires_manual_confirmation,
    detect_ai_high_risk_operation,
    is_ai_capability_allowed_for_role,
)
from ai.history import AI_CHAT_HISTORY_MAX_TURNS, append_history, clear_history, get_history
from ai.draft_idempotency import (
    configure_ai_draft_idempotency_service,
    get_ai_draft_idempotency_service,
)
from ai.knowledge import is_knowledge_question, search_knowledge_entries
from ai.help_intents import (
    _ai_is_ai_benchmark_roadmap_question,
    _ai_is_master_data_fix_list_question,
    _ai_is_master_data_health_question,
    _ai_is_master_data_import_question,
    _ai_is_operation_audit_question,
    _ai_is_page_navigation_question,
    _ai_is_product_suggestion_question,
    _ai_is_system_api_question,
    _ai_is_system_fix_list_question,
    _ai_is_system_health_question,
    _ai_is_task_list_question,
    _ai_is_user_permission_question,
    _ai_is_vision_status_question,
)
from ai.workbench_intents import (
    _ai_is_agent_patrol_question,
    _ai_is_delivery_note_inbound_request,
    _ai_is_exception_workbench_question,
    _ai_is_purchase_followup_agent_question,
    _ai_is_purchase_request_draft_question,
    _ai_is_purchase_workbench_question,
    _ai_is_sales_followup_agent_question,
    _ai_is_sales_workbench_question,
    _ai_is_supplier_followup_question,
    _ai_is_supplier_profile_question,
    _ai_replenishment_triggered,
)
from ai.inventory_intents import (
    _ai_is_flow_query_question,
    _ai_is_inventory_discrepancy_question,
    _ai_is_stage4_deep_analysis_question,
    _ai_is_stock_query_question,
    _ai_parse_flow_time_range,
)
from ai.prompts import get_prompt_spec
from assembly.blueprints import ModelCalls, mount_blueprints
from ai.streaming import _ai_stream_messages, sse_event, stream_response_payload
from assembly.catalog import mount_catalog, mount_mobile
from assembly.orders import mount_sales, mount_operations
from assembly.assistant import bind_assistant
from assembly.reporting import mount_reporting
from assembly.access import mount_access
from routes.out_order import _out_order_party_label, _out_order_title
from routes.in_order import _in_order_print_title
from routes.purchase_order import purchase_order_read_required

# FIX-2026-10-10：_ai_stock_query_response / _ai_llm_parse_stock_intent 调用
# _voice_llm_chat，但该函数定义在 routes/native_api.py，app.py 此前未导入，
# 运行时 NameError → 查库存 500。94aa806 起 LLM 注入链路一直是坏的。
from routes.native_api import _voice_llm_chat
from ai.tools.registry import get_ai_tool_spec
from ai.schema_meta import get_schema_meta
from ai.query_tools import AI_QUERY_TOOLS, build_tool_call_prompt, validate_tool_call
from ai.documents.sales_draft_validation import (
    SalesLineInfo,
    SalesOrderInfo,
    OutboundDraftInfo,
    build_sales_draft_evidence,
    validate_ai_only_draft,
)
from services.material_label import material_scan_code
from services.warehouse_identity import (WarehouseIdentityError, resolve_warehouse_text,
                                         warehouse_aliases, warehouse_id_or_legacy_text, bin_warehouse_condition)

# Import utility functions
from utils import (
    round_to_2_decimals, format_quantity, parse_float_value, parse_int_value, parse_date_value,
    normalize_stock_quantity, is_stock_sufficient, inventory_alert_status_label,
    serialize_unit, serialize_supplier, serialize_customer, serialize_material, serialize_material_legacy,
    serialize_bom_item, serialize_bom,
    check_stock_sufficient,
    recalculate_order_total,
    get_default_print_template, save_print_template_file, save_upload_image, migrate_legacy_material_images,
    require_role,
    # AI-WMS-FINANCE-ROLE：只读角色（财务）与 PC-P0-03 禁写低权角色（viewer/user）判定
    READ_ONLY_ROLES, READ_ONLY_ALLOWED_POST_ENDPOINTS, READ_ONLY_DENY_MSG,
    READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS,
    WRITE_RESTRICTED_ROLES, WRITE_RESTRICTED_SELF_GATED_ENDPOINTS,
    is_read_only_role, read_only_path_denied,
    validate_excel_extension,
    validate_excel_size,
    MAX_EXCEL_IMPORT_BYTES,
    sanitize_print_html,
    currency_cn, from_json_filter, to_json_filter, range_filter, add_filter
)
from utils import round_money_product
from notifications import init_notification_scheduler as _build_notification_scheduler, notification_manager

# BUG-2026-07-29-002/009: 净化用户输入文本已迁入 app/utils.py（卡片 9A），原位重导出保持兼容。
from utils import sanitize_text_input

# BUG-2026-07-29-003: 统一 API 错误响应（HTTP 400），避免业务校验错误返回 200。
from core.responses import api_error, api_json_error
