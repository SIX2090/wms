# -*- coding: utf-8 -*-
"""深度体检第 4 批回归：采购申请防自审、6 张基础资料表并发版本锁、模板编辑器空/错版本号拦截。"""
import io
import os
import openpyxl
import pytest
from werkzeug.security import generate_password_hash

import app as w
from utils import (
    check_master_edit_revision,
    check_purchase_request_self_approval,
    compute_master_edit_revision,
)


def _xlsx_bytes(text='模板内容'):
    wb = openpyxl.Workbook()
    wb.active['A1'] = text
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@pytest.fixture
def b4_env():
    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    created_files = []
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        pw = generate_password_hash('Test@12345')
        u_admin = w.User(username='admin', role='admin', status='normal', password_hash=pw)
        u_p1 = w.User(username='purch1', role='purchase', status='normal', password_hash=pw)
        u_p2 = w.User(username='purch2', role='purchase', status='normal', password_hash=pw)
        u_wh = w.User(username='wh1', role='warehouse', status='normal', password_hash=pw)
        unit = w.Unit(code='PCS', name='个')
        wh = w.Warehouse(code='WH01', name='主仓', status='active', is_default=True)
        cust = w.Customer(code='C001', name='客户一')
        sup = w.Supplier(code='S001', name='供应商一')
        dept = w.Department(code='D001', name='生产部', status='active')
        contract = w.Contract(contract_no='HT001', project_name='工程一', status='active')
        cat = w.MaterialCategory(code='CAT01', name='分类一')
        w.db.session.add_all([u_admin, u_p1, u_p2, u_wh, unit, wh, cust, sup, dept, contract, cat])
        w.db.session.flush()
        mat = w.Material(code='M001', name='原料一', spec='S1', unit_id=unit.id, price=10.0, stock=10.0, status='active')
        w.db.session.add(mat)
        w.db.session.commit()
        ids = {
            'wh_id': wh.id, 'cust_id': cust.id, 'sup_id': sup.id,
            'dept_id': dept.id, 'contract_id': contract.id, 'cat_id': cat.id,
            'mat_id': mat.id, 'p1_id': u_p1.id,
        }

    def login_as(username):
        c = w.app.test_client()
        r = c.post('/login', data={'username': username, 'password': 'Test@12345'})
        assert r.status_code == 302
        return c

    yield login_as, ids
    with w.app.app_context():
        for tpl in w.InOrderPrintTemplate.query.all():
            p = (tpl.excel_template_path or '').lstrip('/')
            if p.startswith('static/'):
                fp = os.path.join(w.app.static_folder, p[len('static/'):])
                if os.path.isfile(fp):
                    created_files.append(fp)
        w.db.session.remove()
        w.db.drop_all()
    for fp in created_files:
        try:
            os.remove(fp)
        except OSError:
            pass


def test_compute_master_edit_revision(b4_env):
    """A9：compute_master_edit_revision 变更前后指纹不同。"""
    _, ids = b4_env
    with w.app.app_context():
        cust = w.db.session.get(w.Customer, ids['cust_id'])
        rev1 = compute_master_edit_revision(cust, ('id', 'code', 'name'))
        cust.name = '客户改名'
        rev2 = compute_master_edit_revision(cust, ('id', 'code', 'name'))
        assert rev1 != rev2


def test_check_master_edit_revision(b4_env):
    """A9：check_master_edit_revision 拦截旧版本和空版本，放行匹配版本。"""
    _, ids = b4_env
    with w.app.app_context():
        cust = w.db.session.get(w.Customer, ids['cust_id'])
        rev_ok = compute_master_edit_revision(cust, ('id', 'code', 'name'))
        with w.app.test_request_context('/customer/1/edit', method='POST', data={'edit_revision': 'stale'}):
            ok, err = check_master_edit_revision(cust, ('id', 'code', 'name'))
            assert ok is False and '版本' in err
        with w.app.test_request_context('/customer/1/edit', method='POST', data={'edit_revision': ''}):
            ok, err = check_master_edit_revision(cust, ('id', 'code', 'name'))
            assert ok is False and err
        with w.app.test_request_context('/customer/1/edit', method='POST', data={'edit_revision': rev_ok}):
            ok, err = check_master_edit_revision(cust, ('id', 'code', 'name'))
            assert ok is True and err is None


def test_check_purchase_request_self_approval(b4_env):
    """A9：check_purchase_request_self_approval 审批流开启时拦截本人自审，放行管理员与同事。"""
    _, _ = b4_env
    with w.app.app_context():
        w.set_system_setting('approval_flow_enabled', '1')
        w.db.session.commit()
        p1 = w.User.query.filter_by(username='purch1').first()
        p2 = w.User.query.filter_by(username='purch2').first()
        admin = w.User.query.filter_by(username='admin').first()
        fake_pr = type('PR', (), {'operator_id': p1.id})()
        ok_self, err_self = check_purchase_request_self_approval(fake_pr, p1)
        assert ok_self is False and '不能审批自己' in err_self
        assert check_purchase_request_self_approval(fake_pr, p2)[0] is True
        assert check_purchase_request_self_approval(fake_pr, admin)[0] is True


