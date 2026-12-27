"""真实 Flask 请求上下文中的公共响应、权限和会话契约。"""
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import Response, session
from flask_login import login_user
from werkzeug.exceptions import Conflict

import app as w
import utils
from tests.test_purchase_selection_search_scope import selection_case


def test_get_config(monkeypatch):
    from config import ProductionConfig, TestingConfig, get_config
    monkeypatch.setenv('FLASK_ENV', 'testing')
    assert get_config() is TestingConfig
    monkeypatch.setenv('FLASK_ENV', 'unknown')
    assert get_config() is ProductionConfig


def test_api_error():
    with w.app.app_context():
        response, code = w.api_error('单据冲突', 409)
        assert code == 409 and response.json == {'status': 'error', 'msg': '单据冲突'}


def test_api_json_error():
    with w.app.app_context():
        response, code = w.api_json_error('数量不符')
        assert code == 400 and response.json['success'] is False
        assert response.json['message'] == response.json['msg'] == '数量不符'


def test_api_json_success():
    with w.app.app_context():
        payload = {'rows': [], 'total': 0}
        response = w.api_json_success(payload, '查询完成')
        assert response.json['success'] is True and response.json['data'] == payload
        assert response.json['message'] == response.json['msg'] == '查询完成'


def test_apply_security_headers():
    for path, expected in [('/static/js/app.js', 'public'), ('/purchase_order', 'no-store')]:
        with w.app.test_request_context(path):
            response = w.apply_security_headers(Response('ok'))
            assert expected in response.headers['Cache-Control']
            assert ('Pragma' in response.headers) == (expected == 'no-store')


def test_limit_query_string_length():
    with w.app.test_request_context('/?q=' + 'a' * 2046):
        assert w.limit_query_string_length() is None
    with w.app.test_request_context('/?q=' + 'a' * 2047):
        response, code = w.limit_query_string_length()
        assert code == 414 and '2049' in response.json['msg']


def test_not_found():
    with w.app.test_request_context('/api/missing'):
        response, code = w.not_found(None)
        assert code == 404 and '不存在' in response.json['msg']


def test_method_not_allowed():
    with w.app.test_request_context('/api/purchase_order/selectable', method='POST'):
        response, code = w.method_not_allowed(None)
        assert code == 405 and '不被允许' in response.json['msg']


def test_handle_csrf_error():
    with w.app.test_request_context('/login', method='POST', headers={'Accept': 'text/html'}):
        response, code = w.handle_csrf_error(None)
        assert code == 302 and response.location == '/login'
        assert 'csrf_token=;' in response.headers['Set-Cookie']
    with w.app.test_request_context('/api/save', method='POST'):
        response, code = w.handle_csrf_error(None)
        assert code == 400 and '刷新' in response.json['msg']


def test_internal_error(selection_case):
    w.db.session.add(w.Supplier(code='ROLLBACK', name='应回退'))
    w.db.session.flush()
    with w.app.test_request_context('/api/purchase_order/selectable'):
        response, code = w.internal_error(RuntimeError('diagnostic-only'))
        assert code == 500 and 'diagnostic-only' not in response.get_data(as_text=True)
        assert w.Supplier.query.filter_by(code='ROLLBACK').count() == 0


def test_handle_exception():
    with w.app.test_request_context('/api/save'):
        response, code = w.handle_exception(Conflict('版本冲突'))
        assert code == 409 and response.json['msg'] == '版本冲突'


def test_unauthorized():
    with w.app.test_request_context('/api/purchase_order/selectable'):
        response, code = w.unauthorized()
        assert code == 401 and '登录' in response.json['msg']


def test_is_read_only_role():
    assert utils.is_read_only_role('finance')
    assert not utils.is_read_only_role('warehouse')


def test_read_only_path_denied():
    with w.app.test_request_context('/system_settings'):
        assert utils.read_only_path_denied()
        assert utils.read_only_path_denied('/user/2/edit')
        assert not utils.read_only_path_denied('/purchase_order')
        assert not utils.read_only_path_denied('/user_manual')


def test_wants_json_response():
    guard = utils.require_role('warehouse')(lambda: 'denied endpoint')
    with w.app.test_request_context('/purchase_order', headers={'X-Requested-With': 'XMLHttpRequest'}):
        response, code = guard()
        assert code == 401 and response.json['msg'] == '请先登录'
    with w.app.test_request_context('/purchase_order', headers={'Accept': 'text/html'}):
        response = guard()
        assert response.status_code == 302 and urlsplit(response.location).path == '/login'


@pytest.fixture
def warehouse_user(selection_case):
    return w.User.query.filter_by(username='selection-fixture').one()


def test_deny(warehouse_user):
    with w.app.test_request_context('/api/forbidden'):
        login_user(warehouse_user)
        response, code = utils.require_role('admin')(lambda: 'should not run')()
        assert code == 403 and '没有权限' in response.json['msg']


