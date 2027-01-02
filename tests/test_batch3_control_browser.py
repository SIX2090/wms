"""在隔离应用生成页面和真实请求，禁网 Edge 操作同一份控件。"""
from pathlib import Path
from urllib.parse import urlsplit

if __name__ != '__main__':
    from bs4 import BeautifulSoup
    from tests.accuracy_browser_replay import save_replay
    import app as w
    from tests.test_batch3 import _plan, _view, _post, engineering_case, receipt_case
    from tests.test_saved_subcontract_service import workshop


def test_pack_controllers_use_sheet_token():
    static = Path(__file__).resolve().parents[1] / 'app'
    marker = '{% if sheet_token|default("") %}<!--controller:{{ sheet_token }}-->{% endif %}'
    for page in ('purchase_order_add', 'in_order_add', 'out_order_add', '_material_control'):
        source = (static / 'templates' / (page + '.html')).read_text(encoding='utf-8')
        line, = [s for s in source.splitlines() if 'js/material-pack.js' in s or 'js/material-control.js' in s]
        assert marker + '<script' in line, page


def test_material_control_replay(workshop, engineering_case, tmp_path):
    client, form, _, _, mid = workshop
    vid = form['subcontract_order_id']
    client, root, rev, wid, rid = _plan(engineering_case, issued=10)
    result = client.post('/subcontract/issue/add', data=form, headers={'X-Idempotency-Key': 'ui-vendor'})
    assert result.status_code == 200, result.json
    with w.app.app_context():
        unit = w.Unit(name='箱', code='CONTROL-BOX')
        w.db.session.add(unit)
        w.db.session.commit()
        uid = unit.id
    views = {}
    for scope, path, key in [('pack', '/material', mid), ('work', f'/work_order/{wid}', wid),
                             ('vendor', f'/subcontract/{vid}', vid), ('project', root + f'?work_order={wid}', wid)]:
        page = client.get(path)
        assert page.status_code == 200, (path, page.status_code)
        control = BeautifulSoup(page.data, 'html.parser').select_one('[data-material-control]')
        assert control, path
        if scope == 'project':
            assert int(control['data-key']) == wid
            continue
        before = _view(client, scope, key)
        if scope == 'pack':
            html = str(control)
            payload = dict(action='pack', unit=str(uid), ratio='12', barcode='CASE-12', purpose='both')
            result = _post(client, f'/api/material-control/pack/{mid}', dict(token=before['token'], **payload), 'ui-pkg')
        else:
            html = str(control)
            if scope == 'work':
                payload = dict(action='usage', line=before['rows'][0]['line'], consumed='8',
                               balance='2', recover='0', scrap='0')
            else:
                payload = dict(action='count', material=mid, balance='1', transit='0', reason='未冻结')
            result = _post(client, f'/api/material-control/{scope}/{key}', dict(token=before['token'], **payload), scope)
        views[scope] = dict(html=html, before=before, after=_view(client, scope, key), key=key,
                            expected=dict(token=before['token'], **payload), result=result)
    views['packages'] = client.get('/api/material-control/packages?code=RETRY&purpose=purchase').json
    save_replay(tmp_path, 'control', views)