def test_purchase_request_self_approval_blocked_when_flow_enabled(b4_env):
    """P1-4：开启 approval_flow_enabled 后，采购员不能审批/驳回自己提交的请购单；另一同事或管理员可正常审批。"""
    login_as, ids = b4_env
    with w.app.app_context():
        w.set_system_setting('approval_flow_enabled', '1')
        w.db.session.commit()

    c_p1 = login_as('purch1')
    r_add = c_p1.post('/purchase_request/add', json={
        'items': [{'material_id': ids['mat_id'], 'quantity': 5, 'estimated_price': 10}],
    })
    assert r_add.status_code == 200
    pr_id = r_add.json['id']

    # 自审（详情页入口 + 审批中心入口）均 403
    assert c_p1.post(f'/purchase_request/{pr_id}/approve', headers={'X-Requested-With': 'XMLHttpRequest'}).status_code == 403
    assert c_p1.post(f'/purchase_request/{pr_id}/reject', json={'remark': 'x'}).status_code == 403
    assert c_p1.post(f'/approval/{pr_id}/approve', headers={'X-Requested-With': 'XMLHttpRequest'}).status_code == 403
    assert c_p1.post(f'/approval/{pr_id}/reject', json={'remark': 'x'}).status_code == 403

    # 另一采购同事可正常审批通过
    c_p2 = login_as('purch2')
    r_ok = c_p2.post(f'/purchase_request/{pr_id}/approve', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r_ok.status_code == 200

    # 本人反审同样被拒，管理员可反审
    assert c_p1.post(f'/purchase_request/{pr_id}/revert', headers={'X-Requested-With': 'XMLHttpRequest'}).status_code == 403
    c_admin = login_as('admin')
    assert c_admin.post(f'/purchase_request/{pr_id}/revert', headers={'X-Requested-With': 'XMLHttpRequest'}).status_code == 200


def test_six_master_data_tables_reject_stale_edit_revision_with_409(b4_env):
    """P2-1：仓库、客户、供应商、部门、合同、分类 6 张基础资料表双人并发编辑旧版本号必须返回 409。"""
    login_as, ids = b4_env
    c = login_as('wh1')

    cases = [
        ('warehouse', f"/warehouse/{ids['wh_id']}", f"/warehouse/{ids['wh_id']}/edit",
         {'code': 'WH01', 'name': '主仓A', 'status': 'active'}, {'code': 'WH01', 'name': '主仓B', 'status': 'active'}),
        ('customer', f"/customer/{ids['cust_id']}", f"/customer/{ids['cust_id']}/edit",
         {'code': 'C001', 'name': '客户A'}, {'code': 'C001', 'name': '客户B'}),
        ('supplier', f"/supplier/{ids['sup_id']}", f"/supplier/{ids['sup_id']}/edit",
         {'code': 'S001', 'name': '供应商A'}, {'code': 'S001', 'name': '供应商B'}),
        ('department', f"/department/{ids['dept_id']}", f"/department/{ids['dept_id']}/edit",
         {'code': 'D001', 'name': '部门A', 'status': 'active'}, {'code': 'D001', 'name': '部门B', 'status': 'active'}),
        ('contract', f"/contract/{ids['contract_id']}", f"/contract/{ids['contract_id']}/edit",
         {'contract_no': 'HT001', 'project_name': '工程A', 'status': 'active'}, {'contract_no': 'HT001', 'project_name': '工程B', 'status': 'active'}),
        ('category', f"/category/{ids['cat_id']}", f"/category/edit/{ids['cat_id']}",
         {'code': 'CAT01', 'name': '分类A'}, {'code': 'CAT01', 'name': '分类B'}),
    ]

    for key, get_url, post_url, payload1, payload2 in cases:
        r_get = c.get(get_url)
        assert r_get.status_code == 200, key
        rev1 = r_get.json[key]['edit_revision']
        assert rev1, f'{key} missing edit_revision'

        # 第 1 人带正确版本保存成功
        d1 = dict(payload1, edit_revision=rev1)
        r1 = c.post(post_url, data=d1, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert r1.status_code == 200, f'{key} edit1 failed: {r1.status_code} {r1.get_data(as_text=True)}'

        # 第 2 人持旧版本号提交必须 409
        d2 = dict(payload2, edit_revision=rev1)
        r2 = c.post(post_url, data=d2, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert r2.status_code == 409, f'{key} stale edit expected 409, got {r2.status_code}'

        # 显式传空版本号同样 409
        d_empty = dict(payload2, edit_revision='')
        r_empty = c.post(post_url, data=d_empty, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert r_empty.status_code == 409, f'{key} empty revision expected 409'


def test_print_template_grid_write_rejects_empty_or_stale_expected_revision(b4_env):
    """P2-1：模板在线编辑显式传空 expected_revision 或旧版本号均必须返回 409。"""
    login_as, _ = b4_env
    c = login_as('wh1')
    r_add = c.post('/in_order_print_template/add', data={
        'name': '并发测试模板', 'is_default': '0',
        'excel_file': (_xlsx_bytes('V1'), 'v1.xlsx'),
    }, content_type='multipart/form-data')
    assert r_add.status_code == 200
    tid = r_add.json['id']

    r_read = c.get(f'/in_order_print_template/{tid}/grid')
    assert r_read.status_code == 200
    sheets = r_read.json['sheets']

    r_empty = c.post(f'/in_order_print_template/{tid}/grid', json={
        'expected_revision': '', 'sheets': sheets,
    })
    assert r_empty.status_code == 409

    r_stale = c.post(f'/in_order_print_template/{tid}/grid', json={
        'expected_revision': 'stale-rev-token', 'sheets': sheets,
    })
    assert r_stale.status_code == 409
