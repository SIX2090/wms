/* Refresh editable selects without restoring an obsolete selection or response. */
(function(global) {
    'use strict';
    var latest = new WeakMap();

    function refresh(options) {
        var targets = options.targets.filter(function(target) {
            return target.select && !target.select.disabled;
        });
        if (!targets.length) return Promise.resolve(false);
        var token = {};
        targets.forEach(function(target) { latest.set(target.select, token); });

        function current(target) {
            return latest.get(target.select) === token && !target.select.disabled && target.select.isConnected !== false;
        }

        return global.WMS.api.getRaw(options.url).then(function(response) {
            if (!targets.some(current)) return false;
            var items = options.itemsKey ? options.itemsKey.split('.').reduce(function(value, key) {
                return value && value[key];
            }, response) : response;
            if (!response || (response.status !== undefined && response.status !== 'success') || !Array.isArray(items)) {
                throw new Error((response && response.msg) || '刷新失败：列表数据格式不正确');
            }
            // Validate every target before mutating any dropdown.
            targets.forEach(function(target) {
                var valueKey = target.valueKey || 'id';
                if (items.some(function(item) { return !item || item[valueKey] == null || item.name == null; })) {
                    throw new Error('刷新失败：列表数据格式不正确');
                }
            });
            var applied = false;
            targets.forEach(function(target) {
                if (!current(target)) return;
                var select = target.select;
                // Read at application time: the operator may have changed it during the request.
                var selected = select.value;
                var choices = [{value: '', label: target.placeholder || '请选择'}];
                items.forEach(function(item) {
                    var value = String(item[target.valueKey || 'id']);
                    choices.push({value: value, label: String(target.label ? target.label(item) : item.name)});
                });
                if (target.keepSelected && selected && !choices.some(function(choice) { return choice.value === selected; })) {
                    // Keep an existing reference visible for correction instead of silently clearing it.
                    var previous = Array.from(select.options).find(function(option) { return option.value === selected; });
                    if (previous) {
                        var label = previous.textContent;
                        if (target.markUnavailable && !previous.disabled) label += '（已失效，请重新选择）';
                        choices.push({value: selected, label: label, disabled: !!target.markUnavailable});
                    }
                }
                if (target.keepSelected && select.options.length === choices.length &&
                    choices.every(function(choice, index) {
                        return choice.value === select.options[index].value && choice.label === select.options[index].textContent &&
                            !!choice.disabled === !!select.options[index].disabled;
                    })) return;
                var html = choices.map(function(choice) {
                    return '<option value="' + global.escapeHtml(choice.value) + '"' +
                        (choice.value && choice.value === selected ? ' selected' : '') +
                        (choice.disabled ? ' disabled' : '') + '>' +
                        global.escapeHtml(choice.label) + '</option>';
                }).join('');
                select.innerHTML = html;
                if (select.value !== selected) select.dispatchEvent(new Event('change', {bubbles: true}));
                applied = true;
            });
            return applied;
        }).catch(function(error) {
            if (targets.some(current)) throw error;
            return false;
        });
    }

    function bindMasterOptions() {
        var groups = {
            customer: {url: '/api/customers'},
            warehouse: {url: '/warehouse/api/list', itemsKey: 'warehouses'},
            department: {url: '/department/api/list', itemsKey: 'departments'},
            employee: {url: '/api/employees', itemsKey: 'data.items'}
        };
        var active = [];
        global.document.querySelectorAll('[data-master-options]').forEach(function(select) {
            var kind = select.dataset.masterOptions;
            var group = groups[kind];
            if (!group) return;
            var pending;
            function reload(force) {
                if (pending && !force) return;
                var request = refresh(Object.assign({}, group, {targets: [{
                    select: select,
                    placeholder: select.options[0].textContent,
                    keepSelected: true,
                    markUnavailable: select.hasAttribute('data-master-active-only'),
                    label: function(item) {
                        var caption = select.dataset.masterCaption;
                        if (caption === 'code' && item.code) return item.code + ' - ' + item.name;
                        if (caption === 'position' && item.position) return item.name + ' - ' + item.position;
                        return item.name;
                    }
                }]})).catch(function() {
                    // An unavailable service must not remove choices already loaded in the form.
                }).finally(function() {
                    if (pending === request) pending = null;
                });
                pending = request;
            }
            active.push({kind: kind, reload: reload});
            // Also query when using another browser profile, which does not share the channel.
            select.addEventListener('focus', function() { reload(false); });
            select.addEventListener('pointerdown', function() { reload(false); });
        });
        if (!active.length) return;
        global.addEventListener('focus', function() {
            // Re-entering the active sheet moves focus back from the sidebar
            // synchronously. No external data source has been visited.
            if (global.WmsWorkspace?.isRestoringFocus?.()) return;
            active.forEach(function(entry) { entry.reload(false); });
        });
        if (typeof global.BroadcastChannel === 'function') {
            var channel = new global.BroadcastChannel('wms_master_data_update');
            channel.onmessage = function(event) {
                active.forEach(function(entry) {
                    if (event.data && event.data.type === entry.kind + '_updated') entry.reload(true);
                });
            };
        }
    }

    function showRequiredLocation() {
        var wrap = global.document.getElementById('locationFieldWrap');
        if (!wrap) return;
        var input = wrap.querySelector('[name="location"]');
        wrap.hidden = false;
        input.disabled = false;
        input.required = true;
        input.focus();
    }

    global.WMS.selectOptions = {refresh: refresh, showRequiredLocation: showRequiredLocation};
    if (global.document && global.document.addEventListener) {
        global.document.addEventListener('DOMContentLoaded', bindMasterOptions);
    }
})(window);
