from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from time import perf_counter
from typing import Callable

from flask import Response, current_app, g, jsonify, request, stream_with_context
from flask_login import current_user
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai.legacy import report_prices_visible
from ai.prompts import CURRENT_PROMPT_VERSION
from ai.rate_guard import _rate_limited_response


_CONFIGURED_SERVICE: AIIdempotencyService | None = None


def _add_reply_metadata(response):
    """封存幂等回执前附加本轮来源与任务信息，不读取流式正文。"""
    if response.is_streamed or not response.is_json:
        response.headers['X-AI-Source'] = getattr(g, 'ai_reply_source', 'system')
        return
    body = response.get_json(silent=True)
    if response.status_code == 200 and isinstance(body, dict) and body.get('status') == 'success':
        body['run_id'] = g.ai_run_id
        body['conversation_id'] = getattr(g, 'ai_bound_conversation_id', None)
        body['data_source'] = {'type': getattr(g, 'ai_reply_source', 'system')}
        if getattr(g, 'ai_document_created', False):
            from models.ai import AIDocumentJob
            jobs = AIDocumentJob.query.filter_by(user_id=current_user.id, ai_run_id=g.ai_run_id).all()
            body['document_tasks'] = [
                dict(id=job.id, status=job.status, title='文档识别任务 #' + str(job.id),
                     created_at=job.created_at.isoformat() if job.created_at else None)
                for job in jobs
            ]
        response.set_data(current_app.json.dumps(body))


def _response_failed(content_type, body):
    """只判定协议事件，不扫描回复、卡片或工具返回的正文。"""
    def failed(event):
        return (not isinstance(event, dict) or event.get('type') == 'error'
                or event.get('status') in ('error', 'failed') or event.get('success') is False)

    try:
        if not (content_type or '').startswith('text/event-stream'):
            return failed(json.loads(body))
        done = False
        for frame in re.split(r'\r?\n\r?\n', body):
            data = '\n'.join(line[5:].lstrip() for line in frame.splitlines() if line.startswith('data:'))
            if not data:
                continue
            if data == '[DONE]':
                done = True
                continue
            event = json.loads(data)
            if failed(event):
                return True
            done = done or event.get('type') == 'done'
        return not done
    except (TypeError, ValueError):
        return True


