#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 打印告警（print_alerts）域路由：PRINT-ROUTING-F01-P7。
#
# 无人值守打印的「可感知」层：手机扫码/手工单据自动打印失败或异常时，
# 主动产生系统内通知（铃铛 + 列表页）；微信推送见 A2（push_print_alert_wechat）。
#
# 告警来源三处：
#   - mark_job_printed(ok=False)：桌面守护页 / agent v1 / 内置代理失败统一挂点
#   - _recover_zombie_printing_jobs：僵尸任务尝试次数耗尽置 failed
#   - check_print_health 定时巡检：pending 超时无人认领、离线工作站仍有定向任务
#
# 设计要点：
#   - 告警只「增补」不「阻断」：所有告警路径独立小事务 + try/except，
#     任何告警异常只记日志，绝不影响打印任务本身的状态写入。
#   - 去重防风暴：同一告警类型 + 同一目标当日只建一条（对齐低库存通知口径）。
#   - 循环 import 规避：本模块被 print_queue 在函数内延迟 import；
#     本模块引用 app 模型/设置同样全部函数内延迟 import。
#
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from flask import current_app, jsonify, render_template, request
from flask_login import current_user, login_required
from pydantic import BaseModel

from core.settings import get_system_setting_bool, get_system_setting_int
from db import db
from utils import require_role


@dataclass(frozen=True)
class PrintAlertActions:
    share_config: Callable
    share_image: Callable
    share_font: Callable
    share_output_dir: Callable


_PRINT_ALERT_ACTIONS_KEY = 'wms.print_alert.actions'


def _print_alert_actions():
    return current_app.extensions[_PRINT_ALERT_ACTIONS_KEY]


# ==================== pydantic 输入模型（A8） ====================

class MarkReadRequest(BaseModel):
    """标记告警已读请求体：ids 指定多条，或 all=True 全部已读。"""
    ids: list[int] | None = None
    all: bool = False


# 告警类型 → 中文名（模板展示用）
ALERT_TYPE_LABELS = {
    'print_failed': '打印失败',
    'print_pending_timeout': '任务滞留',
    'print_workstation_offline': '工作站离线',
}

# 打印告警域只覆盖以下三类（与 ALERT_TYPE_LABELS 严格对应）。
# 库存预警(low_stock/expiring) 写于 app/notifications.py、其展示由「库存预警 /alert」
# 实时计算承担，不应出现在打印告警页/铃铛里——否则铃铛会把库存预警也算进
# "打印告警"未读，与页面口径打架（BUG-2026-09-30-001）。以下三处查询统一按此常量过滤。
PRINT_ALERT_TYPES = ('print_failed', 'print_pending_timeout', 'print_workstation_offline')

# 打印任务类型 → 中文名（与 print_routing.BUSINESS_EVENT_LABELS 对齐）
JOB_TYPE_LABELS = {
    'out_order': '领料单/出库单',
    'in_order': '采购入库单',
    'label': '物料标签',
    'material_archive': '物料档案',
}


def _print_alert_enabled():
    return get_system_setting_bool('print_alert_enabled', True)


def _today_start():
    return datetime.combine(date.today(), datetime.min.time())


def _job_brief(job):
    """组装打印任务的简短中文描述（类型 + 单号，取不到单号回退 ID）。"""
    label = JOB_TYPE_LABELS.get(job.job_type, job.job_type or '打印任务')
    order_no = None
    try:
        if job.job_type == 'in_order' and job.target_id:
            from models.documents import InOrder
            order = db.session.get(InOrder, job.target_id)
            order_no = order.order_no if order else None
        elif job.job_type == 'out_order' and job.target_id:
            from models.documents import OutOrder
            order = db.session.get(OutOrder, job.target_id)
            order_no = order.order_no if order else None
    except Exception:
        order_no = None
    if order_no:
        return f'{label} {order_no}'
    if job.target_id:
        return f'{label}（ID {job.target_id}）'
    return label


