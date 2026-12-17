# -*- coding: utf-8 -*-
"""PRINT-ROUTING-F01-P7 回归测试：打印失败/异常系统内告警。

覆盖：
- mark_job_printed 失败建告警、成功不建；告警异常不阻断任务回写
- 当日同类型同目标去重；print_alert_enabled 开关关闭不建
- 僵尸回收次数耗尽置 failed 时补告警
- check_print_health：pending 滞留超阈值告警（未超不报/当日去重）；
  离线工作站仍有定向 pending 任务告警（无定向任务不报，LOCAL-SERVER 云端场景）
- /print_alerts 列表页权限（未登录 302 / admin 200）与标记已读（422/成功/全部）
- context processor：未登录页面不注入未读数
"""
from __future__ import annotations

import os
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
from app import (Notification, PrintJob, PrintWorkstation, SystemSetting,  # noqa: E402
                 User, Warehouse, db)
from routes.print_alerts import check_print_health, create_print_alert  # noqa: E402
from routes.print_queue import (MAX_ATTEMPTS, _recover_zombie_printing_jobs,  # noqa: E402
                                mark_job_printed)


def _reset_db():
    db.drop_all()
    db.create_all()


def _seed():
    db.session.add(User(
        username="admin", password_hash=generate_password_hash("admin"),
        role="admin", must_change_password=False,
    ))
    wh = Warehouse(code="AWH0", name="默认仓", status="active", is_default=True)
    db.session.add(wh)
    db.session.commit()
    return wh


def _login(client, username="admin"):
    return client.post(
        "/login",
        data={"username": username, "password": "admin"},
        content_type="application/x-www-form-urlencoded",
    )


@pytest.fixture()
def client():
    app_module.app.config["WTF_CSRF_ENABLED"] = False
    app_module.app.config["TESTING"] = True
    with app_module.app.app_context():
        _reset_db()
        _seed()
    c = app_module.app.test_client()
    _login(c)
    yield c


def _make_job(status="pending", ws=None, created_at=None, attempts=0,
              printing_started_at=None):
    job = PrintJob(
        job_type="out_order", target_id=21, copies=1, status=status,
        created_by=1, workstation_id=ws.id if ws else None,
        attempts=attempts, printing_started_at=printing_started_at,
        source_event="scan_submit_out",
    )
    if created_at is not None:
        job.created_at = created_at
    db.session.add(job)
    db.session.commit()
    return job


@pytest.mark.parametrize("role", ["admin", "warehouse", "finance"])
@pytest.mark.parametrize("page", ["/print_alerts", "/print_queue/station"])
@pytest.mark.parametrize("embedded", [False, True])
def test_print_routing_entry_matches_target_permission(client, role, page, embedded):
    """BUG-2026-11-04-116: visible workstation links must lead to an allowed page."""
    from bs4 import BeautifulSoup

    with app_module.app.app_context():
        User.query.filter_by(username="admin").one().role = role
        db.session.commit()
    response = client.get(page, query_string={"embedded": "1"} if embedded else {})
    if role == "finance":
        assert response.status_code == 302
        assert client.get(page, headers={"X-Requested-With": "XMLHttpRequest"}).status_code == 403
    else:
        assert response.status_code == 200
        soup = BeautifulSoup(response.get_data(as_text=True), "html.parser")
        content = soup.select_one(".embedded-content" if page == "/print_alerts" else "body")
        assert content is not None
        links = content.select('a[href="/print_routing"]')
        assert len(links) == (1 if role == "admin" else 0)
        if role == "admin":
            assert client.get(links[0]["href"]).status_code == 200
        else:
            assert "请联系管理员" in content.get_text()
    expected = 200 if role == "admin" else 403
    assert client.get("/print_routing", headers={"X-Requested-With": "XMLHttpRequest"}).status_code == expected


def _alerts(alert_type=None):
    query = Notification.query
    if alert_type:
        query = query.filter(Notification.type == alert_type)
    return query.all()


# ==================== 失败挂点 ====================

def test_create_print_alert(client):
    """create_print_alert：正常创建 + 当日去重 + 开关关闭拒绝。"""
    with app_module.app.app_context():
        note = create_print_alert("print_failed", 1, "打印失败：测试", "内容A")
        assert note is not None and note.id
        # 当日同类型同目标去重
        assert create_print_alert("print_failed", 1, "打印失败：测试", "内容B") is None
        # 不同目标可再建
        assert create_print_alert("print_failed", 2, "打印失败：测试2", "内容C") is not None
        # 开关关闭后不建
        db.session.add(SystemSetting(key="print_alert_enabled", value="0"))
        db.session.commit()
        assert create_print_alert("print_failed", 3, "t", "c") is None


