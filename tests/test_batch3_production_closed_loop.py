# -*- coding: utf-8 -*-
"""批次三生产领料/退料、BOM齐套与委外核销闭环回归测试：
1. BOM 齐套试算（calculate_bom_kitting，扣减销售订单未发占用）+ 按套数下推领料草稿；
2. 物料反查 BOM（find_boms_using_material / /api/bom/where_used）；
3. 已完成工单领料单一键生成「生产退料」其他入库草稿（超退拦截、草稿不改库存、审计留痕）；
4. 委外核销汇总（build_subcontract_reconciliation：产品进度/报废/加工费 + 原材料实发/BOM耗料/余料 + 无BOM不猜测）
   及一键生成「委外余料退回」其他入库草稿闭环；
5. 前端 requisition-bom.js 兼容性与模板契约。
"""
from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_calculate_bom_kitting(bom_case):
    """BOM 齐套试算扣减销售占用并准确计算最大可产套数；按套数下推领料按比例放大用量。"""
    client, ids = bom_case
    from app import (BOM, BOMItem, Customer, Material, ProductionRequisition,
                     SalesOrder, SalesOrderItem, StockTransaction, Warehouse, db)
    from services.production_reconciliation import calculate_bom_kitting

    wh = Warehouse(code='W-KIT', name='齐套测试仓', status='active', is_default=True)
    wh_other = Warehouse(code='W-KIT-2', name='齐套隔离副仓', status='active')
    cust = Customer(code='C-KIT', name='齐套占用客户')
    db.session.add_all([wh, wh_other, cust])
    db.session.flush()

    mat_a = db.session.get(Material, ids['material'])
    mat_a.stock = 25.0
    mat_b = Material(code='B-M2', name='测试子件B', spec='S2', unit_id=ids['unit'], price=8, stock=20)
    db.session.add(mat_b)
    db.session.flush()

    bom = db.session.get(BOM, ids['bom'])
    # 原 BOM 含 mat_a × 2；再加 mat_b × 3
    db.session.add(BOMItem(bom_id=bom.id, material_id=mat_b.id, quantity=3, unit_id=ids['unit'], unit_cost=8, total_cost=24))
    # 仓内库存：mat_a = 25，mat_b = 20
    db.session.add_all([
        StockTransaction(material_id=mat_a.id, warehouse_id=wh.id, location=wh.name,
                         transaction_type='in', quantity=25.0, operator_id=ids['user'], created_at=datetime.now()),
        StockTransaction(material_id=mat_b.id, warehouse_id=wh.id, location=wh.name,
                         transaction_type='in', quantity=20.0, operator_id=ids['user'], created_at=datetime.now()),
    ])
    # 已确认销售订单占用 mat_a = 5（故 mat_a 可用 = 20，最多支持 10 套；mat_b 可用 = 20，最多支持 6 套）
    so = SalesOrder(order_no='SO-KIT-01', date=date.today(), customer_id=cust.id,
                    warehouse=wh.name, warehouse_id=wh.id, status='confirmed', shipment_status='pending', total_amount=25.0)
    db.session.add(so)
    db.session.flush()
    db.session.add(SalesOrderItem(sales_order_id=so.id, material_id=mat_a.id, quantity=5.0, shipped_quantity=0.0,
                                  price=5.0, tax_rate=0.0, amount=25.0, tax_included_amount=25.0, untaxed_amount=25.0, tax_amount=0.0))
    db.session.commit()

    # 服务直调：6 套齐套，10 套缺料
    res6 = calculate_bom_kitting(bom, wh, sets=6)
    assert res6['is_kitted'] is True
    assert res6['max_producible_sets'] == 6
    assert res6['shortage_count'] == 0

    with pytest.raises(ValueError):
        calculate_bom_kitting(bom, wh, sets=0)

    # HTTP 试算 10 套：mat_a 需 20 <= 可用 20 齐套，mat_b 需 30 > 可用 20 缺 10
    api_resp = client.get(f'/api/bom/{bom.id}/kitting', query_string={'warehouse_id': wh.id, 'sets': '10'})
    assert api_resp.status_code == 200
    data = api_resp.get_json()
    assert data['status'] == 'success'
    assert data['is_kitted'] is False
    assert data['max_producible_sets'] == 6
    assert data['shortage_count'] == 1
    by_code = {row['material_code']: row for row in data['items']}
    assert by_code['B-M']['committed_qty'] == 5.0 and by_code['B-M']['available_stock'] == 20.0 and by_code['B-M']['shortage_qty'] == 0.0
    assert by_code['B-M2']['required_qty'] == 30.0 and by_code['B-M2']['shortage_qty'] == 10.0

    # 按 3 套下推领料草稿并携带生产工单号
    push_resp = client.post(f'/bom/{bom.id}/create_requisition', json={
        'warehouse_id': wh.id, 'sets': 3, 'production_order': 'MO-2026-001', 'picker': '张三',
    })
    assert push_resp.status_code == 200
    req_id = push_resp.get_json()['id']
    req = db.session.get(ProductionRequisition, req_id)
    assert req.status == 'pending'
    assert req.production_order == 'MO-2026-001'
    assert req.picker == '张三'
    qty_by_mat = {item.material_id: item.quantity for item in req.items}
    assert qty_by_mat[mat_a.id] == 6.0
    assert qty_by_mat[mat_b.id] == 9.0

    # 非法套数拦截
    bad_push = client.post(f'/bom/{bom.id}/create_requisition', json={'warehouse_id': wh.id, 'sets': -2})
    assert bad_push.status_code == 400


