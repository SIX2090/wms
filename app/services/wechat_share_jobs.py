"""入库完成触发、按单发送和每日定时任务。导入时不创建线程。"""
from datetime import date, datetime
import os
import uuid

from flask import has_app_context

from db import db
from models import InOrder, WechatShareConfig, WechatShareLog
from services.wechat_share_images import _wechat_share_safe_filename


def _bind_completion_share(*, _wechat_share_master_enabled, _wechat_share_order):
    def _async_wechat_share_on_complete(app_ref, config_id, order_id, order_no=''):
        """在后台线程中执行微信分享，不阻塞完成入库请求。

        微信分享包含图片渲染 + HTTP 请求（超时最多 10s），同步执行会让用户
        在点"完成"后等待数秒甚至超时。改为 daemon 线程后用户立即收到完成响应，
        分享在后台执行，失败只记日志不影响单据状态。
        """
        import threading

        def _run():
            with app_ref.app_context():
                try:
                    # 总开关（2026-09-04）：整体停用时不再执行"完成入库单立即分享"
                    if not _wechat_share_master_enabled():
                        app_ref.logger.info('异步微信分享跳过：总开关已关闭 order_id=%s', order_id)
                        return
                    config = db.session.get(WechatShareConfig, config_id)
                    order = db.session.get(InOrder, order_id)
                    if not config or not order:
                        app_ref.logger.warning(
                            '异步微信分享跳过：config或order不存在 config_id=%s order_id=%s',
                            config_id, order_id,
                        )
                        return
                    _wechat_share_order(config, order, trigger_type='completed', force=False)
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                    app_ref.logger.exception(
                        '入库单完成后异步微信分享失败: order_id=%s order_no=%s',
                        order_id, order_no,
                    )

        threading.Thread(target=_run, name='wechat-share-async', daemon=True).start()

    return _async_wechat_share_on_complete


def _bind_order_share(*, _build_order_share_image, _wechat_share_output_dir, _wechat_share_deliver):
    def _wechat_share_order(config, order, trigger_type='manual', force=False):
        from services.wechat_share_dispatch import execute_share
        from types import SimpleNamespace

        def _prepare():
            image_bytes, _ = _build_order_share_image(order, 'in_order')
            # Different explicit attempts must not overwrite another attempt's image.
            filename = f'{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex}_{_wechat_share_safe_filename(order.order_no)}.png'
            image_path = os.path.join(_wechat_share_output_dir(), filename)
            with open(image_path, 'wb') as file_obj:
                file_obj.write(image_bytes.getvalue())
            supplier = getattr(getattr(order, 'supplier', None), 'name', '') or '-'
            caption = (f'**入库单 {order.order_no}**\n> 供应商：{supplier}\n'
                       f'> 明细：{len(order.items or [])} 项　合计：¥{float(order.total_amount or 0):.2f}')
            return {'image_path': image_path, 'image_size': os.path.getsize(image_path)}, (image_path, caption)

        result = execute_share(
            {'module_key': 'in_order', 'order_id': order.id, 'share_date': date.today()},
            {'config_id': config.id, 'order_no': order.order_no, 'trigger_type': trigger_type,
             'receiver_name': config.receiver_name, 'receiver_wechat_id': config.receiver_wechat_id},
            _prepare, lambda data: _wechat_share_deliver(config, data[0], caption=data[1]), force=force,
        )
        # Independent receipt commits must be visible to callers with cached logs.
        db.session.expire_all()
        log = db.session.get(WechatShareLog, result['log_id']) if result['log_id'] else None
        return log or SimpleNamespace(id=None, status=result['status'], message=result['message']), result['action']

    return _wechat_share_order


