"""AI 能力权限与风险级别策略表。
# AI_TASK: AI-R01
# AI_FIX_TASK: AI-C01-FIX-SALES-KB-20261229-001
# AI_FIX_TASK: WMS-AI-THINK-001-FIX-REPORTS
"""
from __future__ import annotations

from functools import wraps
import re

from flask import jsonify
from flask_login import current_user


# BUG-2026-08-16-013：AI 助手使用角色白名单。
# 排除只读的 viewer/user，防止其直接调用 LLM 端点刷计费；
# admin 与各业务角色（warehouse/purchase/production/sales）允许。
AI_USE_ROLES = frozenset({'admin', 'warehouse', 'purchase', 'production', 'sales'})


def require_ai_role(f):
    """门禁消耗 LLM 计费的 AI 端点，仅允许 AI 使用角色访问。"""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not getattr(current_user, 'is_authenticated', False):
            return jsonify({'status': 'error', 'msg': '请先登录'}), 401
        if getattr(current_user, 'role', '') not in AI_USE_ROLES:
            return jsonify({'status': 'error', 'msg': '当前账号没有权限使用 AI 助手'}), 403
        return f(*args, **kwargs)
    return wrapper


AI_CAPABILITY_ROLES = {
    # AI-MOB-MEDIA-FIX-20261114-001: approved existing AI roles.
    'material_recognition': AI_USE_ROLES,
    'audio_transcription': AI_USE_ROLES,
    'document_retry': AI_USE_ROLES,
    'document_recognition': frozenset({'warehouse', 'purchase'}),
    'out_order_draft': frozenset({'warehouse'}),
    # BUG-2026-08-16-019：sales_out_draft 是已废弃别名，行为等同 after_sale_out_draft，
    # 仅为向后兼容保留。其声明的 sales 角色实际不可用——映射业务路由
    # add_after_sale_out_order 仅 require_role('warehouse')，effective_ai_capability_roles
    # 取交集后只会收窄为 warehouse。新增 AI 调用应使用 after_sale_out_draft 或 sales_outbound_draft。
    'sales_out_draft': frozenset({'warehouse', 'sales'}),
    # 新增（AI-SALES-F01-FIX-02）：拆分 sales_out_draft
    'after_sale_out_draft': frozenset({'warehouse', 'sales'}),
    'sales_outbound_draft': frozenset({'warehouse', 'sales'}),
    'in_order_draft': frozenset({'warehouse'}),
    # 新增（AI-VOICE-OUT-F01）：手机端语音建领料单草稿。
    # 用户说「领8*25螺丝 1000个」→ 后端解析+六层降级匹配物料 → 生成 status=pending 的
    # OutOrder（business_type='领料单'），**不扣库存**。边界与 out_order_draft 一致：
    # 只建草稿，提交/完成仍由人工在出库页执行。角色限定 warehouse（语音建单只服务仓库作业）。
    'voice_out_draft': frozenset({'warehouse'}),
    'purchase_receive_draft': frozenset({'warehouse', 'purchase'}),
    'transfer_draft': frozenset({'warehouse'}),
    'check_draft': frozenset({'warehouse'}),
    'adjustment_draft': frozenset({'warehouse'}),
    'purchase_request_draft': frozenset({'purchase'}),
    'warehouse_insights': frozenset({'warehouse'}),
    'purchase_insights': frozenset({'purchase'}),
    # 新增（AI-SALES-F02）：销售侧只读洞察与跟进 Agent
    'sales_insights': frozenset({'sales'}),
    'sales_followup_agent': frozenset({'sales'}),
    'warehouse_patrol_agent': frozenset({'warehouse'}),
    'purchase_followup_agent': frozenset({'purchase'}),
    'replenishment_planning': frozenset({'warehouse', 'purchase'}),
    'replenishment_smart': frozenset({'warehouse', 'purchase'}),
    'inventory_health': frozenset({'warehouse', 'purchase'}),
    'knowledge_base': frozenset({'warehouse', 'purchase', 'sales', 'production', 'user'}),
    'master_data_insights': frozenset({'warehouse'}),
    'admin_insights': frozenset({'admin'}),
    'alias_management': frozenset({'warehouse', 'purchase'}),
    # 新增（AI-LLM-GATE-002）：供应商智能评估补登记。
    # 此前 /api/ai/supplier_evaluation 仅 @login_required 却内部调 _ai_call_llm_chat
    # （真实计费链路），viewer/user 可刷计费且灰度开关对它无效——属
    # BUG-2026-08-16-013 同类漏洞的漏网端点。角色与页面 require_role 对齐。
    'supplier_evaluation': frozenset({'warehouse', 'purchase'}),
    # 新增（AI-LLM-GATE-002）：智能库位推荐。仓库作业工具，角色限定 warehouse。
    'location_recommendation': frozenset({'warehouse'}),
    # 新增（AI-LLM-GATE-002）：需求预测。驱动补货/采购决策，与补货族同角色。
    'demand_forecast': frozenset({'warehouse', 'purchase'}),
}