def test_find_boms_using_material(bom_case):
    """物料反查 BOM（Where-Used）：支持按 material_id 与关键词检索，空查询返回 400。"""
    client, ids = bom_case
    from services.production_reconciliation import find_boms_using_material

    rows = find_boms_using_material(material_id=ids['material'])
    assert len(rows) == 1
    assert rows[0]['bom_no'] == 'BOM-AUDIT'
    assert rows[0]['quantity'] == 2.0

    assert find_boms_using_material(keyword='') == []

    resp_bad = client.get('/api/bom/where_used')
    assert resp_bad.status_code == 400

    resp_ok = client.get('/api/bom/where_used', query_string={'keyword': 'B-M'})
    assert resp_ok.status_code == 200
    payload = resp_ok.get_json()
    assert payload['total'] == 1
    assert payload['items'][0]['bom_no'] == 'BOM-AUDIT'
    assert payload['items'][0]['detail_url'] == f"/bom/{ids['bom']}"


def test_requisition_create_return_draft_lifecycle(bom_case):
    """已完成工单领料单可一键生成生产退料其他入库草稿，草稿态与超退均拦截，不直接改库存。"""
    client, ids = bom_case
    from app import (InOrder, Material, OperationAudit, ProductionRequisition,
                     ProductionRequisitionItem, Warehouse, db)

    wh = Warehouse(code='W-REQRET', name='领料退料仓', status='active', is_default=True)
    db.session.add(wh)
    db.session.flush()
    mat = db.session.get(Material, ids['material'])
    before_stock = mat.stock

    req = ProductionRequisition(
        req_no='REQ-RET-001', date=date.today(), bom_id=ids['bom'],
        production_order='MO-RET-88', warehouse=wh.name, status='pending', operator_id=ids['user'],
    )
    db.session.add(req)
    db.session.flush()
    db.session.add(ProductionRequisitionItem(
        requisition_id=req.id, material_id=mat.id, quantity=6.0, issued_quantity=6.0, unit_id=ids['unit'],
    ))
    db.session.commit()

    # 草稿态拒绝退料
    r_pending = client.post(f'/requisition/{req.id}/create_return_draft', json={})
    assert r_pending.status_code == 400

    # 标记完成后：超领料数量退料被拦截
    req.status = 'completed'
    db.session.commit()
    r_over = client.post(f'/requisition/{req.id}/create_return_draft', json={
        'items': [{'material_id': mat.id, 'quantity': 9.0}],
    })
    assert r_over.status_code == 400
    assert '超过原领料数量' in r_over.get_json()['msg']

    # 正常生成部分退料草稿：生成 pending 其他入库单，不改库存，写审计
    r_ok = client.post(f'/requisition/{req.id}/create_return_draft', json={
        'items': [{'material_id': mat.id, 'quantity': 2.5}],
    })
    assert r_ok.status_code == 200
    body = r_ok.get_json()
    assert body['status'] == 'success'
    draft = db.session.get(InOrder, body['id'])
    assert draft.status == 'pending'
    assert draft.business_type == '其他入库'
    assert draft.warehouse == wh.name
    assert 'REQ-RET-001' in (draft.purpose or '') and 'MO-RET-88' in (draft.purpose or '')
    assert len(draft.items) == 1 and draft.items[0].quantity == 2.5
    assert db.session.get(Material, mat.id).stock == before_stock
    audit = OperationAudit.query.filter_by(operation='create_requisition_return_draft', target_id=draft.id).first()
    assert audit is not None


