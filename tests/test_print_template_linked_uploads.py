"""Excel 模板应支持程序目录下的 uploads 映射到持久数据目录。"""
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def linked_static(tmp_path):
    static = tmp_path / 'program/static'
    static.mkdir(parents=True)
    uploads = tmp_path / 'state/uploads'
    (uploads / 'print_templates').mkdir(parents=True)
    (static / 'uploads').symlink_to(uploads, target_is_directory=True)
    return static


def test_template_file_abspath_linked_uploads(linked_static, tmp_path):
    sys.path.insert(0, str(ROOT / 'app'))
    from doc_print_excel import generate_builtin_template, resolve_template_file_for_read
    from print_fill import template_file_abspath, apply_print_template_grid, serialize_print_template_grid
    from services.label_excel_preview import build_excel_label_preview

    target = tmp_path / 'state/uploads/print_templates/custom.xlsx'
    target.write_bytes(generate_builtin_template('material_label').read())
    url = '/static/uploads/print_templates/custom.xlsx'
    template = SimpleNamespace(target_code='material_label', excel_template_path=url)
    assert template_file_abspath(url, linked_static) == str(target)
    assert resolve_template_file_for_read(template, linked_static) == str(target)
    assert template_file_abspath('uploads/print_templates/custom.xlsx', linked_static) == str(target)
    assert template_file_abspath('custom.xlsx', linked_static) == str(target)
    grid = serialize_print_template_grid(str(target))
    updated = apply_print_template_grid(str(target), [
        {'name': grid['sheets'][0]['name'], 'upserts': [(3, 1, '规格 {item.spec}')]}])
    target.write_bytes(updated.read())
    label, = build_excel_label_preview(target, [dict(code='X01', name='示例', spec='M8', unit_name='套')],
                                       qr_base_url='https://wms.example')
    assert '规格 M8' in [cell['text'] for cell in label['cells']]
    assert '套' not in [cell['text'] for cell in label['cells']]


def test_template_file_abspath_rejects_redirects_below_uploads(linked_static, tmp_path):
    sys.path.insert(0, str(ROOT / 'app'))
    from print_fill import template_file_abspath

    other = tmp_path / 'state/other.xlsx'
    other.write_bytes(b'fixture')
    prefix = '/static/uploads/print_templates/'
    directory = linked_static / 'uploads/print_templates'
    (directory / 'link.xlsx').symlink_to(other)
    for name in ('link.xlsx', '../other.xlsx', '../../other.xlsx', 'other.txt', 'other.xlsx:stream'):
        assert template_file_abspath(prefix + name, linked_static) is None
    directory.rename(directory.with_name('previous'))
    directory.symlink_to(other.parent, target_is_directory=True)
    assert template_file_abspath(prefix + 'other.xlsx', linked_static) is None


def test_print_template_linked_uploads_http(linked_static, monkeypatch):
    import app as m
    from services.stock_print_preview import resolve_stock_print_template
    from services.sales_report_print import resolve_sales_report_print_template
    from doc_print_excel import resolve_report_print_layout
    monkeypatch.setattr(m.app, 'static_folder', str(linked_static))
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        assert str(m.db.engine.url) == 'sqlite:///:memory:'
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()
        user = m.User(username='label-fixture', role='warehouse', password_hash='unused', must_change_password=False)
        material = m.Material(code='LAB-A', name='测试线夹', spec='6D4')
        wh = m.Warehouse(name='模板仓', code='LAB', status='active', is_default=True)
        m.db.session.add_all([user, wh, material])
        m.db.session.commit()
        uid, mid = user.id, material.id
    client = m.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(uid), True
    assert client.post(f'/print_templates/{viewer_tid}/delete', json={}).status_code == 200
    result = client.post('/print_templates/create_blank', data={
        'name': '标签原版', 'target_type': 'label', 'target_code': 'material_label'})
    assert result.status_code == 302
    assert client.get(result.location).status_code == 200
    grid_url = result.location.replace('/edit', '/grid')
    grid = client.get(grid_url)
    assert grid.status_code == 200, grid.get_data(as_text=True)
    body = grid.get_json()
    tid = body['template']['id']
    change = dict(expected_revision=body['revision'], sheets=[
        dict(name=body['sheets'][0]['name'], upserts=[[3, 1, '规格 {item.spec}']])])
    assert client.post(grid_url, json=change).status_code == 200
    assert client.post(grid_url, json=change).status_code == 409
    listing = client.get('/doc_print_templates/material_label.json').get_json()['templates']
    assert any(r['id'] == tid and r['has_file'] for r in listing)
    download = client.get(f'/print_templates/{tid}/download')
    assert load_workbook(io.BytesIO(download.data)).active['A3'].value == '规格 {item.spec}'
    query = {'ids': str(mid), 'template_id': tid, 'qr_base_url': 'https://wms.example'}
    preview = client.get('/label/excel_preview', query_string=query)
    assert '规格 6D4' in [c['text'] for c in preview.get_json()['labels'][0]['cells']]
    workbook = client.get('/label/batch_print_excel', query_string=query)
    assert load_workbook(io.BytesIO(workbook.data)).active['A3'].value == '规格 6D4'
    with m.app.app_context():
        path = m.db.session.get(m.ExcelPrintTemplate, tid).excel_template_path
        for kind, code in [('list', 'stock_query'), ('report', 'report_inventory'),
                           ('report', 'report_sales_summary_customer')]:
            m.db.session.add(m.ExcelPrintTemplate(name=code, target_type=kind, target_code=code,
                                                  template_type='excel', excel_template_path=path, is_default=True))
        m.db.session.commit()
        expected = (linked_static / path.removeprefix('/static/')).resolve()
        with m.app.test_request_context('/'):
            assert resolve_stock_print_template({}, str(linked_static))[1] == expected
            assert resolve_report_print_layout('inventory', '', str(linked_static))[1] == str(expected)
            assert resolve_sales_report_print_template('report_sales_summary_customer')[0] == expected
        m.db.session.remove()
        m.db.drop_all()


