# -*- coding: utf-8 -*-
"""打印模板管理页回归（2026-08-22 用户反馈）。

1. 字段代码说明补全：页面字段表须覆盖 print_fill 引擎支持的全量占位符
   （单据级 order.*、明细级 item.*、合计 total_*/print_date），
   修复前仅 8~10 项，用户无法知晓品牌/规格/单位/合同编号等字段。
2. 入库单模板管理页移除右上角「页面导航」浮窗（遮挡内容，用户要求去掉）。

覆盖：
- /in_order_print_template 200 且字段表含全量关键占位符、无页面导航浮窗
- /out_order_print_template 200 且字段表含全量关键占位符
- 两页默认优先显示现有模板，保留默认、上传、筛选、字段说明和原有权限操作
"""
from __future__ import annotations

# 直接运行时应用导入与数据库隔离尚未证明；原有测试保留。
from scripts.verify_db_guard import require_isolated_test_runtime
require_isolated_test_runtime()

import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

import app as m  # noqa: E402

IN_ORDER_TOKENS = (
    '{order.order_no}', '{order.date}', '{order.supplier.name}',
    '{order.supplier.contact}', '{order.supplier.phone}', '{order.supplier.address}',
    '{order.warehouse}', '{order.purpose}', '{order.remark}',
    '{order.operator.username}',
    '{item.material.code}', '{item.material.name}', '{item.material.brand}',
    '{item.material.spec}', '{item.material.unit.name}',
    '{item.quantity}', '{item.price}', '{item.amount}',
    '{item.contract_no}', '{item.project_name}', '{item.remark}',
    '{total_quantity}', '{total_amount}', '{print_date}',
)

OUT_ORDER_TOKENS = (
    '{order.order_no}', '{order.date}', '{order.customer}', '{order.picker}',
    '{order.purpose}', '{order.warehouse}', '{order.remark}',
    '{order.operator.username}',
    '{item.material.code}', '{item.material.name}', '{item.material.brand}',
    '{item.material.spec}', '{item.material.unit.name}',
    '{item.quantity}', '{item.price}', '{item.amount}',
    '{item.contract_no}', '{item.project_name}', '{item.remark}',
    '{total_quantity}', '{total_amount}', '{print_date}',
)

TEMPLATE_PAGES = (
    ('/in_order', m.InOrderPrintTemplate, '入库单', False),
    ('/out_order', m.OutOrderPrintTemplate, '领料单', True),
)


def _client():
    m.app.config['TESTING'] = True
    with m.app.app_context():
        m.db.drop_all()
        m.db.create_all()
        from werkzeug.security import generate_password_hash
        m.db.session.add(m.User(username='admin', password_hash=generate_password_hash('admin'),
                                role='admin', must_change_password=False))
        m.db.session.commit()
    m.app.config['WTF_CSRF_ENABLED'] = False
    client = m.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin'})
    return client


def test_legacy_template_routes_redirect_to_unified_center():
    """默认访问旧入/出库打印模板管理页应 302 统一收口到唯一「打印模板中心」。"""
    client = _client()
    r_in = client.get('/in_order_print_template')
    assert r_in.status_code == 302
    assert '/print_templates' in r_in.headers['Location']
    assert 'target_type=document' in r_in.headers['Location'] and 'target_code=in_order' in r_in.headers['Location']

    r_out = client.get('/out_order_print_template?embedded=1')
    assert r_out.status_code == 302
    assert '/print_templates' in r_out.headers['Location']
    assert 'target_code=out_order' in r_out.headers['Location'] and 'embedded=1' in r_out.headers['Location']


def test_in_order_template_page_full_field_list():
    client = _client()
    resp = client.get('/in_order_print_template?legacy=1')
    assert resp.status_code == 200
    html = resp.data.decode('utf-8')
    for token in IN_ORDER_TOKENS:
        assert token in html, f'入库单模板页字段表缺 {token}'


def test_in_order_template_page_no_navigation_hint():
    """页面导航浮窗已移除（JS 创建函数、CSS 类、调用均不存在）。"""
    client = _client()
    resp = client.get('/in_order_print_template?legacy=1')
    assert resp.status_code == 200
    html = resp.data.decode('utf-8')
    assert '页面导航' not in html
    assert 'navigation-hint' not in html
    assert 'addNavigationMenu' not in html


def test_out_order_template_page_full_field_list():
    client = _client()
    resp = client.get('/out_order_print_template?legacy=1')
    assert resp.status_code == 200
    html = resp.data.decode('utf-8')
    for token in OUT_ORDER_TOKENS:
        assert token in html, f'领料单模板页字段表缺 {token}'


