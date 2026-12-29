import json
from pathlib import Path
import shutil
import subprocess

import pytest
from tests.frontend_page_source import page_source

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('page', ['in', 'out'])
@pytest.mark.parametrize('text,expected', [
    ('M1\t2\t0', [('M1','2','0.00')]),
    ('M1\t2\t', [('M1','2','12.00')]),
    ('M1\t-3\t5', []), ('M1\t2abc\t5', []),
    ('M1\t0.001\t5', []), ('M1\tInfinity\t5', []),
    ('M1\t2\tbad', []), ('M1\t2\t-1', []),
    ('M1\t2\t0.001', []), ('M350\t2\t5', [('M350','2','5.00')]),
])
def test_paste_numeric_validation_and_cache_misses(page, text, expected):
    actual = _run_paste(page, text)
    assert [(r['code'], float(r['qty']), r['price']) for r in actual['rows']] == [(c,float(q),p) for c,q,p in expected]
    assert actual['draftSaves'] == bool(expected)
    if not expected:
        assert actual['removed'] is False
        assert actual['text'] == text
    if 'M350' in text:
        assert len(actual['calls']) == 1


@pytest.mark.parametrize('page', ['in', 'out'])
def test_partial_failure_keeps_only_failed_rows_for_retry(page):
    result = _run_paste(page, 'M1\t2\t0\nM1\t-1\t5')
    assert len(result['rows']) == 1
    assert result['draftSaves'] == 1
    assert result['text'] == 'M1\t-1\t5'
    assert not result['removed']


@pytest.mark.parametrize('page', ['in', 'out'])
def test_failed_lookup_does_not_mutate_rows_or_discard_paste(page):
    result = _run_paste(page, 'M350\t2\t5', fail=True)
    assert result['rows'] == []
    assert result['text'] == 'M350\t2\t5'
    assert not result['removed']
    assert result['disabled'] is False
    assert result['draftSaves'] == 0


@pytest.mark.parametrize('page', ['in', 'out'])
def test_existing_blank_row_import_marks_a_draft_without_new_dom_rows(page):
    result = _run_paste(page, 'M1\t2\t0', seed_empty=True)
    assert [(row['code'], float(row['qty'])) for row in result['rows']] == [('M1',2)]
    assert result['newRows'] == 0
    assert result['draftSaves'] == 1


def test_outbound_paste_keeps_single_entry_placeholder_after_bulk():
    result = _run_paste('out', 'M1\t1\nM1\t2\nM1\t3', seed_empty=True)
    assert [row['qty'] for row in result['rows']] == ['1', '2', '3']
    assert result['newRows'] == 2
    assert result['entryRowEnsures'] == [True]


@pytest.mark.parametrize('page', ['in', 'out'])
def test_unexpected_row_error_prevents_reimporting_already_inserted_rows(page):
    result = _run_paste(page, 'M1\t2\nM1\t3', fail_after_first=True)
    assert len(result['rows']) == 2
    assert result['rows'][0]['qty'] == '2'
    assert result['rows'][1]['qty'] == '3'
    assert result['disabled'] is True
    assert result['removed'] is False
    assert result['draftSaves'] == 1


@pytest.mark.parametrize('page', ['in', 'out'])
def test_repeated_click_and_cancel_during_lookup_do_not_duplicate_or_insert(page):
    result=_run_paste(page,'M350\t2\t0',repeat=True)
    assert len(result['rows'])==1 and len(result['calls'])==1
    cancelled=_run_paste(page,'M350\t2\t0',cancel=True)
    assert cancelled['rows']==[] and not cancelled['removed']


@pytest.mark.parametrize('page', ['shared','adjustment'])
@pytest.mark.parametrize('quantity', ['-1','2abc','0.001','Infinity'])
def test_adjacent_paste_forms_reject_malformed_quantity(page,quantity):
    result=_run_paste(page,'M1\t'+quantity)
    assert result['rows']==[] and not result['removed']


@pytest.mark.parametrize('page', ['shared','adjustment'])
def test_adjacent_paste_forms_resolve_uncached_material(page):
    result=_run_paste(page,'M350\t2\t备注')
    assert len(result['rows'])==1 and result['rows'][0]['code']=='M350'


