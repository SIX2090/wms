"""Actual saved Excel labels preview and print in the unified label selector."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app import app, db, ExcelPrintTemplate, Material, User


@pytest.fixture()
def excel_label_case(tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, 'TESTING', True)
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(app, 'static_folder', str(tmp_path))
    folder = tmp_path / 'uploads/print_templates'
    folder.mkdir(parents=True)
    path = folder / 'label.xlsx'
    book = Workbook()
    sheet = book.active
    sheet['A1'] = '{item.code}'
    sheet['B1'] = '{item.brand}'
    sheet['C1'] = '{img_qrcode:item.code}'
    sheet['A2'] = '{item.name}'
    sheet.merge_cells('A2:B2')
    sheet['A3'] = '{item.spec}'
    sheet.merge_cells('A3:B3')
    sheet.merge_cells('C1:C3')
    for row, height in [(1, 20), (2, 40), (3, 40)]:
        sheet.row_dimensions[row].height = height
    sheet['A2'].font = Font(size=16, bold=True)
    sheet['A2'].alignment = Alignment(wrap_text=True)
    sheet.print_area = 'A1:C3'
    sheet['D5'] = 'excluded by print area'
    book.save(path)
    book.close()
    with app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        user = User(username='excel-direct', role='admin', password_hash='unused', must_change_password=False)
        materials = [Material(code='EX / A&B', brand='品牌甲', name='<b>名称甲</b>', spec='规格甲'),
                     Material(code='EX-002', brand='品牌乙', name='名称乙', spec='规格乙')]
        template = ExcelPrintTemplate(name='Excel三行二维码', target_type='label', target_code='material_label',
                                      excel_template_path='/static/uploads/print_templates/label.xlsx')
        db.session.add_all([user, template, *materials])
        db.session.commit()
        uid, tid, mids = user.id, template.id, ','.join(str(m.id) for m in materials)
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(uid), True
    yield client, tid, mids, path
    with app.app_context():
        assert Material.query.count() == 2
        db.session.remove()
        db.drop_all()


def test_build_excel_label_preview(excel_label_case):
    client, tid, mids, path = excel_label_case
    before = path.read_bytes()
    response = client.get('/label/excel_preview', query_string={
        'ids': mids, 'template_id': tid, 'qr_base_url': 'https://wms.example'})
    assert response.status_code == 200
    data = response.json
    assert data['status'] == 'success'
    assert len(data['labels']) == 2
    first = data['labels'][0]
    assert (first['width'], first['height']) == (90, 50)
    texts = [cell['text'] for cell in first['cells']]
    assert 'EX / A&B' in texts and '品牌甲' in texts and '<b>名称甲</b>' in texts and '规格甲' in texts
    assert 'excluded by print area' not in texts
    name = next(cell for cell in first['cells'] if cell['text'] == '<b>名称甲</b>')
    assert 'bold' in name['css'] and 'pre-wrap' in name['css']
    assert name['width'] > first['cells'][0]['width']
    image = next(cell['image'] for cell in first['cells'] if cell.get('image'))
    assert image.startswith('data:image/png;base64,')
    from services.material_label import material_label_qr
    with app.test_request_context('/'):
        expected = material_label_qr('EX / A&B', 'https://wms.example')
    assert expected['qrcode'] == 'https://wms.example/mobile/material?code=EX+%2F+A%26B'
    assert image == 'data:image/png;base64,' + expected['qrcode_png']
    assert path.read_bytes() == before
    assert not response.headers.get('Content-Disposition')
    assert '名称乙' in [cell['text'] for cell in data['labels'][1]['cells']]


def test_excel_preview_never_falls_back_for_missing_or_wrong_template(excel_label_case):
    client, tid, mids, path = excel_label_case
    assert app.test_client().get('/label/excel_preview').status_code == 302
    assert client.get('/label/excel_preview', query_string={'ids': mids, 'template_id': 99999}).status_code == 404
    path.unlink()
    response = client.get('/label/excel_preview', query_string={'ids': mids, 'template_id': tid})
    assert response.status_code == 400 and response.json['status'] == 'error'
    assert '模板文件' in response.json['msg']


def test_excel_formula_is_visible_failure_instead_of_wrong_print(excel_label_case):
    from openpyxl import load_workbook
    client, tid, mids, path = excel_label_case
    book = load_workbook(path)
    book.active['A1'] = '=1+1'
    book.save(path)
    book.close()
    response = client.get('/label/excel_preview', query_string={'ids': mids, 'template_id': tid})
    assert response.status_code == 400 and '公式' in response.json['msg']


def test_excel_preview_keeps_embedded_images_and_enforces_label_scope(excel_label_case):
    from openpyxl import load_workbook
    from openpyxl.drawing.image import Image as XLImage
    from PIL import Image
    client, tid, mids, path = excel_label_case
    logo_path = path.parent / 'logo.png'
    Image.new('RGB', (12, 10), 'black').save(logo_path)
    book = load_workbook(path)
    book.active.add_image(XLImage(logo_path), 'B1')
    book.save(path)
    book.close()
    response = client.get('/label/excel_preview', query_string={'ids': mids, 'template_id': tid})
    assert response.status_code == 200
    assert len(response.json['labels'][0]['images']) == 1
    assert response.json['labels'][0]['images'][0]['src'].startswith('data:image/png;base64,')
    assert client.get('/label/excel_preview', query_string={'ids': '', 'template_id': tid}).status_code == 400
    assert client.get('/label/excel_preview', query_string={'ids': mids, 'template_id': tid,
                                                         'qr_base_url': 'javascript:bad'}).status_code == 400
    with app.app_context():
        db.session.get(ExcelPrintTemplate, tid).target_type = 'report'
        db.session.commit()
    assert client.get('/label/excel_preview', query_string={'ids': mids, 'template_id': tid}).status_code == 404


def test_unified_selector_switches_excel_and_back_and_blocks_stale_print(excel_label_case):
    from tests.test_batch_label_template_loading_runtime import Nodes, PROGRAM
    from tests.template_config import read_config
    client, _, mids, _ = excel_label_case
    html = client.get('/label/batch_print', query_string={'ids': mids}).text
    # Only one template selector belongs to the main print toolbar.
    toolbar = re.search(r'<div id="labelPrintToolbar"[^>]*>(.*?)</div>', html, re.S)[1]
    assert [attrs.get('id') for tag, attrs in Nodes(toolbar).nodes if tag == 'select'] == ['templateSelect']
    export = re.search(r'<details id="excelExportOptions"[^>]*>(.*?)</details>', html, re.S)[1]
    assert 'id="excelTemplateSelect"' in export
    branch = r'''
 if(p.action==='unified_excel'){
  await finish(excel,{status:'success',templates:[{id:19,name:'Excel三行二维码',is_default:true,has_file:true,edit_url:'/global_print_template/19/edit'},{id:23,name:'Excel备用',has_file:true}]});
  assert(ids.templateSelect.textContent.includes('Excel三行二维码'));
  assert.equal(ids.templateSelect.value,'excel:19');
  assert.equal(ids.selectedLabelTemplate.value,'excel:19','QR address update preserves selected template');
  const preview19=calls.find(call=>call.url.startsWith('/label/excel_preview?')&&call.url.includes('template_id=19')).url;
  assert(preview19.includes('ids=1%2C2'));
  assert.equal(ctx.printLabels(),false);
  const data19={status:'success',template_name:'Excel三行二维码',labels:[{width:90,height:50,scale:1,content_width:100,content_height:40,cells:[{text:'<b>real Excel name</b>',css:'font-weight:bold',left:0,top:0,width:100,height:40}],images:[]}]};
  await finish(preview19,data19);
  assert.equal(ids.labelsContainer.getAttribute('data-wms-print-state'),'ready');
  assert(ids.labelsContainer.textContent.includes('<b>real Excel name</b>'));
  assert.equal(ctx.printLabels(),true);assert.equal(printed,1);assert.equal(opened.length,0);
  ctx.loadExcelTemplates();
  await finish(excel,{status:'success',templates:[{id:19,name:'Excel三行二维码',is_default:true,has_file:true},{id:23,name:'Excel备用',has_file:true}]});
  assert.equal(all(ids.templateSelect,'option').filter(node=>node.value==='excel:19').length,1,'refresh must not duplicate options');
  assert.equal(ids.templateSelect.value,'excel:19','refresh keeps the selected Excel template');
  await finish(preview19,data19);
  select('excel:23');
  const preview23=calls.find(call=>call.url.startsWith('/label/excel_preview?')&&call.url.includes('template_id=23')).url;
  await finish(preview23,{status:'error',msg:'模板文件损坏'},'business');
  assert.equal(ids.labelsContainer.getAttribute('data-wms-print-state'),'error');
  assert.equal(ctx.printLabels(),false);assert.equal(printed,1);assert.equal(opened.length,0);
  return;
 }
'''
    program = PROGRAM.replace(" if(p.action==='token')", branch + " if(p.action==='token')")
    root = Path(__file__).resolve().parents[1]
    payload = dict(action='unified_excel', nodes=Nodes(html).nodes, labelConfig=read_config(html, "labelConfigData"),
                   scripts=[body for attrs, body in re.findall(r'<script([^>]*)>(.*?)</script>', html, re.S) if 'src=' not in attrs and 'application/json' not in attrs],
                   api=(root / 'app/static/js/api.js').read_text(encoding='utf-8'))
    result = subprocess.run([shutil.which('node'), '-e', program], input=json.dumps(payload),
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('second', [0, 5])
def test_label_stock_scope_through_workbook(excel_label_case, second):
    import io
    from openpyxl import load_workbook
    from app import StockTransaction, Warehouse
    from services.warehouse_stock_service import apply_stock_delta

    client, tid, mids, path = excel_label_case
    book = load_workbook(path)
    book.active['A3'] = 'Q={item.stock}'
    book.save(path)
    book.close()
    mid = int(mids.split(',')[0])
    with app.app_context():
        whs = [Warehouse(code=f'WH{i}', name=f'标签仓{i}', status='active') for i in range(4)]
        whs[-1].status = 'disabled'
        db.session.add_all(whs)
        db.session.flush()
        mat = db.session.get(Material, mid)
        for wh, qty in zip(whs, (2, second)):
            if qty:
                ok, message = apply_stock_delta(mat, qty, transaction_type='in', warehouse=wh,
                                                operator_id=User.query.first().id)
                assert ok, message
        db.session.commit()
        expected = {wh.id: sum(row.quantity for row in StockTransaction.query.filter_by(
            material_id=mid, warehouse_id=wh.id)) for wh in whs}
        assert list(expected.values()) == [2, second, 0, 0]
        first, other, _, inactive = expected
        before = StockTransaction.query.count()
    for params, value in [({'warehouse_id': first}, 2), ({'warehouse': 'WH1'}, second),
                          ({'warehouse': '标签仓1'}, second), ({}, 2 + second)]:
        query = dict(ids=mid, template_id=tid, **params)
        html = client.get('/label/batch_print', query_string=query)
        assert html.status_code == 200
        if params:
            assert 'name="warehouse_id" value="%s"' % (first if value == 2 else other) in html.text
        preview = client.get('/label/excel_preview', query_string=query)
        assert preview.status_code == 200
        assert f'Q={value}' in [c['text'] for c in preview.json['labels'][0]['cells']]
        response = client.get('/label/batch_print_excel', query_string={**query, 'copies': '2'})
        assert response.status_code == 200
        book = load_workbook(io.BytesIO(response.data))
        assert [sheet['A3'].value for sheet in book] == [f'Q={value}'] * 2
        book.close()
    for bad in ('0', '999999', 'bad', inactive):
        for endpoint in ('batch_print', 'excel_preview', 'batch_print_excel'):
            assert client.get('/label/' + endpoint, query_string={
                'warehouse_id': bad, 'ids': mid, 'template_id': tid}).status_code == 400
    with app.app_context():
        assert StockTransaction.query.count() == before
        assert db.session.get(Material, mid).stock == 2 + second


@pytest.mark.parametrize('endpoint', ['batch_print', 'excel_preview', 'batch_print_excel'])
def test_numeric_label_warehouse_alias_does_not_switch_store(excel_label_case, endpoint):
    from app import Warehouse, StockTransaction
    from services.warehouse_stock_service import apply_stock_delta
    from openpyxl import load_workbook
    import io
    client, tid, mids, path = excel_label_case
    mid = int(mids.split(',')[0])
    book = load_workbook(path)
    book.active['A3'] = 'Q={item.stock}'
    book.save(path)
    book.close()
    with app.app_context():
        mat = db.session.get(Material, mid)
        for i, name, qty in [(1, '2', 2), (2, '乙仓', 5)]:
            wh = Warehouse(id=i, code=f'WH{i}', name=name, status='active')
            db.session.add(wh)
            db.session.flush()
            assert apply_stock_delta(mat, qty, transaction_type='in', warehouse=wh,
                                     operator_id=User.query.first().id)[0]
        db.session.commit()
    def result(**params):
        return client.get('/label/' + endpoint, query_string=dict(ids=mid, template_id=tid, **params))
    assert result(warehouse='2').status_code == 400
    for scope, wid, qty in [({'warehouse_text': '2'}, 1, 2), ({'warehouse_id': '2'}, 2, 5),
                            ({'warehouse': '1'}, 1, 2)]:
        r = result(**scope)
        assert r.status_code == 200
        if endpoint == 'batch_print':
            assert f'name="warehouse_id" value="{wid}"' in r.text
        elif endpoint == 'excel_preview':
            assert f'Q={qty}' in [c['text'] for c in r.json['labels'][0]['cells']]
        else:
            book = load_workbook(io.BytesIO(r.data))
            assert book.active['A3'].value == f'Q={qty}'
            book.close()
    with app.app_context():
        assert [(r.warehouse_id, r.quantity) for r in StockTransaction.query.order_by(StockTransaction.id)] == [(1, 2), (2, 5)]


@pytest.mark.parametrize('conflict', [True, False])
def test_label_repeated_source_material_copies(excel_label_case, conflict):
    from app import Warehouse, InOrder, InOrderItem
    from tests.template_config import read_config
    client, tid, mids, path = excel_label_case
    mid = int(mids.split(',')[0])
    with app.app_context():
        order = InOrder(order_no='SYN-LABEL', status='pending', warehouse='甲')
        db.session.add_all([order, Warehouse(id=1, code='A', name='甲'), Warehouse(id=2, code='B', name='乙')])
        db.session.flush()
        for i in (11, 12):
            db.session.add(InOrderItem(id=i, in_order_id=order.id, material_id=mid, quantity=9, price=0, amount=0))
        db.session.commit()
    page = client.get('/print_in_order_labels?ids=11,12' + ('&warehouse_id=2' if conflict else ''))
    if conflict:
        assert page.status_code == 400
        return
    assert page.status_code == 200
    rows = read_config(page.text, 'labelConfigData')['materials']
    assert [(row['id'], row.get('copies')) for row in rows] == [(mid, 2)]
    for copies in (2, 3):
        query = dict(template_id=tid, ids=str(mid), in_item_ids='11,12', copies=str(copies))
        assert len(client.get('/label/excel_preview', query_string=query).json['labels']) == copies
        import io
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(client.get('/label/batch_print_excel', query_string=query).data))
        assert len(book.worksheets) == copies
        book.close()
