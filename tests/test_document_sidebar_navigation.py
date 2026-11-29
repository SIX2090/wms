"""Exercise the actual list routes, document context and shared workspace menu selection."""
import json
from pathlib import Path
import shutil
import subprocess

import app as w
import pytest

from tests.test_menu_document_regressions import menu_documents, soup


@pytest.mark.parametrize('path, expected_title', [
    ('/in_order', '全部入库'),
    ('/in_order?type=purchase_in', '采购入库'),
    ('/in_order?type=product_in', '产品入库'),
    ('/other_in_order', '其他入库'),
    ('/out_order', '领料'),
    ('/other_out_order', '其他出库'),
    ('/after_sale_out', '售后出库'),
])
def test_document_menu_click_reaches_the_expected_list(menu_documents, path, expected_title):
    clients, _ = menu_documents
    client = clients('warehouse')
    page = soup(client.get('/'))
    link = page.select_one(f'#appSidebar .module-menu a[href="{path}"]')
    assert link and f'{expected_title}单列表' in link.get_text(strip=True)
    assert expected_title in soup(client.get(link['href'])).title.get_text()


@pytest.mark.parametrize('legacy_type', [None, ''])
def test_inbound_menu_keeps_the_legacy_purchase_default_on_details_only(menu_documents, legacy_type):
    clients, ids = menu_documents
    order_id = ids['in_order']['采购入库'][0]
    with w.app.app_context():
        w.db.session.get(w.InOrder, order_id).business_type = legacy_type
        w.db.session.commit()
    client = clients('warehouse')
    assert soup(client.get(f'/in_order/{order_id}')).select_one('#wmsDocumentMenu')['content'] == '/in_order?type=purchase_in'
    assert soup(client.get('/in_order')).select_one('#wmsDocumentMenu')['content'] == '/in_order'


@pytest.mark.parametrize('kind, business, conflicting_query, menu_url', [
    ('in_order', '采购入库', 'type=product_in', '/in_order?type=purchase_in'),
    ('in_order', '产品入库', 'type=purchase_in', '/in_order?type=product_in'),
    ('in_order', '其他入库', 'type=purchase_in', '/other_in_order'),
    ('out_order', '领料单', 'type=other_out', '/out_order'),
    ('out_order', '其他出库', 'type=requisition', '/other_out_order'),
    ('out_order', '销售出库', 'type=requisition', '/sales/outflow_report'),
    ('out_order', '采购退货出库', 'type=requisition', '/out_order/add?type=purchase_return'),
])
def test_document_menu_uses_the_loaded_document_business_type(menu_documents, kind, business, conflicting_query, menu_url):
    clients, ids = menu_documents
    client = clients('warehouse')
    url = f'/{kind}/{ids[kind][business][0]}?{conflicting_query}'
    detail = soup(client.get(url + '&embedded=1'))
    document_menu = detail.select_one('meta#wmsDocumentMenu')
    assert document_menu is not None
    assert document_menu['content'] == menu_url

    shell = soup(client.get('/'))
    links = [link['href'] for link in shell.select('#appSidebar .module-menu a.flyout-link[href]')]
    script_path = Path(__file__).resolve().parents[1] / 'app/static/js/app.js'
    source = script_path.read_text(encoding='utf-8')
    start = source.index('window.WmsTabs = (function()')
    program = r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
function element(href) {
    const classes = new Set();
    return {
        classList: {
            toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
            add(name) { classes.add(name); },
            remove(name) { classes.delete(name); },
            contains(name) { return classes.has(name); }
        },
        addEventListener(name, callback) { this[name] = callback; },
        getAttribute(name) { return name === 'href' ? href : null; },
        querySelector() { return element(); },
        closest() { return null; },
        setAttribute() {},
        appendChild() {}
    };
}
const links = p.links.map(href => element(href));
const frames = [];
const ctx = {
    URL, URLSearchParams, MAX_TABS: 8, setTimeout() {},
    localStorage: {setItem() {}},
    location: {origin: 'http://fixture.test'},
    document: {
        getElementById() { return element(); },
        querySelectorAll(selector) {
            return selector === '.sidebar .nav-link, .sidebar .flyout-link' ? links : [];
        },
        createElement(tag) {
            const el = element();
            if (tag === 'iframe') frames.push(el);
            return el;
        }
    }
};
ctx.window = ctx;
vm.runInNewContext(p.script, ctx);
const activeLinks = () => links.filter(link => link.classList.contains('active')).map(link => link.getAttribute('href'));
ctx.WmsTabs.open('/check', '库存盘点');
ctx.WmsTabs.open('/in_order', '全部入库');
frames[1].contentWindow = {location: {href: ctx.location.origin + p.url + '&embedded=1'}};
frames[1].contentDocument = {
    title: '单据详情',
    addEventListener() {},
    getElementById(id) {
        assert.equal(id, 'wmsDocumentMenu');
        return {content: p.menuUrl};
    }
};
frames[1].load();
assert.equal(ctx.WmsTabs.getActiveContext().url, p.url, 'Navigation identity still uses the actual URL');
assert.deepEqual(activeLinks(), [p.menuUrl]);
ctx.WmsTabs.open('/check', '库存盘点');
assert.deepEqual(activeLinks(), ['/check']);
ctx.WmsTabs.open(p.url, '单据详情');
assert.deepEqual(activeLinks(), [p.menuUrl]);
'''
    result = subprocess.run(
        [shutil.which('node'), '-e', program], input=json.dumps({
            'script': source[start:source.index('\n})();', start) + 6],
            'url': url, 'menuUrl': document_menu['content'], 'links': links,
        }), capture_output=True, text=True, encoding='utf-8', timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('paused', [False, True])
def test_document_action_labels_name_the_real_target_and_keep_print_pause(menu_documents, monkeypatch, paused):
    client_factory, ids = menu_documents
    monkeypatch.setitem(w.app.extensions['wms_runtime_status'], 'paused', paused)
    with w.app.app_context():
        w.db.session.add(w.MaterialCategory(code='MENU-CAT', name='菜单分类'))
        w.db.session.commit()
    client = client_factory('warehouse')
    category = soup(client.get('/category'))
    assert category.select_one('button[data-master-edit]')['aria-label'] == '编辑分类 菜单分类'
    assert category.select_one('button[data-master-delete]')['aria-label'] == '删除分类 菜单分类'
    assert [dialog.get('aria-label') for dialog in category.select('.modal .btn-close')] == ['关闭'] * 3
    assert category.select_one('#aiAssistantForm button[type="submit"]')['aria-label'] == '发送消息'
    customer = soup(client.get('/customer'))
    assert customer.select_one('button[aria-label="删除客户 菜单客户"]')
    for kind, business in [('in_order', '采购入库'), ('out_order', '其他出库')]:
        url = f'/{kind}/{ids[kind][business][0]}'
        detail = soup(client.get(url))
        assert detail.select_one('button[data-bs-target="#editHeaderModal"]').get_text(strip=True) == '编辑基本信息'
        assert detail.select_one('#openSearchBtn')['aria-label'] == '查找物料'
        assert detail.select_one('[data-wms-document-print]')
        printer = detail.select_one('button[onclick^="sendToPrintStation("]')
        assert printer and printer.get_text(strip=True) == '发送到打印工作站' + ('（暂停）' if paused else '')
        assert printer.has_attr('disabled') is paused
    listing = soup(client.get('/in_order'))
    assert listing.select_one('a[href^="/in_order/export?"]').get_text(strip=True) == '导出筛选结果'
    assert listing.select_one('[data-document-list-action="in-order-batch-export"]').get_text(strip=True) == '导出已选单据'