def test_stocktake_paste_accepts_zero_actual_stock():
    result=_run_paste('shared','M1\t0',doc_type='check')
    assert len(result['rows'])==1 and float(result['rows'][0]['qty'])==0


def test_stocktake_paste_scans_available_rows_once():
    result = _run_paste('shared', 'M1\t0\nM1\t2.50\nM1\t3', doc_type='check')
    assert [float(row['qty']) for row in result['rows']] == [0, 2.5, 3]
    assert result['rowScans'] == 1
    assert result['removed']



@pytest.mark.parametrize('page', ['in', 'out'])
@pytest.mark.parametrize('value,expected', [('0.001','3'),('2.345','3'),('0.25','0.25'),('2','2.00')])
def test_bulk_quantity_preserves_valid_decimals_and_rejects_rounding_to_zero(page,value,expected):
    node=shutil.which('node')
    if not node: pytest.skip('Node.js required')
    path = 'app/static/js/pages/in-order-add.js' if page == 'in' else 'app/static/js/pages/out-order-add.js'
    source = (ROOT / path).read_text(encoding='utf-8')
    function='function applyBatchUpdate()'+source.split('function applyBatchUpdate()',1)[1].split('\n}',1)[0]+'\n}'
    script=r'''
const fields={'.material-code':{value:'M1'},'.material-qty':{value:'3'}};
const row={querySelector(s){return fields[s];}};
const input={value:VALUE,focus(){}};
const document={getElementById(id){return {batchUpdateField:{value:'quantity'},batchUpdateValue:input,batchUpdateModal:{remove(){}}}[id];},querySelectorAll(){return [row];}};
function showToast(){} function alert(){} function calcAmount(){} function calcTotal(){}
''' .replace('VALUE',json.dumps(value))+function+"\napplyBatchUpdate();process.stdout.write(fields['.material-qty'].value);"
    r=subprocess.run([node,'-e',script],capture_output=True,text=True,encoding='utf-8',check=True)
    assert r.stdout==expected


