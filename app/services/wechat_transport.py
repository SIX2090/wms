"""本机助手和企业微信群的传输、健康探测及助手回执协议。"""
from datetime import datetime
import io
import os
import secrets
from urllib.parse import urlparse

import requests
from flask import request, url_for

from core.wecom import _wechat_share_wecom_webhook_allowed

# BUG-2026-09-14-034：本机回环 HTTP 调用（WMS→微信助手 /send、/health；助手→WMS）绝不走系统/环境代理。
# 服务器为拉取 GitHub 代码常驻代理软件，开启"系统代理"后 requests 会把 127.0.0.1 的回环请求
# 也路由到代理监听端口（实测 10090），代理无法处理回环目标 → HTTP 502 / read timeout，
# 这正是微信分享批量 502、健康检查超时的根因。显式传 proxies={'http': None, 'https': None}：
# requests 合并环境代理用 setdefault，显式 None 优先生效，select_proxy 返回 None → 直连本机，与代理开关无关。
_LOOPBACK_NO_PROXY = {'http': None, 'https': None}
_WECOM_IMAGE_MAX_BYTES = 2 * 1024 * 1024  # 企业微信 image 单张 ≤ 2MB
# BUG-2026-08-11-012：助手健康检查结果 30s 进程内缓存。
# 分享页每次打开都同步 GET /health（timeout=1.5s），助手离线时每次页面加载
# 都被卡住 1.5s；缓存后同一地址 30s 内直接命中，助手状态变化最多延迟 30s 可见。
_WECHAT_SHARE_HEALTH_CACHE = {'url': '', 'at': None, 'health': None}
_WECHAT_SHARE_HEALTH_CACHE_TTL_SECONDS = 30


def _wechat_share_helper_url_allowed(helper_url):
    """微信发送助手地址仅允许本机回环地址。

    直推请求会携带 WECHAT_HELPER_TOKEN 认证头；若允许配置成任意外网地址，
    token 会随请求明文泄露给第三方主机，第三方即可借此驱动本机微信发图。
    """
    try:
        parsed = urlparse(str(helper_url or '').strip())
    except Exception:
        return False
    if parsed.scheme not in ('http', 'https'):
        return False
    return (parsed.hostname or '').lower() in {'127.0.0.1', 'localhost', '::1'}


def _wechat_share_helper_health_url(config):
    helper_url = (
        os.environ.get('WMS_WECHAT_HELPER_URL', '').strip()  # BUG-2026-11-11-003 部署级覆盖优先
        or (config.helper_url or '').strip()
    )
    if not helper_url:
        return ''
    # 健康探测同样会发起 GET；复用直推通道的白名单，环境变量也不能指向外网地址。
    if not _wechat_share_helper_url_allowed(helper_url):
        return ''
    parsed = urlparse(helper_url)
    if not parsed.scheme or not parsed.netloc:
        return ''
    if parsed.path.endswith('/send'):
        return helper_url.rsplit('/send', 1)[0].rstrip('/') + '/health'
    return helper_url.rstrip('/') + '/health'


def _wechat_share_wecom_image_bytes(image_path):
    """读取分享图片字节；若超过企业微信 2MB 上限则用 Pillow 重编码/缩放至上限内。"""
    with open(image_path, 'rb') as file_obj:
        raw = file_obj.read()
    if len(raw) <= _WECOM_IMAGE_MAX_BYTES:
        return raw
    from PIL import Image  # 延迟导入：仅超限时才需要
    image = Image.open(image_path).convert('RGB')
    quality = 85
    data = raw
    for _ in range(6):
        buffer = io.BytesIO()
        image.save(buffer, 'JPEG', quality=quality)
        data = buffer.getvalue()
        if len(data) <= _WECOM_IMAGE_MAX_BYTES:
            return data
        quality = max(40, quality - 15)
        width, height = image.size
        image = image.resize((max(1, int(width * 0.85)), max(1, int(height * 0.85))))
    return data  # 尽力压缩后仍超限则原样返回，由企业微信侧报错


