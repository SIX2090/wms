"""执行实际扫码页面的查料与核料分支。"""
from tests.test_draft_restore_references import _run


def test_requisition_does_not_count_fuzzy_material():
    _run(r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const src=fs.readFileSync('app/static/js/mobile-requisition.js','utf8');
const start=src.indexOf("if (res.kind === 'material') {");
const end=src.indexOf('}).catch(function(err)',start);
assert(start>0 && end>start);
const row={material_id:1,scanned_qty:0,edited_qty:3};
const ctx={activeReq:{items:[row]},setFeedback(msg,type){ctx.type=type;},fmtQty:String,updateScanLine(){}};
vm.runInNewContext('function accept(res){'+src.slice(start,end)+'}',ctx);
const m={id:1,code:'M1'};
for (const matches of [[m,{id:2,code:'M2'}],[m],[]]) {
    ctx.accept({kind:'material',data:{matches}});
    assert.equal(row.scanned_qty,0);
    assert.equal(ctx.type,'err');
}
ctx.accept({kind:'material',data:{exact:m,matches:[m]}});
assert.equal(row.scanned_qty,1);
""", 'scan')


def test_mobile_scan_invalidates_selection_before_new_lookup():
    _run(r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const src=fs.readFileSync('app/templates/mobile_scan.html','utf8');
const start=src.indexOf('function lookupMaterial()'), end=src.indexOf('function revealScanActions()',start);
assert(start>0 && end>start);
const queue=[];
const ctx={mode:'out',selectedMaterial:{code:'A'},scanCode:{value:'B'},materialCard:{hidden:false},
    matchList:{},printLabelBtn:{},quantityInput:{value:'4',focus(){},select(){}},batchMode:true,
    warehouseInput:{value:'甲'},lookupVersion:1,pendingScanRequestId:'old',scanReasonInput:null,
    setStatus(){},revealScanActions(){},renderMaterial(m){ctx.selectedMaterial=m;},
    WMS:{api:{getRaw:()=>new Promise(resolve=>queue.push(resolve))}}};
vm.runInNewContext(src.slice(start,end),ctx);
(async()=>{
 const b=ctx.lookupMaterial();
 assert.equal(ctx.selectedMaterial,null);
 assert.equal(ctx.materialCard.hidden,true);
 assert.equal(ctx.quantityInput.value,'1');
 assert.equal(ctx.pendingScanRequestId,null);
 ctx.scanCode.value='C';
 const c=ctx.lookupMaterial();
 queue[1]({status:'success',data:{code:'C'}});
 await c;
 queue[0]({status:'success',data:{code:'B'}});
 await b;
 assert.equal(ctx.selectedMaterial.code,'C');
})().catch(e=>{console.error(e);process.exitCode=1;});
""", 'swap')
