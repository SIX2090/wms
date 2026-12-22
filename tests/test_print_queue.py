# -*- coding: utf-8 -*-
"""远程打印队列（print_queue）回归测试。

覆盖：
- 创建任务（out_order / in_order / label / material_archive 四种 job_type）
- 参数校验（非法 job_type、缺失 target_id、copies 越界）
- next 拉取顺序（FIFO）+ 状态置 printing
- complete / fail 状态流转
- 僵尸任务回收（printing 超时 → pending/failed）
- 单台电脑场景下不重复拉取
- 物料档案打印页渲染（/material_archive/<id>/print）
"""
from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["WMS_DATABASE_URI"] = "sqlite:///:memory:"
os.environ.setdefault("WMS_BOOTSTRAP_PASSWORD", "admin")
os.environ["WMS_DEBUG"] = "0"

from werkzeug.security import generate_password_hash  # noqa: E402

import app as app_module  # noqa: E402
from app import (Material, OutOrder, PrintDevice, PrintJob, PrintRouteRule,
                 PrintWorkstation, User, Warehouse, db)  # noqa: E402


def _login(client, username='admin'):
    return client.post(
        "/login",
        data={"username": username, "password": "admin"},
        content_type="application/x-www-form-urlencoded",
    )


def _reset_db():
    db.drop_all()
    db.create_all()


def _seed_admin():
    db.session.add(User(
        username="admin",
        password_hash=generate_password_hash("admin"),
        role="admin", must_change_password=False,
    ))
    db.session.commit()


def _seed_out_order():
    """建一张草稿出库单用于打印测试。"""
    from app import InOrder, OutOrderItem, Material, Unit
    wh = Warehouse(code="RWH0", name="默认仓", status="active", is_default=True)
    unit = Unit(code="U1", name="个")
    db.session.add_all([wh, unit])
    db.session.flush()
    mat = Material(code="M001", name="测试物料", spec="S1", unit=unit, stock=100)
    in_order = InOrder(order_no="IN-TEST-001", warehouse="默认仓", status="completed")
    db.session.add_all([mat, in_order])
    db.session.flush()
    order = OutOrder(order_no="OUT-TEST-001", warehouse="默认仓", status="completed")
    db.session.add(order)
    db.session.flush()
    db.session.add(OutOrderItem(out_order_id=order.id, material_id=mat.id, quantity=10, price=5, amount=50))
    db.session.commit()
    return order


@pytest.fixture()
def client():
    app_module.app.config["WTF_CSRF_ENABLED"] = False
    app_module.app.config["TESTING"] = True
    with app_module.app.app_context():
        _reset_db()
        _seed_admin()
        _seed_out_order()
    c = app_module.app.test_client()
    _login(c)
    yield c


# ==================== 创建任务 ====================

def test_create_out_order_job(client):
    """领料单打印任务创建成功。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'out_order', 'target_id': 1, 'copies': 2,
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['status'] == 'success'
    assert data['job_id'] > 0
    with app_module.app.app_context():
        job = PrintJob.query.get(data['job_id'])
        assert job.job_type == 'out_order'
        assert job.target_id == 1
        assert job.copies == 2
        assert job.status == 'pending'


def test_create_in_order_job(client):
    """采购入库单打印任务创建成功。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'in_order', 'target_id': 1,
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'success'


