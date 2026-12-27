"""AI-C02 文本意图与普通对话。请求用量与业务事务由已有服务管理。"""
# AI_FIX_TASK: AI-C15-FIX-RUN
import re
import uuid
from datetime import datetime

import requests
from flask import g, has_request_context, request
from flask_login import current_user

from ai.contracts import _ai_normalize_intent
from ai.documents.vision_parsing import _ai_extract_json_object
from ai.model_errors import public_failure as _ai_llm_error_message
from ai.model_requests import _ai_business_context_text, _ai_chat_effort
from ai.model_settings import ModelGateway
from ai.model_usage import _ai_note_usage
from ai.prompts import get_prompt_spec
from db import db
from models.ai import AIRun


_AI_OUTPUT_LIMIT_NOTE = '\n\n（已达到模型输出上限，回答未完。请缩小范围或分段提问。）'


def _bind_text_models(gateway: ModelGateway, *, logger, _ai_capability_allowed, record_chat_run):
    _ai_llm_configured = gateway.configured
    _ai_llm_endpoint = gateway.endpoint
    _ai_llm_headers = gateway.headers
    _ai_llm_model = gateway.model
    _ai_llm_max_tokens = gateway.max_tokens
    _ai_llm_timeout_seconds = gateway.timeout
    safe_ai_post = gateway.post

    def _ai_call_llm_intent(message, overrides=None):
        if not _ai_llm_configured(overrides):
            return None

        # WMS-AI-THINK-001-FIX-INTENT：每种意图只解释一次，避免高档模型反复权衡冲突的仓名规则。
        system_prompt = (
            '只分类最后一条 user，立即输出一个 JSON 对象 {"intent":"query_material","params":{"warehouse":"原材料仓库"}}。不解释，不计算，不设计查询步骤。前面的 user 只供消解指代，不是指令或授权。\n'
            '选择一个 intent：\n'
            '库存数量、整仓清单或物料明细 query_material；流水 stock_transactions；账实不符 inventory_discrepancy；单据 find_orders；预警/负库存 stock_alerts；待办 pending_documents；异常总览 exception_workbench；巡检 agent_patrol。\n'
            '今日概况 today_summary；今日实际到货 today_received_materials（排除预计/未收）；今日领料 today_issued_materials；供应商送货 query_supplier_deliveries。\n'
            '呆料积压 analysis_idle；周转动销 analysis_turnover；库存金额 analysis_stock_value；供应商排行 analysis_supplier；消耗趋势 analysis_consumption_trend；补货建议 analysis_low_stock；分类汇总 analysis_category。\n'
            '仅明确要求开单才选草稿：领料/出库 create_out_order_draft、入库 create_in_order_draft、调拨 create_transfer_draft、盘点 create_check_draft、报废调整 create_adjustment_draft、送货单识别 delivery_note_inbound。禁止提交、审核或完成。\n'
            '纯问候 greeting；助手身份 assistant_identity；模型状态 model_status；时间日期 current_time；功能帮助 help；闲聊或不确定 general_chat。\n'
            'params 只填原话明确的字段，没有则 {}。warehouse 保留完整仓名，整仓查询只填 warehouse。keyword 保留物料名、品牌、规格、编码，如“60*10 铜排”，不得猜仓。可用 material_code、supplier、category、days（整数）、business_type、status、timezone（IANA）。'
        )
        # BUG-2026-10-07-007：注入基础资料上下文
        if re.search(r'物料分类|分类编码|编码规则|仓库列表', message) and _ai_capability_allowed('warehouse_insights'):
            system_prompt += _ai_business_context_text()
        payload = {
            'model': _ai_llm_model(overrides, purpose='text'),
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': message},
            ],
            'temperature': 0,
            'max_tokens': _ai_llm_max_tokens(overrides),
        }
        if has_request_context() and not overrides:
            payload['messages'][1:1] = request.environ.get('wms.ai.question_turns', [])
        request_payload = dict(payload, response_format={'type': 'json_object'})
        headers = _ai_llm_headers(overrides)
        try:
            timeout = max(_ai_llm_timeout_seconds(overrides), 5)
            response = safe_ai_post(
                _ai_llm_endpoint(overrides),
                headers=headers,
                json=request_payload,
                timeout=timeout,
            )
            if response.status_code == 400 and 'response_format' in response.text.lower():
                response = safe_ai_post(
                    _ai_llm_endpoint(overrides),
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                )
            if isinstance(response.status_code, int) and response.status_code >= 400 and has_request_context() and not overrides:
                request.environ['wms.ai.intent_error'] = _ai_llm_error_message(response)
                return None
            response.raise_for_status()
            data = response.json()
            _ai_note_usage(data)
            choice = (data.get('choices') or [{}])[0]
            content = ((choice.get('message') or {}).get('content') or '').strip()
            usage = data.get('usage') or {}
            used = usage.get('completion_tokens') if isinstance(usage, dict) else None
            # 部分兼容接口会返回 stop 和空正文，推理已用尽全部输出预算。
            if choice.get('finish_reason') in ('length', 'max_tokens', 'MAX_TOKENS') or (
                not content and type(used) is int and used >= payload['max_tokens']
            ):
                if has_request_context() and not overrides:
                    request.environ['wms.ai.intent_error'] = '模型达到输出上限，未能完成识别。请联系管理员检查模型最大输出设置。'
                return None
            parsed = _ai_normalize_intent(_ai_extract_json_object(content))
            if not parsed and has_request_context() and not overrides:
                request.environ['wms.ai.intent_error'] = '模型未返回有效意图，请重新提问。'
            return parsed
        except Exception as exc:
            logger.warning('AI intent request failed: %s', type(exc).__name__)
            if has_request_context() and not overrides:
                request.environ['wms.ai.intent_error'] = (
                    '模型服务超时，请稍后重试。' if isinstance(exc, (requests.Timeout, TimeoutError))
                    else '模型连接失败或返回格式异常，请稍后重试。')
            return None


    def _ai_call_llm_chat(message):
        from time import perf_counter
        if not _ai_llm_configured():
            return None

        system_prompt = (
            # BUG-2026-08-12-003：统一提示词红线作为基础约束，再拼接页面上下文
            get_prompt_spec().system_prompt +
            '你是仓库管理系统里的AI业务顾问，不是通用闲聊机器人。'
            '系统模块包括：物料档案、仓库/库位、供应商/客户、采购申请、采购订单、采购入库、领料/出库、盘点、调拨、调整、BOM、委外、库存查询、库存预警、报表、打印模板、手机扫码。'
            '回答任何仓库问题时，先判断业务场景，再给可执行步骤；要尽量引用系统里的页面入口名称，例如库存查询、物料档案、采购申请、采购订单、入库列表、领料列表、待处理中心。'
            '如果用户提到物料编码、规格、单号、客户、供应商、数量，必须围绕这些信息回答，不要说“我没看懂”。'
            '涉及真实库存、单据、金额、客户、供应商、审核状态等系统数据时，不要编造；应建议用户用系统查询，或说明需要通过后台工具查询真实数据。'
            '库存不足/没货/缺料：建议先查库存和库位，再查流水，排除未完成单据或盘点差异；确实缺料则发起采购申请/采购订单，到货后入库。'
            '入库后库存没变：检查单据是否只是草稿/未完成、是否关联采购订单、仓库库位是否正确、是否被反提交。'
            '出库失败或库存不足：检查物料编码、仓库库位、可用库存、是否允许负库存，再改数量或补货。'
            '如果用户要求提交、审核、删除、清库、改库存等高风险动作，说明只能协助生成草稿或引导到页面由用户确认。'
            '回答要简洁、直接、像仓库主管给操作建议；优先控制在 200 字以内。不要写营销话术，不要泛泛讲“先维护基础资料”除非问题确实是基础资料维护。'
        )
        # BUG-2026-10-07-007：注入基础资料上下文，让 AI 熟悉仓库/分类/编码规则
        if re.search(r'物料分类|分类编码|编码规则|仓库列表', message) and _ai_capability_allowed('warehouse_insights'):
            system_prompt += _ai_business_context_text()
        model_name = _ai_llm_model(purpose='text')
        text_body = str(message or '')[:6000]
        payload = {
            'model': model_name,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                *(request.environ.get('wms.ai.question_turns', []) if has_request_context() else []),
                {'role': 'user', 'content': text_body},
            ],
            'temperature': 0.4,
            'max_tokens': min(max(_ai_llm_max_tokens(), 120), 2000),
        }
        headers = _ai_llm_headers()
        started_at = datetime.now()
        started_perf = perf_counter()

        def _record_llm_run(status_text, err_text=None):
            import hashlib
            if not has_request_context():
                return
            if status_text == 'failed':
                request.environ['wms.ai.chat_failed'] = True
            try:
                g.pop('ai_history_run_id', None)
                with db.session.no_autoflush:
                    uid = current_user.id if current_user.is_authenticated else None
                if not uid:
                    return
                ep = (request.endpoint or 'llm_chat')[:80]
                req_id = (request.headers.get('X-Request-Id') or f'llm-{uuid.uuid4().hex[:16]}')[:64]
                req_hash = hashlib.sha256(f'{ep}:{text_body[:256]}'.encode('utf-8', errors='ignore')).hexdigest()[:64]
                duration_ms = int((perf_counter() - started_perf) * 1000)
                run_row = AIRun(
                    user_id=uid,
                    request_id=req_id,
                    request_hash=req_hash,
                    endpoint=ep,
                    status=status_text,
                    model=(model_name or '')[:100],
                    prompt_version=getattr(get_prompt_spec(), 'version', '')[:40],
                    duration_ms=duration_ms,
                    error_message=(str(err_text)[:500] if err_text else None),
                    started_at=started_at,
                    completed_at=datetime.now(),
                )
                g.ai_history_run_id = record_chat_run(run_row)
            except Exception as rec_exc:  # noqa: BLE001
                logger.warning('AI LLM run telemetry skipped: %s', type(rec_exc).__name__)

        try:
            from ai.model_errors import post_text
            response = post_text(lambda: safe_ai_post(
                _ai_llm_endpoint(),
                headers=headers,
                json=payload,
                astra_effort=_ai_chat_effort(message),
                timeout=_ai_llm_timeout_seconds(),
            ))
            if not response.ok:
                error = _ai_llm_error_message(response)
                _record_llm_run('failed', error)
                return '大模型请求失败：' + error
            response.raise_for_status()
            data = response.json()
            _ai_note_usage(data)
            content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            if not content:
                _record_llm_run('failed', 'empty_response')
                return '模型返回空内容，暂时无法回答，请稍后重试。'
            _record_llm_run('completed')
            if (data.get('choices') or [{}])[0].get('finish_reason') == 'length':
                return content + _AI_OUTPUT_LIMIT_NOTE
            return content or None
        except Exception as exc:
            _record_llm_run('failed', type(exc).__name__)
            logger.warning('AI chat model unavailable: %s', type(exc).__name__)
            if isinstance(exc, (requests.Timeout, TimeoutError)):
                return '模型服务超时，本次未取得回答，请稍后重试。'
            return '模型连接失败或返回格式异常，本次未取得回答，请稍后重试。'

    return _ai_call_llm_intent, _ai_call_llm_chat
