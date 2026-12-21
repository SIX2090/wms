"""AI_FIX_TASK: WMS-AI-THINK-001-FIX-REPORTS. Safe diagnostic categories for model errors."""
import logging
import re
import time

logger = logging.getLogger(__name__)


def _hints(response):
    try:
        error = response.json().get('error') or {}
        return ' '.join(str(error.get(k) or '') for k in ('type', 'code', 'message')).lower()
    except (AttributeError, ValueError, TypeError):
        return ''


def _quota_exhausted(response):
    if response.status_code != 429:
        return False
    hints = _hints(response)
    return any(k in hints for k in ('insufficient_quota', 'credit_balance_exhausted',
                                     'billing_hard_limit', 'exceeded your current quota'))


def _category(response):
    status = response.status_code
    if status == 503 and 'no_available_accounts' in _hints(response):
        return '模型代理暂无可用账号，请管理员检查账号状态和模型授权'
    if status != 429:
        return {400:'参数或模型格式不兼容',401:'认证失败，请管理员检查配置',
                403:'服务权限不足',408:'服务超时，请稍后重试'}.get(
                    status, '模型服务暂不可用，请稍后重试' if status >= 500 else '请求失败，请检查配置')
    hints = _hints(response)
    if _quota_exhausted(response):
        return '模型额度不足，请管理员核对余额和配额'
    if re.search(r'tokens per min|tokens_per_min|tokens/min|\btpm\b', hints):
        return '模型 Token 限流，请稍后重试'
    if re.search(r'requests per min|requests_per_min|\brpm\b', hints):
        return '模型请求频率限流，请稍后重试'
    if 'rate_limit' in hints or 'rate limit' in hints:
        return '模型服务限流，请稍后重试'
    return '模型服务限制请求，未明确是限流还是额度不足，请稍后核对'


def public_failure(response):
    category = _category(response)
    headers = getattr(response, 'headers', {}) or {}
    rid = headers.get('x-request-id')
    if not isinstance(rid, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',rid):
        rid = '-'
    logger.warning('AI upstream HTTP %s request_id=%s category=%s',response.status_code,rid,category)
    return f'HTTP {response.status_code}，{category}。'


def post_text(post):
    """Retry only a pre-answer text request once. Never retry files, writes or a partial stream."""
    response = post()
    # 流式上下文可能直到进入 with 才提供状态码，此时交由调用方处理。
    if getattr(response, 'status_code', None) not in (429, 502, 503, 504):
        return response
    headers = getattr(response, 'headers', {}) or {}
    if response.status_code == 503 and 'no_available_accounts' in _hints(response):
        return response
    if response.status_code == 429:
        reason = _category(response)
        if '额度' in reason or '限流' not in reason:
            return response
    delay = headers.get('Retry-After')
    if delay is not None and (not isinstance(delay,str) or not re.fullmatch(r'[012]',delay.strip())):
        return response
    if delay is None and response.status_code == 429:
        return response
    response.close()
    time.sleep(max(0.5,float(delay or 1)))
    return post()