def test_create_label_job(client):
    """物料标签打印任务创建成功（target_ids 为逗号分隔字符串）。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'label', 'target_ids': '1',
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 200
    data = resp.get_json()
    with app_module.app.app_context():
        job = PrintJob.query.get(data['job_id'])
        assert job.target_ids == '1'
        assert job.target_id is None


@pytest.mark.parametrize('bearer', [False, True], ids=['session', 'bearer'])
def test_print_request_replays_original_job_but_allows_another_print(client, bearer):
    url = '/print_queue/jobs'
    label = {'job_type': 'label', 'target_ids': '1'}
    auth = {}
    if bearer:
        from app import ApiToken, hash_access_token
        token = 'fixture-print-token'
        with app_module.app.app_context():
            user = User.query.filter_by(username='admin').one()
            db.session.add(ApiToken(token=hash_access_token(token), user_id=user.id,
                                    expires_at=datetime.now() + timedelta(days=7)))
            db.session.commit()
        auth['Authorization'] = f'Bearer {token}'
    first_key = {**auth, 'X-Idempotency-Key': 'label-first-intent'}
    first = client.post(url, json=label, headers=first_key)
    assert first.status_code == 200
    job_id = first.json['job_id']

    with app_module.app.app_context():
        job = db.session.get(PrintJob, job_id)
        job.status = 'done'
        db.session.commit()

    retry = client.post(url, json=label, headers=first_key)
    assert retry.status_code == 200 and retry.json == first.json
    changed = client.post(url, json={**label, 'copies': 2}, headers=first_key)
    assert changed.status_code == 409

    reprint = client.post(url, json=label, headers={**auth, 'X-Idempotency-Key': 'label-second-intent'})
    assert reprint.status_code == 200 and reprint.json['job_id'] != job_id
    with app_module.app.app_context():
        jobs = PrintJob.query.order_by(PrintJob.id).all()
        assert [(job.id, job.status, job.operator.username) for job in jobs] == [
            (job_id, 'done', 'admin'), (reprint.json['job_id'], 'pending', 'admin'),
        ]
        User.query.filter_by(username='admin').one().role = 'viewer'
        db.session.commit()
    denied_replay = client.post(url, json=label, headers=first_key)
    assert denied_replay.status_code == 403


def test_print_job_and_receipt_roll_back_together(client):
    from sqlalchemy import event
    from app import MobileApiRequest

    def reject_final_commit(session):
        state = session.info.get('native_request')
        if state and state['finalizing']:
            raise RuntimeError('synthetic print receipt commit failure')

    url = '/print_queue/jobs'
    label = {'job_type': 'label', 'target_ids': '1'}
    key = {'X-Idempotency-Key': 'print-commit-test'}
    event.listen(db.session.session_factory, 'before_commit', reject_final_commit)
    try:
        rejected = client.post(url, json=label, headers=key)
        assert rejected.status_code == 503
    finally:
        event.remove(db.session.session_factory, 'before_commit', reject_final_commit)
    with app_module.app.app_context():
        assert PrintJob.query.count() == 0
        assert MobileApiRequest.query.filter_by(request_key='print-commit-test').count() == 0
    retried = client.post(url, json=label, headers=key)
    assert retried.status_code == 200
    with app_module.app.app_context():
        assert PrintJob.query.one().id == retried.json['job_id']
        assert MobileApiRequest.query.filter_by(request_key='print-commit-test').count() == 1


def test_browser_retains_print_key_after_lost_response_until_success():
    program = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const keys = [];
let lost = true;
const ctx = {
    FormData, document: {querySelector() { return null; }},
    fetch(url, {headers}) {
        assert.equal(url, '/print_queue/jobs');
        keys.push(headers['X-Idempotency-Key']);
        if (lost) return Promise.reject(new Error('lost response'));
        return Promise.resolve({ok: true, json: async () => ({status: 'success', job_id: 7})});
    },
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
(async () => {
    const api = ctx.WMS.api;
    const first = {job_type: 'label', target_ids: '1'};
    const other = {job_type: 'label', target_ids: '2'};
    await assert.rejects(api.post('/print_queue/jobs', first), /lost response/);
    assert.ok(keys[0]);
    await assert.rejects(api.post('/print_queue/jobs', other), /lost response/);
    assert.notEqual(keys[0], keys[1]);
    lost = false;
    await api.postRaw('/print_queue/jobs', first);
    assert.equal(keys[2], keys[0]);
    await api.post('/print_queue/jobs', first);
    assert.notEqual(keys[3], keys[0]);
    await api.postRaw('/print_queue/jobs', other);
    assert.equal(keys[4], keys[1]);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(['node', '-e', program, str(APP_DIR / 'static/js/api.js')],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_create_material_archive_job(client):
    """物料档案打印任务创建成功（target_id 为物料 ID）。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'material_archive', 'target_id': 1,
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['status'] == 'success'
    assert data['job_id'] > 0
    with app_module.app.app_context():
        job = PrintJob.query.get(data['job_id'])
        assert job.job_type == 'material_archive'
        assert job.target_id == 1
        assert job.status == 'pending'


