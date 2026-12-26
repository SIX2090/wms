"""Use rendered controls and actual callbacks to verify audited order destinations."""

import json
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.frontend_page_source import in_order_add_data
from tests.test_menu_document_regressions import menu_documents, soup
from tests.test_out_order_complete_continue_runtime import function


ROOT = Path(__file__).resolve().parents[1]
ORDER_LINKS = (
    ('in_order', '采购入库', '/in_order/add', '/in_order?type=purchase_in'),
    ('in_order', '产品入库', '/in_order/add?type=product', '/in_order?type=product_in'),
    ('in_order', '其他入库', '/other_in_order/add', '/other_in_order'),
    ('in_order', '销售退货入库', '/in_order/add?type=sales_return', '/in_order?type=sales_return'),
    ('out_order', '领料单', '/out_order/add', '/out_order'),
    ('out_order', '销售出库', '/out_order/add?type=sale', '/out_order?type=sale'),
    ('out_order', '其他出库', '/other_out_order/add', '/other_out_order'),
    ('out_order', '采购退货出库', '/out_order/add?type=purchase_return', '/out_order?type=purchase_return'),
)


def assert_destination(actual, expected, embedded=False):
    got, wanted = urlsplit(actual), urlsplit(expected)
    assert (got.scheme, got.netloc) in (('', ''), ('http', 'fixture'))
    assert got.path == wanted.path
    actual_params = parse_qs(got.query)
    if embedded:
        assert actual_params.pop('embedded') == ['1']
    assert actual_params == parse_qs(wanted.query)


@pytest.mark.parametrize('kind,business,add_url,list_url', ORDER_LINKS)
def test_order_entry_return_keeps_business(menu_documents, kind, business, add_url, list_url):
    clients, _ = menu_documents
    client = clients()
    page = soup(client.get(add_url, follow_redirects=True))
    back = page.select_one('a[data-wms-back]')
    assert back, business
    assert_destination(back['href'], list_url)
    result = soup(client.get(back['href']))
    assert ('领料' if business == '领料单' else business) in result.title.text


@pytest.mark.parametrize('kind,business,add_url,list_url', ORDER_LINKS)
def test_order_entry_continue_keeps_business(menu_documents, kind, business, add_url, list_url):
    clients, _ = menu_documents
    client = clients()
    entry = client.get(add_url)
    if business == '销售退货入库':
        assert entry.status_code == 302
        assert_destination(entry.location, '/sales/returns/new')
        dedicated = soup(client.get(entry.location))
        assert business in dedicated.title.text
        assert '查找已完成销售出库' in dedicated.get_text()
        return
    if kind == 'in_order':
        return_add = in_order_add_data(entry.text)['returnAddUrl']
    else:
        from tests.template_config import read_config
        from tests.frontend_page_source import page_html_source
        assert 'const returnAddUrl = outAddConfig.returnAddUrl;' in page_html_source(entry.text)
        return_add = read_config(entry.text, 'outAddConfigData')['returnAddUrl']
    assert_destination(return_add, add_url)
    assert business in soup(client.get(return_add)).title.text


@pytest.mark.parametrize('kind,business,add_url,list_url', ORDER_LINKS)
@pytest.mark.parametrize('embedded', [False, True])
def test_deleted_order_returns_to_its_business_list(menu_documents, kind, business, add_url, list_url, embedded):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required for actual order delete callbacks')
    clients, ids = menu_documents
    client = clients()
    order_id = ids[kind][business][0]
    detail_path = f'/{kind}/{order_id}'
    page = client.get(detail_path, query_string={'embedded': '1'} if embedded else {})
    html = soup(page)
    back = next(a for a in html.find_all('a') if a.get_text(strip=True) == '返回')
    shared = (ROOT / 'app/static/js/app.js').read_text(encoding='utf-8')
    product_name = 'doDeleteIn' if kind == 'in_order' else 'deleteOrder'
    from tests.template_config import read_config
    cfg = kind.split('_')[0] + 'DetailConfig'
    product = f'const {cfg} = {json.dumps(read_config(page.text, cfg + "Data"))};\n' + function(page.text, product_name)
    script = r'''
const fs = require('node:fs'), vm = require('node:vm');
const p = JSON.parse(fs.readFileSync(0, 'utf8'));
const sent = [], opened = [];
const link = {href: 'http://fixture' + p.back, getAttribute: () => p.back};
const location = {
    origin: 'http://fixture', pathname: p.path, search: p.embedded ? '?embedded=1' : '',
    href: p.path, replace(url) { this.href = url; }
};
const document = {
    body: {classList: {contains: name => name === 'embedded-page' && p.embedded}},
    querySelector: query => query.includes('data-wms-back') ? link : null
};
const ctx = {
    document, location, URL, URLSearchParams, setTimeout: callback => callback(),
    _showConfirm: () => Promise.resolve(true), _showToast() {}, showToast() {},
    WMS: {api: {postRaw(url) { sent.push(url); return Promise.resolve({status: 'success'}); }}}
};
ctx.window = ctx;
ctx.parent = p.embedded ? {WmsTabs: {open(url, title) { opened.push([url, title]); }}} : ctx;
vm.createContext(ctx);
vm.runInContext(p.helpers + p.product, ctx);
ctx[p.fn](p.id, ctx.showToast);
setImmediate(() => process.stdout.write(JSON.stringify({sent, opened, href: location.href})));
'''
    runtime = subprocess.run(
        [node, '-e', script],
        input=json.dumps(dict(
            path=detail_path, id=order_id, back=back['href'], embedded=embedded, fn=product_name,
            helpers='\n'.join(function(shared, name) for name in ('withEmbeddedParam', 'preserveEmbeddedUrl')) + '\n',
            product=product,
        )),
        capture_output=True, text=True, encoding='utf-8', timeout=15,
    )
    assert runtime.returncode == 0, runtime.stderr
    result = json.loads(runtime.stdout)
    assert result['sent'] == [detail_path + '/delete']
    assert_destination(result['href'], list_url, embedded)
