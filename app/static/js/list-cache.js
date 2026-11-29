/* Atomically refresh full master-data arrays without applying obsolete responses. */
(function(global) {
    'use strict';
    var latest = new WeakMap();

    function refresh(target, url) {
        var token = {};
        latest.set(target, token);
        return global.WMS.api.getRaw(url).then(function(items) {
            if (latest.get(target) !== token) return false;
            var ids = new Set();
            if (!Array.isArray(items) || items.some(function(item) {
                if (!item || item.id == null || String(item.id) === '' || typeof item.name !== 'string') return true;
                var id = String(item.id);
                if (ids.has(id)) return true;
                ids.add(id);
                return false;
            })) {
                throw new Error((items && items.msg) || '刷新失败：列表数据格式不正确');
            }
            // Keep the same array: search handlers close over this reference.
            target.length = 0;
            items.forEach(function(item) { target.push(item); });
            return true;
        }).catch(function(error) {
            if (latest.get(target) !== token) return false;
            throw error;
        });
    }

    var watchers = new WeakMap();

    function watch(target, url, eventType) {
        if (watchers.has(target)) return watchers.get(target);
        var pending;
        function reload(force) {
            if (pending && !force) return pending;
            var request = refresh(target, url).catch(function() { return false; }).finally(function() {
                if (pending === request) pending = null;
            });
            pending = request;
            return request;
        }
        if (typeof global.BroadcastChannel === 'function') {
            var channel = new global.BroadcastChannel('wms_master_data_update');
            channel.onmessage = function(event) {
                if (event.data && event.data.type === eventType) reload(true);
            };
        }
        watchers.set(target, reload);
        return reload;
    }

    global.WMS = global.WMS || {};
    global.WMS.listCache = {refresh: refresh, watch: watch};
})(window);
