# -*- coding: utf-8 -*-
"""批次一全单据改进回归测试：
1. 全单据统一本地草稿防丢（Node 运行期 + 10 套模板接入契约）；
2. 销售订单尾差结案（/sales/<id>/close）与重新打开（/sales/<id>/reopen）含库存占量释放、草稿拦截与审计；
3. 采销详情页退货与净履约汇总（采购退货 / 销售退货）；
4. 打印队列 5 分钟防连点去重（G12）与忽略疑似重复提醒审计留痕（G11）。
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
import shutil
import subprocess

import pytest
from tests.frontend_page_source import page_source

ROOT = Path(__file__).resolve().parents[1]


def test_document_draft_autosave_node_runtime():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    result = subprocess.run(
        [node, str(ROOT / 'tests/frontend_document_draft_autosave.cjs')],
        capture_output=True, text=True, encoding='utf-8', timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('template', [
    'out_order_add.html',
    'sales_order_add.html',
    'sales_order_edit.html',
    'purchase_request_add.html',
    'purchase_order_add.html',
    'document_table_form.html',
    'adjustment_add.html',
    'after_sale_out_add.html',
    'subcontract_issue.html',
    'subcontract_receive.html',
])
def test_all_remaining_edit_pages_attach_unified_draft_autosave(template):
    src = page_source(ROOT / 'app/templates' / template)
    assert 'document-draft-autosave.js' in src, f'{template} 未引入草稿防丢脚本'
    assert 'DocumentDraft.attach(' in src, f'{template} 未挂载草稿防丢实例'
    assert 'activeDocumentDraft.clear()' in src, f'{template} 保存成功未清理草稿'
    if template == 'out_order_add.html':
        assert 'draftBusinessType' in src and '(businessType ||' not in src, 'out_order_add.html 禁止引用未定义的 businessType'


def test_sales_order_close_and_reopen_lifecycle(bom_case):
    """销售订单尾差结案：有 pending 出库草稿拦截 → 结案释放库存占用且禁止再下推 → 重新打开恢复 partial 态。"""
    client, ids = bom_case
    from app import (Customer, Material, OperationAudit, OutOrder, OutOrderItem,
                     SalesOrder, SalesOrderItem, Warehouse, db,
                     get_committed_quantities, sales_shipment_status_label)

    wh = Warehouse(code='W-SC', name='销售结案仓', status='active')
    cust = Customer(code='C-SC', name='结案测试客户')
    db.session.add_all([wh, cust])
    db.session.flush()
    mat = db.session.get(Material, ids['material'])
    order = SalesOrder(
        order_no='SO-CLOSE-001', date=date.today(), customer_id=cust.id,
        warehouse=wh.name, warehouse_id=wh.id, status='confirmed',
        shipment_status='partial', total_amount=50.0,
    )
    db.session.add(order)
    db.session.flush()
    so_item = SalesOrderItem(
        sales_order_id=order.id, material_id=mat.id, quantity=10.0,
        shipped_quantity=4.0, price=5.0, tax_rate=0.0, amount=50.0,
        tax_included_amount=50.0, untaxed_amount=50.0, tax_amount=0.0,
    )
    db.session.add(so_item)
    # 先挂一张未完成出库草稿，应阻断结案
    draft_out = OutOrder(
        order_no='OUT-DRAFT-001', date=date.today(), business_type='销售出库',
        warehouse=wh.name, status='pending',
        source_sales_order_id=order.id,
    )
    db.session.add(draft_out)
    db.session.flush()
    db.session.add(OutOrderItem(
        out_order_id=draft_out.id, material_id=mat.id, quantity=2.0, price=5.0,
        amount=10.0, source_sales_order_item_id=so_item.id,
    ))
    db.session.commit()

    # 1) 存在 pending 出库草稿时拒绝结案
    resp_blocked = client.post(f'/sales/{order.id}/close', json={'reason': '尾数不发'})
    assert resp_blocked.status_code == 400
    assert '未完成的关联销售出库草稿' in resp_blocked.get_json()['msg']

    # 删除草稿后，结案前库存占用应为 6.0
    OutOrderItem.query.filter_by(out_order_id=draft_out.id).delete()
    db.session.delete(draft_out)
    db.session.commit()
    assert get_committed_quantities(wh.id).get(mat.id) == 6.0

    # 2) 正常尾差结案成功：状态变 closed，释放占用，禁止再生成出库草稿，写审计
    resp_close = client.post(f'/sales/{order.id}/close', json={'reason': '客户取消尾数'})
    assert resp_close.status_code == 200
    assert resp_close.get_json()['status'] == 'success'
    db.session.expire_all()
    refreshed = db.session.get(SalesOrder, order.id)
    assert refreshed.status == 'closed'
    assert refreshed.shipment_status == 'closed'
    assert '结案原因：客户取消尾数' in (refreshed.remark or '')
    assert sales_shipment_status_label('closed') == '已结案'
    assert get_committed_quantities(wh.id).get(mat.id, 0.0) == 0.0

    # 结案后禁止下推出库，也不再出现在 selectable 列表
    resp_push = client.post(f'/sales/{order.id}/create_outbound', json={})
    assert resp_push.status_code == 400
    assert '尾差结案' in resp_push.get_json()['msg']
    sel_data = client.get('/api/sales_order/selectable').get_json()
    assert all(row['sales_order_id'] != order.id for row in sel_data.get('items', []))

    close_audit = OperationAudit.query.filter_by(operation='close_sales_order', target_id=order.id).first()
    assert close_audit is not None
    assert '客户取消尾数' in (close_audit.reason or '')

    # 3) 重新打开恢复为 confirmed + partial，重新恢复库存占用 6.0
    resp_reopen = client.post(f'/sales/{order.id}/reopen', json={})
    assert resp_reopen.status_code == 200
    body_reopen = resp_reopen.get_json()
    assert body_reopen['order_status'] == 'confirmed'
    assert body_reopen['shipment_status'] == 'partial'
    assert get_committed_quantities(wh.id).get(mat.id) == 6.0
    reopen_audit = OperationAudit.query.filter_by(operation='reopen_sales_order', target_id=order.id).first()
    assert reopen_audit is not None


def test_purchase_and_sales_detail_return_summaries(bom_case):
    """采购订单详情展示采购退货与净实收；销售订单详情展示销售退货与净实发。"""
    client, ids = bom_case
    from app import (Customer, InOrder, InOrderItem, Material, OutOrder, OutOrderItem,
                     PurchaseOrder, PurchaseOrderItem, SalesOrder, SalesOrderItem,
                     Supplier, Warehouse, db)

    wh = Warehouse(code='W-RET', name='退货汇总仓', status='active')
    sup = Supplier(code='S-RET', name='退货测试供应商')
    cust = Customer(code='C-RET', name='退货测试客户')
    db.session.add_all([wh, sup, cust])
    db.session.flush()
    mat = db.session.get(Material, ids['material'])

    # 采购订单 -> 采购入库 10 -> 采购退货 3（净实收 7）
    po = PurchaseOrder(order_no='PO-RET-001', date=date.today(), supplier_id=sup.id, status='completed', total_amount=50.0)
    db.session.add(po)
    db.session.flush()
    po_item = PurchaseOrderItem(purchase_order_id=po.id, material_id=mat.id, quantity=10.0, received_quantity=10.0, price=5.0, amount=50.0)
    db.session.add(po_item)
    db.session.flush()
    in_ord = InOrder(order_no='IN-PO-RET-1', date=date.today(), business_type='采购入库', supplier_id=sup.id,
                     warehouse=wh.name, status='completed', source_purchase_order_id=po.id, total_amount=50.0)
    db.session.add(in_ord)
    db.session.flush()
    in_item = InOrderItem(in_order_id=in_ord.id, material_id=mat.id, quantity=10.0, price=5.0, amount=50.0,
                          source_purchase_order_item_id=po_item.id)
    db.session.add(in_item)
    db.session.flush()
    po_ret = OutOrder(order_no='OUT-PRET-001', date=date.today(), business_type='采购退货出库', supplier_id=sup.id,
                      warehouse=wh.name, status='completed', source_in_order_id=in_ord.id, total_amount=15.0)
    db.session.add(po_ret)
    db.session.flush()
    db.session.add(OutOrderItem(out_order_id=po_ret.id, material_id=mat.id, quantity=3.0, price=5.0, amount=15.0,
                                source_in_order_item_id=in_item.id))

    # 销售订单 -> 已发货 8 -> 销售退货入库 2（净实发 6）
    so = SalesOrder(order_no='SO-RET-001', date=date.today(), customer_id=cust.id, warehouse=wh.name, warehouse_id=wh.id,
                    status='confirmed', shipment_status='partial', total_amount=50.0)
    db.session.add(so)
    db.session.flush()
    so_item = SalesOrderItem(sales_order_id=so.id, material_id=mat.id, quantity=10.0, shipped_quantity=8.0,
                             price=5.0, tax_rate=0.0, amount=50.0, tax_included_amount=50.0, untaxed_amount=50.0, tax_amount=0.0)
    db.session.add(so_item)
    db.session.flush()
    so_ret = InOrder(order_no='IN-SRET-001', date=date.today(), business_type='销售退货入库', customer_id=cust.id,
                     warehouse=wh.name, status='completed', source_sales_order_id=so.id, total_amount=10.0)
    db.session.add(so_ret)
    db.session.flush()
    db.session.add(InOrderItem(in_order_id=so_ret.id, material_id=mat.id, quantity=2.0, price=5.0, amount=10.0,
                               source_sales_order_item_id=so_item.id))
    db.session.commit()

    po_html = client.get(f'/purchase_order/{po.id}').get_data(as_text=True)
    assert 'OUT-PRET-001' in po_html
    assert '净实收' in po_html
    assert '7.00' in po_html

    so_html = client.get(f'/sales/{so.id}').get_data(as_text=True)
    assert 'IN-SRET-001' in so_html
    assert '净实发' in so_html
    assert '6.00' in so_html


def test_print_queue_deduplicates_recent_pending_jobs(bom_case):
    """G12：5 分钟内重复提交同单据打印任务直接复用原 pending 任务；force_reprint=True 允许强制补打。"""
    client, ids = bom_case
    from app import Material, PrintJob, db

    mat = db.session.get(Material, ids['material'])
    r1 = client.post('/print_queue/jobs', json={'job_type': 'material_archive', 'target_id': mat.id, 'copies': 1})
    assert r1.status_code == 200
    j1 = r1.get_json()['job_id']

    r2 = client.post('/print_queue/jobs', json={'job_type': 'material_archive', 'target_id': mat.id, 'copies': 1})
    assert r2.status_code == 200
    body2 = r2.get_json()
    assert body2.get('deduplicated') is True
    assert body2['job_id'] == j1
    assert PrintJob.query.filter_by(job_type='material_archive', target_id=mat.id).count() == 1

    r3 = client.post('/print_queue/jobs', json={
        'job_type': 'material_archive', 'target_id': mat.id, 'copies': 1, 'force_reprint': True
    })
    assert r3.status_code == 200
    assert r3.get_json()['job_id'] != j1
    assert PrintJob.query.filter_by(job_type='material_archive', target_id=mat.id).count() == 2


def test_duplicate_warning_force_submit_writes_audit_reason(bom_case):
    """G11/G-15：人工确认忽略疑似重复提醒（force=true）完成入库单时，审计日志留痕。"""
    client, ids = bom_case
    from app import InOrder, InOrderItem, Material, OperationAudit, Supplier, Warehouse, db

    wh = Warehouse(code='W-DUP', name='重复审计仓', status='active')
    sup = Supplier(code='S-DUP', name='重复测试供应商')
    db.session.add_all([wh, sup])
    db.session.flush()
    mat = db.session.get(Material, ids['material'])

    def make_in(order_no):
        o = InOrder(order_no=order_no, date=date.today(), business_type='采购入库',
                    supplier_id=sup.id, warehouse=wh.name,
                    status='pending', total_amount=25.0)
        db.session.add(o)
        db.session.flush()
        db.session.add(InOrderItem(in_order_id=o.id, material_id=mat.id, quantity=5.0, price=5.0, amount=25.0))
        return o

    first = make_in('IN-DUP-001')
    first.status = 'completed'
    second = make_in('IN-DUP-002')
    db.session.commit()

    # 不带 force 返回 warning
    warn_resp = client.post(f'/in_order/{second.id}/complete', json={})
    assert warn_resp.status_code == 200
    assert warn_resp.get_json()['status'] == 'warning'

    # 带 force=true 强制完成，审计 reason 必须留痕原重复单号
    force_resp = client.post(f'/in_order/{second.id}/complete?force=true', json={})
    assert force_resp.status_code == 200
    assert force_resp.get_json()['status'] == 'success'
    audit = OperationAudit.query.filter_by(operation='complete_in_order', target_id=second.id).order_by(OperationAudit.id.desc()).first()
    assert audit is not None
    assert '人工确认忽略疑似重复提醒' in (audit.reason or '')
    assert 'IN-DUP-001' in (audit.reason or '')

def test_query_presets_isolate_actor_role_and_business_scope():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required for query preset runtime verification')
    script = r'''
const assert = require('node:assert/strict');
const {scopeKey,clean,queryUrl} = require(process.argv[1]);
const scope = new URLSearchParams('type=purchase_in&embedded=1');
assert.ok(scopeKey('7','warehouse','/in_order',scope));
assert.notEqual(scopeKey('7','warehouse','/in_order',scope),scopeKey('8','warehouse','/in_order',scope));
assert.notEqual(scopeKey('7','warehouse','/in_order',scope),scopeKey('7','purchase','/in_order',scope));
assert.notEqual(scopeKey('7','warehouse','/in_order',scope),scopeKey('7','warehouse','/in_order',new URLSearchParams('type=other_in')));
assert.equal(scopeKey('','warehouse','/in_order',scope),'');
const names=new Set(['warehouse_id','status','search','sort','page','type','csrf_token','password']);
const pairs=[null,['warehouse_id','2'],[],['status','pending'],['sort','date'],['page','3'],
    ['type','other_in'],['csrf_token','private'],['password','secret'],['from','https://example.invalid']];
assert.deepEqual(clean(pairs,names),[['warehouse_id','2'],['status','pending'],['sort','date'],['type','other_in']]);
const uri=new URL('https://wms.invalid/in_order?type=purchase_in&embedded=1&page=9');
assert.equal(queryUrl(uri,pairs,names),'/in_order?warehouse_id=2&status=pending&sort=date&type=purchase_in&embedded=1');
assert.equal(queryUrl(uri,[],names),'/in_order?type=purchase_in&embedded=1');
'''
    subprocess.run([node, '-e', script, str(ROOT/'app/static/js/document-list-presets.js')],check=True)