def create_print_alert(alert_type, target_id, title, content):
    """创建一条打印告警系统通知（当日同类型同目标去重）。

    返回 Notification 或 None（开关关闭 / 当日已存在 / 异常）。
    任何异常只记日志并 rollback，绝不影响调用方（打印链路）业务。
    """
    try:
        if not _print_alert_enabled():
            return None
        from models.core import Notification
        existing = Notification.query.filter(
            Notification.type == alert_type,
            Notification.target_id == (target_id or 0),
            Notification.created_at >= _today_start(),
        ).first()
        if existing:
            return None
        notification = Notification(
            type=alert_type,
            target_id=target_id or 0,
            title=(title or '')[:200],
            content=content or '',
            is_read=False,
        )
        db.session.add(notification)
        db.session.commit()
        # 微信推送（可选，默认关）；推送异常不阻断通知落库
        try:
            push_print_alert_wechat(notification)
        except Exception:
            from flask import current_app
            current_app.logger.exception('Print alert wechat push failed')
        # 邮件推送（可选，默认关；F1.5）；推送异常不阻断通知落库
        try:
            push_print_alert_email(notification)
        except Exception:
            from flask import current_app
            current_app.logger.exception('Print alert email push failed')
        return notification
    except Exception:
        db.session.rollback()
        try:
            from flask import current_app
            current_app.logger.exception('Create print alert failed')
        except Exception:
            pass
        return None


def notify_print_failed(job):
    """打印任务最终失败时建告警（mark_job_printed / 僵尸回收共用挂点）。"""
    brief = _job_brief(job)
    error = (job.error_msg or '未知原因').strip()
    create_print_alert(
        'print_failed',
        job.id,
        f'打印失败：{brief}',
        f'{brief} 打印失败。原因：{error}。'
        f'任务 ID {job.id}，已尝试 {job.attempts or 0} 次。'
        '请到「系统管理 → 打印告警」查看，或到打印工作台检查后重新打印。',
    )


def check_print_health():
    """打印链路健康巡检（APScheduler 每分钟调用）。

    - pending 滞留：任务滞留超过 print_alert_pending_timeout_min（默认 10 分钟）
      无人认领 → 按任务当日去重告警（无人接单的信号）。
    - 工作站离线：启用中的工作站离线（心跳超窗）且仍有定向到它的 pending
      任务 → 按工作站当日去重告警。
    - BUG-2026-09-16-008：「提交后自动打印」总开关关闭时，滞留的自动来源
      pending 任务逐批自动作废（status='cancelled'），不再每天零点重复告警；
      手动建的任务（source_event='manual'）与阈值内的新任务不动。
    返回 {'pending_timeout': n, 'workstation_offline': m, 'auto_cancelled': k} 供测试断言。
    """
    from models.print import PrintJob, PrintWorkstation

    stats = {'pending_timeout': 0, 'workstation_offline': 0, 'auto_cancelled': 0}
    timeout_min = get_system_setting_int('print_alert_pending_timeout_min', 10)
    cutoff = datetime.now() - timedelta(minutes=max(1, timeout_min))

    # 自动打印已停用 → 滞留自动任务作废（在告警开关判断之前执行：
    # 即便告警也关了，队列卫生仍要维持，且作废后自然不再产生滞留告警）
    from services.print_submit_policy import AUTO_PRINT_SOURCE_EVENTS, auto_print_on_submit_enabled
    if not auto_print_on_submit_enabled():
        stale_auto = PrintJob.query.filter(
            PrintJob.status == 'pending',
            PrintJob.created_at < cutoff,
            PrintJob.source_event.in_(AUTO_PRINT_SOURCE_EVENTS),
        ).order_by(PrintJob.created_at.asc()).limit(200).all()
        if stale_auto:
            stats['auto_cancelled'] = PrintJob.query.filter(
                PrintJob.id.in_([job.id for job in stale_auto]),
                PrintJob.status == 'pending',
                PrintJob.created_at < cutoff,
                PrintJob.source_event.in_(AUTO_PRINT_SOURCE_EVENTS),
            ).update({'status': 'cancelled',
                      'error_msg': '提交后自动打印已停用，滞留任务由巡检自动作废'},
                     synchronize_session=False)
            db.session.commit()

    if not _print_alert_enabled():
        return stats

    stale_jobs = PrintJob.query.filter(
        PrintJob.status == 'pending',
        PrintJob.created_at < cutoff,
    ).order_by(PrintJob.created_at.asc()).limit(50).all()
    for job in stale_jobs:
        brief = _job_brief(job)
        if create_print_alert(
            'print_pending_timeout',
            job.id,
            f'打印任务滞留：{brief}',
            f'{brief} 已等待超过 {timeout_min} 分钟仍未被任何工作站认领打印。'
            f'任务 ID {job.id}。请检查本地打印代理是否在线、路由规则是否配置正确。',
        ):
            stats['pending_timeout'] += 1

    # 离线工作站仍有定向 pending 任务（心跳超窗即离线，与派发判定同口径）
    from services.print_workstation import workstation_is_online
    directed = db.session.query(PrintJob.workstation_id).filter(
        PrintJob.status == 'pending',
        PrintJob.workstation_id.isnot(None),
    ).distinct().all()
    ws_ids = {row[0] for row in directed if row[0]}
    if ws_ids:
        workstations = PrintWorkstation.query.filter(
            PrintWorkstation.id.in_(ws_ids),
            PrintWorkstation.enabled.is_(True),
        ).all()
        for ws in workstations:
            if workstation_is_online(ws):
                continue
            last = ws.last_heartbeat.strftime('%Y-%m-%d %H:%M') if ws.last_heartbeat else '从未'
            if create_print_alert(
                'print_workstation_offline',
                ws.id,
                f'打印工作站离线：{ws.name or ws.code}',
                f'工作站 {ws.code}（{ws.name}）当前离线（最近心跳：{last}），'
                '仍有定向到它的打印任务在等待。请确认该电脑的打印代理已启动 '
                '（或已注册开机自启的「WMS Print Agent」服务）。',
            ):
                stats['workstation_offline'] += 1
    return stats


