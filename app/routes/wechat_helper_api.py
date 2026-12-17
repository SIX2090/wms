"""微信助手任务领取、图片和回报。主程序仅注入尚未下沉到服务层的依赖。"""

import os
from datetime import datetime

from flask import abort, jsonify, request, send_file
from sqlalchemy.orm import joinedload

from core.responses import api_error
from db import db
from models import WechatShareLog


def register_wechat_helper_api_routes(app, *,
        _wechat_helper_authorized, _wechat_helper_task_payload, _wechat_share_output_dir, csrf,
):
    @app.route('/api/wechat_helper/tasks', methods=['POST'])
    @csrf.exempt
    def wechat_helper_tasks():
        if not _wechat_helper_authorized():
            return jsonify({'status': 'error', 'msg': 'unauthorized'}), 401
        if request.headers.get('X-Wechat-Helper-Protocol') != '2':
            return jsonify({'status': 'error', 'msg': '请升级微信助手后再领取任务'}), 426
        from pydantic import ValidationError
        from request_input import EmptyActionInput
        from services.wechat_poll_claim import claim_log

        try:
            EmptyActionInput.model_validate_json(request.get_data() or b'{}')
        except ValidationError:
            return api_error('领取微信任务不接受额外参数')
        # 一次只领取一条，回报或进程中断时不会把其他任务一并占死。
        logs = WechatShareLog.query.options(joinedload(WechatShareLog.config)).filter(
            # PRINT-ROUTING-F01-P7：print_alert 告警图片同样走轮询通道（云服务器拓扑）
            WechatShareLog.module_key.in_(['in_order', 'print_alert']),
            WechatShareLog.status == 'queued_v2',
            WechatShareLog.image_path.isnot(None),
        ).order_by(WechatShareLog.created_at.asc()).limit(1).all()
        tasks = []
        try:
            for log in logs:
                payload = _wechat_helper_task_payload(log)
                token = claim_log(db.session, WechatShareLog, log.id)
                if token:
                    payload['claim_token'] = token
                    tasks.append(payload)
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '领取状态未确认，请人工核对'}), 503
        response = jsonify({'status': 'success', 'tasks': tasks})
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.route('/api/wechat_helper/task/<int:log_id>/image', methods=['POST'])
    @csrf.exempt
    def wechat_helper_task_image(log_id):
        if not _wechat_helper_authorized():
            return jsonify({'status': 'error', 'msg': 'unauthorized'}), 401
        from pydantic import ValidationError
        from request_input import EmptyActionInput

        try:
            EmptyActionInput.model_validate_json(request.get_data() or b'{}')
        except ValidationError:
            return api_error('领取微信任务图片不接受额外参数')
        log = WechatShareLog.query.get_or_404(log_id)
        from services.wechat_poll_claim import claimed_message
        if log.status != 'sending' or claimed_message(log, request.headers.get('X-Wechat-Task-Claim')) is None or not log.image_path:
            abort(404)
        base_dir = os.path.abspath(_wechat_share_output_dir())
        image_path = os.path.abspath(log.image_path)
        if not image_path.startswith(base_dir + os.sep) or not os.path.exists(image_path):
            abort(404)
        filename = os.path.basename(image_path)
        expected_message = log.message
        try:
            changed = WechatShareLog.query.filter_by(id=log_id, status='sending', message=expected_message).update(
                {'status': 'delivery_started'}, synchronize_session=False)
            if not changed:
                db.session.rollback()
                abort(404)
            db.session.commit()
        except Exception:
            db.session.rollback()
            abort(404)
        return send_file(image_path, mimetype='image/png', as_attachment=True, download_name=filename)

    @app.route('/api/wechat_helper/task/<int:log_id>/report', methods=['POST'])
    @csrf.exempt
    def wechat_helper_report_task(log_id):
        if not _wechat_helper_authorized():
            return jsonify({'status': 'error', 'msg': 'unauthorized'}), 401

        log = WechatShareLog.query.get_or_404(log_id)
        from services.wechat_poll_claim import claimed_message
        token = request.headers.get('X-Wechat-Task-Claim')
        original = claimed_message(log, token)
        if original is None:
            return jsonify({'status': 'error', 'msg': '领取状态已变化，请人工核对'}), 409
        expected_message = log.message
        from pydantic import TypeAdapter, ValidationError
        try:
            payload = TypeAdapter(dict[str, str | int | None]).validate_json(request.get_data() or b'{}')
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '回报参数格式不正确'}), 400
        helper_status = str(payload.get('status') or '').lower()
        message = str(payload.get('msg') or payload.get('message') or '').strip()
        if token in message:
            return jsonify({'status': 'error', 'msg': '回报信息无法保存，请人工核对'}), 400
        combined = original + ('\n回报：' + message if message else '')
        if helper_status not in ('sent', 'ready'):
            combined += '；发送情况请人工核对'
        if len(combined) > 500:
            return jsonify({'status': 'error', 'msg': '回报信息无法保存，请人工核对'}), 400
        if helper_status == 'sent':
            values = {'status': 'sent', 'sent_at': datetime.now(),
                      'message': combined}
        elif helper_status == 'ready':
            values = {'status': 'uncertain', 'message': combined}
        elif helper_status == 'pending':
            values = {'status': 'uncertain', 'message': combined}
        else:
            values = {'status': 'uncertain', 'message': combined}
        try:
            # 状态检查和更新必须是一条 SQL，避免迟到回报覆盖已发送或待确认的结果。
            changed = WechatShareLog.query.filter(WechatShareLog.id == log_id,
                WechatShareLog.status.in_(('sending', 'delivery_started')),
                WechatShareLog.message == expected_message).update(
                values, synchronize_session=False)
            if not changed:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '任务状态已变化，请人工核对'}), 409
            db.session.commit()
            return jsonify({'status': 'success', 'msg': 'reported'})
        except Exception as exc:
            db.session.rollback()
            app.logger.error('微信助手回写状态失败: %s', exc)
            return jsonify({'status': 'error', 'msg': 'report failed'}), 500
