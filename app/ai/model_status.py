"""AI-C01 文字及视觉能力自检。只回显凭据是否已配置。"""
from flask import url_for
from ai.help_intents import _ai_is_vision_status_question
from ai.reply_cards import _ai_json_response


def _bind_model_status(*, _ai_llm_configured, _ai_llm_model, _ai_llm_api_key, _ai_llm_enabled,
                       _ai_llm_endpoint, _ai_llm_timeout_seconds, _ai_llm_vision_enabled):
    def _ai_model_status_text():
        if _ai_llm_configured():
            return f'当前已启用大模型意图理解，配置模型是 {_ai_llm_model()}。我会先用大模型理解你的仓库业务问题，再由系统后台执行查库存、查单据、生成草稿等操作。'
        return '当前没有启用可用的大模型配置，正在使用本地规则助手。请到“系统管理 - 系统设置 - AI助手参数”填写接口地址、模型名称和 API Key 后测试连接。'

    def _ai_vision_status_response(message, context=None):
        if not _ai_is_vision_status_question(message):
            return None

        llm_enabled = _ai_llm_enabled()
        has_key = bool(_ai_llm_api_key())
        configured = _ai_llm_configured()
        vision_enabled = _ai_llm_vision_enabled()
        ready = configured and vision_enabled
        model = _ai_llm_model()
        try:
            endpoint = _ai_llm_endpoint()
        except RuntimeError:
            endpoint = '外部端点未配置 HTTPS，已暂停外部 AI 调用'
            ready = False
        timeout = _ai_llm_timeout_seconds()

        cards = [
            {
                'title': '大模型连接',
                'meta': '已配置 API Key' if configured else ('未启用大模型' if not llm_enabled else '缺少 API Key'),
                'url': url_for('system_settings_page'),
            },
            {
                'title': '图片识别',
                'meta': '已启用，可上传送货单图片识别' if vision_enabled else '未启用，需要在 AI助手参数中打开“启用图片识别”',
                'url': url_for('system_settings_page'),
            },
            {
                'title': '当前模型',
                'meta': f'{model}；超时 {timeout:g} 秒；接口 {endpoint}',
                'url': url_for('system_settings_page'),
            },
        ]

        missing = []
        if not llm_enabled:
            missing.append('启用 AI 大模型')
        if not has_key:
            missing.append('填写 API Key')
        if not vision_enabled:
            missing.append('打开“启用图片识别”')

        lines = [
            '**识字识图能力自检**',
            f'- 当前状态：{"可用" if ready else "未就绪"}',
            f'- 模型：{model}',
            f'- 图片识别：{"已启用" if vision_enabled else "未启用"}',
            f'- 大模型：{"已启用" if llm_enabled else "未启用"}；API Key：{"已保存" if has_key else "未配置"}',
        ]
        if missing:
            lines.append(f'- 需要处理：{"、".join(missing)}。')
        lines.extend([
            '',
            '送货单拍照建议：整张单据入镜、表头和明细不要裁掉、避免反光和阴影、保持文字水平、优先上传 10MB 以内原图或清晰截图。',
            '识别后系统会先生成草稿或进入确认页；须由有完成权限的经办人打开单据，核对整单后保存办理入库。',
        ])

        actions = [
            {'label': 'AI助手参数', 'url': url_for('system_settings_page')},
            {'label': '上传送货单测试', 'url': '#', 'prompt': '识别送货单图片并生成采购入库单草稿', 'upload': 'delivery-note'},
        ]
        return _ai_json_response('\n'.join(lines), cards, actions)

    return _ai_model_status_text, _ai_vision_status_response