# ==================== 微信推送（PRINT-ROUTING-F01-P7-A2） ====================

def push_print_alert_wechat(notification):
    """可选微信推送：Pillow 渲染告警卡片图 → 微信分享管道（直推/轮询双通道）。

    - 开关 print_alert_wechat_enabled 默认关；开启后按
      print_alert_wechat_interval_min（默认 10 分钟）全局限流防轰炸。
    - 直推仅限回环地址（安全红线不动，见 BUG-2026-08-11-008）；确认未发起
      直推时可交由助手轮询，发送结果不确定时保留结果并提示人工核对。
    - 返回 True=已建分享任务（含 pending），False=未推送（关开关/限流/渲染失败）。
    """
    if not get_system_setting_bool('print_alert_wechat_enabled', False):
        return False

    from models.wechat import WechatShareLog
    interval_min = max(1, get_system_setting_int('print_alert_wechat_interval_min', 10))
    notification_id = getattr(notification, 'id', None)
    if not isinstance(notification_id, int) or isinstance(notification_id, bool) or notification_id <= 0:
        return False

    import os as _os
    actions = _print_alert_actions()
    from services.print_alert_reserve import reserve_alert, attach_alert_image, finish_alert
    config = actions.share_config()
    metadata = dict(
        config_id=config.id if config else None, module_key='print_alert', order_id=notification_id,
        order_no=(notification.title or '')[:80], share_date=date.today(), trigger_type='auto',
        image_path=None, image_size=0,
        receiver_name=(config.receiver_name if config else None),
        receiver_wechat_id=(config.receiver_wechat_id if config else None))
    try:
        log_id = reserve_alert(db, WechatShareLog, metadata, interval_min)
    except Exception:
        return False
    if log_id is None:
        return False
    try:
        image_path = _render_alert_image(notification)
        if not image_path:
            finish_alert(db, WechatShareLog, log_id, 'failed', '图片生成失败，尚未发送')
            return False
        if not _os.path.isfile(image_path):
            finish_alert(db, WechatShareLog, log_id, 'failed', '图片不存在，尚未发送')
            return False
        size = _os.path.getsize(image_path)
        if not attach_alert_image(db, WechatShareLog, log_id, image_path, size):
            return False
    except Exception:
        return False
    try:
        status, result_code, message = actions.share_image(config, image_path)
    except Exception:
        status, result_code, message = 'uncertain', 'unknown', '发送结果待人工核对'
    # 只有确定请求尚未发出的配置错误才可交给轮询。ConnectionError 也可能
    # 发生在助手接收后，不能把 helper_offline 再放回待发送队列。
    if status == 'failed' and result_code in (
            'helper_not_configured', 'invalid_helper_url'):
        status = 'queued_v2'
        message = f'直推不可用（{result_code}），待本机微信助手轮询拉取'
    elif status == 'pending' and result_code == 'helper_not_configured':
        status = 'queued_v2'
    elif status == 'failed' and result_code not in ('token_not_configured', 'auth_failed'):
        # 一旦请求可能已到达助手，失败不等于未粘贴或未发送。
        status = 'uncertain'
        message = f'发送结果待人工核对：{message or "助手未确认结果"}（错误码：{result_code or "unknown"}）'
    elif status == 'failed' and result_code:
        message = f'{message}（错误码：{result_code}）'
    if status not in ('sent', 'failed', 'queued_v2', 'uncertain'):
        status, message = 'uncertain', '发送结果待人工核对'
    try:
        finish_alert(db, WechatShareLog, log_id, status, message or '')
    except Exception:
        # 已提交的 sending 占位仍阻止短期自动重发。
        pass
    return True


