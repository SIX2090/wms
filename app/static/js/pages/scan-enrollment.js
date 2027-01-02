(() => {
    const api = window.WMS && window.WMS.api;
    const base = '/mobile/api/enroll/';
    const el = id => document.getElementById(id);
    const value = id => (el(id) && el(id).value || '').trim();
    const node = (tag, text) => { const n = document.createElement(tag); n.textContent = text; return n; };

    let options = null;
    let current = null;
    let reader = null;
    let streamActive = false;
    let source = 'camera';
    let activeRecord = -1;
    let retryQuery = null;
    let pendingImage = null;
    let checking = false;
    let lastLookup = null;
    let prediction = 0;
    let editTimer;
    let writing = false;
    let version = 0;
    let lastSavedPayload = null;
    let lastRequestId = '';
    let ocrImageUrl = '';
    let currentSource = '人工';
    const records = [];

    function requestId() {
        return (window.crypto && crypto.randomUUID)
            ? crypto.randomUUID()
            : 'enr_' + Date.now() + '_' + Math.random().toString(16).slice(2, 12);
    }

    function beep(kind) {
        try {
            const Ctx = window.AudioContext || window.webkitAudioContext;
            if (Ctx) {
                const ctx = new Ctx();
                const osc = ctx.createOscillator();
                const gain = ctx.createGain();
                osc.frequency.value = kind === 'ok' ? 880 : kind === 'warn' ? 520 : 280;
                gain.gain.value = 0.08;
                osc.connect(gain);
                gain.connect(ctx.destination);
                osc.start();
                osc.stop(ctx.currentTime + (kind === 'ok' ? 0.1 : 0.2));
            }
        } catch (_) {}
        try {
            if (navigator.vibrate) {
                navigator.vibrate(kind === 'ok' ? 60 : kind === 'warn' ? [80, 60, 80] : [150, 60, 150]);
            }
        } catch (_) {}
    }

    function message(text, mode) {
        const box = el('feedback');
        box.textContent = text;
        box.className = mode === true || mode === 'bad' ? 'bad' : mode === 'ok' ? 'ok' : '';
    }

    function fail(error) {
        message((error && error.message) || '操作失败，请重新查询', 'bad');
        beep('err');
    }


    function lock(busy) {
        writing = busy;
        for (const id of ['enBatch','enWh','enCamera','enReader','enAlbum','enOCR','enCheck','enSubmitPending',
            'enNext','enRetryUpload','enLater','enMore','enUnknownOcr','enFillManual','enUnknownBrand','enOcrConfirm']) {
            el(id).disabled = busy;
        }
        el('enFields').inert = busy;
        if (['new','review'].includes(current?.state)) el('enWh').disabled = true;
        el('enSave').disabled = busy || checking || (current?.candidate_only && current.state === 'existing' && !el('enVerified').checked)
            || (current?.state === 'review' && !el('enReview').checked);
    }
    el('enReview').onchange = el('enVerified').onchange = () => lock(writing);
    el('enHistoryToggle').onclick = () => {
        el('enHistory').hidden = !el('enHistory').hidden;
        el('enHistoryToggle').setAttribute('aria-expanded', String(!el('enHistory').hidden));
    };
    function stats() {
        const box = el('enStats');
        box.replaceChildren();
        const buckets = [
            ['本次扫描', records.length],
            ['新增物料', records.filter(r => r.bucket === '新增').length],
            ['已有物料', records.filter(r => r.bucket === '已有').length],
            ['重复档案', records.filter(r => r.bucket === '重复').length],
            ['待确认', records.filter(r => r.bucket === '待确认').length],
            ['已取消', records.filter(r => r.bucket === '已取消').length],
            ['无法识别', records.filter(r => r.bucket === '无法识别').length],
        ];
        for (const [label, count] of buckets) {
            const cell = node('div', '');
            cell.append(node('b', String(count)), node('span', label));
            box.append(cell);
        }
        const list = el('enRecords');
        list.replaceChildren();
        for (const row of records.slice().reverse()) {
            const item = node('div', '');
            item.className = 'part';
            item.textContent = [row.time, row.brand || '未知品牌', row.key, row.bucket].filter(Boolean).join(' · ');
            list.append(item);
        }
    }

    function pushRecord(brand, key, bucket) {
        const now = new Date();
        const hh = String(now.getHours()).padStart(2, '0');
        const mm = String(now.getMinutes()).padStart(2, '0');
        const ss = String(now.getSeconds()).padStart(2, '0');
        if (activeRecord < 0) activeRecord = records.length;
        records[activeRecord] = { time: `${hh}:${mm}:${ss}`, brand, key, bucket };
        el('enHistoryToggle').textContent = '记录 ' + records.length;
        stats();
    }

    function clearOcrPreview() {
        if (ocrImageUrl) {
            URL.revokeObjectURL(ocrImageUrl);
            ocrImageUrl = '';
        }
        el('enOcrPreview').hidden = true;
    }

    function reset() {
        version++;
        current = null;
        lastLookup = retryQuery = null;
        checking = false;
        clearTimeout(editTimer);
        prediction++;
        el('enRecovery').hidden = el('enChoices').hidden = true;
        el('enFind').hidden = el('enManual').hidden = true;
        el('enScanActions').hidden = Boolean(pendingImage);
        el('enDetails').open = el('enOptional').open = false;
        el('enWh').disabled = false;
        el('enSave').disabled = false;
        el('enFields').disabled = true;
        clearOcrPreview();
        lastSavedPayload = null;
        lastRequestId = '';
        el('enResult').hidden = true;
        el('enForm').hidden = true;
        el('enIncompleteActions').hidden = true;
        el('enUnknownActions').hidden = true;
        el('enMissingBox').hidden = true;
        el('enReview').checked = false;
        el('enForm').reset();
    }


    function fresh() {
        reset();
        activeRecord = -1;
        el('enFind').reset();
        currentSource = '条码';
    }
    function stop() {
        streamActive = false;
        reader?.getTracks().forEach(track => track.stop());
        reader = null;
        el('enVideo').srcObject = null;
        el('capture').hidden = true;
    }
    function next(automatic = false) {
        const previous = value('enCode');
        fresh();
        if (source === 'camera') start(automatic ? previous : '');
        else if (source === 'reader') showReader();
        else if (source === 'album') {
            if (automatic) message('已保存，请点「相册识码」继续选择图片', 'ok');
            else el('enAlbum').click();
        }
    }
    async function submit(payload) {
        const key = JSON.stringify(payload);
        if (key !== lastSavedPayload || !lastRequestId) {
            lastSavedPayload = key;
            lastRequestId = requestId();
        }
        const body = Object.assign({ request_id: lastRequestId }, payload);
        return await api.post(base + 'save', body);
    }

    function renderItems(items) {
        const container = el('enItems');
        container.replaceChildren();
        for (const item of items || []) {
            const box = node('div', '');
            box.className = 'part';
            const title = node('strong', `${item.code} · ${item.name}`);
            const sub = node('p', `${item.brand || '未填品牌'} · ${item.spec || '无规格'} · ${item.active ? '本仓库存 ' + item.stock + ' ' + (item.unit || '') : '已停用'}`);
            const link = node('a', '查看物料档案');
            link.href = `/material?kw=${encodeURIComponent(item.code)}`;
            link.target = '_blank';
            box.append(title, sub, link);
            container.append(box);
        }
    }

    function renderResult(data, prefillName) {
        current = data;
        checking = false;
        el('enScanActions').hidden = el('enFind').hidden = true;
        el('enRecovery').hidden = true;
        el('enBinding').hidden = el('enMore').hidden = true;
        el('enFields').disabled = true;
        el('enVerified').checked = el('enReview').checked = false;
        el('enDetails').open = false;
        const create = ['new','review'].includes(data.state);
        const pending = data.state === 'existing' && data.candidate_only;
        const retry = ['unknown','incomplete','conflict'].includes(data.state);
        el('enWh').disabled = create;
        el('enSummary').textContent = [data.brand_name, data.model || data.order_code || data.reference].filter(Boolean).join(' · ');
        el('enNext').textContent = create ? '取消建档' : source === 'album' ? '继续选择图片' : retry ? '重新扫码' : '继续扫码';
        el('enNext').className = create ? '' : 'main';
        el('enMore').hidden = data.state !== 'existing';
        el('enDetails').hidden = data.state === 'existing';
        el('enResult').hidden = false;
        el('enForm').hidden = true;
        el('enIncompleteActions').hidden = true;
        el('enUnknownActions').hidden = true;
        el('enMissingBox').hidden = true;
        renderItems(data.items);

        const titles = {
            new: '🆕 发现新物料',
            review: '请核对后再建档',
            existing: pending ? '疑似已有物料，请核对' : '该物料已建档',
            duplicate: '⚠️ 发现重复物料',
            inactive: '⚠️ 该物料已停用',
            incomplete: '⚠️ 产品资料需要确认',
            unknown: '暂未识别产品', conflict: '条码与产品资料不一致',
        };
        el('enTitle').textContent = titles[data.state] || '扫码结果';
        const parts = [
            data.brand_name,
            data.gc_code ? `G/C:${data.gc_code}` : '',
            data.serial_number ? `已剥离S/N:${data.serial_number}` : '',
            data.production_date ? `日期:${data.production_date}` : '',
            data.order_code || data.reference,
            data.material_number ? `厂家料号:${data.material_number}` : '',
            data.model && data.model !== data.reference ? data.model : '',
            data.package,
            data.barcode_trust_grade ? `条码可信度:${data.barcode_trust_grade}级` : '',
            data.bound ? '已绑定原厂条码' : '',
            data.source ? `来源：${data.source}` : '',
        ].filter(Boolean);

        el('enInfo').textContent = [...parts, data.message].filter(Boolean).join('\n');
        message('');
        const canWrite = !!options?.can_write;
        const key = data.items?.[0]?.code || data.model || data.reference || data.series || data.order_code;
        if (retry) {
            const wire = data.brand_code === 'baosheng' && data.state === 'incomplete';
            el('enUnknownActions').hidden = data.state === 'incomplete' && !wire;
            el('enUnknownBrand').hidden = wire;
            el('enUnknownOcr').hidden = !canWrite;
            if (data.state === 'incomplete') {
            el('enMissingBox').hidden = false;
            el('enMissingBox').replaceChildren();
            if (data.series) {
                const s = node('span', '系列：' + data.series);
                s.className = 'param-chip param-ok';
                el('enMissingBox').append(s);
            }
            for (const label of data.missing_labels || []) {
                const chip = node('span', label + '：待识别');
                chip.className = 'param-chip';
                el('enMissingBox').append(chip);
            }
            el('enIncompleteActions').hidden = false;
            el('enSubmitPending').hidden = !canWrite;

            }
            message(data.state === 'conflict' || wire ? data.message : '请核对产品标签或补充资料', 'bad');
            pushRecord(data.brand_name || data.brand, key, data.state === 'unknown' ? '无法识别' : '待确认');
            beep('err');
            return;
        }
        if (data.state === 'duplicate' || data.state === 'inactive') {
            message(data.message, 'bad');
            beep('err');
            pushRecord(data.brand_name, data.reference || data.code, data.state === 'duplicate' ? '重复' : '待确认');
            return;
        }


        if (data.state === 'existing') {
            beep(pending ? 'warn' : 'ok');
            pushRecord(data.brand_name, key, pending ? '待确认' : '已有');
            if (canWrite && data.code) {
                el('enForm').hidden = !pending;
                el('enFields').hidden = true;
                el('enForm').insertBefore(el('enPack'), el('enSave').parentElement);
                el('enPack').hidden = Boolean(data.bound);
                el('enBinding').hidden = !pending;
                const item = data.items[0];
                el('enCompare').textContent = '原档型号 ' + (item.spec || item.name) + '\n识别型号 ' + (data.model || data.reference);
                el('enSave').textContent = data.bound ? '解除此条码绑定' : pending ? '确认绑定' : '绑定原厂条码';
            }
            return;
        }
        if (!create) return;
        pushRecord(data.brand_name, key, '待确认');
        const isReview = data.state === 'review';
        if (isReview) message('请对照实物核对品牌和型号');
        beep(isReview ? 'warn' : 'ok');
        if (canWrite) {
            el('enForm').hidden = false;
            el('enFields').disabled = false;
            el('enOptional').append(el('enPack'));
            el('enFields').hidden = false;
            el('enFormBrand').value = data.brand_name || '';
            el('enFormRef').value = data.order_code || (data.brand_code === 'schneider' ? data.reference : '') || '';
            el('enFormRef').parentElement.hidden = !value('enFormRef');
            el('enName').value = (prefillName || data.name || data.product_name || '').trim();
            el('enSpec').value = data.model || data.reference || '';
            el('enCategory').value = data.category_id ? String(data.category_id) : '';
            el('enUnit').value = data.unit_id ? String(data.unit_id) : '';
            el('enPredictedCode').value = data.predicted_code || '';
            if (!data.predicted_code && data.category_id) {
                refreshPredictedCode(data.category_id);
            }
            el('enReviewLabel').hidden = !isReview;
            el('enPack').hidden = !data.code || Boolean(data.candidate_only);
            el('enSave').textContent = el('enContinuous').checked ? '保存并继续扫码' : '确认建档';
            const bindHint = data.candidate_only ? ' · 候选条码暂不自动绑定' : '';
            el('enBrandNotice').textContent = '建档后库存为零' + bindHint;
        }
    }

    async function refreshPredictedCode(catId) {
        const request = ++prediction;
        el('enPredictedCode').value = '';
        if (!catId) {
            el('enPredictedCode').value = '';
            return;
        }
        try {
            const resp = await api.get(base + 'next-code?category_id=' + encodeURIComponent(catId));
            if (request !== prediction) return;
            el('enPredictedCode').value = resp.predicted_code || '';
        } catch (_) {
            if (request !== prediction) return;
            el('enPredictedCode').value = '';
        }
    }


    async function query(params, prefillName, edit = false) {
        const wh = value('enWh');
        if (!wh) { message('请先选择仓库', 'bad'); return; }
        const token = ++version;
        retryQuery = () => query(params, prefillName, edit);
        el('enRecovery').hidden = true;
        checking = true;
        lock(false);
        message('正在核对产品…');
        try {
            const qs = new URLSearchParams({warehouse:wh, ...params});
            const data = await api.get(base + 'lookup?' + qs.toString());
            if (token !== version) return;
            if (edit && ['conflict','unknown','incomplete'].includes(data.state)) {
                message(data.message || '请核对完整型号', 'bad');
                return;
            }
            lastLookup = params;
            if (edit && ['new','review'].includes(data.state)) {
                current = data;
                el('enReviewLabel').hidden = data.state !== 'review';
                el('enSummary').textContent = [data.brand_name, data.model].filter(Boolean).join(' · ');
                el('enFormRef').value = data.order_code || '';
                el('enInfo').textContent = data.message || '';
                el('enTitle').textContent = data.state === 'review' ? '请核对后再建档' : '发现新物料';
                pushRecord(data.brand_name, data.model || data.reference, '待确认');
                checking = false;
                message('型号已重新核对', 'ok');
            } else {
                renderResult(data, prefillName);
            }
            lock(false);
            el('enWh').disabled = ['new','review'].includes(data.state);
        } catch (error) {
            if (token === version) {
                fail(error);
                el('enRecovery').hidden = false;
                el('enRecoverManual').hidden = edit;
            }
        }
    }

    el('enSpec').oninput = () => {
        if (!current || writing) return;
        clearTimeout(editTimer);
        version++;
        checking = true;
        el('enRecovery').hidden = true;
        el('enReview').checked = false;
        el('enSave').disabled = true;
        const model = value('enSpec');
        if (!model) { message('请输入完整型号','bad'); return; }
        message('正在重新查重…');
        const params = { code:current.code || '', brand:current.brand_code || current.brand_name || '',
            reference:current.order_code || '', model };
        editTimer = setTimeout(() => query(params, '', true), 450);
    };
    el('enMore').onclick = () => {
        el('enDetails').hidden = !el('enDetails').hidden;
        if (options.can_write && current?.code && !current.candidate_only) el('enForm').hidden = el('enDetails').hidden;
    };
    el('enContinuous').onchange = () => {
        if (['new','review'].includes(current?.state)) {
            el('enSave').textContent = el('enContinuous').checked ? '保存并继续扫码' : '确认建档';
        }
    };
    async function upload() {
        const image = pendingImage;
        if (!image) return;
        lock(true);
        try {
            const form = new FormData();
            form.append('material_id', String(image.id));
            form.append('image',image.photo);
            await api.post('/mobile/api/material_archive/upload',form);
            pendingImage = null;
            el('enUpload').hidden = true;
            el('enScanActions').hidden = false;
            message('物料 ' + image.code + ' 图片已上传','ok');
        } catch (_) {
            message('物料 ' + image.code + ' 已建档，产品图片上传失败','bad');
            el('enUpload').hidden = false;
        } finally { lock(false); }
    }
    el('enRetryUpload').onclick = upload;
    el('enLater').onclick = () => {
        message('物料 ' + pendingImage.code + ' 已建档，可稍后补图','ok');
        pendingImage = null;
        el('enUpload').hidden = true;
        el('enScanActions').hidden = false;
    };
    async function saveForm() {
        if (!current || writing || checking || pendingImage) return;
        const wh = value('enWh');
        let payload;
        if (current.state === 'existing' && current.bound) {
            if (!await WMS.confirm('确认解除此条码绑定？物料和库存不变。')) return;
            payload = {
                action: 'unbind', warehouse: wh,
                code: current.code || value('enCode'),
                reference: current.reference || '',
                material_id: current.items[0].id,
            };
        } else if (current.state === 'existing') {
            if (current.candidate_only && !el('enVerified').checked) return;
            const qty = value('enQty') ? Number(value('enQty')) : null;
            payload = {
                action: 'bind', reviewed: el('enVerified').checked,
                warehouse: wh,
                code: current.code || value('enCode'),
                brand: current.brand_code || current.brand_name || '',
                reference: current.order_code || '',
                model: current.model || '',
                material_id: current.items[0].id,
                quantity: qty,
                source: currentSource,
            };
        } else {
            if (!value('enName') || !value('enCategory') || !value('enUnit')) {
                message('请填写物料名称并选择物料分类和计量单位', 'bad');
                return;
            }
            if (current.state === 'review' && !el('enReview').checked) {
                message('请先勾选已人工核对确认', 'bad');
                return;
            }
            const qty = value('enQty') ? Number(value('enQty')) : null;
            payload = {
                action: 'create',
                warehouse: wh,
                code: current.code || '',
                brand: current.brand_code || current.brand_name || '',
                reference: current.order_code || (current.brand_code === "schneider" ? current.reference : "") || '',
                model: value('enSpec'),
                name: value('enName'),
                spec: value('enSpec'),
                category_id: Number(value('enCategory')),
                unit_id: Number(value('enUnit')),
                supplier_id: value('enSupplier') ? Number(value('enSupplier')) : null,
                storage_location: value('enPlace'),
                remark: value('enNote'),
                quantity: qty,
                reviewed: Boolean(el('enReview').checked),
                source: currentSource,
            };
        }


        lock(true);
        try {
            const photo = el('enPhoto').files[0];
            const data = await submit(payload);
            const code = data.code || current.items?.[0]?.code || '';
            if (payload.action === 'create' || payload.action === 'bind') {
                pushRecord(data.brand || current.brand_name, code, payload.action === 'create' ? '新增' : '已有');
            }
            if (payload.action === 'create' && photo && data.id) pendingImage = {photo, id:data.id,code};
            const estimate = value('enPredictedCode');
            const savedText = payload.action === 'create' && estimate && estimate !== code
                ? '已建档，预计编码已变更，实际编码 ' + code : data.message + ' ' + code;
            message(savedText, 'ok');
            beep('ok');
            const again = el('enContinuous').checked && payload.action !== 'unbind';
            reset();
            activeRecord = -1;
            if (pendingImage) await upload();
            if (!pendingImage && again) {
                next(true);
                message(savedText + (source === 'album' ? ' · 可继续选择图片' : ''),'ok');
            } else if (!pendingImage && source === 'reader') {
                fresh(); showReader();
            } else el('enFind').reset();
        } catch (error) {
            fail(error);
        } finally { lock(false); }
    }

    // 小二维码有密集的横、纵明暗变化。只放大少数候选区，不把整张照片放大八倍。
    function smallRegions(ctx, w, h) {
        const pixels = ctx.getImageData(0,0,w,h).data;
        const cells = [];
        for (let y=24; y<h-24; y+=16) for (let x=24; x<w-24; x+=16) {
            let across=0, down=0;
            for (let j=y-24; j<y+24; j+=2) for (let i=x-24; i<x+24; i+=2) {
                const p = (j*w+i)*4+1;
                if (Math.abs(pixels[p]-pixels[p+4])>54) across++;
                if (Math.abs(pixels[p]-pixels[p+4*w])>54) down++;
            }
            const score = Math.min(across,down);
            if (score >= 44) cells.push({x,y,score});
        }
        const chosen = [];
        for (const cell of cells.sort((a,b)=>b.score-a.score)) {
            if (chosen.every(c=>Math.hypot(c.x-cell.x,c.y-cell.y)>56)) chosen.push(cell);
            if (chosen.length===5) break;
        }
        return chosen;
    }

    // 优先用支持多码的浏览器接口，再用已有 ZXing 做重叠分区复核。
    async function decode(frame, photo = false) {
        const hits = new Set();
        const w = frame.videoWidth || frame.width, h = frame.videoHeight || frame.height;
        if (!w || !h) return [];
        if (window.BarcodeDetector) {
            try {
                for (const hit of await new BarcodeDetector().detect(frame)) {
                    if (hit.rawValue) hits.add(hit.rawValue);
                }
            } catch (_) { /* 部分浏览器未实现对应码制，继续本地解码 */ }
        }
        const canvas = document.createElement('canvas');
        const ctx = canvas.getContext('2d', {willReadFrequently:true});
        const reader = new ZXing.MultiFormatReader();
        const formats = ['QR_CODE','DATA_MATRIX','CODE_128','ITF','EAN_13','UPC_A','EAN_8','CODE_39'];
        reader.setHints(new Map([[ZXing.DecodeHintType.POSSIBLE_FORMATS, formats.map(f => ZXing.BarcodeFormat[f])]]));
        const regions = [[0,0,1]];
        if (photo || !window.BarcodeDetector) {
            for (const x of [0,0.4]) for (const y of [0,0.4]) regions.push([x,y,0.6]);
            if (w > h) regions.push([0,0,0.6,1],[0.4,0,0.6,1]);
            else regions.push([0,0,1,0.6],[0,0.4,1,0.6]);
        }
        if (photo) {
            regions.push([0.25,0.25,0.5]);
            for (const x of [0,0.33,0.66]) for (const y of [0,0.33,0.66]) regions.push([x,y,0.34]);
        }
        const tiny = [];
        for (const [x,y,k,ky=k] of regions) {
            const scale = Math.min(k < 1 && photo ? (k < 0.4 ? 3 : 1.6) : 1, (photo ? 2048 : 1152) / (Math.max(w*k,h*ky)));
            canvas.width = Math.round(w*k*scale);
            canvas.height = Math.round(h*ky*scale);
            ctx.drawImage(frame, x*w, y*h, k*w, ky*h, 0, 0, canvas.width, canvas.height);
            if (photo && k===1 && ky===1 && Math.min(w,h)>=256) {
                for (const cell of smallRegions(ctx,canvas.width,canvas.height)) {
                    tiny.push([Math.round(cell.x/scale),Math.round(cell.y/scale)]);
                }
            }
            const source = new ZXing.HTMLCanvasElementLuminanceSource(canvas);
            const binary = new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(source));
            try {
                const raw = reader.decodeWithState(binary).getText();
                if (raw) hits.add(raw);
            } catch (_) { /* 当前分区没有可解码的条码 */ }
            if (photo) await new Promise(done => setTimeout(done,0));
        }
        for (const [cx,cy] of tiny) {
            for (const size of [96,112]) {
                canvas.width = canvas.height = size*8;
                ctx.drawImage(frame, cx-size/2, cy-size/2, size, size, 0,0,canvas.width,canvas.height);
                const gray = new ZXing.HTMLCanvasElementLuminanceSource(canvas);
                try {
                    const raw = new ZXing.QRCodeReader().decode(new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(gray))).getText();
                    if (raw) { hits.add(raw); break; }
                } catch (_) { /* 不推测模糊码 */ }
            }
            await new Promise(done=>setTimeout(done,0));
        }
        return Array.from(hits);
    }
    function useCode(text) {
        el('enChoices').hidden = true;
        currentSource = '条码';
        el('enCode').value = text;
        query({code:text});
    }
    function offer(codes) {
        if (codes.length === 1) return useCode(codes[0]);
        const box = el('enChoices');
        box.replaceChildren(node('p','请选择产品条码，勿选序列号或批次码'));
        for (const code of codes) {
            const btn = node('button',code);
            btn.type = 'button';
            btn.onclick = () => useCode(code);
            box.append(btn);
        }
        box.hidden = false;
    }
    function recover(text) {
        stop();
        message(text, 'bad');
        el('enRecovery').hidden = false;
        el('enRecoverManual').hidden = false;
    }
    async function start(previous = '') {
        if (streamActive || !value('enWh')) return;
        fresh();
        source = 'camera';
        const token = version;
        streamActive = true;
        try {
            const stream = await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'},
                width:{ideal:1920},height:{ideal:1080}},audio:false});
            if (token !== version || !streamActive) { stream.getTracks().forEach(t=>t.stop()); return; }
            reader = stream;
            const video = el('enVideo');
            video.srcObject = stream;
            el('capture').hidden = false;
            await video.play();
            let misses = 0;
            while (streamActive && token === version) {
                const codes = await decode(video);
                if (!streamActive || token !== version) return;
                if (!codes.length) {
                    if (++misses >= 3) previous = '';
                    if (misses === 12) message('请靠近条码、避开反光，或拍摄完整标签');
                } else if (codes.length !== 1 || codes[0] !== previous) {
                    stop(); offer(codes); return;
                } else {
                    misses = 0;
                    message('请移开上一个条码，或关闭相机后再扫');
                }
                await new Promise(done=>setTimeout(done,200));
            }
        } catch (_) {
            if (token === version) recover('请检查相机权限，或使用相册识码');
        }
    }
    el('enCamera').onclick = () => start();
    el('enClose').onclick = () => { version++; stop(); message(''); };
    window.addEventListener('pagehide', stop);
    el('enAlbum').onchange = async event => {
        const file = event.target.files[0];
        event.target.value = '';
        if (!file || writing) return;
        stop(); fresh(); source = 'album';
        const token = version;
        const url = URL.createObjectURL(file);
        try {
            const image = new Image();
            image.src = url;
            message('正在识别图片…');
            await image.decode();
            const hits = await decode(image,true);
            if (token !== version) return;
            if (hits.length) { message(''); offer(hits); }
            else recover('图片中未识别到清晰条码，请靠近拍摄或补充资料');
        } catch (_) {
            if (token === version) recover('图片读取失败，请重新选择或拍摄标签');
        } finally { URL.revokeObjectURL(url); }
    };
    el('enOCR').onchange = async event => {
        const file = event.target.files[0];
        event.target.value = '';
        if (!file || writing) return;
        if (!await WMS.confirm('只将原厂外包装标签照片交给系统识图服务，确认图片不含内部价格、库存或客户信息？')) return;
        stop();
        reset();
        clearOcrPreview();
        if (activeRecord < 0) { source = 'label'; el('enFind').reset(); }
        el('enScanActions').hidden = true;
        ocrImageUrl = URL.createObjectURL(file);
        const form = new FormData();
        form.append('image', file);
        lock(true);
        message('正在 AI 识别产品标签…');
        try {
            const data = await api.post(base + 'ocr', form);
            el('enOcrImg').src = ocrImageUrl;
            el('enOcrOrder').parentElement.hidden = data.brand_code === 'baosheng';
            el('enOcrBrand').value = data.brand || '';
            el('enOcrName').value = data.name || '';
            el('enOcrOrder').value = data.order_code || '';
            el('enOcrModel').value = data.model || '';
            const lowSet = new Set(data.low_confidence_fields || []);
            el('enOcrBrand').classList.toggle('low-conf', lowSet.has('brand'));
            el('enOcrName').classList.toggle('low-conf', lowSet.has('name'));
            el('enOcrOrder').classList.toggle('low-conf', lowSet.has('order_code'));
            el('enOcrModel').classList.toggle('low-conf', lowSet.has('model'));
            const warns = [];
            if (lowSet.size) warns.push('低可信度字段：' + Array.from(lowSet).join('、'));
            if (data.confusable_warnings && data.confusable_warnings.length) warns.push(data.confusable_warnings.join('；'));
            el('enOcrWarnings').textContent = warns.join(' ｜ ') || '请对照上方标签原图人工确认后再查重。';
            el('enOcrPreview').hidden = false;
            message('识别完成，请人工核对标签信息后点击「确认核对并执行查重」', 'ok');
        } catch (error) {
            clearOcrPreview();
            el('enScanActions').hidden = false;
            recover(error.message || '标签识别失败，请补充产品资料');
        } finally {
            lock(false);
        }
    };

    el('enOcrConfirm').onclick = async () => {
        const brandVal = value('enOcrBrand');
        const orderVal = value('enOcrOrder');
        const modelVal = value('enOcrModel');
        const nameVal = value('enOcrName');
        if (!brandVal) { message('请补充产品品牌','bad'); return; }
        if (!orderVal && !modelVal) {
            message('请至少确认填写订货号或完整型号', 'bad');
            return;
        }
        currentSource = 'AI';
        el('enBrandSelect').value = brandVal;
        el('enReference').value = orderVal;
        el('enModelInput').value = modelVal;
        clearOcrPreview();
        await query({ code: value('enCode'), brand: brandVal, reference: orderVal, model: modelVal }, nameVal);
    };
    el('enOcrCancel').onclick = () => { fresh(); message('已取消标签识别'); };


    function showReader(manual = false) {
        stop();
        version++;
        el('enFind').hidden = false;
        el('enFind').classList.toggle('wire-spec', manual && current?.brand_code === 'baosheng');
        el('enManual').hidden = !manual;
        el('enRecovery').hidden = true;
        el('enResult').hidden = true;
        el('enScanActions').hidden = false;
        if (manual && current) {
            el('enBrandSelect').value = current.brand_code || '';
            el('enModelInput').value = current.model || '';
            el('enReference').value = current.order_code || '';
        }
        el(manual ? 'enModelInput' : 'enCode').focus();
    }
    el('enReader').onclick = () => { stop(); fresh(); source='reader'; showReader(); };
    el('enManualToggle').onclick = () => showReader(el('enManual').hidden);
    el('enReconnect').onclick = () => {
        if (!options) return loadOptions();
        if (retryQuery) return retryQuery();
        if (source === 'album') el('enAlbum').click();
        else start();
    };
    el('enRecoverManual').onclick = el('enFillManual').onclick = el('enUnknownBrand').onclick = () => showReader(true);
    el('enUnknownOcr').onclick = () => el('enOCR').click();
    el('enFind').onsubmit = e => {
        e.preventDefault();
        if (writing) return;
        stop();
        const manual = !el('enManual').hidden;
        if (!manual && !value('enCode')) return;
        if (manual && !value('enBrandSelect') && (value('enReference') || value('enModelInput'))) {
            message('补充资料时请选择产品品牌','bad'); return;
        }
        currentSource = manual ? '人工' : '条码';
        query({ code:value('enCode'), ...(manual ? {brand:value('enBrandSelect'),
            reference:value('enReference'),model:value('enModelInput')} : {}) });
    };
    el('enCheck').onclick = () => el('enFind').requestSubmit();
    el('enSubmitPending').onclick = async () => {
        if (!current || writing) return;
        lock(true);
        try {
            const data = await submit({
                warehouse: value('enWh'),
                action: 'report_pending',
                code: current.code || value('enCode'),
                brand: current.brand_code || current.brand_name || value('enBrandSelect'),
                reference: current.reference || value('enReference'),
                model: current.model || value('enModelInput'),
                remark: current.message || '',
                source: currentSource,
            });
            message(data.message, 'ok');
            fresh();
        } catch (error) {
            fail(error);
        } finally {
            lock(false);
        }
    };


    el('enForm').onsubmit = e => { e.preventDefault(); saveForm(); };
    el('enCategory').onchange = () => refreshPredictedCode(value('enCategory'));
    const whKey = () => 'enrollment.warehouse.' + options.user_id;
    el('enWh').onchange = () => {
        stop();
        try { sessionStorage.setItem(whKey(),value('enWh')); } catch (_) {}
        if (lastLookup && current) {
            el('enResult').hidden = true;
            query(lastLookup);
        } else { fresh(); message(''); }
    };
    el('enNext').onclick = () => {
        if (writing) return;
        if (['new','review'].includes(current?.state)) {
            if (options.can_write) pushRecord(current.brand_name,current.model || current.reference,'已取消');
            fresh(); message(''); return;
        }
        message('');
        next();
    };
    el('enReload').onclick = async () => {
        const list = el('enRows');
        list.replaceChildren();
        el('enBatch').hidden = true;
        try {
            const data = await api.get(base + 'history');
            for (const row of data.rows) {
                const block = node('div', '');
                block.className = 'part';
                block.append(
                    node('strong', `${row.code} · ${row.name}`),
                    node('p', `${row.spec || '空型号'} · ${{ unique: '唯一匹配', duplicate: '重复档案', unknown: '无法识别', review: '待核对' }[row.state] || row.state}`)
                );
                if (row.state === 'unique') {
                    for (const code of row.pending) {
                        const cb = document.createElement('input');
                        cb.type = 'checkbox';
                        cb.value = JSON.stringify([row.id, row.reference, code]);
                        const label = node('label', ` ${row.reference} · ${code}`);
                        label.prepend(cb);
                        block.append(label);
                    }
                }
                list.append(block);
            }
            el('enBatch').hidden = false;
        } catch (error) {
            fail(error);
        }
    };

    el('enBatch').onclick = async () => {
        const selections = Array.from(el('enRows').querySelectorAll(':checked'), c => JSON.parse(c.value));
        if (!selections.length || writing || !await WMS.confirm(`核对无误，确认绑定 ${selections.length} 个条码？`)) return;
        lock(true);
        try {
            const data = await submit({ action: 'batch', selections });
            fresh();
            message(data.message, 'ok');
            el('enRows').replaceChildren();
            el('enBatch').hidden = true;
        } catch (error) {
            fail(error);
        } finally {
            lock(false);
        }
    };

    stats();
    function loadOptions() {
    el('enScanActions').hidden = true;
    api.get(base + 'options').then(data => {
        options = data;
        for (const [key, id] of [['warehouses', 'enWh'], ['categories', 'enCategory'], ['units', 'enUnit'], ['suppliers', 'enSupplier']]) {
            const field = el(id);
            if (id !== 'enWh') field.add(new Option('请选择', ''));
            for (const row of data[key] || []) {
                const label = (id === 'enCategory' && row.code) ? `${row.code} ${row.name}` : row.name;
                field.add(new Option(label, id === 'enWh' ? row.code : row.id || row.code));
            }
        }
        const choices = data.warehouses || [];
        let preferred;
        try { preferred = sessionStorage.getItem(whKey()); } catch (_) {}
        const warehouse = choices.find(w=>w.code===preferred) || choices.find(w=>w.is_default) || (choices.length===1 && choices[0]);
        if (!warehouse) el('enWh').add(new Option('请选择仓库','',true,true),0);
        else el('enWh').value = warehouse.code;
        if (!warehouse) el('enWh').options[0].disabled = true;
        el('enRecovery').hidden = true;
        el('enScanActions').hidden = !warehouse;
        const brandSel = el('enBrandSelect');
        for (const b of data.brands || []) {
            brandSel.add(new Option(`${b.name}${b.english_name ? ' (' + b.english_name + ')' : ''}`, b.code));
        }
        el('enManage').hidden = el('enLegacy').hidden = el('enOCRLabel').hidden = !data.can_write;
        message(!warehouse ? '请选择仓库' : data.can_write ? '' : '当前账号仅可查询');
    }).catch(error => { fail(error); el('enRecovery').hidden=false; el('enRecoverManual').hidden=true; });
    }
    loadOptions();
})();
