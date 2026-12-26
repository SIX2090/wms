"""AI-C08 / AI-C11 单据识别任务与 Agent 历史记录的中文显示。"""
import re

from ai.documents.constants import AI_DOC_TYPE_LABELS
from services.ai_feedback_labels import AI_FEEDBACK_ERROR_TYPE_LABELS, AI_FEEDBACK_RATING_LABELS


# ── AI Agent 任务界面中文化（BUG-2026-08-11-007）──────────────────────────
# 历史任务数据（2026-08-11 之前）在 ai_agent_task/ai_agent_step 表里存的是英文，
# 且 agent_type/status/risk_level/tool_name 是枚举码。这里在渲染层统一转中文：
# 新数据由 _ai_run_*_agent 直接写中文，旧数据经 ai_agent_text 过滤器翻译展示。
AI_AGENT_TYPE_LABELS = {
    'warehouse_patrol': '仓库巡检',
    'purchase_followup': '采购跟进',
    'sales_followup': '销售履约跟进',
}
AI_AGENT_TASK_STATUS_LABELS = {
    'running': '运行中',
    'completed': '已完成',
    'failed': '失败',
}
AI_AGENT_STEP_STATUS_LABELS = {
    'pending': '待执行',
    'running': '运行中',
    'completed': '已完成',
    'success': '成功',
    'failed': '失败',
    'skipped': '已跳过',
}
AI_AGENT_RISK_LABELS = {
    'read': '只读',
    'draft': '草稿',
    'write': '写入',
}
AI_AGENT_TOOL_LABELS = {
    'warehouse_insights': '仓库洞察',
    'purchase_insights': '采购洞察',
    'sales_insights': '销售洞察',
    'purchase_request_draft': '采购申请草稿',
    'replenishment_planning': '补货规划',
    'warehouse_patrol_agent': '仓库巡检 Agent',
    'purchase_followup_agent': '采购跟进 Agent',
    'sales_followup_agent': '销售履约跟进 Agent',
    'knowledge_base': '知识库',
    'master_data_insights': '主数据洞察',
    'admin_insights': '管理洞察',
}
_AI_AGENT_LABEL_MAPS = {
    'agent_type': AI_AGENT_TYPE_LABELS,
    'task_status': AI_AGENT_TASK_STATUS_LABELS,
    'step_status': AI_AGENT_STEP_STATUS_LABELS,
    'risk': AI_AGENT_RISK_LABELS,
    'tool': AI_AGENT_TOOL_LABELS,
}

