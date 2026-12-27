"""敏感设置兼容层。实例配置按调用读取，历史明文与 enc: 密文沿用原格式。"""
import base64


class SecretEncryptionError(RuntimeError):
    """Sensitive settings must not be saved when encryption is unavailable."""


def _bind_setting_secrets(app, SecretEncryptionError):
    def _secret_encrypt(plain):
        """BUG-2026-08-16-019：用 Fernet 对称加密 API Key 等敏感配置。

        密钥由 SECRET_KEY 派生（SHA-256 后 base64），SECRET_KEY 由环境变量或
        instance/secret_key 持久化文件提供，同一实例内稳定。返回值带 'enc:' 前缀。
        加密失败时拒绝保存；异常不携带原始密钥或加密组件错误内容。
        """
        if not plain:
            return plain
        try:
            import hashlib
            from cryptography.fernet import Fernet
            _raw = str(app.config.get('SECRET_KEY') or '')
            if not _raw.strip():
                raise ValueError('Missing encryption key')
            _key = base64.urlsafe_b64encode(hashlib.sha256(_raw.encode('utf-8')).digest())
            return 'enc:' + Fernet(_key).encrypt(plain.encode('utf-8')).decode('ascii')
        except Exception:
            raise SecretEncryptionError('敏感配置加密失败') from None


    def _secret_decrypt(stored):
        """解密 'enc:' 前缀的密文；无前缀的值（历史明文）原样返回，向后兼容。"""
        if not stored:
            return ''
        if not stored.startswith('enc:'):
            return stored
        try:
            import hashlib
            from cryptography.fernet import Fernet, InvalidToken
            _raw = str(app.config.get('SECRET_KEY') or '')
            _key = base64.urlsafe_b64encode(hashlib.sha256(_raw.encode('utf-8')).digest())
            return Fernet(_key).decrypt(stored[4:].encode('ascii')).decode('utf-8')
        except InvalidToken:
            app.logger.warning('SECRET_KEY 变更导致 secret 无法解密，返回空值')
            return ''
        except Exception:
            app.logger.warning('secret 解密失败，返回空值', exc_info=True)
            return ''

    return _secret_encrypt, _secret_decrypt