@dataclass(frozen=True)
class AIIdempotencyService:
    db: object
    run_model: type
    request_model: type
    model_name_getter: Callable[[], str]
    tool_call_model: type
    global_enabled: Callable[[], bool]
    capability_allowed: Callable[..., bool]

    def error(self, message: str, status_code: int = 409):
        return jsonify({'status': 'error', 'msg': message}), status_code

    def replay(self, record):
        # Authentication/role decorators run before this service, but the
        # original handler's global and tool checks are bypassed on replay.
        # Recheck recorded capabilities without executing tools or altering
        # the saved response/run/audit records.
        if not self.global_enabled():
            return self.error('AI 功能已关闭，无法读取该历史结果', 403)
        if record.response_status == 429:
            return self.error('该旧请求已限流，请检查历史后使用新请求号重试', 409)
        if record.ai_run_id:
            calls = self.tool_call_model.query.filter_by(ai_run_id=record.ai_run_id, permission_allowed=True).all()
            if any(not self.capability_allowed(call.tool_name, audit=False) for call in calls):
                return self.error('当前 AI 权限已变化，无法读取该历史结果，请先核对权限', 403)
        if not report_prices_visible() and contains_replay_price(record.response_body or ''):
            return self.error('价格显示已关闭，无法重放含价格的历史结果，请先核对原单', 403)
        return Response(
            record.response_body or '',
            headers={'X-AI-Run-Id': str(record.ai_run_id or '')},
            status=record.response_status or 200,
            content_type=record.response_content_type or 'application/json; charset=utf-8',
        )

    # AI-C15-FIX-RUN / BUG-2026-12-26-015
    def record_chat_run(self, run) -> int:
        """普通模型每个请求记一次，幂等请求沿用外层记录和结束状态。"""
        uid = run.user_id
        outer = request.environ.get('wms.ai.request_run')
        if outer and outer[0] == uid:
            return outer[1]

        # 同一连接避免 SQLite 争抢写锁或内存库复用时误提交。独立 Session
        # 只刷新本条记录。SQLite 普通 SELECT 没有开启真实事务时，释放最外层
        # 保存点即持久化。已有真实事务时，最终提交和回滚仍归调用方。
        ids = request.environ.setdefault('wms.ai.chat_runs', {})
        connection = self.db.session.connection()
        with Session(bind=connection, join_transaction_mode='create_savepoint') as writer, writer.begin():
            prior_id, started = ids.get(uid, (None, None))
            saved = writer.get(self.run_model, prior_id) if prior_id else None
            # 调用方可能已回滚，SQLite 允许下一条记录重用原主键。
            if saved is None or saved.user_id != uid or saved.started_at != started:
                writer.add(run)
                writer.flush()
                run_id, started = run.id, run.started_at
            else:
                if run.status == 'failed':
                    saved.status, saved.error_message = 'failed', run.error_message
                saved.completed_at = run.completed_at
                saved.duration_ms = max(0, int((saved.completed_at - saved.started_at).total_seconds() * 1000))
                run_id = saved.id
        ids[uid] = (run_id, started)
        return run_id

    def finish_run(self, run_id: int, status: str, error_message: str = '') -> None:
        run = self.db.session.get(self.run_model, run_id)
        if not run:
            return
        completed_at = datetime.now()
        run.status = status
        run.completed_at = completed_at
        # 防御 started_at 为 None（历史数据或异常写入）导致 TypeError
        if run.started_at:
            run.duration_ms = max(0, int((completed_at - run.started_at).total_seconds() * 1000))
        else:
            run.duration_ms = None
        run.error_message = (error_message or '')[:500] or None

    def finish_request(self, record_id: int, response_status: int, content_type: str, response_body: str) -> None:
        record = self.db.session.get(self.request_model, record_id)
        if not record:
            return
        record.status = 'completed'
        record.response_status = response_status
        record.response_content_type = (content_type or '')[:120]
        record.response_body = response_body
        record.completed_at = datetime.now()
        record.updated_at = datetime.now()
        from flask import has_request_context
        run_failed = (response_status >= 400 or _response_failed(content_type, response_body)
                      or (has_request_context() and bool(request.environ.get('wms.ai.intent_error')
                                                         or request.environ.get('wms.ai.chat_failed'))))
        if record.ai_run_id:
            self.finish_run(record.ai_run_id, 'failed' if run_failed else 'completed')
        self.db.session.commit()

    def fail_request(self, record_id: int, error_message: str = '') -> None:
        self.db.session.rollback()
        record = self.db.session.get(self.request_model, record_id)
        if not record:
            return
        record.status = 'failed'
        record.updated_at = datetime.now()
        if record.ai_run_id:
            self.finish_run(record.ai_run_id, 'failed', error_message)
        self.db.session.commit()

    def idempotent_request(self, view_function):
        @wraps(view_function)
        def wrapped(*args, **kwargs):
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return self.error('请求 JSON 必须是对象', 400)
            if 'message' in payload and not isinstance(payload['message'], str):
                return self.error('message 必须是文本', 400)
            history = payload.get('history')
            if history is not None and (not isinstance(history, list) or any(
                not isinstance(turn, dict) or not isinstance(turn.get('role'), str)
                or not isinstance(turn.get('content'), str) for turn in history
            )):
                return self.error('history 必须是有效的对话列表', 400)
            if history and (len(history) > 100 or any(len(turn['content']) > 32000 for turn in history)):
                return self.error('对话上下文过长，请缩短后重试', 400)
            if not isinstance(payload.get('request_id', ''), str):
                return self.error('request_id 必须是文本', 400)
            request_id = payload.get('request_id', '').strip()
            if payload.get('conversation_id') is not None:
                from ai.audit import get_conversation
                conv = get_conversation(int(payload['conversation_id']), user_id=current_user.id)
                if not conv or conv.status != 'active':
                    return self.error('会话已归档或无权访问', 403)
                g.ai_requested_conversation_id = conv.id
            if not request_id:
                return self.error('缺少 request_id，无法安全处理 AI 请求', 400)
            if not re.fullmatch(r'[A-Za-z0-9._:-]{8,80}', request_id):
                return self.error('request_id 格式不正确', 400)

            request_hash = hashlib.sha256(
                json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
            ).hexdigest()
            record = self.request_model.query.filter_by(
                user_id=current_user.id,
                request_id=request_id,
            ).first()
            if record:
                if record.request_hash != request_hash or record.endpoint != request.path:
                    return self.error('request_id 已用于不同请求')
                if record.status == 'completed':
                    return self.replay(record)
                return self.error('该 AI 请求正在处理或此前处理失败，请先检查是否已生成草稿')

            limited = _rate_limited_response()
            if limited is not None:
                return limited

            run = self.run_model(
                user_id=current_user.id,
                request_id=request_id,
                request_hash=request_hash,
                endpoint=request.path[:100],
                status='running',
                model=self.model_name_getter()[:100],
                prompt_version=CURRENT_PROMPT_VERSION,
            )
            record = self.request_model(
                user_id=current_user.id,
                request_id=request_id,
                request_hash=request_hash,
                endpoint=request.path[:100],
                status='processing',
            )
            self.db.session.add(run)
            self.db.session.add(record)
            try:
                self.db.session.flush()
                record.ai_run_id = run.id
                self.db.session.commit()
            except IntegrityError:
                self.db.session.rollback()
                existing = self.request_model.query.filter_by(
                    user_id=current_user.id,
                    request_id=request_id,
                ).first()
                if (existing and existing.endpoint == request.path and existing.request_hash == request_hash
                        and existing.status == 'completed'):
                    return self.replay(existing)
                return self.error('该 AI 请求已被接收，请勿重复提交')

            record_id = record.id
            started = perf_counter()
            g.ai_run_id = run.id
            request.environ['wms.ai.request_run'] = (run.user_id, run.id)
            g.pop('ai_history_run_id', None)
            try:
                response = current_app.make_response(view_function(*args, **kwargs))
                _add_reply_metadata(response)
            except Exception as exc:
                self.fail_request(record_id, type(exc).__name__)
                raise

            response.headers['X-AI-Run-Id'] = str(g.ai_run_id)
            if getattr(g, 'ai_bound_conversation_id', None):
                response.headers['X-AI-Conversation-Id'] = str(g.ai_bound_conversation_id)
            if response.is_streamed:
                run_id = g.ai_run_id
                original_iterator = response.response
                response_status = response.status_code
                content_type = response.content_type

                def record_stream():
                    body_parts: list[str] = []
                    try:
                        for chunk in original_iterator:
                            if isinstance(chunk, bytes):
                                body_parts.append(chunk.decode('utf-8', errors='replace'))
                            else:
                                body_parts.append(str(chunk))
                            yield chunk
                        self.finish_request(
                            record_id,
                            response_status,
                            content_type,
                            ''.join(body_parts),
                        )
                    except BaseException as exc:
                        self.fail_request(record_id, type(exc).__name__)
                        raise
                    first = request.environ.get('wms.ai.first_token')
                    current_app.logger.info(
                        'AI stream run=%s intent_ms=%s first_token_ms=%s total_ms=%s',
                        run_id, request.environ.get('wms.ai.intent_ms'),
                        round((first - started) * 1000) if first is not None else None,
                        round((perf_counter() - started) * 1000),
                    )

                response.response = stream_with_context(record_stream())
                return response

            response_body = response.get_data(as_text=True)
            self.finish_request(
                record_id,
                response.status_code,
                response.content_type,
                response_body,
            )
            return response

        return wrapped


