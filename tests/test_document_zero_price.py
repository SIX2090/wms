"""Actual shared-form functions must distinguish zero price from a blank value."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('doc_type', ['bom', 'transfer', 'requisition'])
def test_shared_form_collects_zero_price_without_material_price_fallback(doc_type):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    script = r'''
const fs=require('node:fs'),assert=require('node:assert/strict');
const source=fs.readFileSync(JSON.parse(process.argv[1]),'utf8'),docType=process.argv[2];
function extract(name){const start=source.indexOf('function '+name+'(');let depth=0;
for(let i=source.indexOf('{',start);i<source.length;i++){if(source[i]==='{')depth++;if(source[i]==='}'&&--depth===0)return source.slice(start,i+1);}}
const material={id:1,code:'M1',price:5,name:'测试',spec:'规格'};
const fields={'.material-code':{value:'M1',style:{}},'.unit-id':{value:'1'},
'.line-qty':{value:'3',style:{}},'.line-price':{value:'0'},
'.material-name':{value:''},'.material-spec':{value:''},'.material-unit':{value:''},'.line-usage':{value:''},'.line-remark':{value:''}};
const row={dataset:{},querySelector:s=>fields[s]||null};
const readonly=false;
const blankRow={dataset:{},querySelector:()=>({value:''})};
const document={querySelectorAll:()=>[row],getElementById:()=>({lastElementChild:blankRow})};
function findMaterialByCode(){return material;}
function getMaterialUnitId(){return 1;} function getMaterialUnit(){return '个';}
function formatQty(v){return Number(v||0).toFixed(2);} function calcRow(){}
const window={};eval(fs.readFileSync(require('node:path').join(require('node:path').dirname(JSON.parse(process.argv[1])),'../static/js/decimal-input.js'),'utf8'));const WMS=window.WMS;
eval(extract('ensureIssueEntryRow')+'\n'+extract('bomRecordedFieldUnchanged')+'\n'+extract('collectItems')+'\n'+extract('fillMaterialFields'));
assert.equal(collectItems().items[0].price,0);
fillMaterialFields(row,material);assert.equal(fields['.line-price'].value,'0');
fields['.line-price'].value='';fillMaterialFields(row,material);
assert.equal(collectItems().items[0].price,5);
if (docType !== 'requisition') {
    delete fields['.line-price'];
    if (docType==='transfer') row.dataset.transferLineId='8';
    const item=collectItems().items[0];
    assert.equal(Object.hasOwn(item,'price'),false);
    if (docType==='bom') assert.equal(item.line_id,null);
    if (docType==='transfer') {
        assert.equal(String(item.transfer_line_id),'8');
        delete row.dataset.transferLineId;
        assert.equal(collectItems().items[0].transfer_line_id,null);
    }
}
fields['.line-qty'].value='Infinity';assert.equal(collectItems().items.length,0);
'''
    result = subprocess.run([node, '-e', script,
                             json.dumps(str(ROOT / 'app/templates/document_table_form.html')), doc_type],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr


def test_bom_unit_picker_is_visible_only_for_editable_bom():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    script = r'''
const fs=require('node:fs'),assert=require('node:assert/strict');
const source=fs.readFileSync(JSON.parse(process.argv[1]),'utf8');
const start=source.indexOf('function rowCells('),end=source.indexOf('function createRow(',start);
let docType='bom',readonly=false;
function unitOptions(){return '<option value="2">箱</option>';}
eval(source.slice(start,end));
assert.match(rowCells({unit_id:2}),/class="unit-id " /);
assert.doesNotMatch(rowCells({unit_id:2},false),/line-price|line-amount/);
assert.match(rowCells({unit_id:2},true),/line-price/);
assert.match(rowCells({unit_id:2}),/material-unit" style="display:none;"/);
readonly=true;assert.match(rowCells({unit_id:2}),/class="unit-id d-none" disabled/);
readonly=false;docType='transfer';
assert.doesNotMatch(rowCells({unit_id:2},false),/line-price|line-amount/);
assert.match(rowCells({unit_id:2},true),/line-price/);
assert.match(rowCells({unit_id:2}),/class="unit-id d-none"/);
'''
    result = subprocess.run([node,'-e',script,json.dumps(str(ROOT/'app/templates/document_table_form.html'))],
                            capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode == 0, result.stderr


def test_inventory_check_reopens_zero_book_stock_without_filling_an_uncounted_line():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    script = r'''
const fs = require('node:fs'), assert = require('node:assert/strict');
const source = fs.readFileSync(JSON.parse(process.argv[1]), 'utf8');
const docType = 'check', hasCountedByCol = false;
const tbody = { rows: [], insertRow() {
    const fields = new Map();
    const row = { dataset: {}, querySelector(name) {
        if (!fields.has(name)) fields.set(name, { value: '' });
        return fields.get(name);
    }};
    this.rows.push(row);
    return row;
}};
const document = { getElementById: () => tbody };
function rowCells() { return ''; }
function findMaterialByCode() { return null; }
function bindRowEvents() {}
function renumberRows() {}
eval(source.slice(source.indexOf('function formatQty('), source.indexOf('function getMaterialUnit(')) +
     source.slice(source.indexOf('function createRow('), source.indexOf('function bindRowEvents(')));
const value = name => tbody.rows.at(-1).querySelector(name).value;
createRow({ material_id: 1, stock: 0, system_stock: '0', actual_stock: 0 });
assert.equal(value('.material-stock'), '0');
assert.equal(value('.system-stock'), '0');
assert.equal(value('.actual-stock'), '');
createRow({ material_id: 1, stock: 2, system_stock: 2, actual_stock: 0, counted_at: '10:00' });
assert.equal(value('.system-stock'), '2');
assert.equal(value('.actual-stock'), '0');
assert.deepEqual(tbody.rows.map(row => Number(row.querySelector('.row-num').textContent)), [1, 2]);
assert.equal(tbody.rows[0].querySelector('.actual-stock').value, '');
'''
    result = subprocess.run([node, '-e', script,
                             json.dumps(str(ROOT / 'app/templates/document_table_form.html'))],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr
