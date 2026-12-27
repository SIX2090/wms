"""微信分享图片的命名、路径与独立清理事务。"""
from datetime import date, datetime
import os
import re

from db import db
from models import WechatShareLog
from services.document_share_render import _share_pdf_text

# BUG-2026-08-11-013：分享图片按 30 天保留期自动清理。
# 图片每天生成且永久累积，output/wechat_share 目录会无限膨胀；
# 仅清理符合分享命名规则（YYYYMMDD_HHMMSS_*.png）且 mtime 超过保留期的文件，
# 其它文件一律不动；被删文件对应的日志记录同步清空 image_path/image_size，
# 避免列表页出现必然 404 的下载链接。
_WECHAT_SHARE_IMAGE_RETENTION_DAYS = 30
_WECHAT_SHARE_IMAGE_NAME_RE = re.compile(r'^\d{8}_\d{6}_.+\.png$')
# 每日清理守卫：scheduler 每分钟触发，同一进程同一天只清理一次
_WECHAT_SHARE_CLEANUP_STATE = {'last_run_date': None}


def _wechat_share_output_dir():
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'output', 'wechat_share')
    os.makedirs(folder, exist_ok=True)
    return folder


def _wechat_share_safe_filename(order_no):
    base = re.sub(r'[^0-9A-Za-z\u4e00-\u9fff_-]+', '_', _share_pdf_text(order_no, 'document')).strip('_')
    return base or 'document'


def _bind_image_cleanup(app, *, _wechat_share_output_dir):
    def _wechat_share_cleanup_old_images(retention_days=None):
        """清理超过保留期的分享图片，返回删除文件数。"""
        from sqlalchemy import text
        from sqlalchemy.orm import Session
        from sqlalchemy.pool import StaticPool, SingletonThreadPool
        if db.engine.dialect.name != 'sqlite':
            raise ValueError('当前数据库暂不支持安全清理微信图片')
        if isinstance(db.engine.pool, (StaticPool, SingletonThreadPool)):
            raise ValueError('数据库连接池不能证明独立连接，已停止清理')
        caller = db.session()
        if caller.in_transaction() or caller.new or caller.dirty or caller.deleted:
            raise ValueError('当前有未结束的业务事务，已停止清理')
        days = retention_days if retention_days is not None else _WECHAT_SHARE_IMAGE_RETENTION_DAYS
        folder = _wechat_share_output_dir()
        cutoff = datetime.now().timestamp() - days * 86400
        deleted_paths = []
        with Session(db.engine) as cleanup_session:
            cleanup_session.execute(text('BEGIN IMMEDIATE'))
            active_paths = {os.path.normcase(os.path.realpath(log.image_path)) for log in
                            cleanup_session.query(WechatShareLog).filter(WechatShareLog.status.in_(
                            ('pending', 'queued_v2', 'sending', 'delivery_started', 'uncertain'))).all() if log.image_path}
            try:
                names = os.listdir(folder)
            except OSError:
                return 0
            for name in names:
                if not _WECHAT_SHARE_IMAGE_NAME_RE.match(name):
                    continue
                path = os.path.join(folder, name)
                if os.path.normcase(os.path.realpath(path)) in active_paths:
                    continue
                try:
                    if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                        os.remove(path)
                        deleted_paths.append(path)
                except OSError:
                    continue
            if deleted_paths:
                logs = cleanup_session.query(WechatShareLog).filter(WechatShareLog.image_path.in_(deleted_paths)).all()
                for log in logs:
                    log.image_path = None
                    log.image_size = None
                cleanup_session.commit()
                app.logger.info('微信分享图片清理：删除 %d 张超过 %d 天的图片', len(deleted_paths), days)
        return len(deleted_paths)

    return _wechat_share_cleanup_old_images


def _bind_daily_cleanup(app, *, _wechat_share_cleanup_old_images):
    def _wechat_share_cleanup_old_images_daily():
        """每日最多执行一次的图片清理（供每分钟 scheduler 调用）。"""
        from services.runtime_status import external_operations_paused
        if external_operations_paused():
            return 0
        today = date.today()
        if _WECHAT_SHARE_CLEANUP_STATE['last_run_date'] == today:
            return 0
        try:
            deleted = _wechat_share_cleanup_old_images()
        except Exception:
            # 失败当天不标记，下一次 scheduler 触发仍会重试。
            app.logger.exception('微信分享图片每日清理失败')
            return 0
        _WECHAT_SHARE_CLEANUP_STATE['last_run_date'] = today
        return deleted

    return _wechat_share_cleanup_old_images_daily