def _bind_helper_sender(app):
    def _wechat_share_send_image(config, image_path):
        """直推分享图片到本机微信发送助手，返回 (status, code, message)。

        status 直接写入 WechatShareLog.status：sent / pending / failed / uncertain。
        code 为机器可读结果码：ok / helper_not_configured / invalid_helper_url /
        token_not_configured / helper_offline / helper_timeout / auth_failed /
        send_error / http_<n>，或助手端透传码（no_receiver / clipboard_failed /
        wechat_window_not_found / open_contact_failed / paste_failed /
        send_key_failed / focus_lost / send_failed）。

        BUG-2026-08-11-010：取代脆弱的关键词匹配状态判定。
        2026-11-01：ConnectionError 也可能是已接收后的断连，不再自动重试；
        Timeout 同样不重试。持久化发送占位将这些结果标记为待确认。
        """
        helper_url = (
            os.environ.get('WMS_WECHAT_HELPER_URL', '').strip()  # BUG-2026-11-11-003 部署级覆盖优先
            or (config.helper_url or '').strip()
        )
        if not helper_url:
            return 'pending', 'helper_not_configured', '个人微信自动发送助手未配置，图片已生成待发送'
        try:
            parsed_helper_url = urlparse(helper_url)
            helper_url_safe = (parsed_helper_url.username is None
                               and parsed_helper_url.password is None
                               and parsed_helper_url.port != 0)
        except ValueError:
            helper_url_safe = False
        if not helper_url_safe or not _wechat_share_helper_url_allowed(helper_url):
            return 'failed', 'invalid_helper_url', '微信发送助手地址仅允许本机回环地址（http://127.0.0.1 或 http://localhost）'
        # BUG-2026-08-11-008：直推必须携带 helper token，否则助手端 _check_auth 一律 403。
        helper_token = str(app.config.get('WECHAT_HELPER_TOKEN') or '').strip()
        if not helper_token:
            return 'failed', 'token_not_configured', 'WECHAT_HELPER_TOKEN 未配置，无法直推微信发送助手'

        def _post_once():
            with open(image_path, 'rb') as image_file:
                files = {'image': (os.path.basename(image_path), image_file, 'image/png')}
                data = {
                    'sender_name': config.sender_name or '',
                    'sender_wechat_id': config.sender_wechat_id or '',
                    'receiver_name': config.receiver_name or '',
                    'receiver_wechat_id': config.receiver_wechat_id or '',
                    'receiver_search_key': config.receiver_search_key or config.receiver_name or '',
                    'receiver_type': config.receiver_type or 'person',
                    'auto_send': '1' if config.auto_send else '0',
                }
                # 调低超时（30s→10s）：避免微信发送助手挂起时占住 Waitress 线程 30s，
                # 导致线程池被打满、包括下推领料单在内的其它请求排队等待。
                return requests.post(
                    helper_url,
                    data=data,
                    files=files,
                    headers={'X-Wechat-Helper-Token': helper_token},
                    timeout=10,
                    # BUG-2026-09-14-034：回环直连，禁走系统/环境代理
                    proxies=_LOOPBACK_NO_PROXY,
                    # 令牌与图片不得跟随跳转，避免跨源泄漏及重复发送。
                    allow_redirects=False,
                )

        try:
            response = _post_once()
        except requests.exceptions.ConnectionError as exc:
            # ConnectionError also includes a reset *after* POST was accepted.
            # No transport retry without a receiver idempotency contract.
            app.logger.warning('微信发送助手连接异常，不自动重试')
            return 'failed', 'helper_offline', '微信发送助手连接异常，发送结果待核对；不自动重试，请核对接收端后人工重发'
        except requests.exceptions.Timeout:
            # 读超时：请求可能已被助手接收并执行，重试会重复发送，禁止自动重试
            app.logger.warning('微信发送助手响应超时，不做自动重试')
            return 'failed', 'helper_timeout', '微信发送助手响应超时；为避免重复发送不做自动重试，请确认助手状态后人工重发'
        except Exception as exc:
            # 异常文本可能含助手地址/内部信息，不写入日志或返回消息。
            app.logger.warning('微信发送助手调用失败（%s）', type(exc).__name__)
            return 'failed', 'send_error', '微信发送助手调用失败，请检查本机助手状态与配置'

        if 300 <= response.status_code < 400:
            return 'failed', 'helper_redirect_refused', '微信发送助手返回重定向，请核对本机助手地址后人工确认'
        if response.ok:
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            helper_status = str(payload.get('status') or '').lower()
            helper_code = str(payload.get('code') or '').strip() or 'ok'
            helper_msg = payload.get('msg') or payload.get('message') or '已提交本机微信发送助手'
            if helper_status == 'sent':
                return 'sent', helper_code, helper_msg
            if helper_status == 'ready':
                # 已粘贴仍需人工确认；不再作为未处理任务供轮询重复取出。
                return 'uncertain', helper_code, helper_msg
            return 'failed', helper_code if helper_code != 'ok' else 'send_failed', helper_msg
        if response.status_code == 403:
            return 'failed', 'auth_failed', '微信发送助手认证失败（token 不匹配），请检查 WECHAT_HELPER_TOKEN 配置是否一致'
        return 'failed', f'http_{response.status_code}', f'微信发送助手返回错误：HTTP {response.status_code}'

    return _wechat_share_send_image