# 历史英文整句（目标/步骤名/数据范围/按钮文案等不含数字的固定串）→ 中文
AI_AGENT_TEXT_ZH = {
    'Warehouse daily patrol: stock risks, pending documents, drafts, and purchase arrival blockers.': '仓库每日巡检：库存风险、待处理单据、草稿阻塞和采购到货阻塞。',
    'Purchase follow-up: overdue orders, due-soon arrivals, pending requests, and low-stock replenishment.': '采购跟进：逾期订单、即将到货、待处理申请和低库存补货。',
    'Sales follow-up: pending shipments, overdue orders, partial-stalled orders, short stock, customer urgency, merge candidates.': '销售履约跟进：待发货、逾期订单、部分发货停滞、缺货、客户催发货和合单候选。',
    'Stock risk scan': '库存风险扫描',
    'Pending document closure scan': '待处理单据闭环扫描',
    'Draft blocker scan': '草稿阻塞扫描',
    'Purchase arrival dependency scan': '采购到货依赖扫描',
    'Open purchase order scan': '在途采购订单扫描',
    'Due-soon arrival scan': '即将到货扫描',
    'Purchase request conversion scan': '采购申请转单扫描',
    'Low-stock replenishment scan': '低库存补货扫描',
    'Open sales order scan': '待发货销售订单扫描',
    'Overdue shipment scan': '逾期发货扫描',
    'Partial stalled scan': '部分发货停滞扫描',
    'Customer urgency scan': '客户催发货扫描',
    'material.stock, min_stock and inventory alert settings': '物料库存、最低库存与库存预警设置',
    'pending inbound, outbound, transfer, stocktake and adjustment documents': '待入库、待出库、调拨、盘点与调整单据',
    'warehouse draft documents only; no submit/audit/complete actions': '仅仓库草稿单据；不执行提交、审核、完成操作',
    'open purchase orders linked to warehouse receiving': '关联仓库收货的在途采购订单',
    'purchase orders with pending or partial status': '待处理或部分入库的采购订单',
    'purchase orders expected within 3 days': '预计 3 天内到货的采购订单',
    'pending and approved purchase requests': '待审批和已审批的采购申请',
    'low-stock materials, open PO remaining quantities, pending purchase requests': '低库存物料、在途采购订单剩余数量、待处理采购申请',
    'sales orders with pending or partial shipment status': '待发货或部分发货的销售订单',
    'sales orders with delivery_date < today': '交货日期早于今天的销售订单',
    'sales orders with shipment_status=partial stalled >7 days': '部分发货且停滞超过 7 天的销售订单',
    'customers with overdue orders needing follow-up message (manual confirmation required)': '有逾期订单、需要跟进话术的客户（需人工确认）',
    'No warehouse draft blockers found.': '未发现仓库草稿阻塞。',
    'Open stock alerts': '打开库存预警',
    'Open pending center': '打开待办中心',
    'Open purchase orders': '打开采购订单',
    'Open purchase requests': '打开采购申请',
    'Create replenishment draft': '创建补货草稿',
    'Open sales orders': '打开销售订单',
    'Open overdue sales orders': '打开逾期销售订单',
    'Open partial stalled sales orders': '打开部分发货停滞订单',
    'Generate customer follow-up message (read-only)': '生成客户跟进话术（只读）',
}

# 历史英文含数字句型（结果/总结）→ 中文，按正则整体替换
AI_AGENT_TEXT_ZH_PATTERNS = [
    (re.compile(r'^Negative stock: (\d+); low stock: (\d+)\.$'), '负库存：\\1 项；低库存：\\2 项。'),
    (re.compile(r'^Pending documents affecting stock closure: (\d+)\.$'), '影响库存闭环的待处理单据：\\1 张。'),
    (re.compile(r'^Open purchase orders: (\d+); overdue: (\d+)\.$'), '在途采购订单：\\1 张；逾期：\\2 张。'),
    (re.compile(r'^Warehouse patrol completed\. Stock risks (\d+), pending documents (\d+), open purchase orders (\d+)\.$'), '仓库巡检完成。库存风险 \\1 项，待处理单据 \\2 张，在途采购订单 \\3 张。'),
    (re.compile(r'^Open orders: (\d+); remaining quantity: ([\d.]+); overdue: (\d+)\.$'), '在途订单：\\1 张；剩余数量：\\2；逾期：\\3 张。'),
    (re.compile(r'^Due-soon purchase orders: (\d+)\.$'), '3 天内到货采购订单：\\1 张。'),
    (re.compile(r'^Purchase requests waiting for approval or conversion: (\d+)\.$'), '待审批或待转单的采购申请：\\1 张。'),
    (re.compile(r'^Low-stock materials requiring review: (\d+)\. Draft creation remains manual or explicit AI draft action\.$'), '需复核的低库存物料：\\1 项。补货草稿仍需人工创建或显式 AI 草稿操作。'),
    (re.compile(r'^Purchase follow-up completed\. Open orders (\d+), overdue (\d+), due soon (\d+), pending requests (\d+)\.$'), '采购跟进完成。在途订单 \\1 张，逾期 \\2 张，3 天内到货 \\3 张，待处理申请 \\4 张。'),
    (re.compile(r'^Open sales orders: (\d+)\.$'), '待发货销售订单：\\1 张。'),
    (re.compile(r'^Overdue sales orders: (\d+)\.$'), '逾期销售订单：\\1 张。'),
    (re.compile(r'^Partial stalled sales orders: (\d+)\.$'), '部分发货停滞销售订单：\\1 张。'),
    (re.compile(r'^Customers with overdue orders: (\d+)\. Customer messages are NEVER sent automatically; manual confirmation is required\.$'), '有逾期订单的客户：\\1 家。催发货话术不会自动发送，需人工确认。'),
    (re.compile(r'^Sales follow-up completed\. Pending (\d+), overdue (\d+), partial stalled (\d+), customers needing follow-up (\d+)\.$'), '销售履约跟进完成。待发货 \\1 张，逾期 \\2 张，部分发货停滞 \\3 张，需跟进客户 \\4 家。'),
]