def test_build_subcontract_reconciliation(bom_case):
    """委外核销汇总准确核算产品进度、报废、加工费、BOM理论耗料与外协余料，并支持生成余料退回入库草稿。"""
    client, ids = bom_case
    from app import (BOM, InOrder, Material, OperationAudit, SubcontractIssue,
                     SubcontractIssueItem, SubcontractItem, SubcontractOrder,
                     SubcontractReceive, SubcontractReceiveItem, Supplier, Warehouse, db)
    from routes.mrp import _load_active_bom_nodes
    from services.production_reconciliation import build_subcontract_reconciliation, freeze_subcontract_bom

    wh = Warehouse(code='W-SC-REC', name='委外核销仓', status='active', is_default=True)
    sup = Supplier(code='S-SC-REC', name='核销测试外协厂')
    prod_mat = Material(code='B-P', name='审计产品', spec='成品', unit_id=ids['unit'], price=20, stock=0)
    no_bom_mat = Material(code='NO-BOM-P', name='无BOM成品', spec='S', unit_id=ids['unit'], price=10, stock=0)
    db.session.add_all([wh, sup, prod_mat, no_bom_mat])
    db.session.flush()
    raw_mat = db.session.get(Material, ids['material'])  # BOM-AUDIT：B-P 单套消耗 B-M × 2

    sc = SubcontractOrder(order_no='SC-REC-001', date=date.today(), supplier_id=sup.id,
                          warehouse=wh.name, status='processing', operator_id=ids['user'])
    db.session.add(sc)
    db.session.flush()
    db.session.add(SubcontractItem(subcontract_order_id=sc.id, material_id=prod_mat.id, quantity=10.0, unit_id=ids['unit']))
    nodes, defaults = _load_active_bom_nodes()
    sc.bom_snapshot = freeze_subcontract_bom([{'material_id': prod_mat.id, 'material_code': prod_mat.code}], nodes, defaults)

    issue = SubcontractIssue(issue_no='SI-REC-001', date=date.today(), subcontract_order_id=sc.id,
                             supplier_id=sup.id, warehouse=wh.name, status='completed', operator_id=ids['user'])
    rec = SubcontractReceive(receive_no='SR-REC-001', date=date.today(), subcontract_order_id=sc.id,
                             supplier_id=sup.id, warehouse=wh.name, status='completed',
                             total_quantity=6.0, total_scrap=1.0, operator_id=ids['user'])
    db.session.add_all([issue, rec])
    db.session.flush()
    db.session.add(SubcontractIssueItem(issue_id=issue.id, material_id=raw_mat.id, quantity=25.0, unit_id=ids['unit']))
    db.session.add(SubcontractReceiveItem(receive_id=rec.id, material_id=prod_mat.id, quantity=6.0,
                                          scrap_quantity=1.0, unit_id=ids['unit'], price=5.0, amount=30.0))
    db.session.commit()

    recon = build_subcontract_reconciliation(sc)
    assert recon['summary']['bom_complete'] is True
    assert recon['summary']['planned_total'] == 10.0
    assert recon['summary']['received_total'] == 6.0
    assert recon['summary']['remaining_total'] == 4.0
    assert recon['summary']['scrap_total'] == 1.0
    assert recon['summary']['processing_amount_total'] == 30.0
    assert recon['products'][0]['bom_no'] == 'BOM-AUDIT'
    # 理论耗料 = (已收 6 + 报废 1) × 单套 2 = 14；外协余料 = 25 - 14 = 11
    mat_row = recon['materials'][0]
    assert mat_row['issued_qty'] == 25.0
    assert mat_row['theoretical_consumed_qty'] == 14.0
    assert mat_row['vendor_remaining_qty'] == 11.0
    active_bom = BOM.query.filter_by(bom_no='BOM-AUDIT').one()
    active_bom.items[0].quantity = 99
    active_bom.status = 'inactive'
    db.session.commit()
    assert build_subcontract_reconciliation(sc)['materials'][0]['theoretical_consumed_qty'] == 14.0

    # 详情页渲染核销看板与余料退回按钮
    detail_html = client.get(f'/subcontract/{sc.id}').get_data(as_text=True)
    assert 'id="subcontractReconciliationCard"' in detail_html
    assert '生成余料退回入库草稿' in detail_html
    assert '14.00' in detail_html and '11.00' in detail_html

    # 一键生成余料退回入库草稿：默认带出外协在手余料 11.0
    ret_resp = client.post(f'/subcontract/{sc.id}/create_return_draft', json={})
    assert ret_resp.status_code == 200
    ret_body = ret_resp.get_json()
    draft = db.session.get(InOrder, ret_body['id'])
    assert draft.status == 'pending'
    assert draft.business_type == '其他入库'
    assert draft.supplier_id == sup.id
    assert 'SC-REC-001' in (draft.purpose or '')
    assert len(draft.items) == 1 and draft.items[0].quantity == 11.0
    assert OperationAudit.query.filter_by(operation='create_subcontract_return_draft', target_id=draft.id).first() is not None

    # 完成该退料入库单后，委外核销中已退余料=11，外协在手余料归 0
    draft.status = 'completed'
    db.session.commit()
    recon_after = build_subcontract_reconciliation(sc)
    assert recon_after['materials'][0]['returned_qty'] == 11.0
    assert recon_after['materials'][0]['vendor_remaining_qty'] == 0.0
    assert len(recon_after['related_return_orders']) == 1

    # 无启用 BOM 的委外产品：bom_complete=False 且理论耗料为 None（不猜测）
    sc2 = SubcontractOrder(order_no='SC-NOBOM-01', date=date.today(), supplier_id=sup.id,
                           warehouse=wh.name, status='processing', operator_id=ids['user'])
    db.session.add(sc2)
    db.session.flush()
    db.session.add(SubcontractItem(subcontract_order_id=sc2.id, material_id=no_bom_mat.id, quantity=5.0, unit_id=ids['unit']))
    iss2 = SubcontractIssue(issue_no='SI-NOBOM-01', date=date.today(), subcontract_order_id=sc2.id,
                            supplier_id=sup.id, warehouse=wh.name, status='completed', operator_id=ids['user'])
    db.session.add(iss2)
    db.session.flush()
    db.session.add(SubcontractIssueItem(issue_id=iss2.id, material_id=raw_mat.id, quantity=8.0, unit_id=ids['unit']))
    db.session.commit()
    recon2 = build_subcontract_reconciliation(sc2)
    assert recon2['summary']['bom_complete'] is False
    assert recon2['materials'][0]['theoretical_consumed_qty'] is None
    assert recon2['materials'][0]['vendor_remaining_qty'] == 8.0


