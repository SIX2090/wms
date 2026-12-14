"""Warehouse policy, dated production availability and unlisted receipts."""
from datetime import date, timedelta
from pathlib import Path
import pytest
import app as w
from tests.document_revision_client import document_post


def test_period_return_is_not_saving():
    from services.operations_reports import compute_requisition_variance
    planned = {1: dict(planned_qty=10, material_code='M1', unit='件')}
    rows, totals = compute_requisition_variance(planned, {}, {1: dict(returned_qty=2)})
    assert rows[0]['returned_qty'] == 2
    assert rows[0]['net_issued_qty'] is None and rows[0]['variance_qty'] is None
    assert rows[0]['variance_rate_pct'] is None and totals['saving_count'] == 0
    assert '净领用' not in totals['breakdown_text']
    other, both = compute_requisition_variance(planned, {2:dict(issued_qty=7, unit='件')},
                                               {1:dict(returned_qty=2),2:dict(returned_qty=1)})
    assert both['quantity'] == 6 and both['saving_count'] == 0


def test_warehouse_rename_notice():
    js = (Path(__file__).resolve().parents[1]/'app/static/js/pages/warehouse.js').read_text('utf8')
    assert '历史单据' in js and '同步' in js and 'showConfirm' in js.split('function submitEdit()',1)[1].split('WMS.api.postRaw',1)[0]


@pytest.fixture
def supply(bom_case):
    client, ids = bom_case
    raw = w.Material(code='SUPPLY', name='按期用料', unit_id=ids['unit'])
    w.db.session.add(raw)
    w.db.session.flush()
    mid = raw.id
    wh = w.Warehouse(code='TEST', name='原料仓',status='active')
    other = w.Material(code='OTHER', name='副产品', unit_id=ids['unit'])
    vendor = w.Supplier(code='V',name='加工厂')
    w.db.session.add_all([wh,other,vendor])
    w.db.session.flush()
    order = w.SubcontractOrder(order_no='SUB-TEST', supplier_id=vendor.id, warehouse=wh.name, status='processing')
    order.items.append(w.SubcontractItem(material_id=mid,quantity=5,unit_id=ids['unit']))
    w.db.session.add(order)
    w.db.session.commit()
    yield client, wh.id, mid, other.id, order.id, vendor.id


@pytest.mark.parametrize('entry',['api','quick','draft','append','complete','import'])
def test_subcontract_receives_only_ordered_products(supply, entry):
    client, wid, mid, extra, oid, vendor = supply
    if entry in ('append','complete'):
        draft = w.SubcontractReceive(receive_no='RCV', subcontract_order_id=oid, status='pending', warehouse='原料仓')
        if entry == 'complete':
            for product in (mid,extra):
                draft.items.append(w.SubcontractReceiveItem(material_id=product, quantity=1))
        w.db.session.add(draft)
        w.db.session.commit()
        rid = draft.id
    before = w.SubcontractReceive.query.count(), w.SubcontractReceiveItem.query.count()
    item = dict(material_code='OTHER',quantity=1,price=2)
    if entry == 'api':
        result=client.post('/api/subcontract/quick_receive',json=dict(order_id=oid,material_id=extra,quantity=1))
    elif entry == 'quick':
        result=client.post(f'/subcontract/{oid}/receive',data=item)
    elif entry == 'draft':
        result=client.post('/subcontract_receive/add',data=dict(subcontract_order_id=oid,
                      material_id=[str(mid),str(extra)], quantity=['1','1'],warehouse='原料仓'))
    elif entry == 'append':
        result=document_post(client,f'/subcontract_receive/{rid}/item/add', data=item)
    elif entry == 'import':
        import io, openpyxl
        wb=openpyxl.Workbook()
        wb.active.append(['委外单号','物料编码','收货数量','仓库'])
        wb.active.append(['SUB-TEST','OTHER',1,'原料仓'])
        buf=io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        result=client.post('/subcontract_receive/import',data={'file':(buf,'qa.xlsx')})
    else:
        result=client.post(f'/subcontract_receive/{rid}/complete')
    assert result.status_code==400 and '其他入库' in result.json['msg'],result.json
    w.db.session.remove()
    assert before==(w.SubcontractReceive.query.count(),w.SubcontractReceiveItem.query.count())
    assert w.StockTransaction.query.count()==0


