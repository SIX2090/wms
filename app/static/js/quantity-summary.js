/** Live, unsaved document quantities. Reads entry rows only; never writes business data. */
(function(global) {
    'use strict';
    var WMS = global.WMS = global.WMS || {};
    var quantityFormatter = typeof Intl !== 'undefined' && Intl.NumberFormat
        ? new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 })
        : null;

    function refresh(tableId) {
        document.querySelectorAll('[data-quantity-summary]').forEach(function(summary) {
            if (tableId && summary.dataset.quantitySummary !== tableId) return;
            var table = document.getElementById(summary.dataset.quantitySummary);
            if (!table) return;
            if (table.dataset && table.dataset.detailSortSuspend === '1') return;
            var total = 0;
            var matSel = summary.dataset.materialSelector;
            var qtySel = summary.dataset.quantitySelector;
            var rows = table.tBodies && table.tBodies[0] ? table.tBodies[0].rows : table.querySelectorAll('tbody tr');
            for (var i = 0; i < rows.length; i++) {
                var row = rows[i];
                var code = matSel ? row.querySelector(matSel) : null;
                if (code && !String(code.value || '').trim()) continue;
                var cell = row.querySelector(qtySel);
                if (!cell) continue;
                // Existing detail cells become inputs while editing. Prefer that
                // unsaved input over the rendered cell text/server-side data-value.
                var input = cell.tagName === 'INPUT' ? cell : (cell.querySelector ? cell.querySelector('input') : null);
                var raw = input ? input.value : ('value' in cell ? cell.value :
                    (cell.dataset && cell.dataset.value !== undefined ? cell.dataset.value : cell.textContent));
                var preview = WMS.reviewedQuantity?.(input || cell);
                var value = Number(String(preview ?? raw).trim());
                if (Number.isFinite(value)) total += value;
            }
            var output = summary.querySelector('[data-quantity-value]');
            if (!output) return;
            var formatted = quantityFormatter
                ? quantityFormatter.format(total)
                : total.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
            if (output.textContent !== formatted) output.textContent = formatted;
        });
    }

    WMS.refreshQuantityTotals = refresh;
    function init() {
        var sheet = global.WmsSheet;
        var signal = sheet && sheet.signal;
        document.querySelectorAll('[data-quantity-summary]').forEach(function(summary) {
            var id = summary.dataset.quantitySummary;
            var table = document.getElementById(id);
            if (!table) return;
            if (table._wmsQuantitySummaryObserver) {
                try { table._wmsQuantitySummaryObserver.disconnect(); } catch (_e) {}
                table._wmsQuantitySummaryObserver = null;
            }
            var queued = false;
            var scheduleUpdate = function() {
                if (table._wmsBulkMutating || (table.dataset && table.dataset.detailSortSuspend === '1')) return;
                if (queued) return;
                queued = true;
                Promise.resolve().then(function() {
                    queued = false;
                    if (table.isConnected !== false) refresh(id);
                });
            };
            var bind = function(target, eventName, handler) {
                if (sheet && typeof sheet.listen === 'function') {
                    sheet.listen(target, eventName, handler);
                } else {
                    target.addEventListener(eventName, handler);
                }
            };
            bind(table, 'input', scheduleUpdate);
            bind(table, 'change', scheduleUpdate);
            // Row insertion, copy, deletion, import and restored drafts all change the grid.
            var body = table.querySelector('tbody');
            if (body && typeof MutationObserver === 'function') {
                var observer = new MutationObserver(scheduleUpdate);
                observer.observe(body, {
                    childList: true, subtree: true, characterData: true
                });
                table._wmsQuantitySummaryObserver = observer;
                if (signal && typeof signal.addEventListener === 'function') {
                    signal.addEventListener('abort', function() {
                        observer.disconnect();
                        if (table._wmsQuantitySummaryObserver === observer) {
                            table._wmsQuantitySummaryObserver = null;
                        }
                    }, { once: true });
                }
            }
            var form = table.closest('form');
            if (form) {
                bind(form, 'reset', function() {
                    var timerFn = (sheet && typeof sheet.timeout === 'function') ? sheet.timeout : global.setTimeout;
                    timerFn(function() { refresh(id); }, 0);
                });
            }
            refresh(id);
        });
    }
    if (document.readyState === 'loading') {
        if (global.WmsSheet && typeof global.WmsSheet.listen === 'function') {
            global.WmsSheet.listen(document, 'DOMContentLoaded', init);
        } else {
            document.addEventListener('DOMContentLoaded', init);
        }
    } else {
        init();
    }
})(window);