def _run_paste(page, text, fail=False, repeat=False, cancel=False, doc_type='requisition',
               warehouse='仓库A', switch=False, refreshing=False, batch_enabled=True, material_code='M1',
               quantity_only=False, seed_empty=False, fail_after_first=False):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    filename={'shared':'document_table_form.html','adjustment':'adjustment_add.html'}.get(page,f'{page}_order_add.html')
    source = page_source(ROOT / 'app/templates' / filename)
    start = source.index('function parsePastedData()')
    if source[start-6:start] == 'async ':
        start -= 6
    function = source[start:source.index('\nfunction findEmptyRow()',start)]
    script = r'''
const rows=[],calls=[]; let removed=false, rowScans=0, draftSaves=0, newRows=0;const entryRowEnsures=[];
const pasteArea={value:TEXT,isConnected:true,readOnly:false};
const warehouseField={value:WAREHOUSE,selectedOptions:[{textContent:WAREHOUSE}]};
const button={disabled:false}; const result={textContent:'',style:{}};
const modal={remove(){removed=true;},appendChild(){}};
const document={documentElement:{dataset:{batchManagement:BATCH_ENABLED ? 'on' : 'off'}},
 getElementById(id){return {pasteArea,pasteModal:modal,pasteImportResult:result,
    materialTableBody: SEED_EMPTY ? {rows} : undefined}[id];},
 querySelectorAll(selector){
   if(selector!=='#docTableBody tr')throw new Error('unexpected selector '+selector);
   rowScans++;
   return rows.slice();
 },
 querySelector(s){return s.startsWith('[name="warehouse') ? warehouseField : s.includes('last-child') ? rows.at(-1) : button;},createElement(){return result;}};
const materials=[{code:MATERIAL_CODE,price:12}];
const salesQuantityOnly=QUANTITY_ONLY;
const docType=DOC_TYPE;
const WMS={activeDocumentDraft:{scheduleSave(){draftSaves++;}},api:{get:async url=>{calls.push(url);if(FAIL)throw new Error('network');if(CANCEL)pasteArea.isConnected=false;
 const stock=new URL('http://fixture'+url).searchParams.get('warehouse')==='仓库A' ? 10 : new URL('http://fixture'+url).searchParams.get('warehouse')==='仓库B' ? 90 : 100;
 if(SWITCH){warehouseField.value='仓库B';warehouseField.selectedOptions=[{textContent:'仓库B'}];}
 return [{code:'M350',price:12,stock}];}}};
function showToast(){} function alert(){}
function findEmptyRow(){return null;}
function ensureIssueEntryRow(deferred){entryRowEnsures.push(deferred);}
function addNewRow(){const fields={};const r={dataset:{},querySelector(s){return fields[s] ||= {value:'',focus(){}};}};rows.push(r);newRows++;return r;}
if(SEED_EMPTY){addNewRow();newRows=0;}
function fillMaterialFields(r,m){r.querySelector('.material-code').value=m.code;r.querySelector('.material-stock').value=m.stock;}
function findMaterialByCode(code){return materials.find(m=>m.code===code);}
function createRow(){return addNewRow();}
let calcCount=0;
function calcAmount(){if(++calcCount===2 && FAIL_AFTER_FIRST)throw new Error('fixture failure');} function calcTotal(){} function calcRow(){} function updateCheckDiff(){}
function formatQtyTrim(q){return String(Number(q.toFixed(2)));}
function formatQty(q){return String(Number(q.toFixed(2)));}
''' .replace('FAIL_AFTER_FIRST',json.dumps(fail_after_first)).replace('TEXT', json.dumps(text)).replace('FAIL', json.dumps(fail)).replace('CANCEL',json.dumps(cancel)).replace('DOC_TYPE',json.dumps(doc_type)).replace('WAREHOUSE',json.dumps(warehouse)).replace('SWITCH',json.dumps(switch)).replace('BATCH_ENABLED', json.dumps(batch_enabled)).replace('MATERIAL_CODE', json.dumps(material_code)).replace('QUANTITY_ONLY', json.dumps(quantity_only)).replace('SEED_EMPTY',json.dumps(seed_empty)) + '\nconst window={WMS};\n' + (ROOT/'app/static/js/material-cache.js').read_text(encoding='utf-8') + '\nWMS.materialCache.isRefreshing=()=>'+json.dumps(refreshing)+';\n' + function + r'''
const first=parsePastedData();
Promise.all([first,REPEAT ? parsePastedData() : Promise.resolve()]).then(()=>process.stdout.write(JSON.stringify({
 rows:rows.map(r=>({code:r.querySelector('.material-code').value,qty:r.querySelector('.material-qty').value||r.querySelector('.line-qty').value||r.querySelector('.adjust-qty').value||r.querySelector('.actual-stock').value,price:r.querySelector('.material-price').value,stock:r.querySelector('.material-stock').value,batch:r.querySelector('.material-batch-no').value,expiry:r.querySelector('.material-expiry').value})),
 calls,removed,rowScans,draftSaves,newRows,entryRowEnsures,text:pasteArea.value,disabled:button.disabled,cachedCodes:materials.map(m=>m.code)
}))).catch(err=>{process.stderr.write(String(err));process.exitCode=1;});
'''.replace('REPEAT',json.dumps(repeat))
    r = subprocess.run([node,'-e',script],text=True,encoding='utf-8',capture_output=True,check=True)
    return json.loads(r.stdout)


def test_quantity_only_sales_paste_accepts_quantity_header_and_leaves_price_blank():
    result = _run_paste('out', '物料编码\t数量\nM350\t2', quantity_only=True)
    assert result['removed']
    assert [(row['code'], row['qty'], row['price']) for row in result['rows']] == [('M350', '2', '')]
    assert 'quantity_only=1' in result['calls'][0]


@pytest.mark.parametrize('page', ['in', 'out', 'shared', 'adjustment'])
@pytest.mark.parametrize('warehouse,stock', [('仓库A', 10), ('仓库B', 90)])
def test_uncached_paste_uses_selected_warehouse(page, warehouse, stock):
    result = _run_paste(page, 'M350\t2', warehouse=warehouse)
    assert result['rows'][0]['stock'] == stock
    assert len(result['calls']) == 1


