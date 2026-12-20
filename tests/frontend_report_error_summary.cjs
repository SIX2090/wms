const fs = require('fs'), vm = require('vm'), assert = require('assert');
const template=fs.readFileSync(require('path').join(__dirname,'..','app','templates','report_view.html'),'utf8');
function extract(name){
 const start=template.indexOf('function '+name+'(');
 // Stop at the top-level closing brace, before any page-level event bindings.
 const end=template.indexOf('\n}',start+1);
 assert(start>=0 && end>start,'Missing report function '+name);
 return template.slice(start,end+2);
}
let src=extract('loadData'); // async keyword is immediately before function
src=extract('refreshReportMobileCards')+'\nasync '+src;
const quantityCard={hidden:true};
const breakdownClasses=new Set(['d-none']);
const nodes={
 summaryCount:{textContent:''}, summaryQuantity:{textContent:'',closest(selector) {
  assert.equal(selector,'[data-report-quantity-card]'); return quantityCard;
 }}, summaryAmount:{textContent:''},dateRangeError:{hidden:true},reportQueryError:{textContent:'',hidden:true},
 summaryBreakdown:{textContent:'',classList:{toggle(key,on){if(on)breakdownClasses.add(key);else breakdownClasses.delete(key);}}}
};
const fields={start_date:{value:''},end_date:{value:''},warehouse_id:{value:'1'}};
const ctx={console,URLSearchParams,reportType:'inventory',reportRequestId:0,summaryTypes:{},document:{getElementById:id=>nodes[id]},filterForm:{querySelector:selector=>fields[selector.slice(1)]},tableBody:{innerHTML:''},tableHeaderRow:{innerHTML:''},paginationNav:{innerHTML:''},pageTotal:{textContent:''},updateReportFilterSummary(){},syncReportFilterUrl(){},setLoading(){},buildParams(){return new URLSearchParams({warehouse_id:fields.warehouse_id.value})},renderTable(){},renderPagination(n){ctx.pageTotal.textContent=String(n)},renderTruncation(){},escapeHtml:s=>s};
vm.createContext(ctx);vm.runInContext((template.includes('function reportErrorMessage(') ? extract('reportErrorMessage')+'\n' : '')+extract('validReportDates')+'\n'+extract('formatValue')+'\n'+extract('renderSummary')+'\n'+src,ctx);
const success = summary => ({ok:true,json:async()=>({status:'success',summary,total:summary.count})});
const seenWarehouse = (url, id) => assert.equal(new URLSearchParams(String(url).split('?')[1]).get('warehouse_id'),id);
const state=()=>({count:nodes.summaryCount.textContent,quantity:nodes.summaryQuantity.textContent,amount:nodes.summaryAmount.textContent,hidden:quantityCard.hidden,breakdown:nodes.summaryBreakdown.textContent});
(async()=>{
 const mode=process.argv[2];
 assert(['fetch','network','json','http','business'].includes(mode));
 for (const mixed of [false,true]){
  fields.warehouse_id.value='1';
  ctx.fetch=async url=>{
   seenWarehouse(url,'1');
   return success({count:2,quantity:100,amount:200, unit_totals:mixed?
    [{unit:'件',quantity:100},{unit:'箱',quantity:2}]:[{unit:'件',quantity:100}],
    breakdown_text:mixed?'100 件 / 2 箱':'第一仓合计'});
  };
  await vm.runInContext('loadData()',ctx);
  assert.deepStrictEqual(state(),{count:'2',quantity:mixed?'':'100 件',amount:'200',hidden:mixed,breakdown:mixed?'':'第一仓合计'});
  assert.equal(ctx.pageTotal.textContent,'2');
  assert.deepStrictEqual(nodes.reportQueryError,{hidden:true,textContent:''});

  fields.warehouse_id.value='2';
  ctx.fetch=async url=>{
   seenWarehouse(url,'2');
   if(mode==='fetch')throw new TypeError('Failed to fetch');
   if(mode==='network')throw new Error('Network failure');
   if(mode==='json')return {ok:true,json:async()=>{throw new Error('Invalid JSON')}};
   return {ok:mode!=='http',json:async()=>({status:'error',msg:'Internal fixture error with private trace'})};
  };
  await vm.runInContext('loadData()',ctx);
  const expected=mode==='fetch' ? '网络连接失败，请检查网络后重试' : '报表查询失败，请刷新重试';
  assert.deepStrictEqual(nodes.reportQueryError,{hidden:false,textContent:expected});
  assert.equal(ctx.tableBody.innerHTML,'');
  assert.equal(ctx.tableHeaderRow.innerHTML,'');
  assert.equal(ctx.pageTotal.textContent,'0');
  assert.deepStrictEqual(state(),{count:'—',quantity:'',amount:'—',hidden:true,breakdown:''});
  assert(breakdownClasses.has('d-none'));
  assert(!ctx.tableBody.innerHTML.includes('第一仓合计'));

  ctx.fetch=async url=>{seenWarehouse(url,'2');return success({count:1,quantity:7,amount:42,unit_totals:[{unit:'箱',quantity:7}],breakdown_text:'第二仓合计'});};
  await vm.runInContext('loadData()',ctx);
  assert.deepStrictEqual(state(),{count:'1',quantity:'7 箱',amount:'42',hidden:false,breakdown:'第二仓合计'});
  assert(!breakdownClasses.has('d-none'));
  assert.equal(ctx.pageTotal.textContent,'1');
  assert.deepStrictEqual(nodes.reportQueryError,{hidden:true,textContent:''});
 }
 console.log(JSON.stringify({confirmed:true,scenario:mode,startingWarehouses:['single-unit','mixed-unit'],errorsClear:true,recovery:true}));
})().catch(e=>{console.error(e);process.exit(1)});
