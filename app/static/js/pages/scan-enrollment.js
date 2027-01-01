(() => {
    'use strict';
    const el = id => document.getElementById(id);
    const root = el('enroll');
    if (!root) return;
    const api = WMS.api, base = '/mobile/api/enroll/';
    const titles = {new:'发现新物料', existing:'该物料已建档', duplicate:'发现重复物料',
        review:'请先核对旧档', unknown:'未识别', inactive:'物料已停用', created:'已新增'};
    const records = [];
    let options, current, version = 0, writing = false, reader, streamActive = false;
    let retryBody, requestKey, fromCamera = false, source = '人工';
    const uuid = () => crypto.randomUUID ? crypto.randomUUID() :
        Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,'0')).join('');
    const value = id => el(id).value.trim();
    const node = (tag, text) => {
        const result = document.createElement(tag);
        result.textContent = text;
        return result;
    };
    function message(text, bad=false) {
        el('feedback').textContent = text;
        el('feedback').classList.toggle('bad', bad);
    }
    function fail(error) { message(error.message || error.msg || '操作失败，请核对后重试', true); }
    function signal(state) {
        const freq = {created:990, existing:740, duplicate:260, new:587}[state] || 370;
        try {
            navigator.vibrate?.(state === 'duplicate' ? [120,60,120] : freq > 500 ? 60 : 170);
            const ctx = new AudioContext(), osc = ctx.createOscillator(), gain = ctx.createGain();
            gain.gain.value = .045; osc.frequency.value = freq;
            osc.connect(gain); gain.connect(ctx.destination); osc.onended = () => ctx.close();
            osc.start(); osc.stop(ctx.currentTime + .12);
        } catch (_) { /* 不支持提示音的设备仍显示文字 */ }
    }
    function stats() {
        const counts = [records.length,0,0,0,0];
        const log = el('enRecords'), metrics = el('enStats');
        log.replaceChildren(); metrics.replaceChildren();
        records.forEach(row => {
            counts[({created:1,existing:2,duplicate:3})[row.state] || 4]++;
            log.prepend(node('p', row.text + ' · ' + titles[row.state]));
        });
        ['总扫描','新增','已有','重复','待确认'].forEach((label,i) => {
            const item = node('span', label); item.prepend(node('b',counts[i])); metrics.append(item);
        });
    }
    function reset() {
        version++; current = null; source = '人工';
        el('enResult').hidden = true; el('enForm').reset(); el('enFind').reset();
        el('enReview').required = false; el('enCode').focus();
    }
    function render(info) {
        current = info;
        const create = ['new','review'].includes(info.state);
        const bound = info.bound;
        el('enResult').hidden = false;
        el('enTitle').textContent = titles[info.state];
        el('enInfo').textContent = [info.reference,info.model,info.package,info.source].filter(Boolean).join(' · ');
        const list = el('enItems'); list.replaceChildren();
        for (const m of info.items || []) {
            const box = node('div',''); box.className = 'part';
            box.append(node('strong', m.code + ' · ' + m.name), node('p',[m.brand,m.spec,m.active ? '本仓库存 '+m.stock+' '+m.unit : '已停用'].join(' · ')));
            const link = node('a','查看物料');
            link.href = '/mobile/material?' + new URLSearchParams({code:m.code,warehouse:value('enWh')});
            box.append(link); list.append(box);
        }
        const editable = options.can_write && (create || (info.state==='existing' && info.code));
        el('enForm').hidden = !editable;
        el('enFields').hidden = !create;
        for (const field of el('enFields').querySelectorAll('input,select')) field.disabled = !create;
        el('enReviewLabel').hidden = info.state !== 'review';
        el('enReview').required = info.state === 'review';
        el('enPack').hidden = !info.code || bound;
        el('enQty').disabled = !info.code || !!bound;
        el('enSave').textContent = create ? '确认保存' : bound ? '解除此条码绑定' : '绑定原厂条码';
        el('enAgain').hidden = !create;
        if (create) {
            el('enName').value = info.name || '';
            el('enSpec').value = info.model || info.reference;
            el('enCategory').value = info.category_id || '';
            el('enUnit').value = info.unit_id || '';
        }
        message(info.message, ['duplicate','unknown','review','inactive'].includes(info.state));
        el('feedback').scrollIntoView({block:'nearest'});
    }
    async function query(field, raw, ocrName='') {
        if (writing) return;
        reset();
        const token = version, warehouse = value('enWh');
        if (!warehouse || !raw) return message('请选择仓库并输入商品条码或订货号',true);
        el(field==='code'?'enCode':'enReference').value = raw;
        message('正在核对物料档案…');
        try {
            const data = await api.get(base+'lookup?' + new URLSearchParams({[field]:raw, warehouse}));
            if (version !== token) return;
            render(data);
            if (ocrName) { source='OCR'; if (!value('enName')) el('enName').value = ocrName; }
            records.push({state:data.state,text:data.reference || raw.slice(0,80)});
            stats(); signal(data.state);
        } catch (error) { if (version===token) fail(error); }
    }
    function lock(active) {
        writing = active;
        root.querySelectorAll('button, select, input').forEach(control => {
            if (active && !control.disabled) { control.disabled = true; control.dataset.locked='1'; }
            else if (!active && control.dataset.locked) { control.disabled=false; delete control.dataset.locked; }
        });
    }
    async function submit(payload) {
        const body = JSON.stringify(payload);
        if (body !== retryBody) { requestKey = uuid(); retryBody = body; }
        const saved = await api.post(base+'save', {...payload,request_id:requestKey});
        retryBody = null;
        return saved;
    }
    function next() {
        const camera = fromCamera && el('enContinuous').checked;
        reset(); if (camera) start();
    }
    el('enForm').onsubmit = async event => {
        event.preventDefault();
        const info = current;
        if (!info || writing || !options.can_write) return;
        const create = ['new','review'].includes(info.state);
        const action = create ? 'create' : info.bound ? 'unbind' : 'bind';
        if (action==='unbind' && (!await WMS.confirm('只解除这个条码的关联，保留物料和库存？') || current!==info || writing)) return;
        const payload = {action, reference:info.reference,code:info.code,warehouse:value('enWh'), source};
        if (create) Object.assign(payload,{name:value('enName'),spec:value('enSpec'),category_id:+value('enCategory'),
            unit_id:+value('enUnit'),supplier_id:+value('enSupplier')||null,storage_location:value('enPlace'),
            remark:value('enNote'),reviewed:el('enReview').checked});
        else payload.material_id = info.items[0].id;
        if (info.code && value('enQty')) payload.quantity = +value('enQty');
        const photo = create && el('enPhoto').files[0];
        const again = event.submitter === el('enAgain') || el('enContinuous').checked;
        lock(true);
        try {
            const saved = await submit(payload);
            let warning = '';
            if (photo) {
                const form = new FormData(); form.append('image',photo);
                try { await api.post('/mobile/api/material_archive/'+saved.id+'/images',form); }
                catch (_) { warning = ' · 图片上传失败，请到物料档案补图，勿重新建档'; }
            }
            if (create) { records[records.length-1].state='created'; stats(); signal('created'); }
            lock(false); reset(); message(saved.message+' '+(saved.code||'')+warning,!!warning);
            if (again && !warning && fromCamera) start();
        } catch (error) { fail(error); }
        finally { lock(false); }
    };
    function stop() {
        streamActive=false;
        if (reader) reader.reset();
        el('enVideo').srcObject?.getTracks().forEach(t=>t.stop());
        el('enVideo').srcObject = null; el('capture').hidden=true;
    }
    function start() {
        if (writing || streamActive) return;
        if (!navigator.mediaDevices?.getUserMedia) return message('请使用 HTTPS，或从相册选择条码图片',true);
        reset(); fromCamera = true; streamActive=true;
        reader = new ZXing.BrowserMultiFormatReader();
        el('capture').hidden=false;
        reader.decodeFromVideoDevice(undefined,el('enVideo'),result=>{
            if (!streamActive || !result) return;
            stop(); query('code',result.getText());
        }).catch(()=>{ stop(); message('相机无法打开，请检查权限或选择相册图片',true); });
    }
    el('enCamera').onclick=start;
    el('enClose').onclick=stop;
    window.addEventListener('pagehide',stop);
    el('enAlbum').onchange = async event=>{
        const file=event.target.files[0]; if(!file) return;
        stop(); reset(); fromCamera=false;
        const url=URL.createObjectURL(file), token=version;
        try {
            const result=await new ZXing.BrowserMultiFormatReader().decodeFromImageUrl(url);
            if (token===version) await query('code', result.getText());
        } catch (_) { if (token===version) message('未识别到商品条码，请重新拍摄或手工输入',true); }
        finally { URL.revokeObjectURL(url); event.target.value=''; }
    };
    el('enOCR').onchange=async event=>{
        const file=event.target.files[0]; event.target.value='';
        if (!file || writing || !await WMS.confirm('只将原厂标签照片交给系统配置的识图服务，确认图片不含内部资料？')) return;
        stop(); reset(); fromCamera=false;
        const form=new FormData(); form.append('image',file);
        lock(true); message('正在读取标签文字…');
        try {
            const data=await api.post(base+'ocr',form); lock(false);
            if(await WMS.confirm('请与标签核对订货号 '+data.reference+'，确认后查重。'))
                await query('reference',data.reference,data.name || ' ');
            else message('已取消识别');
        } catch(error){fail(error);} finally{lock(false);}
    };
    el('enFind').onsubmit=e=>{
        e.preventDefault(); stop(); fromCamera=false;
        if(value('enReference') && !value('enCode')) query('reference',value('enReference'));
        else query('code',value('enCode'));
    };
    el('enCheck').onclick=()=>{stop(); fromCamera=false; query('reference',value('enReference'));};
    for(const id of ['enCode','enReference']) el(id).oninput=()=>{
        version++; current=null; el('enResult').hidden=true;
        el(id==='enCode'?'enReference':'enCode').value='';
    };
    el('enWh').onchange=()=>{ stop(); reset(); message('已切换仓库，请重新扫码'); };
    el('enNext').onclick=()=>{ message('等待下一次扫码'); next(); };
    el('enReload').onclick=async()=>{
        const list=el('enRows'); list.replaceChildren(); el('enBatch').hidden=true;
        try {
            const data=await api.get(base+'history');
            for(const row of data.rows) {
                const block=node('div',''); block.className='part';
                block.append(node('strong',row.code+' · '+row.name),
                    node('p', (row.spec||'空型号')+' · '+({unique:'唯一匹配',duplicate:'重复档案',unknown:'无法识别',review:'待核对'})[row.state]));
                if(row.state==='unique') for(const code of row.pending) {
                    const cb=document.createElement('input'); cb.type='checkbox'; cb.value=JSON.stringify([row.id,row.reference,code]);
                    const label=node('label',' '+row.reference+' · '+code); label.prepend(cb); block.append(label);
                }
                list.append(block);
            }
            el('enBatch').hidden=false;
        } catch(error){fail(error);}
    };
    el('enBatch').onclick=async()=>{
        const selections=Array.from(el('enRows').querySelectorAll(':checked'),c=>JSON.parse(c.value));
        if(!selections.length || writing || !await WMS.confirm('核对无误，确认绑定 '+selections.length+' 个条码？')) return;
        lock(true);
        try {
            const data=await submit({action:'batch',selections}); reset(); message(data.message);
            el('enRows').replaceChildren(); el('enBatch').hidden=true;
        } catch(error){fail(error);} finally{lock(false);}
    };
    stats();
    api.get(base+'options').then(data=>{
        options=data;
        for(const [key,id] of [['warehouses','enWh'],['categories','enCategory'],['units','enUnit'],['suppliers','enSupplier']]){
            const field=el(id);
            if(id!=='enWh') field.add(new Option('请选择',''));
            for(const row of data[key]||[]) field.add(new Option(row.name,row.id || row.code));
        }
        el('enLegacy').hidden=el('enOCRLabel').hidden=!data.can_write;
        message(data.can_write?'等待扫码 · 保存前将再次查重':'当前为只读查询模式');
    }).catch(fail);
})();
