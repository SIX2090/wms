# -*- coding: utf-8 -*-
"""报表流式 Excel 下载响应与模板打印一致性契约测试（app/services/report_excel_download.py）。"""
from __future__ import annotations

import io
from datetime import date
from urllib.parse import unquote

import pytest
from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

import app as m
from services.report_excel_download import _build_report_excel_download


def test_streaming_batches_price_hiding_truncation_and_filename():
    columns = [
        {'field': 'code', 'title': '编码'},
        {'field': 'quantity', 'title': '数量', 'type': 'number'},
        {'field': 'amount', 'title': '金额', 'type': 'money'},
        {'field': 'status', 'title': '状态', 'type': 'status'},
    ]
    progress = []

    def _stream_batches(_kind, _filters):
        progress.append('batch-1')
        yield columns, [{'code': '0010', 'quantity': 2.5, 'amount': 25.0, 'status': 'completed'}]
        progress.append('batch-2')
        yield columns, [{'code': '0020', 'quantity': 0, 'amount': 0.0, 'status': 'pending'}]

    with m.app.test_request_context():
        resp = _build_report_excel_download(
            'summary',
            {'include_prices': False, 'status': 'pending'},
            iter_batches_fn=_stream_batches,
            truncation_fn=lambda _kind, written: (True, 50010) if written == 2 else (False, written),
            get_definition_fn=lambda *_: {'title': '汇总/测试*表[超长标题截断检查1234567890]'},
        )
        assert progress == ['batch-1', 'batch-2']
        resp.direct_passthrough = False
        disposition = unquote(resp.headers.get('Content-Disposition', ''))
        assert 'summary_仅草稿_' in disposition and '.xlsx' in disposition

        wb = load_workbook(io.BytesIO(resp.get_data()))
        ws = wb.active
        assert len(ws.title) <= 31 and '/' not in ws.title and '*' not in ws.title
        rows = list(ws.iter_rows(values_only=True))
        assert rows[0] == ('编码', '数量', '状态')
        assert rows[1] == ('0010', 2.5, '已完成')
        assert rows[2] == ('0020', 0, '待处理')
        assert '导出截断提示' in str(rows[-1][0]) and '50010' in str(rows[-1][0])

        with pytest.raises(ValueError, match='unsupported report type'):
            _build_report_excel_download(
                'empty_generator',
                {},
                iter_batches_fn=lambda *_: iter(()),
            )


def test_real_excel_download_and_print_excel_consistency(monkeypatch):
    monkeypatch.setitem(m.app.config, 'TESTING', True)
    monkeypatch.setitem(m.app.config, 'WTF_CSRF_ENABLED', False)
    with m.app.app_context():
        m.db.session.remove()
        m.db.drop_all()
        m.db.create_all()
        wh = m.Warehouse(code='WH-DL', name='下载验证仓', status='active', is_default=True)
        unit = m.Unit(code='PCS', name='件')
        user = m.User(
            username='dl_admin',
            password_hash=generate_password_hash('Pass1234!'),
            role='admin',
            must_change_password=False,
        )
        m.db.session.add_all([wh, unit, user])
        m.db.session.flush()
        mat = m.Material(code='0088', name='精密轴承', spec='6204', unit_id=unit.id, price=12.5, stock=0)
        m.db.session.add(mat)
        m.db.session.flush()
        order = m.InOrder(
            order_no='IN-DL-01',
            warehouse='下载验证仓',
            business_type='采购入库',
            status='completed',
            date=date(2026, 12, 20),
            total_amount=37.5,
        )
        m.db.session.add(order)
        m.db.session.flush()
        m.db.session.add(
            m.InOrderItem(
                in_order_id=order.id,
                material_id=mat.id,
                quantity=3.0,
                price=12.5,
                amount=37.5,
            )
        )
        m.db.session.add(m.SystemSetting(key='price_dimension_enabled', value='1'))
        m.db.session.commit()
        wh_id = wh.id

    client = m.app.test_client()
    assert client.post('/login', data={'username': 'dl_admin', 'password': 'Pass1234!'}).status_code == 302

    bad = client.get(f'/report/api/unknown_kind?export=excel&warehouse_id={wh_id}')
    assert bad.status_code == 400

    dl = client.get(f'/report/api/in_detail?export=excel&warehouse_id={wh_id}')
    assert dl.status_code == 200
    dl_wb = load_workbook(io.BytesIO(dl.data))
    dl_rows = list(dl_wb.active.iter_rows(values_only=True))
    dl_headers = list(dl_rows[0])
    assert dl_rows[1][dl_headers.index('物料编码')] == '0088'
    assert dl_rows[1][dl_headers.index('数量')] == 3
    assert dl_rows[1][dl_headers.index('金额')] == 37.5
    assert dl_rows[1][dl_headers.index('状态')] == '已完成'

    pr = client.get(f'/report/in_detail/print_excel?warehouse_id={wh_id}')
    assert pr.status_code == 200
    pr_texts = [
        c for r in load_workbook(io.BytesIO(pr.data)).active.iter_rows(values_only=True) for c in r if c is not None
    ]
    assert 'IN-DL-01' in pr_texts and '0088' in pr_texts and 37.5 in pr_texts

    with m.app.app_context():
        setting = m.SystemSetting.query.filter_by(key='price_dimension_enabled').one()
        setting.value = '0'
        m.db.session.commit()
    dl_masked = client.get(f'/report/api/in_detail?export=excel&warehouse_id={wh_id}')
    assert dl_masked.status_code == 200
    masked_rows = list(load_workbook(io.BytesIO(dl_masked.data)).active.iter_rows(values_only=True))
    masked_headers = list(masked_rows[0])
    assert '单价' not in masked_headers and '金额' not in masked_headers
    assert 37.5 not in masked_rows[1]
