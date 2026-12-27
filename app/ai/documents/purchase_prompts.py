"""AI-C10 补货建议交人工确认，AI-R08-F01 送货单提示只引导采购收货。"""
from ai.analysis.replenishment import _ai_purchase_replenishment_candidates, _ai_purchase_replenishment_cards
from ai.ops.assistant_status import _status
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from ai.workbench_intents import _ai_is_delivery_note_inbound_request, _ai_is_purchase_request_draft_question
from core.settings import inventory_alert_enabled
from flask import current_app, url_for
from flask_login import current_user
from utils import round_money_product


def _ai_create_purchase_request_draft_response(message, context=None, force=False):
    if not force and not _ai_is_purchase_request_draft_question(message):
        return None
    if not _ai_capability_allowed('purchase_request_draft'):
        return _ai_permission_denied_response('purchase_request_draft')
    if current_user.role not in ('admin', 'purchase'):
        return _ai_json_response(
            '当前账号没有创建采购申请草稿的权限。请使用采购或管理员账号处理补货请购。',
            [],
            [{'label': '采购工作台', 'url': '#', 'prompt': '采购工作台'}],
        )
    if not inventory_alert_enabled():
        return _ai_json_response(
            '库存预警未启用，无法按低库存生成采购申请草稿。请先到系统设置开启库存预警。',
            [],
            [{'label': 'AI助手参数', 'url': url_for('system_settings_page')}],
        )

    candidates, skipped = _ai_purchase_replenishment_candidates(limit=20)
    if not candidates:
        skip_text = f'\n已跳过：{"；".join(skipped[:8])}。' if skipped else ''
        return _ai_json_response(
            '当前没有需要生成请购草稿的低库存物料。可能已经有待处理请购，或未完成采购订单的待到货数量已覆盖缺口。' + skip_text,
            _ai_purchase_replenishment_cards(limit=8),
            [
                {'label': '物料低库存', 'url': url_for('material_list', stock_filter='low')},
                {'label': '采购申请', 'url': url_for('purchase_request_list')},
            ],
        )

    extracted = {
        'document_type': 'purchase_request',
        'source_text': '低库存补货建议，需采购人员人工确认后生成采购申请草稿。',
        'items': [
            {
                'code': row['material'].code or '',
                'name': row['material'].name or '',
                'spec': row['material'].spec or '',
                'quantity': row['suggested_qty'],
            }
            for row in candidates
        ],
    }
    return current_app.extensions['wms_extracted_draft'](extracted, source='replenishment', context=context)


def _ai_delivery_note_inbound_response(message, context=None, force=False):
    if not force and not _ai_is_delivery_note_inbound_request(message):
        return None
    if not _ai_capability_allowed('purchase_receive_draft'):
        return _ai_permission_denied_response('purchase_receive_draft')
    actions = [
        {'label': '上传送货单图片', 'url': '#', 'prompt': '识别送货单图片并生成采购入库单草稿', 'upload': 'delivery-note'},
        {'label': '采购订单', 'url': url_for('purchase_order_list')},
        {'label': 'AI助手参数', 'url': url_for('system_settings_page')},
    ]
    cards = [{
        'title': '送货单入库 Agent',
        'meta': '上传送货单图片后，系统会识别供应商、单号、物料和数量，匹配采购订单并生成采购入库草稿。',
    }]
    if not _status().vision_enabled():
        return _ai_json_response(
            '送货单入库需要先启用图片识别。请到“系统管理 - 系统设置 - AI助手参数”打开“启用图片识别”，填写支持视觉的模型并测试通过。',
            cards,
            actions,
        )
    if not _status().configured():
        return _ai_json_response(
            '送货单入库需要配置可用的大模型接口和 API Key。配置完成后，点击“上传送货单图片”即可生成采购入库草稿。',
            cards,
            actions,
        )
    return _ai_json_response(
        '请上传或粘贴送货单图片。我会识别图片内容，优先匹配采购订单并生成采购入库单草稿；不会自动完成入库，提交前需要人工核对。',
        cards,
        actions,
    )


def _purchase_request_estimate(row, estimated_price):
    """保留旧请购建议的金额口径供对账。创建单据只走人工确认后的 confirmed_draft。"""
    return round_money_product(row['suggested_qty'], estimated_price)