def _bind_wecom_sender(app):
    def _wechat_share_send_wecom(webhook_url, image_path, caption=''):
        """推送分享图片到企业微信群机器人，返回 (status, code, message)。

        status: sent / pending / failed；code 机器可读：ok / wecom_not_configured /
        invalid_wecom_webhook / wecom_offline / wecom_timeout / wecom_error / wecom_<errcode>。
        可选 caption 以 markdown 先发（best-effort，失败不影响图片结果）。
        """
        import base64 as _b64
        import hashlib as _hashlib

        webhook_url = str(webhook_url or '').strip()
        if not webhook_url:
            return 'pending', 'wecom_not_configured', '企业微信机器人 webhook 未配置，图片已生成待发送'
        try:
            parsed_webhook = urlparse(webhook_url)
            webhook_safe = (parsed_webhook.username is None and parsed_webhook.password is None
                            and parsed_webhook.port in (None, 443))
        except ValueError:
            webhook_safe = False
        if not webhook_safe or not _wechat_share_wecom_webhook_allowed(webhook_url):
            return 'failed', 'invalid_wecom_webhook', '企业微信机器人 webhook 仅允许官方 https://qyapi.weixin.qq.com/cgi-bin/webhook/send 地址'

        def _post(payload):
            # 国内 endpoint 直连，禁走系统/环境代理（同 BUG-2026-09-14-034，防代理错误路由出境被拒）
            return requests.post(webhook_url, json=payload, timeout=10, proxies=_LOOPBACK_NO_PROXY,
                                 allow_redirects=False)

        try:
            image_bytes = _wechat_share_wecom_image_bytes(image_path)
            if caption:
                try:  # 摘要 best-effort：失败不阻断图片发送
                    _post({'msgtype': 'markdown', 'markdown': {'content': caption}})
                except Exception:
                    app.logger.warning('企业微信机器人摘要发送失败（继续发图片）')
            payload = {'msgtype': 'image', 'image': {
                'base64': _b64.b64encode(image_bytes).decode('ascii'),
                'md5': _hashlib.md5(image_bytes).hexdigest(),
            }}
            response = _post(payload)
        except requests.exceptions.ConnectionError as exc:
            # 异常文本可能含 webhook 的 key 查询参数，不写入日志或返回消息。
            app.logger.warning('企业微信机器人连接失败（%s）', type(exc).__name__)
            return 'failed', 'wecom_offline', '企业微信机器人连接失败，请检查服务器能否访问 qyapi.weixin.qq.com'
        except requests.exceptions.Timeout:
            app.logger.warning('企业微信机器人响应超时')
            return 'failed', 'wecom_timeout', '企业微信机器人响应超时，请稍后人工重发'
        except Exception as exc:
            app.logger.warning('企业微信机器人调用失败（%s）', type(exc).__name__)
            return 'failed', 'wecom_error', '企业微信机器人调用失败，请检查配置及网络状态'

        if 300 <= response.status_code < 400:
            return 'failed', 'wecom_redirect_refused', '企业微信机器人返回重定向，请核对 webhook 后人工确认'
        try:
            result = response.json()
        except ValueError:
            result = {}
        errcode = result.get('errcode')
        if errcode == 0:
            return 'sent', 'ok', '已推送到企业微信群'
        errmsg = result.get('errmsg') or f'HTTP {response.status_code}'
        return 'failed', f'wecom_{errcode}', f'企业微信机器人返回错误：{errmsg}（errcode={errcode}）'

    return _wechat_share_send_wecom


def _bind_delivery(_wechat_share_wecom_webhook, _wechat_share_send_wecom, _wechat_share_send_image):
    def _wechat_share_deliver(config, image_path, caption=''):
        """分享发送调度：已配企业微信 webhook 则走企业微信，否则回退本机助手。"""
        webhook_url = _wechat_share_wecom_webhook()
        if webhook_url:
            return _wechat_share_send_wecom(webhook_url, image_path, caption=caption)
        return _wechat_share_send_image(config, image_path)

    return _wechat_share_deliver


