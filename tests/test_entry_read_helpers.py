"""入口拆分前后同一组行为契约，数据库只使用隔离内存场景和 tmp_path。"""
from contextlib import closing
import sqlite3

from bs4 import BeautifulSoup
from flask import render_template, url_for
import pytest

import app as w
from services.native_api_bindings import native_api_bindings
from tests.test_bug_2026_09_13_002_warehouse_deductions import scene


def test_mobile_paginate(scene):
    """实际绑定、过滤后的全集计数、默认值、截断和末页必须同时正确。"""
    records = [w.Material(code=f'PAGE-{i:03}', name=f'分页物料{i}') for i in range(105)]
    w.db.session.add_all(records)
    w.db.session.flush()
    query = w.Material.query.filter(w.Material.code.like('PAGE-%')).order_by(w.Material.code)
    api = native_api_bindings()
    assert api.mobile_api_page_size_default() == 20
    assert api.mobile_api_page_size_max() == 100
    assert w._mobile_paginate(query, None, None) == {
        'items': records[:20], 'page': 1, 'page_size': 20, 'total': 105, 'total_pages': 6,
    }
    assert api.mobile_paginate(query, -1, -1) == {
        'items': records[:1], 'page': 1, 'page_size': 1, 'total': 105, 'total_pages': 105,
    }
    first = api.mobile_paginate(query, 0, 999)
    assert first == {
        'items': records[:100], 'page': 1, 'page_size': 100, 'total': 105, 'total_pages': 2,
    }
    last = api.mobile_paginate(query, first['total_pages'], 999)
    assert last == {
        'items': records[100:], 'page': 2, 'page_size': 100, 'total': 105, 'total_pages': 2,
    }
    assert first['items'] + last['items'] == records
    assert api.mobile_paginate(query, 7, 0) == {
        'items': [], 'page': 7, 'page_size': 20, 'total': 105, 'total_pages': 6,
    }
    assert api.mobile_paginate(query.filter(w.Material.id < 0), 1, 10) == {
        'items': [], 'page': 1, 'page_size': 10, 'total': 0, 'total_pages': 0,
    }


@pytest.mark.parametrize('mode,model,kind,other', [
    ('in', w.InOrder, '其他入库', '采购入库'),
    ('out', w.OutOrder, '其他出库', '销售出库'),
])
def test_other_order_navigation(scene, mode, model, kind, other):
    """夹入异类单据，检验实际 Jinja 注入、嵌入状态传递和首末张禁用。"""
    _, warehouse, _, _ = scene
    rows = [model(order_no=f'ORDER-{i}', warehouse=warehouse.name, status='pending',
                  business_type=kind if i % 2 == 0 else other) for i in range(9)]
    w.db.session.add_all(rows)
    w.db.session.flush()
    endpoint = f'{mode}_order_detail'
    with w.app.test_request_context('/?embedded=1&search=ignore'):
        expected = {key: url_for(endpoint, id=rows[i].id, embedded='1')
                    for key, i in [('first', 0), ('prev', 2), ('next', 6), ('last', 8)]}
        assert w._other_order_navigation(mode, rows[4].id) == expected
        html = render_template('_other_order_navigation.html', nav_mode=mode, nav_id=rows[4].id)
        links = BeautifulSoup(html, 'html.parser').select('a[data-order-nav]')
        assert len(links) == 4
        assert {a['data-order-nav']: a['href'] for a in links} == expected
        for index, disabled in [(0, {'first', 'prev'}), (8, {'next', 'last'})]:
            html = render_template('_other_order_navigation.html', nav_mode=mode, nav_id=rows[index].id)
            buttons = BeautifulSoup(html, 'html.parser').select('button[data-order-nav][disabled]')
            assert {b['data-order-nav'] for b in buttons} == disabled
    with w.app.test_request_context('/'):
        assert w._other_order_navigation(mode) == {
            'first': url_for(endpoint, id=rows[0].id), 'prev': None,
            'next': None, 'last': url_for(endpoint, id=rows[8].id),
        }


def test_find_material_dedupe_conflicts(scene):
    """与索引同一去空白和大小写口径，读取冲突不提交调用方事务。"""
    first = w.Material(code='DUP-1', name='端 子', spec='A\tB', brand='XY')
    second = w.Material(code='DUP-2', name='端子', spec='ab', brand='x　y', status='inactive')
    different = w.Material(code='DUP-3', name='端子', spec='ab', brand='other')
    w.db.session.add_all([first, second, different])
    w.db.session.flush()
    assert w.find_material_dedupe_conflicts(limit=0) == []
    group, = w.find_material_dedupe_conflicts(limit='1')
    assert (group['name'], group['spec'], group['brand'], group['count']) == ('端子', 'ab', 'xy', 2)
    assert set(group['codes']) == {'DUP-1', 'DUP-2'}
    assert set(group['ids']) == {first.id, second.id}
    w.db.session.rollback()
    assert w.Material.query.filter(w.Material.code.like('DUP-%')).count() == 0


@pytest.mark.parametrize('raw,seconds', [(None, 600), ('', 600), ('invalid', 600),
                                         ('-15', 0), ('0', 0), (' 75 ', 75)])
def test_startup_backup_interval_seconds(monkeypatch, raw, seconds):
    key = 'WMS_STARTUP_BACKUP_MIN_INTERVAL_SECONDS'
    if raw is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, raw)
    assert w._startup_backup_interval_seconds() == seconds


def test_sqlite_table_has_print_job(tmp_path):
    path = tmp_path / 'synthetic.db'
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('CREATE TABLE old_print_job(id INTEGER)')
    assert w._sqlite_table_has_print_job(str(path)) is False
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('CREATE TABLE print_job(id INTEGER)')
    snapshot = path.read_bytes()
    assert w._sqlite_table_has_print_job(str(path)) is True
    assert path.read_bytes() == snapshot
    path.write_bytes(b'not a SQLite database')
    assert w._sqlite_table_has_print_job(str(path)) is False
    assert path.read_bytes() == b'not a SQLite database'
