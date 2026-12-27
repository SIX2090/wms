"""AI-C15 / AI-R17-F01. Live settings, protected backup paths and permission responses."""
import os

import pytest
from flask_login import login_user

import app as w
from tests.test_ai_text_query_regressions import query_case


def test_registered_backups_and_admin_answers(query_case, tmp_path, monkeypatch):
    import backup_catalog

    for name in ('active.db', 'early.db', 'latest.db', 'ignore.txt'):
        (tmp_path / name).write_bytes(b'synthetic')
    os.utime(tmp_path / 'early.db', (100, 100))
    monkeypatch.setattr(w, 'BACKUP_DIR', str(tmp_path))
    monkeypatch.setattr(w, '_resolve_sqlite_db_path', lambda: tmp_path / 'active.db')
    monkeypatch.setattr(backup_catalog, 'UPDATE_BACKUP_DIR', tmp_path)
    monkeypatch.setattr(backup_catalog.backup_scheduler, 'get_backup_dir', lambda: tmp_path)
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    with w.app.test_request_context('/'):
        user = query_case[1]
        login_user(user)
        assert [p.name for p in w._ai_registered_backup_files()] == ['latest.db', 'early.db']
        for message, marker in [('系统体检', 'latest.db'), ('系统修复清单', '修复清单')]:
            data = w._ai_dispatch_registered_tool('admin_insights', message, {}).get_json()
            assert marker in data['reply'] and 'active.db' not in str(data)
        checks = w._ai_prelaunch_checks()['checks']
        assert next(c for c in checks if c['code'] == 'BACKUP-READY')['status'] == 'pass'
        user.role = 'warehouse'
        denied = w._ai_admin_insights_response('系统体检').get_json()
        assert '没有权限' in denied['reply'] and 'latest.db' not in str(denied)
    assert before == {f.name: f.read_bytes() for f in tmp_path.iterdir()}


def test_ops_metrics_and_snapshot_do_not_commit(query_case):
    with w.app.test_request_context('/'):
        user = query_case[1]
        login_user(user)
        w.set_system_setting('ai_feature_rollout_mode', 'allowlist')
        w.set_system_setting('ai_feature_allowed_user_ids', '5,8')
        w.set_system_setting('ai_force_fallback', '1')
        w.db.session.commit()
        for i, status in enumerate(('completed', 'failed', 'running')):
            w.db.session.add(w.AIRun(user_id=user.id, request_id=f'B-{i}', request_hash='b' * 64,
                                      endpoint='synthetic', status=status, duration_ms=i * 50))
        w.db.session.flush()
        metrics = w._ai_ops_metrics()
        assert (metrics['total'], metrics['completed'], metrics['failed'], metrics['running']) == (3, 1, 1, 1)
        assert (metrics['success_rate'], metrics['avg_ms'], metrics['p95_ms']) == (33.3, 50, 100)
        snapshot = w._ai_r17f01_take_snapshot()
        assert snapshot.mode == 'allowlist' and snapshot.allowed_user_ids == [5, 8]
        assert snapshot.force_fallback
        w.db.session.rollback()
        assert w.AIRun.query.count() == 0


@pytest.mark.parametrize('headers', [
    {'Accept': 'application/json'}, {'X-Requested-With': 'XMLHttpRequest'},
    {'Content-Type': 'application/json'}, {'Accept': 'text/html'},
])
def test_page_denial_by_channel(query_case, headers):
    with w.app.test_request_context('/', headers=headers):
        response = w.app.make_response(w._ai_page_capability_denied_response('测试工作台'))
        if headers.get('Accept') == 'text/html':
            assert response.status_code == 302 and response.location == '/'
            from flask import get_flashed_messages
            assert ('danger', '当前账号没有访问测试工作台的权限。') in get_flashed_messages(with_categories=True)
        else:
            assert response.status_code == 403
            assert '测试工作台' in response.get_json()['msg']