def test_notify_print_failed(client):
    """notify_print_failed：按任务信息组装告警（含单号解析与错误原因）。"""
    from routes.print_alerts import notify_print_failed
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=2)
        job.error_msg = "kiosk 浏览器未找到"
        notify_print_failed(job)
        rows = _alerts("print_failed")
        assert len(rows) == 1
        assert rows[0].target_id == job.id
        assert "kiosk" in rows[0].content
        assert "已尝试 2 次" in rows[0].content


def test_check_print_health(client):
    """check_print_health：滞留与离线统计返回 + 开关关闭全跳过。"""
    with app_module.app.app_context():
        old = datetime.now() - timedelta(minutes=30)
        _make_job(created_at=old)
        stats = check_print_health()
        assert stats == {"pending_timeout": 1, "workstation_offline": 0,
                         "auto_cancelled": 0}
        db.session.add(SystemSetting(key="print_alert_enabled", value="0"))
        db.session.commit()
        assert check_print_health() == {"pending_timeout": 0, "workstation_offline": 0,
                                        "auto_cancelled": 0}


def test_mark_failed_creates_alert(client):
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "打印机缺纸")
        assert job.status == "failed"
        rows = _alerts("print_failed")
        assert len(rows) == 1
        assert rows[0].target_id == job.id
        assert "缺纸" in rows[0].content
        assert rows[0].is_read is False


def test_mark_success_no_alert(client):
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, True)
        assert job.status == "done"
        assert _alerts() == []


def test_alert_dedup_same_day(client):
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "缺纸")
        # 同一任务当日第二次失败不再重复建
        job.status = "printing"
        db.session.commit()
        mark_job_printed(job, False, "缺纸")
        assert len(_alerts("print_failed")) == 1


def test_alert_disabled_by_switch(client):
    with app_module.app.app_context():
        db.session.add(SystemSetting(key="print_alert_enabled", value="0"))
        db.session.commit()
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "缺纸")
        assert job.status == "failed"
        assert _alerts() == []


def test_alert_error_does_not_block_writeback(client, monkeypatch):
    import routes.print_alerts as alerts_module

    def _boom(job):
        raise RuntimeError("alert subsystem broken")

    monkeypatch.setattr(alerts_module, "notify_print_failed", _boom)
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "缺纸")
        db.session.refresh(job)
        assert job.status == "failed"
        assert "缺纸" in (job.error_msg or "")


# ==================== 僵尸回收 ====================

def test_zombie_exhausted_creates_alert(client):
    with app_module.app.app_context():
        stale = datetime.now() - timedelta(minutes=10)
        job = _make_job(status="printing", attempts=MAX_ATTEMPTS,
                        printing_started_at=stale)
        recovered = _recover_zombie_printing_jobs()
        assert recovered == 1
        db.session.refresh(job)
        assert job.status == "failed"
        rows = _alerts("print_failed")
        assert len(rows) == 1
        assert "超时" in rows[0].content


def test_zombie_reset_to_pending_no_alert(client):
    with app_module.app.app_context():
        stale = datetime.now() - timedelta(minutes=10)
        job = _make_job(status="printing", attempts=1,
                        printing_started_at=stale)
        recovered = _recover_zombie_printing_jobs()
        assert recovered == 1
        db.session.refresh(job)
        assert job.status == "pending"
        assert _alerts() == []


# ==================== 巡检：pending 滞留 ====================

def test_pending_timeout_alert_and_dedup(client):
    with app_module.app.app_context():
        old = datetime.now() - timedelta(minutes=30)
        _make_job(created_at=old)
        stats = check_print_health()
        assert stats["pending_timeout"] == 1
        rows = _alerts("print_pending_timeout")
        assert len(rows) == 1
        # 当日去重：再次巡检不重复告警
        stats2 = check_print_health()
        assert stats2["pending_timeout"] == 0
        assert len(_alerts("print_pending_timeout")) == 1


def test_pending_fresh_job_no_alert(client):
    with app_module.app.app_context():
        _make_job(created_at=datetime.now())
        stats = check_print_health()
        assert stats["pending_timeout"] == 0
        assert _alerts("print_pending_timeout") == []


# ==================== 巡检：工作站离线 ====================

def test_offline_workstation_with_directed_pending(client):
    with app_module.app.app_context():
        stale_hb = datetime.now() - timedelta(minutes=30)
        ws = PrintWorkstation(
            code="WS-OFF", name="仓库打印电脑", device_id="dev-ws-off",
            status="online", enabled=True, auth_token="tok-off",
            last_heartbeat=stale_hb,
        )
        db.session.add(ws)
        db.session.commit()
        _make_job(ws=ws)  # 定向 pending，created_at 新鲜（不触发滞留告警）
        stats = check_print_health()
        assert stats["workstation_offline"] == 1
        rows = _alerts("print_workstation_offline")
        assert len(rows) == 1
        assert "WS-OFF" in rows[0].content
        # 当日去重
        stats2 = check_print_health()
        assert stats2["workstation_offline"] == 0


