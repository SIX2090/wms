/* H5 presentation state only: never changes business requests or credentials. */
(function () {
    'use strict';
    if (!document.body.classList.contains('mobile-app-page')) return;
    // Scripted document turns and ordinary links must keep the same H5 shell.
    window.WmsMobileUrl = function (href) {
        if (!href || href.charAt(0) === '#') return href;
        var target;
        try { target = new URL(href, window.location.href); } catch (error) { return href; }
        if (target.origin !== window.location.origin || !/^https?:$/.test(target.protocol)) return href;
        if (/^\/(?:api|static)(?:\/|$)/.test(target.pathname) || /\/(?:download|print|export)[^/]*(?:\/|$)/.test(target.pathname)) return href;
        if (target.searchParams.get('embedded') === '1') return href;
        if (['token', 'signature', 'sig'].some(function (key) { return target.searchParams.has(key); })) return href;
        target.searchParams.set('mobile', '1');
        return target.pathname + target.search + target.hash;
    };
    document.addEventListener('click', function (event) {
        var link = event.target.closest && event.target.closest('a[href]');
        if (!link || link.hasAttribute('download') || link.hasAttribute('data-mobile-desktop') || link.target) return;
        var href = link.getAttribute('href');
        var target = window.WmsMobileUrl(href);
        if (target !== href) link.href = target;
    });
    document.querySelectorAll('form').forEach(function (form) {
        if ((form.method || 'get').toLowerCase() !== 'get' || form.querySelector('[name="mobile"]')) return;
        var action;
        try { action = new URL(form.action || window.location.href, window.location.href); } catch (error) { return; }
        if (action.origin !== window.location.origin || /^\/(?:api|static)(?:\/|$)/.test(action.pathname) || /\/(?:download|print|export)[^/]*(?:\/|$)/.test(action.pathname)) return;
        var input = document.createElement('input');
        input.type = 'hidden'; input.name = 'mobile'; input.value = '1'; form.appendChild(input);
    });
})();
