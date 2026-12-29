"""实际巡检入库后，首页只向管理员展示最近一次未恢复的告警。"""
from datetime import datetime, timedelta
import shutil
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from models.core import Notification
from tests.test_project_equipment_http import receipt_case, w


@pytest.fixture
def four(receipt_case):
    client, state = receipt_case
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        second = w.User(username='s4-stock', role='warehouse', password_hash='unused',
                        must_change_password=False)
        more = [w.Warehouse(name=name, code='S4'+str(i), status='active')
                for i, name in enumerate(['乙仓', '丙仓', '丁仓'])]
        w.db.session.add_all([second, *more])
        w.db.session.commit()
        ids = [state['warehouse_id'], *(wh.id for wh in more)]
        assert w.Warehouse.query.count() == 4
        uid = second.id
    other = w.app.test_client()
    with other.session_transaction() as s:
        s['_user_id'] = str(uid)
        s['_fresh'] = True
    return client, other, ids


def test_low_disk_admin_recovery(four, monkeypatch):
    import backup_scheduler
    from notifications import notification_manager
    from services.operations_readiness import MESSAGES
    admin, other, _ = four
    expected = '磁盘可用空间低于 100 字节，请核对剩余容量'
    monkeypatch.setattr(backup_scheduler, 'get_daily_backup_status', lambda: {'state':'success'})

    def inspect(free):
        with monkeypatch.context() as m, w.app.app_context():
            m.setattr(shutil, 'disk_usage', lambda path: SimpleNamespace(free=free))
            result = notification_manager.check_operations_readiness(minimum_free_bytes=100)
            assert result['issues'] == (['space_low'] if free < 100 else [])
            note = Notification.query.filter_by(
                type='operations_readiness', target_id=int(datetime.now().strftime('%Y%m%d'))).one()
            assert note.is_read == (free >= 100)
            if free < 100:
                assert note.content == expected
            return note.id

    def visible(client):
        page = client.get('/')
        assert page.status_code == 200
        dom = BeautifulSoup(page.data, 'html.parser')
        text = dom.get_text(strip=True)
        assert MESSAGES['space_low'] not in text
        count = text.count(expected)
        banners = [n for n in dom.select('[role="alert"]') if expected in n.get_text()]
        assert len(banners) == count
        if count:
            assert dom.select_one('#operationsReadinessIndicator')
        return count

    # 昨日告警保留历史，今日恢复时不能再捞出昨日的未读记录。
    with w.app.app_context():
        yesterday = datetime.now() - timedelta(days=1)
        w.db.session.add(Notification(type='operations_readiness',
                                      target_id=int(yesterday.strftime('%Y%m%d')),
                                      created_at=yesterday, title='昨日巡检',
                                      content=MESSAGES['space_low'], is_read=False))
        w.db.session.commit()
    key = inspect(99)
    assert inspect(99) == key
    assert visible(other) == 0
    assert visible(admin) == 1
    assert admin.post('/print_alerts/mark_read', json={'all': True}).status_code == 200
    assert visible(admin) == 1
    assert inspect(100) == inspect(101) == key
    assert visible(admin) == 0
    assert inspect(98) == key
    assert visible(admin) == 1
