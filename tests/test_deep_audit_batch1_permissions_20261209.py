# -*- coding: utf-8 -*-
"""深度体检第 1 批回归：采销跨岗越权、打印模板 AUD-021 默认模板绕过与审计补齐。"""
import io
import os
import openpyxl
import pytest
from werkzeug.security import generate_password_hash

import app as w


def _xlsx_bytes(text='测试模板'):
    wb = openpyxl.Workbook()
    wb.active['A1'] = text
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@pytest.fixture
def perm_env():
    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    created_files = []
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        pw = generate_password_hash('Test@12345')
        for role in ('admin', 'warehouse', 'purchase', 'sales', 'viewer', 'finance'):
            w.db.session.add(w.User(username=f'u_{role}', role=role, status='normal', password_hash=pw))
        w.db.session.commit()

    def login_as(role):
        c = w.app.test_client()
        r = c.post('/login', data={'username': f'u_{role}', 'password': 'Test@12345'})
        assert r.status_code == 302
        return c

    yield login_as
    with w.app.app_context():
        for model in (w.InOrderPrintTemplate, w.OutOrderPrintTemplate):
            for tpl in model.query.all():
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


@pytest.mark.parametrize('url', [
    '/sales/add',
    '/sales/import',
    '/sales/1/edit',
    '/sales/1/confirm',
    '/sales/1/cancel',
    '/sales/1/close',
    '/sales/1/reopen',
    '/sales/1/delete',
    '/sales/1/copy',
    '/sales/1/create_outbound',
    '/sales/batch_confirm',
    '/sales/batch_create_outbound',
    '/sales/batch_delete',
    '/sales/create_outbound_from_selection',
    '/import/out_order',
    '/import/in_order',
])
def test_purchase_blocked_from_sales_and_warehouse_batch_imports(perm_env, url):
    """P0-1：采购员禁止调用任何销售订单写接口以及入/出库批量导入。"""
    c = perm_env('purchase')
    resp = c.post(url, json={}, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert resp.status_code == 403, f'purchase unexpectedly allowed on {url}: {resp.status_code} {resp.get_data(as_text=True)}'


def test_sales_and_warehouse_still_allowed_sales_and_import(perm_env):
    """确认收紧 purchase 后，sales 与 warehouse 的正常路由权限不受影响。"""
    c_sales = perm_env('sales')
    r_sales = c_sales.post('/sales/add', json={}, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r_sales.status_code == 400

    c_wh = perm_env('warehouse')
    r_imp = c_wh.post('/import/in_order', data={}, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r_imp.status_code != 403


@pytest.mark.parametrize('role', ['viewer', 'finance'])
@pytest.mark.parametrize('is_default_val', ['0', '1', 'true'])
def test_readonly_cannot_set_default_via_in_out_template_add(perm_env, role, is_default_val):
    """P0-2 & P2-3：只读角色上传入/出库打印模板无论传 is_default=0/1 都不能顶替默认模板，且落审计。"""
    c_wh = perm_env('warehouse')
    r_base = c_wh.post('/in_order_print_template/add', data={
        'name': '官方默认入库模板',
        'is_default': '1',
        'excel_file': (_xlsx_bytes('官方默认'), 'default.xlsx'),
    }, content_type='multipart/form-data')
    assert r_base.status_code == 200 and r_base.json['status'] == 'success'
    base_id = r_base.json['id']

    c_ro = perm_env(role)
    r_ro = c_ro.post('/in_order_print_template/add', data={
        'name': f'{role}自定义模板_{is_default_val}',
        'is_default': is_default_val,
        'excel_file': (_xlsx_bytes('只读上传'), 'ro.xlsx'),
    }, content_type='multipart/form-data')
    assert r_ro.status_code == 200 and r_ro.json['status'] == 'success'
    ro_id = r_ro.json['id']

    with w.app.app_context():
        base_tpl = w.db.session.get(w.InOrderPrintTemplate, base_id)
        ro_tpl = w.db.session.get(w.InOrderPrintTemplate, ro_id)
        assert base_tpl.is_default is True
        assert ro_tpl.is_default is False
        # P2-3：确认写入审计日志
        audit = w.OperationAudit.query.filter_by(operation='create_print_template', target_id=ro_id).first()
        assert audit is not None


def test_warehouse_is_default_zero_string_stays_false(perm_env):
    """is_default='0' 传给 create_print_template 必须解析为 False，而非 bool('0')==True。"""
    c_wh = perm_env('warehouse')
    r = c_wh.post('/out_order_print_template/add', data={
        'name': '非默认出库模板',
        'is_default': '0',
        'excel_file': (_xlsx_bytes('非默认'), 'nondef.xlsx'),
    }, content_type='multipart/form-data')
    assert r.status_code == 200
    with w.app.app_context():
        tpl = w.db.session.get(w.OutOrderPrintTemplate, r.json['id'])
        assert tpl.is_default is False


def test_readonly_cannot_overwrite_default_template_grid_but_can_edit_non_default(perm_env):
    """P0-2：只读角色禁止在线修改全站默认模板，但仍可按 AUD-021 在线编辑非默认模板。"""
    c_wh = perm_env('warehouse')
    r_def = c_wh.post('/in_order_print_template/add', data={
        'name': '默认模板', 'is_default': '1',
        'excel_file': (_xlsx_bytes('默认内容'), 'def.xlsx'),
    }, content_type='multipart/form-data')
    def_id = r_def.json['id']

    r_non = c_wh.post('/in_order_print_template/add', data={
        'name': '非默认模板', 'is_default': '0',
        'excel_file': (_xlsx_bytes('普通内容'), 'non.xlsx'),
    }, content_type='multipart/form-data')
    non_id = r_non.json['id']

    c_viewer = perm_env('viewer')
    # 读取默认模板仍允许
    r_read = c_viewer.get(f'/in_order_print_template/{def_id}/grid')
    assert r_read.status_code == 200
    rev = r_read.json['revision']
    sheets = r_read.json['sheets']

    # 覆盖默认模板必须 403
    r_write_def = c_viewer.post(f'/in_order_print_template/{def_id}/grid', json={
        'expected_revision': rev, 'sheets': sheets,
    })
    assert r_write_def.status_code == 403

    # 编辑非默认模板按 AUD-021 保持放行
    r_read_non = c_viewer.get(f'/in_order_print_template/{non_id}/grid')
    assert r_read_non.status_code == 200
    r_write_non = c_viewer.post(f'/in_order_print_template/{non_id}/grid', json={
        'expected_revision': r_read_non.json['revision'],
        'sheets': r_read_non.json['sheets'],
    })
    assert r_write_non.status_code == 200
