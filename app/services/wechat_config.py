"""微信分享配置、状态和今日入库单只读查询。"""

import os
import re
from datetime import date

from sqlalchemy.orm import joinedload, selectinload

from core.settings import get_system_setting
from db import db
from models import InOrder, InOrderItem, Material, WechatShareConfig


def _wechat_share_master_enabled():
    """微信分享总开关（系统设置 wechat_share_enabled，默认开）。

    业务诉求（2026-09-04）：微信分享"暂时不用"时须能一键整体停用——
    定时每日分享、做完入库单立即分享、异步完成直推与手动「立即分享」
    全部拦截。单独关某条 config 的 enabled 只停该条定时，总开关在发送
    入口统一把关，且不影响微信分享配置的保存/日志查看。
    """
    from services.runtime_status import external_operations_paused
    if external_operations_paused():
        return False
    raw = str(get_system_setting('wechat_share_enabled', '1') or '1').strip().lower()
    return raw not in ('0', 'false', 'off', 'no', '')


def _wechat_share_default_config():
    config = WechatShareConfig.query.order_by(WechatShareConfig.id.asc()).first()
    if config:
        return config

    from services.runtime_status import external_operations_paused
    if external_operations_paused():
        return WechatShareConfig(enabled=False, auto_send=False, immediate_on_complete=False,
                                 share_time='15:30', receiver_type='person', share_in_order=True)

    config = WechatShareConfig(
        sender_name='',
        sender_wechat_id='',
        receiver_name='',
        receiver_wechat_id='',
        receiver_search_key='',
        receiver_type='person',
        share_time='15:30',
        share_in_order=True,
        immediate_on_complete=False,
        enabled=True,
        auto_send=False,
        helper_url='http://127.0.0.1:8765/send',
    )
    db.session.add(config)
    db.session.commit()
    return config


def _wechat_share_time_is_valid(value):
    return bool(re.match(r'^(?:[01]\d|2[0-3]):[0-5]\d$', str(value or '').strip()))


def _wechat_share_today_in_orders():
    return InOrder.query.options(
        joinedload(InOrder.supplier),
        joinedload(InOrder.operator),
        selectinload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit),
    ).filter(
        InOrder.status == 'completed',
        InOrder.date == date.today(),
    ).order_by(InOrder.created_at.asc(), InOrder.id.asc()).all()


def _share_image_font(size, bold=False):
    from PIL import ImageFont

    candidates = [
        r'C:\Windows\Fonts\msyhbd.ttc' if bold else r'C:\Windows\Fonts\msyh.ttc',
        r'C:\Windows\Fonts\simhei.ttf' if bold else r'C:\Windows\Fonts\simsun.ttc',
        r'C:\Windows\Fonts\arial.ttf',
        # Linux 云服务器中文字体（PRINT-ROUTING-F01-P7）：无中文字体时 PIL
        # load_default() 渲染中文全部豆腐块，告警/分享图信息全失
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc' if bold else '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc' if bold else '/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc',
        '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
        '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf' if bold else '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    ]
    for path in candidates:
        if path and os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wechat_share_log_status_label(status):
    return {
        'sent': '已发送',
        'pending': '历史待人工核对',
        'queued_v2': '待助手领取',
        'delivery_started': '发送中',
        'failed': '失败',
        'skipped': '跳过',
        'sending': '发送中',
        'preparing': '准备中',
        'uncertain': '结果待确认',
    }.get(status, status or '-')


def _wechat_share_log_trigger_label(trigger_type):
    return {
        'scheduled': '定时分享',
        'manual': '手动分享',
        'manual_resend': '手动重发',
        'completed': '单据完成后分享',
        'test': '测试',
    }.get(trigger_type, trigger_type or '-')


def _wechat_share_log_message_summary(message, max_len=80):
    text = str(message or '').strip()
    if not text:
        return '-'
    if 'Failed to establish a new connection' in text or 'WinError 10061' in text:
        return '微信发送助手当时未启动或无法连接'
    text = ' '.join(text.split())
    if len(text) <= max_len:
        return text
    return text[:max_len - 1] + '...'
