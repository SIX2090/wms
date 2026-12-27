from urllib.parse import urlsplit
from pathlib import Path

from bs4 import BeautifulSoup
import pytest

import app as w
from tests.test_after_sale_entry_transport_runtime import function, run_node
from tests.test_menu_document_regressions import menu_documents


PURCHASE_CARD_TYPES = (
    'purchase_order_execution',
    'purchase_in_detail',
    'actual_purchase_in_by_supplier',
    'purchase_price_analysis',
    'supplier_reconciliation',
)
PURCHASE_SECONDARY_TYPES = (
    'supplier_purchase_summary',
    'material_purchase_summary',
    'actual_purchase_in_by_material',
)


@pytest.fixture
def role_accounts(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        for role in ('production', 'manager', 'user'):
            user = w.User(username='audit-entry-' + role, role=role, password_hash='unused',
                          must_change_password=False)
            w.db.session.add(user)
            w.db.session.flush()
            ids['users'][role] = user.id
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    return clients


@pytest.mark.parametrize('role', ['sales', 'production', 'admin', 'warehouse', 'purchase', 'finance'])
def test_purchase_report_cards_and_destinations_have_the_same_permission(role_accounts, role):
    client = role_accounts(role)
    response = client.get('/report?embedded=1')
    assert response.status_code == 200
    page = BeautifulSoup(response.text, 'html.parser')
    paths = {urlsplit(link['href']).path for link in page.select('.report-card a[href]')}
    assert '/report/view/inventory' in paths

    allowed = role in ('admin', 'warehouse', 'purchase', 'finance')
    for name in PURCHASE_CARD_TYPES:
        preview = f'/report/view/{name}'
        export = f'/report/api/{name}'
        assert (preview in paths) == allowed
        assert (export in paths) == allowed
        direct = client.get(preview)
        assert direct.status_code == (200 if allowed else 302)
        if not allowed:
            assert urlsplit(direct.location).path == '/'
            assert client.get(export, query_string={'export': 'excel'}).status_code == 403
            assert client.get(f'/report/{name}/print_excel').status_code == 403
            print_preview = client.get(f'/report/{name}/print_preview')
            assert print_preview.status_code == 302 and urlsplit(print_preview.location).path == '/'
    # 已收口次级视图不再在报表中心重复挂卡片，但直达路由/导出/打印的 RBAC 与主卡保持一致
    for name in PURCHASE_SECONDARY_TYPES:
        preview = f'/report/view/{name}'
        export = f'/report/api/{name}'
        assert preview not in paths
        direct = client.get(preview)
        assert direct.status_code == (200 if allowed else 302)
        if not allowed:
            assert urlsplit(direct.location).path == '/'
            assert client.get(export, query_string={'export': 'excel'}).status_code == 403
            assert client.get(f'/report/{name}/print_excel').status_code == 403
            print_preview = client.get(f'/report/{name}/print_preview')
            assert print_preview.status_code == 302 and urlsplit(print_preview.location).path == '/'


@pytest.mark.parametrize('role', ['sales', 'production', 'purchase', 'finance', 'admin', 'warehouse'])
def test_customer_write_controls_and_batch_import_match_submit_permission(role_accounts, role):
    client = role_accounts(role)
    response = client.get('/customer?embedded=1')
    assert response.status_code == 200
    page = BeautifulSoup(response.text, 'html.parser')
    assert page.select_one('#customerTable')
    export = page.select_one('a[href^="/customer/export"]')
    if role in ("purchase", "production"):
        assert export is None
        direct = client.get("/customer/export")
        assert direct.status_code == 302 and direct.location == "/"
        denied = client.get("/customer/export", headers={"X-Requested-With": "XMLHttpRequest"})
        assert denied.status_code == 403 and "Content-Disposition" not in denied.headers
        assert not denied.data.startswith(b"PK")
    else:
        assert export is not None
        workbook_response = client.get(export["href"])
        assert workbook_response.status_code == 200 and workbook_response.data.startswith(b"PK")
        assert "attachment" in workbook_response.headers.get("Content-Disposition", "")
    assert page.select_one('a[href="/customer/download_template"]')
    allowed = role in ('admin', 'warehouse')
    batch = page.select_one('a[href="/batch_import?type=customer"]')
    local_import = page.select_one('button[data-bs-target="#importModal"]')
    add = page.select_one('button[data-bs-target="#addModal"]')
    edit = page.select_one('button[aria-label^="编辑客户"]')
    delete = page.select_one('button[aria-label^="删除客户"]')
    assert bool(batch) == allowed
    assert all(bool(control) == allowed for control in (local_import, add, edit, delete))
    if allowed:
        target = client.get(batch['href'])
        assert target.status_code == 200
        batch_page = BeautifulSoup(target.text, 'html.parser')
        assert batch_page.select_one('form[data-url="/customer/import"]')
    else:
        assert 'wms-read-only-actionbar' in page.body.get('class', [])
        direct = client.post('/customer/import', headers={'X-Requested-With': 'XMLHttpRequest'})
        assert direct.status_code == 403


def test_embedded_customer_toolbar_keeps_read_actions_and_filters_mutations(role_accounts):
    pages = [
        BeautifulSoup(role_accounts(role).get('/customer?embedded=1').text, 'html.parser')
        for role in ('sales', 'warehouse')
    ]
    source_path = Path(__file__).resolve().parents[1] / 'app/static/js/app.js'
    source = source_path.read_text(encoding='utf-8')
    functions = '\n'.join(function(source, name) for name in (
        'trimWmsActionbarDividers', 'insertGlobalActionBar',
    ))
    run_node(r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
for (const [index, rawClasses] of input.classes.entries()) {
    // 统一页面骨架（BUG-2026-12-16-015）下 customer.html 已通过 wms-no-global-actionbar
    // 自带完整顶栏（含权限控制），验证 insertGlobalActionBar 不会重复硬插第二套工具栏。
    if (rawClasses.includes('wms-no-global-actionbar')) {
        const skippedActions = [];
        const skipCtx = {
            isWmsEmbeddedPage: () => true,
            getWmsActionModule: () => ({key: 'customer', tableId: 'customerTable', deleteUrl: '/customer/delete'}),
            isWmsListPage: () => true,
            isFormPage: () => false,
            pageHasOwnListAction: () => false,
            pageHasOwnButton: () => false,
            createDocumentNavigationGroup: () => null,
            saveCurrentPage: () => {},
            escapeHtml: (value) => value,
            window: {location: {pathname: '/customer'}},
            document: {
                getElementById: (id) => id === 'customerTable' ? {id} : null,
                querySelector: (selector) => selector === '.embedded-content' ? {insertBefore() {}} : null,
                createElement: () => ({
                    setAttribute(name, value) { if (name === 'data-wms-action') skippedActions.push(value); },
                    appendChild() {},
                    addEventListener() {},
                    classList: {add() {}},
                }),
                body: {classList: {contains: (name) => rawClasses.includes(name), add() {}}},
            },
        };
        vm.createContext(skipCtx);
        vm.runInContext(input.functions, skipCtx);
        skipCtx.insertGlobalActionBar();
        assert.equal(skippedActions.length, 0);
    }
    // 同步回归 insertGlobalActionBar 对 wms-read-only-actionbar 的读写权限过滤逻辑
    const classes = rawClasses.filter((name) => name !== 'wms-no-global-actionbar');
    const actions = [];
    const ctx = {
        isWmsEmbeddedPage: () => true,
        getWmsActionModule: () => ({key: 'customer', tableId: 'customerTable', deleteUrl: '/customer/delete'}),
        isWmsListPage: () => true,
        isFormPage: () => false,
        pageHasOwnListAction: () => false,
        pageHasOwnButton: () => false,
        createDocumentNavigationGroup: () => null,
        saveCurrentPage: () => {},
        escapeHtml: (value) => value,
        window: {location: {pathname: '/customer'}},
        document: {
            getElementById: (id) => id === 'customerTable' ? {id} : null,
            querySelector: (selector) => selector === '.embedded-content' ? {insertBefore() {}} : null,
            createElement: () => ({
                setAttribute(name, value) { if (name === 'data-wms-action') actions.push(value); },
                appendChild() {},
                addEventListener() {},
                classList: {add() {}},
            }),
            body: {classList: {contains: (name) => classes.includes(name), add() {}}},
        },
    };
    vm.createContext(ctx);
    vm.runInContext(input.functions, ctx);
    ctx.insertGlobalActionBar();
    for (const name of ['settings', 'export', 'template']) assert(actions.includes(name), name);
    for (const name of ['add', 'delete', 'import']) assert.equal(actions.includes(name), index === 1, name);
    assert(!actions.includes('save'));
}
''', dict(functions=functions, classes=[page.body.get('class', []) for page in pages]))


@pytest.mark.parametrize('kind,allowed_roles', [
    ('sales', ('admin', 'warehouse', 'sales')),
    ('purchase', ('admin', 'warehouse', 'purchase')),
    ('warehouse', ('admin', 'warehouse')),
])
def test_workbench_ops_links_match_admin_route_permission(role_accounts, kind, allowed_roles):
    for role in ('admin', 'warehouse', 'sales', 'purchase'):
        client = role_accounts(role)
        response = client.get(f'/ai/{kind}_workbench?embedded=1')
        if role not in allowed_roles:
            assert response.status_code == 302 and urlsplit(response.location).path == '/'
            continue
        assert response.status_code == 200
        page = BeautifulSoup(response.text, 'html.parser')
        back = page.select_one('.embedded-content a[href="/ai/ops"]')
        direct = client.get('/ai/ops')
        if role == 'admin':
            assert back and back.get_text(strip=True) == '返回运维看板'
            assert direct.status_code == 200
        else:
            assert back is None
            assert direct.status_code == 302 and urlsplit(direct.location).path == '/'
