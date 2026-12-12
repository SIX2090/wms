# -*- coding: utf-8 -*-
"""深度体检第 2 批回归：parse_bounded_number 静默归零修复、单据负单价拦截、9 处 404 不被吞错、BOM 防成品自引用。"""
import ast
import os
import pytest
from werkzeug.security import generate_password_hash

import app as w


@pytest.fixture
def val_env():
    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        w.set_system_setting('price_dimension_enabled', '1')
        pw = generate_password_hash('Test@12345')
        w.db.session.add(w.User(username='admin', role='admin', status='normal', password_hash=pw))
        unit = w.Unit(code='PCS', name='个')
        wh = w.Warehouse(code='WH01', name='主仓', status='active', is_default=True)
        cust = w.Customer(code='C001', name='测试客户')
        w.db.session.add_all([unit, wh, cust])
        w.db.session.flush()
        m1 = w.Material(code='M001', name='原料一', spec='S1', unit_id=unit.id, price=10.0, stock=100.0, status='active')
        m2 = w.Material(code='P001', name='成品一', spec='S2', unit_id=unit.id, price=50.0, stock=0.0, status='active')
        w.db.session.add_all([m1, m2])
        w.db.session.commit()
        ids = {'wh_id': wh.id, 'cust_id': cust.id, 'm1_id': m1.id, 'm2_id': m2.id, 'unit_id': unit.id}

    c = w.app.test_client()
    r = c.post('/login', data={'username': 'admin', 'password': 'Test@12345'})
    assert r.status_code == 302
    yield c, ids
    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()


def test_parse_bounded_number_rejects_negative_nonfinite_and_invalid_text():
    """P1-2：非空负数、非数字、NaN、Infinity、bool 必须返回 None，仅留空才走 default。"""
    assert w.parse_bounded_number('', 0) == 0.0
    assert w.parse_bounded_number(None, 5) == 5.0
    assert w.parse_bounded_number('0', 5) == 0.0
    assert w.parse_bounded_number('12.5', 0) == 12.5
    for bad in ('-1', '-0.01', 'abc', '12元', 'NaN', 'Infinity', '-Infinity', True, False):
        assert w.parse_bounded_number(bad, 0) is None, f'expected None for {bad!r}'


