"""Same list, business type and warehouse across repeated document navigation."""
from datetime import date
from pathlib import Path
import shutil
import subprocess

import pytest

from tests.test_document_scope_20261218 import outbound, query_case, w


def nav(case, module='out_order', **args):
    resp = case[0].get('/api/document_navigation/' + module, query_string=args)
    assert resp.status_code == 200, (module, resp.get_data(as_text=True)[:200])
    return resp.get_json()


def test_registry_and_list_queries(query_case):
    assert set(w.DOCUMENT_NAVIGATION_MODULES) == set(
        'in_order out_order after_sale_out purchase_order purchase_request opening_stock '
        'sales sales_shipment sales_quote subcontract subcontract_issue subcontract_receive '
        'requisition work_order mrp bom adjustment check transfer'.split())
    for key in w.DOCUMENT_NAVIGATION_MODULES:
        for params in ({'nav_scope': 1}, {'nav_list': 1}):
            assert nav(query_case, key, **params)['status'] == 'success'


def test_warehouse_and_line_dedup(query_case):
    first = outbound(query_case, 'T-FIRST', '领料单', 3)
    outbound(query_case, 'T-OTHER', '领料单', wh=3)
    outbound(query_case, 'T-MISC', '其他出库')
    second = outbound(query_case, 'T-SECOND', 'Android扫码出库')
    outbound(query_case, 'T-DRAFT', '领料单', state='pending')
    args = dict(nav_list=1, status='completed', warehouse_id=query_case[2].id, sort='order_no', order='asc')
    data = nav(query_case, current_id=second.id, **args)
    assert data['total'] == 2 and data['position'] == 2
    assert data['prev_id'] == first.id and data['next_id'] is None
    args['order'] = 'desc'
    assert nav(query_case, current_id=second.id, **args)['next_id'] == first.id
    assert nav(query_case, current_id=second.id, nav_scope=1)['prev_id'] == first.id
    assert nav(query_case, current_id=second.id, warehouse_id=query_case[2].id)['prev_id'] == first.id
    assert nav(query_case, current_id=second.id, nav_scope=1, nav_only=1)['list'] == []
    assert query_case[0].get('/api/document_navigation/out_order?warehouse_id=-1').status_code == 400


def test_over_eighty(query_case):
    for i in range(84):
        w.db.session.add(w.OutOrder(order_no=f'PAGE-{i:03}', business_type='领料单',
                                    date=date.today(), warehouse=query_case[2].name, status='completed'))
    w.db.session.commit()
    r = nav(query_case, nav_q='PAGE-', nav_page=2)
    assert len(r['list']) == 4 and r['total'] == 84
    assert r['list'][-1]['no'] == 'PAGE-083'
    mid = r['list'][0]['id']
    assert nav(query_case, current_id=mid, nav_q='PAGE-')['position'] == 81


def test_purchase_order_and_inbound(query_case):
    inbound = nav(query_case, 'in_order', nav_list=1, warehouse_id=query_case[2].id,
                  date_start=date.today().isoformat(), date_end=date.today().isoformat(), status='completed')
    assert [row['no'] for row in inbound['list']] == ['QA-IN-1']
    po = nav(query_case, 'purchase_order', nav_scope=1)
    assert po['last_id'] == query_case[7].id
    assert po['list'][0]['url'] == '/purchase_order/' + str(query_case[7].id)
    query_case[1].role = 'sales'
    w.db.session.commit()
    for suffix in ['', '?nav_list=1', '?q=QA']:
        assert query_case[0].get('/api/document_navigation/purchase_order'+suffix).status_code == 403


def test_types_cannot_drift_on_adjacent_clicks(query_case):
    for module, kinds in [('out_order', ('领料单', '销售出库', '其他出库', '采购退货出库')),
                          ('in_order', ('采购入库', '产品入库', '其他入库', '销售退货入库'))]:
        groups = {kind: [] for kind in kinds}
        for i in range(3):
            for j, kind in enumerate(kinds):
                model = w.InOrder if module == 'in_order' else w.OutOrder
                order = model(order_no=f'NAV-{i}-{j}', business_type=kind, date=date.today(),
                              warehouse=query_case[2].name, status='completed')
                w.db.session.add(order)
                w.db.session.flush()
                groups[kind].append(order.id)
        w.db.session.commit()
        for kind, (first, second, last) in groups.items():
            opts = dict(nav_scope=1, warehouse_id=query_case[2].id, nav_only=1, nav_q='NAV-')
            assert nav(query_case, module, business_type=kind, **opts)['last_id'] == last
            assert nav(query_case, module, current_id=last, **opts)['prev_id'] == second
            row = nav(query_case, module, current_id=second, business_type='其他入库', **opts)
            assert (row['prev_id'], row['next_id'], row['total']) == (first, last, 3)
            assert not row['list']


def test_missing_or_filtered_document_never_resumes_from_first(query_case):
    doc = outbound(query_case, 'NO-LONGER', '领料单')
    outbound(query_case, 'VISIBLE', '领料单', state='pending')
    data = nav(query_case, nav_list=1, current_id=doc.id, status='pending')
    assert data['current_id'] is None and not data['prev_id'] and not data['next_id']
    assert query_case[0].get('/api/document_navigation/out_order?current_id=99999').status_code == 404
    assert query_case[0].get('/api/document_navigation/out_order?business_type=invalid').status_code == 400


def test_browser_browse_addresses():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required for document browser tests')
    root = Path(__file__).resolve().parents[1]
    subprocess.run([node, str(root / 'tests' / 'frontend_continuous_browse.cjs')], cwd=root,
                   timeout=20, check=True)


def test_document_navigation_service_binding_and_helpers():
    from types import SimpleNamespace
    from services import document_watch as dw

    assert w.DOCUMENT_NAVIGATION_MODULES is dw.DOCUMENT_NAVIGATION_MODULES
    assert w._serialize_document_nav_item is dw._serialize_document_nav_item
    assert w._document_nav_matches is dw._document_nav_matches

    cfg = dw.DOCUMENT_NAVIGATION_MODULES['in_order']
    item = SimpleNamespace(
        id=42,
        order_no='IN-0042',
        date=date(2026, 12, 23),
        status='completed',
        supplier=SimpleNamespace(name='鑫达轴承'),
        purpose='',
        warehouse='主仓',
        remark='含6204样品',
        items=[SimpleNamespace(material=SimpleNamespace(code='6204', name='深沟球轴承', spec='P5'))],
    )
    row = dw._serialize_document_nav_item(item, cfg)
    assert row == {
        'id': 42,
        'no': 'IN-0042',
        'date': '2026-12-23',
        'title': '鑫达轴承',
        'status': 'completed',
        'url': '/in_order/42',
    }
    assert dw._document_nav_matches(item, row, cfg, '') is True
    assert dw._document_nav_matches(item, row, cfg, '已完成') is True
    assert dw._document_nav_matches(item, row, cfg, '深沟球轴承') is True
    assert dw._document_nav_matches(item, row, cfg, '不存在关键字') is False
