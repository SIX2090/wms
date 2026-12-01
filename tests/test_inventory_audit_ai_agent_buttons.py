"""AI task controls use the same effective permissions as the existing actions."""

import pytest

import app as w
from tests.test_menu_document_regressions import menu_documents, soup  # noqa: F401


PATROL = '/ai/agent_tasks/run/warehouse_patrol'
FOLLOWUP = '/ai/agent_tasks/run/purchase_followup'


def prepare_tasks(role, **settings):
    with w.app.app_context():
        for key, value in {'ai_feature_rollout_mode': 'all', **settings}.items():
            w.set_system_setting(key, value)
        owner = w.User.query.filter_by(role=role).one()
        other = w.User.query.filter_by(role='manager' if role == 'admin' else 'admin').one()
        own_task = w.AIAgentTask(user_id=owner.id, agent_type='warehouse_patrol',
                                objective='本账号的巡检任务', status='completed')
        other_task = w.AIAgentTask(user_id=other.id, agent_type='warehouse_patrol',
                                  objective='另一账号的巡检任务', status='completed')
        w.db.session.add_all([own_task, other_task])
        w.db.session.commit()
        return own_task.id, other_task.id


@pytest.mark.parametrize(('role', 'permitted'), [
    ('admin', {PATROL, FOLLOWUP}),
    ('warehouse', {PATROL}),
    ('purchase', {FOLLOWUP}),
    ('sales', set()),
    ('finance', set()),
    ('viewer', set()),
    ('production', set()),
    ('manager', set()),
    ('user', set()),
])
def test_ai_task_buttons_match_role_and_keep_task_scope(menu_documents, role, permitted):
    clients, _ = menu_documents
    own_id, other_id = prepare_tasks(role)
    client = clients(role)
    response = client.get('/ai/agent_tasks')
    for route in {PATROL, FOLLOWUP} - permitted:
        rejected = client.post(route, headers={'Accept': 'application/json'})
        assert rejected.status_code == 403
    if role == 'finance':
        assert response.status_code == 302
        assert client.get(f'/ai/agent_tasks/{own_id}').status_code == 302
        return
    assert response.status_code == 200
    visible = {form['action'] for form in soup(response).select('form[action^="/ai/agent_tasks/run/"]')}
    assert visible == permitted
    own = client.get(f'/ai/agent_tasks/{own_id}')
    assert own.status_code == 200
    assert '本账号的巡检任务' in own.get_data(as_text=True)
    other = client.get(f'/ai/agent_tasks/{other_id}')
    assert other.status_code == (200 if role == 'admin' else 404)
    rows = soup(response).select('tbody tr')
    assert len(rows) == (2 if role == 'admin' else 1)


@pytest.mark.parametrize(('role', 'key', 'value'), [
    ('warehouse', 'ai_feature_rollout_mode', 'off'),
    ('admin', 'ai_feature_agents_enabled', '0'),
    ('admin', 'ai_feature_global_enabled', '0'),
])
def test_ai_task_buttons_hide_when_feature_disabled_and_keep_read_access(menu_documents, role, key, value):
    clients, _ = menu_documents
    own_id, _ = prepare_tasks(role, **{key: value})
    client = clients(role)
    response = client.get('/ai/agent_tasks')
    assert response.status_code == 200
    assert not soup(response).select('form[action^="/ai/agent_tasks/run/"]')
    assert '本账号的巡检任务' in response.get_data(as_text=True)
    assert client.get(f'/ai/agent_tasks/{own_id}').status_code == 200
