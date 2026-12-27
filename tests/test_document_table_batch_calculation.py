"""批量新增、撤销和恢复由统一表格各做一次整表编号和合计。"""
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const page=fs.readFileSync('app/templates/document_table_form.html','utf8');
const docType=process.argv[1];
const src=(from,to)=>{
    const start=page.indexOf('function '+from+'(');
    const end=page.indexOf('function '+to+'(',start+1);
    assert(start>0 && end>start,from);
    return page.slice(start,end);
};
const table={dataset:{detailSortSuspend:'1'}};
const body={rows:[],insertRow(){
    const fields={num:{},qty:{value:'3'},price:{value:'2'},amount:{},button:{textContent:'删除'}};
    const r={fields,dataset:{},closest:k=>k==='table'?table:null,querySelector(k){
        if(k==='.line-number' && docType==='bom')return fields.num;
        if(k==='.row-num' && docType!=='bom')return fields.num;
        if(k==='.line-qty')return fields.qty;
        if(k==='.line-price')return fields.price;
        if(k==='.line-amount')return fields.amount;
        return null;
    }};
    this.rows.push(r);
    return r;
}};
let scans=0, totals=0, bound=0;
const context={docType,document:{getElementById:id=>id==='docTable'?table:body,
    querySelectorAll(k){assert.equal(k,'#docTableBody tr');scans++;return body.rows;}},
    rowCells:()=>'<td></td>',bindRowEvents:()=>bound++,
    window:{WMSMoney:{product:(a,b)=>a*b}},formatQty:String,calcTotal:()=>totals++};
vm.runInNewContext(src('createRow','normalizeBomScrapRate')+'\n'+
    src('renumberRows','calcRow')+'\n'+src('calcRow','updateCheckTotals'),context);
for(let i=1;i<=120;i++){
    const row=context.createRow(null);
    context.calcRow(row);
    if (docType!=='check') assert.equal(row.fields.amount.value,'6');
}
assert.equal(bound,120);
assert.equal(scans,0,'batch append must not renumber the whole table per line');
assert.equal(totals,0,'batch calculation must defer only the full table total');
delete table.dataset.detailSortSuspend;
context.renumberRows();
context.calcRow(body.rows[0]);
assert.equal(scans,1);
assert.equal(totals,1);
assert.deepEqual(body.rows.map(r=>Number(r.fields.num.textContent)),Array.from({length:120},(_,i)=>i+1));
const draft=page.slice(page.indexOf('window.docTableDraftGuard = '));
assert.match(draft.split('restoreRowMeta:')[0],/batchRestore:\s*true/);
assert.match(draft,/renumberRows:\s*renumberRows/);
assert.match(draft,/recalcTotal:\s*\(\)\s*=>\s*calcTotal\(\)/);
"""


@pytest.mark.parametrize("doc", ["requisition", "transfer", "check", "bom"])
def test_bulk_table_keeps_line_amounts_and_defers_total_and_numbering(doc):
    result = subprocess.run(["node", "-e", SCRIPT, doc], cwd=ROOT, text=True,
                            encoding="utf-8", capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
