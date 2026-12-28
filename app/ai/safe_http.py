"""Keep sensitive POST redirects on the configured HTTP origin."""
from threading import local
from urllib.parse import urljoin, urlsplit

import requests
from flask import has_request_context, request


class UnsafeRedirect(requests.RequestException):
    """A redirect would send a request outside its original origin."""


def _origin(url):
    parsed = urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        raise ValueError('invalid origin')
    port = parsed.port
    if port == 0:
        raise ValueError('invalid port')
    return (parsed.scheme, parsed.hostname.lower(), port or (443 if parsed.scheme == 'https' else 80))


# 只有已验证要求使用 max_completion_tokens 的模型才转换参数。
_COMPLETION_MODELS = frozenset({'gpt-6.3-astra'})
# AI_FIX_TASK: AI-C01-FIX-LATENCY-20261228-001
# 同一工作线程保留官方接口的连接池，不留 Session、Cookie、请求头和业务内容。
_transport = local()


def post(url, *, astra_effort='low', **kwargs):
    """Send using requests while rejecting cross-origin redirects before replay.

    The requests response hook runs for each response before it follows Location.
    Requests remains responsible for normal same-origin redirect semantics.
    """
    if has_request_context() and request.environ.get('wms.ai_unsafe_redirect_blocked'):
        raise UnsafeRedirect('请求重定向超出原始服务，已停止')
    try:
        original = _origin(requests.Request('POST', url).prepare().url)
    except (ValueError, requests.RequestException):
        if has_request_context():
            request.environ['wms.ai_unsafe_redirect_blocked'] = True
        raise UnsafeRedirect('请求地址无效') from None

    def check_redirect(response, *args, **options):
        try:
            location = requests.sessions.Session.get_redirect_target(None, response)
            if location:
                target = urljoin(response.url, location)
                prepared = requests.Request('GET', target).prepare().url
                if _origin(prepared) != original:
                    raise ValueError('different origin')
        except (ValueError, UnicodeError, requests.RequestException):
            if has_request_context():
                request.environ['wms.ai_unsafe_redirect_blocked'] = True
            response.close()
            raise UnsafeRedirect('请求重定向超出原始服务，已停止') from None
        return response

    # AI_FIX_TASK: WMS-AI-THINK-001-ASTRA。重试会复用原载荷，不能在原字典上修改。
    payload = kwargs.get('json')
    if isinstance(payload, dict) and payload.get('model') in _COMPLETION_MODELS and 'messages' in payload:
        body = dict(payload)
        body.pop('temperature', None)
        limit = body.pop('max_tokens', None)
        effort = body.setdefault('reasoning_effort', astra_effort)
        if limit is not None:
            # 补足推理与正文共用的预算，避免沿用旧的 200/420 截断值。
            body.setdefault('max_completion_tokens', max(limit, 4096 if effort == 'high' else 2048))
        kwargs['json'] = body
    kwargs['hooks'] = {'response': check_redirect}
    if (original == ('https', 'api.openai.com', 443)
            and urlsplit(url).path == '/v1/chat/completions'
            and kwargs.get('verify', True) is True and not kwargs.get('cert')):
        if not hasattr(_transport, 'adapter'):
            _transport.adapter = requests.adapters.HTTPAdapter(pool_connections=1, pool_maxsize=1)
        with requests.Session() as session:
            session.mount('https://', _transport.adapter)
            try:
                return session.post(url, **kwargs)
            finally:
                # Session 退出时只关闭本次创建的资源，流式响应仍由消费方关闭。
                session.adapters.pop('https://')
    return requests.post(url, **kwargs)
