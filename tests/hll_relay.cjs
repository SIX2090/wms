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
    const timers=[], log=[], saved=[], outbound=[];
    let channel, enable, phase='offline', job, ticks=0;
    const dates={start:'2026-09-01', end:'2026-09-30'};
    const expected='3000000000000000001', completed=expected+':19922';
    const mock = async (who, data) => {
        const {action,profile,scope} = data;
        assert.equal(profile,who);
        assert.equal(scope,'123');
        log.push(action);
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
            assert.equal(who,'admin');
            if (phase!=='queued') return {state:'online'};
            phase='reading';
            return {job,...dates};
        }
        assert.equal(data.job,job);
        if (action==='status') return {state:phase,skipped:1,paid_cents:19922};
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
            saved.push(job);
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
            document:{getElementById:el,createElement:()=>({})}, window:{location:{reload(){ticks++;}}},
            sessionStorage:{setItem(){}}, location:{origin,pathname:'/sales/shipments/hll',ancestorOrigins:[]},
            FormData, File, crypto, atob, setInterval:()=>1, clearInterval(){}, clearTimeout(){},
            CustomEvent:class extends Event {constructor(name,init){super(name);this.detail=init.detail;}},
            setTimeout:(fn,ms)=>{if(ms!==20000)timers.push({fn,ms});},
            WMS:{api:{post:async(url,data)=>{assert.equal(url,'/relay');return mock(who,Object.fromEntries(data));}}},
            chrome:{runtime:{connect:()=>channel={onMessage:signal(),onDisconnect:signal(),
                postMessage:m=>outbound.push(m),disconnect(){this.closed=true;}}}}
        };
        run('app/static/js/pages/hll-relay.js',ctx);
        if(who==='admin')run('tools/hll_browser/wms.js',ctx);
        return {el,panel};
    }
    const office=page('admin'), user=page('sales');
    await enable.onclick({isTrusted:false});
    assert.equal(log.length,0);
    await enable.onclick({isTrusted:true});
    const flush=()=>new Promise(r=>setImmediate(r));
    await flush();
    const click=()=>user.el('hllRelay').onclick({isTrusted:true});
    const pending=click();
    await click();
    await flush();
    assert.equal(log.filter(a=>a==='start').length,1);
    await timers.find(t=>t.ms===5000).fn();
    assert.equal(outbound[0].relay,true);
    assert.equal(outbound[0].start,dates.start);
    await channel.onMessage.fire({type:'check',step:'create',expected,completed,prior:0});
    if(result==='export'){
        assert.equal(outbound.at(-1).step,'create');
        for(const step of ['download','return']) await channel.onMessage.fire({type:'check',step});
        assert.equal(outbound.at(-1).step,'return');
        await channel.onMessage.fire({type:'file',file:'UEsDBA=='});
    } else {
        assert.equal(outbound.length,1);
        assert.ok(!log.includes('download'));
    }
    assert.ok(channel.closed);
    timers.find(t=>t.ms===3000).fn();
    await pending;
    assert.equal(saved.length,result==='export'?1:0);
    assert.equal(ticks,saved.length);
    if(result==='current') assert.match(user.el('syncStatus').textContent,/199.22/);
    if(result==='history') assert.match(user.el('syncStatus').textContent,/未重复/);
    assert.equal(user.el('hllRelay').disabled,false);
}
(async()=>{for(const mode of ['current','history','export'])await test(mode);})()
    .catch(e=>{process.stderr.write(e.stack);process.exitCode=1;});