@pytest.mark.parametrize('page', ['in', 'out', 'shared', 'adjustment'])
@pytest.mark.parametrize('context', ['missing', 'switch', 'refreshing', 'cancel'])
def test_paste_preserves_input_and_cache_when_warehouse_context_is_unusable(page, context):
    options = {'missing': {'warehouse': ''}, 'switch': {'switch': True},
               'refreshing': {'refreshing': True}, 'cancel': {'cancel': True}}[context]
    result = _run_paste(page, 'M350\t2', **options)
    assert result['rows'] == []
    assert result['text'] == 'M350\t2'
    assert result['cachedCodes'] == ['M1']
    assert result['disabled'] is False
    if context in ('missing', 'refreshing'):
        assert result['calls'] == []


def test_bom_paste_keeps_existing_no_warehouse_contract():
    result = _run_paste('shared', 'M350\t2', doc_type='bom', warehouse='')
    assert len(result['rows']) == 1


@pytest.fixture
def material_lookup_case(monkeypatch):
    import app as w
    monkeypatch.setitem(w.app.config,'TESTING',True)
    monkeypatch.setitem(w.app.config,'WTF_CSRF_ENABLED',False)
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        w.db.drop_all(); w.db.create_all()
        w.set_system_setting('price_dimension_enabled', '1')
        user=w.User(username='paste-fixture',password_hash='fixture-only',role='warehouse',status='active')
        w.db.session.add(user)
        w.db.session.add_all([w.Material(code='M1',name='物料1',price=12),w.Material(code='M10',name='物料10'),
                              w.Material(code='M%_',name='特殊编码'),w.Material(code='OFF',name='停用',status='inactive')])
        w.db.session.commit(); uid=user.id
        client=w.app.test_client()
        with client.session_transaction() as session: session.update(_user_id=str(uid),_fresh=True)
        yield client
        w.db.session.remove();w.db.drop_all()


def test_material_by_codes_exact_lookup_and_active_filter(material_lookup_case):
    r=material_lookup_case.get('/material/api/by_codes',query_string=[('code','M1'),('code','M%_'),('code','OFF'),('code','missing')])
    assert r.status_code == 200
    assert {m['code'] for m in r.get_json()['data']} == {'M1','M%_'}
    assert {key:r.get_json()[key] for key in ['total','page','page_size','total_pages']} == dict(total=2,page=1,page_size=4,total_pages=1)
    assert {m['code']:m['price'] for m in r.get_json()['data']}['M1'] == 12


def test_material_by_codes_rejects_empty_and_oversized_requests(material_lookup_case):
    assert material_lookup_case.get('/material/api/by_codes').status_code == 400
    assert material_lookup_case.get('/material/api/by_codes',query_string=[('code',f'M{i}') for i in range(201)]).status_code == 400
    assert material_lookup_case.get('/material/api/by_codes',query_string={'code':'X'*101}).status_code == 400


def test_material_by_codes_requires_login(material_lookup_case):
    with material_lookup_case.session_transaction() as session: session.clear()
    assert material_lookup_case.get('/material/api/by_codes?code=M1').status_code in (302,401)


def test_requires_whole_quantity(material_lookup_case):
    """批量查码提供与过账一致的整台判定，无须向经办人返回分类资料。"""
    import app as w

    device = w.Material(code='DEVICE', name='设备', unit=w.Unit(code='SYNT', name='台'))
    cabinet = w.Material(code='CAB', name='柜', category=w.MaterialCategory(code='SYNC', name='配电柜'))
    box = w.Material(code='BOX', name='箱', category=w.MaterialCategory(code='SYNB', name='配电箱'))
    w.db.session.add_all([device, cabinet, box])
    w.db.session.commit()
    result = material_lookup_case.get('/material/api/by_codes', query_string=[
        ('code', x) for x in ('DEVICE', 'CAB', 'BOX', 'M1', 'OFF')
    ] + [('quantity_only', '1')])
    assert result.status_code == 200
    items = result.get_json()['data']
    assert {x['code']: x.get('whole_quantity') for x in items} == {
        'DEVICE': True, 'CAB': True, 'BOX': True, 'M1': False}
    assert all('price' not in x and 'category' not in x for x in items)
    from services.device_quantities import requires_whole_quantity
    assert requires_whole_quantity(cabinet)
    assert requires_whole_quantity(None, unit_hint='台')
    assert not requires_whole_quantity(None, unit_hint='件')
