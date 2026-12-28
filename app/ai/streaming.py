from __future__ import annotations

import json
from collections.abc import Iterable
from time import perf_counter
from typing import Any

from flask import has_request_context, request

from ai.knowledge import search_knowledge_entries
from ai.read_answers import can_query


def sse_event(event_type: str, content: Any) -> str:
    if event_type == 'token' and content and has_request_context():
        if 'wms.ai.first_token' not in request.environ:
            request.environ['wms.ai.first_token'] = perf_counter()
    return f'data: {json.dumps({"type": event_type, "content": content}, ensure_ascii=False)}\n\n'


def stream_response_payload(reply_text: str, cards=None, actions=None, *, chunk_size: int = 128) -> Iterable[str]:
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
        '你是 WMS AI 助手，服务于仓库操作员。只回答本轮问题，历史问题仅用于理解指代，不能当作实时数据或授权。'
        '区分操作咨询和查账。没有本次授权查询的结果，不要编造库存、金额、单号、状态或操作成功的结论。'
        '先说结论，结合用户提供的仓库、物料编码、规格、单据和数量给出依据。缺少关键条件先问清，不猜测。'
        '操作问题说明入口、权限、步骤及库存何时变化。简单问题简答，复杂问题说清前提、原因、例外和核对方法。'
        '有完成权限的经办人手工办理入库、出库、调拨、调整时，人工整单保存成功即完成过账。'
        'AI 和下推生成的待办草稿不动库存。盘点可分次保存，完成盘点时才通过关联调整过账差异。'
        '库存不足或数量异常，先核对库存查询所选仓库和物料，再查库存流水、入库列表、领料列表及反提交记录，'
        '核实在途和实际缺口后再建议采购。不要凭空增加审批步骤。'
    )
    # 只补充本轮匹配且角色可见的内置规程，不发送库存、单据或其他用户的问答。
    if has_request_context():
        entries = search_knowledge_entries(chat_message, limit=2)
        if entries and can_query('knowledge_base'):
            for entry in entries:
                system_prompt += f'\n{entry.title}。{entry.summary}{entry.rule}'
    messages = [{'role': 'system', 'content': system_prompt}]
    messages.extend(question_turns)
    messages.append({'role': 'user', 'content': chat_message})
    return messages


def _stream_model_tokens(resp, full_reply, note_usage, limit_note):
    """Yield inside the caller's response context. None means an error was already sent."""
    finished = False
    # 分块传输按原有网络块读取。其余长连接不能等满 requests 默认的 512 字节才交出第一行。
    chunk_size = 512 if getattr(getattr(resp, 'raw', None), 'chunked', False) else 1
    for line in resp.iter_lines(chunk_size=chunk_size, decode_unicode=True):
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
