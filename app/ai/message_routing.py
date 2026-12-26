"""WMS-AI-THINK-001-ROUTING 识别显式模型请求、单据与普通聊天边界。"""
from ai.inventory_intents import _ai_is_stage4_deep_analysis_question


def _ai_should_try_llm_document(message):
    compact = (message or '').replace(' ', '').lower()
    return any(marker in compact for marker in ('gpt识别', 'ai识别', '大模型识别', '智能识别'))


def _ai_should_try_general_chat(message):
    compact = (message or '').strip().replace(' ', '').lower()
    if not compact:
        return False
    if _ai_is_stage4_deep_analysis_question(message):
        return False
    business_words = (
        '库存', '物料', '单号', '单据', '入库', '出库', '领料', '采购', '盘点', '调拨', '待办', '待处理',
        '异常', '预警', '流水', '生成', '创建', '新增', '审核', '客户', '供应商', '仓库', '库位',
        '扫码', '手机', 'app', '条码',
        '缺料', '缺货', '没货', '没有了', '没了', '断货', '用完了', '没有库存',
    )
    if any(word in compact for word in business_words):
        return False
    return True


def _ai_strip_general_chat_marker(message):
    text = (message or '').strip()
    for marker in ('问大模型', '问GPT', '问gpt', 'GPT回答', 'gpt回答', 'GPT聊', 'gpt聊', 'AI聊天', 'ai聊天', '大模型回答', '通用聊天'):
        if text.startswith(marker):
            return text[len(marker):].lstrip('：: ，,')
    return text