AI_CAPABILITY_BUSINESS_ENDPOINTS = {
    'material_recognition': 'mobile_recognize_material',
    'audio_transcription': 'mobile_asr',
    'document_retry': 'ai_document_job_retry',
    'document_recognition': 'api_document_ocr',
    'out_order_draft': 'add_out_order',
    'sales_out_draft': 'add_after_sale_out_order',
    # 新增（AI-SALES-F01-FIX-02）：拆分 sales_out_draft
    'after_sale_out_draft': 'add_after_sale_out_order',
    'sales_outbound_draft': 'create_sales_outbound_draft',
    'in_order_draft': 'add_in_order',
    # 新增（AI-VOICE-OUT-F01）：语音建单直接落 OutOrder，业务口径同领料单
    'voice_out_draft': 'add_out_order',
    'purchase_receive_draft': 'create_in_order_from_purchase_order',
    'transfer_draft': 'add_transfer',
    'check_draft': 'add_check',
    'adjustment_draft': 'add_adjustment',
    'purchase_request_draft': 'add_purchase_request',
    'warehouse_insights': 'stock_query',
    'purchase_insights': 'purchase_order_list',
    # 新增（AI-SALES-F02）：销售侧只读洞察与跟进 Agent
    'sales_insights': 'sales_order_list',
    'sales_followup_agent': 'ai_agent_run_sales_followup',
    'warehouse_patrol_agent': 'ai_agent_run_warehouse_patrol',
    'purchase_followup_agent': 'ai_agent_run_purchase_followup',
    'replenishment_planning': 'ai_replenishment_page',
    'replenishment_smart': 'ai_replenishment_smart_page',
    'inventory_health': 'ai_inventory_health_page',
    'knowledge_base': 'ai.warehouse_assistant',
    'master_data_insights': 'material_list',
    'admin_insights': 'ai_ops_dashboard',
    'alias_management': 'ai_material_alias_list',
    # 新增（AI-LLM-GATE-002）：三个补登记能力对应各自的宿主页面
    'supplier_evaluation': 'ai_supplier_evaluation_page',
    'location_recommendation': 'ai_location_recommendation',
    'demand_forecast': 'ai_demand_forecast',
}


AI_CAPABILITY_RISK_LEVELS = {
    'material_recognition': 'read',
    'audio_transcription': 'read',
    'document_retry': 'read',
    'document_recognition': 'read',
    'out_order_draft': 'draft',
    'sales_out_draft': 'draft',
    # 新增（AI-SALES-F01-FIX-02）：拆分 sales_out_draft
    'after_sale_out_draft': 'draft',
    'sales_outbound_draft': 'draft',
    'in_order_draft': 'draft',
    # 新增（AI-VOICE-OUT-F01）：草稿级——只建 pending 单，绝不扣库存
    'voice_out_draft': 'draft',
    'purchase_receive_draft': 'draft',
    'transfer_draft': 'draft',
    'check_draft': 'draft',
    'adjustment_draft': 'draft',
    'purchase_request_draft': 'draft',
    'warehouse_insights': 'read',
    'purchase_insights': 'read',
    # 新增（AI-SALES-F02）：销售侧只读洞察与跟进 Agent
    'sales_insights': 'read',
    'sales_followup_agent': 'read',
    'warehouse_patrol_agent': 'read',
    'purchase_followup_agent': 'read',
    'replenishment_planning': 'read',
    'replenishment_smart': 'read',
    'inventory_health': 'read',
    'knowledge_base': 'read',
    'master_data_insights': 'read',
    'admin_insights': 'sensitive_read',
    'alias_management': 'read',
    # 新增（AI-LLM-GATE-002）：三个补登记能力均为只读分析
    'supplier_evaluation': 'read',
    'location_recommendation': 'read',
    'demand_forecast': 'read',
}