def _render_alert_image(notification):
    """Pillow 渲染告警卡片 PNG，落微信分享输出目录；失败返回 None。

    文件名对齐分享图保留期清理规则（YYYYMMDD_HHMMSS_*.png，30 天自动清理）。
    中文字体在 Linux 云服务器上可能缺失（豆腐块），此时降级输出 ASCII
    关键信息（时间 / 类型码 / 目标 ID），保证图可生成、信息可读。
    """
    try:
        import os
        from PIL import Image, ImageDraw
        actions = _print_alert_actions()

        width, height = 800, 420
        image = Image.new('RGB', (width, height), '#fff8f6')
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, width, 84], fill='#c0392b')

        title_font = actions.share_font(34, bold=True)
        body_font = actions.share_font(24)
        small_font = actions.share_font(20)

        type_label = ALERT_TYPE_LABELS.get(notification.type, notification.type)
        now_text = datetime.now().strftime('%Y-%m-%d %H:%M')
        lines = [
            (notification.title or '')[:40],
            '',
            (notification.content or '')[:110],
            '',
            f'时间：{now_text}',
        ]
        ascii_lines = [
            f'WMS PRINT ALERT [{notification.type}]',
            '',
            f'Target: {notification.target_id}  Time: {now_text}',
            (notification.title or '')[:60].encode('ascii', 'replace').decode('ascii'),
        ]

        draw.text((30, 22), 'WMS 打印告警', fill='#ffffff', font=title_font)
        y = 110
        # 字体 probe：渲染宽度为 0 说明字体不含可用字形，降级 ASCII
        try:
            probe = lines[0] or type_label
            box = draw.textbbox((0, 0), probe, font=body_font)
            use_ascii = (box[2] - box[0]) <= 0
        except Exception:
            use_ascii = True
        for line in (ascii_lines if use_ascii else lines):
            draw.text((30, y), line, fill='#333333', font=body_font)
            y += 46
        draw.text((30, height - 44), type_label, fill='#c0392b', font=small_font)

        output_dir = actions.share_output_dir()
        os.makedirs(output_dir, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        path = os.path.join(output_dir, f'{stamp}_print_alert_{notification.id}.png')
        image.save(path, 'PNG')
        return path
    except Exception:
        try:
            from flask import current_app
            current_app.logger.exception('Render print alert image failed')
        except Exception:
            pass
        return None


# ==================== 邮件推送（F1.5 / 审计 §7.2） ====================

# 进程内限流游标：APScheduler 单进程运行，内存级足够；重启重置可接受
# （通知本身当日去重，邮件仅对「新产生的告警」触发，限流只防批量风暴）。
_email_last_sent_at = {'ts': None}


def push_print_alert_email(notification):
    """可选邮件推送：打印告警 → 全部带邮箱的 admin 用户。

    - 开关 print_alert_email_enabled 默认关；
      print_alert_email_interval_min（默认 10 分钟）全局限流防轰炸；
    - SMTP 未配置时 notification_manager.send_email 优雅返回 False（不抛异常）；
    - SMTP 配置项：系统设置/环境变量 MAIL_SERVER / MAIL_PORT / MAIL_USER /
      MAIL_PASSWORD / MAIL_FROM（见 app/notifications.py init_app）。
    - 返回 True=已向至少一名 admin 发出，False=未推送。
    """
    if not get_system_setting_bool('print_alert_email_enabled', False):
        return False

    interval_min = max(1, get_system_setting_int('print_alert_email_interval_min', 10))
    last = _email_last_sent_at['ts']
    if last and datetime.now() - last < timedelta(minutes=interval_min):
        return False

    from models.core import User
    from notifications import notification_manager
    recipients = [
        u.email for u in User.query.filter_by(role='admin').all()
        if getattr(u, 'email', None)
    ]
    if not recipients:
        return False

    type_label = ALERT_TYPE_LABELS.get(notification.type, notification.type)
    subject = f'[WMS 打印告警] {notification.title or type_label}'
    text = (
        f'{notification.title or ""}\n\n{notification.content or ""}\n\n'
        f'类型：{type_label}\n时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}\n'
        '请到「系统管理 → 打印告警」查看处理。'
    )
    html = (
        f'<h3 style="color:#c0392b">{notification.title or type_label}</h3>'
        f'<p>{(notification.content or "").replace(chr(10), "<br>")}</p>'
        f'<p style="color:#888">类型：{type_label}　时间：'
        f'{datetime.now().strftime("%Y-%m-%d %H:%M")}</p>'
        '<p>请到「系统管理 → 打印告警」查看处理。</p>'
    )
    sent = False
    for addr in recipients:
        if notification_manager.send_email(addr, subject, html, text_content=text):
            sent = True
    if sent:
        _email_last_sent_at['ts'] = datetime.now()
    return sent


# ==================== 路由注册 ====================

# no-test:reason=路由注册辅助函数，能力由 tests/test_print_alerts.py 各路由测试覆盖
def register_print_alert_routes(app, *, actions: PrintAlertActions):
    """打印告警列表页 + 标记已读 + 铃铛未读数（context processor）。"""
    app.extensions[_PRINT_ALERT_ACTIONS_KEY] = actions

    @app.context_processor
    # no-test:reason=模板注入辅助，已由 test_print_alerts.py 页面渲染断言（铃铛/未读徽标）覆盖
    def inject_print_alert_unread():
        # 未登录（含 ptoken 免登录打印页）不查询，避免无意义开销
        try:
            if not current_user.is_authenticated:
                return {}
            if current_user.role not in ('admin', 'warehouse'):
                return {}
            from models.core import Notification
            window = datetime.now() - timedelta(days=30)
            count = Notification.query.filter(
                Notification.type.in_(PRINT_ALERT_TYPES),
                Notification.is_read.is_(False),
                Notification.created_at >= window,
            ).count()
            data = {'print_alert_unread_count': count}
            if current_user.role == 'admin':
                data['operations_readiness'] = (
                    Notification.query.filter_by(type='operations_readiness')
                    .order_by(Notification.target_id.desc(), Notification.id.desc()).first()
                )
            return data
        except Exception:
            current_app.logger.debug('暂时无法读取管理员巡检或打印告警')
            return {}

    @app.route('/print_alerts')
    @login_required
    @require_role('admin', 'warehouse')
    def print_alerts_page():
        from models.core import Notification
        show_all = request.args.get('all') == '1'
        query = Notification.query.filter(
            Notification.type.in_(PRINT_ALERT_TYPES),
            Notification.created_at >= datetime.now() - timedelta(days=30),
        )
        if not show_all:
            query = query.filter(Notification.is_read.is_(False))
        notifications = query.order_by(Notification.created_at.desc()).limit(200).all()
        return render_template(
            'print_alerts.html',
            notifications=notifications,
            show_all=show_all,
            type_labels=ALERT_TYPE_LABELS,
        )

    @app.route('/print_alerts/mark_read', methods=['POST'])
    # pydantic:reason=请求体经 MarkReadRequest（BaseModel）校验
    @login_required
    @require_role('admin', 'warehouse')
    def print_alerts_mark_read():
        from models.core import Notification
        payload = request.get_json(silent=True) or {}
        try:
            req = MarkReadRequest.model_validate(payload)
        except Exception:
            return jsonify({'status': 'error', 'msg': '参数格式不正确'}), 422
        query = Notification.query.filter(
            Notification.type.in_(PRINT_ALERT_TYPES),
            Notification.is_read.is_(False),
        )
        if not req.all:
            if not req.ids:
                return jsonify({'status': 'error', 'msg': '请指定要标记的告警'}), 422
            query = query.filter(Notification.id.in_(req.ids[:200]))
        updated = query.update({'is_read': True}, synchronize_session=False)
        db.session.commit()
        return jsonify({
            'status': 'success', 'msg': f'已标记 {updated} 条为已读',
            'unread_count': inject_print_alert_unread().get('print_alert_unread_count', 0),
        })
