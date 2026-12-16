# 微信分享（wechat_share）域路由：register-on-app 模式，endpoint 名与 app.py 原实现一致。
# 共享辅助函数（_wechat_share_* / run_wechat_share_for_today 等）仍留在 app.py，
# 各路由函数内部延迟导入，避免模块加载期循环导入。
from flask_login import login_required
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator
from typing import Literal

from utils import require_role


class ShareCleanupInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    retention_days: Literal[0, 30, 90] = 90
    delete_images: StrictBool = False
    preview_token: str = Field(min_length=1, max_length=4096)

    @field_validator('retention_days', mode='before')
    @classmethod
    def validate_retention_days(cls, value):
        if type(value) is not int:
            raise ValueError('清理范围必须为整数')
        return value


# no-test:reason=路由注册辅助函数，能力由 wechat_share_* 各路由测试覆盖
def register_wechat_share_routes(app):
    @app.route('/wechat_share')
    @login_required
    @require_role('admin')
    def wechat_share_page():
        from services.wechat_poll_claim import visible_message
        from app import (
            WechatShareLog,
            _wechat_share_default_config,
            _wechat_share_get_helper_health,
            _wechat_share_log_message_summary,
            _wechat_share_log_status_label,
            _wechat_share_log_trigger_label,
            _wechat_share_master_enabled,
            _wechat_share_today_in_orders,
            _wechat_share_wecom_webhook,
            date,
            format_file_size,
            os,
            render_template,
            request,
        )
        config = _wechat_share_default_config()
        master_enabled = _wechat_share_master_enabled()
        status_filter = (request.args.get('status') or '').strip()
        if status_filter not in {'', 'pending', 'queued_v2', 'failed', 'sent', 'skipped', 'sending', 'delivery_started', 'uncertain'}:
            status_filter = ''
        log_limit = request.args.get('limit', 10, type=int)
        if log_limit not in {10, 20, 50}:
            log_limit = 10
        logs_query = WechatShareLog.query
        if status_filter == 'sending':
            logs_query = logs_query.filter(WechatShareLog.status.in_(('sending', 'delivery_started')))
        elif status_filter:
            logs_query = logs_query.filter(WechatShareLog.status == status_filter)
        log_total_count = logs_query.count()
        logs = logs_query.order_by(WechatShareLog.created_at.desc()).limit(log_limit).all()
        today_orders = _wechat_share_today_in_orders()
        helper_configured = bool((config.helper_url or '').strip() or os.environ.get('WMS_WECHAT_HELPER_URL', '').strip())
        helper_health = _wechat_share_get_helper_health(config)
        latest_log = next((log for log in logs if log.module_key == 'in_order'), None)
        log_counts = {
            'pending': WechatShareLog.query.filter_by(status='queued_v2').count(),
            'legacy_pending': WechatShareLog.query.filter_by(status='pending').count(),
            'failed': WechatShareLog.query.filter_by(status='failed').count(),
            'sending': WechatShareLog.query.filter(WechatShareLog.status.in_(('sending', 'delivery_started'))).count(),
            'uncertain': WechatShareLog.query.filter_by(status='uncertain').count(),
            'sent_today': WechatShareLog.query.filter(
                WechatShareLog.status == 'sent',
                WechatShareLog.share_date == date.today(),
            ).count(),
        }
        return render_template(
            'wechat_share.html',
            share_config=config,
            master_enabled=master_enabled,
            logs=logs,
            today_orders=today_orders,
            today_count=len(today_orders),
            helper_configured=helper_configured,
            helper_health=helper_health,
            wecom_webhook=_wechat_share_wecom_webhook(),
            latest_log=latest_log,
            log_counts=log_counts,
            log_filters={'status': status_filter, 'limit': log_limit},
            log_total_count=log_total_count,
            status_label=_wechat_share_log_status_label,
            trigger_label=_wechat_share_log_trigger_label,
            message_summary=_wechat_share_log_message_summary,
            visible_message=visible_message,
            format_file_size=format_file_size,
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/wechat_share/save', methods=['POST'])
    @login_required
    @require_role('admin')
    def save_wechat_share_config():
        from flask import current_app
        from app import (
            _wechat_share_default_config,
            _wechat_share_helper_url_allowed,
            _wechat_share_time_is_valid,
            _wechat_share_wecom_webhook_allowed,
            api_error,
            datetime,
            db,
            jsonify,
            log_operation,
            request,
            set_system_setting,
        )
        config = _wechat_share_default_config()
        # 总开关（2026-09-04）：一键整体停用微信分享（含定时/立即/手动）
        master_enabled = request.form.get('master_enabled') == '1'
        set_system_setting('wechat_share_enabled', '1' if master_enabled else '0')
        share_time = (request.form.get('share_time') or '15:30').strip()
        if not _wechat_share_time_is_valid(share_time):
            return api_error('分享时间格式不正确，请使用 HH:MM')

        receiver_type = (request.form.get('receiver_type') or 'person').strip()
        if receiver_type not in {'person', 'group'}:
            receiver_type = 'person'

        config.sender_name = (request.form.get('sender_name') or '').strip()
        config.sender_wechat_id = (request.form.get('sender_wechat_id') or '').strip()
        config.receiver_name = (request.form.get('receiver_name') or '').strip()
        config.receiver_wechat_id = (request.form.get('receiver_wechat_id') or '').strip()
        config.receiver_search_key = (request.form.get('receiver_search_key') or '').strip()
        config.receiver_type = receiver_type
        config.share_time = share_time
        config.share_in_order = request.form.get('share_in_order') == '1'
        config.immediate_on_complete = request.form.get('immediate_on_complete') == '1'
        config.enabled = request.form.get('enabled') == '1'
        config.auto_send = request.form.get('auto_send') == '1'
        helper_url = (request.form.get('helper_url') or '').strip()
        # BUG-2026-11-11-003：留空不再写死默认地址，否则 WMS_WECHAT_HELPER_URL 永远轮不到生效；
        # 空值表示「未配置」，发送时由环境变量兜底，页面也会如实显示未配置状态。
        # BUG-2026-08-11-008：填了地址时仍仅允许本机回环，防止 helper token 泄露给第三方主机。
        if helper_url and not _wechat_share_helper_url_allowed(helper_url):
            return api_error('发送助手地址仅允许本机回环地址（http://127.0.0.1 或 http://localhost）')
        config.helper_url = helper_url
        config.updated_at = datetime.now()

        # WECOM-BOT-001：企业微信机器人 webhook（存 system_setting，免迁移）。留空=停用企业微信通道、回退本机助手
        wecom_webhook = (request.form.get('wecom_webhook') or '').strip()
        if wecom_webhook and not _wechat_share_wecom_webhook_allowed(wecom_webhook):
            return api_error('企业微信机器人 webhook 仅允许官方 https://qyapi.weixin.qq.com/cgi-bin/webhook/send 地址')
        set_system_setting('wechat_share_wecom_webhook', wecom_webhook)

        if not config.receiver_search_key:
            config.receiver_search_key = config.receiver_name or config.receiver_wechat_id
        if not config.receiver_name and not config.receiver_wechat_id:
            return api_error('请填写接收人名称或接收人微信号')

        try:
            db.session.commit()
            log_operation('保存微信分享设置', f'接收人：{config.receiver_name or config.receiver_wechat_id}，时间：{config.share_time}', 'wechat_share', config.id)
            return jsonify({'status': 'success', 'msg': '微信分享设置已保存'})
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error('保存微信分享设置失败: %s', exc)
            return jsonify({'status': 'error', 'msg': '保存失败，请稍后重试'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/wechat_share/run_now', methods=['POST'])
    @login_required
    @require_role('admin')
    def run_wechat_share_now():
        from flask import current_app
        from services.wechat_share_dispatch import DispatchUnavailable
        from app import db, jsonify, log_operation, request, run_wechat_share_for_today
        force = request.form.get('force') == '1'
        try:
            result = run_wechat_share_for_today(trigger_type='manual', force=force)
            log_operation('立即执行微信分享', result.get('msg', ''), 'wechat_share')
            return jsonify(result)
        except DispatchUnavailable as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 503
        except Exception as exc:
            db.session.rollback()
            current_app.logger.exception('立即执行微信分享失败')
            return jsonify({'status': 'error', 'msg': '执行失败，请稍后重试或联系管理员'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/wechat_share/log/<int:log_id>/resend', methods=['POST'])
    @login_required
    @require_role('admin')
    def resend_wechat_share_log(log_id):
        from flask import current_app
        from services.wechat_share_dispatch import DispatchUnavailable, execute_share
        from app import (
            WechatShareLog,
            _wechat_share_output_dir,
            _wechat_share_send_image,
            _wechat_share_send_wecom,
            _wechat_share_wecom_webhook,
            datetime,
            db,
            jsonify,
            log_operation,
            os,
            request,
        )
        log = WechatShareLog.query.get_or_404(log_id)
        # BUG-2026-11-11-002：重发必须沿用该记录自己的历史配置。配置被删除或
        # config_id 悬空时，旧逻辑会调 _wechat_share_default_config()：库里没配置就
        # 新建并 commit 一条 enabled=True、收件人为空的默认配置（一次「重发」凭空多出
        # 写库副作用），库里有配置就借用任意一条别的配置（助手地址/发送人/收件人全串）。
        # 这里 fail-closed：不猜收件人、不建配置、不发送，明确报错让人工核对。
        config = log.config
        if config is None:
            return jsonify({
                'status': 'error',
                'msg': '该记录关联的分享配置已不存在，为避免发错接收人已停止重发；请核对微信分享设置后重新生成分享图片',
            }), 409
        if log.module_key != 'in_order':
            return jsonify({'status': 'error', 'msg': '当前只支持重发入库单分享记录'}), 400
        if not log.image_path:
            return jsonify({'status': 'error', 'msg': '该记录没有可重发的图片'}), 400
        base_dir = os.path.abspath(_wechat_share_output_dir())
        image_path = os.path.abspath(log.image_path)
        if not image_path.startswith(base_dir + os.sep) or not os.path.exists(image_path):
            return jsonify({'status': 'error', 'msg': '分享图片不存在，请重新生成今日图片'}), 404

        try:
            # BUG-2026-11-11-004：queued_v2 表示图片已生成但助手尚未领取
            # （claim_log 是唯一把 queued_v2 改为 sending 的写入方），确认未发送。
            # 该状态会被 _claim 无条件拦住（连 force 也不放行）、重发按钮禁用、
            # 历史清理又保护它，助手不轮询时记录永久死锁。这里先以独立事务
            # CAS 撤销排队，再走原有强制重发；撤销失败立即 fail-closed 返回。
            if log.status == 'queued_v2':
                from services.wechat_share_release import release_queued_share
                released, reason = release_queued_share(db, WechatShareLog, log_id)
                if not released:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'msg': reason}), 409
            # BUG-2026-08-11-014：重发冻结使用日志记录的历史接收人。
            # 列表"接收人"列展示的是分享时冻结的 receiver，若重发改用当前配置
            # 接收人，实际收件人与页面展示不一致（配置中途修改后会发错人）。
            import types as _types
            frozen_name = (log.receiver_name or '').strip()
            frozen_id = (log.receiver_wechat_id or '').strip()
            send_config = config
            used_frozen_receiver = False
            if frozen_name or frozen_id:
                send_config = _types.SimpleNamespace(
                    helper_url=config.helper_url,
                    sender_name=config.sender_name,
                    sender_wechat_id=config.sender_wechat_id,
                    receiver_name=frozen_name or config.receiver_name,
                    receiver_wechat_id=frozen_id or config.receiver_wechat_id,
                    receiver_search_key=frozen_name or frozen_id,
                    receiver_type=config.receiver_type,
                    auto_send=config.auto_send,
                )
                used_frozen_receiver = True
            def _deliver(_):
                webhook = _wechat_share_wecom_webhook()
                if webhook:
                    return _wechat_share_send_wecom(webhook, image_path, caption=f'**入库单 {log.order_no or "-"}**（重发）')
                status, code, message = _wechat_share_send_image(send_config, image_path)
                if used_frozen_receiver:
                    message = f'{message}（按历史接收人 {frozen_name or frozen_id} 重发）'
                return status, code, message

            result = execute_share(
                {'module_key': log.module_key, 'order_id': log.order_id, 'share_date': log.share_date},
                {'config_id': config.id, 'order_no': log.order_no, 'trigger_type': 'manual_resend',
                 'receiver_name': send_config.receiver_name, 'receiver_wechat_id': send_config.receiver_wechat_id},
                lambda: ({'image_path': image_path, 'image_size': log.image_size}, None), _deliver, force=True,
            )
            log_operation('重发微信分享', f'原记录：{log.id}，状态：{result["status"]}', 'wechat_share', log.id)
            return jsonify({'status': 'success', 'msg': result['message'], 'log_status': result['status'],
                            'log_id': result['log_id']})
        except DispatchUnavailable as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 503
        except Exception as exc:
            db.session.rollback()
            current_app.logger.exception('重发微信分享失败: log_id=%s', log_id)
            return jsonify({'status': 'error', 'msg': '重发失败，请稍后重试或联系管理员'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/wechat_share/logs/clear', methods=['POST'])
    @login_required
    @require_role('admin')
    def clear_wechat_share_logs():
        from flask import current_app
        from app import (
            _wechat_share_log_status_label,
            _wechat_share_output_dir,
            db,
            jsonify,
            log_operation,
            request,
        )
        clear_status = (request.form.get('status') or '').strip()
        if clear_status not in {'failed', 'skipped'}:
            return jsonify({'status': 'error', 'msg': '只能清理失败或跳过的分享记录'}), 400

        try:
            from flask_login import current_user
            from services.wechat_share_cleanup import cleanup_share_history
            result = cleanup_share_history(0, False, current_user.id, legacy_status=clear_status,
                                           get_output_dir=_wechat_share_output_dir)
            deleted = result['deleted']
            log_operation('清理微信分享记录', f'状态：{_wechat_share_log_status_label(clear_status)}，数量：{deleted}', 'wechat_share')
            return jsonify({'status': 'success', 'msg': f'已清理 {deleted} 条{_wechat_share_log_status_label(clear_status)}记录', 'deleted': deleted})
        except Exception as exc:
            db.session.rollback()
            current_app.logger.exception('清理微信分享记录失败: status=%s', clear_status)
            return jsonify({'status': 'error', 'msg': '清理失败，请稍后重试或联系管理员'}), 500

    @app.route('/wechat_share/logs/cleanup_preview')
    @login_required
    @require_role('admin')
    def preview_wechat_share_cleanup():
        from flask import current_app, jsonify, request
        from flask_login import current_user
        from services.wechat_share_cleanup import preview_share_cleanup
        days = request.args.get('retention_days', '90')
        images = request.args.get('delete_images', '0')
        if days not in {'0', '30', '90'} or images not in {'0', '1'}:
            return jsonify(status='error', msg='请选择有效的清理范围和图片选项'), 400
        try:
            result = preview_share_cleanup(int(days), images == '1', current_user.id)
            response = jsonify(status='success', data=result)
            response.headers['Cache-Control'] = 'no-store'
            return response
        except Exception:
            current_app.logger.exception('预览微信分享历史清理失败')
            return jsonify(status='error', msg='暂时无法预览，请稍后重试；请确认分享任务表已初始化'), 503

    @app.route('/wechat_share/logs/cleanup', methods=['POST'])
    @login_required
    @require_role('admin')
    def cleanup_wechat_share_history():
        from flask import current_app, jsonify, request
        from flask_login import current_user
        from services.wechat_share_cleanup import CleanupChanged, cleanup_share_history
        from app import _wechat_share_output_dir, log_operation
        try:
            selection = ShareCleanupInput.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='清理参数无效，请重新预览后确认'), 400
        try:
            result = cleanup_share_history(selection.retention_days, selection.delete_images,
                                           current_user.id, selection.preview_token,
                                           get_output_dir=_wechat_share_output_dir)
        except CleanupChanged as error:
            return jsonify(status='error', msg=str(error)), 409
        except Exception:
            current_app.logger.exception('清理微信分享历史失败')
            return jsonify(status='error', msg='清理未完成，请重新预览；请确认分享任务表已初始化'), 503
        try:
            log_operation('清理微信分享历史', f'范围：{selection.retention_days}天（0为全部）；{result["msg"]}', 'wechat_share')
        except Exception:
            current_app.logger.exception('微信分享历史已清理，但操作日志未记录')
            result['msg'] += '；操作日志记录失败'
        return jsonify(result)

    @app.route('/wechat_share/log/<int:log_id>/image')
    @login_required
    @require_role('admin')
    def download_wechat_share_log_image(log_id):
        from app import (
            WechatShareLog,
            _wechat_share_output_dir,
            abort,
            os,
            send_file,
        )
        log = WechatShareLog.query.get_or_404(log_id)
        if not log.image_path:
            abort(404)
        base_dir = os.path.abspath(_wechat_share_output_dir())
        image_path = os.path.abspath(log.image_path)
        if not image_path.startswith(base_dir + os.sep) or not os.path.exists(image_path):
            abort(404)
        filename = os.path.basename(image_path)
        return send_file(image_path, mimetype='image/png', as_attachment=True, download_name=filename)
