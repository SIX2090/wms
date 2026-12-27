"""AI-C02 模型配置。绑定配置读取器，模型、开关和凭据不跨请求缓存。"""
from dataclasses import dataclass
from typing import Callable

from ai.model_requests import _ai_override_value
from ai.model_usage import _ai_llm_url_is_plaintext_remote
from ai.ops.rollout_runtime import _ai_degrade_local_only, _ai_feature_enabled, _ai_global_enabled


_ai_llm_plaintext_warned = False


@dataclass(frozen=True)
class ModelSettings:
    config: dict
    logger: object
    setting: Callable
    boolean: Callable
    integer: Callable
    number: Callable
    decrypt: Callable

    def _ai_llm_enabled(self, overrides=None):
        if not _ai_global_enabled() or _ai_degrade_local_only():
            return False
        override = _ai_override_value(overrides, 'ai_llm_enabled')
        if override is not None:
            return override == '1'
        return self.boolean('ai_llm_enabled', bool(self.config.get('WMS_LLM_ENABLED', True)))

    def _ai_llm_api_key(self, overrides=None):
        override = _ai_override_value(overrides, 'ai_llm_api_key')
        if override:
            return override
        stored = self.setting('ai_llm_api_key', '')
        if stored:
            return self.decrypt(stored).strip()
        return str(self.config.get('WMS_LLM_API_KEY') or '').strip()

    # AI_FIX_TASK: WMS-AI-THINK-001-ASTRA
    def _ai_llm_model_for_purpose(self, purpose=None, overrides=None):
        """场景未指定模型时沿用当前接口的默认模型，不跨供应商选型。"""
        if purpose:
            key = f'ai_llm_model_{purpose}'
            selected = (overrides or {}).get(key, self.setting(key, ''))
            if str(selected or '').strip():
                return str(selected).strip()
        default = (overrides or {}).get('ai_llm_model') or self.setting(
            'ai_llm_model', self.config.get('WMS_LLM_MODEL', 'gpt-4.1-mini'))
        return str(default or 'gpt-4.1-mini').strip()

    def _ai_llm_vision_enabled(self, overrides=None):
        if not _ai_feature_enabled('ai_feature_vision_enabled', True):
            return False
        override = _ai_override_value(overrides, 'ai_llm_vision_enabled')
        if override is not None:
            return override == '1'
        return self.boolean('ai_llm_vision_enabled', True)

    def _ai_llm_model(self, overrides=None, purpose=None):
        return self._ai_llm_model_for_purpose(purpose, overrides)

    def _ai_llm_timeout_seconds(self, overrides=None):
        override = _ai_override_value(overrides, 'ai_llm_timeout_seconds')
        if override:
            try:
                return max(1.0, min(60.0, float(override)))
            except ValueError:
                return 8.0
        return self.number('ai_llm_timeout_seconds', float(self.config.get('WMS_LLM_TIMEOUT_SECONDS') or 20))

    def _ai_llm_max_tokens(self, overrides=None):
        override = _ai_override_value(overrides, 'ai_llm_max_tokens')
        if override:
            try:
                return max(50, min(4096, int(override)))
            except ValueError:
                return 300
        # WMS-AI-THINK-001：思考型模型推理消耗大量 token（实测简单问答 reasoning 181 tokens），
        # 默认 300 会导致 content 截断为空、AI 静默降级本地规则；默认提至 1500（仍可设置页下调）。
        return self.integer('ai_llm_max_tokens', int(self.config.get('WMS_LLM_MAX_TOKENS') or 1500))

    def _ai_llm_endpoint(self, overrides=None):
        global _ai_llm_plaintext_warned
        override = _ai_override_value(overrides, 'ai_llm_base_url')
        base_url = override or self.setting(
            'ai_llm_base_url',
            self.config.get('WMS_LLM_BASE_URL') or 'https://api.openai.com/v1/chat/completions',
        ).strip()
        normalized = base_url.rstrip('/')
        endpoint = normalized if normalized.endswith('/chat/completions') else normalized + '/chat/completions'
        # A08：拒绝发送明文凭证，不能通过环境变量关闭；保留首次告警。
        if _ai_llm_url_is_plaintext_remote(endpoint) and not _ai_llm_plaintext_warned:
            _ai_llm_plaintext_warned = True
            try:
                self.logger.critical(
                    '[SECURITY] AI LLM endpoint uses plaintext HTTP: %s —— API Key、单据数据与图片'
                    '已阻止发送。请改为 HTTPS 或 127.0.0.1 本地代理（审计 §6.6）。', '[redacted]')
            except Exception:
                pass
        if _ai_llm_url_is_plaintext_remote(endpoint):
            raise RuntimeError(
                'AI 外部端点必须使用 HTTPS，请配置有效证书的网关；当前可继续人工录入')
        return endpoint




def _bind_model_access(_ai_llm_enabled, _ai_llm_api_key):
    def _ai_llm_configured(overrides=None):
        return bool(
            _ai_llm_enabled(overrides)
            and _ai_llm_api_key(overrides)
        )


    def _ai_llm_headers(overrides=None):
        return {
            'Authorization': f'Bearer {_ai_llm_api_key(overrides)}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) WMS-AI-Assistant/1.0',
        }

    return _ai_llm_configured, _ai_llm_headers


@dataclass(frozen=True)
class ModelGateway:
    """延迟读取可替换的模型设置与安全传输。只保存函数，不保存请求数据。"""
    configured: Callable
    endpoint: Callable
    headers: Callable
    model: Callable
    max_tokens: Callable
    timeout: Callable
    vision_enabled: Callable
    post: Callable
