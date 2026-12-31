// Two pages share only the relay protocol. No Chrome installation or real service.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {File} = require('node:buffer');
const crypto = require('node:crypto');
const src = file => fs.readFileSync(file, 'utf8');
const origin = 'http://127.0.0.1:8080';
const run = (file, context) => vm.runInNewContext(src(file), context);
function signal() {
    const fns = [];
    return {addListener:fn => fns.push(fn), fire:async v => {for (const fn of fns) await fn(v);}};
}
async function test(result) {
    const timers=[], log=[], saved=[], outbound=[], agents=new Set(), storage=new Map();
    let preferred=false, breakClaim=false, channel, enable, phase='offline', job, ticks=0;
    const dates={start:'2026-09-01', end:'2026-09-30'};
    const expected='3000000000000000001', completed=expected+':19922';
    const mock = async (who, data) => {
        const {action,profile,scope} = data;
        assert.equal(profile,who);
        assert.equal(scope,'123');
        log.push(action);
        if (action==='poll'||action==='claim')agents.add(data.agent);
        if (action==='inspect') return {state:phase==='online'?'online':phase==='offline'?'offline':'busy'};
        if (action==='release') {phase='offline';return {state:phase};}
        if (action==='poll') { phase='online'; return {state:phase}; }
        if (action==='start') {
            assert.equal(who,'sales');
            assert.equal(phase,'online');
            assert.equal(data.start,dates.start);
            phase='queued';
            job='f'.repeat(32);
            return {job};
        }
        if (action==='claim') {
            if (breakClaim) throw Error('断网');
            assert.equal(who,'admin');
            if (phase!=='queued') return {state:'online'};
            phase='reading';
            return {job,...dates};
        }
        assert.equal(data.job,job);
        if (action==='status') {
            const reply={state:phase,skipped:1,paid_cents:19922};
            if (!['queued','reading','export','download','ready'].includes(phase))phase='online';
            return reply;
        }
        if (action==='stop'){
            assert.equal(data.reason,'history_read');
            return {state:phase=data.reason};
        }
        if (action==='compare') {
            assert.equal(data.expected,expected);
            assert.equal(data.completed,completed);
            assert.ok(!('prior' in data));
            return result==='matched'?{state:phase='current'}:{state:'missing'};
        }
        if (action==='authorize') {
            assert.equal(data.expected,expected);
            assert.equal(data.completed,completed);
            assert.equal(data.prior,'0');
            return {state:phase=result};
        }
        if (action==='download') return {state:phase='download'};
        if (action==='file') {
            assert.equal(who,'admin');
            assert.equal(data.file.name,'orders.xlsx');
            assert.equal(data.file.size,4);
            phase='ready';
            return {state:phase};
        }
        if (action==='finish') {
            assert.equal(who,'sales');
            assert.equal(phase,'ready');
            saved.push(job);phase='online';
            return {outcome:'同步成功',batch:1,added:1,skipped:0,paid_cents:19922};
        }
        assert.fail(action);
    };
    function page(who) {
        const elements={};
        const el=id=>elements[id]??={};
        const panel = elements.hllPanel = Object.assign(new EventTarget(), {
            isConnected:true,dataset:{profile:who,scope:'123',browserSync:'1',price:'1',paused:'0'}
        });
        el('hllPortal').hidden=false;
        el('hllRelay').dataset={agent:who==='admin'?'1':'0',url:'/relay'};
        el('syncStart').value=dates.start;
        Object.assign(el('syncEnd'),{value:dates.end,max:'2026-12-30'});
        el('hllDrop').before=b=>enable=b;
        const ctx={
            document:{getElementById:el,createElement:()=>({}),addEventListener(){}}, window:{addEventListener(){},location:{reload(){ticks++;}}},
            sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)}, location:{origin,pathname:'/sales/shipments/hll',ancestorOrigins:[]},
            FormData, File, crypto, atob, setInterval:()=>1, clearInterval(){}, clearTimeout(){},
            CustomEvent:class extends Event {constructor(name,init){super(name);this.detail=init.detail;}},
            setTimeout:(fn,ms)=>{if(ms!==20000)timers.push({fn,ms});},
            WMS:{api:{post:async(url,data)=>{assert.equal(url,'/relay');return mock(who,Object.fromEntries(data));}}},
            chrome:{runtime:{sendMessage:async msg=>{
                assert.equal(msg.type,'relayPreference');
                if(msg.mode==='enable')preferred=true;
                if(msg.mode==='stop')preferred=false;
                return {enabled:preferred,tab:22};
            },connect:()=>channel={onMessage:signal(),onDisconnect:signal(),
                postMessage:m=>outbound.push(m),disconnect(){this.closed=true;}}}}
        };
        run('app/static/js/pages/hll-relay.js',ctx);
        if(who==='admin')run('tools/hll_browser/wms.js',ctx);
        return {el,panel};
    }
    const office=page('admin'), user=page('sales');
    await new Promise(r=>setImmediate(r));
    await enable.onclick({isTrusted:false});
    assert.deepEqual(log,['inspect','inspect']);
    assert.equal(user.el('hllRelay').disabled,true);
    assert.match(user.el('hllConnection').textContent,/离线/);
    await enable.onclick({isTrusted:true});
    const flush=()=>new Promise(r=>setImmediate(r));
    await flush();
    assert.equal(preferred,true);
    for(const t of timers.filter(t=>t.ms===15000))await t.fn();
    await flush();
    assert.match(user.el('hllConnection').textContent,/已连接/);
    const click=()=>user.el('hllRelay').onclick({isTrusted:true});
    const pending=click();
    await click();
    await flush();
    assert.equal(log.filter(a=>a==='start').length,1);
    await timers.find(t=>t.ms===5000).fn();
    assert.equal(outbound[0].relay,true);
    assert.equal(outbound[0].start,dates.start);
    if (['matched','history_read','export'].includes(result)) {
        await channel.onMessage.fire({type:'check',step:'compare',expected,completed});
        assert.equal(log.filter(v=>v==='compare').length,1);
        if (result!=='matched') assert.equal(outbound.at(-1).step,'compare');
    }
    if(result==='history_read') {
        await channel.onMessage.fire({type:'end',reason:'history_read',message:'private information'});
        await flush();
        assert.equal(office.el('hllQueryHint').textContent.includes('private'),false);
    } else if(result!=='matched') await channel.onMessage.fire({type:'check',step:'create',expected,completed,prior:0});
    if(result==='export'){
        assert.equal(outbound.at(-1).step,'create');
        for(const step of ['download','return']) await channel.onMessage.fire({type:'check',step});
        assert.equal(outbound.at(-1).step,'return');
        await channel.onMessage.fire({type:'file',file:'UEsDBA=='});
    } else {
        assert.equal(outbound.length,result==='history_read'?2:1);
        assert.ok(!log.includes('download'));
    }
    assert.ok(channel.closed);
    timers.find(t=>t.ms===3000).fn();
    await pending;
    assert.equal(saved.length,result==='export'?1:0);
    assert.equal(ticks,saved.length);
    if(result==='matched'||result==='history_read')assert.ok(!log.includes('authorize'));
    if(result==='history_read')assert.match(user.el('syncStatus').textContent,/读取官网导出记录/);
    if(result==='matched')assert.match(user.el('syncStatus').textContent,/199.22/);
    if(result==='current') assert.match(user.el('syncStatus').textContent,/199.22/);
    if(result==='history') assert.match(user.el('syncStatus').textContent,/未重复/);
    assert.equal(user.el('hllRelay').disabled,false);
    breakClaim=true;
    await timers.filter(t=>t.ms===5000).at(-1).fn();
    assert.match(office.el('hllQueryHint').textContent,/重连/);
    breakClaim=false;
    phase='online';
    await timers.filter(t=>t.ms===5000).at(-1).fn();
    await flush();
    assert.match(office.el('hllQueryHint').textContent,/已连接/);
    const before=log.length;
    office.panel.isConnected=false;
    page('admin');
    await flush();
    assert.equal(enable.textContent,'停止本机接单');
    assert.ok(log.slice(before).includes('claim'));
    assert.equal(agents.size,1,'refresh must reuse the tab lease without starting a new job');
    await enable.onclick({isTrusted:true});
    assert.equal(preferred,false);
    assert.equal(phase,'offline');
    page('admin');
    await flush();
    assert.equal(enable.textContent,'启用本机接单');
    assert.equal(log.filter(a=>a==='start').length,1);
}
(async()=>{for(const mode of ['current','history','export','matched','history_read'])await test(mode);})()
    .catch(e=>{process.stderr.write(e.stack);process.exitCode=1;});
