"""初始化预览、签名校验与清理共用的表清单，顺序决定依赖处理顺序。"""
from models.ai import (
    AIAcceptanceDailySnapshot, AIAcceptanceEvidencePackage, AIAgentHumanConfirmation,
    AIAgentRetryRecord, AIAgentRunLock, AICleanupLog, AIDocumentJob, AIDraftIdempotency,
    AIFieldFeedback, AIKnowledgeVersion, AIManualFallbackTask, AIMaterialAlias, AIPatrolRule,
    AIPatrolSchedule, AIRequestIdempotency, AIRollbackEvent, AIRolloutAudit, AIRun, AIToolCall,
)
from models.core import (
    ApiToken, LoginLog, MobileApiRequest, Notification, SystemSetting, UserFieldConfig,
)
from models.documents import (
    AdjustmentOrder, AdjustmentOrderItem, AfterSaleOutOrder, AfterSaleOutOrderItem, BOM,
    BOMItem, DocumentPushLine, InOrder, InOrderItem, InventoryCheck, InventoryCheckItem,
    InventoryCheckScan, InventoryCheckScanItem, OpeningStock, OperationLog, OutOrder,
    OutOrderItem, ProductionRequisition, ProductionRequisitionItem, PurchaseOrder,
    PurchaseOrderItem, PurchaseRequest, PurchaseRequestItem, SalesOrder, SalesOrderItem,
    SubcontractIssue, SubcontractIssueItem, SubcontractItem, SubcontractOrder,
    SubcontractProgress, SubcontractReceive, SubcontractReceiveItem, TransferOrder,
    TransferOrderItem,
)
from models.inventory import LocationInventory, StockTransaction, StockTransactionTrace
from models.master_data import (
    Contract, Customer, Department, Employee, Material, MaterialCategory, Supplier, Unit,
    Warehouse,
)
from models.print import InOrderPrintTemplate, LabelTemplate, OutOrderPrintTemplate
from models.wechat import WechatShareConfig, WechatShareDispatch, WechatShareLog


INIT_CONFIRM_PHRASE = '初始化业务数据'

INIT_BUSINESS_TABLES = [
    # 业务单据主表
    ('采购入库单', InOrder),
    ('其他入库单', InOrder),  # 与 InOrder 共表，按 business_type 二次过滤
    ('出库单', OutOrder),
    ('其他出库单', OutOrder),  # 与 OutOrder 共表
    ('调拨单', TransferOrder),
    ('调整单', AdjustmentOrder),
    ('盘点单', InventoryCheck),
    ('盘点扫描单', InventoryCheckScan),
    ('委外订单', SubcontractOrder),
    ('委外发料单', SubcontractIssue),
    ('委外收料单', SubcontractReceive),
    ('委外进度', SubcontractProgress),
    ('生产领料单', ProductionRequisition),
    ('请购单', PurchaseRequest),
    ('采购订单', PurchaseOrder),
    ('销售订单', SalesOrder),
    ('售后出库单', AfterSaleOutOrder),
]

INIT_BUSINESS_ITEM_TABLES = [
    ('采购入库明细', InOrderItem),
    ('出库明细', OutOrderItem),
    ('调拨明细', TransferOrderItem),
    ('调整明细', AdjustmentOrderItem),
    ('盘点明细', InventoryCheckItem),
    ('盘点扫描明细', InventoryCheckScanItem),
    ('委外发料明细', SubcontractIssueItem),
    ('委外收料明细', SubcontractReceiveItem),
    ('委外明细', SubcontractItem),
    ('生产领料明细', ProductionRequisitionItem),
    ('请购明细', PurchaseRequestItem),
    ('采购订单明细', PurchaseOrderItem),
    ('销售订单明细', SalesOrderItem),
    ('售后出库明细', AfterSaleOutOrderItem),
    ('BOM 主表', BOM),
    ('BOM 明细', BOMItem),
]

INIT_INVENTORY_TABLES = [
    ('期初库存', OpeningStock),
    ('库位库存', LocationInventory),
    ('库存流水追溯', StockTransactionTrace),
    ('库存流水', StockTransaction),
    ('单据下推', DocumentPushLine),
]

INIT_LOG_TABLES = [
    ('业务操作日志', OperationLog),
    ('系统通知', Notification),
    ('登录日志', LoginLog),
    ('API Token', ApiToken),
    ('移动 API 请求', MobileApiRequest),
    ('微信分享发送占位', WechatShareDispatch),
    ('微信分享日志', WechatShareLog),
    ('微信分享配置', WechatShareConfig),
    ('系统参数', SystemSetting),
]

INIT_AI_TABLES = [
    ('AI 运行', AIRun),
    ('AI 工具调用', AIToolCall),
    ('AI 请求幂等', AIRequestIdempotency),
    ('AI 草稿幂等', AIDraftIdempotency),
    ('AI 字段反馈', AIFieldFeedback),
    ('AI 知识库版本', AIKnowledgeVersion),
    ('AI Agent 锁', AIAgentRunLock),
    ('AI Agent 重试', AIAgentRetryRecord),
    ('AI 人工确认', AIAgentHumanConfirmation),
    ('AI 清理日志', AICleanupLog),
    ('AI 验收快照', AIAcceptanceDailySnapshot),
    ('AI 证据包', AIAcceptanceEvidencePackage),
    ('AI 回滚事件', AIRollbackEvent),
    ('AI 人工兜底', AIManualFallbackTask),
    ('AI 上线审计', AIRolloutAudit),
    ('AI 物料别名', AIMaterialAlias),
    ('AI 文档任务', AIDocumentJob),
    ('AI 巡检规则', AIPatrolRule),
    ('AI 巡警计划', AIPatrolSchedule),
]

INIT_MASTER_TABLES = [
    ('物料', Material),
    ('物料分类', MaterialCategory),
    ('单位', Unit),
    ('供应商', Supplier),
    ('客户', Customer),
    ('仓库', Warehouse),
    ('部门', Department),
    ('员工', Employee),
    ('合同', Contract),
    ('打印标签模板', LabelTemplate),
    ('入库打印模板', InOrderPrintTemplate),
    ('出库打印模板', OutOrderPrintTemplate),
    ('用户字段配置', UserFieldConfig),
]
