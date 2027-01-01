const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
const src = n => fs.readFileSync('tools/hll_browser/'+n,'utf8');
const origin = 'http://127.0.0.1:8080', portal = 'https://bfe-epc-web-v.huolala.cn';
const site = portal + '/#/order-center/order-list';
function event(){
    const set=new Set();
    return {addListener:fn=>set.add(fn),removeListener:fn=>set.delete(fn),
        fire:async m=>{for(const fn of [...set])await fn(m)}, count:()=>set.size};
}
function port(name,id,url){
    const messages=[];
    return {name, sender:{tab:{id},frameId:0,url,origin:new URL(url).origin,documentId:'doc'+id,id:'extension'},
        messages,postMessage:m=>messages.push(m),onDisconnect:event(),onMessage:event(),disconnect(){this.closed=true}};
}
async function flow(mode){
    const runtime={id:'extension',onConnect:event(),onMessage:event(),onStartup:event()};
    const tabs={onCreated:event(),onRemoved:event(),create:async options=>{
        assert.equal(options.url,site);return {id:7};
    }, update:async id=>assert.equal(id,3)};
    const onBeforeRequest=event();
    let reads=0;
    const ctx={chrome:{runtime,tabs,webRequest:{onBeforeRequest}}, URL, AbortController,btoa,
        setTimeout,clearTimeout,setInterval,clearInterval,fetch:async (url,options)=>{
            reads++;assert.equal(options.credentials,'omit');assert.equal(options.redirect,'error');
            return new Response(new Uint8Array([80,75,3,4,1]));
        }};
    vm.runInNewContext(src('worker.js'),ctx);
    const wms=port('wms',3,origin+'/sales/shipments/hll?embedded=1');
    const send=type=>wms.onMessage.fire({type:'ok',step:type});
    const other=port('wms',8,'http://127.0.0.1:8090/sales/shipments/hll');
    await runtime.onConnect.fire(other);
    assert.ok(other.closed);
    await runtime.onConnect.fire(wms);
    const isRelay = mode.startsWith('relay');
    await wms.onMessage.fire({type:'begin',relay:isRelay,scope:'123',start:'2026-05-01',end:'2026-05-31'});
    const duplicate=port('wms',4,wms.sender.url);
    await runtime.onConnect.fire(duplicate);
    assert.equal(duplicate.messages[0].type,'end');
    const wrong=port('portal',8,site);
    await runtime.onConnect.fire(wrong);assert.ok(wrong.closed);
    const hll=port('portal',7,site);
    await runtime.onConnect.fire(hll);
    const request=type=>hll.onMessage.fire({type,expected:'1234567890123456789',completed:'1234567890123456789:200'});
    const last=()=>hll.messages.at(-1).type;
    assert.equal(last(),'read');
    if(isRelay){
        await request('compare');assert.equal(wms.messages.at(-1).step,'compare');
        await send('compare');assert.equal(last(),'compare');
    }
    await request('create');assert.equal(wms.messages.at(-1).step,'create');
    if(mode==='disconnect'){
        await wms.onDisconnect.fire();await send('create');
        assert.equal(last(),'read');assert.ok(hll.closed);return;
    }
    await send('create');assert.equal(last(),'create');
    if(mode==='replay'){
        await request('create');assert.ok(hll.closed);assert.equal(wms.messages.at(-1).type,'end');return;
    }
    await request('download');assert.equal(last(),'create');
    await send('download');assert.equal(last(),'download');
    const excelUrl='https://oimg.huolala.cn/excel/20260501/a.xlsx';
    const r={initiator:portal,documentId:'doc7',tabId:7,method:'GET',url:excelUrl};
    await onBeforeRequest.fire({...r,tabId:9});await onBeforeRequest.fire({...r,documentId:'other'});
    assert.equal(reads,0);
    if(mode==='wrong-url'){
        await onBeforeRequest.fire({...r,url:'https://example.invalid/a.xlsx'});
        assert.ok(hll.closed);assert.equal(reads,0);return;
    }
    if(mode==='wrong-dl-url'){
        await hll.onMessage.fire({type:'download_url',url:'https://example.invalid/a.xlsx'});
        assert.ok(hll.closed);assert.equal(reads,0);return;
    }
    if(mode==='relay-url'){
        await hll.onMessage.fire({type:'download_url',url:excelUrl});
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(last(),'verify');assert.equal(reads,1);
        assert.equal(onBeforeRequest.count(),0);
    } else if(mode==='dup-dl-url'){
        await hll.onMessage.fire({type:'download_url',url:excelUrl});
        await hll.onMessage.fire({type:'download_url',url:excelUrl});
        assert.ok(hll.closed);assert.equal(reads,1);return;
    } else {
        await onBeforeRequest.fire(r);
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(last(),'verify');assert.equal(reads,1);
    }
    await request('return');assert.equal(wms.messages.at(-1).step,'return');
    await send('return');assert.equal(last(),'final');
    await request('final');
    assert.equal(wms.messages.at(-1).type,'file');
    assert.equal(wms.messages.at(-1).completed,'1234567890123456789:200');
    assert.ok(hll.closed);assert.equal(onBeforeRequest.count(),0);
}
async function wmsPage(){
    const handlers={}, el={}, received=[], listeners={};
    const runtime={connect:()=>port('wms',3,origin+'/sales/shipments/hll')};
    let channel, company='123';
    const session={browserSync:1,profile:'user',scope:'123',paused:false,price:true};
    const panel=el.hllPanel={dataset:{browserSync:'1',paused:'0',price:'1',scope:'123',profile:'user'},
        isConnected:true,getClientRects:()=>[1],dispatchEvent:e=>received.push(e)};
    el.hllFile={};el.hllPortal={};el.hllQueryHint={};
    el.syncStart={value:'2026-05-01'};
    el.syncEnd={value:'2026-05-31',max:'2026-12-30',after:()=>assert.fail('would split the date input and its visible picker')};
    el.hllDrop={before:b=>{handlers.button=b}};
    const doc={getElementById:id=>el[id],createElement:()=>({addEventListener:(n,f)=>{listeners[n]=f}})};
    let opens=0;
    vm.runInNewContext(src('wms.js'),{location:{origin,ancestorOrigins:[],pathname:'/sales/shipments/hll'},
        document:doc,window:{},File:class {},CustomEvent:class {constructor(n,d){this.name=n;this.detail=d.detail;}},
        chrome:{runtime:{connect(){opens++;channel=runtime.connect();return channel;}}},
        AbortSignal,atob,setInterval,clearInterval,
        fetch:async()=>({ok:true,json:async()=>({data:{...session,scope:company}})})});
    assert.equal(handlers.button.textContent,'同步货拉拉订单');
    await listeners.click({isTrusted:false});assert.equal(opens,0);
    const click=()=>listeners.click({isTrusted:true});
    await Promise.all([click(),click()]);assert.equal(opens,1);
    assert.equal(channel.messages[0].start,'2026-05-01');
    company='other';
    await channel.onMessage.fire({type:'check',step:'create'});
    assert.equal(channel.messages.length,1);assert.ok(channel.closed);
    company='123';await click();
    el.syncEnd.value='2026-05-28';
    await channel.onMessage.fire({type:'check',step:'download'});
    assert.ok(channel.closed);assert.equal(received.length,0);
    await click();
    for(const step of ['create','download','return']) await channel.onMessage.fire({type:'check',step});
    await channel.onMessage.fire({type:'file',file:'UEsDBA==',expected:'123',completed:'123:20'});
    assert.equal(received.length,1);assert.equal(received[0].name,'wms-hll-extension-file');
    assert.equal(received[0].detail.completed,'123:20');
    panel.isConnected=false;await click();assert.equal(opens,3);
}
async function openExcelBridge(){
    const listeners = {}, posted = [], opened = [], fetched = [];
    const origOpen = url => { opened.push(url); return 'orig'; };
    const win = {
        open: origOpen,
        addEventListener(name, fn){ listeners[name] = fn; },
        postMessage(data, targetOrigin){ posted.push({data, targetOrigin}); }
    };
    vm.runInNewContext(src('open-excel.js'), {
        window: win,
        location: {href: site, origin: portal},
        setTimeout: () => {},
        fetch: async (url, opts) => { fetched.push({url, opts}); }
    });
    const good = 'https://oimg.huolala.cn/excel/20261231/abc_123.xlsx';
    const bad = 'https://example.invalid/excel/20261231/abc.xlsx';
    // 窗口外不拦截
    assert.equal(win.open(good), 'orig');
    assert.equal(opened.length, 1); assert.equal(posted.length, 0); assert.equal(fetched.length, 0);
    // 窗口内非官方 URL 放行
    listeners['wms-hll-dl-start']();
    assert.equal(win.open(bad), 'orig');
    assert.equal(opened.length, 2); assert.equal(posted.length, 0); assert.equal(fetched.length, 0);
    // 窗口内官方 Excel URL 仅转发给扩展 worker 做唯一一次下载，不发重复 HTTP 请求并立刻恢复 window.open
    assert.equal(win.open(good), null);
    assert.equal(fetched.length, 0);
    assert.equal(posted.length, 1);
    assert.equal(posted[0].data.type, 'wms-hll-dl-url');
    assert.equal(posted[0].data.url, good);
    assert.equal(posted[0].targetOrigin, portal);
    assert.equal(win.open, origOpen);
    // wms-hll-dl-end 兜底恢复
    listeners['wms-hll-dl-start']();
    assert.notEqual(win.open, origOpen);
    listeners['wms-hll-dl-end']();
    assert.equal(win.open, origOpen);
}
(async()=>{
    await wmsPage();
    await openExcelBridge();
    for (const mode of ['disconnect','replay','wrong-url','wrong-dl-url','dup-dl-url','success','relay','relay-url']) await flow(mode);
})().catch(error=>{process.stderr.write(String(error.stack));process.exit(1)});
