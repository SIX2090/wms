# -*- coding: utf-8 -*-
"""95分达标整改批次1回归：员工敏感信息越权、漏网业务导出、翻单跨仓隔离及关价采购卡片一致性。"""
from __future__ import annotations

from datetime import date

import pytest

from tests.test_audit_batch1_auth_price_export_20261222 import batch1_env, _login_session


def test_employee_detail_and_export_restricted_to_admin(batch1_env):
    """D09-14：仅 admin 可导出全员通讯录及读取单条员工详情 JSON，其他角色返回 403。"""
    wms = batch1_env['wms']
    from models import Employee

    with wms.app.app_context():
        emp = Employee(code='EMP-AUD-1', name='审计员工甲', position='工程师', phone='13900001111')
        wms.db.session.add(emp)
        wms.db.session.commit()
        emp_id = emp.id

    xhr = {'X-Requested-With': 'XMLHttpRequest'}
    for role in ('warehouse', 'purchase', 'sales', 'production', 'finance', 'viewer', 'user'):
        client = wms.app.test_client()
        _login_session(client, batch1_env['users'][role])
        assert client.get('/employee/export', headers=xhr).status_code == 403, role
        assert client.get(f'/employee/{emp_id}', headers=xhr).status_code == 403, role

    admin_client = wms.app.test_client()
    _login_session(admin_client, batch1_env['users']['admin'])
    assert admin_client.get('/employee/export', headers=xhr).status_code == 200
    r_detail = admin_client.get(f'/employee/{emp_id}', headers=xhr)
    assert r_detail.status_code == 200
    assert r_detail.get_json()['employee']['phone'] == '13900001111'


@pytest.mark.parametrize('role', ['viewer', 'user'])
@pytest.mark.parametrize('path', [
    '/subcontract/issue/export',
    '/subcontract_issue/export',
    '/subcontract/receive/export',
    '/subcontract_receive/export',
    '/adjustment/export',
    '/check/export',
    '/check/1/export',
    '/requisition/export',
    '/requisition/1/export',
    '/transfer/export',
    '/transfer/1/export',
    '/opening_stock/export',
    '/opening_stock/progress/export',
    '/contract/export',
    '/contract/1/project-bom/export',
    '/purchase_order/1/export',
])
def test_low_priv_blocked_from_all_inventory_and_subcontract_exports(batch1_env, role, path):
    """D09-14/D09-20：低权限 user/viewer 禁止访问全部委外收发与库存单据批量/单张导出接口。"""
    wms = batch1_env['wms']
    client = wms.app.test_client()
    _login_session(client, batch1_env['users'][role])
    resp = client.get(path, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert resp.status_code == 403, (role, path, resp.status_code)


def test_document_navigation_enforces_current_warehouse_without_nav_scope(batch1_env):
    """D09-06：传入 current_id 且未传 nav_list/warehouse_id/nav_q 时，默认锁定当前单据仓库不跨仓翻单。"""
    wms = batch1_env['wms']
    from models import InOrder, Warehouse

    with wms.app.app_context():
        wh2 = Warehouse(code='WH-B1-2', name='审计二仓', status='active', is_default=False)
        wms.db.session.add(wh2)
        wms.db.session.flush()
        o1 = InOrder(
            order_no='RK-NAV-WH1', date=date.today(), business_type='采购入库',
            warehouse='审计一仓', status='completed', operator_id=batch1_env['users']['warehouse'],
        )
        o2 = InOrder(
            order_no='RK-NAV-WH2', date=date.today(), business_type='采购入库',
            warehouse='审计二仓', status='completed', operator_id=batch1_env['users']['warehouse'],
        )
        wms.db.session.add_all([o1, o2])
        wms.db.session.commit()
        o1_id, o2_id = o1.id, o2.id

    client = wms.app.test_client()
    _login_session(client, batch1_env['users']['warehouse'])
    resp = client.get(f'/api/document_navigation/in_order?current_id={o1_id}&nav_scope=1')
    assert resp.status_code == 200
    data = resp.get_json()
    ids = {row['id'] for row in data['list']}
    assert o1_id in ids
    assert o2_id not in ids
    # 显式传入非法仓库 ID 拒绝，避免跨仓读取
    bad_wh = client.get(f'/api/document_navigation/in_order?warehouse_id=99999')
    assert bad_wh.status_code == 400
    # 跨岗位（sales）访问采购订单导航返回 403
    sales_client = wms.app.test_client()
    _login_session(sales_client, batch1_env['users']['sales'])
    assert sales_client.get('/api/document_navigation/purchase_order').status_code == 403


def test_purchase_report_hides_price_analysis_card_when_price_disabled(batch1_env):
    """D09-07：关价时采购报表汇总导航页不渲染「采购价格分析表」入口卡片。"""
    wms = batch1_env['wms']
    client = wms.app.test_client()
    _login_session(client, batch1_env['users']['warehouse'])

    with wms.app.app_context():
        wms.set_system_setting('price_dimension_enabled', '1')
        wms.db.session.commit()
    assert '采购价格分析表' in client.get('/purchase_report').get_data(as_text=True)

    with wms.app.app_context():
        wms.set_system_setting('price_dimension_enabled', '0')
        wms.db.session.commit()
    assert '采购价格分析表' not in client.get('/purchase_report').get_data(as_text=True)
