"""GET authorization on the 25 document entry points. No permission to write is inferred."""
import json
from urllib.parse import urlsplit

from tests.test_audit_batch1_auth_price_export_20261222 import batch1_env, _login_session
from tests.test_role_price_entry_matrix import _configure_cases


# The documented read-only finance exception applies to require_role but does
# not grant creation of a sales order, a new quotation or a shipment.
AUTHENTICATED = {'admin', 'warehouse', 'finance', 'production', 'sales', 'purchase', 'user', 'viewer'}
STOCK = {'admin', 'warehouse', 'finance'}
PRODUCTION = STOCK | {'production'}
SALES_CREATE = {'admin', 'warehouse', 'sales'}
ENTRIES = (
    ('领料', '/out_order/add', PRODUCTION),
    ('采购入库', '/in_order/add', PRODUCTION),
    ('销售出库选单', '/sales/outbound_selection', AUTHENTICATED),
    ('采购退货', '/out_order/add?type=purchase_return', STOCK),
    ('产品入库', '/in_order/add?type=product', PRODUCTION),
    ('销售退货', '/sales/returns/new', STOCK),
    ('其他入库', '/other_in_order/add', PRODUCTION),
    ('其他出库', '/other_out_order/add', STOCK),
    ('售后出库', '/after_sale_out/add', STOCK),
    ('采购申请', '/purchase_request/add', AUTHENTICATED),
    ('采购订单', '/purchase_order/add', STOCK | {'purchase'}),
    ('销售订单', '/sales/add', SALES_CREATE),
    ('委外', '/subcontract?mode=new', AUTHENTICATED),
    ('委外发料', '/subcontract_issue?mode=new', AUTHENTICATED),
    ('委外收货', '/subcontract_receive?mode=new', AUTHENTICATED),
    ('调拨', '/transfer/add', STOCK),
    ('调整', '/adjustment/add', STOCK),
    ('盘点', '/check/add?warehouse_id={wh}', AUTHENTICATED),
    ('工单领料', '/requisition/add', AUTHENTICATED),
    ('BOM', '/bom/add', AUTHENTICATED),
    # OPENING_PRICE_MAINTENANCE_ROLES and test_opening_and_report_price_policy_regression.
    ('期初', '/opening_stock/add?warehouse_id={wh}', {'admin', 'warehouse'}),
    ('报价', '/sales/quotes/new', SALES_CREATE),
    ('发货信息', '/sales/shipments/new', SALES_CREATE),
    ('生产工单', '/work_order/add', PRODUCTION),
    ('MRP工作台', '/mrp', PRODUCTION | {'purchase'}),
)


def test_document_role_entries(batch1_env, record_property):
    from utils import ASSIGNABLE_ROLES
    env = batch1_env
    wms = env['wms']
    assert set(env['users']) == AUTHENTICATED == set(ASSIGNABLE_ROLES)
    assert len({entry for entry, _, _ in ENTRIES}) == 25
    _configure_cases(env)
    rows = []
    for enabled in (True, False):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            wms.db.session.commit()
        for role, user_id in env['users'].items():
            client = wms.app.test_client()
            _login_session(client, user_id)
            for name, url, roles in ENTRIES:
                path = url.format(wh=env['wh_id'])
                endpoint, _ = wms.app.url_map.bind('localhost').match(urlsplit(path).path, method='GET')
                response = client.get(path, headers={'X-Requested-With': 'XMLHttpRequest'}, follow_redirects=False)
                text = response.get_data(as_text=True)
                expected = 200 if role in roles else 403
                amounts = [v for v in ('6701.73', '7421.35', '37106.75', '13403.46') if v in text]
                passed = response.status_code == expected and (not amounts or (enabled and expected == 200))
                if expected == 200:
                    passed = passed and response.mimetype == 'text/html' and '<html' in text.lower()
                rows.append(dict(document=name, path=path, endpoint=endpoint, role=role,
                                 price_enabled=enabled, expected=expected, actual=response.status_code,
                                 sentinels=amounts, passed=passed))
    record_property('document_entries', json.dumps(rows, ensure_ascii=False))
    assert len(rows) == 400
    failures = [row for row in rows if not row['passed']]
    assert not failures, json.dumps(failures, ensure_ascii=False)
