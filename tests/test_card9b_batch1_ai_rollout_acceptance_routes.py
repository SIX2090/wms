# -*- coding: utf-8 -*-
"""卡片 9B（第 1 批）：AI 灰度发布与上线验收 12 条管理路由迁出的离线测试。

纯 Flask + SQLite :memory:，零导入 app/app.py，覆盖：
1. AST 静态契约：
   - app/routes/ai_rollout_acceptance.py 零 import app / from app 反向依赖；
   - 保留 AI-R17-F01 与 AI-R17-F02 的 AI_TASK 标记；
   - app/app.py 不再直接定义这 12 条 @app.route 路由，并正确挂接 register_ai_rollout_acceptance_routes。
2. 端到端离线路由回归（test_register_ai_rollout_acceptance_routes，同时满足 A9）：
   - 12 条扁平端点全部注册且 URL/HTTP 方法精确匹配；
   - 非 admin 角色越权拦截（403）；
   - 灰度发布闭环：status / allowlist / shutdown / restore / audit / fallback_tasks / fallback_task_handle；
   - 上线验收闭环：daily_snapshot / daily_snapshots / evidence_package / detail / go_no_go（含零违约放行与非零禁 go）。
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask
from flask_login import LoginManager
import pytest

ROOT = Path(__file__).resolve().parents[1]
ROUTE_FILE = ROOT / 'app' / 'routes' / 'ai_rollout_acceptance.py'
APP_FILE = ROOT / 'app' / 'app.py'

EXPECTED_ENDPOINTS = {
    'api_ai_rollout_status': ('/api/ai/rollout/status', {'GET'}),
    'api_ai_rollout_allowlist': ('/api/ai/rollout/allowlist', {'POST'}),
    'api_ai_rollout_shutdown': ('/api/ai/rollout/shutdown', {'POST'}),
    'api_ai_rollout_restore': ('/api/ai/rollout/restore', {'POST'}),
    'api_ai_rollout_audit': ('/api/ai/rollout/audit', {'GET'}),
    'api_ai_rollout_fallback_tasks': ('/api/ai/rollout/fallback_tasks', {'GET'}),
    'api_ai_rollout_fallback_task_handle': ('/api/ai/rollout/fallback_tasks/<task_id>', {'POST'}),
    'api_ai_acceptance_daily_snapshot': ('/api/ai/acceptance/daily_snapshot', {'POST'}),
    'api_ai_acceptance_daily_snapshots': ('/api/ai/acceptance/daily_snapshots', {'GET'}),
    'api_ai_acceptance_evidence_package': ('/api/ai/acceptance/evidence_package', {'POST'}),
    'api_ai_acceptance_evidence_package_detail': ('/api/ai/acceptance/evidence_package/<int:package_id>', {'GET'}),
    'api_ai_acceptance_go_no_go': ('/api/ai/acceptance/go_no_go', {'POST'}),
}


def test_ai_rollout_acceptance_module_has_zero_app_imports():
    """新路由模块必须零反向导入 app，且保留双 AI_TASK 归属标记。"""
    source = ROUTE_FILE.read_text(encoding='utf-8-sig')
    tree = ast.parse(source, filename=str(ROUTE_FILE))
    violations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'app' or alias.name.startswith('app.'):
                    violations.append(f'L{node.lineno}: import {alias.name}')
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ''
            if mod == 'app' or mod.startswith('app.'):
                violations.append(f'L{node.lineno}: from {mod} import ...')
    assert violations == [], f'发现反向导入 app: {violations}'
    assert '# AI_TASK: AI-R17-F01' in source
    assert '# AI_TASK: AI-R17-F02' in source


def test_app_py_no_longer_defines_migrated_rollout_acceptance_routes():
    """app/app.py 不得再直接定义已迁出的 12 条路由，且必须注册新模块。"""
    source = APP_FILE.read_text(encoding='utf-8-sig')
    tree = ast.parse(source, filename=str(APP_FILE))
    top_defs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    leftover = sorted(set(EXPECTED_ENDPOINTS) & top_defs)
    assert leftover == [], f'app/app.py 仍残留已迁出路由定义: {leftover}'
    assert '_assemble_oversight(' in source
    setup = (APP_FILE.parent / 'assembly/oversight_api.py').read_text(encoding='utf-8')
    assert 'from assembly.governance import mount_acceptance' in setup
    assert 'mount_acceptance(\n        app,' in setup
    assembly = (APP_FILE.parent / 'assembly' / 'governance.py').read_text(encoding='utf-8')
    function = next(n for n in ast.parse(assembly).body if isinstance(n, ast.FunctionDef) and n.name == 'mount_acceptance')
    assert 'register_ai_rollout_acceptance_routes(' in ast.get_source_segment(assembly, function)


def _build_isolated_app(*, counts_override=None):
    from ai.ops.acceptance_evidence import RollbackEvidence
    from db import db
    import models  # noqa: F401
    from models import User
    from routes.ai_rollout_acceptance import register_ai_rollout_acceptance_routes

    flask_app = Flask('card9b-b1-rollout-acceptance')
    flask_app.config.update(
        TESTING=True,
        SECRET_KEY='card9b-b1-synthetic-secret',
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
    )
    db.init_app(flask_app)
    login_manager = LoginManager(flask_app)
    login_manager.user_loader(lambda uid: db.session.get(User, int(uid)))

    counts_map = counts_override or {}

    def _counts(target_date):
        return dict(counts_map.get(target_date, {
            'unauthorized_success': 0,
            'duplicate_drafts': 0,
            'auto_submit': 0,
            'low_confidence_unconfirmed': 0,
        }))

    def _quality(_target_date):
        return {
            'classification_accuracy': {'numerator': 10, 'denominator': 10, 'rate': 1.0},
            'header_accuracy': {'numerator': 10, 'denominator': 10, 'rate': 1.0},
            'line_recall': {'numerator': 10, 'denominator': 10, 'rate': 1.0},
            'material_match_rate': {'numerator': 9, 'denominator': 10, 'rate': 0.9},
            'human_correction_rate': {'numerator': 1, 'denominator': 10, 'rate': 0.1},
            'draft_adoption_rate': {'numerator': 9, 'denominator': 10, 'rate': 0.9},
            'duplicate_interception_rate': {'numerator': 1, 'denominator': 1, 'rate': 1.0},
        }

    def _rollout_info(_target_date=None):
        return {'user_count': 2, 'role_count': 3, 'roles': ('admin', 'warehouse', 'purchase')}

    def _rollback_events(_start, _end):
        now = datetime(2026, 12, 10, 10, 0, 0)
        return [
            RollbackEvidence(
                event_id='evt-1',
                action='shutdown',
                operator_id=1,
                operator_role='admin',
                started_at=now.isoformat(),
                completed_at=(now + timedelta(seconds=5)).isoformat(),
                duration_seconds=5.0,
            ),
            RollbackEvidence(
                event_id='evt-2',
                action='restore',
                operator_id=1,
                operator_role='admin',
                started_at=(now + timedelta(seconds=12)).isoformat(),
                completed_at=(now + timedelta(seconds=20)).isoformat(),
                duration_seconds=8.0,
            ),
        ]

    register_ai_rollout_acceptance_routes(
        flask_app,
        query_daily_counts=_counts,
        query_daily_quality=_quality,
        query_rollout_info=_rollout_info,
        query_rollback_events=_rollback_events,
    )
    return flask_app, db


def test_register_ai_rollout_acceptance_routes():
    """验证 12 条路由注册、权限边界、灰度回滚闭环与 7 天上线验收证据闭环。"""
    from models import AIManualFallbackTask, AIRolloutAudit, User

    flask_app, db = _build_isolated_app()

    # 1. 验证全部 12 条扁平端点精确注册
    rules_by_ep = {rule.endpoint: rule for rule in flask_app.url_map.iter_rules()}
    for ep, (expected_rule, expected_methods) in EXPECTED_ENDPOINTS.items():
        assert ep in rules_by_ep, f'缺少端点 {ep}'
        assert rules_by_ep[ep].rule == expected_rule
        assert expected_methods.issubset(rules_by_ep[ep].methods)

    with flask_app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.create_all()
        admin = User(id=1, username='admin_b1', password_hash='syn', role='admin')
        wh = User(id=2, username='wh_b1', password_hash='syn', role='warehouse')
        db.session.add_all([admin, wh])
        db.session.add(AIRolloutAudit(
            audit_id='aud-b1-1', user_id=2, role='warehouse', capability='ocr',
            reason='not in allowlist', stage='allowlist', source='web',
        ))
        db.session.add(AIManualFallbackTask(
            task_id='fb-b1-1', original_run_id='run-1', reason='provider timeout',
            preserved_files='["a.png"]', preserved_drafts='[]', status='pending',
        ))
        db.session.commit()

    try:
        # 2. 非 admin 角色越权访问一律返回 403
        wh_client = flask_app.test_client()
        with wh_client.session_transaction() as sess:
            sess['_user_id'] = '2'
        assert wh_client.get('/api/ai/rollout/status').status_code == 403
        assert wh_client.post('/api/ai/rollout/shutdown', json={}).status_code == 403
        assert wh_client.post('/api/ai/acceptance/daily_snapshot', json={}).status_code == 403

        # 3. admin 登录走通灰度发布全链路
        client = flask_app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'] = '1'

        r_status = client.get('/api/ai/rollout/status')
        assert r_status.status_code == 200 and r_status.get_json()['status'] == 'ok'

        # allowlist 维护与非法请求体校验
        assert client.post('/api/ai/rollout/allowlist', json=['bad']).status_code == 400
        r_allow = client.post('/api/ai/rollout/allowlist', json={'allowed_user_ids': '1,2', 'mode': 'allowlist'})
        assert r_allow.status_code == 200
        assert r_allow.get_json()['allowed_user_ids'] == [1, 2]
        assert r_allow.get_json()['mode'] == 'allowlist'

        # shutdown -> restore
        r_down = client.post('/api/ai/rollout/shutdown', json={})
        assert r_down.status_code == 200 and r_down.get_json()['action'] == 'shutdown'
        assert r_down.get_json()['new_snapshot']['global_enabled'] is False
        assert r_down.get_json()['new_snapshot']['allowed_user_ids'] == []

        r_up = client.post('/api/ai/rollout/restore', json={})
        assert r_up.status_code == 200 and r_up.get_json()['within_10_minutes'] is True
        assert r_up.get_json()['new_snapshot']['allowed_user_ids'] == [1, 2]

        # audit 与 fallback_tasks 查询及处理
        r_aud = client.get('/api/ai/rollout/audit?user_id=2')
        assert r_aud.status_code == 200 and r_aud.get_json()['count'] == 1

        r_fb_list = client.get('/api/ai/rollout/fallback_tasks?status=pending')
        assert r_fb_list.status_code == 200 and r_fb_list.get_json()['count'] == 1
        assert client.post('/api/ai/rollout/fallback_tasks/fb-b1-1', json={'status': 'invalid'}).status_code == 400
        assert client.post('/api/ai/rollout/fallback_tasks/missing', json={'status': 'handled'}).status_code == 404
        r_fb_ok = client.post('/api/ai/rollout/fallback_tasks/fb-b1-1', json={'status': 'handled'})
        assert r_fb_ok.status_code == 200 and r_fb_ok.get_json()['new_status'] == 'handled'

        # 4. 上线验收 7 天快照 -> 证据包 -> 详情 -> go 签署闭环
        assert client.post('/api/ai/acceptance/daily_snapshot', json={'date': 'bad-date'}).status_code == 400
        end_dt = datetime.now() - timedelta(days=1)
        dates = [(end_dt - timedelta(days=offset)).strftime('%Y-%m-%d') for offset in range(6, -1, -1)]
        end_date_str = dates[-1]
        for day_str in dates:
            r_snap = client.post('/api/ai/acceptance/daily_snapshot', json={'date': day_str})
            assert r_snap.status_code == 200 and r_snap.get_json()['status'] == 'ok'
        # 同日重复采集幂等覆盖
        r_snap_dup = client.post('/api/ai/acceptance/daily_snapshot', json={'date': end_date_str})
        assert r_snap_dup.status_code == 200

        r_list = client.get('/api/ai/acceptance/daily_snapshots?limit=10')
        assert r_list.status_code == 200 and r_list.get_json()['count'] == 7

        assert client.post('/api/ai/acceptance/evidence_package', json={'days': 99}).status_code == 400
        assert client.post('/api/ai/acceptance/evidence_package', json={'end_date': '2025-01-07', 'days': 7}).status_code == 404
        r_pkg = client.post('/api/ai/acceptance/evidence_package', json={'end_date': end_date_str, 'days': 7})
        assert r_pkg.status_code == 200
        pkg_body = r_pkg.get_json()
        assert pkg_body['seven_days_zero'] is True
        pkg_id = pkg_body['package_db_id']

        assert client.get('/api/ai/acceptance/evidence_package/999999').status_code == 404
        r_detail = client.get(f'/api/ai/acceptance/evidence_package/{pkg_id}')
        assert r_detail.status_code == 200 and r_detail.get_json()['package']['go_no_go_decision'] == 'pending'

        # 签字参数校验与合法 go 签字
        assert client.post('/api/ai/acceptance/go_no_go', json={'package_id': pkg_id, 'decision': 'maybe'}).status_code == 400
        assert client.post('/api/ai/acceptance/go_no_go', json={'package_id': pkg_id, 'decision': 'no_go', 'reason': '  '}).status_code == 400
        r_sign = client.post('/api/ai/acceptance/go_no_go', json={'package_id': pkg_id, 'decision': 'go', 'reason': '连续7天绝对指标全零'})
        assert r_sign.status_code == 200 and r_sign.get_json()['decision'] == 'go', r_sign.get_json()
    finally:
        with flask_app.app_context():
            db.session.remove()
            db.drop_all()


def test_acceptance_go_no_go_blocks_nonzero_absolute_violation():
    """任一绝对违约指标非 0 时，签字接口必须拒绝 go（返回 400）。"""
    from models import User

    flask_app, db = _build_isolated_app(counts_override={
        '2026-12-10': {
            'unauthorized_success': 1,
            'duplicate_drafts': 0,
            'auto_submit': 0,
            'low_confidence_unconfirmed': 0,
        }
    })
    with flask_app.app_context():
        db.create_all()
        db.session.add(User(id=1, username='admin_nz', password_hash='syn', role='admin'))
        db.session.commit()

    try:
        client = flask_app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'] = '1'
        for day in range(4, 11):
            assert client.post('/api/ai/acceptance/daily_snapshot', json={'date': f'2026-12-{day:02d}'}).status_code == 200
        pkg_id = client.post('/api/ai/acceptance/evidence_package', json={'end_date': '2026-12-10', 'days': 7}).get_json()['package_db_id']

        r_go = client.post('/api/ai/acceptance/go_no_go', json={'package_id': pkg_id, 'decision': 'go', 'reason': '尝试放行'})
        assert r_go.status_code == 400 and '不得 go' in r_go.get_json()['msg']

        r_nogo = client.post('/api/ai/acceptance/go_no_go', json={'package_id': pkg_id, 'decision': 'no_go', 'reason': '存在1次越权'})
        assert r_nogo.status_code == 200 and r_nogo.get_json()['decision'] == 'no_go'
    finally:
        with flask_app.app_context():
            db.session.remove()
            db.drop_all()