def check_pack_draft(page, data, js):
    """Use the real local draft and packaging scripts, without a business server."""
    from playwright.sync_api import expect
    from urllib.parse import parse_qs
    scripts = {name: (js / (name + '.js')).read_text(encoding='utf-8')
               for name in ('api', 'document-draft-autosave', 'material-pack')}
    stale = False

    def fixture(route):
        url = urlsplit(route.request.url)
        if url.path == '/api/material-control/packages':
            params = parse_qs(url.query)
            assert params['code'] == ['RETRY']
            if params['purpose'] == ['return']:
                assert params['source'] == ['42']
            return route.fulfill(json={**data['packages'], 'rows': []} if stale else data['packages'])
        purpose = url.path[1:]
        if purpose not in ('purchase', 'receipt', 'return'):
            return route.abort()
        html = """<meta charset="utf-8"><form id="entry"><table><tbody id="lines"><tr>
            <td data-column-key="material_code"><input class="material-code" value="RETRY"></td>
            <td data-column-key="quantity"><input class="material-qty"></td>
            <td data-column-key="price"><input class="material-price"></td>
            <td><input type="hidden" class="line-source-in-item-id" value="42"></td>
            </tr></tbody></table></form>"""
        html += '<script>' + scripts['api'] + '</script><script>' + scripts['document-draft-autosave'] + '</script>'
        html += '<script data-purpose="' + purpose + '">' + scripts['material-pack'] + '</script>'
        html += """<script>window.guard=WMS.DocumentDraft.attach({form:'entry',bodyId:'lines',scope:location.pathname});
                   window.pack=()=>WMS.packInput(document.querySelector('tr'));</script>"""
        return route.fulfill(content_type='text/html; charset=utf-8', body=html)

    page.route('https://wms.invalid/**', fixture)
    for purpose in ('purchase', 'receipt', 'return'):
        stale = False
        page.goto('https://wms.invalid/' + purpose)
        qty = page.locator('.material-qty')
        qty.focus()
        page.locator('[data-pack] select').select_option(index=1)
        qty.fill('2')
        page.locator('.material-price').fill('120')
        page.locator('[data-pack] input').fill('CASE-12')
        saved = page.evaluate('() => {guard.saveNow(); return pack()}')
        assert saved['pack_id'] and saved['pack_barcode'] == 'CASE-12'
        page.reload()
        page.evaluate('() => guard.restore()')
        expect(qty).to_have_value('2')
        assert page.evaluate("() => !!pack().pack_id"), '包装草稿不能把 2 箱恢复为 2 件'
        expect(page.locator('[data-pack] small')).to_contain_text('库存 24')
        expect(page.locator('.material-price')).to_have_value('120')
        assert page.evaluate('() => pack()') == saved
        page.evaluate('() => guard.saveNow()')
        stale = True
        page.reload()
        page.evaluate('() => guard.restore()')
        expect(qty).to_have_value('')
        expect(page.locator('.material-price')).to_have_value('')
        expect(page.locator('small[data-pack]')).to_contain_text('重新选择')
        page.evaluate('() => guard.clear()')


def exercise(page, data):
    from playwright.sync_api import expect
    js = Path(__file__).resolve().parents[1] / 'app/static/js'
    common = (js / 'api.js').read_text(encoding='utf-8')
    script = (js / 'material-control.js').read_text(encoding='utf-8')
    packs = (js / 'material-pack.js').read_text(encoding='utf-8')
    posted = []

    def respond(route):
        req = route.request
        path = urlsplit(req.url).path
        if path == '/api/material-control/packages':
            return route.fulfill(json=data['packages'])
        if path.startswith('/api/material-control/'):
            scope = path.split('/')[-2]
            view = data[scope]
            if req.method == 'POST':
                assert req.post_data_json == view['expected'], req.post_data_json
                posted.append(scope)
                return route.fulfill(json=view['result'])
            return route.fulfill(json=view['after' if scope in posted else 'before'])
        if path[1:] not in data:
            return route.abort()
        view = data[path[1:]]
        html = '<meta charset="utf-8"><input id="edit_id" value="' + str(view['key']) + '">' + view['html']
        html += '<table><tr><td><input class="material-code" value="RETRY"></td><td><input class="material-qty"></td></tr></table>'
        return route.fulfill(content_type='text/html; charset=utf-8', body=html + '<script>' + common +
                             '</script><script>' + script + '</script><script data-purpose="purchase">' + packs + '</script>')

    page.route('**/*', respond)
    for scope in ('pack', 'work', 'vendor'):
        page.goto('https://wms.invalid/' + scope)
        page.locator('summary').first.click()
        fields = {'pack':dict(ratio='12', barcode='CASE-12'), 'work':dict(consumed='8', balance='2'),
                  'vendor':dict(balance='1', reason='未冻结')}[scope]
        if scope == 'pack':
            page.locator('[data-field=unit]').select_option(data[scope]['expected']['unit'])
        for name, value in fields.items():
            page.locator('[data-field=' + name + ']').first.fill(value)
        page.get_by_role('button', name='添加' if scope == 'pack' else '保存核对', exact=True).first.click()
        expect(page.locator('[role=status]')).to_contain_text('已保存')
        if scope == 'pack':
            page.locator('.material-qty').focus()
            page.locator('[data-pack] select').select_option(index=1)
            page.locator('.material-qty').fill('2')
            expect(page.locator('[data-pack] small')).to_contain_text('库存 24')
        elif scope == 'work':
            expect(page.locator('[data-body]')).to_contain_text('已核清')
    assert posted == ['pack', 'work', 'vendor']
    check_pack_draft(page, data, js)
    return dict(posted=posted, preview=24, drafts=['purchase', 'receipt', 'return'], invalidated=True)


if __name__ == '__main__':
    from accuracy_browser_replay import replay
    replay('control', exercise)
