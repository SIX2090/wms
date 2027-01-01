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
    let fromCamera = false;
    let writing = false;
    let version = 0;
    let lastScanCode = '';
    let lastScanTs = 0;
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
        for (const id of ['enSave', 'enAgain', 'enBatch', 'enCamera', 'enCheck', 'enSubmitPending']) {
            if (el(id)) el(id).disabled = busy;
        }
    }

    function stats() {
        const box = el('enStats');
        box.replaceChildren();
        const buckets = [
            ['本次扫描', records.length],
            ['新增物料', records.filter(r => r.bucket === '新增').length],
            ['已有物料', records.filter(r => r.bucket === '已有').length],
            ['重复档案', records.filter(r => r.bucket === '重复').length],
            ['待确认', records.filter(r => r.bucket === '待确认').length],
            ['无法识别', records.filter(r => r.bucket === '无法识别').length],
        ];
        for (const [label, count] of buckets) {
            const cell = node('div', '');
            cell.append(node('b', String(count)), node('span', label));
            box.append(cell);
        }
        const list = el('enRecords');
        list.replaceChildren();
        for (const row of records.slice().reverse().slice(0, 30)) {
            const item = node('div', '');
            item.className = 'part';
            item.textContent = `${row.time} · ${row.brand || '未知品牌'} · ${row.key} · ${row.bucket}`;
            list.append(item);
        }
    }

    function pushRecord(brand, key, bucket) {
        const now = new Date();
        const hh = String(now.getHours()).padStart(2, '0');
        const mm = String(now.getMinutes()).padStart(2, '0');
        const ss = String(now.getSeconds()).padStart(2, '0');
        records.push({ time: `${hh}:${mm}:${ss}`, brand, key, bucket });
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

    function stop() {
        streamActive = false;
        if (reader) {
            try { reader.reset(); } catch (_) {}
            reader = null;
        }
        el('capture').hidden = true;
    }

    function next() {
        reset();
        el('enCode').value = '';
        el('enReference').value = '';
        el('enModelInput').value = '';
        if (el('enContinuous').checked && fromCamera) {
            start();
        } else {
            el('enCode').focus();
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
        el('enResult').hidden = false;
        el('enForm').hidden = true;
        el('enIncompleteActions').hidden = true;
        el('enUnknownActions').hidden = true;
        el('enMissingBox').hidden = true;
        renderItems(data.items);

        const titles = {
            new: '🆕 发现新物料',
            review: '⚠️ 发现相似档案或歧义品牌',
            existing: '✅ 该物料已建档',
            duplicate: '⚠️ 发现重复物料',
            inactive: '⚠️ 该物料已停用',
            incomplete: '⚠️ 产品资料需要确认',
            unknown: '❓ 未查询到可靠产品资料',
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
        el('enInfo').textContent = (parts.join(' · ') ? parts.join(' · ') + ' — ' : '') + (data.message || '');

        const canWrite = Boolean(options && options.can_write);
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
            message(data.message || '关键参数不完整，暂不能建档', 'bad');
            beep('warn');
            pushRecord(data.brand_name, data.model || data.reference || data.code, '待确认');
            return;
        }

        if (data.state === 'unknown') {
            el('enUnknownActions').hidden = false;
            el('enUnknownOcr').hidden = !canWrite;
            message(data.message || '未查询到可靠产品资料', 'bad');
            beep('err');
            pushRecord('', data.code || value('enCode') || value('enModelInput') || value('enReference'), '无法识别');
            return;
        }

        if (data.state === 'duplicate' || data.state === 'inactive') {
            message(data.message, 'bad');
            beep('err');
            pushRecord(data.brand_name, data.reference || data.code, data.state === 'duplicate' ? '重复' : '待确认');
            return;
        }

        if (data.state === 'existing') {
            message(data.message, 'ok');
            beep('ok');
            pushRecord(data.brand_name, data.reference || data.code, '已有');
            if (canWrite && data.code) {
                el('enForm').hidden = false;
                el('enFields').hidden = true;
                el('enPack').hidden = Boolean(data.bound);
                el('enAgain').hidden = true;
                el('enSave').textContent = data.bound ? '解除此条码绑定' : '绑定原厂条码';
            }
            return;
        }

        // new / review
        const isReview = data.state === 'review';
        message(data.message, isReview ? 'bad' : 'ok');
        beep(isReview ? 'warn' : 'ok');
        if (canWrite) {
            el('enForm').hidden = false;
            el('enFields').hidden = false;
            el('enFormBrand').value = data.brand_name || '';
            el('enFormRef').value = data.order_code || data.reference || '';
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
            el('enAgain').hidden = false;
            el('enSave').textContent = '确认保存';
            const bindHint = data.candidate_only ? ' · 候选条码暂不自动绑定' : '';
            el('enBrandNotice').textContent = `品牌：${data.brand_name || '待确认'} · 编码按所选分类自动生成 · 初始库存为零${bindHint}`;
        }
    }

    async function refreshPredictedCode(catId) {
        if (!catId) {
            el('enPredictedCode').value = '';
            return;
        }
        try {
            const resp = await api.get(base + 'next-code?category_id=' + encodeURIComponent(catId));
            el('enPredictedCode').value = resp.predicted_code || '';
        } catch (_) {
            el('enPredictedCode').value = '';
        }
    }

    async function query(params, prefillName) {
        const wh = value('enWh');
        if (!wh) {
            message('请先选择仓库', 'bad');
            return;
        }
        const token = ++version;
        message('正在查重与识别…');
        try {
            const qs = new URLSearchParams(Object.assign({ warehouse: wh }, params));
            const data = await api.get(base + 'lookup?' + qs.toString());
            if (token !== version) return;
            renderResult(data, prefillName);
        } catch (error) {
            if (token === version) fail(error);
        }
    }

    async function saveForm(continueAfter) {
        if (!current || writing) return;
        const wh = value('enWh');
        let payload;
        if (current.state === 'existing' && current.bound) {
            if (!await WMS.confirm('确认解除该原厂条码与物料档案的绑定？')) return;
            payload = {
                action: 'unbind',
                code: current.code || value('enCode'),
                reference: current.reference || '',
                material_id: current.items[0].id,
            };
        } else if (current.state === 'existing') {
            const qty = value('enQty') ? Number(value('enQty')) : null;
            payload = {
                action: 'bind',
                warehouse: wh,
                code: current.code || value('enCode'),
                brand: current.brand_code || current.brand_name || '',
                reference: current.reference || '',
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
                reference: current.order_code || current.reference || '',
                model: current.model || value('enSpec'),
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
            const data = await submit(payload);
            const photo = el('enPhoto').files && el('enPhoto').files[0];
            if (payload.action === 'create' && photo && data.id) {
                const form = new FormData();
                form.append('material_id', String(data.id));
                form.append('image', photo);
                try { await api.post('/mobile/api/material_archive/upload', form); } catch (_) {}
            }
            if (payload.action === 'create') {
                pushRecord(data.brand || current.brand_name, `${data.code} (${data.reference})`, '新增');
            }
            message(data.message + (data.code ? ' · 编码 ' + data.code : ''), 'ok');
            beep('ok');
            if (continueAfter || el('enContinuous').checked) {
                next();
            } else {
                reset();
            }
        } catch (error) {
            fail(error);
        } finally {
            lock(false);
        }
    }

    function start() {
        if (streamActive) return;
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            message('请使用 HTTPS，或从相册选择条码图片', 'bad');
            return;
        }
        reset();
        fromCamera = true;
        streamActive = true;
        reader = new ZXing.BrowserMultiFormatReader();
        el('capture').hidden = false;
        reader.decodeFromVideoDevice(undefined, el('enVideo'), result => {
            if (!streamActive || !result) return;
            const text = result.getText();
            const now = Date.now();
            if (text === lastScanCode && now - lastScanTs < 3000) return;
            lastScanCode = text;
            lastScanTs = now;
            stop();
            currentSource = '条码';
            el('enCode').value = text;
            query({ code: text });
        }).catch(() => {
            stop();
            message('相机无法打开，请检查权限或选择相册图片', 'bad');
        });
    }

    el('enCamera').onclick = start;
    el('enClose').onclick = stop;
    window.addEventListener('pagehide', stop);

    el('enAlbum').onchange = async event => {
        const file = event.target.files[0];
        if (!file) return;
        stop();
        reset();
        fromCamera = false;
        const url = URL.createObjectURL(file);
        const token = version;
        try {
            const result = await new ZXing.BrowserMultiFormatReader().decodeFromImageUrl(url);
            if (token === version) {
                currentSource = '条码';
                el('enCode').value = result.getText();
                await query({ code: result.getText() });
            }
        } catch (_) {
            if (token === version) message('未识别到商品条码，请拍摄产品标签或手工输入', 'bad');
        } finally {
            URL.revokeObjectURL(url);
            event.target.value = '';
        }
    };

    el('enOCR').onchange = async event => {
        const file = event.target.files[0];
        event.target.value = '';
        if (!file || writing) return;
        if (!await WMS.confirm('只将原厂外包装标签照片交给系统识图服务，确认图片不含内部价格、库存或客户信息？')) return;
        stop();
        reset();
        clearOcrPreview();
        fromCamera = false;
        ocrImageUrl = URL.createObjectURL(file);
        const form = new FormData();
        form.append('image', file);
        lock(true);
        message('正在 AI 识别产品标签…');
        try {
            const data = await api.post(base + 'ocr', form);
            el('enOcrImg').src = ocrImageUrl;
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
            fail(error);
        } finally {
            lock(false);
        }
    };

    el('enOcrConfirm').onclick = async () => {
        const brandVal = value('enOcrBrand');
        const orderVal = value('enOcrOrder');
        const modelVal = value('enOcrModel');
        const nameVal = value('enOcrName');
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
    el('enOcrCancel').onclick = () => { clearOcrPreview(); message('已取消标签识别'); };

    el('enFind').onsubmit = e => {
        e.preventDefault();
        stop();
        fromCamera = false;
        currentSource = value('enCode') ? '条码' : '人工';
        query({
            code: value('enCode'),
            brand: value('enBrandSelect'),
            reference: value('enReference'),
            model: value('enModelInput'),
        });
    };

    el('enCheck').onclick = () => {
        stop();
        fromCamera = false;
        currentSource = '人工';
        query({
            code: value('enCode'),
            brand: value('enBrandSelect'),
            reference: value('enReference'),
            model: value('enModelInput'),
        });
    };

    el('enFillManual').onclick = () => {
        if (current) {
            if (current.brand_code) el('enBrandSelect').value = current.brand_code;
            if (current.model) el('enModelInput').value = current.model;
            el('enModelInput').focus();
            message('请补全极数、额定电流、脱扣曲线等完整参数后再次点击「查重」');
        }
    };

    el('enUnknownBrand').onclick = () => {
        el('enBrandSelect').focus();
        message('请选择标准品牌并输入订货号或完整型号后点击「查重」');
    };
    el('enUnknownOcr').onclick = () => { el('enOCR').click(); };

    el('enSubmitPending').onclick = async () => {
        if (!current || writing) return;
        lock(true);
        try {
            const data = await submit({
                action: 'report_pending',
                code: current.code || value('enCode'),
                brand: current.brand_code || current.brand_name || value('enBrandSelect'),
                reference: current.reference || value('enReference'),
                model: current.model || value('enModelInput'),
                remark: current.message || '',
                source: currentSource,
            });
            message(data.message, 'ok');
            reset();
        } catch (error) {
            fail(error);
        } finally {
            lock(false);
        }
    };

    el('enForm').onsubmit = e => { e.preventDefault(); saveForm(false); };
    el('enAgain').onclick = () => saveForm(true);
    el('enCategory').onchange = () => refreshPredictedCode(value('enCategory'));
    el('enWh').onchange = () => { stop(); reset(); message('已切换仓库，请重新扫码'); };
    el('enNext').onclick = () => { message('等待下一次扫码'); next(); };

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
            reset();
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
    api.get(base + 'options').then(data => {
        options = data;
        for (const [key, id] of [['warehouses', 'enWh'], ['categories', 'enCategory'], ['units', 'enUnit'], ['suppliers', 'enSupplier']]) {
            const field = el(id);
            if (id !== 'enWh') field.add(new Option('请选择', ''));
            for (const row of data[key] || []) {
                const label = (id === 'enCategory' && row.code) ? `${row.code} ${row.name}` : row.name;
                field.add(new Option(label, row.id || row.code));
            }
        }
        const brandSel = el('enBrandSelect');
        for (const b of data.brands || []) {
            brandSel.add(new Option(`${b.name}${b.english_name ? ' (' + b.english_name + ')' : ''}`, b.code));
        }
        el('enLegacy').hidden = el('enOCRLabel').hidden = !data.can_write;
        message(data.can_write ? '等待扫码 · 全品牌统一入口，保存前自动查重' : '当前为只读查询模式');
    }).catch(fail);
})();
