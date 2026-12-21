(function() {
    const formatPanel = document.getElementById('fmtToolbar');
    if (formatPanel && typeof window.matchMedia === 'function') {
        const compactEditor = window.matchMedia('(max-width: 1440px), (max-height: 680px)');
        function syncEditorTools() {
            formatPanel.open = !compactEditor.matches;
        }
        compactEditor.addEventListener('change', syncEditorTools);
        syncEditorTools();
    }

    const PREFIX = window.__PRINT_EDITOR_CONFIG__.prefix;
    const TEMPLATE_ID = window.__PRINT_EDITOR_CONFIG__.templateId;
    const BASE_URL = '/' + PREFIX + '_print_template/' + TEMPLATE_ID + '/grid';
    const PREVIEW_URL = '/' + PREFIX + '_print_template/' + TEMPLATE_ID + '/preview_data';

    const FIELD_CATALOG = window.__PRINT_EDITOR_CONFIG__.fields || [];
    const FIELD_LABELS = new Map(FIELD_CATALOG.map(field => [field.value, field.label]));

    /* ================================================================
     * 数据模型驱动引擎（PRINT-TEMPLATE-F06 v2）
     * cell = { t:文本, s:样式(后端键), rs, cs, cov:[r,c]|null }
     * 每个工作表：{ name, S, orig, undo, redo }
     * S = { cols:[{wu:Excel列宽单位}], rows:[{hu:行高磅值, cells:[cell]}] }
     * ================================================================ */
    let sheets = [];
    let activeIdx = 0;
    let S = null;                 // 当前工作表 state（引用 sheets[activeIdx].S）
    let undoStack = [], redoStack = [];
    let selA = null, selF = null; // 选区锚点/焦点 {r,c}（0 基）
    let selecting = false, editCtx = null, editSnapshot = null;
    let clip = null;              // 内部剪贴板
    const CLIPBOARD_TYPE = 'application/x-wms-template-grid';
    const clipboardSession = window.crypto?.randomUUID?.() || Date.now() + '-' + Math.random();
    let clipboardSequence = 0;
    let previewCtx = null, previewTarget = '';
    let saveInFlight = false;
    let currentRevision = '';
    let painterStyle = null, painterSticky = false;
    let resizeState = null;
    const pageCfg = { size: 'A4', orient: 'portrait', w: 210, h: 297, mt: 12, mb: 12, ml: 12, mr: 12, scale: 100 };
    const PAPER = { A4: [210, 297], A5: [148, 210], B5: [182, 257] };
    const CUSTOM_PRESETS = {
        label_40x20: { dims: [40, 20], margin: 0, label: '标签纸 40×20mm' },
        label_60x40: { dims: [60, 40], margin: 0, label: '标签纸 60×40mm' },
        label_90x50: { dims: [90, 50], margin: 0, label: '标签纸 90×50mm' },
        label_100x50: { dims: [100, 50], margin: 0, label: '标签纸 100×50mm' },
        label_100x150: { dims: [100, 150], margin: 0, label: '箱贴 100×150mm' },
        tri_241x140: { dims: [241, 140], margin: 5, label: '三联纸 241×140mm' },
        tri_241x280: { dims: [241, 280], margin: 5, label: '三联纸 241×280mm' },
    };
    let formulaSnap = null;

    const gridTable = document.getElementById('gridTable');
    const keyTrap = document.getElementById('keyTrap');
    const formulaInput = document.getElementById('formulaInput');

    const R = () => S.rows.length, C = () => S.cols.length;
    function eachCell(fn) { for (let r = 0; r < R(); r++) for (let c = 0; c < C(); c++) fn(S.rows[r].cells[c], r, c); }
    function newCell() { return { t: '', s: {}, rs: 1, cs: 1, cov: null }; }
    function colLetter(n) { let s = ''; n++; while (n > 0) { const m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = Math.floor((n - 1) / 26); } return s; }
    function wuToPx(w) { return Math.round(w * 7 + 5); }   // Excel 列宽单位 → px（与预览一致）
    function huToPx(h) { return Math.round(h * 4 / 3); }   // 行高磅值 → px
    function columnWidth(st, column) { return st.cols[column].wu ?? st.defaultWidth ?? 8.43; }
    function escapeHtml(s) { const d = document.createElement('div'); d.textContent = s == null ? '' : String(s); return d.innerHTML; }
    function cellDisplay(text) {
        return text.replace(/\{\{\s*([^{}]+?)\s*\}\}|\{\s*([^{}]+?)\s*\}/g, (token, double, single) => {
            const label = FIELD_LABELS.get('{' + (double || single) + '}');
            return label ? '〈' + label + '〉' : token;
        });
    }
    function cellDisplayHtml(text) {
        const s = text == null ? '' : String(text);
        const re = /\{\{\s*([^{}]+?)\s*\}\}|\{\s*([^{}]+?)\s*\}/g;
        let out = '', last = 0, m;
        while ((m = re.exec(s)) !== null) {
            out += escapeHtml(s.slice(last, m.index));
            last = m.index + m[0].length;
            const label = FIELD_LABELS.get('{' + (m[1] || m[2]) + '}');
            if (label) {
                out += '<span class="ph-pill">〈' + escapeHtml(label) + '〉</span>';
            } else {
                out += escapeHtml(m[0]);
            }
        }
        out += escapeHtml(s.slice(last));
        return out;
    }
    function stableStringify(obj) {
        if (obj === null || typeof obj !== 'object') return JSON.stringify(obj);
        const keys = Object.keys(obj).sort();
        return '{' + keys.map(k => JSON.stringify(k) + ':' + stableStringify(obj[k])).join(',') + '}';
    }
    function styleOf(cell) { return (cell && cell.s) || {}; }

    function toast(msg, type) {
        type = type || 'success';
        const slot = document.getElementById('toastSlot');
        const el = document.createElement('div');
        el.className = 'alert alert-' + (type === 'error' ? 'danger' : type) + ' py-2 px-3 mb-2 shadow-sm';
        el.textContent = String(msg == null ? '' : msg);
        slot.appendChild(el);
        setTimeout(() => el.remove(), 3500);
    }

    /* ==================== 网格 JSON → state ==================== */
    function gridToState(sheet) {
        const merges = sheet.merges || [];
        let R0 = sheet.max_row || 1, C0 = sheet.max_col || 1;
        merges.forEach(m => { R0 = Math.max(R0, m.row + m.rowspan - 1); C0 = Math.max(C0, m.col + m.colspan - 1); });
        (sheet.cells || []).forEach(cl => { R0 = Math.max(R0, cl.row); C0 = Math.max(C0, cl.col); });
        R0 = Math.max(R0, 8); C0 = Math.max(C0, 6);
        const st = { cols: [], rows: [], defaultWidth: sheet.default_col_width || 8.43,
            defaultHeight: sheet.default_row_height || 15 };
        for (let c = 1; c <= C0; c++) st.cols.push({ wu: (sheet.col_widths || {})[String(c)] ?? null });
        for (let r = 1; r <= R0; r++) {
            const row = { hu: (sheet.row_heights || {})[String(r)] || 0, cells: [] };
            for (let c = 1; c <= C0; c++) row.cells.push(newCell());
            st.rows.push(row);
        }
        (sheet.cells || []).forEach(cl => {
            const cell = st.rows[cl.row - 1].cells[cl.col - 1];
            cell.t = cl.value == null ? '' : String(cl.value);
            if (cl.style) cell.s = cl.style;
        });
        merges.forEach(m => {
            const anchor = st.rows[m.row - 1].cells[m.col - 1];
            anchor.rs = m.rowspan; anchor.cs = m.colspan;
            for (let i = 0; i < m.rowspan; i++) for (let j = 0; j < m.colspan; j++) {
                if (i === 0 && j === 0) continue;
                st.rows[m.row - 1 + i].cells[m.col - 1 + j].cov = [m.row - 1, m.col - 1];
            }
        });
        st.page_setup = structuredClone(sheet.page_setup || pageCfg);
        st.print_area = String(sheet.print_area || '').trim();
        return st;
    }

    function parsePrintAreaRect(areaStr) {
        const m = String(areaStr || '').trim().replace(/\$/g, '').match(/^([A-Za-z]+)(\d+):([A-Za-z]+)(\d+)$/);
        if (!m) return null;
        const colToIdx = s => {
            let n = 0;
            const up = s.toUpperCase();
            for (let i = 0; i < up.length; i++) n = n * 26 + (up.charCodeAt(i) - 64);
            return n - 1;
        };
        const c1 = colToIdx(m[1]), r1 = parseInt(m[2], 10) - 1;
        const c2 = colToIdx(m[3]), r2 = parseInt(m[4], 10) - 1;
        if ([c1, r1, c2, r2].some(v => !Number.isFinite(v) || v < 0)) return null;
        return { r1: Math.min(r1, r2), r2: Math.max(r1, r2), c1: Math.min(c1, c2), c2: Math.max(c1, c2) };
    }

    function previewPrintArea(sh) {
        return parsePrintAreaRect(sh && sh.S ? sh.S.print_area : '');
    }

    function updatePrintAreaSummary() {
        const el = document.getElementById('printAreaInfo');
        if (!el) return;
        const pa = S && S.print_area ? S.print_area : '';
        el.textContent = pa || '自动（全部内容）';
    }

    /* ==================== 渲染 ==================== */
    function sanitizeCssColor(value) {
        const text = String(value || '').trim();
        if (/^#[0-9a-fA-F]{3,8}$/.test(text)) return text;
        if (/^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\)$/.test(text)) return text;
        return '';
    }
    function sanitizeFontFamily(value) {
        return String(value || '').replace(/['"\\;<>{}()]/g, '').trim();
    }
    function styleToCssText(style) {
        style = style || {};
        let css = '';
        if (style.bold) css += 'font-weight:700;';
        if (style.italic) css += 'font-style:italic;';
        if (style.underline) css += 'text-decoration:underline;';
        const safeFont = sanitizeFontFamily(style.font_name);
        if (safeFont) css += "font-family:'" + safeFont + "';";
        const fontSize = Number(style.font_size);
        if (Number.isFinite(fontSize) && fontSize > 0 && fontSize <= 200) css += 'font-size:' + fontSize + 'pt;';
        const safeColor = sanitizeCssColor(style.font_color);
        if (safeColor) css += 'color:' + safeColor + ';';
        const safeBg = sanitizeCssColor(style.bg_color);
        if (safeBg) css += 'background:' + safeBg + ';';
        const safeHAlign = { left: 'left', center: 'center', right: 'right', justify: 'justify' }[style.h_align];
        if (safeHAlign) css += 'text-align:' + safeHAlign + ';';
        const safeVAlign = { top: 'top', center: 'middle', middle: 'middle', bottom: 'bottom' }[style.v_align] || 'middle';
        css += 'vertical-align:' + safeVAlign + ';';
        if (style.wrap) css += 'white-space:pre-wrap;';
        const b = style.border || {};
        ['top', 'right', 'bottom', 'left'].forEach(function(e) {
            const v = borderEdgeCss(b[e]);
            if (v) css += 'border-' + e + ':' + v + ';';
        });
        return escapeHtml(css);
    }
    function borderEdgeCss(v) {
        if (!v) return '';
        const w = { hair: '1px', thin: '1px', medium: '2px', thick: '3px', dashed: '1px', dotted: '1px', double: '3px' }[v] || '1px';
        return w + ' ' + (v === 'dashed' ? 'dashed' : v === 'dotted' ? 'dotted' : v === 'double' ? 'double' : 'solid') + ' #334155';
    }

    function render() {
        let html = '<colgroup><col style="width:42px">';
        S.cols.forEach((_, c) => { html += '<col style="width:' + wuToPx(columnWidth(S, c)) + 'px">'; });
        html += '</colgroup><thead><tr><th class="corner" title="全选"></th>';
        S.cols.forEach((_, c) => {
            html += '<th class="colh" data-c="' + c + '" title="点击选中整列，拖动右边界调列宽，双击自适应">' +
                colLetter(c) + '<span class="col-resizer" data-resize-col="' + c + '"></span></th>';
        });
        html += '</tr></thead><tbody>';
        const paRect = parsePrintAreaRect(S.print_area);
        S.rows.forEach((row, r) => {
            html += '<tr' + (row.hu ? ' style="height:' + huToPx(row.hu) + 'px"' : '') + '>';
            html += '<th class="rowh" data-r="' + r + '" title="点击选中整行，拖动下边界调行高">' +
                (r + 1) + '<span class="row-resizer" data-resize-row="' + r + '"></span></th>';
            row.cells.forEach((cell, c) => {
                if (cell.cov) return;
                const span = (cell.rs > 1 ? ' rowspan="' + cell.rs + '"' : '') + (cell.cs > 1 ? ' colspan="' + cell.cs + '"' : '');
                const css = styleToCssText(cell.s);
                let cls = 'cell';
                if (paRect) {
                    const er = r + cell.rs - 1, ec = c + cell.cs - 1;
                    if (er >= paRect.r1 && r <= paRect.r2 && ec >= paRect.c1 && c <= paRect.c2) {
                        if (r === paRect.r1) cls += ' pa-top';
                        if (er === paRect.r2) cls += ' pa-bottom';
                        if (c === paRect.c1) cls += ' pa-left';
                        if (ec === paRect.c2) cls += ' pa-right';
                    }
                }
                html += '<td class="' + cls + '" data-r="' + r + '" data-c="' + c + '"' + span +
                    (css ? ' style="' + css + '"' : '') + '>' + cellDisplayHtml(cell.t) + '</td>';
            });
            html += '</tr>';
        });
        html += '</tbody>';
        gridTable.innerHTML = html;
        document.getElementById('sizeInfo').textContent = R() + ' × ' + C();
        updatePrintAreaSummary();
        renderSelection();
    }

    function expandRectForMerges(rect) {
        if (!rect || !S) return rect;
        const b = { r1: rect.r1, r2: rect.r2, c1: rect.c1, c2: rect.c2 };
        let changed = true;
        while (changed) {
            changed = false;
            for (let r = 0; r < R(); r++) {
                for (let c = 0; c < C(); c++) {
                    const cell = S.rows[r].cells[c];
                    if (cell.cov || (cell.rs === 1 && cell.cs === 1)) continue;
                    const er = r + cell.rs - 1, ec = c + cell.cs - 1;
                    if (er < b.r1 || r > b.r2 || ec < b.c1 || c > b.c2) continue;
                    if (r < b.r1) { b.r1 = r; changed = true; }
                    if (er > b.r2) { b.r2 = er; changed = true; }
                    if (c < b.c1) { b.c1 = c; changed = true; }
                    if (ec > b.c2) { b.c2 = ec; changed = true; }
                }
            }
        }
        return b;
    }
    function resolveAnchorCoord(r, c) {
        if (!S || r < 0 || r >= R() || c < 0 || c >= C()) return { r, c };
        const cell = S.rows[r].cells[c];
        return cell && cell.cov ? { r: cell.cov[0], c: cell.cov[1] } : { r, c };
    }
    function normSel() {
        if (!selA || !selF) return null;
        const raw = { r1: Math.min(selA.r, selF.r), r2: Math.max(selA.r, selF.r), c1: Math.min(selA.c, selF.c), c2: Math.max(selA.c, selF.c) };
        return expandRectForMerges(raw);
    }
    function renderSelection() {
        gridTable.querySelectorAll('td.sel').forEach(td => td.classList.remove('sel'));
        gridTable.querySelectorAll('th.active-hdr').forEach(th => th.classList.remove('active-hdr'));
        const rect = normSel();
        if (rect) {
            gridTable.querySelectorAll('td.cell').forEach(td => {
                const r = +td.dataset.r, c = +td.dataset.c;
                const cell = S.rows[r].cells[c];
                if (r + cell.rs - 1 >= rect.r1 && r <= rect.r2 && c + cell.cs - 1 >= rect.c1 && c <= rect.c2)
                    td.classList.add('sel');
            });
            gridTable.querySelectorAll('th.colh').forEach(th => {
                const c = +th.dataset.c;
                if (c >= rect.c1 && c <= rect.c2) th.classList.add('active-hdr');
            });
            gridTable.querySelectorAll('th.rowh').forEach(th => {
                const r = +th.dataset.r;
                if (r >= rect.r1 && r <= rect.r2) th.classList.add('active-hdr');
            });
        }
        syncToolbar(rect);
    }
    function selectedCells() {
        const rect = normSel(); if (!rect) return [];
        const out = [];
        eachCell((cell, r, c) => {
            if (cell.cov) return;
            if (r + cell.rs - 1 >= rect.r1 && r <= rect.r2 && c + cell.cs - 1 >= rect.c1 && c <= rect.c2) out.push(cell);
        });
        return out;
    }

    /* ==================== 撤销/重做（按工作表） ==================== */
    function pushHistory() {
        if (clip?.cut) clip = null;
        undoStack.push(structuredClone(S));
        if (undoStack.length > 100) undoStack.shift();
        redoStack.length = 0;
        refreshDirty();
    }
    function afterRestore() {
        if (clip?.cut) clip = null;
        Object.assign(pageCfg, S.page_setup || pageCfg);
        applyPageStyle();
        if (selA) {
            selA = { r: Math.min(selA.r, R() - 1), c: Math.min(selA.c, C() - 1) };
            selF = { r: Math.min(selF.r, R() - 1), c: Math.min(selF.c, C() - 1) };
        }
        render();
    }
    function undo() {
        if (editCtx) exitEdit();
        if (!undoStack.length) return;
        redoStack.push(structuredClone(S));
        sheets[activeIdx].S = S = undoStack.pop();
        afterRestore(); refreshDirty();
    }
    function redo() {
        if (editCtx) exitEdit();
        if (!redoStack.length) return;
        undoStack.push(structuredClone(S));
        sheets[activeIdx].S = S = redoStack.pop();
        afterRestore(); refreshDirty();
    }
    function sheetDirty(i) {
        return stableStringify(sheets[i].S) !== stableStringify(sheets[i].orig);
    }
    function anyDirty() { return sheets.some((_, i) => sheetDirty(i)); }
    function refreshDirty() {
        document.getElementById('btnSave').innerHTML = anyDirty()
            ? '<i class="bi bi-save"></i> ● 保存模板' : '<i class="bi bi-save"></i> 保存模板';
        document.querySelectorAll('#sheetTabs .sheet-tab').forEach((tab, i) => {
            const dot = tab.querySelector('.dirty-dot');
            if (sheetDirty(i)) { if (!dot) tab.insertAdjacentHTML('beforeend', ' <span class="dirty-dot">●</span>'); }
            else if (dot) dot.remove();
        });
    }
    window.addEventListener('beforeunload', e => {
        if (typeof commitFormula === 'function') commitFormula();
        if (editCtx) exitEdit();
        if (anyDirty()) { e.preventDefault(); e.returnValue = ''; }
    });

    /* ==================== 结构操作（模型层） ==================== */
    function insertRow(at) {
        at = Math.max(0, Math.min(at, R()));
        const covered = new Array(C()).fill(null);
        eachCell((cell, r, c) => {
            if (cell.cov || cell.rs <= 1) return;
            if (r < at && r + cell.rs - 1 >= at) {
                cell.rs++;
                for (let j = c; j < c + cell.cs; j++) covered[j] = [r, c];
            }
        });
        const cells = [];
        for (let c = 0; c < C(); c++) { const nc = newCell(); if (covered[c]) nc.cov = covered[c]; cells.push(nc); }
        S.rows.splice(at, 0, { hu: 0, cells });
        eachCell(cell => { if (cell.cov && cell.cov[0] >= at) cell.cov = [cell.cov[0] + 1, cell.cov[1]]; });
    }
    function deleteRow(r) {
        if (R() <= 1) return toast('至少保留一行', 'warning');
        for (let c = 0; c < C(); c++) {
            const cell = S.rows[r].cells[c];
            if (cell.cov) {
                const a = S.rows[cell.cov[0]].cells[cell.cov[1]];
                a.rs--; c += a.cs - 1;
            } else if (cell.rs > 1) {
                const target = S.rows[r + 1].cells[c];
                target.t = cell.t; target.s = cell.s; target.rs = cell.rs - 1; target.cs = cell.cs; target.cov = null;
                for (let i = r + 1; i < r + cell.rs; i++)
                    for (let j = c; j < c + cell.cs; j++) {
                        if (i === r + 1 && j === c) continue;
                        S.rows[i].cells[j].cov = [r + 1, c];
                    }
                c += cell.cs - 1;
            } else c += (cell.cs || 1) - 1;
        }
        S.rows.splice(r, 1);
        eachCell(cell => { if (cell.cov && cell.cov[0] > r) cell.cov = [cell.cov[0] - 1, cell.cov[1]]; });
    }
    function insertCol(at) {
        at = Math.max(0, Math.min(at, C()));
        const covMark = {};
        eachCell((cell, r, c) => {
            if (cell.cov || cell.cs <= 1) return;
            if (c < at && c + cell.cs - 1 >= at) {
                cell.cs++;
                for (let i = r; i < r + cell.rs; i++) covMark[i] = [r, c];
            }
        });
        S.rows.forEach((row, r) => {
            const nc = newCell(); if (covMark[r]) nc.cov = covMark[r];
            row.cells.splice(at, 0, nc);
        });
        S.cols.splice(at, 0, { wu: null });
        eachCell(cell => { if (cell.cov && cell.cov[1] >= at) cell.cov = [cell.cov[0], cell.cov[1] + 1]; });
    }
    function deleteCol(c) {
        if (C() <= 1) return toast('至少保留一列', 'warning');
        for (let r = 0; r < R(); r++) {
            const cell = S.rows[r].cells[c];
            if (cell.cov) {
                const a = S.rows[cell.cov[0]].cells[cell.cov[1]];
                a.cs--; r += a.rs - 1;
            } else if (cell.cs > 1) {
                const target = S.rows[r].cells[c + 1];
                target.t = cell.t; target.s = cell.s; target.rs = cell.rs; target.cs = cell.cs - 1; target.cov = null;
                for (let j = c + 1; j < c + cell.cs; j++)
                    for (let i = r; i < r + cell.rs; i++) {
                        if (i === r && j === c + 1) continue;
                        S.rows[i].cells[j].cov = [r, c + 1];
                    }
                r += cell.rs - 1;
            } else r += (cell.rs || 1) - 1;
        }
        S.rows.forEach(row => row.cells.splice(c, 1));
        S.cols.splice(c, 1);
        eachCell(cell => { if (cell.cov && cell.cov[1] > c) cell.cov = [cell.cov[0], cell.cov[1] - 1]; });
    }
    function canMerge(rect) {
        for (let r = rect.r1; r <= rect.r2; r++) for (let c = rect.c1; c <= rect.c2; c++) {
            const cell = S.rows[r].cells[c];
            const ar = cell.cov ? cell.cov[0] : r, ac = cell.cov ? cell.cov[1] : c;
            const a = S.rows[ar].cells[ac];
            if (ar < rect.r1 || ac < rect.c1 || ar + a.rs - 1 > rect.r2 || ac + a.cs - 1 > rect.c2) return false;
        }
        return true;
    }
    function mergeSel() {
        const rect = normSel(); if (!rect) return;
        if (rect.r1 === rect.r2 && rect.c1 === rect.c2) return;
        if (!canMerge(rect)) return toast('选区切割了已有合并单元格，请先取消合并', 'warning');
        const anchor = S.rows[rect.r1].cells[rect.c1];
        const texts = [];
        for (let r = rect.r1; r <= rect.r2; r++) for (let c = rect.c1; c <= rect.c2; c++) {
            if (r === rect.r1 && c === rect.c1) continue;
            const old = S.rows[r].cells[c];
            if (!old.cov && old.t.trim()) texts.push(old.t.trim());
            const nc = newCell(); nc.cov = [rect.r1, rect.c1]; nc.s = old.s || {};
            S.rows[r].cells[c] = nc;
        }
        if (texts.length) anchor.t = (anchor.t.trim() + ' ' + texts.join(' ')).trim();
        anchor.rs = rect.r2 - rect.r1 + 1;
        anchor.cs = rect.c2 - rect.c1 + 1;
    }
    function unmergeSel() {
        const rect = normSel(); if (!rect) return;
        eachCell((cell, r, c) => {
            if (cell.cov || (cell.rs === 1 && cell.cs === 1)) return;
            const hit = !(r + cell.rs - 1 < rect.r1 || r > rect.r2 || c + cell.cs - 1 < rect.c1 || c > rect.c2);
            if (!hit) return;
            for (let i = r; i < r + cell.rs; i++) for (let j = c; j < c + cell.cs; j++) {
                if (i === r && j === c) continue;
                S.rows[i].cells[j].cov = null;
            }
            cell.rs = 1; cell.cs = 1;
        });
    }

    function opRowCol(op) {
        exitEdit();
        const rect = normSel();
        if (op === 'clearContent') {
            const cells = selectedCells();
            if (!cells.length) return toast('请先选中单元格', 'warning');
            if (cells.some(cell => cell.t)) pushHistory();
            cells.forEach(cell => cell.t = '');
            render();
            return;
        }
        if (op === 'clearFormat') {
            const cells = selectedCells();
            if (!cells.length) return toast('请先选中单元格', 'warning');
            pushHistory();
            cells.forEach(cell => { cell.s = {}; });
            render();
            return;
        }
        if (op === 'setPrintArea') {
            if (!rect) return toast('请先拖选要设为打印区域的单元格范围', 'warning');
            const pa = colLetter(rect.c1) + (rect.r1 + 1) + ':' + colLetter(rect.c2) + (rect.r2 + 1);
            pushHistory();
            S.print_area = pa;
            render();
            toast('已将打印区域设为 ' + pa + '（保存后生效）', 'success');
            return;
        }
        if (op === 'clearPrintArea') {
            if (!S.print_area) return toast('当前已是自动打印全部内容', 'info');
            pushHistory();
            S.print_area = '';
            render();
            toast('已清除固定打印区域，改为自动打印全部内容', 'success');
            return;
        }
        if (!rect && op !== 'insRowD') return toast('请先选中单元格/行/列', 'warning');
        if (rect && op === 'delRow' && !confirm('确定删除第 ' + (rect.r1 + 1) + ' ~ ' + (rect.r2 + 1) + ' 行吗？')) return;
        if (rect && op === 'delCol' && !confirm('确定删除第 ' + colLetter(rect.c1) + ' ~ ' + colLetter(rect.c2) + ' 列吗？')) return;
        pushHistory();
        switch (op) {
            case 'insRowU': insertRow(rect.r1); selF = { r: selF.r + 1, c: selF.c }; break;
            case 'insRowD': insertRow(rect ? rect.r2 + 1 : R()); break;
            case 'delRow':
                for (let r = rect.r2; r >= rect.r1; r--) { if (R() <= 1) break; deleteRow(r); }
                selA = selF = null; break;
            case 'insColL': insertCol(rect.c1); selF = { r: selF.r, c: selF.c + 1 }; break;
            case 'insColR': insertCol(rect.c2 + 1); break;
            case 'delCol':
                for (let c = rect.c2; c >= rect.c1; c--) { if (C() <= 1) break; deleteCol(c); }
                selA = selF = null; break;
            case 'merge': mergeSel(); break;
            case 'unmerge': unmergeSel(); break;
        }
        render();
    }

    /* ==================== 编辑 ==================== */
    function enterEdit(td, clear) {
        exitEdit();
        if (!editSnapshot) editSnapshot = structuredClone(S);
        const r = +td.dataset.r, c = +td.dataset.c;
        const cell = S.rows[r].cells[c];
        editCtx = { r, c, td };
        if (clear) cell.t = '';
        td.textContent = cell.t;
        if (formulaInput) formulaInput.value = cell.t;
        td.contentEditable = 'true';
        td.focus();
        const range = document.createRange(); range.selectNodeContents(td); range.collapse(false);
        const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
        const onInput = () => { if (formulaInput) formulaInput.value = td.innerText.replace(/\n+$/, ''); };
        td.addEventListener('input', onInput);
        td.addEventListener('blur', () => {
            if (td.removeEventListener) td.removeEventListener('input', onInput);
            if (editCtx && editCtx.td === td) exitEdit();
        }, { once: true });
    }
    function exitEdit() {
        if (!editCtx) return;
        const { r, c, td } = editCtx;
        td.contentEditable = 'false';
        const cell = S.rows[r].cells[c];
        cell.t = td.innerText.replace(/\n+$/, '');
        td.innerHTML = cellDisplayHtml(cell.t);
        if (formulaInput) formulaInput.value = cell.t;
        if (editSnapshot && editSnapshot.rows[r].cells[c].t !== cell.t) {
            if (clip?.cut) clip = null;
            undoStack.push(editSnapshot);
            if (undoStack.length > 100) undoStack.shift();
            redoStack.length = 0;
            refreshDirty();
        }
        editSnapshot = null;
        editCtx = null;
    }
    function cancelEdit() {
        if (!editCtx) return;
        const { r, c, td } = editCtx;
        if (editSnapshot) S.rows[r].cells[c].t = editSnapshot.rows[r].cells[c].t;
        td.innerHTML = cellDisplayHtml(S.rows[r].cells[c].t);
        if (formulaInput) formulaInput.value = S.rows[r].cells[c].t;
        editSnapshot = null;
        td.contentEditable = 'false';
        editCtx = null;
    }
    function flushKeyTrap() {
        if (editCtx) { keyTrap.value = ''; return; }
        const v = keyTrap.value;
        keyTrap.value = '';
        if (!v || !selA) return;
        const td = gridTable.querySelector('td[data-r="' + selA.r + '"][data-c="' + selA.c + '"]');
        if (!td) return;
        editSnapshot = structuredClone(S);
        S.rows[selA.r].cells[selA.c].t = v;   // Excel 行为：直接打字替换原内容
        td.textContent = v;
        enterEdit(td, false);
    }
    keyTrap.addEventListener('input', e => { if (!e.isComposing) flushKeyTrap(); });
    keyTrap.addEventListener('compositionend', flushKeyTrap);

    /* ==================== 格式刷与拖拽调列宽/行高 ==================== */
    function stopPainter() {
        painterStyle = null;
        painterSticky = false;
        gridTable.classList.remove('painter-mode');
        const btn = document.getElementById('btnFormatPainter');
        if (btn) btn.classList.remove('active');
        const hint = document.getElementById('painterHint');
        if (hint) hint.classList.remove('show');
    }
    function applyPainterToSelection() {
        if (!painterStyle) return;
        const cells = selectedCells();
        if (!cells.length) return;
        pushHistory();
        cells.forEach(cell => { cell.s = structuredClone(painterStyle); });
        render();
        if (!painterSticky) stopPainter();
    }
    function pxToWu(px) { return Math.max(0.5, Math.min(255, Math.round(((px - 5) / 7) * 2) / 2)); }
    function pxToHu(px) { return Math.max(6, Math.min(409.5, Math.round(px * 3 / 4))); }
    function calcAutoFitWidth(c) {
        let maxLen = 8;
        for (let r = 0; r < R(); r++) {
            const cell = S.rows[r].cells[c];
            if (cell.cov || cell.cs > 1) continue;
            const text = cellDisplay(cell.t || '');
            text.split('\n').forEach(line => {
                let weight = 0;
                for (let i = 0; i < line.length; i++) weight += line.charCodeAt(i) > 255 ? 2.1 : 1.1;
                if (weight + 3 > maxLen) maxLen = weight + 3;
            });
        }
        return Math.max(6, Math.min(80, Math.round(maxLen * 2) / 2));
    }
    function autoFitColumn(c) {
        pushHistory();
        S.cols[c].wu = calcAutoFitWidth(c);
        render();
    }
    function autoFitAllColumns() {
        if (!S || !C()) return;
        pushHistory();
        for (let c = 0; c < C(); c++) S.cols[c].wu = calcAutoFitWidth(c);
        render();
        toast('已按当前内容自动调整全部列宽（可按 Ctrl+Z 撤销）', 'success');
    }

    /* ==================== 鼠标/键盘/右键 ==================== */
    gridTable.addEventListener('mousedown', e => {
        const colResizer = e.target.closest('.col-resizer');
        if (colResizer && e.button === 0) {
            exitEdit();
            const c = +colResizer.dataset.resizeCol;
            const th = colResizer.closest('th');
            resizeState = { type: 'col', idx: c, startX: e.clientX, startPx: wuToPx(columnWidth(S, c)), orig: structuredClone(S), th };
            if (th) th.classList.add('resizing');
            e.preventDefault();
            return;
        }
        const rowResizer = e.target.closest('.row-resizer');
        if (rowResizer && e.button === 0) {
            exitEdit();
            const r = +rowResizer.dataset.resizeRow;
            const th = rowResizer.closest('th');
            resizeState = { type: 'row', idx: r, startY: e.clientY, startPx: huToPx(S.rows[r].hu || S.defaultHeight), orig: structuredClone(S), th };
            if (th) th.classList.add('resizing');
            e.preventDefault();
            return;
        }
        const th = e.target.closest('th');
        if (th && e.button !== 2) {
            exitEdit();
            if (th.classList.contains('corner')) { selA = { r: 0, c: 0 }; selF = { r: R() - 1, c: C() - 1 }; }
            else if (th.classList.contains('colh')) { const c = +th.dataset.c; selA = { r: 0, c }; selF = { r: R() - 1, c }; }
            else if (th.classList.contains('rowh')) { const r = +th.dataset.r; selA = { r, c: 0 }; selF = { r, c: C() - 1 }; }
            renderSelection();
            if (painterStyle) applyPainterToSelection();
            keyTrap.focus();
            e.preventDefault();
            return;
        }
        const td = e.target.closest('td');
        if (!td || e.button === 2) return;
        if (editCtx && editCtx.td === td) return;
        exitEdit();
        const r = +td.dataset.r, c = +td.dataset.c;
        if (e.shiftKey && selA) selF = { r, c };
        else { selA = { r, c }; selF = { r, c }; selecting = true; }
        renderSelection();
        keyTrap.focus();
        e.preventDefault();
    });
    document.addEventListener('mousemove', e => {
        if (!resizeState) return;
        const wrap = document.getElementById('gridWrap');
        const zoom = (wrap && parseFloat(wrap.style.zoom)) || 1;
        if (resizeState.type === 'col') {
            const px = Math.max(24, resizeState.startPx + (e.clientX - resizeState.startX) / zoom);
            S.cols[resizeState.idx].wu = pxToWu(px);
            const colEl = gridTable.querySelectorAll('colgroup col')[resizeState.idx + 1];
            if (colEl) colEl.style.width = wuToPx(S.cols[resizeState.idx].wu) + 'px';
            document.getElementById('statusInfo').textContent = '列 ' + colLetter(resizeState.idx) + ' 宽度：' + S.cols[resizeState.idx].wu;
        } else {
            const px = Math.max(16, resizeState.startPx + (e.clientY - resizeState.startY) / zoom);
            S.rows[resizeState.idx].hu = pxToHu(px);
            const trEl = gridTable.querySelectorAll('tbody tr')[resizeState.idx];
            if (trEl) trEl.style.height = huToPx(S.rows[resizeState.idx].hu) + 'px';
            document.getElementById('statusInfo').textContent = '第 ' + (resizeState.idx + 1) + ' 行行高：' + S.rows[resizeState.idx].hu + ' 磅';
        }
    });
    gridTable.addEventListener('mouseover', e => {
        if (!selecting) return;
        const td = e.target.closest('td'); if (!td) return;
        selF = { r: +td.dataset.r, c: +td.dataset.c };
        renderSelection();
    });
    document.addEventListener('mouseup', () => {
        if (resizeState) {
            if (resizeState.th) resizeState.th.classList.remove('resizing');
            if (stableStringify(resizeState.orig) !== stableStringify(S)) {
                undoStack.push(resizeState.orig);
                if (undoStack.length > 100) undoStack.shift();
                redoStack.length = 0;
                refreshDirty();
            }
            resizeState = null;
            renderSelection();
        }
        if (selecting) {
            selecting = false;
            if (painterStyle) applyPainterToSelection();
        }
    });
    gridTable.addEventListener('dblclick', e => {
        const colResizer = e.target.closest('.col-resizer');
        if (colResizer) { autoFitColumn(+colResizer.dataset.resizeCol); return; }
        const td = e.target.closest('td'); if (td) enterEdit(td, false);
    });
    gridTable.addEventListener('dragover', e => {
        const td = e.target.closest('td.cell');
        if (!td || !e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes('text/x-wms-placeholder')) return;
        e.preventDefault();
        gridTable.querySelectorAll('td.drop-target').forEach(node => node.classList.remove('drop-target'));
        td.classList.add('drop-target');
    });
    gridTable.addEventListener('dragleave', e => {
        const td = e.target.closest('td.cell');
        if (td) td.classList.remove('drop-target');
    });
    gridTable.addEventListener('drop', e => {
        gridTable.querySelectorAll('td.drop-target').forEach(node => node.classList.remove('drop-target'));
        const td = e.target.closest('td.cell');
        const token = e.dataTransfer && e.dataTransfer.getData('text/x-wms-placeholder');
        if (!td || !token) return;
        e.preventDefault();
        exitEdit();
        const r = +td.dataset.r, c = +td.dataset.c;
        selA = selF = { r, c };
        pushHistory();
        const cell = S.rows[r].cells[c];
        cell.t = cell.t ? cell.t + ' ' + token : token;
        render();
        keyTrap.focus();
        reportFieldInsertion(r, c);
    });

    /* ==================== 顶部公式/内容编辑栏 ==================== */
    function commitFormula() {
        if (!formulaSnap || !selA || !S) { formulaSnap = null; return; }
        if (stableStringify(formulaSnap) !== stableStringify(S)) {
            if (clip?.cut) clip = null;
            undoStack.push(formulaSnap);
            if (undoStack.length > 100) undoStack.shift();
            redoStack.length = 0;
            refreshDirty();
        }
        formulaSnap = null;
    }
    if (formulaInput) {
        formulaInput.addEventListener('focus', () => {
            if (!selA || !S) return;
            formulaSnap = structuredClone(S);
        });
        formulaInput.addEventListener('input', () => {
            if (!selA || !S) return;
            const cell = S.rows[selA.r].cells[selA.c];
            if (cell.cov) return;
            cell.t = formulaInput.value;
            const td = gridTable.querySelector('td[data-r="' + selA.r + '"][data-c="' + selA.c + '"]');
            if (td) td.innerHTML = cellDisplayHtml(cell.t);
        });
        formulaInput.addEventListener('blur', commitFormula);
        formulaInput.addEventListener('keydown', e => {
            if (e.key === 'Enter') {
                e.preventDefault();
                commitFormula();
                if (selA) {
                    const nr = Math.min(R() - 1, selA.r + (S.rows[selA.r].cells[selA.c].rs || 1));
                    selA = selF = resolveAnchorCoord(nr, selA.c);
                    renderSelection();
                }
                keyTrap.focus();
            } else if (e.key === 'Escape') {
                e.preventDefault();
                if (formulaSnap && selA) {
                    sheets[activeIdx].S = S = formulaSnap;
                    formulaSnap = null;
                    render();
                }
                keyTrap.focus();
            }
        });
    }

    function isGridEvent(e) { return e.target === keyTrap || gridTable.contains(e.target); }

    document.addEventListener('keydown', e => {
        if (e.defaultPrevented || e.isComposing) return;
        if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 's') {
            e.preventDefault(); onSave(); return;
        }
        if (e.key === 'Escape' && painterStyle) { stopPainter(); e.preventDefault(); return; }
        if (!isGridEvent(e)) return;
        if (editCtx) {
            if (e.key === 'Escape') { cancelEdit(); render(); keyTrap.focus(); e.preventDefault(); }
            else if (e.key === 'Enter' && !e.altKey && !e.shiftKey) {
                const { r, c } = editCtx;
                exitEdit();
                const nr = Math.min(R() - 1, r + (S.rows[r].cells[c].rs || 1));
                selA = selF = resolveAnchorCoord(nr, c);
                renderSelection(); keyTrap.focus(); e.preventDefault();
            }
            return;
        }
        if ((e.ctrlKey || e.metaKey) && !e.altKey) {
            const k = e.key.toLowerCase();
            if (k === 'z' && !e.shiftKey) { e.preventDefault(); undo(); return; }
            if (k === 'y' || (k === 'z' && e.shiftKey)) { e.preventDefault(); redo(); return; }
            if (k === 'b') { e.preventDefault(); toggleStyleKey('bold'); return; }
            if (k === 'i') { e.preventDefault(); toggleStyleKey('italic'); return; }
            if (k === 'u') { e.preventDefault(); toggleStyleKey('underline'); return; }
        }
        const rect = normSel(); if (!rect) return;
        if (e.key === 'Escape') { clip = null; return; }
        if (e.key === 'F2') {
            const td = gridTable.querySelector('td[data-r="' + selA.r + '"][data-c="' + selA.c + '"]');
            if (td) enterEdit(td, false);
            e.preventDefault();
            return;
        }
        if (e.key === 'Tab') {
            const delta = e.shiftKey ? -1 : 1;
            const cur = S.rows[selA.r].cells[selA.c];
            const step = delta > 0 ? (cur.cs || 1) : -1;
            const nc = Math.max(0, Math.min(C() - 1, selA.c + step));
            selA = selF = resolveAnchorCoord(selA.r, nc);
            renderSelection(); e.preventDefault();
            return;
        }
        if (e.key === 'Delete' || e.key === 'Backspace') {
            const cells = selectedCells();
            if (cells.some(cell => cell.t)) pushHistory();
            cells.forEach(cell => cell.t = '');
            render(); e.preventDefault();
        } else if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.key)) {
            const d = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[e.key];
            const base = e.shiftKey ? selF : selA;
            const baseCell = S.rows[base.r].cells[base.c];
            const dr = d[0] > 0 ? (baseCell.rs || 1) : d[0];
            const dc = d[1] > 0 ? (baseCell.cs || 1) : d[1];
            const nr = Math.max(0, Math.min(R() - 1, base.r + dr));
            const nc = Math.max(0, Math.min(C() - 1, base.c + dc));
            const target = resolveAnchorCoord(nr, nc);
            if (e.shiftKey) selF = target;
            else selA = selF = target;
            renderSelection(); e.preventDefault();
        } else if (e.key === 'Enter') {
            const td = gridTable.querySelector('td[data-r="' + selA.r + '"][data-c="' + selA.c + '"]');
            if (td) enterEdit(td, false);
            e.preventDefault();
        }
    });

    const ctxmenu = document.getElementById('ctxmenu');
    gridTable.addEventListener('contextmenu', e => {
        const td = e.target.closest('td');
        if (td) {
            const r = +td.dataset.r, c = +td.dataset.c;
            const rect = normSel();
            if (!(rect && r >= rect.r1 && r <= rect.r2 && c >= rect.c1 && c <= rect.c2)) {
                selA = selF = { r, c };
                renderSelection();
            }
            if (!editCtx) keyTrap.focus();
        }
        e.preventDefault();
        ctxmenu.style.visibility = 'hidden';
        ctxmenu.style.display = 'block';
        const mw = ctxmenu.offsetWidth || 180;
        const mh = ctxmenu.offsetHeight || 360;
        const vw = window.innerWidth || 1024;
        const vh = window.innerHeight || 768;
        const left = Math.max(8, Math.min(e.clientX, vw - mw - 8));
        let top = e.clientY;
        if (top + mh > vh - 8) top = Math.max(8, e.clientY - mh);
        if (top + mh > vh - 8) top = Math.max(8, vh - mh - 8);
        ctxmenu.style.left = left + 'px';
        ctxmenu.style.top = top + 'px';
        ctxmenu.style.visibility = 'visible';
    });
    document.addEventListener('click', e => { if (!ctxmenu.contains(e.target)) ctxmenu.style.display = 'none'; });
    ctxmenu.querySelectorAll('.mi').forEach(mi => mi.addEventListener('click', () => {
        ctxmenu.style.display = 'none';
        opRowCol(mi.dataset.op);
    }));

    /* ==================== 复制/剪切/粘贴 ==================== */
    function buildTSV(rect) {
        const lines = [];
        for (let r = rect.r1; r <= rect.r2; r++) {
            const row = [];
            for (let c = rect.c1; c <= rect.c2; c++) {
                const cell = S.rows[r].cells[c];
                row.push(cell.cov ? '' : cell.t.replace(/\n/g, ' '));
            }
            lines.push(row.join('\t'));
        }
        return lines.join('\n');
    }
    function setInternalClip(rect, cut) {
        clip = { cut, rect: { ...rect }, cells: [], id: clipboardSession + ':' + (++clipboardSequence) };
        for (let r = rect.r1; r <= rect.r2; r++) {
            const row = [];
            for (let c = rect.c1; c <= rect.c2; c++) {
                const cell = structuredClone(S.rows[r].cells[c]);
                if (cell.cov) cell.cov = [cell.cov[0] - rect.r1, cell.cov[1] - rect.c1];
                row.push(cell);
            }
            clip.cells.push(row);
        }
    }
    function clipboardRect(rect) {
        const bounds = { ...rect };
        let expanded;
        do {
            expanded = false;
            eachCell((cell, r, c) => {
                if (cell.cov || (cell.rs === 1 && cell.cs === 1)) return;
                const endRow = r + cell.rs - 1, endCol = c + cell.cs - 1;
                if (endRow < bounds.r1 || r > bounds.r2 || endCol < bounds.c1 || c > bounds.c2) return;
                if (r >= bounds.r1 && endRow <= bounds.r2 && c >= bounds.c1 && endCol <= bounds.c2) return;
                bounds.r1 = Math.min(bounds.r1, r);
                bounds.r2 = Math.max(bounds.r2, endRow);
                bounds.c1 = Math.min(bounds.c1, c);
                bounds.c2 = Math.max(bounds.c2, endCol);
                expanded = true;
            });
        } while (expanded);
        return bounds;
    }
    function unmergeRegion(rect) {
        eachCell((cell, r, c) => {
            if (cell.cov || (cell.rs === 1 && cell.cs === 1)) return;
            const hit = !(r + cell.rs - 1 < rect.r1 || r > rect.r2 || c + cell.cs - 1 < rect.c1 || c > rect.c2);
            if (!hit) return;
            for (let i = r; i < r + cell.rs; i++) for (let j = c; j < c + cell.cs; j++) {
                if (i === r && j === c) continue;
                S.rows[i].cells[j].cov = null;
            }
            cell.rs = 1; cell.cs = 1;
        });
    }
    function clearRegion(rect) {
        unmergeRegion(rect);
        for (let r = rect.r1; r <= rect.r2; r++)
            for (let c = rect.c1; c <= rect.c2; c++)
                S.rows[r].cells[c] = newCell();
    }
    function pasteInternal(source) {
        const rect = normSel(); if (!rect) return;
        const r0 = rect.r1, c0 = rect.c1;
        const pr = source.cells.length, pc = source.cells[0].length;
        pushHistory();
        if (source.cut) clearRegion(source.rect);
        while (R() < r0 + pr) insertRow(R());
        while (C() < c0 + pc) insertCol(C());
        unmergeRegion({ r1: r0, c1: c0, r2: r0 + pr - 1, c2: c0 + pc - 1 });
        for (let i = 0; i < pr; i++) for (let j = 0; j < pc; j++) {
            const nc = structuredClone(source.cells[i][j]);
            if (nc.cov) nc.cov = [r0 + nc.cov[0], c0 + nc.cov[1]];
            S.rows[r0 + i].cells[c0 + j] = nc;
        }
        selA = { r: r0, c: c0 }; selF = { r: r0 + pr - 1, c: c0 + pc - 1 };
        render();
    }
    function pasteTSV(text) {
        const rect = normSel(); if (!rect) return;
        const rows = text.replace(/\r\n/g, '\n').replace(/\n$/, '').split('\n').map(l => l.split('\t'));
        const r0 = rect.r1, c0 = rect.c1;
        pushHistory();
        while (R() < r0 + rows.length) insertRow(R());
        const maxC = Math.max(...rows.map(r => r.length));
        while (C() < c0 + maxC) insertCol(C());
        unmergeRegion({ r1: r0, c1: c0, r2: r0 + rows.length - 1, c2: c0 + maxC - 1 });
        rows.forEach((row, i) => row.forEach((v, j) => { S.rows[r0 + i].cells[c0 + j].t = v; }));
        selA = { r: r0, c: c0 }; selF = { r: r0 + rows.length - 1, c: c0 + maxC - 1 };
        render();
    }
    function copyGridSelection(e, cut) {
        if (e.defaultPrevented || editCtx || !isGridEvent(e)) return;
        const selected = normSel(); if (!selected || !e.clipboardData) return;
        const rect = clipboardRect(selected);
        setInternalClip(rect, cut);
        e.clipboardData.setData('text/plain', buildTSV(rect));
        e.clipboardData.setData(CLIPBOARD_TYPE, clip.id);
        e.preventDefault();
    }
    document.addEventListener('copy', e => copyGridSelection(e, false));
    document.addEventListener('cut', e => copyGridSelection(e, true));
    document.addEventListener('paste', e => {
        if (e.defaultPrevented || editCtx || !isGridEvent(e) || !normSel() || !e.clipboardData) return;
        // Use stored cell formats only if this paste still carries this exact copy/cut marker.
        if (clip && e.clipboardData.getData(CLIPBOARD_TYPE) === clip.id) {
            pasteInternal(clip);
            e.preventDefault();
            return;
        }
        clip = null;
        const text = e.clipboardData.getData('text/plain');
        if (text) { pasteTSV(text); e.preventDefault(); }
    });

    /* ==================== 工具栏：样式 ==================== */
    function setStyleKey(k, v) {
        const cells = selectedCells();
        if (formulaInput && document.activeElement !== formulaInput) {
            formulaInput.value = cells.length ? (cells[0].t || '') : '';
        }
        if (!cells.length) return;
        pushHistory();
        cells.forEach(cell => { if (v == null) delete cell.s[k]; else cell.s[k] = v; });
        render();
    }
    function toggleStyleKey(k) {
        const cells = selectedCells();
        if (formulaInput && document.activeElement !== formulaInput) {
            formulaInput.value = cells.length ? (cells[0].t || '') : '';
        }
        if (!cells.length) return;
        pushHistory();
        const nv = !cells[0].s[k];
        cells.forEach(cell => { if (nv) cell.s[k] = true; else delete cell.s[k]; });
        render();
    }
    document.getElementById('btnUndo').onclick = undo;
    document.getElementById('btnRedo').onclick = redo;
    const btnPainter = document.getElementById('btnFormatPainter');
    if (btnPainter) {
        const showPainterHint = (sticky) => {
            const hint = document.getElementById('painterHint');
            const text = document.getElementById('painterHintText');
            if (text) {
                text.textContent = sticky
                    ? '已锁定连续复制样式（格式刷）：可连续点击多个目标单元格套用字体/颜色/对齐/边框，按 Esc 或点右侧按钮退出。'
                    : '已复制样式（格式刷）：点击或拖选目标单元格即可套用字体、字号、颜色、对齐和边框（文字不变）。';
            }
            if (hint) hint.classList.add('show');
        };
        btnPainter.onclick = () => {
            if (painterStyle) { stopPainter(); return; }
            const cells = selectedCells();
            if (!cells.length) return toast('请先点击一个已经调好样式的单元格，再点「复制样式(格式刷)」', 'warning');
            painterStyle = structuredClone(cells[0].s || {});
            painterSticky = false;
            gridTable.classList.add('painter-mode');
            btnPainter.classList.add('active');
            showPainterHint(false);
            toast('已复制当前格子样式：接下来点击目标格子就能套用（文字不会变）', 'info');
        };
        btnPainter.ondblclick = () => {
            const cells = selectedCells();
            if (!cells.length) return;
            painterStyle = structuredClone(cells[0].s || {});
            painterSticky = true;
            gridTable.classList.add('painter-mode');
            btnPainter.classList.add('active');
            showPainterHint(true);
            toast('已锁定连续复制样式（按 Esc 退出）', 'info');
        };
    }
    const btnStopPainter = document.getElementById('btnStopPainter');
    if (btnStopPainter) btnStopPainter.onclick = stopPainter;
    const btnClearFmt = document.getElementById('btnClearFormat');
    if (btnClearFmt) btnClearFmt.onclick = () => opRowCol('clearFormat');
    const btnSetPA = document.getElementById('btnSetPrintArea');
    if (btnSetPA) btnSetPA.onclick = () => opRowCol('setPrintArea');
    const btnClearPA = document.getElementById('btnClearPrintArea');
    if (btnClearPA) btnClearPA.onclick = () => opRowCol('clearPrintArea');
    const btnAutoFitAll = document.getElementById('btnAutoFitAll');
    if (btnAutoFitAll) btnAutoFitAll.onclick = autoFitAllColumns;
    const btnToggleSidebar = document.getElementById('btnToggleSidebar');
    if (btnToggleSidebar) {
        btnToggleSidebar.onclick = () => {
            const sb = document.getElementById('fieldSidebar');
            if (sb) sb.classList.toggle('collapsed');
        };
    }
    const btnOpenFullWindow = document.getElementById('btnOpenFullWindow');
    if (btnOpenFullWindow) {
        try {
            if (window.self !== window.top) {
                btnOpenFullWindow.style.display = '';
                btnOpenFullWindow.onclick = () => window.open(window.location.href, '_blank', 'noopener');
            }
        } catch (err) {
            btnOpenFullWindow.style.display = '';
            btnOpenFullWindow.onclick = () => window.open(window.location.href, '_blank', 'noopener');
        }
    }
    // 窄屏/内嵌 iframe 默认收起左侧字段面板，优先给表格留足满屏空间（点顶部「字段面板」随时展开）
    if (typeof window.innerWidth === 'number' && window.innerWidth > 0 && window.innerWidth < 960) {
        const sb = document.getElementById('fieldSidebar');
        if (sb) sb.classList.add('collapsed');
    }
    const canvasZoomEl = document.getElementById('canvasZoom');
    if (canvasZoomEl) {
        canvasZoomEl.onchange = e => {
            const wrap = document.getElementById('gridWrap');
            if (wrap) wrap.style.zoom = e.target.value || '1';
        };
    }
    ['insRowU', 'insRowD', 'delRow', 'insColL', 'insColR', 'delCol', 'merge', 'unmerge'].forEach(op => {
        const id = { insRowU: 'btnInsRowU', insRowD: 'btnInsRowD', delRow: 'btnDelRow', insColL: 'btnInsColL', insColR: 'btnInsColR', delCol: 'btnDelCol', merge: 'btnMerge', unmerge: 'btnUnmerge' }[op];
        document.getElementById(id).onclick = () => opRowCol(op);
    });
    document.getElementById('tbFontName').onchange = e => setStyleKey('font_name', e.target.value || null);
    document.getElementById('tbFontSize').onchange = e => setStyleKey('font_size', e.target.value ? +e.target.value : null);
    document.getElementById('tbFontColor').onchange = e => setStyleKey('font_color', e.target.value);
    document.getElementById('tbBgColor').onchange = e => setStyleKey('bg_color', e.target.value);
    document.getElementById('tbFontColorClear').onclick = () => setStyleKey('font_color', null);
    document.getElementById('tbBgColorClear').onclick = () => setStyleKey('bg_color', null);
    document.getElementById('tbBold').onclick = () => toggleStyleKey('bold');
    document.getElementById('tbItalic').onclick = () => toggleStyleKey('italic');
    document.getElementById('tbUnderline').onclick = () => toggleStyleKey('underline');
    document.getElementById('tbWrap').onclick = () => toggleStyleKey('wrap');
    [['tbHLeft', 'h_align', 'left'], ['tbHCenter', 'h_align', 'center'], ['tbHRight', 'h_align', 'right'],
     ['tbVTop', 'v_align', 'top'], ['tbVCenter', 'v_align', 'center'], ['tbVBottom', 'v_align', 'bottom']].forEach(([id, k, v]) => {
        document.getElementById(id).onclick = () => setStyleKey(k, v);
    });
    document.querySelectorAll('[data-border]').forEach(a => a.addEventListener('click', () => {
        const mode = a.dataset.border;
        const rect = normSel(); if (!rect) return toast('请先选中单元格', 'warning');
        pushHistory();
        eachCell((cell, r, c) => {
            if (r < rect.r1 || r > rect.r2 || c < rect.c1 || c > rect.c2) return;
            if (mode === 'all') cell.s.border = { top: 'thin', right: 'thin', bottom: 'thin', left: 'thin' };
            else if (mode === 'none') delete cell.s.border;
            else if (mode === 'bottom') {
                cell.s.border = cell.s.border || {};
                if (r === rect.r2) cell.s.border.bottom = 'thin';
            } else if (mode === 'outline') {
                cell.s.border = cell.s.border || {};
                if (r === rect.r1) cell.s.border.top = 'thin';
                if (r === rect.r2) cell.s.border.bottom = 'thin';
                if (c === rect.c1) cell.s.border.left = 'thin';
                if (c === rect.c2) cell.s.border.right = 'thin';
            }
        });
        render();
    }));
    document.getElementById('btnColW').onclick = () => {
        const rect = normSel(); if (!rect) return toast('请先选中单元格/列', 'warning');
        const w = +document.getElementById('tbColWidth').value;
        if (!(w >= 0.5 && w <= 255)) return toast('请输入 0.5–255 之间的列宽', 'warning');
        pushHistory();
        for (let c = rect.c1; c <= rect.c2; c++) S.cols[c].wu = w;
        render();
    };
    document.getElementById('btnRowH').onclick = () => {
        const rect = normSel(); if (!rect) return toast('请先选中单元格/行', 'warning');
        const h = +document.getElementById('tbRowHeight').value;
        if (!(h >= 1 && h <= 409.5)) return toast('请输入 1–409.5 磅的行高', 'warning');
        pushHistory();
        for (let r = rect.r1; r <= rect.r2; r++) S.rows[r].hu = h;
        render();
    };
    function syncSizeInput(id, sizes) {
        const input = document.getElementById(id);
        const values = new Set(sizes);
        input.placeholder = values.size > 1 ? '尺寸不同' : '';
        if (document.activeElement !== input) input.value = values.size === 1 ? String(sizes[0]) : '';
    }
    function syncToolbar(rect) {
        const selectionInfo = document.querySelector('#selectionInfo');
        if (selectionInfo) {
            const first = rect && colLetter(rect.c1) + (rect.r1 + 1);
            const last = rect && colLetter(rect.c2) + (rect.r2 + 1);
            selectionInfo.textContent = !rect ? '未选中单元格' : first === last ? first : first + ':' + last;
        }
        syncSizeInput('tbColWidth', rect ? S.cols.slice(rect.c1, rect.c2 + 1).map((_, i) => columnWidth(S, rect.c1 + i)) : []);
        syncSizeInput('tbRowHeight', rect ? S.rows.slice(rect.r1, rect.r2 + 1).map(row => row.hu || S.defaultHeight) : []);
        const cells = selectedCells();
        if (formulaInput && document.activeElement !== formulaInput) {
            formulaInput.value = cells.length ? (cells[0].t || '') : '';
        }
        if (!cells.length) return;
        const s = cells[0].s || {};
        document.getElementById('tbBold').classList.toggle('active', !!s.bold);
        document.getElementById('tbItalic').classList.toggle('active', !!s.italic);
        document.getElementById('tbUnderline').classList.toggle('active', !!s.underline);
        document.getElementById('tbWrap').classList.toggle('active', !!s.wrap);
        ['left', 'center', 'right'].forEach(v => document.getElementById('tbH' + v[0].toUpperCase() + v.slice(1)).classList.toggle('active', s.h_align === v));
        [['tbVTop', 'top'], ['tbVCenter', 'center'], ['tbVBottom', 'bottom']].forEach(([id, v]) => document.getElementById(id).classList.toggle('active', s.v_align === v));
        const fontSizeEl = document.getElementById('tbFontSize');
        const fsVal = s.font_size ? String(s.font_size) : '';
        if (fsVal && fontSizeEl && fontSizeEl.options && !Array.from(fontSizeEl.options).some(o => o.value === fsVal)) {
            const opt = document.createElement('option');
            opt.value = fsVal;
            opt.textContent = fsVal;
            fontSizeEl.appendChild(opt);
        }
        fontSizeEl.value = fsVal;
        document.getElementById('tbFontName').value = s.font_name || '';
    }

    /* ==================== 占位符 ==================== */
    function buildPlaceholders() {
        const wrap = document.getElementById('phChips');
        wrap.innerHTML = '';
        const groups = new Map();
        FIELD_CATALOG.forEach(function(p) {
            if (!groups.has(p.group)) {
                const row = document.createElement('div');
                row.className = 'editor-field-group';
                const label = document.createElement('strong');
                label.className = 'editor-field-group-title';
                label.textContent = p.group;
                row.appendChild(label);
                const buttons = document.createElement('div');
                buttons.className = 'field-options';
                row.appendChild(buttons);
                wrap.appendChild(row);
                groups.set(p.group, buttons);
            }
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.className = 'ph-chip';
            chip.draggable = true;
            chip.textContent = p.label;
            chip.title = p.value + '（点击插入或拖拽到单元格）';
            chip.dataset.search = (p.label + ' ' + p.value + ' ' + p.group).toLowerCase();
            chip.onmousedown = function(e) { e.preventDefault(); };
            chip.ondragstart = function(e) {
                if (e.dataTransfer) {
                    e.dataTransfer.setData('text/x-wms-placeholder', p.value);
                    e.dataTransfer.setData('text/plain', p.value);
                    e.dataTransfer.effectAllowed = 'copy';
                }
            };
            chip.onclick = function() { insertPlaceholder(p.value); };
            groups.get(p.group).appendChild(chip);
        });
        if (!groups.size) wrap.textContent = '这个模板没有可速插的字段。';
        const searchInput = document.getElementById('phSearch');
        if (searchInput && !searchInput._bound) {
            searchInput._bound = true;
            searchInput.addEventListener('input', () => {
                const q = searchInput.value.trim().toLowerCase();
                wrap.querySelectorAll('.ph-chip').forEach(btn => {
                    btn.style.display = !q || btn.dataset.search.includes(q) ? '' : 'none';
                });
            });
        }
    }
    function reportFieldInsertion(r, c) {
        const area = parsePrintAreaRect(S.print_area);
        const outside = area && (r < area.r1 || r > area.r2 || c < area.c1 || c > area.c2);
        const message = '字段已插入 ' + colLetter(c) + (r + 1);
        document.getElementById('statusInfo').textContent = message;
        if (outside) toast(message + '，位于当前打印区域外，请预览并核对打印范围。', 'warning');
    }
    function insertPlaceholder(p) {
        if (formulaInput && document.activeElement === formulaInput && selA) {
            const start = formulaInput.selectionStart ?? formulaInput.value.length;
            const end = formulaInput.selectionEnd ?? formulaInput.value.length;
            pushHistory();
            formulaInput.value = formulaInput.value.slice(0, start) + p + formulaInput.value.slice(end);
            S.rows[selA.r].cells[selA.c].t = formulaInput.value;
            render();
            formulaInput.focus();
            formulaInput.setSelectionRange(start + p.length, start + p.length);
        } else if (editCtx) {
            editCtx.td.focus();
            if (!document.execCommand('insertText', false, p)) return toast('插入失败，请重新选择单元格', 'warning');
        } else {
            const rect = normSel(); if (!rect) return toast('请先选中一个单元格', 'warning');
            pushHistory();
            const cell = S.rows[selA.r].cells[selA.c];
            cell.t = cell.t ? cell.t + ' ' + p : p;
            render();
        }
        if (selA) reportFieldInsertion(selA.r, selA.c);
    }

    /* ==================== 工作表标签 ==================== */
    function buildTabs() {
        const tabs = document.getElementById('sheetTabs');
        tabs.innerHTML = '';
        sheets.forEach((sh, i) => {
            const tab = document.createElement('span');
            tab.className = 'sheet-tab' + (i === activeIdx ? ' active' : '');
            tab.textContent = sh.name;
            tab.onclick = () => switchSheet(i);
            tabs.appendChild(tab);
        });
    }
    function switchSheet(i) {
        if (i === activeIdx) return;
        exitEdit();
        sheets[activeIdx].undo = undoStack; sheets[activeIdx].redo = redoStack;
        activeIdx = i;
        S = sheets[i].S;
        Object.assign(pageCfg, S.page_setup || pageCfg);
        applyPageStyle();
        undoStack = sheets[i].undo; redoStack = sheets[i].redo;
        selA = selF = null; clip = null;
        buildTabs(); render(); refreshDirty();
    }

    /* ==================== 加载 ==================== */
    function loadGrid() {
        WMS.api.get(BASE_URL).then(function(res) {
            currentRevision = (res && res.revision) || '';
            sheets = (res.sheets || []).map(function(sh) {
                const st = gridToState(sh);
                return { name: sh.name, S: st, orig: structuredClone(st), undo: [], redo: [] };
            });
            if (!sheets.length) {
                const st = { defaultWidth: 8.43, defaultHeight: 15,
                    cols: Array.from({ length: 9 }, () => ({ wu: null })),
                    rows: Array.from({ length: 8 }, () => ({ hu: 0, cells: Array.from({ length: 9 }, newCell) })) };
                sheets = [{ name: 'Sheet1', S: st, orig: structuredClone(st), undo: [], redo: [] }];
            }
            activeIdx = 0;
            S = sheets[0].S;
            selA = selF = { r: 0, c: 0 };
            Object.assign(pageCfg, S.page_setup || pageCfg);
            applyPageStyle();
            undoStack = sheets[0].undo; redoStack = sheets[0].redo;
            buildTabs(); render(); refreshDirty();
            document.getElementById('statusInfo').textContent = '已加载 ' + sheets.length + ' 个工作表';
        }).catch(function(err) {
            document.getElementById('statusInfo').textContent = '加载失败';
            toast((err && err.message) || '模板网格加载失败', 'error');
        });
    }

    /* ==================== 保存（全状态 DIFF，坐标一致无平移） ==================== */
    function cellText(st, r, c) { // 1 基坐标；越界/被覆盖 → ''
        if (r > st.rows.length || c > st.cols.length) return '';
        const cell = st.rows[r - 1].cells[c - 1];
        return cell.cov ? '' : cell.t;
    }
    function cellStyleAt(st, r, c) {
        if (r > st.rows.length || c > st.cols.length) return {};
        return styleOf(st.rows[r - 1].cells[c - 1]);
    }
    function stylePatch(oldS, newS) {
        const patch = {};
        const keys = new Set([...Object.keys(oldS || {}), ...Object.keys(newS || {})]);
        keys.forEach(k => {
            if (k === 'border') {
                const bp = {};
                const edges = new Set([...Object.keys((oldS || {}).border || {}), ...Object.keys((newS || {}).border || {})]);
                edges.forEach(e => {
                    const ov = ((oldS || {}).border || {})[e] || null;
                    const nv = ((newS || {}).border || {})[e] || null;
                    if (ov !== nv) bp[e] = nv;
                });
                if (Object.keys(bp).length) patch.border = bp;
            } else {
                const ov = (oldS || {})[k] !== undefined ? (oldS || {})[k] : null;
                const nv = (newS || {})[k] !== undefined ? (newS || {})[k] : null;
                if (ov !== nv) patch[k] = nv;
            }
        });
        return patch;
    }
    function mergeList(st) {
        const out = [];
        for (let r = 0; r < st.rows.length; r++) for (let c = 0; c < st.cols.length; c++) {
            const cell = st.rows[r].cells[c];
            if (!cell.cov && (cell.rs > 1 || cell.cs > 1))
                out.push({ row: r + 1, col: c + 1, rowspan: cell.rs, colspan: cell.cs });
        }
        return out;
    }
    function buildSheetPayload(sh) {
        const N = sh.S, O = sh.orig;
        const FR = N.rows.length, FC = N.cols.length;
        const OR = O.rows.length, OC = O.cols.length;
        const MR = Math.max(FR, OR), MC = Math.max(FC, OC);
        const upserts = [], styles = [];
        for (let r = 1; r <= MR; r++) for (let c = 1; c <= MC; c++) {
            const fv = cellText(N, r, c), ov = cellText(O, r, c);
            if (fv !== ov) upserts.push([r, c, fv]);
            const os = cellStyleAt(O, r, c), ns = cellStyleAt(N, r, c);
            if (stableStringify(os) !== stableStringify(ns)) styles.push([r, c, stylePatch(os, ns)]);
        }
        const col_widths = {};
        for (let c = 1; c <= MC; c++) {
            const wu = N.cols[c - 1]?.wu ?? null;
            const ow = O.cols[c - 1]?.wu ?? null;
            if (wu !== ow) col_widths[String(c)] = wu;
        }
        const row_heights = {};
        for (let r = 1; r <= MR; r++) {
            const hu = N.rows[r - 1]?.hu || null;
            const oh = O.rows[r - 1]?.hu || null;
            if (hu !== oh) row_heights[String(r)] = hu;
        }
        const oMerges = mergeList(O), nMerges = mergeList(N);
        const key = m => m.row + ':' + m.col + ':' + m.rowspan + ':' + m.colspan;
        const nKeys = new Set(nMerges.map(key)), oKeys = new Set(oMerges.map(key));
        const unmerges = oMerges.filter(m => !nKeys.has(key(m))).map(m => [m.row, m.col]);
        const merges = nMerges.filter(m => !oKeys.has(key(m)));
        const payload = { name: sh.name, upserts, del_rows: [], styles, col_widths, row_heights, merges, unmerges };
        const count = upserts.length + styles.length + merges.length + unmerges.length +
            Object.keys(col_widths).length + Object.keys(row_heights).length;
        const pageChanged = stableStringify(N.page_setup) !== stableStringify(O.page_setup);
        if (pageChanged) payload.page_setup = N.page_setup;
        const paChanged = String(N.print_area || '') !== String(O.print_area || '');
        if (paChanged) payload.print_area = String(N.print_area || '');
        return count || pageChanged || paChanged ? payload : null;
    }
    function onSave() {
        if (saveInFlight) return;
        if (!S || !sheets.length) return toast('模板尚未加载完成，请加载成功后再保存', 'warning');
        let payload, submitted;
        try {
            if (formulaInput && document.activeElement === formulaInput && typeof formulaInput.blur === 'function') {
                formulaInput.blur();
            }
            commitFormula();
            exitEdit();
            payload = sheets.map(buildSheetPayload).filter(Boolean);
            if (!payload.length) return toast('没有需要保存的改动', 'warning');
            submitted = sheets.map(sh => {
                const state = structuredClone(sh.S);
                const area = previewPrintArea(sh);
                if (area) state.print_area = colLetter(area.c1) + (area.r1 + 1) + ':' + colLetter(area.c2) + (area.r2 + 1);
                return { sheet: sh, state, previousArea: sh.S.print_area };
            });
        } catch (err) {
            return toast((err && err.message) || '保存失败', 'error');
        }
        saveInFlight = true;
        const saveButton = document.getElementById('btnSave');
        const wasDisabled = saveButton.disabled;
        saveButton.disabled = true;
        const postBody = { sheets: payload };
        if (currentRevision) postBody.expected_revision = currentRevision;
        return Promise.resolve().then(() => WMS.api.post(BASE_URL, postBody)).then(function(res) {
            if (res && res.revision) currentRevision = res.revision;
            // Only the submitted snapshot reached the server. Later edits stay dirty.
            submitted.forEach(saved => {
                if (saved.sheet.S.print_area === saved.previousArea) saved.sheet.S.print_area = saved.state.print_area;
                saved.sheet.orig = saved.state;
            });
            updatePrintAreaSummary();
            refreshDirty();
            const hasNewChanges = anyDirty();
            document.getElementById('statusInfo').textContent =
                (hasNewChanges ? '本次修改已保存，仍有未保存的修改 · ' : '已保存 ') + new Date().toLocaleTimeString();
            toast(hasNewChanges ? '本次修改已保存，仍有未保存的修改' : (res.msg || '模板已更新'));
        }).catch(function(err) {
            const msg = (err && err.message) || '保存失败';
            if ((err && err.status === 409) || /已被其他|版本冲突|过期/.test(msg)) {
                toast(msg + '（请刷新页面重新加载最新版本后再编辑）', 'error');
            } else {
                toast(msg, 'error');
            }
        }).finally(function() {
            saveInFlight = false;
            saveButton.disabled = wasDisabled;
        });
    }
    document.getElementById('btnSave').onclick = onSave;

    /* ==================== 页面设置 ==================== */
    function pageDims(cfg = pageCfg) { return cfg.orient === 'portrait' ? [cfg.w, cfg.h] : [cfg.h, cfg.w]; }
    function physicalDirection(w, h) {
        return w === h ? '正方形' : w > h ? '横向' : '纵向';
    }
    function formatPaperSummary(cfg = pageCfg) {
        const [w, h] = pageDims(cfg);
        const orientText = physicalDirection(w, h);
        const fmt = n => (Number.isInteger(n) ? String(n) : String(Math.round(n * 10) / 10));
        if (cfg.size && cfg.size !== 'custom' && PAPER[cfg.size]) {
            return cfg.size + '（' + fmt(w) + '×' + fmt(h) + 'mm ' + orientText + '）';
        }
        return fmt(w) + '×' + fmt(h) + 'mm ' + orientText;
    }
    function syncPaperBadge() {
        const summary = formatPaperSummary(pageCfg);
        const btn = document.getElementById('btnPageSetup');
        if (btn) btn.innerHTML = '<i class="bi bi-file-earmark-ruled"></i> 纸张：' + escapeHtml(summary);
        const st = document.getElementById('paperStatusInfo');
        if (st) st.textContent = summary;
    }
    function applyPageStyle(extraRules = '') {
        const [w, h] = pageDims();
        document.getElementById('pageStyle').textContent =
            '@page{size:' + w + 'mm ' + h + 'mm;margin:' + pageCfg.mt + 'mm ' + pageCfg.mr + 'mm ' + pageCfg.mb + 'mm ' + pageCfg.ml + 'mm;}' + extraRules;
        syncPaperBadge();
    }
    // The stored orientation rotates the raw dimensions. A 90×50 preset is already wide.
    function syncDirectionOptions() {
        const size = document.getElementById('pgSize').value;
        const [w, h] = CUSTOM_PRESETS[size]?.dims || PAPER[size] ||
            ['pgW', 'pgH'].map(id => Number(document.getElementById(id).value));
        const options = document.getElementById('pgOrient').options;
        const label = (x, y) => physicalDirection(x, y) + '（' + x + '×' + y + 'mm）';
        options[0].textContent = w && h ? label(w, h) : '按纸张宽高';
        options[1].textContent = w && h ? label(h, w) : '交换宽高';
    }
    ['pgW', 'pgH'].forEach(id => { document.getElementById(id).oninput = syncDirectionOptions; });
    const pageModal = () => bootstrap.Modal.getOrCreateInstance(document.getElementById('pageModal'));
    document.getElementById('btnPageSetup').onclick = () => {
        let presetKey = pageCfg.size;
        if (pageCfg.size === 'custom') {
            for (const [key, spec] of Object.entries(CUSTOM_PRESETS)) {
                const dims = spec.dims;
                if (Math.abs(pageCfg.w - dims[0]) < 0.5 && Math.abs(pageCfg.h - dims[1]) < 0.5 && pageCfg.orient === 'portrait') {
                    presetKey = key;
                    break;
                }
            }
        }
        document.getElementById('pgSize').value = presetKey;
        document.getElementById('pgOrient').value = pageCfg.orient;
        document.getElementById('pgW').value = pageCfg.w; document.getElementById('pgH').value = pageCfg.h;
        document.getElementById('pgMt').value = pageCfg.mt; document.getElementById('pgMb').value = pageCfg.mb;
        document.getElementById('pgMl').value = pageCfg.ml; document.getElementById('pgMr').value = pageCfg.mr;
        document.getElementById('pgScale').value = pageCfg.scale;
        document.getElementById('customSize').style.display = presetKey === 'custom' ? 'flex' : 'none';
        syncDirectionOptions();
        pageModal().show();
    };
    document.getElementById('pgSize').onchange = e => {
        const val = e.target.value;
        document.getElementById('customSize').style.display = val === 'custom' ? 'flex' : 'none';
        if (CUSTOM_PRESETS[val]) {
            const spec = CUSTOM_PRESETS[val];
            const [lw, lh] = spec.dims;
            document.getElementById('pgOrient').value = 'portrait';
            document.getElementById('pgW').value = lw;
            document.getElementById('pgH').value = lh;
            ['pgMt', 'pgMb', 'pgMl', 'pgMr'].forEach(id => { document.getElementById(id).value = spec.margin; });
            document.getElementById('pgScale').value = 100;
        }
        syncDirectionOptions();
    };
    document.getElementById('btnPageOk').onclick = () => {
        if (!S) return toast('模板尚未加载完成', 'warning');
        const rawSize = document.getElementById('pgSize').value;
        const size = CUSTOM_PRESETS[rawSize] ? 'custom' : rawSize;
        const orient = document.getElementById('pgOrient').value;
        const [w, h] = CUSTOM_PRESETS[rawSize] ? CUSTOM_PRESETS[rawSize].dims
            : size === 'custom' ? ['pgW', 'pgH'].map(id => +document.getElementById(id).value) : PAPER[size];
        const [mt, mb, ml, mr] = ['pgMt', 'pgMb', 'pgMl', 'pgMr'].map(id => +document.getElementById(id).value);
        const scale = +document.getElementById('pgScale').value;
        if (![w, h].every(value => Number.isFinite(value) && value >= 20 && value <= 1200)) {
            return toast('纸张宽高须在 20 至 1200 毫米之间', 'warning');
        }
        const cfg = {size, orient, w, h, mt, mb, ml, mr, scale};
        const [pageWidth, pageHeight] = pageDims(cfg);
        if (![mt, mb, ml, mr].every(value => Number.isFinite(value) && value >= 0 && value <= 200) ||
                ml + mr >= pageWidth || mt + mb >= pageHeight) {
            return toast('页边距须在 0 至 200 毫米之间，并为内容留出空间', 'warning');
        }
        if (!Number.isInteger(scale) || scale < 30 || scale > 200) {
            return toast('缩放须为 30 至 200 的整数', 'warning');
        }
        pushHistory();
        Object.assign(pageCfg, cfg);
        S.page_setup = structuredClone(pageCfg);
        refreshDirty();
        pageModal().hide();
        applyPageStyle();
    };

    /* ==================== 打印预览 ==================== */
    function resolvePath(obj, path) {
        let cur = obj;
        const parts = String(path).split('.');
        for (const p of parts) {
            if (cur === undefined || cur === null) return undefined;
            cur = cur[p];
        }
        return cur;
    }
    function replaceTokensHtml(s, item, ctx) {
        const re = /\{([^{}]+)\}/g;
        let m, out = '', last = 0;
        while ((m = re.exec(s)) !== null) {
            out += escapeHtml(s.slice(last, m.index));
            last = m.index + m[0].length;
            const token = m[1];
            let val;
            if (token.indexOf('item.') === 0) {
                val = item ? resolvePath(item, token.slice(5)) : undefined;
            } else if (token.indexOf('order.') === 0) {
                val = resolvePath(ctx.order || {}, token.slice(6));
            } else if (Object.prototype.hasOwnProperty.call(ctx, token)) {
                val = ctx[token];
            } else {
                val = undefined;
            }
            out += (val === undefined || val === null)
                ? '<span class="ph-miss">' + escapeHtml(m[0]) + '</span>'
                : escapeHtml(String(val));
        }
        out += escapeHtml(s.slice(last));
        return out;
    }
    function fillCellHtml(text, item, ctx) {
        const s = String(text == null ? '' : text);
        const imgMatch = s.trim().match(/^\{img_(barcode|qrcode):((?:item|order)\.[A-Za-z0-9_.]+)\}$/);
        if (imgMatch) {
            const path = imgMatch[2];
            const scope = path.split('.')[0];
            const val = resolvePath(scope === 'item' ? (item || {}) : (ctx.order || {}), path.slice(scope.length + 1));
            const rawVal = val == null ? '' : String(val).trim();
            if (rawVal) {
                const src = imgMatch[1] === 'barcode'
                    ? '/api/barcode/' + encodeURIComponent(rawVal)
                    : '/api/qrcode/' + encodeURIComponent(rawVal) + '?size=220';
                return '<img src="' + src + '" alt="' + escapeHtml(rawVal) + '" style="max-width:100%;max-height:100%;object-fit:contain;image-rendering:pixelated;">';
            }
            const label = imgMatch[1] === 'barcode' ? '条码' : '二维码';
            return '<div class="img-ph">' + label + '<br>' + escapeHtml(rawVal) + '</div>';
        }
        return replaceTokensHtml(s, item, ctx);
    }
    // 明细行扩展：
    // - 多行标签卡片（>=2 行含 {item.*}）：按首条示例物料填充整张卡片，保留跨行合并；
    // - 单行明细清单：镜像引擎 _Filler 规则扩展。
    function expandSheetForPreview(sh, ctx) {
        const st = sh.S;
        const items = ctx.items || [];
        const RC = st.rows.length, CC = st.cols.length;
        const rowText = r => {
            let t = '';
            for (let c = 0; c < CC; c++) t += st.rows[r].cells[c].t;
            return t;
        };
        const hasItem = text => text.indexOf('{item.') >= 0 || text.indexOf('{img_barcode:item.') >= 0 || text.indexOf('{img_qrcode:item.') >= 0;
        const itemRows = [];
        let tplRow = -1, boundRow = -1; // 0 基
        for (let r = 0; r < RC; r++) {
            const text = rowText(r);
            if (hasItem(text)) {
                itemRows.push(r);
                if (tplRow < 0) tplRow = r;
            } else if (tplRow >= 0 && boundRow < 0 && (
                    text.indexOf('{total_') >= 0 || text.indexOf('{order.') >= 0 ||
                    text.indexOf('{print_date}') >= 0 || text.indexOf('{today}') >= 0)) {
                boundRow = r;
            }
        }
        const rows = [], merges = [], rowHeights = {};
        if (tplRow < 0 || itemRows.length >= 2) {
            const sampleItem = itemRows.length >= 2 ? (items[0] || null) : null;
            for (let r = 0; r < RC; r++) rows.push({ row: r, srcRow: r, item: sampleItem });
            eachAnchor(st, (m, r, c) => merges.push({ row: r, col: c, rowspan: m.rs, colspan: m.cs }));
            st.rows.forEach((row, r) => { if (row.hu) rowHeights[r] = row.hu; });
            return { rows, merges, rowHeights };
        }
        const blockSize = boundRow >= 0 ? (boundRow - tplRow) : 1;
        const delta = items.length - blockSize;
        for (let r = 0; r < tplRow; r++) {
            rows.push({ row: r, srcRow: r, item: null });
            if (st.rows[r].hu) rowHeights[r] = st.rows[r].hu;
        }
        items.forEach((item, i) => {
            rows.push({ row: tplRow + i, srcRow: tplRow, item });
            if (st.rows[tplRow].hu) rowHeights[tplRow + i] = st.rows[tplRow].hu;
        });
        for (let r = tplRow + blockSize; r < RC; r++) {
            rows.push({ row: r + delta, srcRow: r, item: null });
            if (st.rows[r].hu) rowHeights[r + delta] = st.rows[r].hu;
        }
        eachAnchor(st, (m, r, c) => {
            if (r < tplRow) merges.push({ row: r, col: c, rowspan: m.rs, colspan: m.cs });
            else if (r >= tplRow + blockSize) merges.push({ row: r + delta, col: c, rowspan: m.rs, colspan: m.cs });
            else if (r === tplRow && m.rs === 1) items.forEach((_, i) => merges.push({ row: tplRow + i, col: c, rowspan: 1, colspan: m.cs }));
        });
        return { rows, merges, rowHeights };
    }
    function eachAnchor(st, fn) {
        for (let r = 0; r < st.rows.length; r++) for (let c = 0; c < st.cols.length; c++) {
            const cell = st.rows[r].cells[c];
            if (!cell.cov && (cell.rs > 1 || cell.cs > 1)) fn(cell, r, c);
        }
    }
    function renderPreviewSheet(sh, ctx, area = previewPrintArea(sh)) {
        const st = sh.S;
        const firstCol = area ? area.c1 : 0;
        const endCol = area ? Math.min(area.c2 + 1, st.cols.length) : st.cols.length;
        const expanded = expandSheetForPreview(sh, ctx);
        const covered = new Set(), anchorMap = new Map();
        expanded.merges.forEach(m => {
            anchorMap.set(m.row + ':' + m.col, m);
            for (let i = 0; i < m.rowspan; i++) for (let j = 0; j < m.colspan; j++)
                covered.add((m.row + i) + ':' + (m.col + j));
        });
        let html = '<table class="pv"><colgroup>';
        for (let c = firstCol; c < endCol; c++) html += '<col style="width:' + wuToPx(columnWidth(st, c)) + 'px">';
        html += '</colgroup><tbody>';
        expanded.rows.forEach(ri => {
            if (area && (ri.srcRow < area.r1 || ri.srcRow > area.r2)) return;
            const rh = expanded.rowHeights[ri.row] || st.defaultHeight;
            html += '<tr style="height:' + huToPx(rh) + 'px">';
            for (let c = firstCol; c < endCol; c++) {
                const k = ri.row + ':' + c;
                if (covered.has(k) && !anchorMap.has(k)) continue;
                const m = anchorMap.get(k);
                const cell = st.rows[ri.srcRow].cells[c];
                const css = styleToCssText(cell.s);
                html += '<td' + (m ? ' colspan="' + m.colspan + '" rowspan="' + m.rowspan + '"' : '') +
                    (css ? ' style="' + css + '"' : '') + '>' +
                    fillCellHtml(cell.cov ? '' : cell.t, ri.item, ctx) + '</td>';
            }
            html += '</tr>';
        });
        html += '</tbody></table>';
        return html;
    }
    function renderPreview() {
        const rules = [];
        const zoomSel = document.getElementById('previewZoom');
        const zoomMode = zoomSel ? (zoomSel.value || 'auto') : 'auto';
        const previewArea = document.getElementById('previewArea');
        const availPx = (previewArea && previewArea.clientWidth > 120) ? (previewArea.clientWidth - 48) : 0;
        const pages = sheets.map((sh, index) => {
            const cfg = sh.S.page_setup || pageCfg;
            const [w, h] = pageDims(cfg);
            const name = 'previewSheet' + index;
            rules.push('@page ' + name + '{size:' + w + 'mm ' + h + 'mm;margin:0}.' + name + '{page:' + name + '}');
            const area = previewPrintArea(sh);
            const contentWidth = sh.S.cols.reduce((width, _, col) =>
                area && (col < area.c1 || col > area.c2) ? width : width + wuToPx(columnWidth(sh.S, col)), 0);
            const availableWidth = Math.max(1, w - cfg.ml - cfg.mr) * 96 / 25.4;
            const scale = Math.min(cfg.scale / 100, availableWidth / contentWidth);
            const paperPx = w * 96 / 25.4;
            let viewZoom = 1;
            if (zoomMode === 'auto') {
                if (availPx > 0 && paperPx > availPx) viewZoom = Math.max(0.4, Math.floor((availPx / paperPx) * 100) / 100);
            } else {
                const parsed = parseFloat(zoomMode);
                if (Number.isFinite(parsed) && parsed > 0) viewZoom = parsed;
            }
            const paperZoomStyle = viewZoom !== 1 ? ';zoom:' + viewZoom : '';
            return '<div class="pv-sheet-wrap">' +
                '<div class="pv-sheet-banner no-print">工作表：' + escapeHtml(sh.name) + '（' + w + ' × ' + h + ' mm）</div>' +
                '<section class="paper ' + name + '" style="width:' + w + 'mm;min-height:' + h +
                'mm;padding:' + cfg.mt + 'mm ' + cfg.mr + 'mm ' + cfg.mb + 'mm ' + cfg.ml + 'mm' + paperZoomStyle + '">' +
                '<div style="width:' + contentWidth + 'px;zoom:' + scale + '">' +
                renderPreviewSheet(sh, previewCtx, area) + '</div></section></div>';
        });
        applyPageStyle(rules.join(''));
        const content = document.getElementById('previewContent');
        content.innerHTML = pages.join('');
        if (previewTarget === 'material_label') {
            content.querySelectorAll('.paper').forEach((paper, index) => {
                const cfg = sheets[index].S.page_setup || pageCfg;
                const [w, h] = pageDims(cfg);
                const box = paper.firstElementChild;
                box.style.marginInline = 'auto';
                // Fit wrapped rows and merged QR images to one label, including after image load.
                const fit = () => {
                    const available = paper.getBoundingClientRect().width * (h - cfg.mt - cfg.mb) / w;
                    const actual = box.getBoundingClientRect().height;
                    if (actual > available && available > 0) {
                        box.style.zoom = parseFloat(box.style.zoom) * available / actual;
                    }
                };
                box.querySelectorAll('img').forEach(img => img.addEventListener('load', fit, { once: true }));
                fit();
            });
        }
    }
    const previewZoomEl = document.getElementById('previewZoom');
    if (previewZoomEl) {
        previewZoomEl.onchange = () => { if (previewCtx) renderPreview(); };
    }
    function enterPreview() {
        exitEdit();
        const done = () => {
            document.getElementById('editorArea').style.display = 'none';
            document.getElementById('previewArea').style.display = 'block';
            renderPreview();
        };
        if (previewCtx) { done(); return; }
        WMS.api.get(PREVIEW_URL).then(function(res) {
            previewCtx = res.context || {};
            previewTarget = res.target_code || '';
            done();
        }).catch(function(err) {
            toast((err && err.message) || '预览数据加载失败', 'error');
        });
    }
    window.addEventListener('resize', () => {
        const pa = document.getElementById('previewArea');
        if (previewCtx && pa && pa.style.display === 'block') renderPreview();
    });
    document.getElementById('btnPreview').onclick = enterPreview;
    document.getElementById('btnExitPreview').onclick = () => {
        document.getElementById('previewArea').style.display = 'none';
        document.getElementById('editorArea').style.display = '';
        applyPageStyle();
    };
    document.getElementById('btnDoPrint').onclick = () => window.print();

    /* ==================== 初始化 ==================== */
    buildPlaceholders();
    applyPageStyle();
    loadGrid();

    // 冒烟测试钩子（生产无副作用，仅供自动化测试读取内部状态）
    window.__tplEditor = {
        getS: () => S,
        getSheets: () => sheets,
        getActiveIdx: () => activeIdx,
    };
})();
