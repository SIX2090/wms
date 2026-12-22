"""WMS-AI-THINK-001-ROUTING 识别仓管巡检、采购、供应商和销售工作台问法。分发顺序和授权由调用方负责。"""


def _ai_is_exception_workbench_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    direct_words = (
        '异常工作台', '风险工作台', '异常总览', '异常汇总', '风险总览', '风险清单',
        '仓库异常', '库存风险', '仓库风险', '今天要处理什么', '今天优先处理什么',
        '现在要处理什么', '待处理优先级', '优先处理清单', '主管看板',
    )
    if any(word in compact for word in direct_words):
        return True
    scope_words = ('仓库', '库存', '物料', '单据', 'wms')
    issue_words = ('异常', '风险', '待办', '待处理', '优先级', '要处理', '需要处理')
    return any(word in compact for word in scope_words) and any(word in compact for word in issue_words)


def _ai_is_agent_patrol_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        'agent巡检', 'ai巡检', '自动巡检', '帮我巡检', '巡检仓库', '仓库巡检',
        'agent功能', 'agent检查', '自动检查仓库', '帮我检查仓库', '跑一遍巡检', '今日巡检',
    ))


def _ai_is_purchase_workbench_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    direct_words = (
        '采购工作台', '采购agent', '采购助手', '采购巡检', '采购待办', '采购风险',
        '采购异常', '采购优先级', '采购建议', '补货建议', '到货跟进', '催供应商',
        '采购看板', '采购主管看板',
    )
    if any(word in compact for word in direct_words):
        return True
    return '采购' in compact and any(word in compact for word in ('待办', '逾期', '风险', '异常', '建议', '优先', '巡检', '跟进'))


def _ai_is_purchase_followup_agent_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '采购agent', '采购aiagent', '采购巡检', '采购跟进agent', '到货跟进agent',
        '催供应商agent', '采购自动跟进', '自动催交', '采购任务agent',
    ))


def _ai_is_purchase_request_draft_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '生成补货申请', '生成请购草稿', '生成采购申请草稿', '低库存生成采购申请',
        '低库存转请购', '缺料采购申请', '缺料请购', '补货申请草稿',
        '根据低库存生成采购申请草稿', '按低库存生成请购',
    ))


def _ai_replenishment_triggered(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '补货建议', '补货预测', '缺货预测', '采购建议', '智能补货', '安全库存建议',
        '再订货', 'replenishment', 'shortage forecast', 'stock coverage',
    ))


def _ai_is_supplier_profile_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    supplier_words = ('供应商画像', '供应商评估', '供应商分析', '供应商表现', '供应商风险', '供应商档案',
                      '供应商采购', '供应商到货', '供应商逾期', '这个供应商', '供方画像', '供方评估')
    return any(word in compact for word in supplier_words)


def _ai_is_supplier_followup_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '催供应商', '催货', '催交', '采购催交', '到货催促', '逾期采购催交',
        '生成催货消息', '生成催交通知', '供应商跟进话术', '催到货',
        '提醒供应商发货', '采购跟进消息',
    ))


def _ai_is_sales_workbench_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    direct_words = (
        '销售工作台', '销售agent', '销售助手', '销售巡检', '销售待办', '销售风险',
        '销售异常', '销售优先级', '销售建议', '催发货', '发货跟进', '催客户',
        '销售看板', '销售主管看板',
    )
    if any(word in compact for word in direct_words):
        return True
    return '销售' in compact and any(word in compact for word in ('待办', '逾期', '风险', '异常', '建议', '优先', '巡检', '跟进'))


def _ai_is_sales_followup_agent_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '销售agent', '销售aiagent', '销售巡检', '销售跟进agent', '发货跟进agent',
        '催客户agent', '销售自动跟进', '自动催发货', '销售任务agent',
    ))


def _ai_is_delivery_note_inbound_request(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '送货单入库', '上传送货单', '识别送货单', '送货单图片', '送货单生成入库',
        '送货单生成采购入库', '到货单入库', '来货单入库', '供应商送货单',
        '生成采购入库草稿', '生成采购入库单草稿',
    ))
