"""AI-MOB-VOICE-F01 短音频网关选择与转写。"""
import base64
from urllib.parse import urlparse

import requests

from ai.model_errors import public_failure as _ai_llm_error_message
from ai.model_settings import ModelGateway
from ai.model_usage import _ai_llm_url_is_plaintext_remote


def _bind_asr_endpoint(*, config, get_system_setting):
    def _asr_tokenhub_endpoint():
        """按已配置的网关匹配语音协议。明文远程地址由调用端统一拒绝。"""
        base_url = get_system_setting(
            'ai_llm_base_url',
            config.get('WMS_LLM_BASE_URL') or '',
        ).strip()
        if not base_url:
            return ''
        try:
            parsed = urlparse(base_url)
            origin = f'{parsed.scheme}://{parsed.netloc}'
            if origin.lower() in ('https://api.openai.com', 'https://api.openai.com:443'):
                return 'https://api.openai.com/v1/audio/transcriptions'
            if 'tokenhub' not in (parsed.hostname or '').lower().split('.') and not _ai_llm_url_is_plaintext_remote(base_url):
                return ''
            return origin + '/v1/wand/asrproxy/sync_transcribe'
        except Exception:
            return ''

    return _asr_tokenhub_endpoint


def _bind_asr(gateway: ModelGateway, *, logger, _asr_tokenhub_endpoint):
    _ai_llm_configured = gateway.configured
    _ai_llm_headers = gateway.headers
    _ai_llm_timeout_seconds = gateway.timeout
    safe_ai_post = gateway.post

    def _asr_call_tokenhub(audio_bytes, voice_format='wav'):
        """通过当前网关转写短音频，返回 (text, error)。

        audio_bytes: 原始音频字节；voice_format: wav/mp3/m4a 等（写进
        voice_encode_format 帮助后端解码，缺省 auto）。
        错误返回 (None, '人类可读错误')；成功返回 (text, '')。
        """
        if not _ai_llm_configured():
            return None, '未配置大模型 API Key，语音识别不可用（系统设置 → AI助手参数）'
        endpoint = _asr_tokenhub_endpoint()
        if not endpoint:
            return None, '当前接口未配置兼容的语音识别服务，请使用文字输入'
        if _ai_llm_url_is_plaintext_remote(endpoint):
            return None, '语音识别外部端点必须使用 HTTPS，请配置有效证书的网关'
        if endpoint == 'https://api.openai.com/v1/audio/transcriptions':
            fmt = (voice_format or '').lower().lstrip('.')
            if fmt not in ('mp3', 'mp4', 'mpeg', 'mpga', 'm4a', 'wav', 'webm', 'flac', 'ogg'):
                return None, '不支持该录音格式，请使用 WAV、MP3 或 M4A'
            headers = {k: v for k, v in _ai_llm_headers().items() if k.lower() != 'content-type'}
            try:
                response = safe_ai_post(
                    endpoint, headers=headers, files={'file': ('voice.' + fmt, audio_bytes)},
                    data={'model': 'gpt-transcribe', 'language': 'zh'}, timeout=_ai_llm_timeout_seconds(),
                )
                result = response.json() if response.ok else {}
                text = str(result.get('text') or '').strip() if isinstance(result, dict) else ''
                if text:
                    return text, ''
            except (requests.RequestException, ValueError):
                pass
            return None, '语音转写未成功，请稍后重试或使用文字输入'
        try:
            b64 = base64.b64encode(audio_bytes).decode('ascii')
        except Exception:
            return None, '音频数据编码失败'
        payload = {
            'model': 'wand-asr-v1',
            'data': b64,
            'source': 'zh',
        }
        if voice_format:
            payload['voice_encode_format'] = voice_format
        try:
            response = safe_ai_post(
                endpoint,
                headers=_ai_llm_headers(),
                json=payload,
                timeout=max(_ai_llm_timeout_seconds(), 60),
            )
        except requests.RequestException as exc:
            logger.warning('TokenHub ASR request failed: %s', exc)
            return None, '语音识别服务连接失败，请稍后重试'
        if not response.ok:
            logger.warning('TokenHub ASR error: %s', _ai_llm_error_message(response))
            return None, '语音识别服务返回错误：{0}'.format(_ai_llm_error_message(response)[:120])
        try:
            data = response.json()
        except ValueError:
            return None, '语音识别服务响应格式异常'
        if data.get('status') not in (None, 'completed', 'succeeded', 'success'):
            return None, '语音识别任务未完成（status={0}）'.format(data.get('status'))
        output = data.get('output') or {}
        text = str(output.get('text') or '').strip()
        if not text:
            return None, '未识别到语音内容'
        return text, ''

    return _asr_call_tokenhub