def test_material_archive_nonexistent_material(client):
    """物料不存在时创建物料档案打印任务返回 404。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'material_archive', 'target_id': 99999,
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 404
    assert '物料不存在' in resp.get_json()['msg']


# ==================== 参数校验 ====================

def test_invalid_job_type(client):
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'invalid', 'target_id': 1,
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 400
    assert 'job_type' in resp.get_json()['msg']


def test_missing_target_id(client):
    """out_order 类型缺失 target_id 应被拒。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'out_order',
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 400
    assert 'target_id' in resp.get_json()['msg']


def test_label_missing_target_ids(client):
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'label',
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 400
    assert 'target_ids' in resp.get_json()['msg']


def test_copies_out_of_range(client):
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    resp = client.post('/print_queue/jobs', json={
        'job_type': 'out_order', 'target_id': 1, 'copies': 100,
    }, headers={'X-CSRFToken': csrf})
    assert resp.status_code == 400


# ==================== next 拉取 ====================

def test_next_returns_oldest_pending(client):
    """next 返回最早创建的 pending 任务，且状态置为 printing。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    # 创建两条任务
    r1 = client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1},
                     headers={'X-CSRFToken': csrf}).get_json()
    r2 = client.post('/print_queue/jobs', json={'job_type': 'in_order', 'target_id': 1},
                     headers={'X-CSRFToken': csrf}).get_json()
    for method in ('GET', 'HEAD'):
        assert client.open('/print_queue/next', method=method).status_code == 405
    assert client.post('/print_queue/next', json={'job_id': r2['job_id']}).status_code == 400
    with app_module.app.app_context():
        assert [job.status for job in PrintJob.query.order_by(PrintJob.id)] == ['pending', 'pending']
    # next 应返回第一条
    resp = client.post('/print_queue/next')
    data = resp.get_json()
    assert data['status'] == 'success'
    assert data['job']['id'] == r1['job_id']
    assert data['job']['job_type'] == 'out_order'
    assert data['job']['print_url'] == '/out_order/1/print'
    # 再 next 返回第二条
    resp = client.post('/print_queue/next')
    data = resp.get_json()
    assert data['job']['id'] == r2['job_id']
    # 再 next 队列空
    resp = client.post('/print_queue/next')
    assert resp.get_json()['status'] == 'empty'
    # 数据库状态确认
    with app_module.app.app_context():
        jobs = PrintJob.query.order_by(PrintJob.id.asc()).all()
        assert jobs[0].status == 'printing'
        assert jobs[1].status == 'printing'


def test_next_no_pending_returns_empty(client):
    resp = client.post('/print_queue/next')
    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'empty'


def test_label_print_url(client):
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    client.post('/print_queue/jobs', json={'job_type': 'label', 'target_ids': '1'},
                headers={'X-CSRFToken': csrf})
    resp = client.post('/print_queue/next')
    data = resp.get_json()
    assert data['job']['print_url'] == '/label/batch_print?ids=1'


def test_material_archive_print_url(client):
    """物料档案任务的 print_url 指向档案打印页。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    client.post('/print_queue/jobs', json={'job_type': 'material_archive', 'target_id': 1},
                headers={'X-CSRFToken': csrf})
    resp = client.post('/print_queue/next')
    data = resp.get_json()
    assert data['job']['job_type'] == 'material_archive'
    assert data['job']['print_url'] == '/material_archive/1/print'


def test_material_archive_print_page(client):
    """物料档案打印页可正常渲染（含物料信息与档案图片区）。"""
    from app import MaterialImage
    with app_module.app.app_context():
        material = Material.query.filter_by(code='M001').first()
        if material and MaterialImage.query.filter_by(material_id=material.id).count() == 0:
            db.session.add(MaterialImage(material_id=material.id, image='uploads/material_images/test.jpg', sort_order=0))
            db.session.commit()
        mat_id = material.id
    resp = client.get(f'/material_archive/{mat_id}/print')
    assert resp.status_code == 200
    assert '物料档案' in resp.get_data(as_text=True)
    assert 'M001' in resp.get_data(as_text=True)


