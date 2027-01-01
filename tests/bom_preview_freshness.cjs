'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = file => fs.readFileSync(path.join(__dirname, '..', 'app', file), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
const requests = [], warnings = [], elements = new Map();
function field(id) {
    if (elements.has(id)) return elements.get(id);
    const events = {}, classes = new Set();
    const node = {
        id, value: '', textContent: '', children: [], dataset: {}, disabled: false, isConnected: true,
        classList: {add: (...names) => names.forEach(n => classes.add(n)),
            remove: (...names) => names.forEach(n => classes.delete(n)), contains: n => classes.has(n)},
        addEventListener(name, callback) { (events[name] ||= []).push(callback); },
        fire(name) { for (const fn of events[name] || []) fn.call(node, {target:node, preventDefault(){}}); },
        change(value, event='change') { node.value = value; node.fire(event); },
        appendChild(child) { node.children.push(child); },
        insertBefore(child, before) {
            if (before === null) return node.appendChild(child);
            assert(node.children.includes(before));
            node.children.splice(node.children.indexOf(before), 0, child);
        },
        replaceChildren() { node.children = []; node.textContent = ''; },
        reset() { field('bomRequisitionSets').value = '1'; },
        val(...args) { if (args.length) node.value = args[0]; return node.value; },
        on(name, fn) { node.addEventListener(name, fn); return node; },
        find(name) { return field(name); }, data(key) { return node.dataset[key]; },
        empty() { node.replaceChildren(); },
    };
    elements.set(id, node);
    return node;
}
const get = url => new Promise((resolve,reject) => requests.push({url,resolve,reject}));
const document = {getElementById:field, createElement:()=>field(Symbol()),
    querySelectorAll:sel=>sel === '.bom-kitting-btn' ? [field('one'),field('two')] : [],
    addEventListener:(name,fn)=>field('document').addEventListener(name,fn)};
