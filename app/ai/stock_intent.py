"""AI-C02 库存查询的结构化模型意图。"""
from ai.schema_meta import get_schema_meta


def _bind_stock_intent(*, _voice_llm_chat, _ai_llm_model, logger):
    def _ai_llm_parse_stock_intent(message):
        """用配置的文本模型解析库存查询意图，输出结构化条件。
        返回 {'name': str, 'color': str|None, 'spec': str|None, 'brand': str|None} 或 None。
        """
        try:
            prompt = f"""你是 WMS 仓库管理系统的意图解析器。用户要查库存，请解析出物料查询条件。

【系统数据说明】
{get_schema_meta('stock')}

用户输入："{message}"

请输出 JSON 格式：
{{
    "name": "物料名称（如：指示灯、铜排、螺丝）",
    "color": "颜色（如：红、黄、蓝、绿、白、黑），没有则为 null",
    "spec": "规格型号（如：6*10、XB2BVM4LC、M8*20），没有则为 null",
    "brand": "品牌（如：施耐德、西门子），没有则为 null"
}}

只输出 JSON，不要其他内容。"""

            reply = _voice_llm_chat(prompt, force_model=_ai_llm_model(purpose='text'))
            if not reply:
                return None

            # 解析 JSON
            import json
            # 尝试提取 JSON 部分
            reply = reply.strip()
            if '```json' in reply:
                reply = reply.split('```json')[1].split('```')[0].strip()
            elif '```' in reply:
                reply = reply.split('```')[1].split('```')[0].strip()

            data = json.loads(reply)
            if not isinstance(data, dict):
                return None

            # 验证必需字段
            if not data.get('name'):
                return None

            return {
                'name': str(data.get('name', '')).strip(),
                'color': str(data.get('color', '')).strip() if data.get('color') else None,
                'spec': str(data.get('spec', '')).strip() if data.get('spec') else None,
                'brand': str(data.get('brand', '')).strip() if data.get('brand') else None,
            }
        except Exception as exc:
            logger.warning('AI stock intent parse failed: %s', exc)
            return None

    return _ai_llm_parse_stock_intent
