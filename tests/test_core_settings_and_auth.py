# -*- coding: utf-8 -*-
"""卡片 7 纯单元测试（零 app 导入）：验证 app/core/settings.py 与 app/core/auth.py 架构纯度与全部函数行为。"""
from __future__ import annotations

import ast
from copy import deepcopy
from datetime import datetime, timedelta
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, g

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core import auth as core_auth  # noqa: E402
from core import settings as core_settings  # noqa: E402

FORBIDDEN_IMPORTS = frozenset({'app', 'routes'})


@pytest.fixture(autouse=True)
def _check_setting_registry():
    """Each example must leave both application registries intact."""
    groups = core_settings._SYSTEM_SETTING_GROUPS
    definitions = core_settings._SYSTEM_SETTING_DEFINITIONS
    public_groups = core_settings.SYSTEM_SETTING_GROUPS
    public_definitions = core_settings.SYSTEM_SETTING_DEFINITIONS
    before = deepcopy((groups, definitions))
    with pytest.MonkeyPatch.context() as isolated:
        isolated.setattr(core_settings, '_SYSTEM_SETTING_GROUPS', [])
        isolated.setattr(core_settings, '_SYSTEM_SETTING_DEFINITIONS', {})
        # register_system_setting_groups 同时重绑公开别名，退出时四个引用均须恢复。
        isolated.setattr(core_settings, 'SYSTEM_SETTING_GROUPS', core_settings._SYSTEM_SETTING_GROUPS)
        isolated.setattr(core_settings, 'SYSTEM_SETTING_DEFINITIONS', core_settings._SYSTEM_SETTING_DEFINITIONS)
        yield
    assert core_settings._SYSTEM_SETTING_GROUPS is groups
    assert core_settings._SYSTEM_SETTING_DEFINITIONS is definitions
    assert core_settings.SYSTEM_SETTING_GROUPS is public_groups
    assert core_settings.SYSTEM_SETTING_DEFINITIONS is public_definitions
    assert (groups, definitions) == before


def _imported_roots(file_path: Path) -> set[str]:
    tree = ast.parse(file_path.read_text(encoding='utf-8'), filename=str(file_path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split('.', 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split('.', 1)[0])
    return roots


def _make_mini_flask_app() -> Flask:
    mini = Flask('card7-core-test')
    mini.config['SECRET_KEY'] = 'unit-test-secret'
    mini.add_url_rule('/login', 'login', lambda: 'login')
    mini.add_url_rule('/logout', 'logout', lambda: 'logout')
    mini.add_url_rule('/', 'index', lambda: 'index')
    return mini


def test_core_modules_and_web_idempotency_have_zero_app_or_routes_imports():
    """架构纯度：app/core/* 与已切入的 web_document_idempotency.py 绝不反向导入 app 或 routes。"""
    for rel in (
        'app/core/__init__.py',
        'app/core/settings.py',
        'app/core/setting_catalog.py',
        'app/core/auth.py',
        'app/services/web_document_idempotency.py',
    ):
        leaked = _imported_roots(ROOT / rel) & FORBIDDEN_IMPORTS
        assert leaked == set(), f'{rel} 出现禁止的反向依赖: {sorted(leaked)}'


# ==================== core.settings 覆盖 ====================

def test_build_setting_groups():
    from core.setting_catalog import build_setting_groups

    def definitions(config):
        groups = build_setting_groups(config, max_login_failures=8, account_lock_minutes=25)
        assert [group['key'] for group in groups] == [
            'master_data', 'inventory', 'purchase', 'barcode', 'document', 'import_export',
            'print', 'ai_assistant', 'ai_rollout', 'security', 'deployment',
        ]
        return {item['key']: item for group in groups for item in group['settings']}

    base = definitions({})
    configured = definitions({'INVENTORY_ALERT_ENABLED': True, 'WMS_LLM_ENABLED': False,
                              'WMS_LLM_TIMEOUT_SECONDS': '32.5', 'WMS_LLM_MAX_TOKENS': 720})
    assert base['inventory_alert_enabled']['default'] == '0'
    assert base['shipment_freight_enabled']['default'] == '1'
    assert base['shipment_freight_enabled']['type'] == 'bool'
    assert configured['inventory_alert_enabled']['default'] == '1'
    assert configured['ai_llm_enabled']['default'] == '0'
    assert configured['ai_llm_timeout_seconds']['default'] == '32'
    assert configured['ai_llm_max_tokens']['default'] == '720'
    assert configured['max_login_failures']['default'] == '8'
    assert configured['account_lock_minutes']['default'] == '25'
    configured['price_dimension_enabled']['default'] = '1'
    assert base['price_dimension_enabled']['default'] == '0'


def test_register_system_setting_groups():
    groups = [
        {
            'key': 'demo',
            'title': '测试分组',
            'settings': [
                {'key': 'demo_int', 'type': 'int', 'default': '10', 'min': 5, 'max': 20},
                {'key': 'demo_secret', 'type': 'secret', 'default': '', 'config_key': 'DEMO_SECRET'},
            ],
        }
    ]
    defs = core_settings.register_system_setting_groups(groups)
    assert set(defs) == {'demo_int', 'demo_secret'}


def test_get_system_setting(monkeypatch):
    mini = _make_mini_flask_app()
    store = {'k1': 'v1'}

    class _FakeRow:
        def __init__(self, val):
            self.value = val

    class _FakeQuery:
        calls = 0

        @classmethod
        def filter_by(cls, key):
            cls.calls += 1
            return SimpleNamespace(first=lambda: _FakeRow(store[key]) if key in store else None)

    from core import setting_record
    monkeypatch.setattr(setting_record, 'SystemSetting', SimpleNamespace(query=_FakeQuery))

    with mini.test_request_context('/'):
        assert core_settings.get_system_setting('k1', 'd') == 'v1'
        assert core_settings.get_system_setting('k1', 'd') == 'v1'
        assert _FakeQuery.calls == 1, '同请求内应命中 flask.g 缓存'
        assert core_settings.get_system_setting('missing', 'fallback') == 'fallback'


def test_set_system_setting(monkeypatch):
    mini = _make_mini_flask_app()
    added = []
    existing = {}

    class _FakeRow:
        def __init__(self, key):
            self.key = key
            self.value = None
            self.updated_at = None

    class _FakeQuery:
        @staticmethod
        def filter_by(key):
            return SimpleNamespace(
                with_for_update=lambda: SimpleNamespace(first=lambda: existing.get(key))
            )

    from core import setting_record
    monkeypatch.setattr(setting_record, 'SystemSetting', type('FakeSetting', (_FakeRow,), {'query': _FakeQuery}))
    monkeypatch.setattr(core_settings.db.session, 'add', lambda obj: added.append(obj))

    with mini.test_request_context('/'):
        row = core_settings.set_system_setting('batch_management_enabled', '1')
        assert row.value == '1'
        assert len(added) == 1
        assert g._system_setting_cache['batch_management_enabled'] == '1'


def test_get_system_setting_bool(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': {'a': '1', 'b': '0'}.get(k, d))
    assert core_settings.get_system_setting_bool('a') is True
    assert core_settings.get_system_setting_bool('b') is False
    assert core_settings.get_system_setting_bool('missing', default=True) is True


def test_get_system_setting_int(monkeypatch):
    core_settings.register_system_setting_groups([
        {'key': 'g', 'title': 'G', 'settings': [{'key': 'clamped', 'min': 2, 'max': 10}]}
    ])
    values = {'clamped': '99', 'low': '0', 'bad': 'nan'}
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': values.get(k, d))
    assert core_settings.get_system_setting_int('clamped', 5) == 10
    values['clamped'] = '0'
    assert core_settings.get_system_setting_int('clamped', 5) == 2
    assert core_settings.get_system_setting_int('bad', 7) == 7


def test_get_system_setting_float(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': {'r': '0.13', 'bad': 'x'}.get(k, d))
    assert core_settings.get_system_setting_float('r', 0.0) == 0.13
    assert core_settings.get_system_setting_float('bad', 1.5) == 1.5


def test_resolve_document_batch_no(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting_bool', lambda k, d=False: False)
    assert core_settings.resolve_document_batch_no('B01', previous='B01') == ('B01', None)
    assert core_settings.resolve_document_batch_no('', previous='B01') == ('B01', None)
    val, err = core_settings.resolve_document_batch_no('B02', previous='B01')
    assert val is None and '批次管理已停用' in err

    monkeypatch.setattr(core_settings, 'get_system_setting_bool', lambda k, d=False: True)
    assert core_settings.resolve_document_batch_no(' B02 ', previous='B01') == ('B02', None)


def test_inventory_alert_enabled(monkeypatch):
    mini = _make_mini_flask_app()
    mini.config['INVENTORY_ALERT_ENABLED'] = True
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    with mini.app_context():
        assert core_settings.inventory_alert_enabled() is True


def test_location_management_enabled(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': '1')
    assert core_settings.location_management_enabled() is True


def test_github_auto_update_enabled(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.github_auto_update_enabled() is False


def test_price_dimension_enabled(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': '0')
    assert core_settings.price_dimension_enabled() is False
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': '1')
    assert core_settings.price_dimension_enabled() is True


def test_max_login_failures(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.max_login_failures() == 5


def test_account_lock_minutes(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.account_lock_minutes() == 30


def test_material_code_editable(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.material_code_editable() is True


def test_allow_negative_stock(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.allow_negative_stock() is False


def test_allow_negative_location_stock(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.allow_negative_location_stock() is False


def test_location_available_stock_control(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.location_available_stock_control() is True


def test_location_required_on_save(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.location_required_on_save() is True


def test_purchase_in_order_requires_order():
    assert core_settings.purchase_in_order_requires_order() is False


def test_purchase_return_requires_order(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.purchase_return_requires_order() is True


def test_sales_outbound_requires_order(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.sales_outbound_requires_order() is False


def test_purchase_receipt_strict_order(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.purchase_receipt_strict_order() is True


def test_purchase_over_receive_control_mode(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.purchase_over_receive_control_mode() == 'forbid'


def test_purchase_order_to_in_order_enabled(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.purchase_order_to_in_order_enabled() is True


def test_import_max_rows(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.import_max_rows() == 3000


def test_export_max_rows(monkeypatch):
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    assert core_settings.export_max_rows() == 5000


def test_get_grouped_system_settings(monkeypatch):
    mini = _make_mini_flask_app()
    mini.config['ENV_SECRET'] = 'top-secret'
    core_settings.register_system_setting_groups([
        {
            'key': 'sec',
            'title': '安全',
            'settings': [
                {'key': 'flag', 'type': 'bool', 'default': '1'},
                {'key': 'api_key', 'type': 'secret', 'default': '', 'config_key': 'ENV_SECRET'},
            ],
        }
    ])
    monkeypatch.setattr(core_settings, 'get_system_setting', lambda k, d='': d)
    with mini.app_context():
        grouped = core_settings.get_grouped_system_settings()
    assert len(grouped) == 1
    flag_item, secret_item = grouped[0]['settings']
    assert flag_item['checked'] is True
    assert secret_item['has_value'] is True and secret_item['value'] == ''


def test_ensure_default_system_settings(monkeypatch):
    core_settings.register_system_setting_groups([
        {'key': 'g', 'title': 'G', 'settings': [{'key': 'k_new', 'default': '1', 'remark': 'r'}]}
    ])
    added = []
    committed = []

    class _FakeSetting:
        query = SimpleNamespace(filter_by=lambda key: SimpleNamespace(first=lambda: None))

        def __init__(self, key, value, remark):
            self.key, self.value, self.remark = key, value, remark

    from core import setting_record
    monkeypatch.setattr(setting_record, 'SystemSetting', _FakeSetting)
    monkeypatch.setattr(core_settings.db.session, 'add', lambda obj: added.append(obj))
    monkeypatch.setattr(core_settings.db.session, 'commit', lambda: committed.append(True))

    core_settings.ensure_default_system_settings()
    assert len(added) == 1 and added[0].key == 'k_new' and committed == [True]


# ==================== core.auth 覆盖 ====================

def test_hash_access_token():
    hashed = core_auth.hash_access_token('plain-token-123')
    assert hashed.startswith('sha256:') and len(hashed) == 7 + 64
    assert hashed == core_auth.hash_access_token('plain-token-123')


def test_is_hashed_access_token():
    assert core_auth.is_hashed_access_token(core_auth.hash_access_token('abc')) is True
    assert core_auth.is_hashed_access_token('plain-abc') is False
    assert core_auth.is_hashed_access_token(None) is False


def test_wants_json_error_response():
    mini = _make_mini_flask_app()
    with mini.test_request_context('/api/orders'):
        assert core_auth.wants_json_error_response() is True
    with mini.test_request_context('/report/api/inventory'):
        assert core_auth.wants_json_error_response() is True
    with mini.test_request_context('/orders', headers={'X-Requested-With': 'XMLHttpRequest'}):
        assert core_auth.wants_json_error_response() is True
    with mini.test_request_context('/orders', json={'a': 1}):
        assert core_auth.wants_json_error_response() is True
    with mini.test_request_context('/orders', headers={'Accept': 'text/html'}):
        assert core_auth.wants_json_error_response() is False


def test_get_next_target():
    mini = _make_mini_flask_app()
    with mini.test_request_context('/in_order/list?page=2'):
        assert core_auth.get_next_target() == '/in_order/list?page=2'
    with mini.test_request_context('/in_order/list'):
        assert core_auth.get_next_target() == '/in_order/list'


def test_is_safe_redirect_target():
    mini = _make_mini_flask_app()
    with mini.test_request_context('/', base_url='http://localhost:8080/'):
        assert core_auth.is_safe_redirect_target('/in_order/list') is True
        assert core_auth.is_safe_redirect_target('https://evil.example/phish') is False
        assert core_auth.is_safe_redirect_target('/login') is False
        assert core_auth.is_safe_redirect_target('') is False


def test_resolve_redirect_target():
    mini = _make_mini_flask_app()
    with mini.test_request_context('/', base_url='http://localhost:8080/'):
        assert core_auth.resolve_redirect_target('/in_order/list') == '/in_order/list'
        assert core_auth.resolve_redirect_target('https://evil.example') == '/'


def test_get_bearer_user(monkeypatch):
    mini = _make_mini_flask_app()
    user = SimpleNamespace(id=7, role='warehouse', is_active=True, must_change_password=False)
    token_row = SimpleNamespace(
        token='legacy-plain',
        revoked=False,
        expires_at=datetime.now() + timedelta(hours=2),
        last_used_at=None,
        user=user,
    )
    committed = []

    class _FakeQuery:
        @staticmethod
        def filter_by(token, revoked):
            hit = token_row if token == token_row.token and not revoked else None
            return SimpleNamespace(first=lambda: hit)

    import models
    monkeypatch.setattr(models, 'ApiToken', SimpleNamespace(query=_FakeQuery))
    monkeypatch.setattr(core_auth.db.session, 'commit', lambda: committed.append(True))

    with mini.test_request_context('/api/test', headers={'Authorization': 'Bearer legacy-plain'}):
        resolved = core_auth.get_bearer_user()
    assert resolved is user
    assert core_auth.is_hashed_access_token(token_row.token)
    assert committed == [True]


def test_make_api_required():
    mini = _make_mini_flask_app()
    fake_user = SimpleNamespace(id=1, role='warehouse')
    unauth = core_auth.make_api_required(lambda: None)(lambda u: ('ok', 200))
    auth = core_auth.make_api_required(lambda: fake_user)(lambda u: (u.role, 200))
    with mini.test_request_context('/api/x'):
        resp, status = unauth()
        assert status == 401 and resp.get_json()['status'] == 'error'
        assert auth() == ('warehouse', 200)


def test_make_api_role_required():
    mini = _make_mini_flask_app()
    wh = SimpleNamespace(id=2, role='warehouse')
    sales = SimpleNamespace(id=3, role='sales')
    admin = SimpleNamespace(id=1, role='admin')

    with mini.test_request_context('/api/x'):
        denied_view = core_auth.make_api_role_required(lambda: sales)('warehouse')(lambda u: ('ok', 200))
        _, status = denied_view()
        assert status == 403

        ok_view = core_auth.make_api_role_required(lambda: wh)('warehouse')(lambda u: ('ok', 200))
        assert ok_view() == ('ok', 200)

        admin_view = core_auth.make_api_role_required(lambda: admin)('warehouse')(lambda u: ('ok', 200))
        assert admin_view() == ('ok', 200)


def test_make_web_or_api_required(monkeypatch):
    mini = _make_mini_flask_app()
    monkeypatch.setattr(core_auth, 'current_user', SimpleNamespace(is_authenticated=False))
    with mini.test_request_context('/api/x'):
        unauth = core_auth.make_web_or_api_required(lambda: None)(lambda: ('ok', 200))
        _, status = unauth()
        assert status == 401

        bearer_ok = core_auth.make_web_or_api_required(lambda: SimpleNamespace(id=1))(lambda: ('ok', 200))
        assert bearer_ok() == ('ok', 200)


def test_make_web_or_api_role_required(monkeypatch):
    mini = _make_mini_flask_app()
    monkeypatch.setattr(core_auth, 'current_user', SimpleNamespace(is_authenticated=False))
    import session_csrf
    monkeypatch.setattr(session_csrf, 'validate_session_write', lambda: None)
    with mini.test_request_context('/api/x'):
        denied = core_auth.make_web_or_api_role_required(lambda: SimpleNamespace(role='sales'))('warehouse')(
            lambda: ('ok', 200)
        )
        _, status = denied()
        assert status == 403

        allowed = core_auth.make_web_or_api_role_required(lambda: SimpleNamespace(role='warehouse'))('warehouse')(
            lambda: ('ok', 200)
        )
        assert allowed() == ('ok', 200)


def test_role_required(monkeypatch):
    mini = _make_mini_flask_app()
    view = core_auth.role_required('warehouse')(lambda: 'ok')

    monkeypatch.setattr(core_auth, 'current_user', SimpleNamespace(is_authenticated=False))
    with mini.test_request_context('/secret'):
        resp = view()
        assert resp.status_code == 302 and '/login' in resp.headers['Location']

    monkeypatch.setattr(core_auth, 'current_user', SimpleNamespace(is_authenticated=True, role='sales'))
    with mini.test_request_context('/secret'):
        resp = view()
        assert resp.status_code == 302 and resp.headers['Location'] == '/'

    monkeypatch.setattr(core_auth, 'current_user', SimpleNamespace(is_authenticated=True, role='admin'))
    with mini.test_request_context('/secret'):
        assert view() == 'ok'