const ctx = vm.createContext({
    document, URLSearchParams, window:{}, WMS:{api:{get,getRaw:get}},
    showToast: msg=>warnings.push(msg),
    $: sel => typeof sel==='string' ? field(sel.slice(1)) : sel,
    addItemRow() { const row=field(Symbol()); field('itemTableBody').appendChild(row); return row; },
});
function result(wh) {
    return {warehouse_name:wh, sets:3, is_kitted:true, max_producible_sets:4,
        items:[{material_code:wh, material_name:'子件', kitted:true}]};
}
function startPicker() {
    vm.runInContext(read('static/js/requisition-bom.js'),ctx);
    field('document').fire('DOMContentLoaded');
    field('bomRequisitionWarehouse').value='1';
    field('bomRequisitionSets').value='3';
    field('bomRequisitionId').value='5';
    field('bomRequisitionSearch').value='BOM-A';
}
function startBom() {
    const html=read('templates/bom.html');
    const start=html.indexOf('(function initBomKittingAndWhereUsed()');
    assert(start>0);
    vm.runInContext(html.slice(start,html.indexOf('</script>',start)),ctx);
    field('one').dataset={id:'5',active:'1'};
    field('two').dataset={id:'6',active:'1'};
    field('bomKittingWarehouse').value='1';
}
const box=field('bomRequisitionKittingResult'), calc=field('bomRequisitionKittingBtn');
const visibleText=node=>[node.textContent,...node.children.map(visibleText)].join('');
const summary=field('bomKittingSummary'), body=field('bomKittingBody');
const cases = {
    async pickerSheet() {
        const sheet=field('sheet');
        ctx.WmsSheet={events(target){assert.equal(target,document);return sheet;}};
        vm.runInContext(read('static/js/requisition-bom.js'),ctx);
        // Swapping the list into an existing tab does not reload the document.
        sheet.fire('DOMContentLoaded');
        field('bomRequisitionWarehouse').value='1';
        field('bomRequisitionSets').value='3';
        field('bomRequisitionId').value='5';
        calc.fire('click');
        assert.equal(requests.length,1,'the toolbar opened but the calculator was never bound');
        requests[0].resolve(result('甲'));await tick();
        assert.match(visibleText(box),/全部子件齐套/);
        const form=field('bomRequisitionForm');
        form.reportValidity=()=>true;
        ctx.WMS.api.post=get;
        ctx.window.location={search:'?embedded=1'};
        form.fire('submit');form.fire('submit');
        assert.equal(requests.length,2);
        assert.equal(requests[1].url,'/bom/5/create_requisition');
        requests[1].resolve({id:42});await tick();
        assert.equal(ctx.window.location.href,'/requisition/42?embedded=1');
    },
    async stock() {
        const html=read('templates/stock_query.html');
        const wh=field('stockQueryWarehouse'),rows=field('stockQueryResults');
        const output=field('stockQueryActions'),hint=field('stockWarehouseHint');
        wh.value='1';wh.dataset.applied='1';rows.hidden=output.hidden=false;hint.hidden=true;
        ctx.window=field('window');
        const script=html.match(/<script>\s*(\(function bindStockWarehouse\(\)[\s\S]*?)<\/script>/);
        if (script) vm.runInContext(script[1],ctx);
        wh.change('2');
        assert.equal(rows.hidden,true,'warehouse B still displays A stock');
        assert.equal(output.hidden,true,'previous warehouse print/export still available');
        assert.equal(hint.hidden,false);
        wh.change('1');
        assert.equal(rows.hidden,false);assert.equal(output.hidden,false);assert.equal(hint.hidden,true);
        wh.value='0';ctx.window.fire('pageshow');
        assert.equal(rows.hidden,true,'restored all-warehouse filter still displays single warehouse');
    },
    async picker() {
        startPicker();
        for (const [id, event, value] of [
            ['bomRequisitionWarehouse','change','2'], ['bomRequisitionSets','input','4'],
            ['bomRequisitionSearch','change','BOM-B'], ['bomRequisitionSearch','input','BOM-'],
        ]) {
            calc.fire('click');
            requests.at(-1).resolve(result('甲')); await tick();
            assert.match(visibleText(box),/全部子件齐套/);
            field(id).change(value,event);
            assert(box.classList.contains('d-none') && !visibleText(box), id+' retained a stale result');
        }
        assert.equal(field('bomRequisitionId').value,'');
        field('bomRequisitionId').value='5';
        field('bomRequisitionSets').change('','input');
        calc.fire('click');
        assert.equal(requests.length,4,'empty sets must not silently calculate one set');
    },
    async pickerRace() {
        startPicker();
        calc.fire('click');
        const wh=field('bomRequisitionWarehouse');
        wh.change('2'); wh.change('1');
        assert.equal(calc.disabled,false,'a new selection must be usable immediately');
        calc.fire('click');
        requests[0].reject(Error('old')); await tick();
        assert.deepEqual(warnings,[]); assert.equal(calc.disabled,true);
        requests[1].resolve(result('甲')); await tick();
        assert.equal(calc.disabled,false); assert.match(visibleText(box),/全部子件齐套/);
        calc.fire('click');requests[2].reject(Error('new'));await tick();
        assert.deepEqual(warnings,['new']);assert.equal(visibleText(box),'');
        calc.fire('click');wh.change('2');calc.fire('click');
        requests[4].resolve({...result('乙'),is_kitted:false,shortage_count:1});await tick();
        requests[3].resolve(result('甲'));await tick();
        assert.match(visibleText(box),/缺料 1 项/);
        assert.doesNotMatch(visibleText(box),/全部子件齐套/);
    },
    async pickerModal() {
        startPicker(); calc.fire('click');
        field('bomRequisitionModal').fire('hide.bs.modal');
        field('bomRequisitionModal').fire('show.bs.modal');
        requests[0].resolve(result('甲')); await tick();
        assert.equal(visibleText(box),'','closed modal repopulated');
    },
    async kitting() {
        startBom(); field('one').fire('click');
        requests[0].resolve(result('甲')); await tick();
        assert.match(visibleText(summary),/甲/); assert.match(visibleText(body),/甲/);
        field('bomKittingSets').change('3','input');
        assert.equal(visibleText(summary),''); assert.doesNotMatch(visibleText(body),/甲/);
        field('bomKittingCalcBtn').fire('click');
        requests[1].resolve(result('甲'));await tick();
        field('bomKittingWarehouse').change('');
        assert.equal(visibleText(summary),'');assert.doesNotMatch(visibleText(body),/甲/);
        assert.equal(requests.length,2);
        field('bomKittingSets').change('','input');
        field('bomKittingWarehouse').change('1');
        assert.equal(requests.length,2,'blank sets triggered an unintended calculation');
        assert.match(warnings.at(-1),/生产套数/);
    },
    async kittingRace() {
        startBom();field('one').fire('click');field('bomKittingWarehouse').change('2');
        assert.match(requests[1].url,/warehouse_id=2/);
        requests[1].resolve(result('乙'));await tick();requests[0].resolve(result('甲'));await tick();
        assert.match(visibleText(summary),/乙/);assert.doesNotMatch(visibleText(body),/甲/);
        field('bomKittingCalcBtn').fire('click');field('two').fire('click');
        requests[3].resolve(result('新版本'));await tick();requests[2].reject(Error('旧错误'));await tick();
        assert.match(visibleText(body),/新版本/);assert.doesNotMatch(visibleText(body),/旧错误/);
        field('bomKittingCalcBtn').fire('click');field('bomKittingModal').fire('hide.bs.modal');
        requests[4].resolve(result('已关闭'));await tick();
        assert.equal(visibleText(body),'');assert.equal(visibleText(summary),'');
    },
    async whereUsed() {
        startBom();
        const form=field('bomWhereUsedForm'), kw=field('bomWhereUsedKeyword'), rows=field('bomWhereUsedBody');
        kw.change('甲','input');form.fire('submit');kw.change('乙','input');form.fire('submit');
        requests[1].resolve({items:[{bom_no:'最新'}]});await tick();
        requests[0].resolve({items:[{bom_no:'旧引用'}]});await tick();
        assert.match(visibleText(rows),/最新/);assert.doesNotMatch(visibleText(rows),/旧引用/);
        kw.change('丙','input');assert.equal(visibleText(rows),'');
        form.fire('submit');field('bomWhereUsedModal').fire('hide.bs.modal');
        requests[2].reject(Error('旧错误'));await tick();assert.equal(visibleText(rows),'');
    },
    async issue() {
        const html=read('templates/subcontract_issue.html');
        const start=html.indexOf('// 选择委外加工单时联动');
        assert(start>0);
        vm.runInContext(html.slice(start,html.indexOf('// 全选',start)),ctx);
        const order=field('subcontract_order_id'),wh=field('issueWarehouse'),btn=field('btnFillBomIssue');
        const rows=field('itemTableBody'), manual=field('manual');rows.appendChild(manual);
        order.value='7';wh.value='1';
        const plan={status:'success',items:[{material_id:1,material_code:'M',suggest_qty:3}]};
        ctx.fillSubcontractIssueFromBom();order.change('8');order.change('7');
        requests[0].resolve(plan);await tick();
        assert.equal(rows.children[0],manual,'late order response replaced manual lines');
        ctx.fillSubcontractIssueFromBom();wh.change('2');ctx.fillSubcontractIssueFromBom();
        requests[1].reject(Error('old'));await tick();
        assert.equal(btn.disabled,true);assert.deepEqual(warnings,[]);
        requests[2].resolve(plan);await tick();
        assert.equal(btn.disabled,false);assert.notEqual(rows.children[0],manual);
        assert.equal(field('[name="quantity"]').value,3);
        const latest=rows.children[0];
        ctx.fillSubcontractIssueFromBom();field('addModal').fire('hide.bs.modal');
        requests[3].resolve(plan);await tick();
        assert.equal(rows.children[0],latest);assert.equal(btn.disabled,false);
    },
};
cases[process.argv[2]]().catch(error=>{console.error(error);process.exitCode=1;});
