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
