/* Names and focus for the explicitly opted-in document forms and their dialogs. */
(function () {
    'use strict';
    let nextId = 0;
    let activeDialog = null;
    let lastOutsideFocus = null;
    let pending = false;
    const dialogOpeners = new WeakMap();
    const controls = 'input:not([type="hidden"]),select,textarea';

    function controlId(control) {
        if (control.id) return control.id;
        let id;
        do { id = 'wms-document-field-' + (++nextId); } while (document.getElementById(id));
        control.id = id;
        return id;
    }

    function labelControl(label) {
        // Flatpickr keeps the submitted value in a hidden input; focus its visible clone.
        const original = label.htmlFor ? document.getElementById(label.htmlFor) :
            label.parentElement.querySelector(controls + ',input.flatpickr-input');
        if (!original) return;
        const control = original._flatpickr && original._flatpickr.altInput || original;
        if (control.type === 'hidden') return;
        if (label.htmlFor && label.htmlFor === control.id) return;
        label.htmlFor = controlId(control);
    }

    function cellControls(cell) {
        const first = cell.firstElementChild;
        if (first && !first.nextElementSibling) {
            const tag = first.tagName;
            if (tag === 'INPUT') {
                return first.type === 'hidden' ? [] : [first];
            }
            if (tag === 'SELECT' || tag === 'TEXTAREA') {
                return [first];
            }
            if (tag === 'DIV' && first.firstElementChild && !first.firstElementChild.nextElementSibling &&
                first.firstElementChild.tagName === 'INPUT' && first.firstElementChild.type !== 'hidden') {
                return [first.firstElementChild];
            }
        }
        return cell.querySelectorAll(controls);
    }

    function buildHeaderTitles(table) {
        const headers = Array.from(table.querySelectorAll('thead th'));
        const titleByKey = new Map();
        const titleByIndex = headers.map(function (header) {
            const title = Array.from(header.childNodes).filter(function (node) {
                return node.nodeType === 3;
            }).map(function (node) { return node.textContent; }).join('').trim() || header.dataset.defaultLabel || '';
            if (header.dataset && header.dataset.columnKey && !titleByKey.has(header.dataset.columnKey)) {
                titleByKey.set(header.dataset.columnKey, title);
            }
            return title;
        });
        const sig = titleByIndex.join('\u0001');
        return { titleByKey, titleByIndex, sig };
    }

    function nameRowList(rows, startIndex, titleByKey, titleByIndex, sig) {
        for (let i = 0; i < rows.length; i++) {
            const row = rows[i];
            const rowSig = sig + '@' + (startIndex + i);
            if (row._wmsNamedSig === rowSig) continue;
            const prefix = '第' + (startIndex + i + 1) + '行 ';
            const cells = row.cells;
            for (let c = 0; c < cells.length; c++) {
                const cell = cells[c];
                const colKey = cell.dataset && cell.dataset.columnKey;
                const title = (colKey && titleByKey.has(colKey)) ? titleByKey.get(colKey) : titleByIndex[cell.cellIndex ?? c];
                if (!title) continue;
                const list = cellControls(cell);
                for (let j = 0; j < list.length; j++) {
                    const control = list[j];
                    if (control.hasAttribute('aria-labelledby') ||
                        (control.hasAttribute('aria-label') && !control.dataset.wmsRowName)) continue;
                    const name = prefix + title;
                    if (control.getAttribute('aria-label') !== name) control.setAttribute('aria-label', name);
                    if (control.dataset.wmsRowName !== 'true') control.dataset.wmsRowName = 'true';
                }
            }
            row._wmsNamedSig = rowSig;
        }
    }

    function nameRows(table) {
        const { titleByKey, titleByIndex, sig } = buildHeaderTitles(table);
        const rows = table.tBodies && table.tBodies[0] ? table.tBodies[0].rows : table.querySelectorAll('tbody tr');
        nameRowList(rows, 0, titleByKey, titleByIndex, sig);
    }

    function dialogControls(dialog) {
        return Array.from(dialog.querySelectorAll('button,input,select,textarea,a[href],[tabindex]'))
            .filter(function (control) {
                return !control.disabled && control.tabIndex >= 0 && control.getClientRects().length;
            });
    }

    function returnFocus(dialog) {
        const opener = dialogOpeners.get(dialog);
        dialogOpeners.delete(dialog);
        if (activeDialog === dialog) activeDialog = null;
        if (opener && opener.isConnected && !opener.disabled) opener.focus();
    }

    function openPasteDialog(dialog) {
        dialogOpeners.set(dialog, document.activeElement === document.body ? lastOutsideFocus : document.activeElement);
        activeDialog = dialog;
        dialog.setAttribute('role', 'dialog');
        dialog.setAttribute('aria-modal', 'true');
        const title = dialog.querySelector('h5');
        if (title) dialog.setAttribute('aria-labelledby', controlId(title));
        const input = dialog.querySelector('textarea');
        if (input) {
            input.setAttribute('aria-label', '粘贴导入内容');
            input.focus();
        } else if (dialogControls(dialog)[0]) dialogControls(dialog)[0].focus();
    }

    function refresh() {
        pending = false;
        if (activeDialog && !activeDialog.isConnected) returnFocus(activeDialog);
        document.querySelectorAll('form label').forEach(labelControl);
        document.querySelectorAll('table').forEach(function (table) {
            if (table.dataset && table.dataset.detailSortSuspend === '1') return;
            nameRows(table);
        });
        const confirmation = document.getElementById('completeConfirmModal');
        if (confirmation && activeDialog !== confirmation) openPasteDialog(confirmation);
    }

    function scheduleRefresh() {
        if (!pending) {
            pending = true;
            window.requestAnimationFrame(refresh);
        }
    }

    (window.WmsSheet?.events(document) || document).addEventListener('keydown', function (event) {
        if (!activeDialog || !activeDialog.isConnected) return;
        const dialog = activeDialog;
        if (event.key === 'Escape') {
            event.preventDefault();
            event.stopImmediatePropagation();
            dialog.remove();
            returnFocus(dialog);
        } else if (event.key === 'Tab') {
            const items = dialogControls(dialog);
            const first = items[0], last = items[items.length - 1];
            if (first && (!dialog.contains(document.activeElement) ||
                (event.shiftKey ? document.activeElement === first : document.activeElement === last))) {
                event.preventDefault();
                (event.shiftKey ? last : first).focus();
            }
        }
    }, true);
    (window.WmsSheet?.events(document) || document).addEventListener('focusin', function (event) {
        if (activeDialog && activeDialog.isConnected && !activeDialog.contains(event.target)) {
            const first = dialogControls(activeDialog)[0];
            if (first) first.focus();
        } else if (!activeDialog && event.target !== document.body) lastOutsideFocus = event.target;
    });
    (window.WmsSheet?.events(document) || document).addEventListener('show.bs.modal', function (event) {
        dialogOpeners.set(event.target, event.relatedTarget || document.activeElement);
    });
    (window.WmsSheet?.events(document) || document).addEventListener('shown.bs.modal', function (event) {
        refresh();
        const input = dialogControls(event.target).find(function (item) {
            return item.matches('input:not([readonly]),select,textarea:not([readonly])');
        });
        if (input) input.focus();
    });
    (window.WmsSheet?.events(document) || document).addEventListener('hidden.bs.modal', function (event) { returnFocus(event.target); });

    window.WmsFormAccessibility = {openPasteDialog: openPasteDialog};
    function initialize() {
        refresh();
        new MutationObserver(scheduleRefresh).observe(document.body, {
            childList: true, subtree: true, characterData: true,
            attributes: true, attributeFilter: ['class', 'hidden']
        });
    }
    if (document.readyState === 'loading') (window.WmsSheet?.events(document) || document).addEventListener('DOMContentLoaded', initialize);
    else initialize();
})();
