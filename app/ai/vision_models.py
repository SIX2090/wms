"""AI-C02 视觉请求及设置页连通性测试。"""
import json

import requests

from ai.documents.purchase_context import _ai_context_value
from ai.documents.vision_parsing import _ai_extract_json_object, _ai_vision_parse_extracted
from ai.model_errors import public_failure as _ai_llm_error_message
from ai.model_settings import ModelGateway
from ai.model_usage import _ai_note_usage
from ai.safe_http import UnsafeRedirect
from ai.text_models import _AI_OUTPUT_LIMIT_NOTE



def _bind_vision_models(gateway: ModelGateway, *, logger):
    _ai_llm_configured = gateway.configured
    _ai_llm_endpoint = gateway.endpoint
    _ai_llm_headers = gateway.headers
    _ai_llm_model = gateway.model
    _ai_llm_max_tokens = gateway.max_tokens
    _ai_llm_timeout_seconds = gateway.timeout
    safe_ai_post = gateway.post
    _ai_llm_vision_enabled = gateway.vision_enabled

    def _ai_call_llm_vision(message, images, context=None, system_prompt=None, *, chat_timeout=None):
        """调用视觉大模型识别图片，返回 (reply, extracted, error)。
        extracted 为结构化提取结果（dict 或 None），包含 document_type / items 等。
        可传入自定义 system_prompt 覆盖默认单据提取提示（如拍照识物场景）。
        """
        if not _ai_llm_configured():
            return None, None, '请先启用大模型并保存 API Key'
        if not _ai_llm_vision_enabled():
            return None, None, '系统设置里没有启用图片识别'
        if not images:
            return None, None, '没有收到图片附件'

        page_title = _ai_context_value(context, 'page_title')
        page_url = _ai_context_value(context, 'page_url')
        if not system_prompt:
            system_prompt = (
            '你是仓库管理系统里的AI视觉业务助手。用户会上传仓库系统截图、单据图片、物料照片、标签或异常现场图片。'
            '请结合图片和用户文字判断业务场景，优先识别：物料编码、单号、数量、状态、错误提示、页面位置、需要用户点击的系统入口。'
            '如果图片是系统页面截图，要指出当前页面可能是什么模块，并给下一步操作建议。'
            '涉及真实库存、金额、审批状态时，不要凭图片编造最终结果；应建议到系统对应页面查询或通过已接入工具查询。'
            '回答要简洁直接，像仓库主管指导操作。\n\n'
            '【结构化提取】如果图片包含物料清单、送货单、领料单、出库单、入库单、盘点表、库存调整单或物料标签，'
            '请在回答末尾追加一个 JSON 代码块（用 ```json 包裹），格式如下：\n'
            '```json\n'
            '{"document_type": "in_order", "items": [{"code": "A001", "name": "物料名称", "quantity": 10}], '
            '"order_no": "单号(如有)", "remarks": "备注(如有)", "adjustment_type": "loss"}\n'
            '```\n'
            'document_type 只能选：in_order（入库/送货/采购到货）、out_order（出库/领料/发料）、'
            'transfer（调拨）、check（盘点表）、adjustment（库存调整/盘盈盘亏/报损报废）、label（单个物料标签）、other（其他）。\n'
            '当 document_type 为 adjustment 时，必须输出 adjustment_type 字段，取值：loss（盘亏/报废/损耗）或 surplus（盘盈/溢余）。\n'
            'quantity 必须是数字（正数表示实际数量，系统会按 adjustment_type 自动加正负号）。无法识别的字段留空或省略。items 为空数组时也要输出。'
        )
        user_content = [{'type': 'text', 'text': (message or '请分析这张图片，指出和仓库业务相关的问题及下一步操作。')[:1200]}]
        if page_title or page_url:
            user_content.append({'type': 'text', 'text': f'当前系统页面：{page_title or "-"} {page_url or ""}'.strip()})
        for image in images:
            user_content.append({'type': 'image_url', 'image_url': {'url': image['data_url']}})

        payload = {
            'model': _ai_llm_model(purpose='vision'),
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_content},
            ],
            'temperature': 0.2,
            'max_tokens': min(max(_ai_llm_max_tokens(), 200), 2000 if chat_timeout is not None else 1200),
        }
        headers = _ai_llm_headers()
        # 助手聊天遵守界面设置，独立 OCR 保留原有等待预算。
        vision_timeout = chat_timeout if chat_timeout is not None else max(_ai_llm_timeout_seconds(), 120)

        # 仅使用配置的视觉模型。外层重试也不得切换模型。
        try:
            response = safe_ai_post(
                _ai_llm_endpoint(),
                headers=headers,
                json=payload,
                astra_effort='high',
                timeout=vision_timeout,
            )
            if not response.ok:
                from services.document_ocr_feedback import public_ocr_error_message
                return None, None, public_ocr_error_message(_ai_llm_error_message(response))
            response.raise_for_status()
            data = response.json()
            _ai_note_usage(data)
            content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            if (data.get('choices') or [{}])[0].get('finish_reason') == 'length':
                # 未完整返回的识别结果不能用于提取单据或生成草稿。
                if chat_timeout is None:
                    return None, None, _AI_OUTPUT_LIMIT_NOTE.strip()
                return content + _AI_OUTPUT_LIMIT_NOTE, None, ''
            if not content:
                return None, None, '图片识别未返回内容，请稍后重试'
            reply, extracted = _ai_vision_parse_extracted(content)
            if not extracted:
                bare = _ai_extract_json_object(content)
                if isinstance(bare, dict):
                    extracted = bare
                    json_str = json.dumps(bare, ensure_ascii=False)
                    reply = reply.replace(json_str, '').strip()
            if not reply.strip() and not extracted:
                return None, None, '图片识别没有可用结果，请手动核对'
            return reply, extracted, ''
        except UnsafeRedirect:
            return None, None, '图片识别服务重定向超出原始服务，已停止'
        except requests.exceptions.Timeout:
            return None, None, '图片识别超时，请稍后重试'
        except Exception as exc:
            logger.warning('AI vision request failed (%s)', type(exc).__name__)
            return None, None, '图片识别服务暂时不可用，请稍后重试'


    def _ai_test_llm_vision(overrides=None):
        if not _ai_llm_configured(overrides):
            return None, '请先启用大模型并保存 API Key'
        if not _ai_llm_vision_enabled(overrides):
            return None, '系统设置里没有启用图片识别'

        payload = {
            'model': _ai_llm_model(overrides, purpose='vision'),
            'messages': [
                {'role': 'system', 'content': '你是图片识别连通性测试助手。只用一句中文回答图片的主要颜色。'},
                {
                    'role': 'user',
                    'content': [
                        {'type': 'text', 'text': '请判断这张测试图片的主要颜色。'},
                        {
                            'type': 'image_url',
                            'image_url': {
                                'url': 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAJ0lEQVR42u3NsQkAAAjAsP7/tF7hIASyp6lTCQQCgUAgEAgEgi/BAjLD/C5w/SM9AAAAAElFTkSuQmCC'
                            },
                        },
                    ],
                },
            ],
            'temperature': 0,
            'max_tokens': min(max(_ai_llm_max_tokens(overrides), 50), 200),
        }
        headers = _ai_llm_headers(overrides)
        try:
            response = safe_ai_post(
                _ai_llm_endpoint(overrides),
                headers=headers,
                json=payload,
                astra_effort='high',
                timeout=max(_ai_llm_timeout_seconds(overrides), 60),
            )
            if not response.ok:
                return None, _ai_llm_error_message(response)
            response.raise_for_status()
            data = response.json()
            content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            if not content:
                return None, '供应商接口返回成功，但 choices[0].message.content 为空'
            return content[:300], ''
        except Exception as exc:
            logger.warning('AI vision test unavailable (%s)', type(exc).__name__)
            return None, '图片识别服务请求失败，请核对配置或服务状态'

    return _ai_call_llm_vision, _ai_test_llm_vision
