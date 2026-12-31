/* WMS 公共物料异步选择器与数值/金额统一格式化模块（供全站单据页复用）
 *
 * 提供：
 * 1. WMS.formatNumber(value, maxDecimals) / WMS.formatQuantity(value) / WMS.formatMoney(value)
 * 2. WMS.MaterialPicker.create({ input, dropdown, fetchMaterials, onSelect, onClear, emptyText })
 *    - 统一防抖、请求序号竞态丢弃、键盘上下/回车/Esc 导航；
 *    - 全部文本字段强制经 escapeHtml 转义，防止恶意物料名/规格引发 DOM-XSS。
 */
(function (root) {
    'use strict';

    function safeEscape(value) {
        if (typeof root.escapeHtml === 'function') return root.escapeHtml(value);
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function formatNumber(value, maxDecimals) {
        var num = Number(value);
        if (!Number.isFinite(num)) return '';
        var dec = Number.isInteger(maxDecimals) && maxDecimals >= 0 ? maxDecimals : 4;
        if (Math.abs(num) < 1e-12) return '0';
        var fixed = num.toFixed(dec);
        return dec > 0 ? fixed.replace(/\.?0+$/, '') : fixed;
    }

    function formatQuantity(value) {
        return formatNumber(value, 4);
    }

    function formatMoney(value) {
        var num = Number(value);
        if (!Number.isFinite(num)) return '0.00';
        return (Math.abs(num) < 1e-12 ? 0 : num).toFixed(2);
    }

    function defaultFetchMaterials(keyword, options) {
        var kw = String(keyword || '').trim();
        var params = new URLSearchParams();
        if (kw) params.set('kw', kw);
        if (options && options.warehouseId) params.set('warehouse_id', String(options.warehouseId));
        if (options && options.includeInactive) params.set('include_inactive', '1');
        params.set('limit', String((options && options.limit) || 20));
        var url = '/api/material/search?' + params.toString();
        if (root.WMS && root.WMS.api && typeof root.WMS.api.getRaw === 'function') {
            return root.WMS.api.getRaw(url).then(function (res) {
                if (Array.isArray(res)) return res;
                if (res && Array.isArray(res.materials)) return res.materials;
                if (res && Array.isArray(res.data)) return res.data;
                throw new Error('物料查询响应无效');
            });
        }
        return Promise.reject(new Error('物料查询不可用'));
    }

    function createPicker(opts) {
        if (!opts || !opts.input || !opts.dropdown) return null;
        var input = opts.input;
        var dropdown = opts.dropdown;
        var debounceMs = Number.isFinite(opts.debounceMs) ? opts.debounceMs : 180;
        var fetcher = typeof opts.fetchMaterials === 'function' ? opts.fetchMaterials : defaultFetchMaterials;
        var timer = null;
        var reqSeq = 0;
        var items = [];
        var activeIdx = -1;

        function hide() {
            reqSeq += 1;
            if (timer) clearTimeout(timer);
            items = [];
            dropdown.classList.remove('show');
            dropdown.style.display = 'none';
            activeIdx = -1;
        }

        function highlight(idx) {
            var nodes = dropdown.querySelectorAll('.material-dropdown-item');
            nodes.forEach(function (n, i) {
                n.classList.toggle('active', i === idx);
            });
            activeIdx = idx;
            if (nodes[idx] && typeof nodes[idx].scrollIntoView === 'function') {
                nodes[idx].scrollIntoView({ block: 'nearest' });
            }
        }

        function render(list) {
            items = Array.isArray(list) ? list : [];
            activeIdx = -1;
            if (!items.length) {
                dropdown.innerHTML = '<div class="p-2 text-muted small">' + safeEscape(opts.emptyText || '未找到匹配物料') + '</div>';
                dropdown.style.display = 'block';
                dropdown.classList.add('show');
                return;
            }
            dropdown.innerHTML = items.map(function (m, idx) {
                var code = safeEscape(m.code || '');
                var name = safeEscape(m.name || '');
                var spec = safeEscape(m.spec || '');
                var unit = safeEscape(m.unit_name || m.unit || '');
                var meta = [spec, unit].filter(Boolean).join(' · ');
                return '<div class="material-dropdown-item" data-idx="' + idx + '">' +
                    '<div class="code">' + code + '</div>' +
                    '<div class="name">' + name + '</div>' +
                    (meta ? '<div class="meta small text-muted">' + meta + '</div>' : '') +
                '</div>';
            }).join('');
            dropdown.style.display = 'block';
            dropdown.classList.add('show');
            if (items.length > 0) highlight(0);
        }

        function pick(idx) {
            var mat = items[idx];
            if (!mat) return;
            hide();
            if (typeof opts.onSelect === 'function') opts.onSelect(mat);
        }

        function onInput(event) {
            hide();
            if (typeof opts.onClear === 'function') opts.onClear();
            var kw = String(input.value || '').trim();
            if (!kw || (event && event.isComposing)) return;
            timer = setTimeout(function () {
                var seq = ++reqSeq;
                Promise.resolve().then(function () { return fetcher(kw, opts); }).then(function (list) {
                    if (seq !== reqSeq) return;
                    render(list);
                }).catch(function (error) {
                    if (seq !== reqSeq) return;
                    var status = error && error.status;
                    var reason = status === 403 ? '没有物料查询权限' :
                        status === 401 ? '登录已过期' :
                        status || (error && error.message && error.message.indexOf('物料查询') === 0)
                            ? '物料查询服务异常' : '网络异常，物料查询失败';
                    dropdown.innerHTML = '<div class="p-2 text-danger small" role="alert">' + reason +
                        '，请检查后<button type="button" class="btn btn-link btn-sm" data-retry>重试</button></div>';
                    dropdown.style.display = 'block';
                    dropdown.classList.add('show');
                });
            }, debounceMs);
        }

        function onKeydown(e) {
            if (e.isComposing || e.keyCode === 229) return;
            if (e.key === 'Escape') { hide(); return; }
            if (!dropdown.classList.contains('show') || !items.length) return;
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                highlight((activeIdx + 1) % items.length);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                highlight((activeIdx - 1 + items.length) % items.length);
            } else if (e.key === 'Enter' && activeIdx >= 0) {
                e.preventDefault();
                pick(activeIdx);

            }
        }

        function onDropdownClick(e) {
            if (e.target?.closest?.('[data-retry]')) { onInput(); return; }
            var el = e.target && e.target.closest ? e.target.closest('.material-dropdown-item') : null;
            if (!el) return;
            var idx = Number(el.dataset.idx);
            if (Number.isInteger(idx)) pick(idx);
        }

        function preventBlur(event) { event.preventDefault(); }
        input.addEventListener('blur', hide);
        input.addEventListener('compositionend', onInput);
        input.addEventListener('input', onInput);
        input.addEventListener('keydown', onKeydown);
        dropdown.addEventListener('mousedown', preventBlur);
        dropdown.addEventListener('click', onDropdownClick);

        return {
            hide: hide,
            destroy: function () {
                hide();
                input.removeEventListener('blur', hide);
                input.removeEventListener('compositionend', onInput);
                dropdown.removeEventListener('mousedown', preventBlur);
                input.removeEventListener('input', onInput);
                input.removeEventListener('keydown', onKeydown);
                dropdown.removeEventListener('click', onDropdownClick);
            }
        };
    }

    root.WMS = root.WMS || {};
    root.WMS.formatNumber = formatNumber;
    root.WMS.formatQuantity = formatQuantity;
    root.WMS.formatMoney = formatMoney;
    root.WMS.MaterialPicker = Object.assign(root.WMS.MaterialPicker || {}, { create: createPicker, fetchMaterials: defaultFetchMaterials });
})(typeof window !== 'undefined' ? window : globalThis);