def test_material_add_rejects_negative_price_stock_and_thresholds(val_env):
    """P1-2：新增物料传入负单价/负库存/负安全库存/非数字文本必须返回 400，不得静默归零。"""
    c, ids = val_env
    cases = [
        {'code': 'BAD_P', 'name': '负价料', 'price': '-50', 'stock': '0'},
        {'code': 'BAD_S', 'name': '负库料', 'price': '10', 'stock': '-10'},
        {'code': 'BAD_T', 'name': '非法价', 'price': '12元', 'stock': '0'},
        {'code': 'BAD_MIN', 'name': '负最低库存', 'price': '10', 'stock': '0', 'min_stock': '-5'},
        {'code': 'BAD_SAFE', 'name': '负安全库存', 'price': '10', 'stock': '0', 'reorder_point': '-3'},
    ]
    for payload in cases:
        payload['warehouse_id'] = str(ids['wh_id'])
        resp = c.post('/material/add', data=payload, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 400, f'{payload["code"]}: got {resp.status_code} {resp.get_data(as_text=True)}'


def test_after_sale_and_sales_add_reject_negative_price(val_env):
    """P1-2：售后出库与销售订单新增传入负单价/非数字单价必须返回 400。"""
    c, ids = val_env
    r_as = c.post('/after_sale_out/add', json={
        'warehouse_id': ids['wh_id'], 'customer_id': ids['cust_id'], 'reason': '质保',
        'items': [{'material_code': 'M001', 'quantity': 1, 'price': -10}],
    })
    assert r_as.status_code == 400

    r_so = c.post('/sales/add', json={
        'customer_id': ids['cust_id'], 'warehouse_id': ids['wh_id'],
        'items': [{'material_code': 'M001', 'quantity': 2, 'price': -10}],
    })
    assert r_so.status_code == 400


@pytest.mark.parametrize('url', [
    '/after_sale_out/999999/complete',
    '/after_sale_out/999999/revert',
    '/approval/999999/approve',
    '/approval/999999/reject',
    '/purchase_request/999999/approve',
    '/purchase_request/999999/reject',
    '/purchase_request/999999/revert',
    '/purchase_request/999999/complete',
    '/purchase_request/999999/delete',
])
def test_nonexistent_id_returns_404_not_swallowed(val_env, url):
    """P1-3：9 处写路由访问不存在单据 ID 必须返回真实 404，而非被 except Exception 吞掉。"""
    c, _ = val_env
    resp = c.post(url, json={}, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert resp.status_code == 404, f'{url}: expected 404, got {resp.status_code} {resp.get_data(as_text=True)}'


def test_ast_zero_get_or_404_inside_broad_except():
    """P1-3 防回退：全仓 routes/ 与 app.py 不得再出现 get_or_404 落入未放行 HTTPException 的宽泛 try 块。"""
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    targets = [os.path.join(root_dir, 'app', 'app.py')]
    routes_dir = os.path.join(root_dir, 'app', 'routes')
    for fn in sorted(os.listdir(routes_dir)):
        if fn.endswith('.py'):
            targets.append(os.path.join(routes_dir, fn))
    violations = []
    for fpath in targets:
        tree = ast.parse(open(fpath, 'r', encoding='utf-8').read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Try):
                catches_broad = any(
                    h.type is None or (isinstance(h.type, ast.Name) and h.type.id in ('Exception', 'BaseException'))
                    for h in node.handlers
                )
                catches_http = any(
                    isinstance(h.type, ast.Name) and 'HTTPException' in h.type.id
                    for h in node.handlers
                )
                if catches_broad and not catches_http:
                    for sub in ast.walk(ast.Module(body=node.body, type_ignores=[])):
                        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == 'get_or_404':
                            violations.append(f'{os.path.relpath(fpath, root_dir)}:{sub.lineno}')
    assert violations == [], f'found get_or_404 inside broad except: {violations}'


def test_bom_rejects_self_reference_item(val_env):
    """P2-2：BOM 不得添加成品自身作为子件（save_bom_table 与 add_bom_item 双入口）。"""
    c, ids = val_env
    r1 = c.post('/bom/save_table', json={
        'product_code': 'P001', 'product_name': '成品一', 'version': 'V1.0',
        'items': [{'material_code': 'P001', 'quantity': 1}],
    })
    assert r1.status_code == 400
    assert '成品自身' in (r1.get_json() or {}).get('msg', '')

    # 先创建合法 BOM，再尝试通过 add_bom_item 添加自身
    r_ok = c.post('/bom/save_table', json={
        'product_code': 'P001', 'product_name': '成品一', 'version': 'V1.0',
        'items': [{'material_code': 'M001', 'quantity': 2}],
    })
    assert r_ok.status_code == 200 and r_ok.json['status'] == 'success'
    with w.app.app_context():
        bom = w.BOM.query.filter_by(product_code='P001').first()
        bom_id = bom.id
        admin_u = w.User.query.filter_by(username='admin').first()
        from services.document_edit_guard import document_row_revision
        rev = document_row_revision('bom', bom, user_id=admin_u.id)
    r2 = c.post(f'/bom/{bom_id}/item/add', data={
        'material_code': 'P001', 'quantity': '1',
    }, headers={'X-WMS-Document-Revision': rev, 'X-Requested-With': 'XMLHttpRequest'})
    assert r2.status_code == 400, f'got {r2.status_code} {r2.get_data(as_text=True)}'
    assert '成品自身' in (r2.get_json() or {}).get('msg', '')
