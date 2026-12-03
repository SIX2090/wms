# -*- coding: utf-8 -*-
"""采购管理功能审计第三批修复回归测试（D-06～D-09）。

覆盖范围：
- D-06：采购申请/订单（含导入）空价/零价/负价严格校验；停用物料禁请购；
  已完成采购申请严格区分人工终结（禁转单）、合法分批（按行剩余量可继续转）与已全部转单。
- D-07：采购申请、采购订单、入库单三路 Excel 导入未知编码只读预览与默认防误建档拦截，
  明确确认后保留合法建档流程，不自动清理历史物料。
- D-08：无写权限角色访问采购申请/订单/入出库新增页收起保存、导入与写工具栏；
  按现有角色矩阵验证导出与打印（保留采购申请多角色导出，收口入出库打印 Web 会话角色矩阵）。
- D-09：Excel 导出与打印预览中文状态展示（保留 JSON API 状态码）；
  采购订单执行统计表在 price_dimension_enabled 开/关双态下页面 API、直接 Excel、
  模板打印 Excel、打印预览四端价格列与金额完全一致。
"""
from __future__ import annotations

import io
import math
from datetime import date

import pytest
from bs4 import BeautifulSoup
from openpyxl import Workbook, load_workbook
from werkzeug.security import generate_password_hash

import app as w
from app import (
    InOrder,
    InOrderItem,
    Material,
    MaterialCategory,
    OutOrder,
    OutOrderItem,
    PrintJob,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseRequest,
    PurchaseRequestItem,
    Supplier,
    Unit,
    User,
    Warehouse,
    db,
    set_system_setting,
)
from utils import generate_print_token