# 可嵌入长句中的英文片段（历史草稿阻塞结果 "inbound drafts: 2; ..." 等）
AI_AGENT_FRAGMENT_ZH = (
    ('inbound drafts', '入库草稿'),
    ('outbound drafts', '出库草稿'),
    ('transfer drafts', '调拨草稿'),
    ('stocktake drafts', '盘点草稿'),
    ('adjustment drafts', '调整草稿'),
)


def _ai_agent_text_zh(value):
    """AI Agent 任务页自由文本中文化：历史英文数据在渲染层翻译为中文。"""
    if not value:
        return value
    text = str(value)
    if text in AI_AGENT_TEXT_ZH:
        return AI_AGENT_TEXT_ZH[text]
    for pattern, replacement in AI_AGENT_TEXT_ZH_PATTERNS:
        if pattern.match(text):
            return pattern.sub(replacement, text)
    for en, zh in AI_AGENT_FRAGMENT_ZH:
        text = text.replace(en, zh)
    return text


def _ai_agent_label_zh(value, kind):
    """AI Agent 任务页枚举码中文化（agent_type/status/risk_level/tool_name）。"""
    if value is None:
        return value
    return _AI_AGENT_LABEL_MAPS.get(kind, {}).get(str(value), value)


# ── AI 文档任务界面中文化（BUG-2026-08-11-007 同批）──────────────────────────
# AIDocumentJob/AIDocumentAttempt/AIDocumentFeedback/AIRun 表里存的是英文枚举码，
# 在渲染层统一转中文展示。
AI_DOC_SOURCE_LABELS = {
    'text': '文本',
    'excel': 'Excel',
    'ocr_upload': '拍照识别',
    'wechat': '微信',
    'image': '图片',
    'api': '接口',
    'unknown': '未知',
}
AI_DOC_JOB_STATUS_LABELS = {
    'uploading': '上传中',
    'recognizing': '识别中',
    'recognized': '已识别',
    'pending_confirmation': '待确认',
    'draft_created': '已生成草稿',
    'failed': '失败',
    'cancelled': '已取消',
}
AI_DOC_MATCH_STATUS_LABELS = {
    'matched': '已匹配',
    'unmatched': '未匹配',
}
AI_RUN_STATUS_LABELS = {
    'running': '运行中',
    'completed': '已完成',
    'failed': '失败',
}
AI_ROLLOUT_MODE_LABELS = {
    'off': '关闭',
    'allowlist': '白名单',
    'role': '按角色',
    'all': '全部开放',
}
_AI_DOC_LABEL_MAPS = {
    'source': AI_DOC_SOURCE_LABELS,
    'doc_type': AI_DOC_TYPE_LABELS,
    'job_status': AI_DOC_JOB_STATUS_LABELS,
    'match_status': AI_DOC_MATCH_STATUS_LABELS,
    'rating': AI_FEEDBACK_RATING_LABELS,
    'error_type': AI_FEEDBACK_ERROR_TYPE_LABELS,
    'run_status': AI_RUN_STATUS_LABELS,
    'rollout_mode': AI_ROLLOUT_MODE_LABELS,
}


def _ai_doc_label_zh(value, kind):
    """AI 文档任务页枚举码中文化（source/document_type/status/match_status/feedback/run）。"""
    if value is None:
        return value
    return _AI_DOC_LABEL_MAPS.get(kind, {}).get(str(value), value)


def _ai_task_priority_label(score):
    if score >= 90:
        return 'P0'
    if score >= 75:
        return 'P1'
    if score >= 55:
        return 'P2'
    return 'P3'
