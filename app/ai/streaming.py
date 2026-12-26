from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any


def sse_event(event_type: str, content: Any) -> str:
    return f'data: {json.dumps({"type": event_type, "content": content}, ensure_ascii=False)}\n\n'


def stream_response_payload(reply_text: str, cards=None, actions=None, *, chunk_size: int = 3) -> Iterable[str]:
    reply_text = reply_text or ''
    for index in range(0, len(reply_text), chunk_size):
        yield sse_event('token', reply_text[index:index + chunk_size])
    if cards:
        yield sse_event('cards', cards)
    if actions:
        yield sse_event('actions', actions)
    yield sse_event('done', reply_text)


def _ai_stream_messages(base_prompt, question_turns, chat_message):
    system_prompt = (
        # BUG-2026-08-12-003：统一提示词红线作为基础约束，再拼接页面上下文
        base_prompt +
        '你是仓库管理系统里的AI业务顾问，不是通用闲聊机器人。'
        '系统模块包括：物料档案、仓库/库位、供应商/客户、采购申请、采购订单、采购入库、领料/出库、盘点、调拨、调整、BOM、委外、库存查询、库存预警、报表、手机扫码。'
        '回答仓库相关问题时，先判断具体业务场景，再给可执行步骤；尽量引用系统里的页面入口名称，例如库存查询、物料档案、采购申请、采购订单、入库列表、领料列表、盘点列表、库存调整、待处理中心。'
        '涉及真实库存、单据、金额、客户、供应商、审核状态等系统数据时，不要编造；应建议用户到系统查询，或说明需要通过后台工具查询真实数据。'
        '不要泛泛回答“先维护基础资料、再做采购申请”，除非用户明确问基础资料或系统总体使用流程。'
        '如果用户问异常处理，要先给排查顺序，再给按原因处理的分支；如果用户问操作流程，要指出保存/完成/审核哪个步骤才影响库存。'
        '回答要简洁直接，像仓库主管给操作建议，优先控制在 200 字以内。支持 Markdown 格式输出，可以使用列表、表格、加粗等。'
    )
    messages = [{'role': 'system', 'content': system_prompt}]
    messages.extend(question_turns)
    messages.append({'role': 'user', 'content': chat_message})
    return messages


def _stream_model_tokens(resp, full_reply, note_usage, limit_note):
    """Yield inside the caller's response context. None means an error was already sent."""
    finished = False
    for line in resp.iter_lines(decode_unicode=True):
        if not line:
            continue
        if line.startswith('data: '):
            chunk = line[6:]
            if chunk.strip() == '[DONE]':
                finished = True
                break
            try:
                data = json.loads(chunk)
                if data.get('usage'):
                    note_usage(data)
                choice = (data.get('choices') or [{}])[0]
                if data.get('error'):
                    yield sse_event('error', '模型返回错误，回答未完成，请稍后重试。')
                    return
                finished = finished or bool(choice.get('finish_reason'))
                delta = (choice.get('delta') or {}).get('content') or ''
                if choice.get('finish_reason') == 'length':
                    delta += limit_note
                if delta:
                    full_reply.append(delta)
                    yield sse_event('token', delta)
            except (ValueError, IndexError):
                continue
    return finished


def _stream_request_body(messages, chat_message, model, max_tokens, chat_effort):
    payload_body = {
        'model': model,
        'messages': messages,
        'temperature': 0.4,
        'max_tokens': min(max(max_tokens, 120), 2000),
        'stream': True,
    }
    if payload_body['model'] == 'gpt-6.3-astra':
        payload_body['reasoning_effort'] = chat_effort(chat_message)
        payload_body['stream_options'] = {'include_usage': True}
    return payload_body
