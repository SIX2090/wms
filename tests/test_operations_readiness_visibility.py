"""每日巡检的管理员可见性。磁盘和备份均使用合成状态，不发外部通知。"""
from datetime import datetime, timedelta
import shutil
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from tests.test_web_document_idempotency import receipt_case, w


@pytest.fixture
def readiness(receipt_case, monkeypatch):
    import backup_scheduler
    from models.core import Notification
    from notifications import notification_manager

    client, _ = receipt_case
    with w.app.app_context():
        assert str(w.db.engine.url) == "sqlite:///:memory:"
    sample = {"backup": "success", "free": 512 * 1024**2}
    monkeypatch.setattr(backup_scheduler, "get_daily_backup_status", lambda: {"state": sample["backup"]})
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=sample["free"]))

    def inspect(free, backup="success", **options):
        sample.update(free=free, backup=backup)
        with w.app.app_context():
            key = int(datetime.now().strftime("%Y%m%d"))
            query = Notification.query.filter_by(type="operations_readiness")
            previous = {n.id: (n.target_id, n.content, n.is_read, n.created_at)
                        for n in query.filter(Notification.target_id != key).all()}
            result = notification_manager.check_operations_readiness(**options)
            rows = query.filter_by(target_id=key).all()
            assert len(rows) == 1
            assert query.count() == len(previous) + 1
            assert previous == {n.id: (n.target_id, n.content, n.is_read, n.created_at)
                                for n in query.filter(Notification.target_id != key).all()}
            assert rows[0].is_read == (not result["issues"])
            return result, rows[0].id

    return client, inspect


def _page(client, path="/print_alerts"):
    response = client.get(path)
    assert response.status_code == 200
    return BeautifulSoup(response.data, "html.parser")


def test_low_space_is_visible_until_a_successful_check(readiness):
    client, inspect = readiness
    minimum = 512 * 1024**2
    for free in (minimum + 1, minimum):
        result, index = inspect(free)
        assert not result["issues"]
        assert not _page(client, "/").select_one("#operationsReadinessIndicator")
    for _ in range(2):
        result, current = inspect(minimum - 1)
        assert result["issues"] == ["space_low"] and current == index
        home = _page(client, "/")
        link = home.select_one('a[href="/print_alerts"]')
        assert link and link.select_one("#operationsReadinessIndicator")
        assert "巡检" in link.get("aria-label", "")
        assert link.select_one(".print-alert-badge") is None
        for path in (link["href"], "/print_alerts?all=1", "/print_alerts?embedded=1"):
            box = _page(client, path).select_one("#operationsReadiness")
            assert box and box.get("role") == "alert"
            for word in ("磁盘", "可用空间", "512 MiB", "核对", datetime.now().strftime("%Y-%m-%d")):
                assert word in box.get_text()
    _, after = inspect(minimum)
    assert after == index
    assert not _page(client, "/").select_one("#operationsReadinessIndicator")
    ok = _page(client).select_one("#operationsReadiness")
    assert ok and "正常" in ok.get_text() and ok.get("role") != "alert"
    assert "低于" not in ok.get_text()


def test_print_read_actions_never_clear_operations_alerts(readiness):
    from models.core import Notification

    client, inspect = readiness
    _, key = inspect(512 * 1024**2, backup="failure")
    with w.app.app_context():
        w.db.session.add(Notification(type="print_failed", target_id=3,
                                      title="合成打印故障", content="缺纸", is_read=False))
        w.db.session.commit()
    home = _page(client, "/")
    assert home.select_one(".print-alert-badge").get_text(strip=True) == "1"
    assert home.select_one("#operationsReadinessIndicator")
    assert "备份失败" in _page(client).select_one("#operationsReadiness").get_text()
    assert "512 MiB" not in _page(client).select_one("#operationsReadiness").get_text()
    for body in ({"ids": [key]}, {"all": True}):
        response = client.post("/print_alerts/mark_read", json=body)
        assert response.status_code == 200
        with w.app.app_context():
            assert not w.db.session.get(Notification, key).is_read
        assert _page(client).select_one("#operationsReadinessIndicator")
    assert not _page(client).select_one(".print-alert-badge")


def test_previous_day_warning_does_not_override_latest_status(readiness):
    from models.core import Notification

    client, inspect = readiness
    _, key = inspect(512 * 1024**2)
    with w.app.app_context():
        yesterday = datetime.now() - timedelta(days=1)
        w.db.session.add(Notification(type="operations_readiness", target_id=int(yesterday.strftime("%Y%m%d")),
                                      title="旧异常", content="昨日故障", created_at=yesterday, is_read=False))
        w.db.session.commit()
    page = _page(client)
    assert not page.select_one("#operationsReadinessIndicator")
    assert "正常" in page.select_one("#operationsReadiness").get_text()
    assert "昨日故障" not in page.get_text()
    _, same = inspect(10, backup="stale")
    assert same == key
    note = _page(client).select_one("#operationsReadiness").get_text()
    assert "空间" in note and "备份" in note


@pytest.mark.parametrize("role", ["warehouse", "sales", "production", "finance"])
def test_operations_status_is_admin_only(readiness, role):
    client, inspect = readiness
    inspect(1)
    with w.app.app_context():
        w.User.query.filter_by(username="retry-test").one().role = role
        w.db.session.commit()
    for path in ("/", "/print_alerts", "/print_alerts?all=1"):
        response = client.get(path, headers={"X-Requested-With": "XMLHttpRequest"})
        assert response.status_code in (200, 302, 403)
        assert b"operationsReadiness" not in response.data and b"512 MiB" not in response.data
        if role == "warehouse" and path.startswith("/print_alerts"):
            assert response.status_code == 200
            assert "打印告警" in response.get_data(as_text=True)


def test_readiness_displays_only_the_threshold_used_in_that_inspection(readiness):
    client, inspect = readiness
    assert not _page(client).select_one("#operationsReadiness")
    for threshold, text in ((128 * 1024**2, "128 MiB"), (12345, "12345 字节")):
        result, _ = inspect(threshold - 1, minimum_free_bytes=threshold)
        assert result["issues"] == ["space_low"]
        box = _page(client).select_one("#operationsReadiness")
        assert box.get("role") == "alert" and text in box.get_text()
        assert "512 MiB" not in box.get_text()
        result, _ = inspect(threshold, minimum_free_bytes=threshold)
        assert not result["issues"]
        assert not _page(client, "/").select_one("#operationsReadinessIndicator")