XHR_JSON = {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'}


def _make_xlsx(headers, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@pytest.fixture
def batch3_env(monkeypatch):
    monkeypatch.setitem(w.app.config, 'TESTING', True)
    monkeypatch.setitem(w.app.config, 'WTF_CSRF_ENABLED', False)
    with w.app.app_context():
        assert db.engine.url.database in (None, ':memory:')
        db.session.remove()
        db.drop_all()
        db.create_all()

        unit = Unit(code='PCS', name='件')
        cat = MaterialCategory(code='CAT-B3', name='测试分类')
        sup = Supplier(code='SUP-B3-A', name='三批测试供应商甲')
        wh = Warehouse(code='WH-B3-A', name='三批主仓A', status='active', is_default=True)
        db.session.add_all([unit, cat, sup, wh])
        db.session.flush()

        m_ok = Material(
            code='B3-MAT-OK', name='有效测试料', spec='M10x30',
            category=cat, unit=unit, supplier=sup,
            stock=20, price=11.30, status='active',
        )
        m_stop = Material(
            code='B3-MAT-STOP', name='停用测试料', spec='STOP-1',
            category=cat, unit=unit, supplier=sup,
            stock=0, price=9.00, status='inactive',
        )
        m_legacy = Material(
            code='B3-HIST-OLD', name='B3-HIST-OLD', spec='',
            category=cat, unit=None, supplier=None,
            stock=0, price=0, status='active',
        )
        db.session.add_all([m_ok, m_stop, m_legacy])

        roles = ('admin', 'purchase', 'warehouse', 'finance', 'sales', 'viewer', 'production', 'manager', 'user')
        users = {}
        for role in roles:
            user = User(
                username=f'b3_{role}',
                password_hash=generate_password_hash('pass1234'),
                role=role,
                must_change_password=False,
            )
            db.session.add(user)
            db.session.flush()
            users[role] = user.id

        set_system_setting('price_dimension_enabled', '0')
        set_system_setting('location_management_enabled', '0')
        set_system_setting('allow_negative_stock', '0')
        db.session.commit()

        ids = {
            'unit': unit.id,
            'sup': sup.id,
            'sup_name': sup.name,
            'wh': wh.id,
            'wh_name': wh.name,
            'm_ok': m_ok.id,
            'm_stop': m_stop.id,
            'm_legacy': m_legacy.id,
            'users': users,
        }

    def client_as(role='admin'):
        c = w.app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'] = str(ids['users'][role])
            sess['_fresh'] = True
        return c

    yield client_as, ids
    with w.app.app_context():
        db.session.remove()
        db.drop_all()
        db.create_all()


# ==================== A9 公共函数单测锚点 ====================

def test_parse_non_negative_price():
    from utils import parse_non_negative_price
    assert parse_non_negative_price(None, default=11.3) == (11.3, None)
    assert parse_non_negative_price('', default=11.3) == (11.3, None)
    assert parse_non_negative_price('   ', default=None) == (None, None)
    assert parse_non_negative_price(0, default=11.3) == (0.0, None)
    assert parse_non_negative_price('0', default=11.3) == (0.0, None)
    assert parse_non_negative_price('0.00', default=11.3) == (0.0, None)
    assert parse_non_negative_price('12.5', default=0) == (12.5, None)
    val, err = parse_non_negative_price(-5.0, default=11.3, field_label='单价', item_label='物料 M1 的')
    assert val is None and err == '物料 M1 的单价不能小于0'
    val, err = parse_non_negative_price('-0.01', default=0, field_label='预估单价')
    assert val is None and err == '预估单价不能小于0'
    val, err = parse_non_negative_price('abc', default=0)
    assert val is None and '格式不正确' in err
    val, err = parse_non_negative_price(True, default=0)
    assert val is None and '格式不正确' in err
    val, err = parse_non_negative_price(math.nan, default=0)
    assert val is None and '格式不正确' in err
    val, err = parse_non_negative_price(math.inf, default=0)
    assert val is None and '格式不正确' in err


def test_inspect_import_unknown_materials(batch3_env):
    from services.import_material_guard import inspect_import_unknown_materials
    _, _ids = batch3_env
    with w.app.app_context():
        summary = inspect_import_unknown_materials([
            {'row_no': 2, 'order_no': 'PR1', 'material_code': 'B3-MAT-OK', 'material_name': '', 'spec': '', 'unit': ''},
            {'row_no': 3, 'order_no': 'PR1', 'material_code': 'ALIAS-CODE', 'material_name': '有效测试料', 'spec': 'M10x30', 'unit': '件'},
            {'row_no': 4, 'order_no': 'PR1', 'material_code': 'TYPO-999', 'material_name': '', 'spec': '', 'unit': ''},
            {'row_no': 5, 'order_no': 'PR1', 'material_code': 'NEW-FULL-1', 'material_name': '全新轴承', 'spec': '6204', 'unit': '套'},
        ])
    assert summary['unknown_count'] == 2
    assert summary['incomplete_count'] == 1
    assert len(summary['reusable_materials']) == 1
    assert summary['reusable_materials'][0]['reused_code'] == 'B3-MAT-OK'
    assert [r['material_code'] for r in summary['unknown_materials']] == ['TYPO-999', 'NEW-FULL-1']
    assert summary['unknown_materials'][0]['missing_name'] is True
    assert summary['unknown_materials'][0]['missing_unit'] is True
    assert summary['unknown_materials'][1]['incomplete'] is False


def test_build_unknown_materials_confirm_response():
    from services.import_material_guard import build_unknown_materials_confirm_response
    summary = {
        'unknown_materials': [{
            'row_no': 3, 'order_no': 'PO-1', 'material_code': 'NO-SUCH-888',
            'material_name': '', 'spec': '', 'unit': '',
            'missing_name': True, 'missing_unit': True, 'incomplete': True,
            'issues': ['缺少物料名称', '缺少单位'], 'reason': '缺少物料名称；缺少单位',
        }],
        'reusable_materials': [],
        'unknown_count': 1,
        'incomplete_count': 1,
    }
    preview_body, preview_code = build_unknown_materials_confirm_response(summary, '采购单', preview_only=True, total_rows=2)
    assert preview_code == 200 and preview_body['preview'] is True and preview_body['has_unknown_materials'] is True
    block_body, block_code = build_unknown_materials_confirm_response(summary, '采购单', preview_only=False, total_rows=2)
    assert block_code == 400 and block_body['status'] == 'error'
    assert block_body['code'] == 'UNKNOWN_MATERIALS_REQUIRE_CONFIRM' and block_body['requires_confirm'] is True
    assert 'NO-SUCH-888' in block_body['msg']


# ==================== D-06：价格校验 + 停用物料 + 已完成申请转单 ====================

def test_d06_price_empty_zero_negative_for_po_pr_and_imports(batch3_env):
    client_as, ids = batch3_env
    pc = client_as('purchase')
    today = date.today().isoformat()

    # 1) 采购订单：空价(默认物料价 11.30) / 零价(0.00) / 负价(400 拒绝且零落库)
    r_po_empty = pc.post('/purchase_order/save', json={
        'date': today, 'supplier_id': ids['sup'],
        'items': [{'material_id': ids['m_ok'], 'quantity': 2, 'price': ''}],
    })
    assert r_po_empty.status_code == 200 and r_po_empty.json['status'] == 'success'
    r_po_zero = pc.post('/purchase_order/save', json={
        'date': today, 'supplier_id': ids['sup'],
        'items': [{'material_id': ids['m_ok'], 'quantity': 2, 'price': 0}],
    })
    assert r_po_zero.status_code == 200 and r_po_zero.json['status'] == 'success'
    with w.app.app_context():
        po_before = PurchaseOrder.query.count()
        po_empty = db.session.get(PurchaseOrder, r_po_empty.json['id'])
        po_zero = db.session.get(PurchaseOrder, r_po_zero.json['id'])
        assert po_empty.items[0].price == pytest.approx(11.30)
        assert po_empty.total_amount == pytest.approx(22.60)
        assert po_zero.items[0].price == pytest.approx(0.0)
        assert po_zero.total_amount == pytest.approx(0.0)

    r_po_neg = pc.post('/purchase_order/save', json={
        'date': today, 'supplier_id': ids['sup'],
        'items': [{'material_id': ids['m_ok'], 'quantity': 1.25, 'price': -5.0}],
    })
    assert r_po_neg.status_code == 400 and '不能小于0' in r_po_neg.json['msg']
    with w.app.app_context():
        assert PurchaseOrder.query.count() == po_before

    # 2) 采购申请：空价(0.00) / 零价(0.00) / 负价(400 拒绝且零落库)
    r_pr_empty = pc.post('/purchase_request/add', json={
        'date': today,
        'items': [{'material_id': ids['m_ok'], 'quantity': 2, 'estimated_price': ''}],
    })
    assert r_pr_empty.status_code == 200 and r_pr_empty.json['status'] == 'success'
    r_pr_zero = pc.post('/purchase_request/add', json={
        'date': today,
        'items': [{'material_id': ids['m_ok'], 'quantity': 2, 'estimated_price': '0'}],
    })
    assert r_pr_zero.status_code == 200 and r_pr_zero.json['status'] == 'success'
    with w.app.app_context():
        pr_before = PurchaseRequest.query.count()
        assert db.session.get(PurchaseRequest, r_pr_empty.json['id']).items[0].estimated_price == pytest.approx(0.0)
        assert db.session.get(PurchaseRequest, r_pr_zero.json['id']).items[0].estimated_price == pytest.approx(0.0)

    r_pr_neg = pc.post('/purchase_request/add', json={
        'date': today,
        'items': [{'material_id': ids['m_ok'], 'quantity': 1.25, 'estimated_price': -3.0}],
    })
    assert r_pr_neg.status_code == 400 and '不能小于0' in r_pr_neg.json['msg']
    with w.app.app_context():
        assert PurchaseRequest.query.count() == pr_before

    # 3) 采购单与采购申请 Excel 导入：负价均整批 400 回滚
    po_neg_xlsx = _make_xlsx(['供应商', '物料编码', '数量', '单价'], [[ids['sup_name'], 'B3-MAT-OK', 2, -5]])
    r_po_imp_neg = pc.post('/purchase_order/import', data={'file': (po_neg_xlsx, 'po_neg.xlsx')})
    assert r_po_imp_neg.status_code == 400 and '不能小于0' in r_po_imp_neg.json['msg']

    pr_neg_xlsx = _make_xlsx(['物料编码', '数量', '预估单价'], [['B3-MAT-OK', 2, -3]])
    r_pr_imp_neg = pc.post('/purchase_request/import', data={'file': (pr_neg_xlsx, 'pr_neg.xlsx')})
    assert r_pr_imp_neg.status_code == 400 and '不能小于0' in r_pr_imp_neg.json['msg']
    with w.app.app_context():
        assert PurchaseOrder.query.count() == po_before
        assert PurchaseRequest.query.count() == pr_before


def test_d06_inactive_material_blocked_in_purchase_request_add_and_import(batch3_env):
    client_as, ids = batch3_env
    pc = client_as('purchase')
    today = date.today().isoformat()

    # 新增页不提供停用物料
    page_html = pc.get('/purchase_request/add').get_data(as_text=True)
    assert 'B3-MAT-OK' in page_html
    assert 'B3-MAT-STOP' not in page_html

    # 直接 POST 停用物料建采购申请必须 400 拒绝
    r_stop = pc.post('/purchase_request/add', json={
        'date': today,
        'items': [{'material_id': ids['m_stop'], 'quantity': 3, 'estimated_price': 9}],
    })
    assert r_stop.status_code == 400 and '停用' in r_stop.json['msg']
    with w.app.app_context():
        assert PurchaseRequest.query.count() == 0

    # Excel 导入停用物料亦被拦截
    pr_stop_xlsx = _make_xlsx(['物料编码', '数量', '预估单价'], [['B3-MAT-STOP', 3, 9]])
    r_imp_stop = pc.post('/purchase_request/import', data={'file': (pr_stop_xlsx, 'pr_stop.xlsx')})
    assert r_imp_stop.status_code == 400 and '停用' in r_imp_stop.json['msg']
    with w.app.app_context():
        assert PurchaseRequest.query.count() == 0


def test_d06_completed_request_blocks_push_while_approved_allows_partial_batches(batch3_env):
    client_as, ids = batch3_env
    pc = client_as('purchase')
    today = date.today().isoformat()

    # A) 人工终结（completed）禁止再转单，且详情页隐藏转单按钮
    r_create1 = pc.post('/purchase_request/add', json={
        'date': today,
        'items': [{'material_id': ids['m_ok'], 'quantity': 6, 'estimated_price': 10, 'supplier_id': ids['sup']}],
    })
    assert r_create1.status_code == 200
    pr1_id = r_create1.json['id']
    assert pc.post(f'/purchase_request/{pr1_id}/approve').status_code == 200
    assert pc.post(f'/purchase_request/{pr1_id}/complete').status_code == 200

    detail_soup = BeautifulSoup(pc.get(f'/purchase_request/{pr1_id}').get_data(as_text=True), 'html.parser')
    assert detail_soup.select_one('button[data-purchase-request-action="createPurchaseOrder"]') is None
    assert detail_soup.select_one('button[data-purchase-request-action="revertOrder"]') is not None

    r_push_completed = pc.post(f'/purchase_request/{pr1_id}/create_purchase_order', json={})
    assert r_push_completed.status_code == 400 and '终结' in r_push_completed.json['msg']
    with w.app.app_context():
        assert PurchaseOrder.query.filter_by(purchase_request_id=pr1_id).count() == 0

    # B) 已审批申请合法分批转单 + 按行剩余量防超量 + 全部转单后不再新建
    r_create2 = pc.post('/purchase_request/add', json={
        'date': today,
        'items': [{'material_id': ids['m_ok'], 'quantity': 10, 'estimated_price': 11.3, 'supplier_id': ids['sup']}],
    })
    pr2_id = r_create2.json['id']
    assert pc.post(f'/purchase_request/{pr2_id}/approve').status_code == 200
    with w.app.app_context():
        item2_id = PurchaseRequestItem.query.filter_by(purchase_request_id=pr2_id).one().id

    # 第 1 批转 4 件
    r_b1 = pc.post(
        f'/purchase_request/{pr2_id}/create_purchase_order',
        json={'items': [{'purchase_request_item_id': item2_id, 'quantity': 4}]},
    )
    assert r_b1.status_code == 200 and r_b1.json['status'] == 'success'

    # 超量转 7 件（剩余 6 件）必须 400 拒绝
    r_over = pc.post(
        f'/purchase_request/{pr2_id}/create_purchase_order',
        json={'items': [{'purchase_request_item_id': item2_id, 'quantity': 7}]},
    )
    assert r_over.status_code == 400 and '未下推数量' in r_over.json['msg']

    # 第 2 批转剩余 6 件成功
    r_b2 = pc.post(
        f'/purchase_request/{pr2_id}/create_purchase_order',
        json={'items': [{'purchase_request_item_id': item2_id, 'quantity': 6}]},
    )
    assert r_b2.status_code == 200 and r_b2.json['status'] == 'success'

    # 已全部转单后：显式选行返 400；整单重调不新建采购单
    with w.app.app_context():
        po_cnt_after_full = PurchaseOrder.query.filter_by(purchase_request_id=pr2_id).count()
        assert po_cnt_after_full == 2
    r_after_items = pc.post(
        f'/purchase_request/{pr2_id}/create_purchase_order',
        json={'items': [{'purchase_request_item_id': item2_id, 'quantity': 1}]},
    )
    assert r_after_items.status_code == 400
    r_after_whole = pc.post(f'/purchase_request/{pr2_id}/create_purchase_order', json={})
    assert r_after_whole.status_code == 200 and '已全部下推' in r_after_whole.json['msg']
    with w.app.app_context():
        assert PurchaseOrder.query.filter_by(purchase_request_id=pr2_id).count() == po_cnt_after_full


# ==================== D-07：三路导入未知编码预览与防误建档 ====================

def test_d07_three_purchase_imports_preview_and_block_unknown_codes_until_confirmed(batch3_env):
    client_as, ids = batch3_env
    pc = client_as('purchase')
    wc = client_as('warehouse')

    cases = [
        (
            pc, '/purchase_request/import', 'NO-SUCH-MAT-999',
            ['物料编码', '数量', '预估单价'],
            [['B3-MAT-OK', 2, 11.3], ['NO-SUCH-MAT-999', 5, 10]],
            PurchaseRequest,
        ),
        (
            pc, '/purchase_order/import', 'NO-SUCH-MAT-888',
            ['供应商', '物料编码', '数量', '单价'],
            [[ids['sup_name'], 'B3-MAT-OK', 2, 11.3], [ids['sup_name'], 'NO-SUCH-MAT-888', 3, 10]],
            PurchaseOrder,
        ),
        (
            wc, '/import/in_order', 'BAD-MAT-777',
            ['单据编号', '物料编码', '数量', '单价', '仓库', '供应商', '业务类型'],
            [
                ['IMP-IN-B3-1', 'B3-MAT-OK', 2, 11.3, ids['wh_name'], ids['sup_name'], '采购入库'],
                ['IMP-IN-B3-1', 'BAD-MAT-777', 1, 10, ids['wh_name'], ids['sup_name'], '采购入库'],
            ],
            InOrder,
        ),
    ]

    for client, url, bad_code, headers, rows, doc_model in cases:
        # 1) preview=1 纯只读预览逐行列出未知编码
        r_prev = client.post(
            url,
            data={'file': (_make_xlsx(headers, rows), 'mixed.xlsx'), 'preview': '1'},
            headers=XHR_JSON,
        )
        assert r_prev.status_code == 200 and r_prev.json['preview'] is True
        assert r_prev.json['has_unknown_materials'] is True
        assert len(r_prev.json['unknown_materials']) == 1
        unk = r_prev.json['unknown_materials'][0]
        assert unk['row_no'] == 3 and unk['material_code'] == bad_code
        assert unk['missing_name'] is True and unk['missing_unit'] is True

        # 2) 默认直接导入被 400 拦截，零建单、零建垃圾物料、历史旧物料不受影响
        r_block = client.post(
            url,
            data={'file': (_make_xlsx(headers, rows), 'mixed.xlsx')},
            headers=XHR_JSON,
        )
        assert r_block.status_code == 400
        assert r_block.json['code'] == 'UNKNOWN_MATERIALS_REQUIRE_CONFIRM'
        assert r_block.json['requires_confirm'] is True
        assert r_block.json['unknown_materials'][0]['material_code'] == bad_code
        with w.app.app_context():
            assert Material.query.filter_by(code=bad_code).first() is None
            assert doc_model.query.count() == 0
            assert Material.query.filter_by(code='B3-HIST-OLD').first() is not None

        # 3) 显式 confirm_create_materials=1 保留合法自动建档流程
        r_confirm = client.post(
            url,
            data={
                'file': (_make_xlsx(headers, rows), 'mixed.xlsx'),
                'confirm_create_materials': '1',
                'strict_unknown_material_check': '1',
            },
            headers=XHR_JSON,
        )
        assert r_confirm.status_code == 200 and r_confirm.json['status'] == 'success', r_confirm.json
        with w.app.app_context():
            assert Material.query.filter_by(code=bad_code).first() is not None
            assert doc_model.query.count() >= 1
            # 历史旧物料绝不被自动清理
            assert Material.query.filter_by(code='B3-HIST-OLD').first() is not None

    # 4) 网页端 strict_unknown_material_check=1 时，即使带了名称但未知编码也须先预览确认
    named_new_rows = [['IMP-IN-B3-STRICT', 'NEW-NAMED-1', '新命名物料', '件', 2, 5, ids['wh_name'], ids['sup_name'], '采购入库']]
    named_headers = ['单据编号', '物料编码', '物料名称', '单位', '数量', '单价', '仓库', '供应商', '业务类型']
    r_strict = wc.post(
        '/import/in_order',
        data={'file': (_make_xlsx(named_headers, named_new_rows), 'strict.xlsx'), 'strict_unknown_material_check': '1'},
        headers=XHR_JSON,
    )
    assert r_strict.status_code == 400 and r_strict.json['requires_confirm'] is True
    with w.app.app_context():
        assert Material.query.filter_by(code='NEW-NAMED-1').first() is None


# ==================== D-08：无权新增页收起写按钮 + 现有导出/打印角色矩阵 ====================

def test_d08_unauthorized_add_pages_hide_write_buttons_and_role_matrix_preserved(batch3_env):
    client_as, ids = batch3_env
    with w.app.app_context():
        pr = PurchaseRequest(request_no='PR-D08-1', date=date.today(), status='pending', applicant='采购')
        po = PurchaseOrder(order_no='PO-D08-1', date=date.today(), supplier_id=ids['sup'], status='pending', total_amount=22.6)
        io_doc = InOrder(order_no='IN-D08-1', date=date.today(), business_type='采购入库',
                         warehouse=ids['wh_name'], supplier_id=ids['sup'], status='completed', total_amount=22.6)
        oo_doc = OutOrder(order_no='OUT-D08-1', date=date.today(), business_type='采购退货出库',
                          warehouse=ids['wh_name'], customer=ids['sup_name'], supplier_id=ids['sup'], status='completed', total_amount=11.3)
        db.session.add_all([pr, po, io_doc, oo_doc])
        db.session.flush()
        db.session.add_all([
            PurchaseRequestItem(purchase_request_id=pr.id, material_id=ids['m_ok'], material_code='B3-MAT-OK',
                                material_name='有效测试料', quantity=2, estimated_price=11.3, estimated_amount=22.6),
            PurchaseOrderItem(purchase_order_id=po.id, material_id=ids['m_ok'], quantity=2, price=11.3, amount=22.6),
            InOrderItem(in_order_id=io_doc.id, material_id=ids['m_ok'], quantity=2, price=11.3, amount=22.6),
            OutOrderItem(out_order_id=oo_doc.id, material_id=ids['m_ok'], quantity=1, price=11.3, amount=11.3),
        ])
        job = PrintJob(job_type='in_order', target_id=io_doc.id)
        db.session.add(job)
        db.session.commit()
        pr_id, po_id, in_id, out_id = pr.id, po.id, io_doc.id, oo_doc.id
        ptoken = generate_print_token(job.id, job.workstation_id)

    # 1) /purchase_request/add 与 /purchase_request/<id>/edit：非 admin/purchase 不显保存、导入及加行按钮
    for role in ('admin', 'purchase', 'warehouse', 'finance', 'sales', 'viewer', 'production', 'manager', 'user'):
        c = client_as(role)
        can_write_pr = role in ('admin', 'purchase')
        for path in ('/purchase_request/add?embedded=1', f'/purchase_request/{pr_id}/edit?embedded=1'):
            resp = c.get(path)
            assert resp.status_code == 200
            soup = BeautifulSoup(resp.get_data(as_text=True), 'html.parser')
            classes = soup.body.get('class', [])
            assert ('wms-no-global-actionbar' in classes) == (not can_write_pr), (role, path)
            assert bool(soup.select_one('button[data-wms-save]')) == can_write_pr, (role, path)
            assert bool(soup.select_one('.tplus-toolbar')) == can_write_pr, (role, path)
            assert bool(soup.select_one('fieldset#purchaseRequestFields[disabled]')) == (not can_write_pr), (role, path)

    # 2) /purchase_order/add 对 warehouse/finance 收起 .tplus-toolbar（含复制上一行）
    for role in ('warehouse', 'finance'):
        soup = BeautifulSoup(client_as(role).get('/purchase_order/add?embedded=1').get_data(as_text=True), 'html.parser')
        assert 'wms-no-global-actionbar' in soup.body.get('class', [])
        assert soup.select_one('button[data-wms-save]') is None
        assert soup.select_one('.tplus-toolbar') is None

    # 3) /in_order/add 对 production/finance 收起 .tplus-toolbar（含复制上一行/粘贴导入）
    for role in ('production', 'finance'):
        soup = BeautifulSoup(client_as(role).get('/in_order/add?embedded=1').get_data(as_text=True), 'html.parser')
        assert 'wms-no-global-actionbar' in soup.body.get('class', [])
        assert soup.select_one('.tplus-toolbar') is None

    # 4) /out_order/add?type=purchase_return 对 finance 收起 .tplus-toolbar；warehouse 保留
    fin_ret = BeautifulSoup(client_as('finance').get('/out_order/add?type=purchase_return&embedded=1').get_data(as_text=True), 'html.parser')
    assert 'wms-no-global-actionbar' in fin_ret.body.get('class', [])
    assert fin_ret.select_one('.tplus-toolbar') is None
    wh_ret = BeautifulSoup(client_as('warehouse').get('/out_order/add?type=purchase_return&embedded=1').get_data(as_text=True), 'html.parser')
    assert wh_ret.select_one('.tplus-toolbar') is not None

    # 5) 现有角色矩阵验证：
    # 5a) /purchase_request/export 保留全部已登录角色 200（保护 test_toolbar_role_visibility）
    for role in ('admin', 'purchase', 'warehouse', 'finance', 'sales', 'viewer', 'production', 'manager', 'user'):
        assert client_as(role).get('/purchase_request/export', headers=XHR_JSON).status_code == 200, role

    # 5b) /in_order/<id>/print 与 /out_order/<id>/print 对齐现有 in/out 角色矩阵
    allowed_io_print = {'admin', 'warehouse', 'finance', 'purchase', 'production', 'sales'}
    for role in ('admin', 'warehouse', 'finance', 'purchase', 'production', 'sales', 'viewer', 'manager', 'user'):
        c = client_as(role)
        expected = 200 if role in allowed_io_print else 403
        assert c.get(f'/in_order/{in_id}/print', headers=XHR_JSON).status_code == expected, (role, 'in_print')
        assert c.get(f'/out_order/{out_id}/print', headers=XHR_JSON).status_code == expected, (role, 'out_print')

    # 5c) ptoken 打印代理路径仍正常 200
    anon = w.app.test_client()
    assert anon.get(f'/in_order/{in_id}/print?ptoken={ptoken}').status_code == 200


# ==================== D-09：状态中文展示 + 采购执行表价格开关四端一致 ====================

def test_d09_status_chinese_in_exports_and_print_while_api_keeps_codes(batch3_env):
    client_as, ids = batch3_env
    today = date.today()
    with w.app.app_context():
        for idx, st in enumerate(('pending', 'partial', 'completed', 'closed'), start=1):
            po = PurchaseOrder(
                order_no=f'PO-D09-{idx}', date=today, supplier_id=ids['sup'],
                status=st, total_amount=113.0,
            )
            db.session.add(po)
            db.session.flush()
            db.session.add(PurchaseOrderItem(
                purchase_order_id=po.id, material_id=ids['m_ok'],
                quantity=10, received_quantity=4 if st == 'partial' else (10 if st == 'completed' else 0),
                price=11.30, amount=113.0,
            ))
        for idx, (st, urg) in enumerate((
            ('pending', 'normal'), ('approved', 'urgent'),
            ('rejected', 'emergency'), ('completed', 'normal'),
        ), start=1):
            pr = PurchaseRequest(
                request_no=f'PR-D09-{idx}', date=today, status=st,
                urgency=urg, applicant='采购员', total_amount=22.6,
            )
            db.session.add(pr)
            db.session.flush()
            db.session.add(PurchaseRequestItem(
                purchase_request_id=pr.id, material_id=ids['m_ok'],
                material_code='B3-MAT-OK', material_name='有效测试料',
                quantity=2, estimated_price=11.30, estimated_amount=22.60,
            ))
        db.session.commit()

    ac = client_as('admin')

    # 1) JSON API 保留英文状态码
    r_api = ac.get('/report/api/purchase_order_execution?warehouse_id=0')
    assert r_api.status_code == 200
    api_statuses = {row['status'] for row in r_api.json['data']}
    assert api_statuses == {'pending', 'partial', 'completed', 'closed'}

    # 2) 直接导出 Excel (?export=excel) 全部中文状态
    r_exp = ac.get('/report/api/purchase_order_execution?warehouse_id=0&export=excel')
    assert r_exp.status_code == 200
    wb_exp = load_workbook(io.BytesIO(r_exp.data))
    exp_rows = list(wb_exp.active.values)
    st_idx = exp_rows[0].index('状态')
    exp_statuses = {r[st_idx] for r in exp_rows[1:] if r[st_idx]}
    assert exp_statuses == {'待处理', '部分入库', '已完成', '已关闭'}
    assert not ({'closed', 'partial', 'pending', 'completed'} & exp_statuses)

    # 3) 模板打印 Excel (/print_excel) 全部中文状态
    r_px = ac.get('/report/purchase_order_execution/print_excel?warehouse_id=0')
    assert r_px.status_code == 200
    wb_px = load_workbook(io.BytesIO(r_px.data))
    px_rows = list(wb_px.active.values)
    header_idx = next(i for i, r in enumerate(px_rows) if r and '采购单号' in r)
    px_st_col = px_rows[header_idx].index('状态')
    px_statuses = {
        r[px_st_col] for r in px_rows[header_idx + 1:]
        if r and r[1] and str(r[1]).startswith('PO-D09-')
    }
    assert px_statuses == {'待处理', '部分入库', '已完成', '已关闭'}

    # 4) 打印预览 (/print_preview) 全部中文状态
    r_prev = ac.get('/report/purchase_order_execution/print_preview?warehouse_id=0')
    assert r_prev.status_code == 200
    prev_html = r_prev.get_data(as_text=True)
    for zh in ('待处理', '部分入库', '已完成', '已关闭'):
        assert zh in prev_html
    for en in ('>closed<', '>partial<', '>pending<', '>completed<'):
        assert en not in prev_html

    # 5) 采购申请导出 (/purchase_request/export) 状态与紧急程度全中文
    r_pr_exp = ac.get('/purchase_request/export')
    assert r_pr_exp.status_code == 200
    wb_pr = load_workbook(io.BytesIO(r_pr_exp.data))
    pr_rows = list(wb_pr.active.values)
    pr_st_col = pr_rows[0].index('状态')
    pr_urg_col = pr_rows[0].index('紧急程度')
    pr_statuses = {r[pr_st_col] for r in pr_rows[1:]}
    pr_urgencies = {r[pr_urg_col] for r in pr_rows[1:]}
    assert pr_statuses == {'待处理', '已审批', '已驳回', '已完成'}
    assert not ({'approved', 'rejected', 'pending', 'completed'} & pr_statuses)
    assert pr_urgencies == {'普通', '紧急', '特急'}


def test_d09_purchase_execution_price_switch_consistent_across_page_excel_and_preview(batch3_env):
    client_as, ids = batch3_env
    today = date.today()
    with w.app.app_context():
        po = PurchaseOrder(
            order_no='PO-D09-PRICE', date=today, supplier_id=ids['sup'],
            status='partial', total_amount=113.0,
        )
        db.session.add(po)
        db.session.flush()
        po_item = PurchaseOrderItem(
            purchase_order_id=po.id, material_id=ids['m_ok'],
            quantity=10, received_quantity=4, price=11.30, amount=113.0,
        )
        db.session.add(po_item)
        db.session.flush()
        io_done = InOrder(
            order_no='IN-D09-PRICE', date=today, business_type='采购入库',
            warehouse=ids['wh_name'], supplier_id=ids['sup'], status='completed',
            source_purchase_order_id=po.id, total_amount=45.20,
        )
        db.session.add(io_done)
        db.session.flush()
        db.session.add(InOrderItem(
            in_order_id=io_done.id, material_id=ids['m_ok'],
            source_purchase_order_item_id=po_item.id,
            quantity=4, price=11.30, amount=45.20,
        ))
        db.session.commit()

    ac = client_as('admin')
    price_titles = {'单价', '采购金额', '已入库金额', '未入库金额'}

    def _check_all_four_surfaces(expect_prices: bool):
        # 1) 页面数据 JSON API
        r_api = ac.get('/report/api/purchase_order_execution?warehouse_id=0')
        assert r_api.status_code == 200
        col_titles = {c['title'] for c in r_api.json['columns']}
        row = next(r for r in r_api.json['data'] if r['order_no'] == 'PO-D09-PRICE')
        assert row['status'] == 'partial'
        if expect_prices:
            assert price_titles.issubset(col_titles)
            assert row['price'] == pytest.approx(11.30)
            assert row['amount'] == pytest.approx(113.0)
            assert row['received_amount'] == pytest.approx(45.20)
            assert row['remaining_amount'] == pytest.approx(67.80)
        else:
            assert not (price_titles & col_titles)
            for k in ('price', 'amount', 'received_amount', 'remaining_amount'):
                assert k not in row

        # 2) 直接 Excel 导出 (?export=excel)
        r_exp = ac.get('/report/api/purchase_order_execution?warehouse_id=0&export=excel')
        assert r_exp.status_code == 200
        exp_rows = list(load_workbook(io.BytesIO(r_exp.data)).active.values)
        exp_headers = list(exp_rows[0])
        exp_row = next(r for r in exp_rows[1:] if r[exp_headers.index('采购单号')] == 'PO-D09-PRICE')
        assert exp_row[exp_headers.index('状态')] == '部分入库'
        if expect_prices:
            assert price_titles.issubset(set(exp_headers))
            assert float(exp_row[exp_headers.index('单价')]) == pytest.approx(11.30)
            assert float(exp_row[exp_headers.index('采购金额')]) == pytest.approx(113.0)
            assert float(exp_row[exp_headers.index('已入库金额')]) == pytest.approx(45.20)
            assert float(exp_row[exp_headers.index('未入库金额')]) == pytest.approx(67.80)
        else:
            assert not (price_titles & set(exp_headers))

        # 3) 模板打印 Excel (/print_excel)
        r_px = ac.get('/report/purchase_order_execution/print_excel?warehouse_id=0')
        assert r_px.status_code == 200
        px_rows = list(load_workbook(io.BytesIO(r_px.data)).active.values)
        h_idx = next(i for i, r in enumerate(px_rows) if r and '采购单号' in r)
        px_headers = list(px_rows[h_idx])
        px_row = next(r for r in px_rows[h_idx + 1:] if r and r[px_headers.index('采购单号')] == 'PO-D09-PRICE')
        assert px_row[px_headers.index('状态')] == '部分入库'
        if expect_prices:
            assert price_titles.issubset(set(px_headers))
            assert float(px_row[px_headers.index('单价')]) == pytest.approx(11.30)
            assert float(px_row[px_headers.index('采购金额')]) == pytest.approx(113.0)
            assert float(px_row[px_headers.index('已入库金额')]) == pytest.approx(45.20)
            assert float(px_row[px_headers.index('未入库金额')]) == pytest.approx(67.80)
        else:
            assert not (price_titles & set(px_headers))

        # 4) 打印预览 (/print_preview)
        r_prev = ac.get('/report/purchase_order_execution/print_preview?warehouse_id=0')
        assert r_prev.status_code == 200
        prev_html = r_prev.get_data(as_text=True)
        assert '部分入库' in prev_html and '>partial<' not in prev_html
        if expect_prices:
            for t in price_titles:
                assert t in prev_html
            for val in ('11.3', '113', '45.2', '67.8'):
                assert val in prev_html
        else:
            for t in price_titles:
                assert t not in prev_html
            for val in ('113', '45.2', '67.8'):
                assert val not in prev_html

    # 关键时序复现：先关（触发默认模板缓存）→ 再开（必须立刻恢复价格列与金额）→ 再关（同步隐藏）
    with w.app.app_context():
        set_system_setting('price_dimension_enabled', '0')
        db.session.commit()
    _check_all_four_surfaces(expect_prices=False)

    with w.app.app_context():
        set_system_setting('price_dimension_enabled', '1')
        db.session.commit()
    _check_all_four_surfaces(expect_prices=True)

    with w.app.app_context():
        set_system_setting('price_dimension_enabled', '0')
        db.session.commit()
    _check_all_four_surfaces(expect_prices=False)