def test_material_archive_print_page_missing(client):
    """物料不存在时打印页返回 404。"""
    resp = client.get('/material_archive/99999/print')
    assert resp.status_code == 404


def test_autoprint_page_renders(client):
    """BUG-2026-08-19-008：autoprint 打印页渲染即 500。

    _autoprint_script.html 原 `request.args.get('copies', 1, type=int)` 在
    Jinja 作用域里 int 未定义，带 autoprint=1（代理认领任务后必带）打开
    任何打印页都抛 UndefinedError → 500，整条代理静默打印链路断裂。"""
    with app_module.app.app_context():
        material = Material.query.filter_by(code='M001').first()
        mat_id = material.id
    resp = client.get(f'/material_archive/{mat_id}/print?autoprint=1&copies=2&ptoken=x')
    assert resp.status_code == 200
    config = re.search(r'<script type="application/json" id="material-archive-data">([\s\S]*?)</script>', resp.get_data(as_text=True))
    assert config and json.loads(config[1]) == {'autoprint': '1', 'copies': 2}
    assert 'js/pages/material-archive.js' in resp.get_data(as_text=True)
    # 同一 include 的出库单/入库单打印页同样必须可渲染
    for url in ('/out_order/1/print?autoprint=1', '/in_order/1/print?autoprint=1'):
        assert client.get(url).status_code == 200


def test_autoprint_page_closes_window_after_print(client):
    """BUG-2026-08-19-009：autoprint 打印页打完份数后必须 window.close()。

    打印代理以 kiosk-printing 打开打印页并等待浏览器进程退出；页面不
    自关则代理等满 print_timeout（默认 120s）后强杀进程，并把已出纸的
    任务上报为 failed。"""
    with app_module.app.app_context():
        material = Material.query.filter_by(code='M001').first()
        mat_id = material.id
    resp = client.get(f'/material_archive/{mat_id}/print?autoprint=1&copies=2&ptoken=x')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    source = (ROOT / 'app/static/js/pages/material-archive.js').read_text(encoding='utf-8')
    program = r'''
const assert=require('node:assert/strict'),vm=require('node:vm'),p=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
for(const autoprint of ['1','']){
 let prints=0,closes=0,manual;const timers=[];
 const ctx={document:{readyState:'complete',getElementById:id=>id==='material-archive-data'?{textContent:JSON.stringify({autoprint,copies:2})}:id==='materialArchivePrintButton'?{addEventListener:(_,fn)=>manual=fn}:null},setTimeout:fn=>timers.push(fn),print:()=>prints++,close:()=>closes++};ctx.window=ctx;
 vm.runInNewContext(p.source,ctx);for(let i=0;timers.length&&i<20;i++)timers.shift()();
 assert.equal(prints,autoprint?2:1,'requested copies are actually printed');assert.equal(closes,autoprint?1:0,'only automatic mode closes');assert.equal(timers.length,0);
 manual();assert.equal(prints,autoprint?3:2,'manual print button remains usable');
}
'''
    result = subprocess.run([shutil.which('node'), '-e', program],
        input=json.dumps({'source': source}), text=True, encoding='utf-8',
        capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert 'js/pages/material-archive.js' in html
    # Manual page shares the asset but receives an explicit non-automatic mode.
    resp = client.get(f'/material_archive/{mat_id}/print')
    config = re.search(r'<script type="application/json" id="material-archive-data">([\s\S]*?)</script>', resp.get_data(as_text=True))
    assert config and not json.loads(config[1])['autoprint']


def test_copies_in_url(client):
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1, 'copies': 3},
                headers={'X-CSRFToken': csrf})
    resp = client.post('/print_queue/next')
    data = resp.get_json()
    assert 'copies=3' in data['job']['print_url']


# ==================== complete / fail ====================