def test_print_template_name_action_http(linked_static, monkeypatch):
    import app as m
    from bs4 import BeautifulSoup
    monkeypatch.setattr(m.app, 'static_folder', str(linked_static))
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        assert str(m.db.engine.url) == 'sqlite:///:memory:'
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()
        users = [m.User(username='template-' + role, role=role, password_hash='unused',
                        must_change_password=False) for role in ['warehouse', 'user']]
        m.db.session.add_all(users)
        m.db.session.commit()
        uid, viewer = [u.id for u in users]
    client = m.app.test_client()
    route = '/print_templates/name_action'
    center = '/print_templates?target_type=label&target_code=material_label'
    builtin = dict(action='save_as', builtin='material_label', name='原标签')
    # 2026-12-15 业务口径：任意已登录账号可在线新建/另存为/重命名打印模板，仅匿名被拒，
    # 设为默认/停用/删除限 admin/warehouse。
    assert client.post(route, json=builtin).status_code in (302, 401)
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(viewer), True
    assert 'data-name-action=' in client.get(center).get_data(as_text=True)
    viewer_copy = client.post(route, json=dict(builtin, name='普通员工自建标签'))
    assert viewer_copy.status_code == 200
    viewer_tid = viewer_copy.get_json()['template_id']
    assert client.post(f'/print_templates/{viewer_tid}/set_default', json={}).status_code == 403
    assert client.post(f'/print_templates/{viewer_tid}/toggle_active', json={}).status_code == 403
    assert client.post(f'/print_templates/{viewer_tid}/delete', json={}).status_code == 403
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(uid), True
    assert client.post(f'/print_templates/{viewer_tid}/delete', json={}).status_code == 200
    assert client.post(route, json=dict(builtin, action='rename')).status_code == 400
    for name in ('  ', '超' * 101, 'a\nb'):
        assert client.post(route, json=dict(builtin, name=name)).status_code == 400
    tid = client.post(route, json=builtin).get_json()['template_id']
    grid_url = f'/global_print_template/{tid}/grid'
    grid = client.get(grid_url).get_json()
    assert client.post(grid_url, json=dict(expected_revision=grid['revision'], sheets=[
        dict(name=grid['sheets'][0]['name'], upserts=[[3, 1, '自定义 {item.spec}']])])).status_code == 200
    doc = BeautifulSoup(client.get(center).data.decode(), 'html.parser')
    assert doc.select_one('[data-builtin-template] [data-name-action="save_as"]')
    row = doc.select_one(f'#template-{tid}')
    assert '另存为' in row.get_text() and '重命名' in row.get_text()
    source = dict(template_id=tid, expected_name='原标签', created_at=row['data-created'])
    copy = dict(source, action='save_as', name=' 副本 ')
    cid = client.post(route, json=copy).get_json()['template_id']
    assert cid != tid and client.post(route, json=copy).status_code == 409
    original = client.get(f'/print_templates/{tid}/download').data
    assert load_workbook(io.BytesIO(original)).active['A3'].value == '自定义 {item.spec}'
    assert client.get(f'/print_templates/{cid}/download').data == original
    rename = dict(source, action='rename', name='新版名称')
    assert client.post(route, json=dict(rename, name='副本')).status_code == 409
    assert client.post(route, json=rename).get_json()['template_id'] == tid
    assert client.post(route, json=dict(rename, name='过期操作')).status_code == 409
    with m.app.app_context():
        first, second = (m.db.session.get(m.ExcelPrintTemplate, i) for i in (tid, cid))
        assert first.name == '新版名称' and first.is_default
        assert second.name == '副本' and not second.is_default
        assert first.excel_template_path != second.excel_template_path
        path = linked_static / second.excel_template_path.removeprefix('/static/')
        path.unlink()
        missing = dict(action='save_as', template_id=cid, expected_name=second.name,
                       created_at=second.created_at.isoformat(), name='不可生成')
    assert client.post(route, json=missing).status_code == 404
    assert client.get(f'/print_templates/{tid}/download').data == original
    with m.app.app_context():
        assert m.ExcelPrintTemplate.query.count() == 2
        m.db.session.remove()
        m.db.drop_all()
