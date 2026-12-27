# -*- coding: utf-8 -*-
"""卡片 9B（第 2 批）：AI Agent 安全护栏与数据保留 12 条管理路由迁出的离线测试。

纯 Flask + SQLite :memory:，零导入 app/app.py，覆盖：
1. AST 静态契约：
   - app/routes/ai_ops_controls.py 零 import app / from app 反向依赖；
   - app/app.py 不再直接定义这 12 条 @app.route 路由，挂接 register_ai_ops_control_routes 且保留 _ai_data_retention_config 别名。
2. 端到端离线路由回归（test_register_ai_ops_control_routes，同时满足 A9）：
   - 12 条扁平端点全部注册且 URL/HTTP 方法精确匹配；
   - 角色权限边界（warehouse 可用预算/锁/人工确认，访问 admin 专属路由返回 403）；
   - AI-R13 六条护栏接口与 AI-R14 六条数据保留清理接口端到端闭环及异常输入 400 防护。
"""
from __future__ import annotations

import ast
from pathlib import Path

from flask import Flask
from flask_login import LoginManager

ROOT = Path(__file__).resolve().parents[1]
ROUTE_FILE = ROOT / 'app' / 'routes' / 'ai_ops_controls.py'
APP_FILE = ROOT / 'app' / 'app.py'

EXPECTED_ENDPOINTS = {
    'api_ai_agent_budget_check': ('/api/ai/agent_budget_check', {'POST'}),
    'api_ai_agent_concurrency_lock': ('/api/ai/agent_concurrency_lock', {'POST'}),
    'api_ai_agent_circuit_breaker': ('/api/ai/agent_circuit_breaker', {'POST'}),
    'api_ai_agent_human_confirmation': ('/api/ai/agent_human_confirmation', {'POST'}),
    'api_ai_agent_retry_record': ('/api/ai/agent_retry_record', {'POST'}),
    'api_ai_agent_validate_safety': ('/api/ai/agent_validate_safety', {'POST'}),
    'api_ai_data_cleanup_preview': ('/api/ai/data_cleanup_preview', {'POST'}),
    'api_ai_data_cleanup_execute': ('/api/ai/data_cleanup_execute', {'POST'}),
    'api_ai_data_cleanup_logs': ('/api/ai/data_cleanup_logs', {'GET'}),
    'api_ai_data_retention_config_get': ('/api/ai/data_retention_config', {'GET'}),
    'api_ai_data_retention_config_post': ('/api/ai/data_retention_config', {'POST'}),
    'api_ai_data_retention_validate': ('/api/ai/data_retention_validate', {'POST'}),
}


def test_ai_ops_controls_module_has_zero_app_imports():
    """新路由模块必须零反向导入 app。"""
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


def test_app_py_no_longer_defines_migrated_ops_control_routes():
    """app/app.py 不得再直接定义已迁出的 12 条路由，并应挂接新模块且保留辅助别名。"""
    source = APP_FILE.read_text(encoding='utf-8-sig')
    tree = ast.parse(source, filename=str(APP_FILE))
    top_defs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    leftover = sorted((set(EXPECTED_ENDPOINTS) | {'_ai_data_retention_config'}) & top_defs)
    assert leftover == [], f'app/app.py 仍残留已迁出定义: {leftover}'
    assert '_assemble_oversight(' in source
    setup = (APP_FILE.parent / 'assembly/oversight_api.py').read_text(encoding='utf-8')
    assert 'from assembly.governance import mount_controls' in setup
    assert 'mount_controls(\n        app,' in setup
    assembly = (APP_FILE.parent / 'assembly' / 'governance.py').read_text(encoding='utf-8')
    function = next(n for n in ast.parse(assembly).body if isinstance(n, ast.FunctionDef) and n.name == 'mount_controls')
    assert 'register_ai_ops_control_routes(' in ast.get_source_segment(assembly, function)
    assert '_ai_data_retention_config' in source