def test_complete_job(client):
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    r = client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1},
                    headers={'X-CSRFToken': csrf}).get_json()
    claim = client.post('/print_queue/next').get_json()['job']  # 拉取并置 printing
    resp = client.post(f'/print_queue/jobs/{r["job_id"]}/complete',
                       json={'lease_token': claim['lease_token']},
                       headers={'X-CSRFToken': csrf})
    assert resp.status_code == 200
    with app_module.app.app_context():
        job = PrintJob.query.get(r['job_id'])
        assert job.status == 'done'
        assert job.printed_at is not None


def test_fail_job(client):
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    r = client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1},
                    headers={'X-CSRFToken': csrf}).get_json()
    claim = client.post('/print_queue/next').get_json()['job']
    resp = client.post(f'/print_queue/jobs/{r["job_id"]}/fail',
                       json={'error_msg': '打印机离线', 'lease_token': claim['lease_token']},
                       headers={'X-CSRFToken': csrf})
    assert resp.status_code == 200
    with app_module.app.app_context():
        job = PrintJob.query.get(r['job_id'])
        assert job.status == 'failed'
        assert job.error_msg == '打印机离线'
        assert job.printed_at is None


@pytest.mark.parametrize('outcome', ['complete', 'fail'])
def test_result_database_busy_is_retryable_without_losing_claim(client, monkeypatch, outcome):
    from sqlalchemy.exc import OperationalError
    result = client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1}).get_json()
    claim = client.post('/print_queue/next').get_json()['job']
    def locked_commit():
        raise OperationalError('UPDATE print_job', {}, Exception('database is locked'))
    monkeypatch.setattr(db.session, 'commit', locked_commit)
    response = client.post(f'/print_queue/jobs/{result["job_id"]}/{outcome}',
                           json={'lease_token': claim['lease_token']})
    assert response.status_code == 503
    assert '稍后重试' in response.get_json()['msg']
    with app_module.app.app_context():
        job = db.session.get(PrintJob, result['job_id'])
        assert job.status == 'printing'
        assert job.printed_at is None


# ==================== 僵尸任务回收 ====================

def test_stale_printing_job_recycled_to_pending(client):
    """printing 超过 5 分钟且未达 MAX_ATTEMPTS → 重置 pending。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    r = client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1},
                    headers={'X-CSRFToken': csrf}).get_json()
    client.post('/print_queue/next')  # 置 printing
    with app_module.app.app_context():
        job = PrintJob.query.get(r['job_id'])
        # 模拟 6 分钟前认领（BUG-2026-08-19-010：按 printing_started_at 判定）
        job.printing_started_at = datetime.now() - timedelta(minutes=6)
        job.attempts = 1
        db.session.commit()
    # 再次 next 应回收并重新拉取
    resp = client.post('/print_queue/next')
    data = resp.get_json()
    assert data['status'] == 'success'
    assert data['job']['id'] == r['job_id']
    with app_module.app.app_context():
        job = PrintJob.query.get(r['job_id'])
        assert job.status == 'printing'
        assert job.printing_started_at is not None


def test_stale_printing_job_failed_after_max_attempts(client):
    """printing 超时且 attempts >= MAX_ATTEMPTS → 标记 failed。"""
    from routes.print_queue import MAX_ATTEMPTS
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    r = client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1},
                    headers={'X-CSRFToken': csrf}).get_json()
    client.post('/print_queue/next')
    with app_module.app.app_context():
        job = PrintJob.query.get(r['job_id'])
        job.printing_started_at = datetime.now() - timedelta(minutes=6)
        job.attempts = MAX_ATTEMPTS
        db.session.commit()
    resp = client.post('/print_queue/next')
    assert resp.get_json()['status'] == 'empty'  # 已 failed，不再返回
    with app_module.app.app_context():
        job = PrintJob.query.get(r['job_id'])
        assert job.status == 'failed'
        assert '超时' in (job.error_msg or '')


def test_stale_pending_job_not_recycled_after_claim(client):
    """BUG-2026-08-19-010：积压 >5min 的 pending 任务认领后不得被回收。

    旧逻辑按 created_at 判僵尸：pending 积压超 5 分钟的任务一旦认领置
    printing，下一次轮询立即按 created_at<回收线 重置回 pending，无限
    循环永远打不出。改按 printing_started_at 判定后此场景不再复发。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    r = client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1},
                    headers={'X-CSRFToken': csrf}).get_json()
    with app_module.app.app_context():
        job = PrintJob.query.get(r['job_id'])
        job.created_at = datetime.now() - timedelta(minutes=10)  # 模拟长期积压
        db.session.commit()
    # 第一次 next：认领成功
    resp = client.post('/print_queue/next')
    assert resp.get_json()['job']['id'] == r['job_id']
    # 第二次 next：任务 printing 中且认领时间新鲜，不得回收 → 队列空
    assert client.post('/print_queue/next').get_json()['status'] == 'empty'
    with app_module.app.app_context():
        job = PrintJob.query.get(r['job_id'])
        assert job.status == 'printing'
        assert job.printing_started_at is not None