def test_requisition_bom_js_supports_sets_and_keeps_legacy_payload():
    """requisition-bom.js 在带套数时传 sets 与 production_order，默认 1 套保持原精简 payload。"""
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    js_path = str(ROOT / 'app/static/js/requisition-bom.js')
    script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const src = fs.readFileSync(process.argv[1], 'utf8');

async function runCase(setsValue, orderValue, expectedData) {
  const calls = [];
  const elements = {
    bomRequisitionForm: { reportValidity: () => true, addEventListener: () => {} },
    bomRequisitionSubmit: { disabled: false },
    bomRequisitionId: { value: '12' },
    bomRequisitionWarehouse: { value: '2' },
    bomRequisitionLocation: { value: 'A-01' },
    bomRequisitionSets: setsValue === null ? null : { value: setsValue },
    bomRequisitionOrder: orderValue === null ? null : { value: orderValue },
  };
  const ctx = {
    document: {
      getElementById: (id) => elements[id] || null,
      addEventListener: () => {},
    },
    window: { location: { href: '', search: '' } },
    URLSearchParams,
    showToast: (msg) => { throw new Error('unexpected toast: ' + msg); },
    WMS: { api: { post: async (url, data) => { calls.push({ url, data }); return { id: 99 }; } } },
  };
  vm.runInNewContext(src, ctx);
  await ctx.submitBomRequisition({ preventDefault: () => {} });
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [{ url: '/bom/12/create_requisition', data: expectedData }]);
  assert.equal(ctx.window.location.href, '/requisition/99');

  const link = '/requisition/99?from_result=checked';
  ctx.WMS.api.post = async () => ({id:99, redirect_url:link});
  await ctx.submitBomRequisition({ preventDefault: () => {} });
  assert.equal(ctx.window.location.href, link);
  ctx.window.location.search = '?embedded=1';
  await ctx.submitBomRequisition({ preventDefault: () => {} });
  assert.equal(ctx.window.location.href, link + '&embedded=1');
}

(async () => {
  await runCase(null, null, { warehouse_id: 2, location: 'A-01' });
  await runCase('1', '', { warehouse_id: 2, location: 'A-01' });
  await runCase('3.5', 'MO-77', { warehouse_id: 2, location: 'A-01', sets: 3.5, production_order: 'MO-77' });
  console.log('REQUISITION_BOM_JS_OK');
})();
"""
    res = subprocess.run([node, '-e', script, js_path], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert res.returncode == 0, res.stdout + res.stderr
    assert 'REQUISITION_BOM_JS_OK' in res.stdout
