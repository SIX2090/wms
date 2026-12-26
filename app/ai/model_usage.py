"""独立模型入口的当前请求用量和传输策略。"""
# AI_TASK: AI-C01
from flask import g, has_request_context


def _ai_note_usage(data):
    if has_request_context() and isinstance(data, dict):
        usage = data.get('usage')
        tokens = usage.get('total_tokens') if isinstance(usage, dict) else None
        if type(tokens) is int and 0 < tokens < 100000000:
            g.ai_reported_tokens = getattr(g, 'ai_reported_tokens', 0) + tokens


def _ai_llm_url_is_plaintext_remote(url):
    """True 表示 AI 端点是公网明文 HTTP：API Key、库存/单据数据、图片都会裸奔。"""
    from urllib.parse import urlparse
    parsed = urlparse((url or '').strip())
    if parsed.scheme == 'https':
        return False
    if parsed.scheme != 'http':
        return False
    host = (parsed.hostname or '').lower()
    return host not in ('127.0.0.1', 'localhost', '::1')