def _bind_helper_health(app):
    def _wechat_share_get_helper_health(config):
        from services.runtime_status import external_operations_paused
        if external_operations_paused():
            return {'online': False, 'ok': False, 'message': '当前部署已暂停微信助手联网探测'}
        health = {
            'configured': bool((config.helper_url or '').strip() or os.environ.get('WMS_WECHAT_HELPER_URL', '').strip()),
            'online': False,
            'wechat_window_found': False,
            'poll_enabled': False,
            'wms_base_url': '',
            'poll_interval': '',
            'message': '本机微信发送助手未配置',
            'checked_at': datetime.now(),
        }
        health_url = _wechat_share_helper_health_url(config)
        if not health_url:
            # 地址未配置时同步清掉缓存，避免换配置后命中旧地址的结果
            _WECHAT_SHARE_HEALTH_CACHE.update({'url': '', 'at': None, 'health': None})
            return health

        cache = _WECHAT_SHARE_HEALTH_CACHE
        now = datetime.now()
        if (
            cache['url'] == health_url
            and cache['at'] is not None
            and (now - cache['at']).total_seconds() < _WECHAT_SHARE_HEALTH_CACHE_TTL_SECONDS
            and cache['health'] is not None
        ):
            return dict(cache['health'])

        try:
            import requests
            # BUG-2026-09-14-034：回环直连，禁走系统/环境代理；健康探测同样禁止跟随跳转，
            # 避免 3xx 目标地址的响应 JSON 被当成助手状态吸收。
            response = requests.get(
                health_url, timeout=1.5, proxies=_LOOPBACK_NO_PROXY, allow_redirects=False,
            )
            if 300 <= response.status_code < 400:
                health['message'] = '微信发送助手返回重定向，请核对本机助手地址'
            elif not response.ok:
                health['message'] = f'助手返回 HTTP {response.status_code}'
            else:
                payload = response.json()
                health.update({
                    'online': payload.get('status') == 'ok',
                    'wechat_window_found': bool(payload.get('wechat_window_found')),
                    'poll_enabled': bool(payload.get('poll_enabled')),
                    'wms_base_url': payload.get('wms_base_url') or '',
                    'poll_interval': payload.get('poll_interval') or '',
                    'message': '助手在线' if payload.get('status') == 'ok' else (payload.get('msg') or '助手状态异常'),
                })
        except Exception as exc:
            # 异常文本可能含回环地址/内部信息，不写入日志或返回消息。
            app.logger.warning('微信助手健康探测失败（%s）', type(exc).__name__)
            health['message'] = '助手不可用，请检查本机微信发送助手状态'
        health['checked_at'] = now
        cache.update({'url': health_url, 'at': now, 'health': dict(health)})
        return health

    return _wechat_share_get_helper_health


def _bind_helper_auth(app):
    def _wechat_helper_authorized():
        expected = str(app.config.get('WECHAT_HELPER_TOKEN') or '').strip()
        # 仅允许通过 HTTP header 传递 token，避免 URL query 参数被访问日志/Referer/浏览器历史泄露
        provided = (
            request.headers.get('X-Wechat-Helper-Token')
            or ''
        ).strip()
        # secrets.compare_digest 的 str 版本只接受 ASCII：非 ASCII 请求头会抛 TypeError
        # 变成 500。这里直接判定为未授权，ASCII token 仍走原来的定时安全比较。
        if not (expected and provided and expected.isascii() and provided.isascii()):
            return False
        return secrets.compare_digest(expected, provided)

    return _wechat_helper_authorized


def _wechat_helper_task_payload(log):
    return {
        'id': log.id,
        'module_key': log.module_key,
        'order_id': log.order_id,
        'order_no': log.order_no,
        'receiver_name': log.receiver_name or '',
        'receiver_wechat_id': log.receiver_wechat_id or '',
        'receiver_search_key': (log.config.receiver_search_key if log.config else '') or log.receiver_name or log.receiver_wechat_id or '',
        'receiver_type': (log.config.receiver_type if log.config else '') or 'person',
        'auto_send': bool(log.config.auto_send if log.config else False),
        'created_at': log.created_at.strftime('%Y-%m-%d %H:%M:%S') if log.created_at else '',
        'image_url': url_for('wechat_helper_task_image', log_id=log.id),
        'report_url': url_for('wechat_helper_report_task', log_id=log.id),
    }
