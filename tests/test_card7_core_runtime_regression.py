# -*- coding: utf-8 -*-
"""卡片 7 隔离运行态回归：验证 app.py 原位重导出、同请求设置缓存及 monkeypatch get_bearer_user 透明兼容。"""
from __future__ import annotations

from types import SimpleNamespace

import app as w
from core import auth as core_auth
from core import settings as core_settings


def test_app_reexports_core_settings_and_auth_symbols():
    """app.py 原位重导出与 app/core/* 底座保持同一实现，零破坏历史调用方。"""
    assert w.get_system_setting is core_settings.get_system_setting
    assert w.set_system_setting is core_settings.set_system_setting
    assert w.location_management_enabled is core_settings.location_management_enabled
    assert w.allow_negative_stock is core_settings.allow_negative_stock
    assert w.ensure_default_system_settings is core_settings.ensure_default_system_settings
    assert w.hash_access_token is core_auth.hash_access_token
    assert w.is_hashed_access_token is core_auth.is_hashed_access_token
    assert w.get_bearer_user is core_auth.get_bearer_user
    assert w.role_required is core_auth.role_required
    assert 'price_dimension_enabled' in core_settings._SYSTEM_SETTING_DEFINITIONS
    with w.app.test_request_context('/api/probe'):
        assert w.wants_json_error_response() is core_auth.wants_json_error_response() is True


def test_runtime_settings_write_and_read_consistency_in_request(monkeypatch):
    """同请求内经 core.settings 写后读立刻一致，且跨请求读到已提交新值。"""
    monkeypatch.setitem(w.app.config, 'TESTING', True)
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        w.db.drop_all()
        w.db.create_all()
        with w.app.test_request_context('/'):
            assert core_settings.location_management_enabled() is False
            w.set_system_setting('location_management_enabled', '1')
            assert core_settings.location_management_enabled() is True
            assert w.location_management_enabled() is True
            w.db.session.commit()
        with w.app.test_request_context('/'):
            assert core_settings.location_management_enabled() is True


def test_runtime_monkeypatch_app_get_bearer_user_honored_by_decorators(monkeypatch):
    """兼容历史测试：monkeypatch w.get_bearer_user 时，w.api_role_required 仍准确感知新用户。"""
    fake_wh = SimpleNamespace(id=99, role='warehouse', is_active=True, must_change_password=False)
    monkeypatch.setattr(w, 'get_bearer_user', lambda: fake_wh)
    decorated = w.api_role_required('warehouse')(lambda u: (u.id, 200))
    with w.app.test_request_context('/api/probe'):
        assert decorated() == (99, 200)


def test_runtime_monkeypatch_app_get_system_setting_honored_by_typed_helpers(monkeypatch):
    """兼容历史测试：monkeypatch w.get_system_setting 时，w.get_system_setting_int/bool/float 透明透传。"""
    monkeypatch.setattr(w, 'get_system_setting', lambda k, d='': {'ai_llm_timeout_seconds': '35'}.get(k, d))
    assert w.get_system_setting_int('ai_llm_timeout_seconds', 20) == 35
    assert w.get_system_setting_bool('nonexistent_flag', True) is True
    assert w.get_system_setting_float('ai_llm_timeout_seconds', 0.0) == 35.0
