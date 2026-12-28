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


def _sheet(response):
    from io import BytesIO
    from openpyxl import load_workbook
    assert response.status_code == 200
    assert 'attachment' in response.headers['Content-Disposition']
    book = load_workbook(BytesIO(response.data), read_only=True, data_only=True)
    try:
        header, row = list(book.active.values)
        assert len(set(header)) == len(header)
        return dict(zip(header, row, strict=True))
    finally:
        book.close()


def _denied(response):
    assert response.status_code == 403
    assert 'Content-Disposition' not in response.headers
    assert response.is_json and set(response.json) == {'status', 'msg'}
    assert response.json['status'] == 'error' and '权限' in response.json['msg']
    for marker in ('S1-', 'MAT-B1', '模拟员工', '审计一仓', '审计供应商甲'):
        assert marker not in response.json['msg']


@pytest.mark.parametrize('enabled', [False, True])
def test_audit95_authorized_workbook_contents(batch1_env, enabled):
    from models import (
        AdjustmentOrder, AdjustmentOrderItem, Employee, Material, Supplier, Warehouse,
        SubcontractIssue, SubcontractIssueItem, SubcontractReceive, SubcontractReceiveItem,
    )
    wms = batch1_env['wms']
    with wms.app.app_context():
        db = wms.db
        wms.set_system_setting('price_dimension_enabled', str(int(enabled)))
        wms.set_system_setting('location_management_enabled', '0')
        wh = Warehouse.query.one()
        wh_id = wh.id
        for n in range(2, 5):
            db.session.add(Warehouse(code=f'S1-W{n}', name=f'审计{n}仓', status='active'))
        mat = Material.query.filter_by(code='MAT-B1').one()
        supplier = Supplier.query.one()
        emp = Employee(code='S1-E', name='模拟员工', phone='S1-TEL', position='合成岗位')
        issue = SubcontractIssue(issue_no='S1-I', warehouse=wh.name, supplier=supplier)
        issue.items.append(SubcontractIssueItem(material=mat, quantity=7))
        receipt = SubcontractReceive(receive_no='S1-R', warehouse=wh.name, supplier=supplier)
        receipt.items.append(SubcontractReceiveItem(
            material=mat, quantity=3, scrap_quantity=1, price=17.25, amount=51.75))
        for number, name in [('S1-A', wh.name), ('S1-B', '审计2仓')]:
            adj = AdjustmentOrder(adjustment_no=number, warehouse=name, adjustment_type='surplus')
            adj.items.append(AdjustmentOrderItem(material=mat, quantity=6))
            db.session.add(adj)
        db.session.add_all([emp, issue, receipt])
        db.session.commit()
        emp_id = emp.id

    for role, uid in batch1_env['users'].items():
        client = wms.app.test_client()
        _login_session(client, uid)
        headers = {'X-Requested-With': 'XMLHttpRequest'}
        detail = client.get(f'/employee/{emp_id}', headers=headers)
        download = client.get('/employee/export', headers=headers)
        if role != 'admin':
            _denied(detail)
            _denied(download)
        else:
            assert detail.json['employee']['code'] == 'S1-E'
            assert detail.json['employee']['phone'] == 'S1-TEL'
            assert _sheet(download) == {
                '员工编码': 'S1-E', '姓名': '模拟员工', '职位': '合成岗位', '电话': 'S1-TEL',
                '部门编码': None, '部门名称': None,
            }
        for path, key, number, qty in (
            ('adjustment', '单据编号', 'S1-A', 6),
            ('subcontract_issue', '发料单号', 'S1-I', 7),
            ('subcontract/issue', '发料单号', 'S1-I', 7),
            ('subcontract_receive', '入库单号', 'S1-R', 3),
            ('subcontract/receive', '入库单号', 'S1-R', 3),
        ):
            reply = client.get(f'/{path}/export?warehouse_id={wh_id}', headers=headers)
            if role in ('viewer', 'user'):
                _denied(reply)
                continue
            row = _sheet(reply)
            assert (row[key], row['仓库'], row['物料编码'], row['物料名称'], row['单位']) == (
                number, '审计一仓', 'MAT-B1', '审计主料', '个')
            if number == 'S1-R':
                assert (row['收货数量'], row['报废数量']) == (qty, 1)
                if enabled:
                    assert (row['单位加工费'], row['加工费金额']) == (17.25, 51.75)
                else:
                    assert not {'单位加工费', '加工费金额'}.intersection(row)
                    assert not {17.25, 51.75}.intersection(row.values())
            else:
                assert row['数量'] == qty


@pytest.mark.parametrize('surface', ['list', 'picker'])
def test_employee_phone_only_for_admin_without_losing_selection(batch1_env, surface):
    from models import Employee
    wms = batch1_env['wms']
    with wms.app.app_context():
        wms.db.session.add(Employee(code='S1-E', name='模拟员工', phone='S1-TEL'))
        wms.db.session.commit()
    exposed = []
    for role, uid in batch1_env['users'].items():
        client = wms.app.test_client()
        _login_session(client, uid)
        if surface == 'list':
            page = client.get('/employee')
            assert page.status_code == 200 and b'S1-E' in page.data
            visible = b'S1-TEL' in page.data
            match = b'S1-E' in client.get('/employee?search=S1-TEL').data
        else:
            for term in ('', '模拟员工', 'S1-E'):
                result = client.get('/employee/api/search', query_string={'q': term}).json
                assert [row['code'] for row in result['data']] == ['S1-E']
                assert result['data'][0]['name'] == '模拟员工'
                assert result['data'][0].get('phone') in ('', 'S1-TEL', None)
                if bool(result['data'][0].get('phone')) != (role == 'admin'):
                    exposed.append((role, term))
            visible = result['data'][0].get('phone') == 'S1-TEL'
            match = client.get('/employee/api/search?q=S1-TEL').json['total'] == 1
        if (visible, match) != (role == 'admin', role == 'admin'):
            exposed.append((role, visible, match))
    assert exposed == []
