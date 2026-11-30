"""计量单位新增的三位自动编号。"""
import app as w
from tests.test_browser_audit_20261029_repairs import audit_case


def test_unit_number_starts_at_001_and_ignores_legacy_letters(audit_case):
    client, _ = audit_case
    assert client.post('/unit/add', data={'code': 'PCS', 'name': '旧单位'}).status_code == 200

    first = client.post('/unit/add', data={'name': '自动单位一'})
    second = client.post('/unit/add', data={'code': '  ', 'name': '自动单位二'})
    assert first.status_code == second.status_code == 200
    assert first.get_json()['code'] == '001'
    assert second.get_json()['code'] == '002'
    assert client.get(f"/unit/{second.get_json()['id']}").get_json()['unit']['code'] == '002'


def test_unit_number_continues_after_existing_numeric_code(audit_case):
    client, _ = audit_case
    assert client.post('/unit/add', data={'code': '019', 'name': '已编号'}).status_code == 200
    failure = client.post('/unit/add', data={'name': '已编号'})
    assert failure.status_code == 400
    assert '单位名称已存在' in failure.get_json()['msg']
    response = client.post('/unit/add', data={'name': '后续单位'})
    assert response.status_code == 200
    assert response.get_json()['code'] == '020'


def test_unit_number_range_exhaustion_does_not_insert(audit_case):
    client, _ = audit_case
    assert client.post('/unit/add', data={'code': '999', 'name': '最后编号'}).status_code == 200
    response = client.post('/unit/add', data={'name': '超出自动编号'})
    assert response.status_code == 400
    assert '999' in response.get_json()['msg']
    with w.app.app_context():
        assert not w.Unit.query.filter_by(name='超出自动编号').first()
