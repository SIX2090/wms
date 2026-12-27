"""仓库、库存、期初和单据模型兼容接口。"""

from services.order_numbering import (
    _generate_order_no_locked, _numbering_existing_max, _order_no_from_row, generate_order_no,
    generate_sales_order_no,
)
from services.stock_deduction import _bind_deduction
from services.operation_history import get_recent_operation_logs, log_audit

# ARCH-MODELS-02（2026-09-15）：AI 相关 26 个模型迁至 app/models/ai.py，
# 与 core 等域模块同走 app/models/ 包门面。
from models.ai import (
    AIAcceptanceDailySnapshot,
    AIAcceptanceEvidencePackage,
    AIAgentHumanConfirmation,
    AIAgentRetryRecord,
    AIAgentRunLock,
    AIAgentStep,
    AIAgentTask,
    AICleanupLog,
    AIDocumentAttempt,
    AIDocumentFeedback,
    AIDocumentFieldConfirmation,
    AIDocumentItem,
    AIDocumentJob,
    AIDraftIdempotency,
    AIFieldFeedback,
    AIKnowledgeVersion,
    AIManualFallbackTask,
    AIMaterialAlias,
    AIPatrolAlert,
    AIPatrolRule,
    AIPatrolSchedule,
    AIRequestIdempotency,
    AIRollbackEvent,
    AIRolloutAudit,
    AIRun,
    AIToolCall,
)

# ARCH-MODELS-01（2026-09-15）：64 个核心业务模型已迁至 app/models/ 包（按域分模块）。
# 此处门面导入保持全部 ``from app import <模型名>`` 既有调用点（约 1450 处）零改动。
# 关联历史任务：SYS-AUDIT-010（曾评估 SystemSetting 迁 models.py 后暂缓）；
# AI-REFACTOR-APP-SPLIT（路由拆分先例）。AI 相关 26 个模型仍留守本文件，待 ARCH-MODELS-02。
from models import (
    AdjustmentOrder,
    AdjustmentOrderItem,
    AfterSaleOutOrder,
    AfterSaleOutOrderItem,
    ApiToken,
    BOM,
    BOMItem,
    Contract,
    Customer,
    Department,
    DocumentPushLine,
    Employee,
    ExcelPrintTemplate,
    InOrder,
    InOrderItem,
    InOrderPrintTemplate,
    InventoryCheck,
    InventoryCheckItem,
    InventoryCheckScan,
    InventoryCheckScanItem,
    LabelTemplate,
    LocationInventory,
    LoginLog,
    Material,
    MaterialCategory,
    MaterialImage,
    MobileApiRequest,
    Notification,
    OpeningStock,
    OpeningStockDoc,
    OperationAudit,
    OperationLog,
    OutOrder,
    OutOrderItem,
    OutOrderPrintTemplate,
    PrintDevice,
    PrintJob,
    PrintRouteRule,
    PrintWorkstation,
    ProductionRequisition,
    ProductionRequisitionItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseRequest,
    PurchaseRequestItem,
    SalesOrder,
    SalesOrderItem,
    StockTransaction,
    SubcontractIssue,
    SubcontractIssueItem,
    SubcontractItem,
    SubcontractOrder,
    SubcontractProgress,
    SubcontractReceive,
    SubcontractReceiveItem,
    Supplier,
    SystemSetting,
    TransferOrder,
    TransferOrderItem,
    Unit,
    User,
    UserFieldConfig,
    Warehouse,
    WechatShareConfig,
    WechatShareLog,
    WechatShareDispatch,
    WorkOrder,
    WorkOrderMaterial,
    MrpRun,
    MrpRunItem,
)
from services.stock_primitives import (
    ReportFilterError,
    _alert_status_for,
    _filter_txn_list_by_warehouse_scope,
    _ledger_source_warehouse_getters,
    _ledger_source_warehouse_map,
    _material_stock_unattributed,
    _opening_stock_line_transaction_ids,
    _stock_location_from_warehouse,
    _warehouse_ledger_quantities,
    _warehouse_location_filter_values,
    _wh_stock_guards,
    add_location_inventory_atomic,
    add_stock,
    add_stock_transaction,
    deduct_location_inventory_atomic,
    deduct_stock_atomic,
    get_active_warehouses,
    get_all_warehouses_stock_quantities,
    get_committed_quantities,
    get_warehouse_stock_quantities,
    get_warehouse_stock_quantities_for_materials,
    get_warehouse_txn_delta_map,
    resolve_inventory_warehouse_id,
    resolve_request_warehouse,
    update_location_inventory,
)
from services.document_detail import (
    _other_order_navigation,
    _purchase_returned_quantity_by_source_item,
    _release_document_push_lines,
    _sales_returned_quantity_by_source_item,
    find_pending_sales_outbound_by_source_line,
)
from services.material_lookup import (
    MATERIAL_DEDUPE_KEY_SQL,
    MATERIAL_DEDUPE_UNIQUE_INDEX_DDL,
    MATERIAL_DEDUPE_CONFLICT_SQL,
    find_material_dedupe_conflicts,
    _material_dedupe_expr,
    _material_dedupe_key,
    find_material_by_name_spec_brand,
    material_selectable_filter,
)
from services.opening_stock_legacy import (
    _opening_stock_compat_doc,
    _parse_opening_stock_date,
)
from services.warehouse_scope import _warehouse_document_match_clause
from services.master_defaults import DEFAULT_WAREHOUSES
from services.warehouse_validation import (
    get_warehouse_query_options, resolve_active_inventory_warehouse, validate_inventory_warehouse,
    validate_sales_outbound_warehouse, validate_sales_warehouse,
)

# 卡片 9A（第 4 批）：仓库启用状态校验、默认仓库解析与单据写锁已迁入零 app 依赖底座
# app/services/stock_primitives.py；此处保留原位薄重导出别名以兼容历史调用方与测试。
from services.stock_primitives import (  # noqa: E402
    _acquire_order_write_lock,
    assert_warehouse_active,
    get_default_warehouse,
    is_warehouse_active,
    prefer_default_warehouse,
)
from services.material_payloads import (
    _serialize_adjustment_item_for_form, serialize_material_with_stock,
    serialize_material_without_stock,
)
from services.stock_primitives import resolve_active_sales_warehouse
from services.master_defaults import ensure_default_warehouses as _seed_warehouses