def _bind_daily_share(app, *, _wechat_share_master_enabled, _wechat_share_default_config,
                      _wechat_share_today_in_orders, _wechat_share_wecom_webhook, _wechat_share_order):
    def run_wechat_share_for_today(trigger_type='manual', force=False, config=None):
        # 总开关（2026-09-04）：微信分享整体停用时任何触发（含手动）都拒绝发送，
        # 仅提示不开；避免关闭总开关后仍被各入口钻空直推。
        if not _wechat_share_master_enabled():
            return {'status': 'skipped', 'msg': '微信分享总开关已关闭，请先在「微信分享」页开启后使用',
                    'created': 0, 'skipped': 0}
        config = config or _wechat_share_default_config()
        if not config.enabled and trigger_type == 'scheduled':
            return {'status': 'skipped', 'msg': '微信分享未启用', 'created': 0, 'skipped': 0}
        if not config.share_in_order:
            return {'status': 'skipped', 'msg': '未勾选入库单分享', 'created': 0, 'skipped': 0}

        orders = _wechat_share_today_in_orders()
        created = 0
        skipped = 0
        errors = []
        logs = []
        # WECOM-BOT-001：企业微信机器人每机器人限 20 条/分钟，批量推送时单与单之间节流
        wecom_throttle = bool(_wechat_share_wecom_webhook())
        for index, order in enumerate(orders):
            if wecom_throttle and index:
                import time as _time
                _time.sleep(3)
            # BUG-2026-11-11-001：逐单隔离。坏单记日志后继续处理其余单据，避免整批漏发；
            # 批次结束后把首个异常交回调用方，保持 /wechat_share/run_now 的 503 语义不变。
            try:
                log, action = _wechat_share_order(config, order, trigger_type=trigger_type, force=force)
            except Exception as exc:
                errors.append(exc)
                app.logger.exception('微信分享单张入库单异常，已跳过并继续处理其余单据: order_id=%s',
                                    getattr(order, 'id', None))
                continue
            logs.append(log)
            if action == 'created':
                created += 1
            else:
                skipped += 1
        if errors:
            raise errors[0]
        db.session.commit()

        if not orders:
            return {'status': 'success', 'msg': '今天没有已完成入库单', 'created': 0, 'skipped': 0, 'logs': []}
        return {
            'status': 'success',
            'msg': f'已处理 {len(orders)} 张今日入库单，生成 {created} 张分享图片，跳过 {skipped} 张',
            'created': created,
            'skipped': skipped,
            'uncertain': sum(log.status in ('sending', 'delivery_started', 'uncertain') for log in logs),
            'log_ids': [log.id for log in logs if getattr(log, 'id', None)],
        }

    return run_wechat_share_for_today


def _bind_scheduled_share(app, *, _wechat_share_cleanup_old_images_daily, _wechat_share_master_enabled,
                          run_wechat_share_for_today):
    def run_due_wechat_share_jobs():
        if not has_app_context():
            with app.app_context():
                return run_due_wechat_share_jobs()

        now_text = datetime.now().strftime('%H:%M')
        # BUG-2026-08-11-013：借助每分钟定时入口做图片 30 天保留清理（每日一次）
        _wechat_share_cleanup_old_images_daily()
        # 总开关（2026-09-04）：暂时不用微信分享时一键停用全部定时分享；
        # 图片保留清理与分享发送无关，仍正常执行（30 天自动清理不依赖开关）。
        if not _wechat_share_master_enabled():
            return
        configs = WechatShareConfig.query.filter_by(enabled=True).all()
        for config in configs:
            if config.share_time != now_text:
                continue
            # BUG-2026-08-11-011：同一分钟内 scheduler misfire 补跑或服务重启会造成
            # 同一 config 在同一 HH:MM 被触发多次；已有今日 scheduled marker 说明
            # 定时任务今日已执行过，直接跳过，保证每日最多执行一次。
            already_ran = WechatShareLog.query.filter_by(
                config_id=config.id,
                module_key='in_order_daily',
                share_date=date.today(),
                trigger_type='scheduled',
            ).first()
            if already_ran:
                continue
            try:
                # force=False：尊重“今日已有 pending/sent 分享不重复生成”的去重语义，
                # 防止定时任务对同一入库单重复直推微信。
                result = run_wechat_share_for_today(trigger_type='scheduled', force=False, config=config)
                marker = WechatShareLog(
                    config_id=config.id,
                    module_key='in_order_daily',
                    order_id=0,
                    order_no=f'今日入库单 {date.today().strftime("%Y-%m-%d")}',
                    share_date=date.today(),
                    trigger_type='scheduled',
                    status='sent' if result.get('created', 0) else 'skipped',
                    message=result.get('msg', ''),
                    receiver_name=config.receiver_name,
                    receiver_wechat_id=config.receiver_wechat_id,
                )
                db.session.add(marker)
                db.session.commit()
                app.logger.info('微信分享定时任务已执行: config_id=%s time=%s', config.id, now_text)
            except Exception:
                db.session.rollback()
                app.logger.exception('微信分享定时任务失败: config_id=%s', config.id)

    return run_due_wechat_share_jobs