def test_undirected_pending_no_workstation_alert(client):
    """LOCAL-SERVER 云端无打印机场景：非定向 pending 不产生工作站误报。"""
    with app_module.app.app_context():
        _make_job(ws=None)  # 非定向
        stats = check_print_health()
        assert stats["workstation_offline"] == 0
        assert _alerts("print_workstation_offline") == []


def test_online_workstation_no_alert(client):
    with app_module.app.app_context():
        ws = PrintWorkstation(
            code="WS-ON", name="打印电脑", device_id="dev-ws-on",
            status="online", enabled=True, auth_token="tok-on",
            last_heartbeat=datetime.now(),
        )
        db.session.add(ws)
        db.session.commit()
        _make_job(ws=ws)
        stats = check_print_health()
        assert stats["workstation_offline"] == 0
        assert _alerts() == []


# ==================== 页面与标记已读 ====================

def test_page_requires_login():
    app_module.app.config["WTF_CSRF_ENABLED"] = False
    with app_module.app.app_context():
        _reset_db()
        _seed()
    anon = app_module.app.test_client()
    resp = anon.get("/print_alerts")
    assert resp.status_code == 302
    assert "/login" in resp.headers.get("Location", "")


def test_page_renders_for_admin(client):
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "缺纸")
    resp = client.get("/print_alerts")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "打印失败" in html
    assert "缺纸" in html


def test_mark_read_validation_and_success(client):
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "缺纸")
        note = _alerts("print_failed")[0]
        note_id = note.id
    # 空请求 422
    resp = client.post("/print_alerts/mark_read", json={})
    assert resp.status_code == 422
    # 非法类型 422
    resp = client.post("/print_alerts/mark_read", json={"ids": "abc"})
    assert resp.status_code == 422
    # 指定 ID 标记
    resp = client.post("/print_alerts/mark_read", json={"ids": [note_id]})
    assert resp.status_code == 200
    with app_module.app.app_context():
        assert db.session.get(Notification, note_id).is_read is True


def test_mark_read_all(client):
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "缺纸")
        old = datetime.now() - timedelta(minutes=30)
        _make_job(created_at=old)
        check_print_health()
        assert len(_alerts()) >= 2
    resp = client.post("/print_alerts/mark_read", json={"all": True})
    assert resp.status_code == 200
    with app_module.app.app_context():
        unread = Notification.query.filter(Notification.is_read.is_(False)).count()
        assert unread == 0


# ==================== context processor ====================

def test_context_processor_skips_anonymous():
    app_module.app.config["WTF_CSRF_ENABLED"] = False
    with app_module.app.app_context():
        _reset_db()
        _seed()
    anon = app_module.app.test_client()
    resp = anon.get("/login")
    assert resp.status_code == 200  # 未登录渲染不报错（processor 守卫生效）


def test_bell_badge_shows_unread_count(client):
    with app_module.app.app_context():
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "缺纸")
    resp = client.get("/")
    html = resp.get_data(as_text=True)
    assert "print-alert-bell" in html
    assert "print-alert-badge" in html


def test_print_alert_domain_only_counts_print_types(client):
    """打印告警域（铃铛角标/页面列表/全部标为已读）只统计 3 类打印告警。

    BUG-2026-09-30-001：Notification 表被打印告警与库存预警(low_stock/expiring)共用，
    修复前铃铛/页面/全部已读均未按 type 过滤，铃铛把库存预警也算进"打印告警"未读，
    与页面口径打架。回归锁：1 条打印失败 + 1 条低库存未读 → 铃铛角标=1、页面只列
    打印告警、不出现 low_stock 原始英文标签；"全部标为已读"只清打印告警、不动库存告警。
    """
    import re

    from app import Notification as _N  # 避免与模块级 Notification 重名歧义

    with app_module.app.app_context():
        # 打印告警 1 条
        job = _make_job(status="printing", attempts=1)
        mark_job_printed(job, False, "缺纸")
        # 库存告警 1 条（与打印告警共用 Notification 表）
        db.session.add(_N(type="low_stock", target_id=1,
                          title="库存预警物料X", content="低库存", is_read=False))
        db.session.commit()

    # 铃铛角标应为 1（仅打印告警），不应把库存告警算进去
    resp = client.get("/print_alerts")
    html = resp.get_data(as_text=True)
    assert "print-alert-badge" in html
    m = re.search(r'print-alert-badge">(\d+)</span>', html)
    assert m and m.group(1) == "1", f"铃铛角标应为 1，实际 {m.group(1) if m else '无'}"

    # 页面只列打印告警，不出现库存告警
    assert "缺纸" in html
    assert "low_stock" not in html, "库存告警(low_stock)不应出现在打印告警页"
    assert "库存预警物料X" not in html, "库存告警标题不应出现在打印告警页"

    # "全部标为已读"只清打印告警；库存告警保持未读
    resp = client.post("/print_alerts/mark_read", json={"all": True})
    assert resp.status_code == 200
    with app_module.app.app_context():
        remaining = Notification.query.filter(Notification.is_read.is_(False)).count()
        assert remaining == 1, "库存告警不应被打印告警页的'全部标为已读'清除"