# ==================== 单台电脑不重复拉取 ====================

def test_no_duplicate_pull(client):
    """同一任务不会被拉取两次（拉取即置 printing）。"""
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    r = client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1},
                    headers={'X-CSRFToken': csrf}).get_json()
    first = client.post('/print_queue/next').get_json()
    second = client.post('/print_queue/next').get_json()
    assert first['status'] == 'success'
    assert second['status'] == 'empty'
    assert first['job']['id'] == r['job_id']


# ==================== station / stats ====================

def test_station_page(client):
    resp = client.get('/print_queue/station')
    assert resp.status_code == 200
    assert b'print_station' in resp.data or b'\xe6\x89\x93\xe5\x8d\xb0\xe5\xb7\xa5\xe4\xbd\x9c\xe7\xab\x99' in resp.data  # "打印工作站"


def test_stats(client):
    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    client.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1},
                headers={'X-CSRFToken': csrf})
    client.post('/print_queue/jobs', json={'job_type': 'in_order', 'target_id': 1},
                headers={'X-CSRFToken': csrf})
    client.post('/print_queue/next')  # 一条变 printing
    resp = client.get('/print_queue/stats')
    data = resp.get_json()
    assert data['status'] == 'success'
    s = data['stats']
    assert s['pending'] == 1
    assert s['printing'] == 1
    assert s['done'] == 0
    assert s['failed'] == 0


# ==================== 未登录拒绝访问 ====================

def test_unauthenticated_create_rejected(client):
    """未登录用户不能创建打印任务。"""
    c = app_module.app.test_client()  # 全新未登录 client
    resp = c.post('/print_queue/jobs', json={'job_type': 'out_order', 'target_id': 1})
    # flask_login 默认 302 重定向到 /login
    assert resp.status_code in (302, 401)


