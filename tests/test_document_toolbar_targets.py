"""Document-specific commands keep their targets, lifecycle and confirmation in a shared bar."""
from pathlib import Path
import re
import shutil
import subprocess

from bs4 import BeautifulSoup
from jinja2 import Environment
import pytest


APP = Path(__file__).resolve().parents[1] / 'app'
TEMPLATES = APP / 'templates'
SCRIPTS = APP / 'static' / 'js'


def _script_test(script):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required for the document action runtime')
    completed = subprocess.run(
        [node, '-'], input="const assert = require('node:assert/strict');\n" + script,
        capture_output=True, encoding='utf-8', timeout=15)
    assert completed.returncode == 0, completed.stderr


def _sources(**context):
    source = (TEMPLATES / 'after_sale_out_add.html').read_text(encoding='utf-8')
    begin = source.index('{% for kind, field, label, source')
    end = source.index('{% endfor %}', begin) + len('{% endfor %}')
    template = Environment(autoescape=True).from_string(source[begin:end])
    html = template.render(
        order=dict(source_sales_order_id=1, source_out_order_id=2),
        source_sales_order=dict(order_no='S-001'), source_out_order=dict(order_no='O-002'),
        **context)
    return BeautifulSoup(html, 'html.parser')


def test_after_sale_sources_identify_both_objects_and_do_not_offer_writes_on_details():
    html = _sources(reading=False, can_edit_after_sale_out=True)
    assert not html.select('[onclick]')
    assert {btn.get_text(strip=True): (btn.get('data-aso-kind'), btn.get('data-aso-field'),
                                     btn.get('data-aso-clear')) for btn in html.select('button')} == {
        '选原销售订单': ('sales', 'source_sales_order_id', None),
        '清除原销售订单': (None, None, 'source_sales_order_id'),
        '选原销售出库单': ('out', 'source_out_order_id', None),
        '清除原销售出库单': (None, None, 'source_out_order_id'),
    }
    for reading, permitted in [(True, True), (False, False), (True, False)]:
        preview = _sources(reading=reading, can_edit_after_sale_out=permitted)
        assert not preview.select('button')
        assert [el['value'] for el in preview.select('input[readonly]')] == ['S-001', 'O-002']


def test_other_stock_toolbar_nodes_have_one_create_and_two_busy_targets_even_after_moving():
    source = (TEMPLATES / '_other_order_toolbar.html').read_text(encoding='utf-8')
    html = BeautifulSoup(source, 'html.parser')
    assert [b['data-action'] for b in html.select('[data-doc-native-create]')] == ['new']
    for path in [SCRIPTS / 'pages/in-order-add.js', SCRIPTS / 'pages/out-order-add.js']:
        js = path.read_text(encoding='utf-8')
        selector = re.search(r"""querySelectorAll\('([^']*\.other-order-toolbar \[data-action="save"[^']*)'\)""", js)
        assert selector
        for parent in [html, BeautifulSoup('<div id="wmsDocumentActions"></div>', 'html.parser')]:
            if parent is not html:
                for btn in list(html.select('button[data-action]')):
                    parent.div.append(btn)
            assert [b['data-action'] for b in parent.select(selector[1])] == ['save', 'save-and-new']
        html = BeautifulSoup(source, 'html.parser')


