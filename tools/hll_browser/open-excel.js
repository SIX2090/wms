// Only active synchronously while the authorized Download button executes.
// Converts an official Excel window.open call into a cookie-free GET so the
// browser popup blocker never suppresses relay downloads or writes to Downloads.
(() => {
    'use strict';
    const orderPage = 'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list';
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
            fetch(url, {method:'GET', mode:'no-cors', credentials:'omit', cache:'no-store'}).catch(() => {});
            return null;
        }
        return original ? original.call(this, url, ...rest) : null;
    }
    window.addEventListener('wms-hll-dl-start', () => {
        if (armed || location.href !== orderPage) return;
        armed = true;
        original = window.open;
        window.open = wrapped;
        setTimeout(disarm, 0);
    });
    window.addEventListener('wms-hll-dl-end', disarm);
})();
