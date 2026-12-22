"""物料跨分类搜索、维护与导入回归（只在项目隔离测试运行时执行）。"""
from io import BytesIO
from pathlib import Path
from time import perf_counter

import pytest
from openpyxl import load_workbook
from sqlalchemy import event, text

import app as w
from tests.test_catalog_audit_20261121 import upload
from tests.test_material_category_navigation import Elements, category_case
from tests.test_material_status_toggle import _client, _seed
from services.options_cache import _POOL_CACHE, invalidate_options_pool


def test_catalog_global_keyword(category_case):
    client, parent, child = category_case
    html = client.get('/material', query_string={'category_id': child, 'page': 5, 'embedded': 1}).text
    form = html.split('id="searchForm"', 1)[1].split('</form>', 1)[0]
    params = {a['name']: a.get('value', '') for t, a in Elements(form).tags
              if t == 'input' and a.get('name') and 'disabled' not in a}
    assert 'page' not in params
    for word in ('NAV-PARENT', '父类明细', 'ＮＡＶ－ＰＡＲＥＮＴ'):
        res = client.get('/material', query_string={**params, 'search': word, 'status': 'active'},
                         follow_redirects=True)
        assert res.status_code == 200
        assert '<tbody>' in res.text, '跨分类搜索没有数据行'
        assert 'NAV-PARENT' in res.text.split('<tbody>')[1].split('</tbody>')[0]
        assert 'material-category-node active" href="' in res.text
        assert 'category_id=' not in res.text.split('/material/export?', 1)[1].split('"')[0]
        assert 'name="embedded"' in res.text


def test_global_keyword_page_and_export(category_case):
    client, parent, child = category_case
    w.db.session.add_all([w.Material(code=f'NAV-{i:02}', name=f'跨页{i}', category_id=child)
                          for i in range(10)])
    w.db.session.commit()
    query = dict(category_id=child, search='NAV-', search_scope='all', per_page=10, sort='code', order='asc')
    html = client.get('/material', query_string=query, follow_redirects=True).text
    links = [a['href'] for t, a in Elements(html).tags if t == 'a' and 'href' in a]
    page = next(url for url in links if 'page=2' in url and '/material?' in url)
    export = next(url for url in links if '/material/export?' in url)
    for url in (page, export):
        assert 'search_scope=all' in url and 'category_id=' not in url
    assert 'NAV-PARENT' in client.get(page).text.split('<tbody>')[1].split('</tbody>')[0]
    for response in (client.get(export), client.get('/material/export', query_string=query)):
        rows = list(load_workbook(BytesIO(response.data)).active.values)[1:]
        assert len(rows) == 12 and 'NAV-PARENT' in {row[0] for row in rows}


def test_global_keyword_preserves_explicit_filters(category_case):
    client, parent, child = category_case
    for code, state, stock, location in (
        ('KEEP-1', 'inactive', -1, 'A'), ('KEEP-2', 'active', -1, 'A'),
        ('KEEP-3', 'inactive', 0, 'A'), ('KEEP-4', 'inactive', -1, ''),
    ):
        w.db.session.add(w.Material(code=code, name=code, category_id=parent,
                                    status=state, stock=stock, storage_location=location))
    w.db.session.commit()
    filters = dict(search='KEEP-', status='inactive', stock_filter='negative',
                   location_filter='filled', sort='name', order='desc', per_page='10')
    result = client.get('/material', query_string=dict(filters, category_id=child, page=3,
                                                       search_scope='all'), follow_redirects=True)
    assert result.request.args.to_dict() == filters
    body = result.text.split('<tbody>')[1].split('</tbody>')[0]
    assert 'KEEP-1' in body and all(f'KEEP-{n}' not in body for n in (2, 3, 4))
    link = next(a['href'] for t, a in Elements(result.text).tags
                if t == 'a' and '/material/export?' in a.get('href', ''))
    rows = list(load_workbook(BytesIO(client.get(link).data)).active.values)
    assert [row[0] for row in rows[1:]] == ['KEEP-1']


@pytest.mark.parametrize('word', ['%', '_'])
def test_literal_search_export(word):
    client = _client()
    _seed('MATCH', '零件' + word)
    _seed('OTHER', '零件X')
    params = {'search': word}
    body = client.get('/material', query_string=params).text.split('<tbody>')[1].split('</tbody>')[0]
    assert 'MATCH' in body and 'OTHER' not in body
    book = load_workbook(BytesIO(client.get('/material/export', query_string=params).data))
    assert list(book.active.values)[1:][0][0] == 'MATCH' and book.active.max_row == 2


def test_legacy_active_material():
    client = _client()
    _seed('OLD', status='')
    for url in ('/material', '/material/export'):
        res = client.get(url, query_string={'search': 'OLD'})
        if url.endswith('export'):
            assert load_workbook(BytesIO(res.data)).active['A2'].value == 'OLD'
        else:
            assert '<tbody>' in res.text, '空状态老物料没有被计入启用'
            assert 'OLD' in res.text.split('<tbody>')[1].split('</tbody>')[0]