@pytest.mark.parametrize('order_url, model, document_label, can_delete_default', TEMPLATE_PAGES)
def test_template_management_shows_available_templates_before_secondary_controls(
    order_url, model, document_label, can_delete_default,
):
    client = _client()
    with m.app.app_context():
        m.db.session.add_all([
            model(id=1, name='已设默认的合成模板', template_type='excel', is_default=True,
                  excel_template_path='/static/uploads/print_templates/default-fixture.xlsx'),
            model(id=2, name='普通的合成模板', template_type='excel', is_default=False,
                  excel_template_path='/static/uploads/print_templates/ordinary-fixture.xlsx'),
        ])
        m.db.session.commit()

    url = f'{order_url}_print_template'
    response = client.get(url, query_string={'legacy': 1})
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    assert page.select_one('#currentTemplateName').get_text(strip=True) == '已设默认的合成模板'
    assert [element['id'] for element in page.select(
        'section#template-list, details#template-upload, details#template-help',
    )][0] == 'template-list'
    for panel_id in ('template-filters', 'template-upload', 'template-help'):
        panel = page.select_one(f'details#{panel_id}')
        assert panel is not None and not panel.has_attr('open')
        assert panel.find('summary', recursive=False) is not None

    upload = page.select_one('details#template-upload form#addTemplateForm')
    assert upload['enctype'] == 'multipart/form-data'
    assert upload.select_one('input[name="csrf_token"]')['value']
    assert upload.select_one('input[name="template_type"]')['value'] == 'excel'
    assert upload.select_one('input[name="name"][required]')
    assert upload.select_one('input[name="is_default"][type="checkbox"]')
    assert upload.select_one('input#excelFile[name="excel_file"][type="file"]')['accept'] == '.xlsx'
    assert upload.select_one('#dropZone')
    assert upload.select_one('button[type="submit"]')

    help_panel = page.select_one('details#template-help')
    assert help_panel.select_one('table')
    assert '{order.order_no}' in help_panel.get_text()
    assert help_panel.select_one(f'a[href="/static/templates/{document_label}打印模板示例.xlsx"]')
    assert page.find('a', href=lambda href: href and urlsplit(href).path == order_url)

    for template_id, label in ((1, 'default'), (2, 'ordinary')):
        card = page.select_one(f'#template-list .template-card[data-template-id="{template_id}"]')
        assert card.select_one(f'a[href="{url}/{template_id}/edit"]')
        assert card.select_one(f'a[href="/static/uploads/print_templates/{label}-fixture.xlsx"]')
        assert len(card.select('button[onclick^="setDefault("]')) == (1 if template_id == 2 else 0)
        assert bool(card.select_one('button[onclick^="deleteTemplate("]')) == (
            template_id == 2 or can_delete_default
        )

    response = client.get(url, query_string={
        'legacy': 1, 'search': '普通', 'status': 'normal', 'sort': 'name', 'order': 'asc', 'embedded': 1,
    })
    assert response.status_code == 200
    filtered = BeautifulSoup(response.data, 'html.parser')
    filters = filtered.select_one('details#template-filters')
    assert filters.has_attr('open')
    assert filters.select_one('input[name="search"]')['value'] == '普通'
    assert filters.select_one('select[name="status"] option[selected]')['value'] == 'normal'
    for field, value in (('sort', 'name'), ('order', 'asc'), ('embedded', '1')):
        assert filters.select_one(f'input[name="{field}"]')['value'] == value
    assert filters.select_one(f'a[href="{url}?embedded=1"]')
    assert filtered.select_one(f'a[href="{order_url}?embedded=1"]')
    assert [card['data-template-id'] for card in filtered.select('#template-list .template-card')] == ['2']
    assert filtered.select_one('#currentTemplateName').get_text(strip=True) == '已设默认的合成模板'

    switched = client.post(f'{url}/2/set_default')
    assert switched.status_code == 200 and switched.json['status'] == 'success'
    refreshed = BeautifulSoup(client.get(url, query_string={'legacy': 1}).data, 'html.parser')
    assert refreshed.select_one('#currentTemplateName').get_text(strip=True) == '普通的合成模板'
    with m.app.app_context():
        assert [row.id for row in model.query.filter_by(is_default=True).all()] == [2]


@pytest.mark.parametrize('order_url, model', [(case[0], case[1]) for case in TEMPLATE_PAGES])
def test_template_management_identifies_empty_and_most_recent_fallback(order_url, model):
    client = _client()
    url = f'{order_url}_print_template'
    empty = BeautifulSoup(client.get(url, query_string={'legacy': 1}).data, 'html.parser')
    assert empty.select_one('#currentTemplateName').get_text(strip=True) == '未设置'

    with m.app.app_context():
        m.db.session.add_all([
            model(name='较早的合成模板', is_default=False, updated_at=datetime(2026, 1, 1)),
            model(name='较新的合成模板', is_default=False, updated_at=datetime(2026, 1, 2)),
        ])
        m.db.session.commit()
    fallback = BeautifulSoup(client.get(url, query_string={'legacy': 1}).data, 'html.parser')
    name = fallback.select_one('#currentTemplateName')
    assert name.get_text(strip=True) == '较新的合成模板'
    assert '未设默认' in fallback.get_text(' ', strip=True)
    assert '最近更新' in fallback.get_text(' ', strip=True)
    with m.app.app_context():
        assert model.query.filter_by(is_default=True).count() == 0
