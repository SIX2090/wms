# -*- coding: utf-8 -*-
"""PRINT-TEMPLATE-F04（A5）回归测试：统一打印模板设计中心。

需求（2026-08-25）：单据/报表/列表/标签打印模板统一在模板中心在线设计
（参考简道云打印模板），支持「在线新建」免上传直接在线编辑。

测试用例：
  T1. 中心页含标签分类、在线新建入口与入库/出库/标签设计器统一入口
  T2. create_blank 权限：未登录跳转、已登录普通账号也可在线新建并编辑
  T3. create_blank 参数校验：非法分类/非法编码/未注册编码 → 400
  T4. create_blank 单据模板：生成文件+建行+跳转在线编辑器
  T5. create_blank 标签模板：生成含条码占位符的可编辑模板
  T6. create_blank 报表模板（report_inventory）：动态列定义生成模板
"""
from __future__ import annotations

# 直接运行时应用导入与数据库隔离尚未证明；原有测试保留。
from scripts.verify_db_guard import require_isolated_test_runtime
require_isolated_test_runtime()

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

import app as m  # noqa: E402


def _client(role='admin', with_warehouse=True):
    m.app.config['TESTING'] = True
    m.app.config['WTF_CSRF_ENABLED'] = False
    with m.app.app_context():
        m.db.drop_all()
        m.db.create_all()
        from werkzeug.security import generate_password_hash
        m.db.session.add(m.User(
            username='admin', password_hash=generate_password_hash('admin'),
            role='admin', must_change_password=False))
        m.db.session.add(m.User(
            username='worker', password_hash=generate_password_hash('worker'),
            role='user', must_change_password=False))
        if with_warehouse:
            m.db.session.add(m.Warehouse(
                code='WH001', name='材料仓', status='active', is_default=True))
        m.db.session.commit()
    client = m.app.test_client()
    account = 'admin' if role == 'admin' else 'worker'
    client.post('/login', data={'username': account, 'password': account})
    return client


def test_center_page_shows_label_and_create_blank():
    client = _client()
    resp = client.get('/print_templates')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '标签打印' in html
    assert '/print_templates/create_blank' in html
    assert '/print_templates?target_type=document&amp;target_code=sales_out' in html
    assert '/print_templates?target_type=document&amp;target_code=in_order' in html
    assert '/print_templates?target_type=document&amp;target_code=out_order' in html
    assert '/label_template' not in html
    assert 'data-builtin-template="material_label"' in html
    assert 'data-builtin-template="sales_out"' in html
    assert 'data-builtin-template="sales_out_25"' in html
    assert 'report_inventory' in html  # 报表编码联动选项


def test_create_blank_requires_login_allows_any_authenticated_user():
    m.app.config['TESTING'] = True
    m.app.config['WTF_CSRF_ENABLED'] = False
    with m.app.app_context():
        m.db.drop_all()
        m.db.create_all()
        from werkzeug.security import generate_password_hash
        m.db.session.add(m.User(
            username='worker', password_hash=generate_password_hash('worker'),
            role='user', must_change_password=False))
        m.db.session.commit()
    anon = m.app.test_client()
    resp = anon.post('/print_templates/create_blank', data={
        'name': 'x', 'target_type': 'document', 'target_code': 'check'})
    assert resp.status_code in (301, 302, 401)
    assert '/login' in (resp.headers.get('Location') or '') or resp.status_code == 401
    worker = m.app.test_client()
    worker.post('/login', data={'username': 'worker', 'password': 'worker'})
    resp2 = worker.post('/print_templates/create_blank', data={
        'name': '普通员工自建模板', 'target_type': 'document', 'target_code': 'check'})
    assert resp2.status_code == 302
    assert '/global_print_template/' in (resp2.headers.get('Location') or '')


