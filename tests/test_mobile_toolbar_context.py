"""Exercise the H5 bottom bar and script-driven navigation without Flask or network access."""
from pathlib import Path
import shutil
import subprocess

from bs4 import BeautifulSoup
from jinja2 import Template


ROOT = Path(__file__).resolve().parents[1]


def test_mobile_scan_tab_tracks_rendered_mode_and_keeps_readonly_roles():
    template = Template((ROOT / 'app/templates/_mobile_app_nav.html').read_text(encoding='utf-8'))
    for role in ('admin', 'warehouse', 'finance'):
        for raw, mode in (('', 'query'), ('old', 'query'), (' query ', 'query'), (' in ', 'in'),
                          ('out', 'out'), ('check', 'check'), ('confirm', 'confirm')):
            html = template.render(current_user={'role': role}, mode=mode,
                                   request={'endpoint': 'mobile_scan', 'args': {'mode': raw}},
                                   url_for=lambda endpoint, **kw: '/' + endpoint)
            nav = BeautifulSoup(html, 'html.parser')
            keys = ['home', 'query', 'me'] if role == 'finance' else ['home', 'in', 'out', 'query', 'me']
            assert [a['data-mobile-tab'] for a in nav.select('a')] == keys
            active = [a['data-mobile-tab'] for a in nav.select('a.active[aria-current=page]')]
            assert active == ([mode] if mode in keys else []), (role, raw, mode, active)


def test_document_navigation_preserves_only_the_active_shell():
    node = shutil.which('node')
    assert node
    script = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const read = path => fs.readFileSync('app/static/js/' + path, 'utf8');
