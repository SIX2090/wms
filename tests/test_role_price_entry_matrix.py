"""Eight assigned roles, six read channels, both price states. No remote clients."""
import csv
import io
import json

from openpyxl import load_workbook

from tests.test_audit_batch1_auth_price_export_20261222 import (
    _login_session, batch1_env,  # noqa: F401
)


# Independent policy expectations. Quote detail/export: sales, warehouse, finance.
# Inventory health: AI_PERMISSION_MATRIX.md and finance's AI exclusion.
# Authenticated lookup is shared. Viewer/user cannot print or read mobile orders.
CHANNELS = ('web', 'api', 'export', 'print', 'ai', 'mobile')
ACCESS = {
    'admin':      (200, 200, 200, 200, 200, 200),
    'warehouse':  (200, 200, 200, 200, 200, 200),
    'purchase':   (403, 200, 403, 200, 200, 200),
    'sales':      (200, 200, 200, 200, 403, 200),
    'production': (403, 200, 403, 200, 403, 200),
    'finance':    (200, 200, 200, 200, 403, 200),
    'viewer':     (403, 200, 403, 403, 403, 403),
    'user':       (403, 200, 403, 403, 403, 403),
}
# A CSV health report intentionally has no prices, even with the switch on.
SENTINELS = {
    'web': ('7421.35', '37106.75'),
    'api': ('6701.73',),
    'export': ('7421.35', '37106.75'),
    'print': ('6701.73', '13403.46'),
    'ai': ('134034.60',),
    'ai_csv': (),
    'mobile': ('6701.73', '13403.46'),
}


def _configure_cases(env):
    from models import InOrder, Material, SalesQuotation
    wms = env['wms']
    with wms.app.app_context():
        assert wms.app.testing and str(wms.db.engine.url) == 'sqlite:///:memory:'
        material = Material.query.filter_by(code='MAT-B1').one()
        material.price = 6701.73
        material.max_stock = 5  # warehouse stock 20 > 2 x max; overstock value 134034.60
        order = wms.db.session.get(InOrder, env['in_order_id'])
        assert len(order.items) == 1 and order.items[0].quantity == 2
        order.items[0].price = 6701.73
        order.items[0].amount = order.total_amount = 13403.46
        quote = wms.db.session.get(SalesQuotation, env['quote_id'])
        assert len(quote.items) == 1 and quote.items[0]['quantity'] == 5
        quote.items = [dict(quote.items[0], price=7421.35, amount=37106.75)]
        wms.db.session.commit()


def _response_evidence(resp, entry, enabled, expected):
    rows = []
    # Flask guesses the download MIME from the host's file associations.
    # Validate the returned workbook itself, including any extra sheets.
    if entry == 'export' and resp.status_code == 200:
        assert resp.data.startswith(b'PK')
        book = load_workbook(io.BytesIO(resp.data))
        try:
            rows = list(book.active.values)
            text = json.dumps([list(ws.values) for ws in book], default=str, ensure_ascii=False)
        finally:
            book.close()
    else:
        text = resp.get_data(as_text=True)
    found = sorted({v for prices in SENTINELS.values() for v in prices if v in text})
    wanted = sorted(SENTINELS[entry]) if enabled and expected == 200 else []
    record = {'expected_amounts': wanted, 'actual_amounts': found,
              'expected_status': expected, 'actual_status': resp.status_code,
              'content_type': resp.mimetype, 'has_material': 'MAT-B1' in text}
    checks = {'status': expected == resp.status_code, 'sentinels': found == wanted,
              'business_row': record['has_material'] == (expected == 200)}
    if expected == 403:
        checks['denied'] = resp.is_json and resp.json.get('status') == 'error'
    elif resp.status_code == 200:
        if entry == 'export':
            cols = ['物料编码', '物料名称', '数量'] + (['含税单价', '税率', '含税金额'] if enabled else [])
            values = ['MAT-B1', '审计主料', 5] + ([7421.35, 0.13, 37106.75] if enabled else [])
            checks['excel'] = (len(rows) == 5 and rows[4][:2] == ('条款备注', '审计报价备注')
                               and list(rows[2][:len(cols)]) == cols
                               and list(rows[3][:len(cols)]) == values
                               and not any(x is not None for r in rows[2:] for x in r[len(cols):]))
        elif entry == 'api':
            data = resp.json['data']
            checks['lookup'] = (resp.json['success'] and len(data) == 1 and data[0]['code'] == 'MAT-B1'
                                and (data[0].get('price') == 6701.73 if enabled else 'price' not in data[0]))
        elif entry == 'mobile':
            data = resp.json['data']
            item, = data['items']
            checks['order'] = (data['order_no'] == 'RK-B1-001' and item['material_code'] == 'MAT-B1'
                               and item['quantity'] == 2 and data['total_quantity'] == 2)
            checks['prices'] = [item['price'], item['amount'], data['total_amount']] == (
                [6701.73, 13403.46, 13403.46] if enabled else [None, None, None])
        elif entry == 'ai_csv':
            csv_rows = list(csv.reader(io.StringIO(text.lstrip('\ufeff'))))
            checks['csv'] = (resp.mimetype == 'text/csv' and len(csv_rows[0]) == 12
                             and not any(label in text for label in ('单价', '金额', '成本'))
                             and any(r[1] == 'MAT-B1' and float(r[5]) == 20 for r in csv_rows[1:]))
        else:
            checks['html'] = resp.mimetype == 'text/html'
            if entry == 'web':
                checks['quote'] = 'SQ-B1-001' in text and (enabled or all(
                    key not in text for key in ('saved-quote-lines', '含税单价', '含税金额')))
            if entry == 'print':
                checks['print'] = 'RK-B1-001' in text
            if entry == 'ai':
                checks['health'] = '积压金额' in text
    record['failed_checks'] = [name for name, ok in checks.items() if not ok]
    return record


def test_role_price_entry_matrix(batch1_env, record_property):
    from utils import ASSIGNABLE_ROLES
    env = batch1_env
    assert set(ACCESS) == set(env['users']) == set(ASSIGNABLE_ROLES)
    _configure_cases(env)
    quote = f"/sales/quotes/{env['quote_id']}"
    warehouse = f"warehouse_id={env['wh_id']}"
    health = '/ai/inventory_health?' + warehouse
    paths = {
        'web': quote,
        'api': '/api/material/search?kw=MAT-B1&' + warehouse,
        'export': quote + '/export',
        'print': f"/in_order/{env['in_order_id']}/print_with_template?format=html",
        'ai': health,
        'ai_csv': health + '&export=csv',
        'mobile': f"/api/mobile/in_order/{env['in_order_id']}?{warehouse}",
    }
    wms = env['wms']
    evidence = []
    for enabled in (True, False):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            wms.db.session.commit()
        for role, status in ACCESS.items():
            expected = dict(zip(CHANNELS, status, strict=True))
            expected['ai_csv'] = expected['ai']
            for entry, path in paths.items():
                client = wms.app.test_client()
                headers = {'X-Requested-With': 'XMLHttpRequest'}
                if entry == 'mobile':
                    headers.update(env['bearers'][role])
                else:
                    _login_session(client, env['users'][role])
                response = client.get(path, headers=headers, follow_redirects=False)
                result = _response_evidence(response, entry, enabled, expected[entry])
                evidence.append(dict(role=role, enabled=enabled, entry=entry, path=path, **result))
    record_property('role_price_matrix', json.dumps(evidence, ensure_ascii=False))
    assert len(evidence) == 112
    failures = [r for r in evidence if r['failed_checks']]
    assert not failures, failures