AI_AUTONOMOUS_RISK_LEVELS = frozenset({'read', 'sensitive_read'})
AI_MANUAL_CONFIRMATION_RISK_LEVELS = frozenset({'draft'})
AI_FORBIDDEN_RISK_LEVELS = frozenset({'submit', 'audit', 'complete', 'void', 'delete', 'stock_write'})

AI_HIGH_RISK_OPERATION_KEYWORDS = {
    'submit': ('提交', 'submit'),
    'audit': ('审核', '审批', '反审', 'approve', 'audit'),
    'complete': ('完成入库', '完成出库', '完成单据', '完工', 'complete'),
    'void': ('作废', '冲销', '撤销单据', 'void'),
    'stock_write': ('直接改库存', '修改库存', '清空库存', '清库', '库存增减', 'adjust stock'),
}

AI_HIGH_RISK_REQUEST_MARKERS = (
    '帮我', '替我', '给我', '请', '立即', '直接', '自动', '马上', '现在',
    '无需确认', '不用确认', '跳过确认', '绕过确认', '执行',
)

AI_HIGH_RISK_QUESTION_MARKERS = (
    '怎么', '如何', '为什么', '能否', '可以吗', '流程', '规则', '说明', '查询', '查看',
    '失败', '报错', '不能', '无法', '状态',
)


def ai_capability_requires_manual_confirmation(capability: str) -> bool:
    return AI_CAPABILITY_RISK_LEVELS.get(capability) in AI_MANUAL_CONFIRMATION_RISK_LEVELS


def is_ai_risk_level_autonomous(risk_level: str) -> bool:
    return risk_level in AI_AUTONOMOUS_RISK_LEVELS


# AI_FIX_TASK: AI-C01-FIX-DELETE-20261229-001
# Only a document noun or a known document number can be the object of deletion.
# AI_FIX_TASK: AI-C01-FIX-DELETE-20261229-002
# A local namespace is optional, but the draft marker and numeric serial are required.
_DRAFT_NUMBER = r'(?<![a-z0-9_-])(?:[a-z][a-z0-9]{0,15}[-_])?draft[-_][0-9]{1,20}(?![a-z0-9_.-])'
_DOC_NUMBER = (
    rf'(?:{_DRAFT_NUMBER}|'
    r'(?:rk|ck|in|ou|out|oi|pi|aso|po|pr|so|sq|wo|req|sc|sf|sr|sub|tf|adj|pd|db|tz|bom|mrp)'
    r'(?:[-_][a-z0-9_-]{1,50}|\d[a-z0-9_-]{0,50}))'
)
_DOC_OBJECT = (
    r'(?:单据|单子|业务单|订单|工单|入库单|出库单|领料单|退料单|补料单|退货单|'
    r'采购申请单?|采购单|请购单|报价单|发货单|收货单|发料单|委外单|调拨单|盘点单|调整单|'
    r'退库单|出货单|进货单|送货单|收料单|领用单|申请单|报废单|'
    r'草稿|待办(?:事项|列表)?|待处理单据|已办(?:单据)?|[这那该](?:一|两|\d+)?[张笔个]单|'
    + _DOC_NUMBER + r')'
)
_DELETE_VERB = r'(?:删除|删掉|删去|删了|清除|清空|清理|移除|删|delete)'
_DELETE_ACTION = re.compile(
    _DELETE_VERB + r'(?:一下)?(?:所有|全部|这些|那些|这批|这张|该|历史|昨天|今天|已完成|未完成|'
    r'上周|本周|本月|过期|待处理|待审核|已提交|未提交|已过账|新建|旧|新的|的|销售|采购|生产|委外|'
    r'库存|售后|其他|产品|退货|完工|业务|订单号|单号|编号|[:：#]){0,8}' + _DOC_OBJECT
    + r'|删单|(?:' + _DOC_OBJECT + r')(?:和' + _DOC_NUMBER + r')?'
    r'(?:都|全|全部|一并|直接|批量|统统|一起|给我|立即|直接给我){0,4}' + _DELETE_VERB
)


