"""既有 AI-R15、AI-R15-F01、AI-R17 管理 API 的注册、载荷和权限契约。"""
from flask import url_for
import pytest
import app as w
from tests.test_acceptance_evidence_consumers import acceptance_client


APIS = {
    'business_quality_snapshot': ('GET POST', {'snapshot', 'validations'}),
    'business_quality_compare': ('POST', {'comparison', 'validations'}),
    'business_quality_metrics': ('GET', {'metrics', 'count'}),
    'business_quality_drilldown': ('POST', {'samples', 'count', 'dimension', 'value', 'threshold', 'only_corrected'}),
    'launch_acceptance': ('GET', {'report', 'reason', 'window_hours', 'all_passed'}),
    'launch_acceptance/metrics': ('GET', {'metrics', 'count'}),
}


@pytest.mark.parametrize('path', APIS)
def test_register_ai_quality_routes(acceptance_client, path, monkeypatch):
    client, uid = acceptance_client
    methods, fields = APIS[path]
    endpoint = 'api_ai_' + path.replace('/', '_')
    route = '/api/ai/' + path
    rules = list(w.app.url_map.iter_rules(endpoint))
    assert len(rules) == 1
    assert rules[0].methods - {'HEAD', 'OPTIONS'} == set(methods.split())
    with w.app.test_request_context():
        assert url_for(endpoint) == route
        assert url_for('ai_business_quality_page') == '/ai/business_quality'
    payload = {'dimension': 'role', 'value': 'admin', 'threshold': '0.6', 'limit': '200'}
    before = w.InOrder.query.count(), w.OutOrder.query.count(), w.OperationAudit.query.count()
    for method in methods.split():
        res = client.open(route, method=method, json=payload if method == 'POST' else None)
        assert res.status_code == 200, res.json
        assert set(res.json) == fields | {'status'}
        assert res.json['status'] == 'ok'
        if path == 'launch_acceptance':
            assert res.json['window_hours'] == 168
        if path.endswith('metrics'):
            assert res.json['count'] == (7 if 'quality' in path else 4)
        if 'POST' == method:
            with monkeypatch.context() as guard:
                guard.setitem(w.app.config, 'WTF_CSRF_ENABLED', True)
                assert client.post(route, json=payload).status_code == 400
    assert (w.InOrder.query.count(), w.OutOrder.query.count(), w.OperationAudit.query.count()) == before
    w.db.session.get(w.User, uid).role = 'warehouse'
    w.db.session.commit()
    for method in methods.split():
        response = client.open(route, method=method, json=payload)
        assert response.status_code == 403 and response.json['status'] == 'error'


@pytest.mark.parametrize('path,bad', [
    ('snapshot', ['bad']),
    ('snapshot', {'time_start': []}),
    ('compare', {'current_filter': [1]}),
    ('compare', {'baseline_filter': {'role': True}}),
    ('compare', {'regression_threshold': 'NaN'}),
    ('drilldown', {'limit': -1}),
    ('drilldown', {'threshold': 'inf'}),
    ('drilldown', {'only_corrected': 'false'}),
])
def test_bad_quality_input(acceptance_client, path, bad):
    client, _ = acceptance_client
    if path == 'drilldown':
        bad.update(dimension='role', value='warehouse')
    response = client.post('/api/ai/business_quality_' + path, json=bad)
    assert response.status_code == 400 and response.json['status'] == 'error'


def test_quality_legacy_defaults(acceptance_client):
    client, _ = acceptance_client
    for name in ['snapshot', 'compare']:
        url = '/api/ai/business_quality_' + name
        assert client.post(url).status_code == 200
        assert client.post(url, json={}).status_code == 200
    missing = client.post('/api/ai/business_quality_drilldown', json={})
    assert missing.status_code == 400 and missing.json['msg'] == '缺少 dimension 或 value'
    assert client.post('/api/ai/business_quality_compare', json={
        'current_version': 'now', 'baseline_version': 'then', 'regression_threshold': '0.05',
        'current_filter': {'schema_version': '2'}, 'baseline_filter': {'schema_version': '1'},
    }).status_code == 200