const app = read('app.js'), stock = read('pages/opening-stock.js');
const block = (source, name) => {
    const i = source.indexOf('function ' + name + '(');
    assert.ok(i >= 0, name);
    return source.slice(i, source.indexOf('\n}', i) + 2);
};
const origin = 'https://offline.invalid';
function page(path, shell) {
    let href = origin + path + shell;
    const location = {origin, get href(){return href;}, set href(value){href=new URL(value, origin).href;},
                      pathname:path, search:shell};
    let result, create;
    const document = {
        readyState:'loading', addEventListener(){}, querySelectorAll(){return [];}, getElementById(){return null;},
        querySelector(s) {
            if (s === '#wmsDocumentPage' && path.startsWith('/opening_stock/')) return {};
            if (s === 'button[data-bs-target="#addModal"]')
                return {removeAttribute(){}, addEventListener(_, fn){create=fn;}};
        },
        body:{classList:{contains:k => k==='mobile-app-page' && shell==='?mobile=1'}}
    };
    const g = {URL, URLSearchParams, document, location, history:{}, addEventListener(){},
               WMS_ACTION_MODULES:{opening_stock:{navigator:true}}};
    location.replace = location.assign = value => result = new URL(value, origin);
    g.window = g;
    vm.createContext(g);
    vm.runInContext(block(app, 'withEmbeddedParam') + '\n' + block(app, 'preserveEmbeddedUrl'), g);
    vm.runInContext(read('document-browse.js'), g);
    vm.runInContext(read('pages/mobile-app-shell.js'), g);
    vm.runInContext(stock.slice(stock.indexOf('function navigateOpeningDoc('), stock.indexOf('function deleteCurrentDoc(')), g);
    return {g, create, get:()=>result};
}
(async function(){
for (const shell of ['', '?embedded=1', '?mobile=1']) {
    const {g, get} = page('/opening_stock/1', shell);
    g.goToNewDoc();
    assert.equal(new URL(g.location.href, origin).href, origin + '/opening_stock/add' + shell);
    await g.WmsDocumentBrowse.saved('/opening_stock/2?full=1');
    assert.equal(get().pathname + get().search, '/opening_stock/2?full=1' + shell.replace('?', '&'));
    await g.WmsDocumentBrowse.saved('/opening_stock/list');
    assert.equal(get().pathname + get().search, '/opening_stock/list' + shell);
    await g.WmsDocumentBrowse.saved('/material?view=list');
    assert.equal(get().pathname + get().search, '/material?view=list' + shell.replace('?', '&'));
    const sub = page('/subcontract/issue', shell);
    sub.create();
    assert.equal(sub.get().pathname + sub.get().search, '/subcontract_issue?mode=new' + shell.replace('?', '&'));
    if (shell !== '?mobile=1') {
        assert.equal(g.WmsMobileUrl, undefined);
        continue;
    }
    for (const href of ['/api/x','/static/x','/x/export','/x/print','/download','/x?signature=a',
                        '/x?token=a','/x?sig=a','/x?embedded=1','#local','https://other.invalid/x']) {
        assert.equal(g.WmsMobileUrl(href), href);
    }
    assert.equal(g.WmsMobileUrl('/x?mobile=1&mobile=1#ok'), '/x?mobile=1#ok');
}
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
    result = subprocess.run([node, '--require', str(ROOT / 'tests/audit_regressions/network_guard.cjs'), '-'],
                            input=script, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_document_list_query_presets_keep_the_current_mobile_shell_only():
    node = shutil.which('node')
    assert node
    script = r"""
const assert = require('node:assert/strict');
const {queryUrl, clean} = require('./app/static/js/document-list-presets.js');
const names = new Set(['search','mobile','embedded']);
const mobile = new URL('https://offline.invalid/opening_stock?mobile=1&search=abc');
assert.equal(queryUrl(mobile, [], names), '/opening_stock?mobile=1');
assert.equal(queryUrl(mobile, [['search','xyz']], names), '/opening_stock?search=xyz&mobile=1');
assert.deepEqual(clean(mobile.searchParams, names), [['search','abc']]);
const legacy = [['search','xyz'],['mobile','1'],['embedded','1']];
assert.equal(queryUrl(new URL('/opening_stock', mobile), legacy, names), '/opening_stock?search=xyz');
assert.equal(queryUrl(new URL('/opening_stock?embedded=1', mobile), legacy, names),
             '/opening_stock?search=xyz&embedded=1');
"""
    result = subprocess.run([node, '--require', str(ROOT / 'tests/audit_regressions/network_guard.cjs'), '-'],
                            input=script, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr


def test_sheet_updates_visible_mobile_titles_with_the_active_document():
    node = shutil.which('node')
    assert node
    script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const src = fs.readFileSync('app/static/js/document-sheet.js','utf8');
const start = src.indexOf('history.replaceState(history.state,\'\',url.pathname + url.search);');
const end = src.indexOf('window.WmsDocumentReturn', start);
assert.ok(start > 0 && end > start);
const script = new vm.Script(src.slice(start, end));
const browser = fs.readFileSync('app/static/js/document-browse.js','utf8');
const setup = browser.indexOf('page.dataset.mode = mode;');
const crumb = browser.indexOf('const crumb =', setup);
assert.ok(setup > 0 && crumb > setup);
const mount = new vm.Script('{' + browser.slice(setup, crumb) + '}');
for (const mode of ['mobile-topbar-title', 'h5-app-page-title', 'desktop']) {
    const title = {textContent:'PI-101', set innerHTML(_) { throw Error('titles must be plain text'); }};
    const real = mode !== 'desktop';
    const context = {
        url: new URL('https://wms.invalid/out_order/2?from_push=previous'),
        history: {state: {doc:1}, replaceState(state, unused, path) { this.active = path; }},
        document: {
            title: '产品入库单 - PI-101',
            querySelectorAll(selector) { return real && selector.includes(mode) ? [title] : []; },
            querySelector(selector) { return real && selector.includes(mode) ? title : null; }
        },
        doc: {title: ''}, page: {dataset:{}}, AbortController,
    };
    context.window = context;
    vm.createContext(context);
    vm.runInContext(src, context);
    context.setTitle = context.WmsSheet.setTitle;
    for (const next of ['查看 · 销售出库 · SO-102', '其他入库单 - IN-103', '仓库 <A> & B']) {
        context.doc.title = (mode === 'h5-app-page-title' ? 'WMS · ' : '') + next;
        script.runInContext(context);
        assert.equal(context.history.active, '/out_order/2?from_push=previous');
        assert.equal(context.document.title, context.doc.title);
        assert.equal(title.textContent, real ? next : 'PI-101');
        for (const action of ['查看', '修改', '新增']) {
            context.mode = action;
            const label = next.replace(/^查看 · /, '');
            context.title = label;
            mount.runInContext(context);
            const heading = action + ' · ' + label;
            assert.equal(context.page.dataset.mode, action);
            assert.equal(context.document.title, heading);
            assert.equal(title.textContent, real ? heading : 'PI-101');
        }
    }
}
"""
    result = subprocess.run([node, '--require', str(ROOT / 'tests/audit_regressions/network_guard.cjs'), '-'],
                            input=script, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
