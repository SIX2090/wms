/* WMS 统一 Excel 级单据表格编辑与双向复制粘贴引擎（无侵入外挂式）
 *
 * 设计原则：
 * 1. 纯外挂叠加：不改既有表单 DOM 结构与提交逻辑，100% 复用页面原有增删行、主档回填与重算回调；
 * 2. 零干扰原有录单：下拉联想打开或输入法组字时绝不抢按键；单格纯文本复制/粘贴直接放行原生行为；
 * 3. 全块原子校验：粘贴与批量填充先校验全块，任一格不合法则整块不写入并高亮定位首个出错单元格；
 * 4. 严禁 eval/Function：单格四则算式（如 =24*15）由纯递归下降解析器安全求值。
 */
(function (root) {
    'use strict';

    const MAX_PASTE_ROWS = 1000;
    const MAX_UNDO_STEPS = 25;
    const MATERIAL_LOOKUP_BATCH = 200;
    const draftMaterials = new WeakMap();

    // -------------------- 1. 纯函数工具（供 Node/CJS 直接单测） --------------------

    function parseTsv(text, maxRows = MAX_PASTE_ROWS, headerColumns = null) {
        const rows = [];
        let row = [];
        let cell = '';
        let quoted = false;
        const input = String(text == null ? '' : text).replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n');
        for (let i = 0; i < input.length; i++) {
            const ch = input[i];
            if (ch === '"' && (quoted || cell === '')) {
                if (quoted && input[i + 1] === '"') {
                    cell += '"';
                    i++;
                } else {
                    quoted = !quoted;
                }
            } else if (!quoted && (ch === '\t' || ch === '\n')) {
                row.push(cell);
                cell = '';
                if (ch === '\n') {
                    rows.push(row);
                    row = [];
                }
            } else {
                cell += ch;
            }
        }
        if (quoted) {
            throw new Error('单元格引号未闭合，请重新从 Excel 复制');
        }
        row.push(cell);
        rows.push(row);
        while (rows.length && rows[rows.length - 1].every(v => v === '')) {
            rows.pop();
        }
        if (!rows.length || rows.every(r => r.every(v => !v.trim()))) {
            throw new Error('剪贴板为空，请先复制需要粘贴的单元格');
        }
        if (rows.length > maxRows && !(rows.length === maxRows + 1 && headerColumns && isHeaderRow(rows[0], headerColumns))) {
            throw new Error('一次最多粘贴 ' + maxRows + ' 行，请分批粘贴');
        }
        return rows;
    }

    function toTsv(rows) {
        return rows.map(row => row.map(raw => {
            const value = String(raw == null ? '' : raw);
            return /[\t\n\r"]/.test(value) ? '"' + value.replace(/"/g, '""') + '"' : value;
        }).join('\t')).join('\r\n');
    }

    function toHalfWidth(text) {
        return String(text == null ? '' : text).replace(/[\uFF01-\uFF5E]/g, ch =>
            String.fromCharCode(ch.charCodeAt(0) - 0xFEE0)
        ).replace(/\u3000/g, ' ');
    }

    function cleanNumericText(raw) {
        const half = toHalfWidth(raw).trim();
        if (!half) return '';
        // 清洗货币符号（含负号在前如 -¥1,234.50）、千分位逗号、普通/不间断空格
        let cleaned = half.replace(/[\s\u00A0]+/g, '')
            .replace(/^([+-]?)[¥￥$€£]+/, '$1')
            .replace(/,/g, '');
        if (/^\.\d+$/.test(cleaned)) cleaned = '0' + cleaned;
        if (/^-\.\d+$/.test(cleaned)) cleaned = '-0' + cleaned.slice(1);
        if (/^\+/.test(cleaned)) cleaned = cleaned.slice(1);
        return cleaned;
    }

    function validateNumber(raw, rule, maxDecimals) {
        const cleaned = cleanNumericText(raw);
        if (cleaned === '') {
            if (rule === 'stocktake_nullable' || rule === 'optional_nonnegative' || rule === 'optional_positive') {
                return { ok: true, value: '' };
            }
            return { ok: false, error: '不能为空' };
        }
        const decimals = Number.isInteger(maxDecimals) && maxDecimals > 0 ? maxDecimals : 2;
        const pattern = rule === 'nonzero_signed'
            ? new RegExp('^-?(?:\\d+(?:\\.\\d{1,' + decimals + '})?)$')
            : new RegExp('^(?:\\d+(?:\\.\\d{1,' + decimals + '})?)$');
        if (!pattern.test(cleaned)) {
            return { ok: false, error: '须为有效数字，最多 ' + decimals + ' 位小数' };
        }
        const num = Number(cleaned);
        if (!Number.isFinite(num)) {
            return { ok: false, error: '数值超出范围' };
        }
        if ((rule === 'positive' || rule === 'optional_positive') && num <= 0) {
            return { ok: false, error: '须大于 0' };
        }
        if ((rule === 'nonnegative' || rule === 'optional_nonnegative' || rule === 'stocktake_nullable') && num < 0) {
            return { ok: false, error: '不能小于 0' };
        }
        if (rule === 'nonzero_signed' && num === 0) {
            return { ok: false, error: '不能为 0' };
        }
        return { ok: true, value: cleaned };
    }

    // 只暂存新录量价的十进制原文。公式、税率、BOM 用量沿用各自校验。
    const quantityKeys = new Set(['quantity', 'actual_stock', 'adjust_qty', 'scrap_quantity']);
    function needsReview(col, value) {
        return col.type === 'number' &&
            (quantityKeys.has(col.key) || ['price', 'estimated_price', 'amount', 'unit_cost'].includes(col.key)) &&
            /^-?\d+\.\d{3,}$/.test(value);
    }

    function planNumber(raw, col, review) {
        const cleaned = cleanNumericText(raw);
        const digits = review && needsReview(col, cleaned) ? cleaned.length : col.maxDecimals;
        return validateNumber(raw, col.numberRule || 'positive', digits);
    }

    function cleanTaxRateText(raw) {
        const half = toHalfWidth(raw).trim();
        if (!half) return { ok: true, value: '' };
        const isPercent = half.endsWith('%');
        const cleaned = cleanNumericText(isPercent ? half.slice(0, -1) : half);
        if (!cleaned || !/^\d+(?:\.\d+)?$/.test(cleaned)) {
            return { ok: false, error: '税率格式无效，请输入 0~1 小数或 0%~100% 百分比' };
        }
        let num = Number(cleaned);
        if (!Number.isFinite(num)) {
            return { ok: false, error: '税率超出范围' };
        }
        if (isPercent) num = num / 100;
        if (num < 0 || num > 1) {
            return { ok: false, error: '税率须在 0~1（或 0%~100%）之间' };
        }
        const formatted = String(Math.round((num + Number.EPSILON) * 10000) / 10000)
            .replace(/(\.\d*?[1-9])0+$/, '$1')
            .replace(/\.0+$/, '');
        return { ok: true, value: formatted };
    }

    function cleanDateText(raw) {
        const text = toHalfWidth(raw).trim();
        if (!text) return { ok: true, value: '' };
        const m = text.match(/^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$/);
        if (!m) {
            return { ok: false, error: '日期请使用 YYYY-MM-DD 格式' };
        }
        const year = Number(m[1]);
        const month = Number(m[2]);
        const day = Number(m[3]);
        const iso = String(year).padStart(4, '0') + '-' +
            String(month).padStart(2, '0') + '-' +
            String(day).padStart(2, '0');
        const date = new Date(iso + 'T00:00:00Z');
        if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== iso) {
            return { ok: false, error: '日期无效：' + text };
        }
        return { ok: true, value: iso };
    }

    function cleanBooleanText(raw) {
        const text = toHalfWidth(raw).trim().toLowerCase();
        if (['', '0', 'false', 'no', 'n', '否', '自有', '自有料'].includes(text)) {
            return { ok: true, value: false };
        }
        if (['1', 'true', 'yes', 'y', '是', '客供', '客供料', '√', '✓'].includes(text)) {
            return { ok: true, value: true };
        }
        return { ok: false, error: '布尔列请填 是/否' };
    }

    function roundHalfUp(num, decimals) {
        const dec = Number.isInteger(decimals) && decimals >= 0 ? decimals : 2;
        const factor = Math.pow(10, dec);
        const sign = num < 0 ? -1 : 1;
        const abs = Math.abs(num);
        const rounded = Math.floor(abs * factor + 0.5 + 1e-12) / factor;
        const res = sign * rounded;
        return Object.is(res, -0) ? 0 : res;
    }

    function formatDecimalFixed(num, decimals) {
        if (!Number.isFinite(num)) return null;
        const dec = Number.isInteger(decimals) && decimals >= 0 ? decimals : 2;
        const rounded = roundHalfUp(num, dec);
        if (!Number.isFinite(rounded)) return null;
        const fixed = rounded.toFixed(dec);
        if (/[eE]/.test(fixed)) return null;
        return fixed.replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '');
    }

    /**
     * 纯递归下降安全四则算式解析器（零 eval / 零 new Function）。
     * 仅接受以 '=' 开头的纯数字四则算式（如 '=24*15'、'=(10+2.5)*4'）。
     * 按列 maxDecimals（默认 2）执行对称 HALF_UP 舍入，限制嵌套深度 <= 16 与单次一元符。
     */
    function evaluateSimpleFormula(raw, maxDecimals) {
        const half = toHalfWidth(raw).trim();
        if (!half.startsWith('=')) return null;
        const expr = half.slice(1)
            .replace(/[×✕]/g, '*')
            .replace(/[÷]/g, '/')
            .replace(/\s+/g, '');
        if (!expr || expr.length > 120 || !/^[0-9.+\-*/()]+$/.test(expr)) {
            return null;
        }
        let pos = 0;
        let depth = 0;
        const MAX_PAREN_DEPTH = 16;

        function peek() { return expr[pos]; }
        function parseExpr() {
            let left = parseTerm();
            if (left === null) return null;
            while (peek() === '+' || peek() === '-') {
                const op = expr[pos++];
                const right = parseTerm();
                if (right === null) return null;
                left = op === '+' ? left + right : left - right;
            }
            return left;
        }
        function parseTerm() {
            let left = parseFactor(true);
            if (left === null) return null;
            while (peek() === '*' || peek() === '/') {
                const op = expr[pos++];
                const right = parseFactor(true);
                if (right === null) return null;
                if (op === '/' && right === 0) return null;
                left = op === '*' ? left * right : left / right;
            }
            return left;
        }
        function parseFactor(allowUnary) {
            if (allowUnary && peek() === '+') { pos++; return parseFactor(false); }
            if (allowUnary && peek() === '-') {
                pos++;
                const val = parseFactor(false);
                return val === null ? null : -val;
            }
            if (peek() === '(') {
                depth++;
                if (depth > MAX_PAREN_DEPTH) return null;
                pos++;
                const val = parseExpr();
                if (val === null || peek() !== ')') return null;
                pos++;
                depth--;
                return val;
            }
            const start = pos;
            let dotCount = 0;
            while (pos < expr.length && ((expr[pos] >= '0' && expr[pos] <= '9') || expr[pos] === '.')) {
                if (expr[pos] === '.') dotCount++;
                pos++;
            }
            if (pos === start || dotCount > 1) return null;
            const token = expr.slice(start, pos);
            if (token === '.') return null;
            const num = Number(token);
            return Number.isFinite(num) ? num : null;
        }

        const result = parseExpr();
        if (result === null || pos !== expr.length || !Number.isFinite(result)) return null;
        const dec = Number.isInteger(maxDecimals) && maxDecimals > 0 ? maxDecimals : 2;
        return formatDecimalFixed(result, dec);
    }

    /** 智能递增填充（支持末尾数字段如 PA03-01 -> PA03-02，保持前导零） */
    function incrementSeriesValue(base, step) {
        const text = String(base == null ? '' : base);
        if (!step) return text;
        const m = text.match(/^(.*?)(\d+)([^\d]*)$/);
        if (!m) return text;
        const prefix = m[1];
        const digits = m[2];
        const suffix = m[3];
        const nextNum = Number(digits) + step;
        if (!Number.isFinite(nextNum) || nextNum < 0) return text;
        const nextStr = String(nextNum).padStart(digits.length, '0');
        return prefix + nextStr + suffix;
    }

    /** 十进制缩放精确汇总（避免 0.1+0.2 浮点尾差，并防超大数整数溢出） */
    function summarizeNumericValues(values) {
        const SCALE = 10000;
        const SAFE_LIMIT = 1e11;
        let count = 0;
        let sumScaled = 0;
        let floatSum = 0;
        let useFloat = false;
        for (const raw of values) {
            const cleaned = cleanNumericText(raw);
            if (!cleaned || !/^-?\d+(?:\.\d+)?$/.test(cleaned)) continue;
            const num = Number(cleaned);
            if (!Number.isFinite(num)) continue;
            count++;
            floatSum += num;
            if (!useFloat) {
                if (Math.abs(num) > SAFE_LIMIT || Math.abs(sumScaled + num * SCALE) > Number.MAX_SAFE_INTEGER / 2) {
                    useFloat = true;
                } else {
                    sumScaled += Math.round(num * SCALE);
                }
            }
        }
        const sum = useFloat ? floatSum : (sumScaled / SCALE);
        const avg = count ? roundHalfUp(sum / count, 2) : 0;
        const fmt = (n, dec) => {
            const out = formatDecimalFixed(n, dec);
            return out === null ? String(n) : out;
        };
        return { count, sum: fmt(sum, 4), avg: fmt(avg, 2), sumNumber: sum };
    }

    function normalizeHeaderLabel(text) {
        return toHalfWidth(text).replace(/[\s*：:()（）/\\]+/g, '').toLowerCase();
    }

    function isHeaderRow(firstRow, columnDefs) {
        if (!Array.isArray(firstRow) || !firstRow.length || !Array.isArray(columnDefs) || !columnDefs.length) {
            return false;
        }
        let hits = 0;
        let nonEmpty = 0;
        const len = Math.min(firstRow.length, columnDefs.length);
        for (let i = 0; i < len; i++) {
            const raw = normalizeHeaderLabel(firstRow[i]);
            if (!raw) continue;
            nonEmpty++;
            const col = columnDefs[i];
            const aliases = [col.label || '', ...(col.headerAliases || [])].map(normalizeHeaderLabel).filter(Boolean);
            if (aliases.some(alias => raw === alias || (raw.length >= 2 && alias.includes(raw)))) {
                hits++;
            }
        }
        if (nonEmpty === 0) return false;
        if (nonEmpty === 1) return hits === 1;
        return hits >= 2 && hits >= Math.ceil(nonEmpty / 2);
    }

    /**
     * 核心粘贴规划（纯函数，不修改 DOM）：
     * - 支持单值平铺选区、矩阵按选区整倍平铺或从左上角展开；
     * - 跨单整行粘贴自动跳过只读/计算列；
     * - 全块原子预校验，任一格失败返回 { ok: false, errors }。
     */
    function planMatrixPaste(params) {
        const {
            text,
            visibleColumns,
            startColIndex,
            startRowIndex,
            selectionRect,
            isCellLocked,
            maxTotalRows = MAX_PASTE_ROWS,
        } = params;

        // 表头不占明细额度，去掉表头后仍按起始位置检查整单行数。
        let matrix;
        try {
            matrix = params.inputRows || parseTsv(text, maxTotalRows, visibleColumns.slice(startColIndex));
        } catch (error) {
            return { ok: false, errors: [{ row: startRowIndex + 1, col: '', message: error.message }] };
        }
        if (startColIndex < 0 || startColIndex >= visibleColumns.length) {
            return { ok: false, errors: [{ row: startRowIndex + 1, col: '', message: '请选择有效的表格单元格' }] };
        }

        const sliceCols = visibleColumns.slice(startColIndex);
        if (!params.inputRows && matrix.length > 1 && isHeaderRow(matrix[0], sliceCols)) {
            matrix = matrix.slice(1);
        } else if (!params.inputRows && matrix.length === 1 && isHeaderRow(matrix[0], sliceCols)) {
            return { ok: false, errors: [{ row: startRowIndex + 1, col: '', message: '仅复制了表头行，请包含明细数据后再粘贴' }] };
        }

        const srcRows = matrix.length;
        const srcCols = params.inputRows ? visibleColumns.length : Math.max(...matrix.map(r => r.length));

        let targetRows = srcRows;
        let targetCols = srcCols;
        if (selectionRect && selectionRect.rows >= 1 && selectionRect.cols >= 1) {
            const multiSelection = selectionRect.rows > 1 || selectionRect.cols > 1;
            if (multiSelection) {
                if (srcRows === 1 && srcCols === 1) {
                    // 单值粘贴进框选区域 → 平铺填满整个选区
                    targetRows = selectionRect.rows;
                    targetCols = selectionRect.cols;
                } else if (selectionRect.rows % srcRows === 0 && selectionRect.cols % srcCols === 0) {
                    // 选区为剪贴板尺寸整倍数 → 平铺填满选区（同 Excel）
                    targetRows = selectionRect.rows;
                    targetCols = selectionRect.cols;
                }
            }
        }

        if (startRowIndex + targetRows > maxTotalRows) {
            return {
                ok: false,
                errors: [{ row: startRowIndex + 1, col: '', message: '单据最多粘贴到 ' + maxTotalRows + ' 行，请分单录入' }]
            };
        }
        if (startColIndex + targetCols > visibleColumns.length) {
            return {
                ok: false,
                errors: [{
                    row: startRowIndex + 1,
                    col: '',
                    message: '粘贴列数（' + targetCols + '列）超出当前位置右侧可映射列数（' + (visibleColumns.length - startColIndex) + '列），请确认起始列'
                }]
            };
        }

        const patches = [];
        const errors = [];
        let editableWrittenCount = 0;

        for (let r = 0; r < targetRows; r++) {
            const absRow = startRowIndex + r;
            const rowPatch = { rowIndex: absRow, cells: [] };
            const srcRow = matrix[r % srcRows];
            for (let c = 0; c < targetCols; c++) {
                const absCol = startColIndex + c;
                const colDef = visibleColumns[absCol];
                const rawCell = c < srcRow.length ? srcRow[c % srcRow.length] : '';
                // 只读列 / 计算列自动跳过（支持跨单整行复制无缝贴入）
                if (!colDef || colDef.readonly) continue;
                if (typeof isCellLocked === 'function' && isCellLocked(absRow, colDef)) {
                    // 若只粘了这一锁定列则提示拒绝；多列整行复制时跳过锁定列防止篡改来源行
                    if (targetCols === 1) {
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」受来源单据锁定，不允许修改'
                        });
                    }
                    continue;
                }

                if (params.inputRows && c >= srcRow.length) {
                    errors.push({ row: absRow + 1, colIndex: absCol, message: '该行缺少「' + colDef.label + '」列，请核对' });
                    continue;
                }
                let processed = String(rawCell == null ? '' : rawCell).trim();
                if (processed.startsWith('=') && (colDef.type === 'number' || colDef.allowFormula)) {
                    const evalResult = evaluateSimpleFormula(processed, colDef.maxDecimals);
                    if (evalResult === null) {
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」算式格式无效：' + processed
                        });
                        continue;
                    }
                    processed = evalResult;
                }

                if (colDef.type === 'number') {
                    const check = planNumber(processed, colDef, params.reviewNumbers && !String(rawCell).trim().startsWith('='));
                    if (!check.ok) {
                        const negative = params.inputRows && /^-\d+(?:\.\d+)?$/.test(cleanNumericText(processed));
                        const reason = negative ? (colDef.numberRule === 'positive' ? '须大于 0' : '不能小于 0') : check.error;
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」' + reason
                        });
                        continue;
                    }
                    processed = check.value;
                } else if (colDef.type === 'tax_rate') {
                    const check = cleanTaxRateText(processed);
                    if (!check.ok) {
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」' + check.error
                        });
                        continue;
                    }
                    processed = check.value;
                } else if (colDef.type === 'date') {
                    const check = cleanDateText(processed);
                    if (!check.ok) {
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」' + check.error
                        });
                        continue;
                    }
                    processed = check.value;
                } else if (colDef.type === 'boolean') {
                    const check = cleanBooleanText(processed);
                    if (!check.ok) {
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」' + check.error
                        });
                        continue;
                    }
                    processed = check.value;
                } else {
                    const effectiveMaxLen = colDef.maxLength || (colDef.key === 'material_code' ? 100 : 0);
                    if (effectiveMaxLen && processed.length > effectiveMaxLen) {
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」超过 ' + effectiveMaxLen + ' 字符'
                        });
                        continue;
                    }
                }

                if (typeof colDef.validate === 'function') {
                    const customCheck = colDef.validate(processed, absRow, colDef);
                    if (customCheck && customCheck.ok === false) {
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」' + (customCheck.error || '格式无效')
                        });
                        continue;
                    }
                    if (typeof customCheck === 'string' && customCheck) {
                        errors.push({
                            row: absRow + 1,
                            colIndex: absCol,
                            col: colDef.label || colDef.key,
                            message: '第 ' + (absRow + 1) + ' 行「' + (colDef.label || colDef.key) + '」' + customCheck
                        });
                        continue;
                    }
                }

                const cell = { colIndex: absCol, colDef, value: processed };
                if (String(rawCell).trim().startsWith('=')) cell.formula = true;
                rowPatch.cells.push(cell);
                editableWrittenCount++;
            }
            if (rowPatch.cells.length) patches.push(rowPatch);
        }

        if (errors.length) {
            // 只用于查料。失败的计划绝不交给写入函数。
            if (params.inputRows) return { ok: false, errors, lookupPatches: patches, targetRows };
            return { ok: false, errors };
        }
        if (editableWrittenCount === 0) {
            return { ok: false, errors: [{ row: startRowIndex + 1, col: '', message: '目标区域均为只读或锁定列，未写入内容' }] };
        }
        return { ok: true, patches, targetRows, targetCols };
    }

    // -------------------- 2. DOM 外挂引擎（浏览器运行期） --------------------

    function notify(msg, type) {
        if (typeof root.showToast === 'function') {
            root.showToast(msg, type || 'info');
        }
    }

    function hasVisibleDropdown(doc) {
        const selectors = [
            '.material-dropdown',
            '.material-quick-dropdown',
            '.sc-material-dropdown',
            '.supplier-dropdown',
            '.material-menu',
            '.wms-contract-dropdown',
            '.contract-dropdown',
            '.picker-dropdown',
            '#customerDropdown',
            '.quick-select-dropdown',
            '.quick-select-panel',
            '.autocomplete-dropdown',
            '[role="listbox"]'
        ];
        const nodes = doc.querySelectorAll(selectors.join(','));
        for (const el of nodes) {
            if (!el || !el.isConnected) continue;
            if (el.hidden) continue;
            const style = el.style ? el.style.display : '';
            if (style === 'none') continue;
            if (style === 'block' || style === 'flex' || el.classList.contains('show') || el.classList.contains('open')) {
                return true;
            }
            if (typeof el.getClientRects === 'function' && el.getClientRects().length > 0 && el.offsetHeight > 0) {
                return true;
            }
        }
        return false;
    }

    function isElementVisible(el) {
        if (!el || el.hidden || el.classList.contains('d-none')) return false;
        if (el.style && el.style.display === 'none') return false;
        if (typeof root.getComputedStyle === 'function') {
            try {
                if (root.getComputedStyle(el).display === 'none') return false;
            } catch (_e) { /* 忽略离屏节点异常 */ }
        }
        return true;
    }

    function attach(config) {
        const doc = config.document || root.document;
        const table = typeof config.table === 'string' ? doc.getElementById(config.table) : config.table;
        if (!table) return null;
        if (table._wmsDocumentGridInstance) {
            table._wmsDocumentGridInstance.destroy();
        }
        const body = config.bodyId ? doc.getElementById(config.bodyId) : table.tBodies[0];
        if (!body) return null;

        const readonlyMode = !!config.readonly;
        const autoColumns = config.autoColumns !== undefined
            ? !!config.autoColumns
            : (readonlyMode && (!Array.isArray(config.columns) || !config.columns.length));
        const colMap = new Map();
        (config.columns || []).forEach(c => colMap.set(c.key, c));

        // 标记已由统一引擎接管，供旧监听器安全让权防双触发
        table.dataset.documentGridActive = '1';
        body.dataset.documentGridActive = '1';

        const listeners = [];
        function on(target, type, fn, opts) {
            target.addEventListener(type, fn, opts);
            listeners.push({ target, type, fn, opts });
        }

        let anchor = null;      // { rowIdx, colKey }
        let focusEnd = null;    // { rowIdx, colKey }
        let selectedCells = []; // TD 数组
        let selectionRect = null; // { r1, r2, c1, c2, rows, cols }
        let draggingSelect = false;
        let draggingFill = false;
        let draggingColumn = false;
        let fillPreviewCells = [];
        let fillTargetRect = null;
        let busyLookup = false;
        let activeReview = null;
        let revision = 0;
        let cellBeforeEditValue = new WeakMap();

        const undoStack = [];
        const redoStack = [];
        const errorHighlightTimers = new Set();
        let statusBarEl = null;
        let contextMenuEl = null;
        let internalClipboardText = '';
        const MAX_INSERT_ROWS = 100;
        let fillHandleEl = null;
        let lastDragRectKey = '';

        const bumpRevision = () => { revision++; };

        function isEnabled() {
            if (readonlyMode) return false;
            return typeof config.enabled === 'function' ? !!config.enabled() : true;
        }

        function getHeaderRow() {
            if (!table.tHead || !table.tHead.rows || !table.tHead.rows.length) return null;
            return table.tHead.rows[table.tHead.rows.length - 1];
        }

        function getHeaderLabel(th) {
            if (!th) return '';
            if (th.dataset && th.dataset.defaultLabel) return String(th.dataset.defaultLabel).trim();
            return String(th.textContent || '').replace(/[↕↑↓]/g, '').trim();
        }

        function inferHeaderKind(th) {
            if (!th) return 'skip';
            const key = (th.dataset && (th.dataset.columnKey || th.dataset.col)) || '';
            const label = getHeaderLabel(th);
            if (key === 'row_no' || key === 'seq' || label === '序' || label === '序号') return 'row_no';
            if (key === 'actions' || key === 'action' || key === 'select' || key === 'chk' || key === 'selection' || key === 'label') return 'skip';
            if (label === '操作' || label === '选择' || label === '标签' || label === '本次出库' || label === '本次入库' || label === '本次下推') return 'skip';
            if (typeof th.querySelector === 'function' && th.querySelector('input[type="checkbox"]')) return 'skip';
            return 'data';
        }

        function isDataRow(row) {
            if (!row || !row.cells || !row.cells.length) return false;
            if (row.classList && row.classList.contains('total-row')) return false;
            if (row.dataset && row.dataset.totalRow === 'true') return false;
            const cells = Array.from(row.cells);
            if (cells.some(c => (c.colSpan || 1) > 1)) return false;
            return true;
        }

        function getRows() {
            return Array.from(body.rows).filter(isDataRow);
        }

        function getVisibleColumns(row) {
            if (autoColumns) {
                const headerRow = getHeaderRow();
                const refCells = headerRow ? Array.from(headerRow.cells) : (row ? Array.from(row.cells) : []);
                const cols = [];
                refCells.forEach((th, idx) => {
                    if (!isElementVisible(th)) return;
                    const kind = inferHeaderKind(th);
                    if (kind !== 'data') return;
                    const dataKey = (th.dataset && (th.dataset.columnKey || th.dataset.col)) || '';
                    const key = dataKey || ('__col_' + idx);
                    const def = colMap.get(key);
                    cols.push(def ? Object.assign({ cellIndex: idx, hasDataKey: !!dataKey }, def) : {
                        key,
                        label: getHeaderLabel(th) || key,
                        readonly: true,
                        cellIndex: idx,
                        hasDataKey: !!dataKey
                    });
                });
                return cols;
            }
            const refRow = row || getRows()[0] || getHeaderRow();
            if (!refRow) return [];
            const cols = [];
            Array.from(refRow.cells).forEach(cell => {
                const key = cell.dataset ? cell.dataset.columnKey : '';
                if (!key || key === 'row_no' || key === 'actions' || key === 'select') return;
                if (!isElementVisible(cell)) return;
                const def = colMap.get(key);
                if (def) {
                    cols.push(def);
                } else {
                    // 未显式声明的可见列按只读列处理（保证跨单复制不丢列、跨单粘贴自动跳过）
                    const th = table.tHead ? table.tHead.querySelector('th[data-column-key="' + key + '"]') : null;
                    cols.push({
                        key,
                        label: th ? getHeaderLabel(th) : key,
                        readonly: true,
                    });
                }
            });
            return cols;
        }

        function getCell(row, colOrKey) {
            if (!row || !colOrKey) return null;
            const key = typeof colOrKey === 'string' ? colOrKey : colOrKey.key;
            if (key && !String(key).startsWith('__col_')) {
                const byKey = row.querySelector('td[data-column-key="' + key + '"]');
                if (byKey) return byKey;
            }
            if (typeof colOrKey === 'object' && typeof colOrKey.cellIndex === 'number') {
                return row.cells[colOrKey.cellIndex] || null;
            }
            if (typeof key === 'string' && key.startsWith('__col_')) {
                const idx = Number(key.slice(6));
                if (Number.isInteger(idx)) return row.cells[idx] || null;
            }
            return null;
        }

        function resolveCellKeyAndRole(cell) {
            if (!cell) return { role: 'skip', key: '' };
            const explicit = cell.dataset ? (cell.dataset.columnKey || cell.dataset.col || '') : '';
            if (explicit) {
                if (explicit === 'row_no' || explicit === 'seq') return { role: 'row_no', key: explicit };
                if (['actions', 'action', 'select', 'chk', 'selection', 'label'].includes(explicit)) {
                    return { role: 'skip', key: explicit };
                }
                return { role: 'data', key: explicit };
            }
            if (!autoColumns) return { role: 'skip', key: '' };
            const tr = cell.parentNode;
            const idx = tr && tr.cells ? Array.from(tr.cells).indexOf(cell) : -1;
            if (idx < 0) return { role: 'skip', key: '' };
            const headerRow = getHeaderRow();
            const th = headerRow && headerRow.cells ? headerRow.cells[idx] : null;
            const kind = th ? inferHeaderKind(th) : 'data';
            const thKey = th && th.dataset ? (th.dataset.columnKey || th.dataset.col || '') : '';
            return { role: kind, key: thKey || ('__col_' + idx) };
        }

        function getControl(cell, colDef) {
            if (!cell) return null;
            if (colDef && colDef.selector) {
                const found = cell.querySelector(colDef.selector);
                if (found) return found;
            }
            return cell.querySelector('input:not([type="hidden"]), select, textarea');
        }

        function readCellValue(row, colDef) {
            const cell = getCell(row, colDef);
            if (!cell) return '';
            if (typeof colDef.getValue === 'function') return String(colDef.getValue(row, cell) ?? '');
            const ctrl = getControl(cell, colDef);
            if (!ctrl) {
                if (cell.dataset && cell.dataset.value !== undefined && cell.dataset.value !== '') {
                    return String(cell.dataset.value).trim();
                }
                return String(cell.textContent || '')
                    .replace(/[¥￥]/g, '')
                    .replace(/\s+/g, ' ')
                    .trim();
            }
            if (ctrl.type === 'checkbox') return ctrl.checked ? '是' : '否';
            if (ctrl.tagName === 'SELECT') {
                const opt = ctrl.options && ctrl.selectedIndex >= 0 ? ctrl.options[ctrl.selectedIndex] : null;
                return ctrl.value ? String(opt ? opt.textContent.trim() : ctrl.value) : '';
            }
            return String(ctrl.value ?? '');
        }

        function isRowUsed(row) {
            const cols = getVisibleColumns(row);
            return cols.some(c => {
                if (!readonlyMode && c.readonly) return false;
                const val = readCellValue(row, c).trim();
                return val !== '' && val !== '0' && val !== '0.00' && val !== '否' && val !== '-';
            });
        }

        function isCellLocked(rowIdx, colDef, rows) {
            if (readonlyMode || !colDef || colDef.readonly) return true;
            const row = (rows || getRows())[rowIdx];
            if (!row) return false;
            if (typeof config.isCellLocked === 'function' && config.isCellLocked(row, colDef)) {
                return true;
            }
            const cell = getCell(row, colDef.key);
            const ctrl = getControl(cell, colDef);
            if (!ctrl) return true;
            if (ctrl.readOnly || ctrl.disabled) return true;
            return false;
        }

        function hideContextMenu() {
            if (contextMenuEl) {
                contextMenuEl.remove();
                contextMenuEl = null;
            }
        }

        function clearFillPreview() {
            fillPreviewCells.forEach(td => td.classList.remove('doc-grid-cell-fill-preview'));
            fillPreviewCells = [];
            fillTargetRect = null;
        }

        function removeFillHandle() {
            if (fillHandleEl && fillHandleEl.parentNode) {
                fillHandleEl.remove();
            }
            fillHandleEl = null;
        }

        function updateStatusBar() {
            if (selectedCells.length < 2) {
                if (statusBarEl) {
                    statusBarEl.remove();
                    statusBarEl = null;
                }
                return;
            }
            const values = [];
            const rowColsCache = new Map();
            selectedCells.forEach(td => {
                const row = td.closest('tr');
                if (!row) return;
                const resolved = resolveCellKeyAndRole(td);
                if (!autoColumns && colMap.has(resolved.key)) {
                    values.push(readCellValue(row, colMap.get(resolved.key)));
                    return;
                }
                let colsByKey = rowColsCache.get(row);
                if (!colsByKey) {
                    colsByKey = new Map();
                    getVisibleColumns(row).forEach(c => colsByKey.set(c.key, c));
                    rowColsCache.set(row, colsByKey);
                }
                const def = colsByKey.get(resolved.key) || colMap.get(resolved.key) || { key: resolved.key, readonly: true };
                values.push(readCellValue(row, def));
            });
            const summary = summarizeNumericValues(values);
            if (!statusBarEl) {
                statusBarEl = doc.createElement('div');
                statusBarEl.className = 'doc-grid-status-bar';
                doc.body.appendChild(statusBarEl);
            }
            statusBarEl.textContent = '';
            const makeTextNode = (txt) => {
                if (typeof doc.createTextNode === 'function') return doc.createTextNode(txt);
                const t = doc.createElement('span');
                t.textContent = txt;
                return t;
            };
            const appendMetric = (prefix, strongText, suffix) => {
                const span = doc.createElement('span');
                span.appendChild(makeTextNode(prefix));
                const strong = doc.createElement('strong');
                strong.textContent = String(strongText);
                span.appendChild(strong);
                if (suffix) span.appendChild(makeTextNode(suffix));
                statusBarEl.appendChild(span);
            };
            appendMetric('已选 ', selectedCells.length, ' 格');
            if (summary.count > 0) {
                appendMetric('数值 ', summary.count, '');
                appendMetric('求和 ', summary.sum, '');
                appendMetric('平均 ', summary.avg, '');
            }
        }

        function renderFillHandle() {
            removeFillHandle();
            if (!isEnabled() || !selectionRect || !selectedCells.length) return;
            const rows = getRows();
            const lastRow = rows[selectionRect.r2];
            if (!lastRow) return;
            const cols = getVisibleColumns(lastRow);
            const lastCol = cols[selectionRect.c2];
            if (!lastCol) return;
            const cornerCell = getCell(lastRow, lastCol.key);
            if (!cornerCell) return;
            fillHandleEl = doc.createElement('div');
            fillHandleEl.className = 'doc-grid-fill-handle';
            fillHandleEl.title = '拖动填充（向下/向右复制或序号递增）';
            cornerCell.appendChild(fillHandleEl);
        }

        function clearSelection() {
            selectedCells.forEach(td => {
                td.classList.remove('doc-grid-cell-selected', 'doc-grid-cell-anchor');
            });
            selectedCells = [];
            selectionRect = null;
            anchor = null;
            focusEnd = null;
            removeFillHandle();
            updateStatusBar();
        }

        function applyRectSelection(r1, c1, r2, c2) {
            const rows = getRows();
            if (!rows.length) { clearSelection(); return; }
            const cols = getVisibleColumns(rows[0]);
            if (!cols.length) { clearSelection(); return; }
            const minR = Math.max(0, Math.min(r1, r2));
            const maxR = Math.min(rows.length - 1, Math.max(r1, r2));
            const minC = Math.max(0, Math.min(c1, c2));
            const maxC = Math.min(cols.length - 1, Math.max(c1, c2));

            selectedCells.forEach(td => td.classList.remove('doc-grid-cell-selected', 'doc-grid-cell-anchor'));
            selectedCells = [];
            for (let r = minR; r <= maxR; r++) {
                for (let c = minC; c <= maxC; c++) {
                    const td = getCell(rows[r], cols[c]);
                    if (td) {
                        td.classList.add('doc-grid-cell-selected');
                        selectedCells.push(td);
                    }
                }
            }
            if (anchor && rows[anchor.rowIdx]) {
                const anchorCol = cols.find(c => c.key === anchor.colKey) || anchor.colKey;
                const anchorTd = getCell(rows[anchor.rowIdx], anchorCol);
                if (anchorTd) anchorTd.classList.add('doc-grid-cell-anchor');
            }
            selectionRect = {
                r1: minR, r2: maxR, c1: minC, c2: maxC,
                rows: maxR - minR + 1, cols: maxC - minC + 1
            };
            renderFillHandle();
            updateStatusBar();
        }

        function highlightErrorCell(rowIdx, colIdxOrKey) {
            const rows = getRows();
            const row = rows[rowIdx];
            if (!row) return;
            let td = null;
            if (typeof colIdxOrKey === 'string' && colIdxOrKey) {
                td = getCell(row, colIdxOrKey);
            } else if (typeof colIdxOrKey === 'number') {
                const cols = getVisibleColumns(row);
                const col = cols[colIdxOrKey];
                if (col) td = getCell(row, col);
            }
            if (!td) return;
            td.classList.add('doc-grid-cell-error');
            if (typeof td.scrollIntoView === 'function') {
                td.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }
            const timerId = setTimeout(() => {
                errorHighlightTimers.delete(timerId);
                td.classList.remove('doc-grid-cell-error');
            }, 3000);
            errorHighlightTimers.add(timerId);
        }

        // -------------------- 3. 撤销 / 重做快照栈 --------------------

        function captureSnapshot() {
            if (typeof config.captureSnapshot === 'function') {
                return config.captureSnapshot();
            }
            const rows = getRows();
            // 同一表格所有行的可见列结构一致，提到循环外避免 N*M 次 getComputedStyle 强制同步重排
            const sharedCols = rows.length ? getVisibleColumns(rows[0]) : [];
            return rows.map(row => {
                const cols = sharedCols.length ? sharedCols : getVisibleColumns(row);
                const values = {};
                cols.forEach(col => {
                    if (col.readonly) return;
                    const cell = getCell(row, col.key);
                    const ctrl = getControl(cell, col);
                    if (!ctrl) return;
                    values[col.key] = ctrl.type === 'checkbox' ? !!ctrl.checked : ctrl.value;
                });
                const extra = typeof config.captureRowMeta === 'function' ? config.captureRowMeta(row) : null;
                return {
                    materialId: row.dataset ? (row.dataset.materialId || '') : '',
                    counted: row.dataset ? row.dataset.counted : undefined,
                    values,
                    extra
                };
            });
        }

        function pushUndo(snapshot) {
            undoStack.push(snapshot);
            if (undoStack.length > MAX_UNDO_STEPS) undoStack.shift();
            redoStack.length = 0;
        }

        function restoreSnapshot(snapshot) {
            if (typeof config.restoreSnapshot === 'function') {
                config.restoreSnapshot(snapshot);
                markFormDirty();
                bumpRevision();
                return;
            }
            if (!Array.isArray(snapshot) || !snapshot.length) return;
            table.dataset.detailSortSuspend = '1';
            try {
                // 调整行数至快照行数（统一基于 getRows 跳过空态占位行）
                const currentRows = getRows();
                if (typeof config.createRow === 'function') {
                    for (let i = currentRows.length; i < snapshot.length; i++) config.createRow();
                }
                currentRows.slice(snapshot.length).forEach(row => row.remove());
                const targetRows = getRows();
                const sharedCols = targetRows.length ? getVisibleColumns(targetRows[0]) : [];
                snapshot.forEach((snapRow, idx) => {
                    const row = targetRows[idx];
                    if (!row) return;
                    const cols = sharedCols.length ? sharedCols : getVisibleColumns(row);
                    if (row.dataset) {
                        row.dataset.materialId = snapRow.materialId || '';
                        if (snapRow.counted !== undefined) row.dataset.counted = snapRow.counted;
                    }
                    if (typeof config.restoreRowMeta === 'function' && snapRow.extra) {
                        config.restoreRowMeta(row, snapRow.extra);
                    }
                    const codeCol = cols.find(c => c.key === 'material_code');
                    const codeVal = codeCol ? (snapRow.values.material_code || '') : '';
                    if (codeCol && typeof config.restoreMaterialCode === 'function') {
                        config.restoreMaterialCode(row, codeVal, snapRow);
                    }
                    cols.forEach(col => {
                        if (col.readonly) return;
                        if (!(col.key in snapRow.values)) return;
                        if (col.key === 'material_code' && typeof config.restoreMaterialCode === 'function') return;
                        const cell = getCell(row, col.key);
                        const ctrl = getControl(cell, col);
                        if (!ctrl || ctrl.readOnly || ctrl.disabled) return;
                        const nextVal = snapRow.values[col.key];
                        if (typeof col.setValue === 'function') {
                            col.setValue(row, cell, ctrl, nextVal);
                        } else if (ctrl.type === 'checkbox') {
                            ctrl.checked = !!nextVal;
                            ctrl.dispatchEvent(new Event('change', { bubbles: !config.batchInput }));
                            ctrl.dispatchEvent(new Event('input', { bubbles: !config.batchInput }));
                        } else if (ctrl.tagName === 'SELECT') {
                            ctrl.value = nextVal;
                            ctrl.dispatchEvent(new Event('change', { bubbles: !config.batchInput }));
                        } else {
                            ctrl.value = nextVal;
                            ctrl.dispatchEvent(new Event('input', { bubbles: !config.batchInput }));
                        }
                    });
                    if (typeof config.restoreRowMeta === 'function' && snapRow.extra) {
                        config.restoreRowMeta(row, snapRow.extra);
                    }
                    if (typeof config.recalcRow === 'function') config.recalcRow(row);
                });
                if (config.batchInput) table.dispatchEvent(new Event('input', { bubbles: true }));
                if (typeof config.renumberRows === 'function') config.renumberRows();
                if (typeof config.recalcTotal === 'function') config.recalcTotal();
            } finally {
                delete table.dataset.detailSortSuspend;
            }
            markFormDirty();
            bumpRevision();
        }

        function markFormDirty() {
            const form = table.closest('form');
            if (form) form.dataset.modified = 'true';
            // AUD-025：右键删行/粘贴/撤销等变更同步触发本地草稿自动保存，防止删行后刷新恢复草稿时旧行“复活”
            if (typeof window !== 'undefined' && window.WMS && window.WMS.activeDocumentDraft && typeof window.WMS.activeDocumentDraft.scheduleSave === 'function') {
                window.WMS.activeDocumentDraft.scheduleSave();
            }
        }

        function performUndo() {
            if (!isEnabled() || !undoStack.length) return false;
            const current = captureSnapshot();
            const prev = undoStack.pop();
            redoStack.push(current);
            restoreSnapshot(prev);
            notify('已撤销上一步表格操作', 'info');
            return true;
        }

        function performRedo() {
            if (!isEnabled() || !redoStack.length) return false;
            const current = captureSnapshot();
            const next = redoStack.pop();
            undoStack.push(current);
            restoreSnapshot(next);
            notify('已重做表格操作', 'info');
            return true;
        }

        // -------------------- 4. 写入与应用补丁（复用页面原有回调） --------------------

        function lookupMaterialFromMap(materialMap, code) {
            if (!materialMap || !(materialMap instanceof Map) || !code) return null;
            const trimmed = String(code).trim();
            if (!trimmed) return null;
            return materialMap.get(trimmed) || materialMap.get(trimmed.toLowerCase()) || null;
        }

        async function lookupMaterialsIfNeeded(patches) {
            if (typeof config.lookupMaterials !== 'function') {
                return { ok: true, map: new Map() };
            }
            const uniqueByLower = new Map();
            const codeLocations = [];
            patches.forEach(rp => {
                rp.cells.forEach(c => {
                    if (c.colDef.key === 'material_code' && c.value) {
                        const trimmed = String(c.value).trim();
                        const lower = trimmed.toLowerCase();
                        if (!uniqueByLower.has(lower)) uniqueByLower.set(lower, trimmed);
                        codeLocations.push({ code: trimmed, row: rp.rowIndex + 1, colIndex: c.colIndex, colKey: c.colDef.key });
                    }
                });
            });
            if (!uniqueByLower.size) return { ok: true, map: new Map() };
            if (typeof config.beforeMaterialLookup === 'function') {
                const preErr = config.beforeMaterialLookup();
                if (preErr) return { ok: false, error: preErr };
            }
            const uniqueCodes = Array.from(uniqueByLower.values());
            const found = await config.lookupMaterials(uniqueCodes, MATERIAL_LOOKUP_BATCH);
            if (!(found instanceof Map)) {
                return { ok: false, error: '物料查询结果无效，请重试' };
            }
            // 统一建立大小写不敏感索引（同时保留原键）
            const normalizedMap = new Map();
            found.forEach((mat, key) => {
                if (key) {
                    normalizedMap.set(String(key).trim(), mat);
                    normalizedMap.set(String(key).trim().toLowerCase(), mat);
                }
                if (mat && typeof mat.code === 'string' && mat.code.trim()) {
                    normalizedMap.set(mat.code.trim(), mat);
                    normalizedMap.set(mat.code.trim().toLowerCase(), mat);
                }
            });
            if (!config.allowUnknownMaterialCode) {
                const missing = codeLocations.filter(item => !lookupMaterialFromMap(normalizedMap, item.code));
                if (missing.length) {
                    const summary = missing.slice(0, 5)
                        .map(item => '第 ' + item.row + ' 行 ' + item.code)
                        .join('、') + (missing.length > 5 ? ' 等共 ' + missing.length + ' 项' : '');
                    return {
                        ok: false,
                        missing,
                        error: '物料不存在或已停用：' + summary,
                        firstError: { rowIdx: missing[0].row - 1, colIdx: missing[0].colIndex, colKey: missing[0].colKey }
                    };
                }
            }
            return { ok: true, map: normalizedMap };
        }

        // 仅改本次临时计划，纠错重试从原输入重建。整块确认前不增行、不派发输入事件。
        async function reviewNumbers(patches, rows, map, action) {
            const pending = [];
            const missing = new Set();
            for (const {rowIndex, cells} of patches) {
                for (const cell of cells) {
                    if (cell.formula || !needsReview(cell.colDef, cell.value)) continue;
                    const row = rows[rowIndex];
                    const read = key => cells.find(c => c.colDef.key === key)?.value ??
                        (row && colMap.has(key) ? readCellValue(row, colMap.get(key)) : '');
                    const quantity = quantityKeys.has(cell.colDef.key);
                    const code = quantity ? read('material_code').trim() : '';
                    const material = lookupMaterialFromMap(map, code);
                    if (code && material?.whole_quantity == null) missing.add(code);
                    pending.push({rowIndex, row, cell, quantity, code, material, read});
                }
            }
            if (!pending.length) return { ok: true };
            // 仅填数量时物料可能来自原行，按编码去重后补查，禁用价格。
            const extra = missing.size ? await createMaterialLookup({
                requireWarehouse: false, quantityOnly: true
            }).lookupMaterials([...missing]) : null;
            const errors = [];
            const changes = [];
            for (const {rowIndex, row, cell, quantity, code, material, read} of pending) {
                const {value, colDef, colIndex} = cell;
                const col = colDef.label || colDef.key;
                const prefix = '第 ' + (rowIndex + 1) + ' 行「' + col + '」';
                const reject = reason => errors.push({row: rowIndex + 1, colIndex, col, message: prefix + reason});
                if (row?.dataset.savedState === 'saved' || (quantity && (row?.dataset.salesSourceId ||
                    row?.dataset.sourcePurchaseOrderItemId || row?.querySelector('[data-legacy-quantity]') ||
                    row?.querySelector('.line-source-in-item-id')?.value))) {
                    reject('请按来源明细核对，不自动舍入');
                    continue;
                }
                if (quantity) {
                    const whole = material?.whole_quantity ?? lookupMaterialFromMap(extra, code)?.whole_quantity;
                    const box = read('box_no').trim();
                    if (code && whole == null && !config.allowUnknownMaterialCode) {
                        reject('无法核实物料，请重新选料');
                        continue;
                    }
                    if (((whole || box || read('unit').trim() === '台') && /\.\d*[1-9]/.test(value)) ||
                        (box && Number(value) !== 1)) {
                        reject('设备必须整台，每个箱号只能有一台');
                        continue;
                    }
                }
                let rounded;
                try {
                    rounded = root.WMSMoney.round(value).toFixed(2);
                } catch (err) {
                    if (!(err instanceof RangeError)) throw err;
                    reject(err.message);
                    continue;
                }
                const check = validateNumber(rounded, colDef.numberRule || 'positive', 2);
                const detail = value + ' → ' + rounded;
                if (!check.ok) {
                    reject(detail + '，' + check.error);
                    continue;
                }
                changes.push(prefix + detail);
                if (quantity) cell.originalQuantity = value;
                cell.value = rounded;
            }
            if (errors.length) return {ok: false, errors};
            const message = '以下数值将按两位小数四舍五入，确认后才填入单据。\n' + changes.join('\n');
            return {ok: await root.WMS.confirmDecimalReview(message, action)};
        }

        function applyPatchesToDom(patches, materialMap) {
            const snapshot = captureSnapshot();
            let maxRowIndex = 0;
            patches.forEach(rp => { if (rp.rowIndex > maxRowIndex) maxRowIndex = rp.rowIndex; });
            table.dataset.detailSortSuspend = '1';
            try {
                if (typeof config.createRow === 'function') {
                    for (let i = getRows().length; i <= maxRowIndex; i++) config.createRow();
                }
                const targetRows = getRows();
                patches.forEach(rp => {
                    const row = targetRows[rp.rowIndex];
                    if (!row) return;
                    // 先处理物料编码列（确保后续覆盖数量/单价不被主档默认值冲掉！）
                    const codeCell = rp.cells.find(c => c.colDef.key === 'material_code');
                    if (codeCell) {
                        const codeVal = codeCell.value;
                        if (!codeVal) {
                            if (typeof config.clearMaterial === 'function') config.clearMaterial(row);
                            else {
                                const ctrl = getControl(getCell(row, 'material_code'), codeCell.colDef);
                                if (ctrl) ctrl.value = '';
                            }
                        } else {
                            const mat = lookupMaterialFromMap(materialMap, codeVal);
                            if (mat && typeof config.fillMaterial === 'function') {
                                config.fillMaterial(row, mat);
                            } else if (typeof config.setRawMaterialCode === 'function') {
                                config.setRawMaterialCode(row, codeVal);
                            } else {
                                const ctrl = getControl(getCell(row, 'material_code'), codeCell.colDef);
                                if (ctrl) ctrl.value = codeVal;
                            }
                        }
                    }
                    rp.cells.forEach(c => {
                        if (c.colDef.key === 'material_code') return;
                        const cell = getCell(row, c.colDef.key);
                        const ctrl = getControl(cell, c.colDef);
                        if (!ctrl || ctrl.readOnly || ctrl.disabled) return;
                        if (typeof c.colDef.setValue === 'function') {
                            c.colDef.setValue(row, cell, ctrl, c.value);
                        } else if (ctrl.type === 'checkbox') {
                            ctrl.checked = !!c.value;
                            ctrl.dispatchEvent(new Event('change', { bubbles: !config.batchInput }));
                        } else if (ctrl.tagName === 'SELECT') {
                            const targetText = String(c.value ?? '').trim().toLowerCase();
                            let matchedVal = '';
                            if (targetText && ctrl.options) {
                                const opts = Array.from(ctrl.options);
                                const exact = opts.find(o =>
                                    String(o.value || '').trim().toLowerCase() === targetText ||
                                    String(o.textContent || '').trim().toLowerCase() === targetText
                                ) || opts.find(o =>
                                    o.value && String(o.textContent || '').trim().toLowerCase().includes(targetText)
                                );
                                if (exact) matchedVal = exact.value;
                            }
                            ctrl.value = matchedVal;
                            ctrl.dispatchEvent(new Event('change', { bubbles: !config.batchInput }));
                        } else {
                            ctrl.value = c.value;
                        }
                        if (c.colDef.key === 'actual_stock' && row.dataset) {
                            row.dataset.counted = String(c.value !== '');
                        }
                        ctrl.dispatchEvent(new Event('input', { bubbles: !config.batchInput }));
                        if (c.originalQuantity) root.WMS.rememberQuantity?.(ctrl, c.originalQuantity, c.value);
                    });
                    if (typeof config.afterRowPatch === 'function') {
                        config.afterRowPatch(row, rp.cells);
                    }
                    if (typeof config.recalcRow === 'function') config.recalcRow(row);
                });
                if (config.batchInput) table.dispatchEvent(new Event('input', { bubbles: true }));
                if (typeof config.renumberRows === 'function') config.renumberRows();
                if (typeof config.recalcTotal === 'function') config.recalcTotal();
            } finally {
                delete table.dataset.detailSortSuspend;
            }
            markFormDirty();
            pushUndo(snapshot);
            bumpRevision();
        }

        async function executePaste(text, startCell) {
            if (!isEnabled()) return false;
            if (busyLookup) {
                notify('正在查询物料档案，请稍候再粘贴', 'info');
                return false;
            }
            const row = startCell.closest('tr');
            const rows = getRows();
            const startRowIdx = rows.indexOf(row);
            const cols = getVisibleColumns(row);
            const startColIdx = cols.findIndex(c => c.key === startCell.dataset.columnKey);
            if (startRowIdx < 0 || startColIdx < 0) return false;

            const custom = config.resolvePasteColumns?.(text, cols, startColIdx);
            if (custom?.error) {
                notify('粘贴未执行：' + custom.error, 'warning');
                return false;
            }
            const effectiveCols = custom?.columns || cols;
            const effectiveStartCol = custom?.startColIndex ?? startColIdx;

            // 整批导入按源数据行数写入，不在旧选区内重复平铺。
            const rectForPlan = !custom?.validateTarget && selectionRect &&
                startRowIdx === selectionRect.r1 &&
                startColIdx === selectionRect.c1
                ? { rows: selectionRect.rows, cols: selectionRect.cols }
                : null;

            if (activeReview) return false;
            const ticket = revision;
            const contextSnapshot = typeof config.captureContext === 'function' ? config.captureContext() : null;
            let closed = false;

            function warn(message) {
                if (activeReview) activeReview.update([], message);
                else notify(message, 'warning');
                return false;
            }

            function contextValid() {
                return !closed && body.isConnected && revision === ticket && isEnabled() &&
                    (typeof config.contextUnchanged !== 'function' || config.contextUnchanged(contextSnapshot));
            }

            // 核对期间沿用最初的仓库、行身份及栏目映射，重试时不能重新认领已变更的单据。
            function targetsValid(targetRows) {
                if (!custom?.validateTarget) return true;
                const current = getRows();
                if (current.length !== rows.length || current.some((target, i) => target !== rows[i])) {
                    return warn('明细行已变化，请核对后重新粘贴');
                }
                const end = Math.min(current.length, startRowIdx + targetRows);
                for (let rowIndex = startRowIdx; rowIndex < end; rowIndex++) {
                    const target = current[rowIndex];
                    const reason = custom.validateTarget(target);
                    const locked = effectiveCols.find(col => isCellLocked(rowIndex, col, current) ||
                        !isElementVisible(getCell(target, col.key)));
                    if (reason || locked) {
                        return warn('第 ' + (rowIndex + 1) + ' 行' + (reason || '「' + locked.label + '」不可写'));
                    }
                }
                return true;
            }

            function reviewErrors(errors, message) {
                if (activeReview) {
                    activeReview.update(errors, message);
                } else {
                    activeReview = custom.openReview({
                        text, rows: custom.reviewRows, columns: effectiveCols, headerRows: custom.headerRows,
                        startRow: startRowIdx + 1, errors, message, retry: attempt,
                        onClose() { closed = true; activeReview = null; }
                    });
                }
                return false;
            }

            async function attempt(inputRows) {
                if (closed || busyLookup) return false;
                const stale = '页面状态或仓库已变化，请核对后重新粘贴';
                if (inputRows && !contextValid()) return warn(stale);
                const plan = planMatrixPaste({
                    text, inputRows, reviewNumbers: true,
                    visibleColumns: effectiveCols,
                    startColIndex: effectiveStartCol,
                    startRowIndex: startRowIdx,
                    selectionRect: rectForPlan,
                    isCellLocked: (rIdx, colDef) => isCellLocked(rIdx, colDef, rows),
                    maxTotalRows: config.maxPasteRows || MAX_PASTE_ROWS
                });

                if (!plan.ok && !plan.lookupPatches) {
                    const top = plan.errors.slice(0, 5).map(e => e.message).join('；') +
                        (plan.errors.length > 5 ? ' 等共 ' + plan.errors.length + ' 处错误' : '');
                    notify('粘贴未执行：' + top, 'warning');
                    if (plan.errors[0] && typeof plan.errors[0].colIndex === 'number') {
                        const errColKey = effectiveCols[plan.errors[0].colIndex]?.key;
                        highlightErrorCell(plan.errors[0].row - 1, errColKey || plan.errors[0].colIndex);
                    }
                    return false;
                }
                if (!targetsValid(plan.targetRows)) return false;
                busyLookup = true;
                let lookup;
                try {
                    lookup = await lookupMaterialsIfNeeded(plan.ok ? plan.patches : plan.lookupPatches);
                    if (closed) return false;
                    if (!contextValid()) return warn(stale);
                    if (!targetsValid(plan.targetRows)) return false;
                    if (inputRows && custom.openReview && (!plan.ok || !lookup.ok)) {
                        const errors = [...(plan.errors || [])];
                        for (const item of lookup.missing || []) {
                            errors.push({ row: item.row, colIndex: item.colIndex, message: '物料不存在或已停用' });
                        }
                        return reviewErrors(errors, lookup.missing ? '' : lookup.error);
                    }
                    if (!plan.ok) return warn(plan.errors[0].message);
                    if (!lookup.ok) {
                        notify(lookup.error, 'danger');
                        if (lookup.firstError) {
                            highlightErrorCell(lookup.firstError.rowIdx, lookup.firstError.colKey || lookup.firstError.colIdx);
                        }
                        return false;
                    }
                    const review = await reviewNumbers(plan.patches, rows, lookup.map, '粘贴');
                    if (!contextValid()) return warn(stale);
                    if (!targetsValid(plan.targetRows)) return false;
                    if (review.errors) {
                        if (inputRows && custom.openReview) return reviewErrors(review.errors, '');
                        const error = review.errors[0];
                        highlightErrorCell(error.row - 1, effectiveCols[error.colIndex].key);
                        return warn(error.message);
                    }
                    if (!review.ok) return false;
                    applyPatchesToDom(plan.patches, lookup.map);
                    // 选中刚粘贴的区域便于核对或立即 Ctrl+Z（兼容自定义映射列跨越只读列的场景）
                    const currentRows = getRows();
                    const endR = Math.min(currentRows.length - 1, startRowIdx + plan.targetRows - 1);
                    const latestCols = getVisibleColumns(currentRows[startRowIdx] || row);
                    const mapped = effectiveCols.slice(effectiveStartCol, effectiveStartCol + plan.targetCols)
                        .map(col => latestCols.findIndex(c => c.key === col.key)).filter(i => i >= 0);
                    const minSelC = mapped.length ? Math.min(...mapped) : startColIdx;
                    const maxSelC = mapped.length ? Math.max(...mapped) : startColIdx;
                    anchor = { rowIdx: startRowIdx, colKey: latestCols[minSelC]?.key || cols[startColIdx].key };
                    focusEnd = { rowIdx: endR, colKey: latestCols[maxSelC]?.key || cols[startColIdx].key };
                    applyRectSelection(startRowIdx, minSelC, endR, maxSelC);
                    notify('已粘贴 ' + plan.patches.length + ' 行（可按 Ctrl+Z 撤销）', 'success');
                    return true;
                } catch (err) {
                    if (closed) return false;
                    if (!lookup && inputRows && custom.openReview && contextValid() && targetsValid(plan.targetRows)) {
                        return reviewErrors(plan.errors || [], '物料查询失败，请稍后重新校验。');
                    }
                    return warn('粘贴失败：' + (err && err.message ? err.message : '网络异常'));
                } finally {
                    busyLookup = false;
                }
            }
            return attempt(custom?.reviewRows);
        }

        function clearSelectedCells() {
            if (!isEnabled() || !selectedCells.length) return false;
            const snapshot = captureSnapshot();
            let changed = 0;
            const touchedRows = new Set();
            selectedCells.forEach(td => {
                const row = td.closest('tr');
                const rowIdx = getRows().indexOf(row);
                const colDef = colMap.get(td.dataset.columnKey);
                if (!colDef || isCellLocked(rowIdx, colDef)) return;
                const ctrl = getControl(td, colDef);
                if (!ctrl) return;
                if (colDef.key === 'material_code' && typeof config.clearMaterial === 'function') {
                    if (ctrl.value) {
                        config.clearMaterial(row);
                        changed++;
                        touchedRows.add(row);
                    }
                    return;
                }
                if (ctrl.type === 'checkbox') {
                    if (ctrl.checked) {
                        ctrl.checked = false;
                        ctrl.dispatchEvent(new Event('change', { bubbles: true }));
                        ctrl.dispatchEvent(new Event('input', { bubbles: true }));
                        changed++;
                        touchedRows.add(row);
                    }
                } else if (ctrl.tagName === 'SELECT') {
                    if (ctrl.value !== '') {
                        if (typeof colDef.setValue === 'function') colDef.setValue(row, td, ctrl, '');
                        else {
                            ctrl.value = '';
                            ctrl.dispatchEvent(new Event('change', { bubbles: true }));
                        }
                        changed++;
                        touchedRows.add(row);
                    }
                } else if (ctrl.value !== '') {
                    if (typeof colDef.setValue === 'function') {
                        colDef.setValue(row, td, ctrl, '');
                    } else {
                        ctrl.value = '';
                        if (colDef.key === 'actual_stock' && row.dataset) row.dataset.counted = 'false';
                        ctrl.dispatchEvent(new Event('input', { bubbles: true }));
                    }
                    changed++;
                    touchedRows.add(row);
                }
            });
            if (!changed) return false;
            touchedRows.forEach(row => {
                if (typeof config.recalcRow === 'function') config.recalcRow(row);
            });
            if (typeof config.recalcTotal === 'function') config.recalcTotal();
            markFormDirty();
            pushUndo(snapshot);
            bumpRevision();
            notify('已清空 ' + changed + ' 个单元格（可按 Ctrl+Z 撤销）', 'info');
            return true;
        }

        function validateValueForFill(rawVal, colDef, rowIdx) {
            let processed = String(rawVal == null ? '' : rawVal).trim();
            if (colDef.type === 'number') {
                const check = planNumber(processed, colDef, true);
                if (!check.ok) return { ok: false, error: check.error };
                processed = check.value;
            } else if (colDef.type === 'tax_rate') {
                const check = cleanTaxRateText(processed);
                if (!check.ok) return { ok: false, error: check.error };
                processed = check.value;
            } else if (colDef.type === 'date') {
                const check = cleanDateText(processed);
                if (!check.ok) return { ok: false, error: check.error };
                processed = check.value;
            } else if (colDef.type === 'boolean') {
                const check = cleanBooleanText(processed);
                if (!check.ok) return { ok: false, error: check.error };
                processed = check.value;
            } else {
                const effectiveMaxLen = colDef.maxLength || (colDef.key === 'material_code' ? 100 : 0);
                if (effectiveMaxLen && processed.length > effectiveMaxLen) {
                    return { ok: false, error: '超过 ' + effectiveMaxLen + ' 字符' };
                }
            }
            if (typeof colDef.validate === 'function') {
                const customCheck = colDef.validate(processed, rowIdx, colDef);
                if (customCheck && customCheck.ok === false) {
                    return { ok: false, error: customCheck.error || '格式无效' };
                }
                if (typeof customCheck === 'string' && customCheck) {
                    return { ok: false, error: customCheck };
                }
            }
            return { ok: true, value: processed };
        }

        async function fillSelection(direction, seriesIncrement) {
            if (!isEnabled() || !selectionRect) return false;
            if (busyLookup) {
                notify('正在查询物料档案，请稍候再填充', 'info');
                return false;
            }
            const { r1, r2, c1, c2 } = selectionRect;
            if (direction === 'down' && r2 <= r1) return false;
            if (direction === 'right' && c2 <= c1) return false;
            const rows = getRows();
            if (!rows[r1]) return false;
            const cols = getVisibleColumns(rows[r1]);
            const patches = [];
            const errors = [];
            if (direction === 'down') {
                for (let r = r1 + 1; r <= r2; r++) {
                    const rowPatch = { rowIndex: r, cells: [] };
                    for (let c = c1; c <= c2; c++) {
                        const colDef = cols[c];
                        if (!colDef || isCellLocked(r, colDef)) continue;
                        const baseVal = readCellValue(rows[r1], colDef);
                        // 仅白名单显式声明 allowSeries: true 的编号列允许拖动递增，防止误递增物料编码/仓库/单位
                        const candidate = seriesIncrement && colDef.allowSeries === true
                            ? incrementSeriesValue(baseVal, r - r1)
                            : baseVal;
                        const checked = validateValueForFill(candidate, colDef, r);
                        if (!checked.ok) {
                            errors.push({
                                row: r + 1,
                                colKey: colDef.key,
                                message: '第 ' + (r + 1) + ' 行「' + (colDef.label || colDef.key) + '」' + checked.error
                            });
                            continue;
                        }
                        rowPatch.cells.push({ colIndex: c, colDef, value: checked.value });
                    }
                    if (rowPatch.cells.length) patches.push(rowPatch);
                }
            } else {
                for (let r = r1; r <= r2; r++) {
                    const rowPatch = { rowIndex: r, cells: [] };
                    const baseCol = cols[c1];
                    const baseVal = readCellValue(rows[r], baseCol);
                    for (let c = c1 + 1; c <= c2; c++) {
                        const colDef = cols[c];
                        if (!colDef || isCellLocked(r, colDef)) continue;
                        const checked = validateValueForFill(baseVal, colDef, r);
                        if (!checked.ok) continue;
                        rowPatch.cells.push({ colIndex: c, colDef, value: checked.value });
                    }
                    if (rowPatch.cells.length) patches.push(rowPatch);
                }
            }
            if (errors.length) {
                const top = errors.slice(0, 5).map(e => e.message).join('；');
                notify('填充未执行：' + top, 'warning');
                highlightErrorCell(errors[0].row - 1, errors[0].colKey);
                return false;
            }
            if (!patches.length) return false;
            const ticket = revision;
            const contextSnapshot = typeof config.captureContext === 'function' ? config.captureContext() : null;
            busyLookup = true;
            try {
                const lookup = await lookupMaterialsIfNeeded(patches);
                if (!body.isConnected || revision !== ticket || !isEnabled() ||
                    (typeof config.contextUnchanged === 'function' && !config.contextUnchanged(contextSnapshot))) {
                    notify('页面状态或仓库已变化，请核对后重新填充', 'warning');
                    return false;
                }
                if (!lookup.ok) {
                    notify(lookup.error, 'danger');
                    if (lookup.firstError) {
                        highlightErrorCell(lookup.firstError.rowIdx, lookup.firstError.colKey || lookup.firstError.colIdx);
                    }
                    return false;
                }
                const review = await reviewNumbers(patches, rows, lookup.map, '填充');
                if (review.errors) notify(review.errors[0].message, 'warning');
                if (!review.ok) return false;
                if (!body.isConnected || revision !== ticket || !isEnabled() ||
                    (typeof config.contextUnchanged === 'function' && !config.contextUnchanged(contextSnapshot))) {
                    notify('页面状态或仓库已变化，请核对后重新填充', 'warning');
                    return false;
                }
                applyPatchesToDom(patches, lookup.map);
                notify('已填充完成（可按 Ctrl+Z 撤销）', 'success');
                return true;
            } catch (err) {
                notify('填充失败：' + (err && err.message ? err.message : '网络异常'), 'danger');
                return false;
            } finally {
                busyLookup = false;
            }
        }

        function getSelectedTsv() {
            if (!selectionRect) return '';
            const rows = getRows();
            const out = [];
            for (let r = selectionRect.r1; r <= selectionRect.r2; r++) {
                const row = rows[r];
                if (!row) continue;
                const cols = getVisibleColumns(row);
                const line = [];
                for (let c = selectionRect.c1; c <= selectionRect.c2; c++) {
                    const colDef = cols[c];
                    if (!colDef) continue;
                    line.push(readCellValue(row, colDef));
                }
                out.push(line);
            }
            return toTsv(out);
        }

        function writeClipboardFallback(text) {
            const ta = doc.createElement('textarea');
            const prev = doc.activeElement;
            ta.value = text;
            ta.style.cssText = 'position:fixed;left:-9999px;top:0';
            doc.body.appendChild(ta);
            let ok = false;
            try {
                ta.select();
                ok = doc.execCommand('copy') === true;
            } catch (_e) { ok = false; }
            ta.remove();
            if (prev && typeof prev.focus === 'function') prev.focus();
            return ok;
        }

        async function copySelectionToClipboard() {
            const tsv = getSelectedTsv();
            if (!tsv) return false;
            internalClipboardText = tsv;
            let ok = false;
            try {
                if (root.navigator && root.navigator.clipboard && root.navigator.clipboard.writeText) {
                    await root.navigator.clipboard.writeText(tsv);
                    ok = true;
                }
            } catch (_e) { ok = false; }
            if (!ok) ok = writeClipboardFallback(tsv);
            if (ok) notify('已复制选中区域（可直接右键粘贴，或粘贴到 Excel/其他单据）', 'success');
            else notify('已暂存至表格剪贴板（可直接右键粘贴或按 Ctrl+C 复制到外部）', 'info');
            return true;
        }

        function focusCell(rowIdx, colIdx, selectAll) {
            const rows = getRows();
            if (rowIdx < 0 || rowIdx >= rows.length) return;
            const cols = getVisibleColumns(rows[rowIdx]);
            if (colIdx < 0 || colIdx >= cols.length) return;
            const td = getCell(rows[rowIdx], cols[colIdx].key);
            if (!td) return;
            anchor = { rowIdx, colKey: cols[colIdx].key };
            focusEnd = { rowIdx, colKey: cols[colIdx].key };
            applyRectSelection(rowIdx, colIdx, rowIdx, colIdx);
            const ctrl = getControl(td, cols[colIdx]);
            if (ctrl && typeof ctrl.focus === 'function') {
                ctrl.focus();
                if (selectAll && typeof ctrl.select === 'function' && ctrl.type !== 'checkbox') {
                    ctrl.select();
                }
            }
        }

        function findNextEditableCol(row, startColIdx, delta) {
            const cols = getVisibleColumns(row);
            const rowIdx = getRows().indexOf(row);
            for (let c = startColIdx + delta; c >= 0 && c < cols.length; c += delta) {
                if (!isCellLocked(rowIdx, cols[c])) return c;
            }
            return -1;
        }

        // -------------------- 5. 行级操作（WPS 风格批量插行 / 批量复制 / 兜底删除） --------------------

        function clampInsertCount(rawCount) {
            const n = parseInt(String(rawCount == null ? '1' : rawCount).trim(), 10);
            if (!Number.isFinite(n) || n < 1) return 1;
            return Math.min(MAX_INSERT_ROWS, n);
        }

        function focusFirstEditableInRow(row) {
            if (!row) return;
            const target = row.querySelector('.material-code, .material-input, input:not([type="hidden"]):not([readonly]):not([disabled]), select:not([disabled])');
            if (target && typeof target.focus === 'function') target.focus();
        }

        function insertRowRelative(refRow, offset, count) {
            return insertRowsRelative(refRow, offset, count);
        }

        function insertRowsRelative(refRow, offset, rawCount) {
            if (!isEnabled()) return [];
            const count = clampInsertCount(rawCount);
            const rowActions = config.rowActions || {};
            const customBatch = offset === 0 ? rowActions.insertAbove : rowActions.insertBelow;
            const snapshot = captureSnapshot();
            let inserted = [];

            if (typeof customBatch === 'function') {
                const res = customBatch(refRow, count);
                if (Array.isArray(res)) inserted = res;
                else if (res) inserted = [res];
                markFormDirty();
                pushUndo(snapshot);
                bumpRevision();
                if (inserted[0]) focusFirstEditableInRow(inserted[0]);
                notify((offset === 0 ? '已在上方插入 ' : '已在下方插入 ') + count + ' 行（可按 Ctrl+Z 撤销）', 'success');
                return inserted;
            }

            if (typeof config.createRow !== 'function') {
                // 回退至老式单行 rowActions 回调循环（兼容仅传 rowActions 未传 createRow 的页面）
                const fallbackFn = offset === 0 ? rowActions.insert : rowActions.add;
                if (typeof fallbackFn !== 'function') return [];
                for (let i = 0; i < count; i++) {
                    const r = fallbackFn(refRow);
                    if (r) inserted.push(r);
                }
                markFormDirty();
                pushUndo(snapshot);
                bumpRevision();
                notify((offset === 0 ? '已在上方插入 ' : '已在下方插入 ') + count + ' 行（可按 Ctrl+Z 撤销）', 'success');
                return inserted;
            }

            const anchorNode = refRow
                ? (offset === 0 ? refRow : refRow.nextElementSibling)
                : null;
            table.dataset.detailSortSuspend = '1';
            try {
                for (let i = 0; i < count; i++) {
                    const newRow = config.createRow();
                    if (!newRow) break;
                    if (anchorNode && body.contains(anchorNode)) {
                        body.insertBefore(newRow, anchorNode);
                    }
                    inserted.push(newRow);
                }
                if (typeof config.renumberRows === 'function') config.renumberRows();
            } finally {
                delete table.dataset.detailSortSuspend;
            }
            if (!inserted.length) return [];
            markFormDirty();
            pushUndo(snapshot);
            bumpRevision();
            focusFirstEditableInRow(inserted[0]);
            notify((offset === 0 ? '已在上方插入 ' : '已在下方插入 ') + inserted.length + ' 行（可按 Ctrl+Z 撤销）', 'success');
            return inserted;
        }

        function duplicateRow(refRow) {
            return duplicateRows(refRow ? [refRow] : []);
        }

        function duplicateRows(sourceRows) {
            if (!isEnabled() || !Array.isArray(sourceRows) || !sourceRows.length) return [];
            const rowActions = config.rowActions || {};
            const snapshot = captureSnapshot();
            const created = [];

            if (sourceRows.length === 1 && typeof rowActions.copy === 'function') {
                const res = rowActions.copy(sourceRows[0]);
                if (res) created.push(res);
                markFormDirty();
                pushUndo(snapshot);
                bumpRevision();
                notify('已复制 1 行（可按 Ctrl+Z 撤销）', 'success');
                return created;
            }

            if (typeof config.createRow !== 'function') {
                if (typeof rowActions.copy !== 'function') return [];
                for (let i = sourceRows.length - 1; i >= 0; i--) {
                    const res = rowActions.copy(sourceRows[i]);
                    if (res) created.push(res);
                }
                markFormDirty();
                pushUndo(snapshot);
                bumpRevision();
                notify('已复制 ' + sourceRows.length + ' 行（可按 Ctrl+Z 撤销）', 'success');
                return created;
            }

            const lastSource = sourceRows[sourceRows.length - 1];
            const insertAnchor = lastSource ? lastSource.nextElementSibling : null;
            table.dataset.detailSortSuspend = '1';
            try {
                sourceRows.forEach(refRow => {
                    const newRow = config.createRow();
                    if (!newRow) return;
                    if (insertAnchor && body.contains(insertAnchor)) {
                        body.insertBefore(newRow, insertAnchor);
                    }
                    const cols = getVisibleColumns(refRow);
                    const codeVal = readCellValue(refRow, { key: 'material_code' });
                    if (codeVal && typeof config.restoreMaterialCode === 'function') {
                        config.restoreMaterialCode(newRow, codeVal, { materialId: refRow.dataset ? refRow.dataset.materialId : '' });
                    }
                    cols.forEach(col => {
                        if (col.readonly || col.key === 'material_code') return;
                        const refCell = getCell(refRow, col.key);
                        const refCtrl = getControl(refCell, col);
                        const cell = getCell(newRow, col.key);
                        const ctrl = getControl(cell, col);
                        if (!ctrl || ctrl.readOnly || ctrl.disabled) return;
                        if (ctrl.tagName === 'SELECT' && refCtrl && refCtrl.tagName === 'SELECT') {
                            ctrl.value = refCtrl.value;
                            ctrl.dispatchEvent(new Event('change', { bubbles: true }));
                        } else if (ctrl.type === 'checkbox') {
                            ctrl.checked = refCtrl ? !!refCtrl.checked : (readCellValue(refRow, col) === '是');
                            ctrl.dispatchEvent(new Event('change', { bubbles: true }));
                            ctrl.dispatchEvent(new Event('input', { bubbles: true }));
                        } else {
                            ctrl.value = readCellValue(refRow, col);
                            ctrl.dispatchEvent(new Event('input', { bubbles: true }));
                        }
                    });
                    if (typeof config.captureRowMeta === 'function' && typeof config.restoreRowMeta === 'function') {
                        config.restoreRowMeta(newRow, config.captureRowMeta(refRow));
                    }
                    if (typeof config.recalcRow === 'function') config.recalcRow(newRow);
                    created.push(newRow);
                });
                if (typeof config.renumberRows === 'function') config.renumberRows();
                if (typeof config.recalcTotal === 'function') config.recalcTotal();
            } finally {
                delete table.dataset.detailSortSuspend;
            }
            if (!created.length) return [];
            markFormDirty();
            pushUndo(snapshot);
            bumpRevision();
            notify('已复制 ' + created.length + ' 行（可按 Ctrl+Z 撤销）', 'success');
            return created;
        }

        function ensureMinRowsAfterRemove() {
            const minRows = Math.max(1, config.minRows || 1);
            if (getRows().length < minRows && typeof config.createRow === 'function') {
                while (getRows().length < minRows) config.createRow();
                if (typeof config.renumberRows === 'function') config.renumberRows();
                if (typeof config.recalcTotal === 'function') config.recalcTotal();
            }
        }

        function deleteSelectedRows() {
            if (!isEnabled() || !selectionRect) return;
            const rows = getRows();
            const toDelete = rows.slice(selectionRect.r1, selectionRect.r2 + 1);
            if (!toDelete.length) return;
            if (typeof config.canDeleteRow === 'function') {
                const blocked = toDelete.find(r => !config.canDeleteRow(r));
                if (blocked) {
                    notify(config.blockedDeleteMessage || '选中行包含已建账或受保护记录，请单行右键「删除行」按确认流程操作', 'warning');
                    return;
                }
            }
            if (typeof config.deleteRows === 'function') {
                const snapshot = captureSnapshot();
                const ok = config.deleteRows(toDelete, selectionRect);
                if (ok !== false) {
                    ensureMinRowsAfterRemove();
                    markFormDirty();
                    pushUndo(snapshot);
                    bumpRevision();
                    clearSelection();
                    notify('已删除 ' + toDelete.length + ' 行（可按 Ctrl+Z 撤销）', 'info');
                }
                return;
            }
            const snapshot = captureSnapshot();
            toDelete.forEach(r => r.remove());
            ensureMinRowsAfterRemove();
            if (typeof config.renumberRows === 'function') config.renumberRows();
            if (typeof config.recalcTotal === 'function') config.recalcTotal();
            markFormDirty();
            pushUndo(snapshot);
            bumpRevision();
            clearSelection();
            notify('已删除 ' + toDelete.length + ' 行（可按 Ctrl+Z 撤销）', 'info');
        }

        function fillDownFromCurrentRow() {
            if (!selectionRect) return false;
            if (selectionRect.rows >= 2) return fillSelection('down', false);
            const rows = getRows();
            if (rows.length <= selectionRect.r1 + 1) {
                notify('当前已是最后一行，无需向下填充', 'info');
                return false;
            }
            let targetEnd = selectionRect.r1;
            for (let r = selectionRect.r1 + 1; r < rows.length; r++) {
                if (isRowUsed(rows[r])) targetEnd = r;
            }
            if (targetEnd <= selectionRect.r1) targetEnd = rows.length - 1;
            applyRectSelection(selectionRect.r1, selectionRect.c1, targetEnd, selectionRect.c2);
            return fillSelection('down', false);
        }

        function showContextMenu(x, y, targetCell) {
            hideContextMenu();
            if (!isEnabled()) return;
            if (root.WmsDetailRowActions && typeof root.WmsDetailRowActions.hide === 'function') {
                root.WmsDetailRowActions.hide();
            }
            const menu = doc.createElement('div');
            menu.className = 'doc-grid-context-menu';
            const rows = getRows();
            const row = targetCell.closest('tr');
            const rowActions = config.rowActions || {};
            const selectedRowCount = selectionRect ? (selectionRect.r2 - selectionRect.r1 + 1) : 1;
            const firstSelectedRow = selectionRect && rows[selectionRect.r1] ? rows[selectionRect.r1] : row;
            const lastSelectedRow = selectionRect && rows[selectionRect.r2] ? rows[selectionRect.r2] : row;
            const selectedRowList = selectionRect ? rows.slice(selectionRect.r1, selectionRect.r2 + 1) : (row ? [row] : []);
            const canFillDownSingle = !!(selectionRect && rows.length > selectionRect.r1 + 1);

            const items = [
                { label: '复制选区', shortcut: 'Ctrl+C', action: () => copySelectionToClipboard() },
                {
                    label: '剪切选区', shortcut: 'Ctrl+X',
                    action: async () => { if (await copySelectionToClipboard()) clearSelectedCells(); }
                },
                {
                    label: '粘贴', shortcut: 'Ctrl+V',
                    action: async () => {
                        let text = '';
                        try {
                            if (root.navigator?.clipboard?.readText) {
                                text = await root.navigator.clipboard.readText();
                            }
                        } catch (_e) { text = ''; }
                        if (!text && internalClipboardText) text = internalClipboardText;
                        if (text) {
                            await executePaste(text, targetCell);
                        } else {
                            notify('请直接按 Ctrl+V 粘贴外部剪贴板内容（系统内复制后可直接右键粘贴）', 'info');
                        }
                    }
                },
                { sep: true },
                {
                    type: 'count',
                    actionKey: 'insertAbove',
                    label: '在上方插入行',
                    defaultCount: selectedRowCount,
                    action: (count) => insertRowsRelative(firstSelectedRow, 0, count)
                },
                {
                    type: 'count',
                    actionKey: 'insertBelow',
                    label: '在下方插入行',
                    defaultCount: selectedRowCount,
                    action: (count) => insertRowsRelative(lastSelectedRow, 1, count)
                },
                {
                    label: selectedRowCount > 1 ? ('复制选中 ' + selectedRowCount + ' 行') : '复制行',
                    shortcut: selectedRowCount > 1 ? '' : 'Alt+3',
                    action: () => duplicateRows(selectedRowList)
                },
                {
                    label: selectedRowCount > 1 ? ('删除选中 ' + selectedRowCount + ' 行') : '删除行',
                    shortcut: selectedRowCount > 1 ? '' : 'Alt+4',
                    danger: true,
                    action: () => {
                        if (selectedRowCount <= 1 && typeof rowActions.remove === 'function') {
                            const canTrackUndo = typeof config.canDeleteRow !== 'function' || config.canDeleteRow(row);
                            const snapshot = canTrackUndo ? captureSnapshot() : null;
                            const beforeCount = getRows().length;
                            rowActions.remove(row);
                            if (canTrackUndo) ensureMinRowsAfterRemove();
                            if (snapshot && getRows().length !== beforeCount) {
                                pushUndo(snapshot);
                                bumpRevision();
                            }
                        } else {
                            deleteSelectedRows();
                        }
                    }
                },
                { sep: true },
                {
                    label: '向下填充', shortcut: 'Ctrl+D',
                    disabled: !selectionRect || (selectionRect.rows < 2 && !canFillDownSingle),
                    action: () => fillDownFromCurrentRow()
                },
                { label: '向右填充', shortcut: 'Ctrl+R', disabled: !selectionRect || selectionRect.cols < 2, action: () => fillSelection('right', false) },
                { label: '清空选中单元格', shortcut: 'Delete', action: () => clearSelectedCells() },
                { sep: true },
                { label: '撤销', shortcut: 'Ctrl+Z', disabled: !undoStack.length, action: () => performUndo() },
                { label: '重做', shortcut: 'Ctrl+Y', disabled: !redoStack.length, action: () => performRedo() }
            ];
            items.forEach(item => {
                if (item.sep) {
                    const sep = doc.createElement('div');
                    sep.className = 'doc-grid-context-sep';
                    menu.appendChild(sep);
                    return;
                }
                if (item.type === 'count') {
                    const wrap = doc.createElement('div');
                    wrap.className = 'doc-grid-context-count-row';
                    wrap.dataset.action = item.actionKey;
                    const labelBtn = doc.createElement('button');
                    labelBtn.type = 'button';
                    labelBtn.className = 'doc-grid-context-count-label';
                    labelBtn.textContent = item.label;
                    const ctrl = doc.createElement('span');
                    ctrl.className = 'doc-grid-context-count-ctrl';
                    const numInput = doc.createElement('input');
                    numInput.type = 'number';
                    numInput.min = '1';
                    numInput.max = String(MAX_INSERT_ROWS);
                    numInput.step = '1';
                    numInput.value = String(clampInsertCount(item.defaultCount));
                    numInput.className = 'doc-grid-context-count-input';
                    numInput.title = '输入要插入的行数（1-' + MAX_INSERT_ROWS + '），回车确认';
                    const okBtn = doc.createElement('button');
                    okBtn.type = 'button';
                    okBtn.className = 'doc-grid-context-count-confirm';
                    okBtn.textContent = '✓';
                    okBtn.title = '确认' + item.label;
                    const runInsert = () => {
                        const cnt = clampInsertCount(numInput.value);
                        hideContextMenu();
                        item.action(cnt);
                    };
                    labelBtn.addEventListener('click', runInsert);
                    okBtn.addEventListener('click', runInsert);
                    numInput.addEventListener('pointerdown', e => e.stopPropagation());
                    numInput.addEventListener('click', e => e.stopPropagation());
                    numInput.addEventListener('keydown', e => {
                        e.stopPropagation();
                        if (e.key === 'Enter') { e.preventDefault(); runInsert(); }
                        else if (e.key === 'Escape') { e.preventDefault(); hideContextMenu(); }
                    });
                    ctrl.appendChild(numInput);
                    ctrl.appendChild(okBtn);
                    wrap.appendChild(labelBtn);
                    wrap.appendChild(ctrl);
                    menu.appendChild(wrap);
                    return;
                }
                const btn = doc.createElement('button');
                btn.type = 'button';
                btn.className = 'doc-grid-context-item' + (item.danger ? ' doc-grid-context-danger' : '');
                btn.disabled = !!item.disabled;
                const labelSpan = doc.createElement('span');
                labelSpan.textContent = item.label;
                btn.appendChild(labelSpan);
                if (item.shortcut) {
                    const scSpan = doc.createElement('span');
                    scSpan.className = 'shortcut';
                    scSpan.textContent = item.shortcut;
                    btn.appendChild(scSpan);
                }
                btn.addEventListener('click', () => {
                    hideContextMenu();
                    item.action();
                });
                menu.appendChild(btn);
            });
            doc.body.appendChild(menu);
            const rect = menu.getBoundingClientRect();
            const vw = root.innerWidth || 1024;
            const vh = root.innerHeight || 768;
            const mw = rect.width || 236;
            const mh = rect.height || 380;
            const left = Math.max(8, Math.min(x, vw - mw - 8));
            let top = y;
            if (top + mh > vh - 8) top = Math.max(8, y - mh);
            if (top + mh > vh - 8) top = Math.max(8, vh - mh - 8);
            menu.style.left = left + 'px';
            menu.style.top = top + 'px';
            contextMenuEl = menu;
        }

        // -------------------- 6. 绑定全部 DOM 事件 --------------------

        on(table, 'pointerdown', event => {
            try {
                if (event.button === 2) return; // 右键交由 contextmenu
                hideContextMenu();
                if (fillHandleEl && event.target === fillHandleEl) {
                    event.preventDefault();
                    draggingFill = true;
                    table.classList.add('doc-grid-selecting');
                    return;
                }
                const cell = event.target.closest('td, th');
                if (!cell || event.target.closest('button, a, .col-resize, .resize-handle, .cb-col-resizer, .cb-sort-indicator, .material-dropdown, .supplier-dropdown, .material-menu, .excel-edit-input, .cell-editing')) return;
                if (readonlyMode && event.target.closest('input, select, textarea')) return;
                const rows = getRows();
                if (!rows.length) return;
                const resolved = resolveCellKeyAndRole(cell);
                const key = resolved.key;
                const cols = getVisibleColumns(rows[0]);

                // 1) 表头拖拽换列（draggable=true）优先：不在 pointerdown 抢选整列，改由原地 click 触发
                if (cell.tagName === 'TH') {
                    return;
                }

                const row = cell.closest('tr');
                if (!body.contains(row)) return;
                const rowIdx = rows.indexOf(row);
                if (rowIdx < 0) return;

                // 2) 点击序号选整行（支持 Shift 扩选多行）
                if (resolved.role === 'row_no') {
                    if (!cols.length) return;
                    event.preventDefault();
                    if (event.shiftKey && anchor) {
                        applyRectSelection(anchor.rowIdx, 0, rowIdx, cols.length - 1);
                    } else {
                        anchor = { rowIdx, colKey: cols[0].key };
                        focusEnd = { rowIdx, colKey: cols[cols.length - 1].key };
                        applyRectSelection(rowIdx, 0, rowIdx, cols.length - 1);
                    }
                    draggingSelect = true;
                    table.classList.add('doc-grid-selecting');
                    return;
                }

                if (resolved.role !== 'data') return;

                // 3) 点击数据单元格（单选 / Shift 扩选 / 开始拖拽框选）
                const colIdx = cols.findIndex(c => c.key === key);
                if (colIdx < 0) return;
                if (event.shiftKey && anchor) {
                    event.preventDefault();
                    const anchorC = cols.findIndex(c => c.key === anchor.colKey);
                    if (anchorC >= 0) {
                        focusEnd = { rowIdx, colKey: key };
                        applyRectSelection(anchor.rowIdx, anchorC, rowIdx, colIdx);
                        return;
                    }
                }
                anchor = { rowIdx, colKey: key };
                focusEnd = { rowIdx, colKey: key };
                applyRectSelection(rowIdx, colIdx, rowIdx, colIdx);
                draggingSelect = true;
            } catch (_e) { /* 异常隔离，绝不阻断原单据点击 */ }
        });

        on(table, 'pointermove', event => {
            if (!draggingSelect && !draggingFill) return;
            const td = event.target.closest('td');
            if (!td || !body.contains(td)) return;
            const row = td.closest('tr');
            const rows = getRows();
            const rowIdx = rows.indexOf(row);
            if (rowIdx < 0) return;
            const cols = getVisibleColumns(row);
            const resolved = resolveCellKeyAndRole(td);
            const key = resolved.key;

            if (draggingSelect && anchor) {
                if (resolved.role === 'row_no') {
                    table.classList.add('doc-grid-selecting');
                    const rectKey = anchor.rowIdx + ':0:' + rowIdx + ':' + (cols.length - 1);
                    if (rectKey !== lastDragRectKey) {
                        lastDragRectKey = rectKey;
                        applyRectSelection(anchor.rowIdx, 0, rowIdx, cols.length - 1);
                    }
                    return;
                }
                if (resolved.role !== 'data') return;
                const colIdx = cols.findIndex(c => c.key === key);
                const anchorC = cols.findIndex(c => c.key === anchor.colKey);
                if (colIdx < 0 || anchorC < 0) return;
                if (rowIdx !== anchor.rowIdx || colIdx !== anchorC) {
                    table.classList.add('doc-grid-selecting');
                }
                focusEnd = { rowIdx, colKey: key };
                const rectKey = anchor.rowIdx + ':' + anchorC + ':' + rowIdx + ':' + colIdx;
                if (rectKey !== lastDragRectKey) {
                    lastDragRectKey = rectKey;
                    applyRectSelection(anchor.rowIdx, anchorC, rowIdx, colIdx);
                }
            } else if (draggingFill && selectionRect) {
                const colIdx = cols.findIndex(c => c.key === key);
                if (colIdx < 0) return;
                clearFillPreview();
                const dRow = rowIdx - selectionRect.r2;
                const dCol = colIdx - selectionRect.c2;
                if (dRow > 0 && dRow >= dCol) {
                    fillTargetRect = { direction: 'down', r1: selectionRect.r1, r2: rowIdx, c1: selectionRect.c1, c2: selectionRect.c2 };
                    for (let r = selectionRect.r2 + 1; r <= rowIdx; r++) {
                        for (let c = selectionRect.c1; c <= selectionRect.c2; c++) {
                            const cell = getCell(rows[r], cols[c].key);
                            if (cell) { cell.classList.add('doc-grid-cell-fill-preview'); fillPreviewCells.push(cell); }
                        }
                    }
                } else if (dCol > 0) {
                    fillTargetRect = { direction: 'right', r1: selectionRect.r1, r2: selectionRect.r2, c1: selectionRect.c1, c2: colIdx };
                    for (let r = selectionRect.r1; r <= selectionRect.r2; r++) {
                        for (let c = selectionRect.c2 + 1; c <= colIdx; c++) {
                            const cell = getCell(rows[r], cols[c].key);
                            if (cell) { cell.classList.add('doc-grid-cell-fill-preview'); fillPreviewCells.push(cell); }
                        }
                    }
                }
            }
        });

        on(doc, 'pointerup', () => {
            if (draggingSelect) {
                draggingSelect = false;
                lastDragRectKey = '';
                table.classList.remove('doc-grid-selecting');
            }
            if (draggingFill) {
                draggingFill = false;
                table.classList.remove('doc-grid-selecting');
                const target = fillTargetRect;
                clearFillPreview();
                if (target) {
                    applyRectSelection(target.r1, target.c1, target.r2, target.c2);
                    fillSelection(target.direction, true);
                }
            }
        });

        on(doc, 'pointerdown', event => {
            if (contextMenuEl && !contextMenuEl.contains(event.target)) hideContextMenu();
            if (!table.contains(event.target) && (!contextMenuEl || !contextMenuEl.contains(event.target))) {
                clearSelection();
            }
        });

        on(table, 'contextmenu', event => {
            if (!isEnabled()) return;
            const td = event.target.closest('td');
            if (!td || !body.contains(td)) return;
            const key = td.dataset.columnKey;
            if (!key || key === 'actions' || key === 'select') return;
            event.preventDefault();
            // 阻止冒泡到 document 上的 WmsDetailRowActions，避免叠弹两个右键菜单
            event.stopPropagation();
            if (!selectedCells.includes(td)) {
                const row = td.closest('tr');
                const rowIdx = getRows().indexOf(row);
                const cols = getVisibleColumns(row);
                const colIdx = key === 'row_no' ? 0 : cols.findIndex(c => c.key === key);
                if (colIdx >= 0) {
                    anchor = { rowIdx, colKey: cols[colIdx].key };
                    applyRectSelection(rowIdx, colIdx, rowIdx, key === 'row_no' ? cols.length - 1 : colIdx);
                }
            }
            showContextMenu(event.clientX, event.clientY, td);
        });

        on(table, 'dragstart', () => {
            draggingColumn = true;
            draggingSelect = false;
            table.classList.remove('doc-grid-selecting');
            clearSelection();
        });

        on(table, 'dragend', () => {
            setTimeout(() => { draggingColumn = false; }, 0);
        });

        // 表头原地单击选整列（与 setupDynamicDetailColumnControls 拖拽换列 / setupDetailRowSorting 排序和平共存）
        on(table, 'click', event => {
            try {
                if (draggingColumn || event.defaultPrevented) return;
                const th = event.target.closest ? event.target.closest('th') : null;
                if (!th || !table.contains(th)) return;
                if (event.target.closest('button, a, input, select, textarea, .col-resize, .resize-handle, .cb-col-resizer, .cb-sort-indicator, .wms-fill-down-btn')) return;
                // 可排序表头（data-detail-sort）：普通单击仅排序不叠选整列；按住 Shift 单击可选整列
                if (th.classList && th.classList.contains('cb-detail-sortable') && !event.shiftKey) return;
                const rows = getRows();
                if (!rows.length) return;
                const resolved = resolveCellKeyAndRole(th);
                if (resolved.role !== 'data') return;
                const cols = getVisibleColumns(rows[0]);
                const colIdx = cols.findIndex(c => c.key === resolved.key);
                if (colIdx < 0) return;
                const lastUsed = rows.reduce((acc, r, idx) => isRowUsed(r) ? idx : acc, 0);
                if (event.shiftKey && anchor) {
                    event.preventDefault();
                    event.stopPropagation();
                    const anchorC = cols.findIndex(c => c.key === anchor.colKey);
                    if (anchorC >= 0) {
                        applyRectSelection(0, anchorC, lastUsed, colIdx);
                        return;
                    }
                }
                anchor = { rowIdx: 0, colKey: resolved.key };
                focusEnd = { rowIdx: lastUsed, colKey: resolved.key };
                applyRectSelection(0, colIdx, lastUsed, colIdx);
            } catch (_e) { /* 异常隔离，绝不阻断原表头交互 */ }
        });

        on(table, 'focusin', event => {
            const ctrl = event.target;
            if (!ctrl || (ctrl.closest && ctrl.closest('.excel-edit-input, .cell-editing'))) return;
            if (readonlyMode && ctrl.closest && ctrl.closest('input, select, textarea')) return;
            const td = ctrl.tagName === 'TD' ? ctrl : (ctrl.closest ? ctrl.closest('td') : null);
            if (!td || !body.contains(td)) return;
            if (ctrl.tagName === 'INPUT' || ctrl.tagName === 'TEXTAREA' || ctrl.tagName === 'SELECT') {
                cellBeforeEditValue.set(ctrl, ctrl.type === 'checkbox' ? ctrl.checked : ctrl.value);
            }
            const resolved = resolveCellKeyAndRole(td);
            if (resolved.role !== 'data') return;
            const isSingleOrOutside = selectedCells.length <= 1 || !selectedCells.includes(td);
            if (isSingleOrOutside && !(selectedCells.length === 1 && selectedCells[0] === td)) {
                const row = td.closest('tr');
                const rows = getRows();
                const rowIdx = rows.indexOf(row);
                const cols = getVisibleColumns(row);
                const colIdx = cols.findIndex(c => c.key === resolved.key);
                if (rowIdx >= 0 && colIdx >= 0) {
                    anchor = { rowIdx, colKey: cols[colIdx].key };
                    focusEnd = { rowIdx, colKey: cols[colIdx].key };
                    applyRectSelection(rowIdx, colIdx, rowIdx, colIdx);
                }
            }
        });

        // 失焦时自动计算单格四则算式（如 =24*15），并按列规则校验防止写入非法负数/超限值
        on(table, 'focusout', event => {
            if (!isEnabled()) return;
            const ctrl = event.target;
            if (!ctrl || ctrl.tagName !== 'INPUT' || ctrl.readOnly || ctrl.disabled) return;
            const td = ctrl.closest('td');
            if (!td || !body.contains(td)) return;
            const colDef = colMap.get(td.dataset.columnKey);
            if (!colDef || (colDef.type !== 'number' && !colDef.allowFormula)) return;
            if (String(ctrl.value || '').trim().startsWith('=')) {
                const res = evaluateSimpleFormula(ctrl.value, colDef.maxDecimals);
                if (res === null) {
                    notify('算式格式无效：' + ctrl.value, 'warning');
                    return;
                }
                if (colDef.type === 'number') {
                    const check = validateNumber(res, colDef.numberRule || 'positive', colDef.maxDecimals);
                    if (!check.ok) {
                        notify('「' + (colDef.label || colDef.key) + '」算式结果' + check.error + '（结果：' + res + '）', 'warning');
                        return;
                    }
                    ctrl.value = check.value;
                } else {
                    ctrl.value = res;
                }
                ctrl.dispatchEvent(new Event('input', { bubbles: true }));
                const row = td.closest('tr');
                if (typeof config.recalcRow === 'function') config.recalcRow(row);
                if (typeof config.recalcTotal === 'function') config.recalcTotal();
            }
        });

        on(table, 'input', bumpRevision);
        on(table, 'change', bumpRevision);

        // 复制（编辑页 & 只读详情页均支持；监听 document 确保无焦点的只读表格也能响应 Ctrl+C）
        on(doc, 'copy', event => {
            if (!selectionRect || !selectedCells.length || !event.clipboardData) return;
            if (!isElementVisible(table) || !selectedCells[0] || !selectedCells[0].isConnected) {
                clearSelection();
                return;
            }
            const active = event.target || doc.activeElement;
            // 弹窗或表外输入控件聚焦时，100% 放行原生复制
            if (active && active !== doc.body && active !== doc.documentElement && !table.contains(active)) {
                if (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable ||
                    (active.closest && active.closest('.modal, #pasteModal, #batchUpdateModal'))) {
                    return;
                }
            }
            // ExcelTable 双击编辑态或表单输入框内有局部选中文字时放行浏览器原生复制
            if (active && active.closest && active.closest('.excel-edit-input, .cell-editing')) {
                return;
            }
            if (selectedCells.length === 1 && active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA') &&
                typeof active.selectionStart === 'number' && active.selectionEnd > active.selectionStart) {
                return;
            }
            if (typeof root.getSelection === 'function') {
                const winSel = root.getSelection();
                if (winSel && winSel.toString().trim()) {
                    const outsideTable = winSel.anchorNode && !table.contains(winSel.anchorNode);
                    if (outsideTable || selectedCells.length === 1) return;
                }
            }
            const tsv = getSelectedTsv();
            if (!tsv) return;
            event.clipboardData.setData('text/plain', tsv);
            event.preventDefault();
            notify('已复制 ' + selectionRect.rows + ' 行 × ' + selectionRect.cols + ' 列', 'success');
        });

        // 只读详情页按 Esc 清除选区（编辑页有独立 keydown 处理）
        if (readonlyMode) {
            on(doc, 'keydown', event => {
                if (event.key === 'Escape' && selectedCells.length) {
                    if (event.target && event.target.closest && event.target.closest('.excel-edit-input, .cell-editing')) return;
                    clearSelection();
                }
            });
        }

        // 剪切（仅编辑页）
        on(table, 'cut', event => {
            if (!isEnabled() || !selectionRect || !selectedCells.length || !event.clipboardData) return;
            const active = event.target;
            if (selectedCells.length === 1 && active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA') &&
                typeof active.selectionStart === 'number' && active.selectionEnd > active.selectionStart) {
                return;
            }
            const tsv = getSelectedTsv();
            if (!tsv) return;
            event.clipboardData.setData('text/plain', tsv);
            event.preventDefault();
            clearSelectedCells();
        });

        // 粘贴（使用捕获阶段确保先于旧脚本拦截并设置 defaultPrevented，彻底防双触发）
        on(table, 'paste', event => {
            if (readonlyMode || !isEnabled()) return;
            const td = event.target.closest ? event.target.closest('td') : null;
            if (!td || !body.contains(td) || !event.clipboardData) return;
            const text = event.clipboardData.getData('text/plain');
            if (!text) return;
            const hasMatrixSep = /[\t\r\n]/.test(text);
            const isMultiSelection = !!(selectionRect && (selectionRect.rows > 1 || selectionRect.cols > 1));
            const isFormula = text.trim().startsWith('=');
            const colDef = colMap.get(td.dataset.columnKey);
            const hasDirtyFormat = colDef && (
                (colDef.type === 'number' && /[¥￥$,，\uFF10-\uFF19]/.test(text)) ||
                (colDef.type === 'tax_rate' && /[%％\uFF10-\uFF19]/.test(text)) ||
                (colDef.type === 'date' && /[/.]/.test(text))
            );
            // 零干扰原则：单格聚焦且粘贴普通单值时放行浏览器原生粘贴
            if (!hasMatrixSep && !isMultiSelection && !isFormula && !hasDirtyFormat) {
                return;
            }
            event.preventDefault();
            event.stopPropagation();
            const pasteRows = getRows();
            const startCell = (isMultiSelection && selectionRect && pasteRows[selectionRect.r1])
                ? (getCell(pasteRows[selectionRect.r1], getVisibleColumns(pasteRows[selectionRect.r1])[selectionRect.c1]?.key) || td)
                : td;
            executePaste(text, startCell);
        }, true);

        // 键盘导航与快捷键（原组件已消费、下拉联想打开或输入法组字态下 100% 让权）
        on(table, 'keydown', event => {
            if (readonlyMode) return;
            if (event.defaultPrevented) return;
            if (event.isComposing || event.keyCode === 229) return;
            if (hasVisibleDropdown(doc)) return;

            const ctrlKey = event.ctrlKey || event.metaKey;
            const key = event.key;
            const lower = key.toLowerCase();
            const active = event.target;
            const td = active && active.closest ? active.closest('td') : null;
            if (!td || !body.contains(td)) return;

            const row = td.closest('tr');
            const rows = getRows();
            const rowIdx = rows.indexOf(row);
            const cols = getVisibleColumns(row);
            const colIdx = cols.findIndex(c => c.key === td.dataset.columnKey);

            // Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z 整块撤销重做
            if (ctrlKey && !event.altKey && lower === 'z') {
                if (event.shiftKey) {
                    if (redoStack.length && performRedo()) { event.preventDefault(); return; }
                } else if (undoStack.length) {
                    // 仅当多格选区或输入值未发生变化时触发整块撤销，不抢单格刚打字的原生撤销
                    const unchanged = !cellBeforeEditValue.has(active) ||
                        (active.type === 'checkbox' ? active.checked : active.value) === cellBeforeEditValue.get(active);
                    if ((selectionRect && (selectionRect.rows > 1 || selectionRect.cols > 1)) || unchanged) {
                        if (performUndo()) { event.preventDefault(); return; }
                    }
                }
                return;
            }
            if (ctrlKey && !event.altKey && lower === 'y' && redoStack.length) {
                if (performRedo()) { event.preventDefault(); return; }
            }

            // Ctrl+D 向下填充 / Ctrl+R 向右填充
            // 单格按 Ctrl+D 放行给原 WmsFillDown 向下填整列；框选多行按 Ctrl+D 仅填选区并阻止冒泡防双触发
            if (ctrlKey && !event.altKey && !event.shiftKey && lower === 'd' && selectionRect && selectionRect.rows > 1) {
                event.preventDefault();
                event.stopPropagation();
                fillSelection('down', false);
                return;
            }
            if (ctrlKey && !event.altKey && !event.shiftKey && lower === 'r' && selectionRect && selectionRect.cols > 1) {
                event.preventDefault();
                event.stopPropagation();
                fillSelection('right', false);
                return;
            }

            // Esc：恢复当前格编辑前原值或清选区
            if (key === 'Escape') {
                hideContextMenu();
                if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA') && cellBeforeEditValue.has(active)) {
                    const prev = cellBeforeEditValue.get(active);
                    if (active.type !== 'checkbox' && active.value !== prev) {
                        active.value = prev;
                        active.dispatchEvent(new Event('input', { bubbles: true }));
                        event.preventDefault();
                        return;
                    }
                }
                clearSelection();
                return;
            }

            // F2：进入编辑并将光标放到末尾
            if (key === 'F2' && active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA') && !active.readOnly) {
                event.preventDefault();
                if (typeof active.setSelectionRange === 'function' && active.type !== 'number') {
                    const len = active.value.length;
                    active.setSelectionRange(len, len);
                }
                return;
            }

            // Delete / Backspace：多格选区时整块清空
            if ((key === 'Delete' || key === 'Backspace') && isEnabled() &&
                selectionRect && (selectionRect.rows > 1 || selectionRect.cols > 1)) {
                event.preventDefault();
                clearSelectedCells();
                return;
            }

            if (rowIdx < 0 || colIdx < 0) return;

            // ArrowUp / ArrowDown：格间上下移动（禁止 number 输入框误改数值）
            if (!ctrlKey && !event.altKey && (key === 'ArrowUp' || key === 'ArrowDown')) {
                const delta = key === 'ArrowDown' ? 1 : -1;
                const nextR = rowIdx + delta;
                if (active && active.tagName === 'SELECT') return; // 保留原生下拉选择
                if (nextR >= 0 && nextR < rows.length) {
                    event.preventDefault();
                    if (event.shiftKey && anchor) {
                        const anchorC = cols.findIndex(c => c.key === anchor.colKey);
                        applyRectSelection(anchor.rowIdx, anchorC >= 0 ? anchorC : colIdx, nextR, colIdx);
                    } else {
                        focusCell(nextR, colIdx, true);
                    }
                } else if (active && active.type === 'number') {
                    event.preventDefault();
                }
                return;
            }

            // ArrowLeft / ArrowRight：多格选区或光标在首尾时跨格移动，不干扰格内编辑
            if (!ctrlKey && !event.altKey && (key === 'ArrowLeft' || key === 'ArrowRight')) {
                if (active && active.tagName === 'SELECT') return;
                const delta = key === 'ArrowRight' ? 1 : -1;
                const isTextInput = active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA') &&
                    active.type !== 'checkbox' && active.type !== 'date' && active.type !== 'number';
                if (isTextInput && typeof active.selectionStart === 'number') {
                    if (active.selectionStart !== active.selectionEnd) return;
                    if (delta < 0 && active.selectionStart > 0) return;
                    if (delta > 0 && active.selectionEnd < active.value.length) return;
                }
                const nextC = colIdx + delta;
                if (nextC >= 0 && nextC < cols.length) {
                    event.preventDefault();
                    if (event.shiftKey && anchor) {
                        const anchorC = cols.findIndex(c => c.key === anchor.colKey);
                        applyRectSelection(anchor.rowIdx, anchorC >= 0 ? anchorC : colIdx, rowIdx, nextC);
                    } else {
                        focusCell(rowIdx, nextC, true);
                    }
                }
                return;
            }

            // Tab / Shift+Tab：跳过只读与锁定列
            if (!ctrlKey && !event.altKey && key === 'Tab' && !readonlyMode) {
                const delta = event.shiftKey ? -1 : 1;
                const nextC = findNextEditableCol(row, colIdx, delta);
                if (nextC >= 0) {
                    event.preventDefault();
                    focusCell(rowIdx, nextC, true);
                } else if (delta > 0 && rowIdx + 1 < rows.length) {
                    const firstC = findNextEditableCol(rows[rowIdx + 1], -1, 1);
                    if (firstC >= 0) {
                        event.preventDefault();
                        focusCell(rowIdx + 1, firstC, true);
                    }
                } else if (delta < 0 && rowIdx - 1 >= 0) {
                    const prevCols = getVisibleColumns(rows[rowIdx - 1]);
                    const lastC = findNextEditableCol(rows[rowIdx - 1], prevCols.length, -1);
                    if (lastC >= 0) {
                        event.preventDefault();
                        focusCell(rowIdx - 1, lastC, true);
                    }
                }
                return;
            }

            // Enter：先支持单格算式求值（同样执行列规则校验）；再尊重已有 MaterialPicker.bindEntryRow
            if (!ctrlKey && !event.altKey && key === 'Enter') {
                const colDef = cols[colIdx];
                if (active && active.tagName === 'INPUT' && (colDef.type === 'number' || colDef.allowFormula) &&
                    String(active.value || '').trim().startsWith('=')) {
                    const res = evaluateSimpleFormula(active.value, colDef.maxDecimals);
                    if (res === null) {
                        event.preventDefault();
                        notify('算式格式无效：' + active.value, 'warning');
                        return;
                    }
                    if (colDef.type === 'number') {
                        const check = validateNumber(res, colDef.numberRule || 'positive', colDef.maxDecimals);
                        if (!check.ok) {
                            event.preventDefault();
                            notify('「' + (colDef.label || colDef.key) + '」算式结果' + check.error + '（结果：' + res + '）', 'warning');
                            return;
                        }
                        active.value = check.value;
                    } else {
                        active.value = res;
                    }
                    active.dispatchEvent(new Event('input', { bubbles: true }));
                    if (typeof config.recalcRow === 'function') config.recalcRow(row);
                    if (typeof config.recalcTotal === 'function') config.recalcTotal();
                }
                if (event.defaultPrevented) return; // 尊重既有 Enter 跳格
                if (event.shiftKey && rowIdx > 0) {
                    event.preventDefault();
                    focusCell(rowIdx - 1, colIdx, true);
                } else if (!event.shiftKey && rowIdx + 1 < rows.length && colDef.key !== 'material_code') {
                    event.preventDefault();
                    focusCell(rowIdx + 1, colIdx, true);
                }
            }
        });

        const instance = {
            prepareDraftRows(rows) {
                // 仅标准物料表注册了当前仓缓存。产品装箱等自定义录入保持原来的恢复规则。
                const materials = draftMaterials.get(config.lookupMaterials);
                if (!materials) return null;
                const known = new Set(materials.map(item => String(item?.code || '').trim().toLowerCase()));
                const missing = [];
                for (const row of rows) {
                    const code = String(row?.material_code || '').trim();
                    if (code && !known.has(code.toLowerCase())) {
                        known.add(code.toLowerCase());
                        missing.push(code);
                    }
                }
                if (!missing.length) return null;
                if (!isEnabled() || busyLookup || config.beforeMaterialLookup?.()) return Promise.resolve(false);
                const snap = config.captureContext?.();
                const start = revision;
                return config.lookupMaterials(missing, MATERIAL_LOOKUP_BATCH).then(() =>
                    table._wmsDocumentGridInstance === instance && start === revision && isEnabled() &&
                    (!config.contextUnchanged || config.contextUnchanged(snap)));
            },
            destroy() {
                revision++;
                activeReview?.close();
                listeners.forEach(({ target, type, fn, opts }) => target.removeEventListener(type, fn, opts));
                listeners.length = 0;
                errorHighlightTimers.forEach(id => clearTimeout(id));
                errorHighlightTimers.clear();
                table.classList.remove('doc-grid-selecting');
                table.querySelectorAll('.doc-grid-cell-error').forEach(el => el.classList.remove('doc-grid-cell-error'));
                clearSelection();
                hideContextMenu();
                clearFillPreview();
                delete table.dataset.detailSortSuspend;
                delete table.dataset.documentGridActive;
                delete body.dataset.documentGridActive;
                delete table._wmsDocumentGridInstance;
            },
            clearSelection,
            getSelectionRect: () => selectionRect,
            getSelectedTsv,
            executePaste,
            clearSelectedCells,
            fillSelection,
            undo: performUndo,
            redo: performRedo
        };
        table._wmsDocumentGridInstance = instance;
        return instance;
    }

    /**
     * 公共物料编码批量查询工厂（复用 /material/api/by_codes 并同步共享缓存，零重复逻辑）。
     */
    function createMaterialLookup(options) {
        const materials = options && Array.isArray(options.materials) ? options.materials : [];
        const requireWarehouse = !options || options.requireWarehouse !== false;
        const getWarehouse = () => {
            if (options && typeof options.getWarehouse === 'function') return options.getWarehouse();
            return root.WMS && root.WMS.materialCache && typeof root.WMS.materialCache.warehouseFromForm === 'function'
                ? root.WMS.materialCache.warehouseFromForm()
                : '';
        };
        const isRefreshing = () => !!(root.WMS && root.WMS.materialCache &&
            typeof root.WMS.materialCache.isRefreshing === 'function' &&
            root.WMS.materialCache.isRefreshing(materials));

        const lookup = {
            beforeMaterialLookup() {
                if (requireWarehouse && !getWarehouse()) {
                    return '请先选择仓库，再粘贴物料编码';
                }
                if (isRefreshing()) {
                    return '正在刷新仓库物料库存，请稍候再粘贴';
                }
                return null;
            },
            captureContext() {
                return { warehouse: getWarehouse() };
            },
            contextUnchanged(snap) {
                if (!snap) return true;
                return snap.warehouse === getWarehouse() && !isRefreshing();
            },
            async lookupMaterials(codes, batchSize) {
                const found = new Map();
                const warehouse = getWarehouse();
                const step = batchSize || MATERIAL_LOOKUP_BATCH;
                const results = [];
                for (let offset = 0; offset < codes.length; offset += step) {
                    const params = new URLSearchParams();
                    codes.slice(offset, offset + step).forEach(code => params.append('code', code));
                    if (warehouse) params.set('warehouse', warehouse);
                    if (options?.quantityOnly) params.set('quantity_only', '1');
                    const list = await root.WMS.api.get('/material/api/by_codes?' + params.toString());
                    if (warehouse !== getWarehouse() || isRefreshing()) {
                        throw new Error('仓库已变化或库存正在刷新，请核对仓库后重新粘贴');
                    }
                    if (!Array.isArray(list)) {
                        throw new Error('物料查询结果无效，请重试');
                    }
                    results.push(...list);
                }
                // 所有批次成功后再更新当前仓缓存，按编码索引避免逐行扫描全部物料。
                const indexes = new Map();
                materials.forEach((item, index) => {
                    if (typeof item?.code === 'string') indexes.set(item.code.trim().toLowerCase(), index);
                });
                results.forEach(m => {
                    if (typeof m?.code !== 'string') return;
                    const trimmed = m.code.trim();
                    const lower = trimmed.toLowerCase();
                    found.set(trimmed, m);
                    found.set(lower, m);
                    if (!indexes.has(lower)) indexes.set(lower, materials.length);
                    materials[indexes.get(lower)] = m;
                });
                return found;
            }
        };
        draftMaterials.set(lookup.lookupMaterials, materials);
        return lookup;
    }

    function attachReadonly(tableOrId, extra) {
        return attach(Object.assign({
            table: tableOrId,
            readonly: true,
            autoColumns: true
        }, extra || {}));
    }

    // 临时核对区只保存待修正的单元格，原网格负责重试与整批写入。
    function showPasteReview(options, title) {
        function add(parent, tag, text, className) {
            const el = document.createElement(tag);
            if (className) el.className = className;
            if (text != null) el.textContent = text;
            parent.appendChild(el);
            return el;
        }

        const dialog = document.createElement('dialog');
        dialog.className = 'purchase-paste-review';
        dialog.setAttribute('aria-label', title);
        add(dialog, 'h2', title);
        const status = add(dialog, 'p');
        status.setAttribute('role', 'status');
        const scroll = add(dialog, 'div', null, 'review-scroll');
        const table = add(scroll, 'table');
        const head = add(add(table, 'thead'), 'tr');
        const labels = ['源行', '单据行', ...options.columns.map(col => col.label)];
        labels.forEach(label => { add(head, 'th', label).scope = 'col'; });
        const body = add(table, 'tbody');
        const cells = options.rows.map((row, i) => {
            const tr = add(body, 'tr');
            const source = i + 1 + options.headerRows;
            add(tr, 'th', source).scope = 'row';
            add(tr, 'td', options.startRow + i);
            return options.columns.map((col, j) => {
                const td = add(tr, 'td');
                const input = add(td, 'textarea');
                input.rows = 1;
                input.wrap = 'off';
                input.spellcheck = false;
                input.value = row[j] ?? '';
                input.setAttribute('aria-label', '源行 ' + source + ' ' + col.label);
                const hint = add(td, 'small');
                hint.id = 'purchase-review-error-' + i + '-' + j;
                input.setAttribute('aria-describedby', hint.id);
                return { input, hint };
            });
        });
        const original = add(dialog, 'details');
        add(original, 'summary', '查看原始粘贴内容');
        const raw = add(original, 'textarea');
        raw.readOnly = true;
        raw.wrap = 'off';
        raw.value = options.text;
        raw.setAttribute('aria-label', '原始粘贴内容');

        const actions = add(dialog, 'div', null, 'review-actions');
        function button(label, style) {
            const btn = add(actions, 'button', label, 'btn btn-sm ' + style);
            btn.type = 'button';
            return btn;
        }
        const next = button('下一处错误', 'btn-outline-primary');
        const cancel = button('取消', 'btn-outline-secondary');
        const submit = button('重新校验并填入', 'btn-primary');

        let problems = [];
        let current = -1;
        function focusNext() {
            if (!problems.length) return;
            current = (current + 1) % problems.length;
            const input = problems[current].input;
            input.focus({ preventScroll: true });
            input.select();
            input.parentElement.scrollIntoView({ block: 'center', inline: 'nearest' });
        }

        function update(errors, message) {
            problems.forEach(({ input, hint }) => {
                input.removeAttribute('aria-invalid');
                hint.textContent = '';
            });
            problems = [];
            current = -1;
            const ordered = [...errors].sort((a, b) => a.row - b.row || a.colIndex - b.colIndex);
            for (const error of ordered) {
                const cell = cells[error.row - options.startRow][error.colIndex];
                cell.input.setAttribute('aria-invalid', 'true');
                cell.hint.textContent = error.message.replace(/^第 \d+ 行「[^」]+」/, '');
                problems.push(cell);
            }
            const count = problems.length ? '，有 ' + problems.length + ' 处需修改' : '';
            const source = options.headerRows ? '源行包含表头。' : '';
            status.textContent = '共 ' + cells.length + ' 行' + count + '。尚未填入单据。' + source + (message || '');
            next.disabled = !problems.length;
            focusNext();
        }

        function close() {
            if (!dialog.isConnected) return;
            options.onClose();
            dialog.close();
            dialog.remove();
        }

        next.addEventListener('click', focusNext);
        cancel.addEventListener('click', close);
        dialog.addEventListener('cancel', event => {
            event.preventDefault();
            close();
        });
        dialog.addEventListener('keydown', event => {
            event.stopPropagation();
            if (event.key === 'Enter' && !event.isComposing && body.contains(event.target)) {
                event.preventDefault();
                focusNext();
            }
        });
        submit.addEventListener('click', async () => {
            if (submit.disabled) return;
            submit.disabled = true;
            submit.textContent = '正在校验…';
            const edits = cells.map(row => row.map(({ input }) => {
                input.readOnly = true;
                return input.value;
            }));
            try {
                if (await options.retry(edits)) close();
            } finally {
                cells.forEach(row => row.forEach(({ input }) => { input.readOnly = false; }));
                submit.disabled = false;
                submit.textContent = '重新校验并填入';
            }
        });
        document.body.appendChild(dialog);
        dialog.showModal();
        update(options.errors, options.message);
        return { update, close };
    }

    const api = {
        showPasteReview,
        parseTsv,
        toTsv,
        toHalfWidth,
        cleanNumericText,
        validateNumber,
        cleanTaxRateText,
        cleanDateText,
        cleanBooleanText,
        evaluateSimpleFormula,
        incrementSeriesValue,
        summarizeNumericValues,
        isHeaderRow,
        planMatrixPaste,
        createMaterialLookup,
        attach,
        attachReadonly,
        MAX_PASTE_ROWS
    };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
    root.WMS = root.WMS || {};
    root.WMS.DocumentGrid = api;
})(typeof window !== 'undefined' ? window : globalThis);