@pytest.mark.parametrize('field,value', [
    ('category_id', '999999'), ('unit_id', '999999'), ('supplier_id', '999999'),
    ('max_stock', '-1'), ('max_stock', '100000000'), ('max_stock', 'nan'),
    ('max_stock', 'inf'), ('expiry_date', '2026-02-29'), ('expiry_date', '2026-1-1'),
])
@pytest.mark.parametrize('action', ['add', 'edit'])
def test_reject_invalid_material(action, field, value):
    client = _client()
    data = dict(code='BAD', name='不合法', **{field: value})
    url = '/material/add'
    if action == 'edit':
        mid = _seed('BAD', '未修改')
        url = f'/material/edit/{mid}'
        data['edit_revision'] = client.get(f'/material/{mid}').json['material']['edit_revision']
    res = client.post(url, data=data)
    assert res.json['status'] == 'error', res.json
    with w.app.app_context():
        assert not w.Material.query.filter_by(name='不合法').count()


def test_hidden_price_and_copy():
    client = _client()
    mid = _seed('PR1')
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.get(w.Material, mid).price = 75.86
        w.db.session.commit()
    html = client.get('/material').text
    assert 'id="edit_price"' not in html and 'id="add_price"' not in html
    assert 'price' not in client.post(f'/material/{mid}/copy').json['material']
    m = client.get(f'/material/{mid}').json['material']
    res = client.post(f'/material/edit/{mid}', data=dict(
        name=m['name'], code=m['code'], remark='更新备注', edit_revision=m['edit_revision']))
    assert res.json['status'] == 'success'
    with w.app.app_context():
        assert w.db.session.get(w.Material, mid).price == 75.86
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    assert client.post(f'/material/{mid}/copy').json['material']['price'] == 75.86
    assert 'id="edit_price"' in client.get('/material').text


def test_status_refresh_and_legacy_label():
    client = _client()
    mid = _seed('C1')
    try:
        for state in ('inactive', 'active'):
            _POOL_CACHE.update(material=(), material_all=())
            assert client.post(f'/material/{mid}/set_status', data={'status': state}).status_code == 200
            assert not {'material', 'material_all'}.intersection(_POOL_CACHE)
    finally:
        invalidate_options_pool('material')
    res = client.get('/material/print_label?code=C1')
    assert res.status_code == 302 and res.location == f'/label/batch_print?ids={mid}'


def test_tab_in_material_key():
    client = _client()
    _seed('TAB1', '端\t子', 'A\tB', 'X\tY')
    with w.app.app_context():
        assert w.db.session.execute(text("SELECT " + w.MATERIAL_DEDUPE_KEY_SQL.format(col="char(9) || 'A'"))
                                    ).scalar() == 'a'
    assert client.post('/material/add', data=dict(
        code='TAB2', name='端子', spec='ab', brand='xy')).json['status'] == 'error'


def test_import_preserves_zero_and_batch_similarity():
    client = _client()
    res = upload(client, '/material/import', ['物料编码', '物料名称', '品牌', '规格', '库位', '单位'],
                 [0, 0, 0, 0, 0, 0], ['B', 0, '另牌', 0], ['C', 0, '另牌', 0])
    assert res.json['count'] == 2 and '疑似' in res.json['warnings'], res.json
    with w.app.app_context():
        m = w.Material.query.filter_by(code='0').one()
        assert (m.name, m.brand, m.spec, m.storage_location, m.unit.name) == ('0',) * 5


@pytest.mark.parametrize('size', [10, 100])
def test_import_scans(size, record_property):
    client = _client()
    with w.app.app_context():
        engine = w.db.engine
        w.db.session.add_all(w.Material(code=f'BASE{i}', name=f'已有{i}') for i in range(200))
        w.db.session.commit()
    queries = []

    def track(conn, cursor, statement, parameters, context, executemany):
        if 'FROM MATERIAL ' in ' '.join(statement.upper().split()) + ' ':
            queries.append(statement)

    event.listen(engine, 'before_cursor_execute', track)
    start = perf_counter()
    try:
        res = upload(client, '/material/import', ['物料编码', '物料名称'],
                     *[(f'P{i}', f'样品{i}') for i in range(size)])
    finally:
        event.remove(engine, 'before_cursor_execute', track)
    record_property('material_selects', len(queries))
    record_property('seconds', round(perf_counter() - start, 3))
    assert res.json['count'] == size, res.json
    assert len(queries) <= 3, len(queries)


def test_material_form_guards():
    base = Path(__file__).resolve().parents[1] / 'app'
    js = (base / 'static/js/pages/material-list.js').read_text(encoding='utf8')
    html = (base / 'templates/material.html').read_text(encoding='utf8')
    alert = next(a for t, a in Elements(html).tags if a.get('id') == 'add_alert_days')
    assert (alert['min'], alert.get('max'), alert.get('step')) == ('1', '3650', '1')
    assert '供应属性、提前期(天)、最低库存、安全库存' in html
    assert 'escapeAttr(item.id)' in js
    for field in ('edit_price', 'add_price'):
        assert f"setInputValueIfExists('{field}'" in js
    copy = js.split('window.copyMaterial =', 1)[1].split('.catch(', 1)[0]
    assert 'hidden.bs.modal' in copy and 'setTimeout(' not in copy