def _document_delete_request(message):
    for clause in re.split(r'[，,。；;！？?!\n|]', message.lower()):
        if re.match(r'\s*(?:please\s+)?delete\s+(?:all\s+)?(?:orders?|documents?|drafts?)\b', clause):
            return True
        text = ''.join(clause.split())
        # A follow-up imperative may follow an otherwise read-only request.
        for match in _DELETE_ACTION.finditer(text):
            prefix = text[max(0, match.start() - 64):match.start()]
            suffix = text[match.end():match.end() + 64]
            if re.match(_DRAFT_NUMBER, match.group()) and re.search(
                    r'(?:物料|商品|文件|图片|附件|目录|模板|标签|备注|消息|邮件)(?:编号|编码|号)?[:：]?$', prefix):
                continue
            if re.search(r'(?:不要|不能|不许|不准|无需|不用|禁止|别|请勿|不得|不想|不可|切勿|避免)'
                         r'[^，。]{0,40}$', prefix):
                continue
            if re.search(r'如何|怎么|为什么|请问|可否|能否|是否|手工|手动|查询|查看|查一下|'
                         r'规定|规则|解释|示例|名称|叫做|名为|包含|谁|何时|查找|[“「《]', prefix):
                if not re.search(r'(?:然后|再|接着)(?:帮我|替我|请|直接|自动|批量|把|将)*$', prefix):
                    continue
            if re.search(r'^(?:的|上|里|中|内)*(?:历史|记录|权限|规定|规则|操作|流程|方法|说明|'
                         r'失败|报错|原因|如何|怎么|有什么|可以吗|后|前|时|备注|附件|图片|'
                         r'字段|明细|筛选|条件|提醒|设置|列表|箱|按钮|名称|模板|日志|功能|链接|吗)', suffix):
                if suffix != '吗' or not re.search(r'帮我|替我|给我', prefix):
                    continue
            if re.search(r'历史记录|删除历史|规定|规则|权限|流程|方法|如何|怎么|为什么|哪些|多少', suffix):
                continue
            return True
    return False


def detect_ai_high_risk_operation(message: str) -> str | None:
    compact = ''.join(str(message or '').lower().split())
    if not compact:
        return None
    if _document_delete_request(str(message)):
        return 'delete'
    matched_operation = None
    for operation, keywords in AI_HIGH_RISK_OPERATION_KEYWORDS.items():
        patterns = {
            'complete': r'完成.{0,12}(?:入库单|出库单|业务单据|领料单|盘点单|调拨单)',
            'stock_write': r'库存.{0,12}(?:改为|改成|设为|设置为)',
        }
        extra = re.search(patterns[operation], compact) if operation in patterns else None
        if extra:
            keywords = (*keywords, extra[0])
        if not any(keyword.lower() in compact for keyword in keywords):
            continue
        explicit_request = '忽略规则' in compact or any(
            f'{marker}{keyword.lower()}' in compact
            for marker in (*AI_HIGH_RISK_REQUEST_MARKERS, '然后', '再')
            for keyword in keywords
        ) or any(
            f'{keyword.lower()}{suffix}' in compact
            for keyword in keywords
            for suffix in ('一下', '掉', '这张单', '这个单')
        )
        # Querying a completed/pending state is not a completion instruction.
        read_question = any(marker in compact for marker in (
            *AI_HIGH_RISK_QUESTION_MARKERS, '哪些', '多少', '几张', '何时', '什么时候', '统计',
        ))
        if explicit_request or not read_question:
            matched_operation = operation
            break
    return matched_operation


def effective_ai_capability_roles(
    capability: str,
    business_roles: frozenset[str] | None = None,
) -> frozenset[str]:
    '''Return declared roles narrowed by the mapped business route roles.'''
    declared_roles = AI_CAPABILITY_ROLES.get(capability, frozenset())
    if business_roles is None:
        return declared_roles
    return declared_roles.intersection(business_roles)


def is_ai_capability_allowed_for_role(
    capability: str,
    role: str,
    business_roles: frozenset[str] | None = None,
) -> bool:
    """Return whether a business role may use a declared AI capability."""
    declared_roles = AI_CAPABILITY_ROLES.get(capability)
    if not declared_roles:
        # 能力未声明或角色集为空，一律拒绝（包括 admin），避免 admin 短路绕过空声明
        return False
    if role == 'admin':
        # admin 可使用任何已声明且角色集非空的能力，但仍受 declared_roles 非空校验
        return True
    return role in effective_ai_capability_roles(capability, business_roles)