def test_opening_new_requires_consent_before_discarding_changes_or_a_recoverable_draft():
    source = (SCRIPTS / 'pages/opening-stock.js').read_text(encoding='utf-8')
    js = source[source.index('function resetDocument()'):source.index('function navigateOpeningDoc(')]
    _script_test(js + r"""
let rows=[{id:1}],selectedFlags=[true],calls=[],dirty=true,stored=null,answer=false,busy=false;
const window=globalThis;
const WMS={confirm:async (message,options)=>{calls.push('confirm');return answer;}};
const WmsDocumentBrowse={isBusy:()=>busy,hasUnsavedChanges:()=>dirty,discard:()=>{}};
const draftChanged=()=>dirty, readDraft=()=>stored;
function showToast(){}
function renderRows(){}
function clearDraft(){calls.push('clear');}
function hideDraftBanner(){}
function goToNewDoc(){calls.push('navigate');}
Object.assign(window,{WMS,WmsDocumentBrowse});
(async()=>{
    await resetDocument();
    assert.deepEqual(calls,['confirm']);
    assert.deepEqual(rows,[{id:1}]);assert.deepEqual(selectedFlags,[true]);
    calls=[];dirty=false;stored={rows:[{id:2}]};
    await resetDocument();
    assert.deepEqual(calls,['confirm']);
    calls=[];busy=true;answer=true;
    await resetDocument();
    assert.deepEqual(calls,[]);
    busy=false;
    await resetDocument();
    assert.deepEqual(calls,['confirm','clear','navigate']);
})().catch(error=>{console.error(error);process.exitCode=1;});
""")
    html = BeautifulSoup((TEMPLATES / 'opening_stock.html').read_text(encoding='utf-8'), 'html.parser')
    assert [b['onclick'] for b in html.select('[data-doc-native-create]')] == ['resetDocument()']


def test_subcontract_stock_labels_match_effect_and_completed_receipt_is_not_posted_again():
    source = (SCRIPTS / 'document-save-feedback.js').read_text(encoding='utf-8')
    for kind, label in [('issue', '完成发料'), ('receive', '完成收货')]:
        template = (TEMPLATES / f'subcontract_{kind}.html').read_text(encoding='utf-8')
        control = BeautifulSoup(template, 'html.parser').select_one('#submitAdd')
        assert control.get_text(strip=True) == label
        assert not control.has_attr('data-wms-save')
        assert 'completeSavedStockDocument(root, data,' in template
    _script_test(source + r"""
let calls=[];
const WMS={api:{postRaw:async (url,body,options)=>{calls.push([url,options.headers]);return {status:'success'};}}};
(async()=>{
    for(const kind of ['issue','receive']){
        const root='/subcontract/'+kind;
        calls=[];
        assert.equal(await completeSavedStockDocument(root,{id:91,completed:true}),true);
        assert.deepEqual(calls,[]);
        assert.equal(await completeSavedStockDocument(root,{id:91,revision:'rev'}),true);
        assert.deepEqual(calls,[[root+'/91/complete',{'X-WMS-Document-Revision':'rev'}]]);
    }
})().catch(error=>{console.error(error);process.exitCode=1;});
""")


def test_workspace_submitters_mark_original_forms_without_marking_search_or_list_buttons():
    pages = [
        ('sales_quote.html', 'sales-quote-form', '保存报价草稿'),
        ('sales_shipment_form.html', 'shipmentForm', '保存发货信息'),
        ('work_order_add.html', 'workOrderForm', '保存草稿'),
        ('sales_return_entry.html', 'addForm', '确认退货入库'),
    ]
    for filename, form_id, label in pages:
        raw = (TEMPLATES / filename).read_text(encoding='utf-8')
        form = raw if filename != 'sales_return_entry.html' else (TEMPLATES / 'in_order_add.html').read_text(encoding='utf-8')
        assert f'id="{form_id}"' in form
        html = BeautifulSoup(raw, 'html.parser')
        primary, = html.select('[data-doc-submit]')
        assert primary['type'] == 'submit' and label in primary.get_text(strip=True)
        secondary = html.select('[data-doc-continue]')
        if form_id == 'addForm':
            assert [(b['type'], b['value']) for b in secondary] == [('submit', 'new')]
            assert '{% if not order %}' in next(line for line in raw.splitlines() if 'data-doc-continue' in line)
        else:
            assert not secondary


