"""AI-C02、AI-MOB-VOICE-F01 模型配置及语音依赖。"""

from dataclasses import dataclass
from typing import Any, Callable

from ai.ops.rollout_runtime import _ai_feature_enabled
from ai.ops.rollout_runtime import _ai_global_enabled
from ai.ops.rollout_runtime import (
    _ai_allowed_user_ids, _ai_degrade_local_only, _ai_force_fallback, _ai_rollout_mode,
)
from ai.model_requests import _ai_override_value, _ai_business_context_text, _ai_chat_effort
from ai.model_settings import ModelGateway, ModelSettings, _bind_model_access
from core.setting_secrets import _bind_setting_secrets
from core.setting_secrets import SecretEncryptionError
from ai.documents.vision_parsing import (
    _is_valid_document_extract,
    _ai_extract_json_object,
    _ai_material_alias_key,
    _ai_vision_extracted_fallback_reply,
    _ai_vision_parse_extracted,
)

# PC、原生端及旧调用方直接复用相同的附件解析器。
from ai.documents.attachments import (
    _ai_normalize_file_attachments, _ai_normalize_image_attachments,
    _ai_parse_excel_bytes, _ai_parse_pdf_bytes, _ai_prepare_vision_image,
)
from ai.model_usage import _ai_note_usage, _ai_llm_url_is_plaintext_remote
from ai.text_models import _AI_OUTPUT_LIMIT_NOTE, _bind_text_models
from ai.vision_models import _bind_vision_models
from assembly.assistant import bind_speech


@dataclass(frozen=True)
class ModelInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    _ai_capability_allowed: Any
    _ai_llm_api_key: Any
    _ai_llm_configured: Any
    _ai_llm_enabled: Any
    _ai_llm_endpoint: Any
    _ai_llm_headers: Any
    _ai_llm_max_tokens: Any
    _ai_llm_model: Any
    _ai_llm_timeout_seconds: Any
    _ai_llm_vision_enabled: Any
    _asr_tokenhub_endpoint: Any
    get_system_setting: Any
    get_system_setting_bool: Any
    get_system_setting_float: Any
    get_system_setting_int: Any
    safe_ai_post: Any


def _assemble_model(
    _ai_idempotency, app, current: Callable[[], ModelInputs],
):
    """AI-C02、AI-MOB-VOICE-F01 模型配置及语音依赖。"""

    def _ai_rule_based_response(message):
        # 旧的收发明细内部调用保持兼容。对话入口不再调用规则问答或自动建单。
        from ai.read_queries import _period_query
        return _period_query(message)

    _secret_encrypt, _secret_decrypt = _bind_setting_secrets(app, SecretEncryptionError)
    _model_settings = ModelSettings(
        config=app.config, logger=app.logger,
        setting=lambda *a, **kw: current().get_system_setting(*a, **kw),
        boolean=lambda *a, **kw: current().get_system_setting_bool(*a, **kw),
        integer=lambda *a, **kw: current().get_system_setting_int(*a, **kw),
        number=lambda *a, **kw: current().get_system_setting_float(*a, **kw),
        decrypt=_secret_decrypt,
    )
    _ai_llm_enabled = _model_settings._ai_llm_enabled
    _ai_llm_api_key = _model_settings._ai_llm_api_key
    _ai_llm_model_for_purpose = _model_settings._ai_llm_model_for_purpose
    _ai_llm_vision_enabled = _model_settings._ai_llm_vision_enabled
    _ai_llm_model = _model_settings._ai_llm_model
    _ai_llm_timeout_seconds = _model_settings._ai_llm_timeout_seconds
    _ai_llm_max_tokens = _model_settings._ai_llm_max_tokens
    _ai_llm_endpoint = _model_settings._ai_llm_endpoint
    _ai_llm_configured, _ai_llm_headers = _bind_model_access(
        _ai_llm_enabled=lambda overrides=None: current()._ai_llm_enabled(overrides),
        _ai_llm_api_key=lambda overrides=None: current()._ai_llm_api_key(overrides),
    )
    _model_gateway = ModelGateway(
        configured=lambda *args, **kwargs: current()._ai_llm_configured(*args, **kwargs),
        endpoint=lambda *args, **kwargs: current()._ai_llm_endpoint(*args, **kwargs),
        headers=lambda *args, **kwargs: current()._ai_llm_headers(*args, **kwargs),
        model=lambda *args, **kwargs: current()._ai_llm_model(*args, **kwargs),
        max_tokens=lambda *args, **kwargs: current()._ai_llm_max_tokens(*args, **kwargs),
        timeout=lambda *args, **kwargs: current()._ai_llm_timeout_seconds(*args, **kwargs),
        vision_enabled=lambda *args, **kwargs: current()._ai_llm_vision_enabled(*args, **kwargs),
        post=lambda *a, **kw: current().safe_ai_post(*a, **kw),
    )
    _ai_call_llm_intent, _ai_call_llm_chat = _bind_text_models(
        _model_gateway, logger=app.logger,
        _ai_capability_allowed=lambda *a, **kw: current()._ai_capability_allowed(*a, **kw),
        record_chat_run=_ai_idempotency.record_chat_run,
    )
    _ai_call_llm_vision, _ai_test_llm_vision = _bind_vision_models(_model_gateway, logger=app.logger)
    _asr_tokenhub_endpoint, _asr_call_tokenhub = bind_speech(
        app,
        gateway=_model_gateway,
        get_setting=lambda *a, **kw: current().get_system_setting(*a, **kw),
        current_endpoint=lambda: current()._asr_tokenhub_endpoint(),
    )

    return (
        _ai_rule_based_response, _secret_encrypt, _secret_decrypt, _model_settings, _ai_llm_enabled,
        _ai_llm_api_key, _ai_llm_model_for_purpose, _ai_llm_vision_enabled, _ai_llm_model, _ai_llm_timeout_seconds,
        _ai_llm_max_tokens, _ai_llm_endpoint, _ai_llm_configured, _ai_llm_headers, _model_gateway,
        _ai_call_llm_intent, _ai_call_llm_chat, _ai_call_llm_vision, _ai_test_llm_vision, _asr_tokenhub_endpoint,
        _asr_call_tokenhub,
    )
