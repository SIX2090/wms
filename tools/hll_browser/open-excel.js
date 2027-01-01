// Only active synchronously while the authorized Download button executes.
// Intercepts the official Excel window.open URL without issuing a duplicate
// HTTP request so the extension worker fetches one-time links exactly once.
(() => {
    'use strict';
    const isOrderListUrl = raw => typeof raw === 'string' &&
        /^https:\/\/bfe-epc-web-v\.huolala\.cn\/(?:\?[^#]*)?#\/order-center\/order-list(?:\?[^#]*)?$/.test(raw);
    const official = /^https:\/\/oimg\.huolala\.cn\/excel\/\d{8}\/[\w-]+\.xlsx(?:\?[^#]*)?$/;
    let armed = false, original = null;
    function disarm() {
        if (!armed) return;
        armed = false;
        if (original && window.open === wrapped) window.open = original;
        original = null;
    }
    function wrapped(url, ...rest) {
        if (armed && typeof url === 'string' && official.test(url)) {
            disarm();
            window.postMessage({type:'wms-hll-dl-url', url}, location.origin);
            return null;
        }
        return original ? original.call(this, url, ...rest) : null;
    }
    window.addEventListener('wms-hll-dl-start', () => {
        if (armed || !isOrderListUrl(location.href)) return;
        armed = true;
        original = window.open;
        window.open = wrapped;
        setTimeout(disarm, 0);
    });
    window.addEventListener('wms-hll-dl-end', disarm);
})();
