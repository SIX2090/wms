"""企业微信通知与分享共同使用的配置读取和地址规则。"""
from urllib.parse import urlparse

from core.settings import get_system_setting


_WECOM_WEBHOOK_HOST = 'qyapi.weixin.qq.com'
_WECOM_WEBHOOK_PATH = '/cgi-bin/webhook/send'


def _wechat_share_wecom_webhook():
    """读取已配置的企业微信机器人 webhook（存 system_setting，免迁移）。空串=未配置。"""
    return str(get_system_setting('wechat_share_wecom_webhook', '') or '').strip()


def _wechat_share_wecom_webhook_allowed(webhook_url):
    """webhook 仅允许企业微信官方 send 端点（https + qyapi 主机 + 固定路径）。

    webhook 含密钥 key，若允许配置成任意外网地址，key 会随请求泄露给第三方，
    第三方即可借此向群内任意发消息/图片。对标 _wechat_share_helper_url_allowed。
    """
    try:
        parsed = urlparse(str(webhook_url or '').strip())
    except Exception:
        return False
    if parsed.scheme != 'https':
        return False
    if (parsed.hostname or '').lower() != _WECOM_WEBHOOK_HOST:
        return False
    return parsed.path.rstrip('/') == _WECOM_WEBHOOK_PATH