def test_non_warehouse_user_cannot_report_print_result(client):
    with app_module.app.app_context():
        db.session.add(User(
            username='production',
            password_hash=generate_password_hash('admin'),
            role='production', must_change_password=False,
        ))
        db.session.commit()
    c = app_module.app.test_client()
    _login(c, username='production')
    resp = c.post(
        '/print_queue/jobs/1/complete',
        json={},
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert resp.status_code == 403


def test_api_client_posts_json_with_content_type():
    api_js = (APP_DIR / 'static' / 'js' / 'api.js').read_text(encoding='utf-8')
    assert "headers['Content-Type'] = 'application/json';" in api_js
    assert 'data != null && !isFormData' in api_js


def test_routed_job_can_only_be_claimed_by_target_workstation(client):
    with app_module.app.app_context():
        warehouse = Warehouse.query.filter_by(code='RWH0').first()
        target = PrintWorkstation(
            code='RECEIVING-PC', name='收货台电脑', device_id='device-receiving',
            warehouse_id=warehouse.id, status='online', enabled=True,
        )
        other = PrintWorkstation(
            code='ISSUE-PC', name='发料台电脑', device_id='device-issue',
            warehouse_id=warehouse.id, status='online', enabled=True,
        )
        db.session.add_all([target, other])
        db.session.flush()
        printer = PrintDevice(
            workstation_id=target.id, system_name='Zebra ZD421',
            display_name='收货标签机', printer_type='label', enabled=True,
            status='online',
        )
        db.session.add(printer)
        db.session.flush()
        db.session.add(PrintRouteRule(
            name='主仓领料单', business_event='out_order', warehouse_id=warehouse.id,
            workstation_id=target.id, printer_id=printer.id, priority=10, enabled=True,
        ))
        target_id = target.id
        other_id = other.id
        printer_id = printer.id
        db.session.commit()

    with client.session_transaction() as sess:
        csrf = sess.get('csrf_token', '')
    created = client.post('/print_queue/jobs', json={
        'job_type': 'out_order', 'target_id': 1,
    }, headers={'X-CSRFToken': csrf}).get_json()
    with app_module.app.app_context():
        job = db.session.get(PrintJob, created['job_id'])
        assert job.workstation_id == target_id
        assert job.printer_id == printer_id
        assert job.route_rule_id is not None

    denied = client.post(f'/print_queue/workstations/{other_id}/next')
    assert denied.status_code == 200
    assert denied.get_json()['status'] == 'empty'

    claimed = client.post(f'/print_queue/workstations/{target_id}/next')
    assert claimed.status_code == 200
    assert claimed.get_json()['job']['id'] == created['job_id']
    assert claimed.get_json()['job']['printer_id'] == printer_id
    assert claimed.get_json()['job']['printer_system_name'] == 'Zebra ZD421'


def test_workstation_queue_requires_admin(client):
    with app_module.app.app_context():
        db.session.add(User(
            username='warehouse-user',
            password_hash=generate_password_hash('admin'),
            role='warehouse', must_change_password=False,
        ))
        db.session.commit()
    c = app_module.app.test_client()
    _login(c, username='warehouse-user')
    response = c.post('/print_queue/workstations/1/next', headers={
        'X-Requested-With': 'XMLHttpRequest',
    })
    assert response.status_code == 403


def test_v1_claim_clear_migration_error_when_column_missing(client):
    """BUG：print_job 缺 printing_started_at 列（服务端未重启迁移）时，
    v1 claim 必须返回 503 + 明确提示，而不是误导性的 500「服务器内部错误」。

    代理日志里"认领失败：HTTP 500"正是旧实现缺列抛 SQL 异常的排查盲区。

    与 monkeypatch 方案（会因 test/conftest 的 app.app 双模块语义导致补丁打在
    错误模块对象上而失效）不同，这里真实 DROP 该列 + 放一个 printing 任务，
    让 _recover_zombie_printing_jobs 读取缺列时真正抛 OperationalError，
    从生产等价路径验证 claim 的 try 能捕获并给中文提示，而不是冒泡成 500。"""
    from sqlalchemy import text
    with app_module.app.app_context():
        ws = PrintWorkstation(
            code='PROD-WS', name='生产代理机', device_id='device-prod',
            warehouse_id=Warehouse.query.filter_by(code='RWH0').first().id,
            status='online', enabled=True, auth_token='tok-prod-missing-col',
            last_heartbeat=datetime.now(),
        )
        db.session.add(ws)
        db.session.flush()
        # 先放一个 printing 任务（正常建列），随后 DROP 该列模拟未迁移的旧库。
        # claim 里的 _recover_zombie_printing_jobs 会读取 printing_started_at →
        # 触发「no such column」OperationalError。
        db.session.execute(text(
            "INSERT INTO print_job (job_type,target_id,status,copies,created_by,"
            "workstation_id,source_event,created_at,attempts) VALUES "
            "('out_order',9,'printing',1,1,:ws,'scan_outbound',datetime('now'),1)"),
            {"ws": ws.id})
        db.session.execute(text("ALTER TABLE print_job DROP COLUMN printing_started_at"))
        db.session.commit()

    resp = client.post('/print_queue/api/v1/claim', json={},
                       headers={'Authorization': 'Bearer tok-prod-missing-col'})
    assert resp.status_code == 503
    assert '重启' in resp.get_json()['msg']