def test_require_role(warehouse_user):
    seen = []
    with w.app.test_request_context('/api/purchase_order/selectable'):
        login_user(warehouse_user)
        protected = utils.require_role('warehouse')(lambda: seen.append('ok'))
        protected()
        assert seen == ['ok']
        assert protected._required_roles == {'warehouse'}


def test_decorated_function(warehouse_user):
    with w.app.test_request_context('/api/forbidden'):
        login_user(warehouse_user)
        called = []
        def restricted():
            called.append(True)
        result, code = utils.require_role('sales')(restricted)()
        assert code == 403 and result.json['status'] == 'error' and not called


def test_load_user(warehouse_user):
    assert w.load_user(warehouse_user.get_id()) is warehouse_user
    assert w.load_user(f'{warehouse_user.id}:{warehouse_user.session_version + 1}') is None
    assert w.load_user('invalid:1') is None


def test_refresh_session_lifetime(warehouse_user):
    with w.app.test_request_context('/purchase_order'):
        login_user(warehouse_user)
        session.permanent = True
        session.modified = False
        w.refresh_session_lifetime()
        assert session.modified
    with w.app.test_request_context('/static/js/app.js'):
        login_user(warehouse_user)
        session.permanent = True
        session.modified = False
        w.refresh_session_lifetime()
        assert not session.modified


def test_enforce_initial_password_change(warehouse_user):
    with w.app.test_request_context('/api/purchase_order/selectable'):
        login_user(warehouse_user)
        warehouse_user.must_change_password = True
        response, code = w.enforce_initial_password_change()
        assert code == 403 and '修改初始密码' in response.json['msg']
        assert response.json['redirect'].endswith('/change_password')


def test_validate_password_strength(monkeypatch):
    monkeypatch.setenv('PASSWORD_MIN_LENGTH', '10')
    assert not w.validate_password_strength('x' * 9)[0]
    assert w.validate_password_strength('x' * 10) == (True, None)


def test_inject_query_helpers(selection_case):
    with w.app.test_request_context('/purchase_order'):
        for value in ('1', '0'):
            w.set_system_setting('price_dimension_enabled', value)
            w.db.session.commit()
            assert w.inject_query_helpers()['price_dimension_enabled'] is (value == '1')


def test_context_resolves_each_legacy_setting_at_render_time(selection_case, monkeypatch):
    with w.app.test_request_context('/sales/dashboard'):
        initial = w.inject_query_helpers()
        switches = {
            'sales_source_required': 'sales_outbound_requires_order',
            'location_management_enabled': 'location_management_enabled',
            'material_code_editable': 'material_code_editable',
            'price_dimension_enabled': 'price_dimension_enabled',
            'inventory_alert_enabled': 'inventory_alert_enabled',
        }
        for key, name in switches.items():
            monkeypatch.setattr(w, name, lambda key=key: not initial[key])
        original_bool = w.get_system_setting_bool

        def read_bool(key, default=False):
            if key == 'batch_management_enabled':
                return not initial[key]
            return original_bool(key, default)

        monkeypatch.setattr(w, 'get_system_setting_bool', read_bool)
        monkeypatch.setattr(w, 'max_login_failures', lambda: 9)
        monkeypatch.setattr(w, 'account_lock_minutes', lambda: 18)
        monkeypatch.setattr(w, '_compute_asset_version', lambda filename: 'test-revision')
        actual = {}
        w.app.update_template_context(actual)
        for key in (*switches, 'batch_management_enabled'):
            assert actual[key] is (not initial[key]), key
        for name in ('max_login_failures', 'account_lock_minutes'):
            assert actual[name] is getattr(w, name)
        assert actual['static_asset_version'] is w._compute_asset_version
        assert actual['static_asset_url']('test.js').endswith('?v=test-revision')


def test_url_with_query(selection_case):
    with w.app.test_request_context('/purchase_order?warehouse=A&page=5&search=old'):
        link = w.inject_query_helpers()['url_with_query'](page=None, search='电机 & 线')
        assert urlsplit(link).path == '/purchase_order'
        assert parse_qs(urlsplit(link).query) == {'warehouse': ['A'], 'search': ['电机 & 线']}


def test_build_purchase_order_execution(selection_case):
    _, _, ids = selection_case
    order = w.db.session.get(w.PurchaseOrder, ids['orders'][0])
    item = order.items[0]
    item.received_quantity = 4
    w.db.session.flush()
    row = w.build_purchase_order_execution(order)[item.id]
    assert row['status'] == 'pushed' and row['completed_quantity'] == 0
    assert row['remaining_to_push'] == 6 and row['pending_receive_quantity'] == 4
    order.status = 'closed'
    assert w.build_purchase_order_execution(order)[item.id]['remaining_to_push'] == 0
