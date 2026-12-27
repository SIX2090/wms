"""AI-C07 文本和视觉单据抽取。保留识别字段、超时、重试和失败返回约定。"""
from ai.documents.message_extraction import _ai_try_wechat_document_from_vision_json
from ai.documents.ocr_fields import (
    _ai_collect_vision_ocr_text, _ai_extract_customer_from_text, _ai_normalize_document_extraction,
)
from ai.documents.purchase_context import _ai_context_value
from ai.documents.vision_parsing import _ai_extract_json_object
from ai.model_errors import public_failure as _ai_llm_error_message
from ai.model_settings import ModelGateway


def _bind_document_models(gateway: ModelGateway, *, logger):
    _ai_llm_configured = gateway.configured
    _ai_llm_endpoint = gateway.endpoint
    _ai_llm_headers = gateway.headers
    _ai_llm_model = gateway.model
    _ai_llm_max_tokens = gateway.max_tokens
    _ai_llm_timeout_seconds = gateway.timeout
    _ai_llm_vision_enabled = gateway.vision_enabled
    safe_ai_post = gateway.post

    def _ai_call_llm_document_extract(message):
        if not _ai_llm_configured():
            return None
        text = (message or '').strip()
        if not text:
            return None
        system_prompt = (
            'You are a WMS document extraction engine. Extract warehouse document data from Chinese or mixed-language text. '
            'Return JSON only. Do not explain. Schema: '
            '{"document_type":"in_order|out_order|sales_out_order|transfer|check|adjustment|other",'
            '"customer":"","supplier":"","warehouse":"","from_location":"","to_location":"","remarks":"",'
            '"adjustment_type":"loss|surplus","items":[{"code":"","name":"","spec":"","quantity":0,"unit":"","remark":""}]}. '
            'Rules: delivery note, arrival, supplier shipment, purchase receipt => in_order. '
            'customer shipment, sales outbound, send to customer => sales_out_order. '
            'material picking, production issue => out_order. Transfer/move warehouse => transfer. '
            'Inventory count => check. Scrap, damage, surplus, loss => adjustment. '
            'Convert Chinese numerals and package phrases to numeric quantity when possible. '
            'If material code is absent, put the external material name in name. Keep all uncertain text in remarks.'
        )
        payload = {
            'model': _ai_llm_model(purpose='document'),
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': text[:2000]},
            ],
            'temperature': 0,
            'max_tokens': min(max(_ai_llm_max_tokens(), 300), 1200),
        }
        request_payload = dict(payload, response_format={'type': 'json_object'})
        headers = _ai_llm_headers()
        try:
            response = safe_ai_post(
                _ai_llm_endpoint(),
                headers=headers,
                json=request_payload,
                astra_effort='high',
                timeout=max(_ai_llm_timeout_seconds(), 20),
            )
            if response.status_code == 400 and 'response_format' in response.text.lower():
                response = safe_ai_post(
                    _ai_llm_endpoint(),
                    headers=headers,
                    json=payload,
                    astra_effort='high',
                    timeout=max(_ai_llm_timeout_seconds(), 20),
                )
            if not response.ok:
                logger.warning('AI document extraction failed: %s', _ai_llm_error_message(response))
                return None
            data = response.json()
            content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            extracted = _ai_extract_json_object(content)
            if not isinstance(extracted, dict):
                return None
            normalized = _ai_normalize_document_extraction(extracted, source_text=text)
            if not normalized:
                return None
            normalized['extracted_by'] = 'llm'
            if not normalized.get('customer') and normalized.get('document_type') in ('sales_out_order', 'out_order'):
                normalized['customer'] = _ai_extract_customer_from_text(text)
            return normalized
        except Exception as exc:
            logger.warning('AI document extraction unavailable: %s', exc)
            return None

    def _ai_call_llm_document_vision_extract(message, images, context=None):
        if not _ai_llm_configured():
            return None, '请先配置AI模型 API Key'
        if not _ai_llm_vision_enabled():
            return None, '系统未启用图片识别'
        if not images:
            return None, '没有收到图片'
        system_prompt = (
            'You are a high-accuracy WMS OCR and document extraction engine for Chinese delivery notes, purchase receipts, sales shipments and warehouse documents. '
            'Read the whole image, including WeChat chat screenshots, stamps, handwritten notes, table headers, merged cells, rotated photos, low contrast scans and mixed Chinese/English text. '
            'Return JSON only. No markdown. No explanation. Schema: '
            '{"document_type":"in_order|sales_out_order|out_order|transfer|check|adjustment|other",'
            '"order_no":"","delivery_no":"","supplier":"","customer":"","warehouse":"","from_location":"","to_location":"",'
            '"remarks":"","source_text":"","ocr_text":"","adjustment_type":"loss|surplus",'
            '"items":[{"code":"","name":"","spec":"","quantity":0,"unit":"","barcode":"","batch_no":"",'
            '"box_count":0,"pcs_per_box":0,"confidence":0,"raw_text":"","remark":""}]}. '
            'Classify delivery note, supplier shipment, arrival notice, purchase receipt as in_order. '
            'For a WeChat screenshot or chat message such as "明天发鑫达 6204轴承 100套，M8螺母 500个", classify it as in_order: supplier is 鑫达, items are 6204轴承 quantity 100 unit 套 and M8螺母 quantity 500 unit 个. '
            'When the image is a WeChat shipment notice, extract the visible chat text into source_text or ocr_text even if the layout is not a formal document table. '
            'Classify customer shipment, sales outbound as sales_out_order. '
            'Classify material picking or production issue as out_order. '
            'Recognize common table columns: serial no, material code, item no, sku, product name, material name, spec/model, unit, quantity, delivered quantity, cartons, packages, pcs per carton, batch/lot no, barcode and remarks. '
            'Extract material code when visible; otherwise put visible material name/spec in name/spec. Never use row serial numbers as material code. '
            'Quantity must be numeric. If both package count and per-package quantity are clear, compute quantity as package_count * pcs_per_box, keep box_count and pcs_per_box, and mention the formula in remark. '
            'Keep raw_text as the original OCR text for each detail row. Set confidence from 0 to 1 for each line; use lower confidence for handwriting, blur, crossed-out text or uncertain split rows. '
            'Do not invent missing material codes, quantities, suppliers or order numbers. Keep uncertain header fields blank. If the image is not a warehouse document, use document_type other and empty items.'
        )
        user_content = [{'type': 'text', 'text': (message or 'Extract this warehouse document into WMS draft data.')[:1200]}]
        page_title = _ai_context_value(context or {}, 'page_title')
        page_url = _ai_context_value(context or {}, 'page_url')
        if page_title or page_url:
            user_content.append({'type': 'text', 'text': f'Current WMS page: {page_title or "-"} {page_url or ""}'.strip()})
        for image in images:
            user_content.append({'type': 'image_url', 'image_url': {'url': image['data_url']}})
        payload = {
            'model': _ai_llm_model(purpose='vision'),
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_content},
            ],
            'temperature': 0,
            'max_tokens': min(max(_ai_llm_max_tokens(), 500), 1500),
        }
        request_payload = dict(payload, response_format={'type': 'json_object'})
        headers = _ai_llm_headers()
        try:
            response = safe_ai_post(
                _ai_llm_endpoint(),
                headers=headers,
                json=request_payload,
                astra_effort='high',
                timeout=_ai_llm_timeout_seconds(),
            )
            if not response.ok:
                return None, _ai_llm_error_message(response)
            data = response.json()
            content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            extracted = _ai_extract_json_object(content)
            wechat_extracted = _ai_try_wechat_document_from_vision_json(extracted, message)
            if wechat_extracted:
                return wechat_extracted, ''
            source_text = _ai_collect_vision_ocr_text(extracted, message) or message or '图片识别'
            normalized = _ai_normalize_document_extraction(extracted, source_text=source_text)
            if not normalized:
                return None, '图片没有识别到可生成草稿的单据明细'
            normalized['extracted_by'] = 'vision'
            return normalized, ''
        except Exception as exc:
            logger.warning('AI document vision extraction unavailable: %s', exc)
            return None, str(exc)

    return _ai_call_llm_document_extract, _ai_call_llm_document_vision_extract