def test_create_blank_validation():
    client = _client()
    # 非法分类
    assert client.post('/print_templates/create_blank', data={
        'name': 'x', 'target_type': 'nope', 'target_code': 'check',
    }).status_code == 400
    # 非法编码字符
    assert client.post('/print_templates/create_blank', data={
        'name': 'x', 'target_type': 'document', 'target_code': 'BAD CODE!',
    }).status_code == 400
    # 未注册编码
    assert client.post('/print_templates/create_blank', data={
        'name': 'x', 'target_type': 'document', 'target_code': 'not_registered',
    }).status_code == 400
    # 名称为空
    assert client.post('/print_templates/create_blank', data={
        'name': '  ', 'target_type': 'document', 'target_code': 'check',
    }).status_code == 400


def test_create_blank_document_template():
    client = _client()
    resp = client.post('/print_templates/create_blank', data={
        'name': '我的盘点模板', 'target_type': 'document',
        'target_code': 'check'})
    assert resp.status_code == 302
    with m.app.app_context():
        tpl = m.ExcelPrintTemplate.query.filter_by(
            target_type='document', target_code='check',
            name='我的盘点模板').first()
        assert tpl is not None
        assert tpl.is_default is False
        from print_fill import template_file_abspath
        path = template_file_abspath(tpl.excel_template_path,
                                     m.app.static_folder)
        assert os.path.exists(path)
        assert resp.headers['Location'].endswith(
            f'/global_print_template/{tpl.id}/edit')


def test_create_blank_label_template():
    client = _client()
    resp = client.post('/print_templates/create_blank', data={
        'name': '我的标签模板', 'target_type': 'label',
        'target_code': 'material_label'})
    assert resp.status_code == 302
    with m.app.app_context():
        tpl = m.ExcelPrintTemplate.query.filter_by(
            target_type='label', target_code='material_label',
            name='我的标签模板').first()
        assert tpl is not None
        from print_fill import template_file_abspath, validate_template_file
        path = template_file_abspath(tpl.excel_template_path,
                                     m.app.static_folder)
        with open(path, 'rb') as f:
            assert validate_template_file(f.read()) == ''


def test_create_blank_report_template():
    client = _client()
    resp = client.post('/print_templates/create_blank', data={
        'name': '我的库存报表模板', 'target_type': 'report',
        'target_code': 'report_inventory'})
    assert resp.status_code == 302
    with m.app.app_context():
        tpl = m.ExcelPrintTemplate.query.filter_by(
            target_type='report', target_code='report_inventory',
            name='我的库存报表模板').first()
        assert tpl is not None
        from print_fill import template_file_abspath
        path = template_file_abspath(tpl.excel_template_path,
                                     m.app.static_folder)
        assert os.path.exists(path)


def test_list_print_templates_are_hidden_from_center():
    client = _client()
    with m.app.app_context():
        m.db.session.add(m.ExcelPrintTemplate(name='列表旧模板', target_type='list', target_code='stock', excel_template_path='/tmp/old.xlsx'))
        m.db.session.commit()
    for url in ['/print_templates', '/print_templates?target_type=list']:
        html = client.get(url).get_data(as_text=True)
        assert '列表打印' not in html
        assert '列表旧模板' not in html
        assert 'value="list"' not in html
    assert '单据打印' in html and '报表打印' in html and '标签打印' in html
    with m.app.app_context():
        assert m.ExcelPrintTemplate.query.filter_by(name='列表旧模板').count() == 1


def test_list_print_controls_hidden_without_removing_document_print():
    root = ROOT / 'app'
    assert 'onclick="window.print()">打印</button>' not in (root / 'templates/bom.html').read_text(encoding='utf-8')
    assert "if (item.key === 'print') return false;" in (root / 'static/js/app.js').read_text(encoding='utf-8')
    assert "document_print_menu('in_order', item.in_order.id, icon_only=true)" in (root / 'templates/in_order.html').read_text(encoding='utf-8')
    assert "'/print_options'" in (root / 'templates/_document_print_menu.html').read_text(encoding='utf-8')
    assert "if (manage) manage.href" in (root / 'static/js/report-workbench.js').read_text(encoding='utf-8')