@pytest.mark.parametrize('days,need,expected',[(None,3,8),(2,3,3),(3,3,3),(-1,3,8),(4,3,8),(2,None,8)])
def test_record_supply(supply,days,need,expected):
    """Only confirmed supplies on time reduce a dated shortage."""
    client, wid, mid, extra, oid, vendor = supply
    inbound=client.post('/in_order/add',json=dict(business_type='采购入库',warehouse_id=wid,supplier_id=vendor,
                        items=[dict(code='SUPPLY',quantity=2,price=1)]))
    assert inbound.status_code==200,inbound.json
    done=client.post(f"/in_order/{inbound.json['id']}/complete",json={})
    assert done.status_code==200,done.json
    due=lambda n:(date.today()+timedelta(days=n)).isoformat() if n else None
    body=dict(scope_type='manual',warehouse_id=wid,include_allocations=False,include_in_transit=True,
              manual_items=[dict(material_id=mid,quantity=10,required_date=due(need))],
              supply_dates={f'sc:{oid}':due(days)} if days else {})
    response=client.post('/mrp/run',json=body)
    assert response.status_code==200,response.json
    w.db.session.remove()
    line=w.MrpRunItem.query.filter_by(material_id=mid).one()
    assert line.net_requirement==expected and line.in_transit_qty==8-expected
    assert 'SUB-TEST' in line.source_breakdown_json
    page=client.get(f'/mrp/{line.mrp_run_id}')
    assert page.status_code==200 and '委外 SUB-TEST 余 5' in page.get_data(as_text=True)
    assert w.StockTransaction.query.count()==1 and w.db.session.get(w.Material,mid).stock==2


def test_unlisted_receipt_error(supply):
    from services.subcontract_receipts import unlisted_receipt_error
    _, _, mid, extra, oid, _ = supply
    order = w.db.session.get(w.SubcontractOrder, oid)
    assert unlisted_receipt_error(order, [mid,mid]) is None
    assert '其他入库' in unlisted_receipt_error(order, [extra])
    assert '其他入库' in unlisted_receipt_error(None, [mid])


@pytest.mark.parametrize('embed', ['', '&embedded=1'])
def test_dashboard_requisition_shortcut_preserves_warehouse(supply, embed):
    from bs4 import BeautifulSoup
    from urllib.parse import parse_qs, urlsplit

    client, wid, *_ = supply
    response = client.get(f'/report/dashboard?warehouse_id={wid}{embed}')
    assert response.status_code == 200
    page = BeautifulSoup(response.get_data(as_text=True), 'html.parser')
    assert ('embedded-page' in page.body.get('class', [])) == bool(embed)
    links = [a['href'] for a in page.select('a.quick-link') if a.get_text(strip=True) == '领料明细']
    assert len(links) == 1
    target = urlsplit(links[0])
    assert target.path == '/report/view/requisition_detail'
    assert parse_qs(target.query)['warehouse_id'] == [str(wid)]
    detail = client.get(links[0])
    assert detail.status_code == 200 and '领料明细报表' in detail.get_data(as_text=True)


def test_subcontract_missing_bom_blocks_partial_draft(bom_case):
    client, ids = bom_case
    wh = w.Warehouse(code='WH1', name='原料仓', status='active')
    vendor = w.Supplier(code='V1', name='供应商')
    products = [w.Material(code=code, name=code, unit_id=ids['unit']) for code in ('B-P', 'NO-BOM')]
    w.db.session.add_all([wh, vendor, *products])
    w.db.session.flush()
    order = w.SubcontractOrder(order_no='SC-2', supplier_id=vendor.id, warehouse=wh.name)
    order.items = [w.SubcontractItem(material_id=product.id, quantity=1) for product in products]
    w.db.session.add(order)
    w.db.session.commit()
    uri = f'/subcontract/{order.id}'
    plan = client.get(uri + '/bom_issue_plan').json
    assert plan['items'] and any('NO-BOM' in s for s in plan['missing_bom_products'])
    result = client.post(uri + '/create_bom_issue_draft', json={})
    assert result.status_code == 400 and 'BOM 缺失' in result.json['msg'], result.json
    assert w.SubcontractIssue.query.count() == 0 and order.bom_snapshot is None