def test_register_ai_ops_control_routes():
    """验证 12 条安全护栏与数据保留路由注册、权限边界与完整功能闭环。"""
    from db import db
    import models  # noqa: F401
    from models import User
    from routes.ai_ops_controls import _ai_data_retention_config, register_ai_ops_control_routes

    flask_app = Flask('card9b-b2-ops-controls')
    flask_app.config.update(
        TESTING=True,
        SECRET_KEY='card9b-b2-synthetic-secret',
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
    )
    db.init_app(flask_app)
    login_manager = LoginManager(flask_app)
    login_manager.user_loader(lambda uid: db.session.get(User, int(uid)))

    register_ai_ops_control_routes(flask_app)

    # 1. 验证全部 12 条扁平端点与 URL/HTTP 方法精确注册
    rules_by_ep = {rule.endpoint: rule for rule in flask_app.url_map.iter_rules()}
    for ep, (expected_rule, expected_methods) in EXPECTED_ENDPOINTS.items():
        assert ep in rules_by_ep, f'缺少端点 {ep}'
        assert rules_by_ep[ep].rule == expected_rule
        assert expected_methods.issubset(rules_by_ep[ep].methods)

    with flask_app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.create_all()
        db.session.add_all([
            User(id=1, username='admin_b2', password_hash='syn', role='admin'),
            User(id=2, username='wh_b2', password_hash='syn', role='warehouse'),
        ])
        db.session.commit()

    try:
        # 2. 角色权限边界：warehouse 访问仅 admin 接口必须返回 403
        wh_client = flask_app.test_client()
        with wh_client.session_transaction() as sess:
            sess['_user_id'] = '2'
        assert wh_client.post('/api/ai/agent_budget_check', json={'max_steps': 5, 'current_steps': 1}).status_code == 200
        assert wh_client.post('/api/ai/agent_circuit_breaker', json={'provider_name': 'p1'}).status_code == 403
        assert wh_client.post('/api/ai/agent_retry_record', json={'action': 'list', 'original_run_id': 'r1'}).status_code == 403
        assert wh_client.get('/api/ai/data_retention_config').status_code == 403
        assert wh_client.post('/api/ai/data_cleanup_preview', json={}).status_code == 403

        # 3. admin 登录走通 AI-R13 六条安全护栏接口
        client = flask_app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'] = '1'

        r_budget = client.post('/api/ai/agent_budget_check', json={
            'max_steps': 5, 'current_steps': 2, 'max_tool_calls': 10, 'current_tool_calls': 3,
        })
        assert r_budget.status_code == 200 and r_budget.get_json()['budget_check']['passed'] is True

        # 并发锁 acquire -> 冲突 -> release
        assert client.post('/api/ai/agent_concurrency_lock', json={'action': 'acquire'}).status_code == 400
        r_lock1 = client.post('/api/ai/agent_concurrency_lock', json={
            'action': 'acquire', 'concurrency_key': 'job:1', 'run_id': 'run-a',
        })
        assert r_lock1.status_code == 200 and r_lock1.get_json()['acquired'] is True
        r_lock2 = client.post('/api/ai/agent_concurrency_lock', json={
            'action': 'acquire', 'concurrency_key': 'job:1', 'run_id': 'run-b',
        })
        assert r_lock2.status_code == 200 and r_lock2.get_json()['acquired'] is False
        r_rel = client.post('/api/ai/agent_concurrency_lock', json={
            'action': 'release', 'concurrency_key': 'job:1', 'run_id': 'run-a',
        })
        assert r_rel.status_code == 200 and r_rel.get_json()['released'] is True

        # 熔断器 record -> check
        r_cb_rec = client.post('/api/ai/agent_circuit_breaker', json={
            'action': 'record', 'provider_name': 'mock-llm', 'success': False,
            'failure_reason': 'timeout', 'threshold': 2, 'cooldown_seconds': 60,
        })
        assert r_cb_rec.status_code == 200 and r_cb_rec.get_json()['status'] == 'success'
        r_cb_chk = client.post('/api/ai/agent_circuit_breaker', json={
            'action': 'check', 'provider_name': 'mock-llm',
        })
        assert r_cb_chk.status_code == 200 and r_cb_chk.get_json()['check'] is not None

        # 人工确认 request（非禁止动作 400 / 禁止动作 200）-> query -> decide
        assert client.post('/api/ai/agent_human_confirmation', json={
            'action': 'request', 'run_id': 'run-c1', 'confirm_action': 'read_inventory',
        }).status_code == 400
        r_hc_req = client.post('/api/ai/agent_human_confirmation', json={
            'action': 'request', 'run_id': 'run-c1', 'confirm_action': 'submit',
            'target_type': 'in_order', 'target_id': 10, 'reason': '需人工确认提交',
        })
        assert r_hc_req.status_code == 200 and r_hc_req.get_json()['status'] == 'success'
        r_hc_q = client.post('/api/ai/agent_human_confirmation', json={'action': 'query', 'run_id': 'run-c1'})
        assert r_hc_q.status_code == 200 and r_hc_q.get_json()['request']['action'] == 'submit'
        r_hc_dec = client.post('/api/ai/agent_human_confirmation', json={
            'action': 'decide', 'run_id': 'run-c1', 'decision': 'confirmed',
        })
        assert r_hc_dec.status_code == 200 and r_hc_dec.get_json()['confirmed'] is True

        # 重试记录 create -> list
        r_retry_c = client.post('/api/ai/agent_retry_record', json={
            'action': 'create', 'original_run_id': 'orig-1', 'retry_run_id': 'retry-1',
            'retry_reason': 'network blip', 'original_evidence': {'step1': 'ok'}, 'retry_count': 1,
        })
        assert r_retry_c.status_code == 200 and r_retry_c.get_json()['evidence_preserved'] is True
        r_retry_l = client.post('/api/ai/agent_retry_record', json={'action': 'list', 'original_run_id': 'orig-1'})
        assert r_retry_l.status_code == 200 and r_retry_l.get_json()['count'] == 1

        # 综合安全校验
        r_safe = client.post('/api/ai/agent_validate_safety', json={
            'max_steps': 5, 'current_steps': 1, 'actions': ['read_stock'], 'user_role': 'admin',
        })
        assert r_safe.status_code == 200 and r_safe.get_json()['no_auto_submit'] is True

        # 4. 走通 AI-R14 六条数据清理与保留接口
        r_cfg_get = client.get('/api/ai/data_retention_config')
        assert r_cfg_get.status_code == 200 and r_cfg_get.get_json()['status'] == 'success'

        assert client.post('/api/ai/data_retention_config', json=['bad']).status_code == 400
        assert client.post('/api/ai/data_retention_config', json={'conversations_days': 0}).status_code == 400
        r_cfg_post = client.post('/api/ai/data_retention_config', json={
            'conversations_days': 45, 'images_days': 20, 'tasks_days': 60,
            'feedback_days': 120, 'audit_days': 0,
        })
        assert r_cfg_post.status_code == 200 and r_cfg_post.get_json()['config']['conversations_days'] == 45
        with flask_app.app_context():
            saved_cfg = _ai_data_retention_config(dry_run=True)
            conv_policy = next(p for p in saved_cfg.policies if p.category == 'conversations')
            assert conv_policy.retention_days == 45

        assert client.post('/api/ai/data_cleanup_preview', json=['bad']).status_code == 400
        r_prev = client.post('/api/ai/data_cleanup_preview', json={'categories': ['conversations']})
        assert r_prev.status_code == 200 and r_prev.get_json()['no_business_data_deleted'] is True

        r_exec = client.post('/api/ai/data_cleanup_execute', json={'categories': ['conversations']})
        assert r_exec.status_code == 200 and r_exec.get_json()['status'] == 'success'

        r_logs = client.get('/api/ai/data_cleanup_logs?limit=10')
        assert r_logs.status_code == 200 and r_logs.get_json()['count'] == 1

        r_val = client.post('/api/ai/data_retention_validate', json={'log_text': 'cleanup done ok'})
        assert r_val.status_code == 200 and r_val.get_json()['log_sanitized'] is True
    finally:
        with flask_app.app_context():
            db.session.remove()
            db.drop_all()
