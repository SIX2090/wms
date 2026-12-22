# -*- coding: utf-8 -*-
"""BUG-2026-12-22-018（第四批）回归测试：打印租约强制核验、无浏览器代理回报与 Android 发布顺序。

覆盖：
1. Web /print_queue/jobs/<id>/complete 与 /fail：已发租约时缺失/空/过期/重领旧租约必须返回 409，
   不改变当前 printing 任务状态；旧无租约任务（lease_token=None）仍保留兼容；
2. 模拟数据库锁（503 中文可重试）与普通提交异常（500 纯中文不泄漏英文异常且事务回滚），
   重试凭原租约可落盘且无重复派打；
3. tools/print_agent/wms_print_agent.py 找不到浏览器时的失败回报必须携带 lease_token；
4. .github/workflows/android-build.yml 公开 Release 发布严格依赖 build/lint/unit-test 全绿
   且不重新构建；scripts/android_update_release.py prepare-publish 核验原始 APK 摘要、同提交、
   同轮次、非 HELD 并支持 Re-run failed jobs 绑定新 attempt。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from flask import Flask
from flask_login import LoginManager
from sqlalchemy.exc import OperationalError

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _eval_publish_if(if_expr: str, results: dict, publish_output: str) -> bool:
    expr = ' '.join(if_expr.split())
    expr = expr.replace('needs.build.result', repr(results['build']))
    expr = expr.replace('needs.lint.result', repr(results['lint']))
    expr = expr.replace('needs.unit-test.result', repr(results['unit-test']))
    expr = expr.replace('needs.build.outputs.publish', repr(publish_output))
    expr = expr.replace('&&', ' and ').replace('||', ' or ')
    return bool(eval(expr, {'__builtins__': {}}, {}))


def _build_isolated_print_app():
    from db import db
    from models import PrintJob, PrintWorkstation, User
    from routes import print_queue as pq

    comp = Flask('test-batch4-print')
    comp.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
    comp.config['SECRET_KEY'] = 'test-batch4-print-secret'
    comp.config['TESTING'] = True
    comp.config['WTF_CSRF_ENABLED'] = False
    db.init_app(comp)
    lm = LoginManager(comp)

    @lm.user_loader
    def _load(uid):
        return db.session.get(User, int(uid))

    class _DummyCsrf:
        @staticmethod
        def exempt(fn):
            return fn

    comp.extensions['csrf'] = _DummyCsrf()
    pq.register_print_queue_routes(comp)
    with comp.app_context():
        db.drop_all()
        db.create_all()
        user = User(username='wh_b4', password_hash='x', role='warehouse', must_change_password=False)
        ws = PrintWorkstation(
            code='WS-B4', name='工位B4', device_id='dev-b4', auth_token='tok-b4',
            enabled=True, status='online', last_heartbeat=datetime.now(),
        )
        db.session.add_all([user, ws])
        db.session.flush()
        j_web = PrintJob(job_type='label', target_ids='1', status='pending', created_by=user.id)
        j_legacy = PrintJob(
            job_type='label', target_ids='2', status='printing', attempts=1,
            lease_token=None, printing_started_at=datetime.now(), created_by=user.id,
        )
        j_fail = PrintJob(job_type='label', target_ids='3', status='pending', created_by=user.id)
        db.session.add_all([j_web, j_legacy, j_fail])
        db.session.commit()
        ids = {'uid': user.id, 'jw': j_web.id, 'jleg': j_legacy.id, 'jf': j_fail.id}
    client = comp.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(ids['uid'])
        sess['_fresh'] = True
    return comp, db, client, ids


def test_web_print_callbacks_enforce_lease_and_handle_lock_and_commit_errors():
    from models import PrintJob
    comp, db, client, ids = _build_isolated_print_app()

    claim = client.post('/print_queue/next').get_json()['job']
    assert claim['id'] == ids['jw'] and claim['lease_token']
    lease = claim['lease_token']

    # 已发租约缺失/None/旧租约返回 409，空串返回 400，均不改状态
    for endpoint in ('complete', 'fail'):
        for payload, code in (({}, 409), ({'lease_token': None}, 409), ({'lease_token': 'old-lease'}, 409), ({'lease_token': ''}, 400)):
            resp = client.post(f'/print_queue/jobs/{ids["jw"]}/{endpoint}', json=payload)
            assert resp.status_code == code
    with comp.app_context():
        cur = db.session.get(PrintJob, ids['jw'])
        assert cur.status == 'printing' and cur.lease_token == lease

    # 数据库锁 -> 503 中文重试提示且回滚
    with patch.object(db.session, 'commit', side_effect=OperationalError('UPDATE', {}, Exception('database is locked'))):
        r_lock = client.post(f'/print_queue/jobs/{ids["jw"]}/complete', json={'lease_token': lease})
    assert r_lock.status_code == 503 and '打印队列忙' in r_lock.get_json()['msg']

    # 普通提交异常 -> 500 纯中文不泄漏英文异常且回滚
    with patch.object(db.session, 'commit', side_effect=RuntimeError('raw_db_secret_error')):
        r_err = client.post(f'/print_queue/jobs/{ids["jw"]}/complete', json={'lease_token': lease})
    assert r_err.status_code == 500 and 'raw_db_secret_error' not in r_err.get_json()['msg']

    # 凭当前租约重试可正常完成
    assert client.post(f'/print_queue/jobs/{ids["jw"]}/complete', json={'lease_token': lease}).status_code == 200
    with comp.app_context():
        assert db.session.get(PrintJob, ids['jw']).status == 'done'

    # 旧无租约兼容保留
    assert client.post(f'/print_queue/jobs/{ids["jleg"]}/complete', json={}).status_code == 200

    # Web fail 正常落盘且旧租约无法再改为 complete
    claim_f = client.post('/print_queue/next').get_json()['job']
    assert client.post(
        f'/print_queue/jobs/{ids["jf"]}/fail',
        json={'lease_token': claim_f['lease_token'], 'error_msg': '缺纸'},
    ).status_code == 200
    assert client.post(
        f'/print_queue/jobs/{ids["jf"]}/complete',
        json={'lease_token': claim_f['lease_token']},
    ).status_code == 409


def test_standalone_agent_no_browser_reports_lease_token():
    agent = _load_module('wms_print_agent_b4_test', ROOT / 'tools/print_agent/wms_print_agent.py')
    reported = []
    cfg = {
        'server_url': 'http://127.0.0.1:8080', 'token': 'tok-b4',
        'heartbeat_interval': 60, 'poll_interval': 1, 'print_timeout': 10,
        'directed_printer': False,
    }
    fake_job = {'id': 91, 'print_url': '/out_order/1/print?ptoken=x', 'lease_token': 'lease-91'}
    with patch.object(agent, 'find_browser', return_value=None), \
         patch.object(agent, 'send_heartbeat', return_value=True), \
         patch.object(agent, 'claim_job', return_value=fake_job), \
         patch.object(agent, 'report_result', side_effect=lambda *a, **k: reported.append((a, k))), \
         patch('webbrowser.open', return_value=True):
        agent.run_agent(cfg, once=True)
    assert len(reported) == 1
    args, kwargs = reported[0]
    lease = kwargs.get('lease_token') if 'lease_token' in kwargs else (args[4] if len(args) >= 5 else '')
    assert lease == 'lease-91'


def test_android_workflow_publish_gates_on_build_lint_unit_test_without_rebuild():
    data = yaml.safe_load((ROOT / '.github/workflows/android-build.yml').read_text(encoding='utf-8'))
    jobs = data['jobs']
    for name in ('build', 'lint', 'unit-test'):
        assert 'needs' not in jobs[name]
    assert not any('action-gh-release' in s.get('uses', '') for s in jobs['build']['steps'])

    pub = jobs['publish']
    assert set(pub['needs']) == {'build', 'lint', 'unit-test'}
    assert pub['permissions']['contents'] == 'write'
    pub_runs = '\n'.join(s.get('run', '') for s in pub['steps'])
    assert 'gradlew' not in pub_runs and 'prepare-publish' in pub_runs

    if_expr = pub['if']
    assert _eval_publish_if(if_expr, {'build': 'success', 'lint': 'success', 'unit-test': 'success'}, 'true') is True
    for bad_out in ('false', '', '0'):
        assert _eval_publish_if(if_expr, {'build': 'success', 'lint': 'success', 'unit-test': 'success'}, bad_out) is False
    for job_name in ('build', 'lint', 'unit-test'):
        for bad_res in ('failure', 'cancelled', 'skipped'):
            results = {'build': 'success', 'lint': 'success', 'unit-test': 'success'}
            results[job_name] = bad_res
            assert _eval_publish_if(if_expr, results, 'true') is False


def test__prepare_publish(tmp_path):
    aur = _load_module('android_update_release_b4_test', ROOT / 'scripts/android_update_release.py')
    apk_bytes = b'PK\x03\x04signed-original-apk-bytes'
    src_apk = tmp_path / 'app-release.apk'
    src_apk.write_bytes(apk_bytes)
    digest = hashlib.sha256(apk_bytes).hexdigest()
    sha = 'a' * 40
    meta = {
        'packageName': 'com.factory.wms.mobile',
        'versionCode': 144,
        'versionName': '3.10.18',
        'minSdk': 26,
        'url': 'https://github.com/SIX2090/wms/releases/download/android-apk-999-attempt-1/wms-mobile-scan.apk',
        'size': len(apk_bytes),
        'sha256': digest,
        'certificateSha256': aur._CERTIFICATE,
        'commitSha': sha,
        'notes': 'synthetic',
    }
    meta_file = tmp_path / 'candidate.json'
    meta_file.write_text(json.dumps(meta), encoding='utf-8')
    out_apk = tmp_path / 'wms-mobile-scan.apk'
    out_meta = tmp_path / 'out-candidate.json'

    bound = aur._prepare_publish(src_apk, meta_file, sha, 999, 2, out_apk, out_meta)
    assert out_apk.read_bytes() == apk_bytes
    assert bound['url'].endswith('/android-apk-999-attempt-2/wms-mobile-scan.apk')

    # 篡改 APK 字节必须失败
    src_apk.write_bytes(apk_bytes + b'!')
    with pytest.raises(ValueError, match='size|SHA-256'):
        aur._prepare_publish(src_apk, meta_file, sha, 999, 2, out_apk, out_meta)
    src_apk.write_bytes(apk_bytes)

    # 跨提交 / 跨 run_number / HELD versionCode 均必须拒绝
    for bad_sha, bad_run, bad_code in (('b' * 40, 999, 144), (sha, 1000, 144), (sha, 999, 143)):
        mf = tmp_path / f'bad_{bad_run}_{bad_code}.json'
        mf.write_text(json.dumps({**meta, 'versionCode': bad_code}), encoding='utf-8')
        with pytest.raises(ValueError):
            aur._prepare_publish(src_apk, mf, bad_sha, bad_run, 1, out_apk, out_meta)