def test_shipping_toolbar_locks_external_form_submitter_and_restores_it_on_rejection():
    src = (SCRIPTS / 'pages/sales-shipment.js').read_text(encoding='utf-8')
    identity = src[src.index('const bill ='):src.index('let importedBill =')]
    callback = src[src.index('form.onsubmit ='):src.rindex('})();')]
    _script_test(r"""
const button={type:'submit',disabled:false},error={},requests=[];
const form={dataset:{save:'/shipment'},querySelector:()=>null,elements:[button]};
for(const key of ['signed','shipped_on','carrier','origin','waybill','payment','remark']){
    form.elements[key]={value:'',defaultValue:''};
}
const names={kye:'跨越速运'};
const byId=()=>error, rows={rows:[{dataset:{}}]},field=()=>({value:''});
const sourceRestorePending=false,cancelLookup=()=>{};
const WMS={api:{post:(_,data)=>new Promise((resolve,reject)=>requests.push({data,resolve,reject}))}};
let pending=null;
""" + identity + callback + r"""
(async()=>{
    const event={preventDefault(){},submitter:button};
    const first=form.onsubmit(event);
    assert.equal(button.disabled,true);
    await form.onsubmit(event);
    assert.equal(requests.length,1);
    requests[0].reject(Error('reject'));
    await first;
    assert.equal(error.textContent,'reject');
    assert.equal(button.disabled,false);
})().catch(error=>{console.error(error);process.exitCode=1;});
""")


def test_work_order_edit_external_submitter_blocks_replays():
    src = (TEMPLATES / 'work_order_detail.html').read_text(encoding='utf-8')
    callback = src[src.index('const editForm ='):src.index('(function() {', src.index('const editForm ='))]
    _script_test(r"""
let send;
const button={type:'submit',disabled:false},calls=[];
const document={querySelector:()=>({dataset:{},elements:[button],addEventListener:(_,handler)=>send=handler})};
const WO_DETAIL_CONFIG={updateUrl:'/draft'};
const WMS={api:{postRaw:()=>new Promise(resolve=>calls.push(resolve))}};
class FormData extends Map {constructor(){super();}}
function showToast(){}
""" + callback + r"""
const event={preventDefault(){},submitter:button};
send(event);send(event);
assert.equal(calls.length,1);
assert.equal(button.disabled,true);
calls[0]({status:'error'});
setImmediate(()=>assert.equal(button.disabled,false));
""")


def test_stock_action_locks_mounted_commands_and_restores_prior_disabled_state():
    src = (TEMPLATES / 'document_table_form.html').read_text(encoding='utf-8')
    actions = src[src.index('function beginDocumentAction()'):src.index('function submitForm(')]
    _script_test(actions + r"""
function submitForm(){}
const save={disabled:false},locked={disabled:true},force={disabled:false};
const document={querySelectorAll:s=>s.includes('#wmsDocumentActions')?[save,locked]:[force]};
assert.equal(beginDocumentAction(),true);
assert.equal(beginDocumentAction(),false);
assert.equal(save.disabled,true);
assert.equal(force.disabled,true);
endDocumentAction();
assert.equal(force.disabled,false);
assert.equal(save.disabled,false);
assert.equal(locked.disabled,true);
""")


@pytest.mark.parametrize('movement', ['issue', 'receive'])
def test_readonly_movement_list_does_not_request_the_edit_material_cache(movement):
    source = (TEMPLATES / f'subcontract_{movement}.html').read_text(encoding='utf-8')
    start = source.index('function loadMaterials()')
    loader = source[start:source.index('function addItemRow()', start)]
    config = '_sc' + movement.title() + 'Readonly'
    for readonly in (True, False):
        _script_test(
            "let calls=0,materialsCache=[];const WMS={api:{postRaw:()=>{calls++;"
            "return Promise.resolve({status:'success',data:[]});}}};"
            f"const {config}={str(readonly).lower()};\n" + loader +
            f"\nassert.equal(calls,{0 if readonly else 1});"
        )
