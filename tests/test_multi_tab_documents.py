"""全系统单据多标签打开机制与跨日期查找范围权限回归测试。"""
from datetime import date
from pathlib import Path
import shutil
import subprocess

import pytest
import app as wms
from app import db

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')


@pytest.mark.skipif(NODE is None, reason='Node.js required for actual workspace scripts')
def test_frontend_multi_tab_documents_runtime():
    result = subprocess.run(
        [NODE, str(ROOT / 'tests/frontend_multi_tab_documents.cjs')],
        capture_output=True, text=True, encoding='utf-8', timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def nav_scope_fixture(monkeypatch):
    monkeypatch.setitem(wms.app.config, 'TESTING', True)
    monkeypatch.setitem(wms.app.config, 'WTF_CSRF_ENABLED', False)
    with wms.app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        wh1 = wms.Warehouse(code='WH-A', name='主仓甲', status='active', is_default=True)
        wh2 = wms.Warehouse(code='WH-B', name='分仓乙', status='active')
        unit = wms.Unit(code='U1', name='个')
        dept = wms.Department(code='D1', name='生产一部')
        users = {
            'admin': wms.User(username='mt_admin', role='admin', password_hash='x', must_change_password=False),
            'warehouse': wms.User(username='mt_wh', role='warehouse', password_hash='x', must_change_password=False),
            'finance': wms.User(username='mt_fin', role='finance', password_hash='x', must_change_password=False),
            'viewer': wms.User(username='mt_view', role='viewer', password_hash='x', must_change_password=False),
        }
        db.session.add_all([wh1, wh2, unit, dept, *users.values()])
        db.session.flush()
        mat = wms.Material(code='MT-001', name='测试轴承', unit_id=unit.id, stock=100, price=10)
        db.session.add(mat)
        db.session.flush()
        # 10月21日 主仓甲 领料单 A
        req_a = wms.OutOrder(
            order_no='CK-20261021-001', date=date(2026, 10, 21), business_type='领料单',
            warehouse=wh1.name, department_id=dept.id, status='completed',
        )
        # 10月22日 主仓甲 领料单 B
        req_b = wms.OutOrder(
            order_no='CK-20261022-001', date=date(2026, 10, 22), business_type='领料单',
            warehouse=wh1.name, department_id=dept.id, status='completed',
        )
        # 10月22日 分仓乙 领料单 C（跨仓库，用于验证扩大查询范围仍守仓库边界）
        req_wh2 = wms.OutOrder(
            order_no='CK-20261022-WH2', date=date(2026, 10, 22), business_type='领料单',
            warehouse=wh2.name, department_id=dept.id, status='completed',
        )
        # 10月22日 主仓甲 销售出库 D（跨业务类型，用于验证扩大查询范围仍守业务类型边界）
        sale_d = wms.OutOrder(
            order_no='XS-20261022-001', date=date(2026, 10, 22), business_type='销售出库',
            warehouse=wh1.name, customer='测试客户', status='completed',
        )
        db.session.add_all([req_a, req_b, req_wh2, sale_d])
        db.session.commit()
        ids = {
            'wh1': wh1.id, 'wh2': wh2.id,
            'req_a': req_a.id, 'req_b': req_b.id, 'req_wh2': req_wh2.id, 'sale_d': sale_d.id,
            'users': {k: u.id for k, u in users.items()},
        }
    def make_client(role):
        client = wms.app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'] = str(ids['users'][role])
            sess['_fresh'] = True
        return client
    yield make_client, ids
    with wms.app.app_context():
        db.session.remove()


def test_cross_date_broaden_scope_respects_warehouse_business_and_role_guards(nav_scope_fixture):
    make_client, ids = nav_scope_fixture
    client = make_client('warehouse')

    # 1. 原列表日期筛选（仅10月21日）下查 10月22日 B 单：返回 0 条
    narrow = client.get('/api/document_navigation/out_order', query_string={
        'nav_list': '1', 'type': 'requisition', 'warehouse_id': ids['wh1'],
        'date_start': '2026-10-21', 'date_end': '2026-10-21',
        'current_id': ids['req_a'], 'nav_q': 'CK-20261022-001',
    })
    assert narrow.status_code == 200
    assert narrow.json['status'] == 'success'
    assert narrow.json['list'] == []

    # 2. 扩大查询范围（清除日期/原列表筛选，保留 nav_scope=1 + business_type=领料单 + warehouse_id=主仓甲）
    broad = client.get('/api/document_navigation/out_order', query_string={
        'nav_scope': '1', 'business_type': '领料单', 'warehouse_id': ids['wh1'],
        'current_id': ids['req_a'], 'nav_q': 'CK-20261022-001',
    })
    assert broad.status_code == 200
    assert [row['id'] for row in broad.json['list']] == [ids['req_b']]

    # 3. 扩大范围不得突破仓库边界（分仓乙的领料单不会出现在主仓甲范围）
    other_wh = client.get('/api/document_navigation/out_order', query_string={
        'nav_scope': '1', 'business_type': '领料单', 'warehouse_id': ids['wh1'],
        'current_id': ids['req_a'], 'nav_q': 'CK-20261022-WH2',
    })
    assert other_wh.status_code == 200
    assert other_wh.json['list'] == []

    # 4. 扩大范围不得突破业务类型边界（主仓甲的销售出库不会出现在领料单范围）
    other_type = client.get('/api/document_navigation/out_order', query_string={
        'nav_scope': '1', 'business_type': '领料单', 'warehouse_id': ids['wh1'],
        'current_id': ids['req_a'], 'nav_q': 'XS-20261022-001',
    })
    assert other_type.status_code == 200
    assert other_type.json['list'] == []

    # 5. 无权角色（viewer）仍被后端拒绝 403，绝不突破角色权限
    viewer = make_client('viewer')
    denied = viewer.get('/api/document_navigation/out_order', query_string={
        'nav_scope': '1', 'business_type': '领料单', 'warehouse_id': ids['wh1'],
    })
    assert denied.status_code == 403