# AI_TASK: AI-C01
# AI-C01-FIX-PRICE-20261216-001。按当前开关裁决，禁止重跑工具或覆盖原始回执。
def contains_replay_price(body):
    import json
    from ai.history import visible_ai_history_content

    chunks = []
    for line in body.splitlines():
        if not line.strip():
            continue
        raw = line.removeprefix('data:').strip()
        try:
            data = json.loads(raw)
        except ValueError:
            chunks.append(raw)
            continue
        if isinstance(data, dict) and data.get('type') == 'token' and isinstance(data.get('content'), str):
            chunks.append(data['content'])
        else:
            chunks.append(json.dumps(data, ensure_ascii=False))
    text = ''.join(chunks)
    return (visible_ai_history_content('assistant', text, prices=False) != text or
            re.search(r'"(?:price|amount|total_amount|total_value|unit_price)"\s*:\s*"?-?\d', text) is not None)


def create_ai_idempotency_service(
        db, run_model, request_model, model_name_getter: Callable[[], str], *,
        tool_call_model, global_enabled: Callable[[], bool],
        capability_allowed: Callable[..., bool]) -> AIIdempotencyService:
    return AIIdempotencyService(
        db=db,
        run_model=run_model,
        request_model=request_model,
        model_name_getter=model_name_getter,
        tool_call_model=tool_call_model,
        global_enabled=global_enabled,
        capability_allowed=capability_allowed,
    )


def configure_ai_idempotency_service(
        db, run_model, request_model, model_name_getter: Callable[[], str], *,
        tool_call_model, global_enabled: Callable[[], bool],
        capability_allowed: Callable[..., bool]) -> AIIdempotencyService:
    global _CONFIGURED_SERVICE
    _CONFIGURED_SERVICE = create_ai_idempotency_service(
        db, run_model, request_model, model_name_getter,
        tool_call_model=tool_call_model,
        global_enabled=global_enabled,
        capability_allowed=capability_allowed,
    )
    return _CONFIGURED_SERVICE


def get_ai_idempotency_service() -> AIIdempotencyService:
    if _CONFIGURED_SERVICE is None:
        raise RuntimeError('AI idempotency service has not been configured')
    return _CONFIGURED_SERVICE


def ai_idempotent_request(view_function):
    @wraps(view_function)
    def wrapped(*args, **kwargs):
        return get_ai_idempotency_service().idempotent_request(view_function)(*args, **kwargs)

    return wrapped