# ==================== F1.5：打印告警邮件通道 ====================

def test_push_print_alert_email(client):
    """开关默认关：不发邮件（push_print_alert_email 返回 False）。"""
    import routes.print_alerts as alerts_module
    with app_module.app.app_context():
        n = Notification(type="print_failed", target_id=1,
                         title="打印失败：领料单 A", content="缺纸", is_read=False)
        db.session.add(n)
        db.session.commit()
        alerts_module._email_last_sent_at["ts"] = None
        assert alerts_module.push_print_alert_email(n) is False


def test_email_push_sends_to_admin_when_enabled(client, monkeypatch):
    """开关开启 + admin 有邮箱：向该邮箱发信（send_email 被调用一次）。"""
    import routes.print_alerts as alerts_module
    sent = []

    def _fake_send(to_email, subject, html_content, text_content=None):
        sent.append((to_email, subject))
        return True

    from notifications import notification_manager
    monkeypatch.setattr(notification_manager, "send_email", _fake_send)

    with app_module.app.app_context():
        admin = User.query.filter_by(username="admin").first()
        admin.email = "boss@example.com"
        db.session.commit()

        def _setting_bool(key, default=False):
            return True if key == "print_alert_email_enabled" else default

        def _setting_int(key, default=0):
            return 10

        monkeypatch.setattr(alerts_module, "get_system_setting_bool", _setting_bool)
        monkeypatch.setattr(alerts_module, "get_system_setting_int", _setting_int)

        n = Notification(type="print_pending_timeout", target_id=7,
                         title="打印任务滞留：领料单 B", content="超时未认领", is_read=False)
        db.session.add(n)
        db.session.commit()
        alerts_module._email_last_sent_at["ts"] = None

        assert alerts_module.push_print_alert_email(n) is True
        assert sent and sent[0][0] == "boss@example.com"
        assert "打印" in sent[0][1]


def test_email_push_rate_limited(client, monkeypatch):
    """限流：10 分钟窗口内第二条不再发。"""
    import routes.print_alerts as alerts_module
    sent = []
    monkeypatch.setattr(
        __import__("notifications", fromlist=["notification_manager"]).notification_manager,
        "send_email",
        lambda *a, **k: (sent.append(a[0]), True)[1],
    )
    with app_module.app.app_context():
        User.query.filter_by(username="admin").first().email = "boss@example.com"
        db.session.commit()
        monkeypatch.setattr(alerts_module, "get_system_setting_bool", lambda k, d=False: True)
        monkeypatch.setattr(alerts_module, "get_system_setting_int", lambda k, d=0: 10)
        alerts_module._email_last_sent_at["ts"] = None
        n1 = Notification(type="print_failed", target_id=11, title="告警1", content="c", is_read=False)
        n2 = Notification(type="print_failed", target_id=12, title="告警2", content="c", is_read=False)
        db.session.add_all([n1, n2])
        db.session.commit()
        assert alerts_module.push_print_alert_email(n1) is True
        assert alerts_module.push_print_alert_email(n2) is False, "限流窗口内不应重复发信"
        assert len(sent) == 1


def test_email_push_no_recipient_returns_false(client, monkeypatch):
    """无任何带邮箱的 admin：不发且不抛异常。"""
    import routes.print_alerts as alerts_module
    with app_module.app.app_context():
        monkeypatch.setattr(alerts_module, "get_system_setting_bool", lambda k, d=False: True)
        monkeypatch.setattr(alerts_module, "get_system_setting_int", lambda k, d=0: 10)
        alerts_module._email_last_sent_at["ts"] = None
        n = Notification(type="print_failed", target_id=99, title="x", content="y", is_read=False)
        db.session.add(n)
        db.session.commit()
        assert alerts_module.push_print_alert_email(n) is False


def test_create_alert_email_exception_does_not_block(client, monkeypatch):
    """邮件推送抛异常不阻断告警落库（与微信通道同哲学）。"""
    import routes.print_alerts as alerts_module

    def _boom(notification):
        raise RuntimeError("smtp exploded")

    monkeypatch.setattr(alerts_module, "push_print_alert_email", _boom)
    with app_module.app.app_context():
        before = Notification.query.count()
        alerts_module.create_print_alert("print_failed", 55, "标题", "内容")
        assert Notification.query.count() == before + 1, "邮件异常不应阻断告警落库"
