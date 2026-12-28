"""F31 复核其余列表、单张工作簿及两个不同的期初出口。"""
import csv
from io import StringIO

import pytest

from tests.test_audit95_batch1_permissions import _denied, _login_session, _sheet, batch1_env


@pytest.mark.parametrize('enabled', [False, True])
def test_s1_other_export_bodies(batch1_env, enabled):
    from models import (Contract, InventoryCheck, InventoryCheckItem, Material, ProductionRequisition,
                        ProductionRequisitionItem, PurchaseOrder, PurchaseOrderItem, Supplier,
                        TransferOrder, TransferOrderItem, Warehouse)
    from models.documents import ProjectBOMRevision, ProjectBOMItem

    w = batch1_env['wms']
    with w.app.app_context():
        db = w.db
        w.set_system_setting('price_dimension_enabled', str(int(enabled)))
        w.set_system_setting('location_management_enabled', '0')
        wh = Warehouse.query.one()
        mat = Material.query.filter_by(code='MAT-B1').one()
        supplier = Supplier.query.one()
        db.session.add_all(Warehouse(code=f'W-{i}', name=f'合成仓{i}', status='active') for i in (2, 3, 4))
        check = InventoryCheck(check_no='S1-C', warehouse=wh.name)
        req = ProductionRequisition(req_no='S1-Q', warehouse=wh.name)
        tr = TransferOrder(transfer_no='S1-T', from_warehouse=wh.name, to_warehouse='合成仓2',
                           from_location=wh.name, to_location='合成仓2')
        po = PurchaseOrder(order_no='S1-P', supplier_id=supplier.id, status='pending')
        contract = Contract(contract_no='S1-K', project_name='合成工程')
        db.session.add_all([check, req, tr, po, contract])
        db.session.flush()
        rev = ProjectBOMRevision(contract_id=contract.id, number=1, operator_id=batch1_env['users']['admin'])
        rev.items.append(ProjectBOMItem(material_id=mat.id, code=mat.code, name=mat.name, spec=mat.spec,
                                        quantity=8, unit_id=mat.unit_id, unit_name=mat.unit.name))
        db.session.add_all([
            rev,
            InventoryCheckItem(inventory_check_id=check.id, material_id=mat.id,
                               system_stock=20, actual_stock=18, difference=-2),
            ProductionRequisitionItem(requisition_id=req.id, material_id=mat.id, unit_id=mat.unit_id, quantity=3),
            TransferOrderItem(transfer_order_id=tr.id, material_id=mat.id, unit_id=mat.unit_id,
                              quantity=4, price=11.25, amount=45),
            PurchaseOrderItem(purchase_order_id=po.id, material_id=mat.id, quantity=4, price=11.25, amount=45),
        ])
        db.session.commit()
        check_values = {'单据编号': 'S1-C', '系统库存': 20, '实际库存': 18, '差异数量': -2}
        req_values = {'单据编号': 'S1-Q', '数量': 3, '仓库': wh.name}
        tr_values = {'单据编号': 'S1-T', '调出仓库': wh.name, '调入仓库': '合成仓2', '数量': 4}
        purchase = f'/purchase_order/{po.id}/export'
        paths = {
            '/check/export': check_values, f'/check/{check.id}/export': check_values,
            '/requisition/export': req_values, f'/requisition/{req.id}/export': req_values,
            '/transfer/export': tr_values, f'/transfer/{tr.id}/export': tr_values,
            '/contract/export': {'合同编号': 'S1-K', '工程名称': '合成工程'},
            f'/contract/{contract.id}/project-bom/export': {'工程用量': 8},
            purchase: {'采购单号': 'S1-P', '采购数量': 4, '供应商': supplier.name},
            '/opening_stock/export': {}, '/opening_stock/progress/export': {},
        }
        wid = wh.id
    assert len(batch1_env['users']) == 8
    for role, uid in batch1_env['users'].items():
        client = w.app.test_client()
        _login_session(client, uid)
        for path, expected in paths.items():
            response = client.get(path, query_string={'warehouse_id': wid, 'search': 'MAT-B1'}
                                  if path.endswith('progress/export') else {'warehouse_id': wid},
                                  headers={'X-Requested-With': 'XMLHttpRequest'})
            if (role in ('viewer', 'user') or (role == 'finance' and path.startswith('/opening_stock/'))
                    or (path == purchase and role in ('sales', 'production'))):
                _denied(response)
                continue
            if path == '/opening_stock/export':
                assert response.status_code == 302 and response.location == '/batch_import?type=opening_stock'
                continue
            assert response.status_code == 200, (role, path, response.status_code)
            if path.endswith('progress/export'):
                assert response.mimetype == 'text/csv'
                row, = csv.DictReader(StringIO(response.data.decode('utf-8-sig')))
                assert (row['已建账仓数'], row['仓库总数']) == ('0', '4')
            else:
                row = _sheet(response)
            if path != '/contract/export':
                assert (row['物料编码'], row['物料名称'], row['单位']) == ('MAT-B1', '审计主料', '个')
            assert {key: row[key] for key in expected} == expected, (role, path)
            if enabled and path in ('/transfer/export', purchase):
                assert (row['单价'], row['金额']) == (11.25, 45)
            else:
                assert not {'单价', '金额'}.intersection(row)
                assert not {11.25, 45}.intersection(row.values())
