/* WMS 单据明细表 WPS 风格右键行操作菜单模块（从 app.js 拆分） */
// 单据明细表行操作菜单（详情页草稿态统一 WPS 风格：上方/下方一次插入 N 行、保存新增行、复制行、删除行）。
if (typeof window !== 'undefined') window.WmsDetailRowActions = (function() {
    var configs = [];
    var activeContext = null;
    var menu = null;
    var MAX_DETAIL_INSERT = 50;

    function clampCount(raw) {
        var n = parseInt(String(raw == null ? '1' : raw).trim(), 10);
        if (!isFinite(n) || n < 1) return 1;
        return Math.min(MAX_DETAIL_INSERT, n);
    }

    function getMenu() {
        if (menu) return menu;
        menu = document.createElement('div');
        menu.className = 'wms-row-context-menu';
        menu.setAttribute('role', 'menu');
        menu.style.minWidth = '226px';
        menu.style.maxHeight = 'calc(100vh - 16px)';
        menu.style.overflowY = 'auto';
        menu.innerHTML = (typeof window !== 'undefined' && window.WMS_DETAIL_ROW_MENU_TEMPLATE) || '';
        menu.addEventListener('click', function(event) {
            if (event.target.closest('.wms-row-context-count-input')) {
                event.stopPropagation();
                return;
            }
            var button = event.target.closest('button[data-action]');
            if (!button || button.disabled) return;
            var actionKey = button.dataset.action;
            var countRow = button.closest('.wms-row-context-count-row');
            var count = countRow ? clampCount(countRow.querySelector('.wms-row-context-count-input')?.value) : 1;
            runAction(actionKey, count);
        });
        menu.querySelectorAll('.wms-row-context-count-input').forEach(function(inp) {
            inp.addEventListener('pointerdown', function(e) { e.stopPropagation(); });
            inp.addEventListener('keydown', function(e) {
                e.stopPropagation();
                if (e.key === 'Enter') {
                    e.preventDefault();
                    var rowEl = inp.closest('.wms-row-context-count-row');
                    runAction(rowEl ? rowEl.dataset.countAction : 'insertBelow', clampCount(inp.value));
                } else if (e.key === 'Escape') {
                    e.preventDefault();
                    hideMenu();
                }
            });
        });
        document.body.appendChild(menu);
        return menu;
    }

    function hideMenu() {
        if (menu) menu.classList.remove('show');
    }

    function isEditable(config) {
        if (typeof config.editable === 'function') return !!config.editable();
        return config.editable !== false;
    }

    function rowIsEmpty(row) {
        return !row || !!row.querySelector('.empty-state, td[colspan]');
    }

    function findConfigForElement(element) {
        for (var i = configs.length - 1; i >= 0; i--) {
            var config = configs[i];
            var table = document.querySelector(config.tableSelector);
            if (table && table.contains(element)) {
                config.table = table;
                return config;
            }
        }
        return null;
    }

    function findRow(config, element, allowEmpty) {
        var table = config.table || document.querySelector(config.tableSelector);
        if (!table || !element) return null;
        var row = element.closest(config.rowSelector || 'tbody tr');
        if (!row || !table.contains(row) || row.closest('thead,tfoot')) return null;
        if (!allowEmpty && rowIsEmpty(row)) return null;
        return row;
    }

    function setActive(config, row) {
        if (activeContext && activeContext.row) {
            activeContext.row.classList.remove('wms-row-action-active');
        }
        activeContext = { config: config, row: row || null };
        if (row) row.classList.add('wms-row-action-active');
        if (typeof config.onActiveRow === 'function') config.onActiveRow(row);
    }

    function actionEnabled(config, row, actionKey) {
        if (!isEditable(config)) return false;
        if (actionKey === 'saveInline') {
            return !!(row && row.classList && row.classList.contains('new-item-row') && typeof config.saveInline === 'function');
        }
        if (actionKey === 'add' || actionKey === 'insertBelow') {
            return typeof config.insertBelow === 'function' || typeof config.add === 'function' || typeof config.insert === 'function';
        }
        if (actionKey === 'insert' || actionKey === 'insertAbove') {
            return typeof config.insertAbove === 'function' || typeof config.insert === 'function' || typeof config.add === 'function';
        }
        if (!row || rowIsEmpty(row)) return false;
        if (actionKey === 'copy') return typeof config.copy === 'function';
        if (actionKey === 'remove') return typeof config.remove === 'function';
        return false;
    }

    function showMenu(config, row, x, y) {
        if (!isEditable(config)) return;
        setActive(config, row);
        var menuEl = getMenu();
        var canSaveInline = actionEnabled(config, row, 'saveInline');
        var saveBtn = menuEl.querySelector('[data-action="saveInline"]');
        var saveSep = menuEl.querySelector('[data-sep="saveInline"]');
        if (saveBtn) saveBtn.style.display = canSaveInline ? '' : 'none';
        if (saveSep) saveSep.style.display = canSaveInline ? '' : 'none';
        menuEl.querySelectorAll('.wms-row-context-count-input').forEach(function(inp) { inp.value = '1'; });
        ['copy', 'remove'].forEach(function(key) {
            var button = menuEl.querySelector('button[data-action="' + key + '"]');
            if (button) button.disabled = !actionEnabled(config, row, key);
        });
        menuEl.style.left = x + 'px';
        menuEl.style.top = y + 'px';
        menuEl.classList.add('show');

        var rect = menuEl.getBoundingClientRect();
        var nextLeft = Math.max(8, Math.min(x, window.innerWidth - rect.width - 8));
        var nextTop = y;
        if (nextTop + rect.height > window.innerHeight - 8) nextTop = Math.max(8, y - rect.height);
        if (nextTop + rect.height > window.innerHeight - 8) nextTop = Math.max(8, window.innerHeight - rect.height - 8);
        menuEl.style.left = nextLeft + 'px';
        menuEl.style.top = nextTop + 'px';
    }

    function rowFromFocus(config) {
        var table = config.table || document.querySelector(config.tableSelector);
        if (!table) return null;
        if (document.activeElement && table.contains(document.activeElement)) {
            return findRow(config, document.activeElement, false);
        }
        return activeContext && activeContext.config === config ? activeContext.row : null;
    }

    function currentContext() {
        if (activeContext && activeContext.config && document.querySelector(activeContext.config.tableSelector)) {
            activeContext.row = rowFromFocus(activeContext.config) || activeContext.row;
            return activeContext;
        }
        for (var i = configs.length - 1; i >= 0; i--) {
            var config = configs[i];
            var table = document.querySelector(config.tableSelector);
            if (table && document.activeElement && table.contains(document.activeElement)) {
                config.table = table;
                return { config: config, row: rowFromFocus(config) };
            }
        }
        return null;
    }

    function runAction(actionKey, rawCount) {
        var context = currentContext();
        if (!context || !actionEnabled(context.config, context.row, actionKey)) {
            hideMenu();
            return;
        }
        hideMenu();
        var count = clampCount(rawCount);
        var cfg = context.config;
        var row = context.row;
        if (actionKey === 'saveInline' && typeof cfg.saveInline === 'function') {
            cfg.saveInline(row);
            return;
        }
        if (actionKey === 'insertAbove' || actionKey === 'insert') {
            if (typeof cfg.insertAbove === 'function') cfg.insertAbove(row, count);
            else if (typeof cfg.insert === 'function') { for (var i = 0; i < count; i++) cfg.insert(row); }
            else if (typeof cfg.add === 'function') { for (var j = 0; j < count; j++) cfg.add(row); }
            return;
        }
        if (actionKey === 'insertBelow' || actionKey === 'add') {
            if (typeof cfg.insertBelow === 'function') cfg.insertBelow(row, count);
            else {
                var nextSibling = row ? row.nextElementSibling : null;
                if (nextSibling && typeof cfg.insert === 'function') {
                    for (var k = 0; k < count; k++) cfg.insert(nextSibling);
                } else if (typeof cfg.add === 'function') {
                    for (var m = 0; m < count; m++) cfg.add(row);
                }
            }
            return;
        }
        if (actionKey === 'copy') cfg.copy(row);
        if (actionKey === 'remove') cfg.remove(row);
    }

    function register(config) {
        if (!config || !config.tableSelector) return;
        configs = configs.filter(function(item) {
            return item.tableSelector !== config.tableSelector;
        });
        configs.push(config);
        var table = document.querySelector(config.tableSelector);
        if (table) table.classList.add('wms-row-actions-table');
    }

    document.addEventListener('contextmenu', function(event) {
        var config = findConfigForElement(event.target);
        if (!config || !isEditable(config)) return;
        var row = findRow(config, event.target, true);
        if (!row) return;
        event.preventDefault();
        showMenu(config, rowIsEmpty(row) ? null : row, event.clientX, event.clientY);
    });

    document.addEventListener('click', function(event) {
        if (menu && !event.target.closest('.wms-row-context-menu')) hideMenu();
        var config = findConfigForElement(event.target);
        if (!config || !isEditable(config)) return;
        var row = findRow(config, event.target, false);
        if (row) setActive(config, row);
    });

    document.addEventListener('keydown', function(event) {
        if (event.key === 'Escape') {
            hideMenu();
            return;
        }
        if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        var keyMap = { '1': 'add', '2': 'insert', '3': 'copy', '4': 'remove' };
        var actionKey = keyMap[event.key];
        if (!actionKey) return;
        var context = currentContext();
        if (!context || !actionEnabled(context.config, context.row, actionKey)) return;
        event.preventDefault();
        runAction(actionKey);
    });

    window.addEventListener('scroll', hideMenu, true);
    window.addEventListener('resize', hideMenu);

    return {
        register: register,
        hide: hideMenu
    };
})();
