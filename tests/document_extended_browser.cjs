'use strict';
// Only the isolated server owns these synthetic records. Never send a carrier order.
const assert = require('node:assert/strict');
const {chromium, login, server, repo} = require('./material_browser_check.cjs');

(async () => {
    const browser = await chromium.launch({executablePath:'/usr/bin/chromium', headless:true});
    const fixture = await server(repo, 'extended-workspace');
    try {
        const context = await browser.newContext({viewport:{width:1366,height:800}});
        const page = await login(context, fixture, 'browser-a');
        page.setDefaultTimeout(12000);
        const errors = [], writes = [], loads = [];
        page.on('pageerror', error => errors.push(error.message));
        await page.exposeFunction('blockedPolicy', policy => errors.push(policy));
        await page.addInitScript(() => document.addEventListener('securitypolicyviolation',
            event => window.blockedPolicy(event.effectiveDirective)));
        await context.route('**/*', route => {
            const req = route.request();
            if (!req.url().startsWith(fixture.origin + '/')) return route.abort();
            if (req.isNavigationRequest()) {
                console.log('NAV', new URL(req.url()).pathname, req.frame() === page.mainFrame());
                if (req.frame() === page.mainFrame()) loads.push(new URL(req.url()).pathname);
            }
            if (req.method() !== 'GET') {
                writes.push([req.method(), new URL(req.url()).pathname]);
                return route.abort();
            }
            return route.continue();
        });
        const capture = async name => {
            assert.equal(context.pages().length, 1);
            assert.equal(page.frames().length, 1);
            assert.equal(loads.length, 1, name);
            assert.deepEqual(errors, []);
            assert.deepEqual(writes, []);
            console.log('EXTRA', name, JSON.stringify({loads, writes, errors, role:'admin'}));
            if (process.argv.includes('--evidence')) {
                console.log('PNG', name, (await page.screenshot()).toString('base64'));
            }
            loads.length = 0;
        };
        const open = async path => {
            const response = await page.goto(fixture.origin + path + '?embedded=1');
            assert.equal(response.status(), 200, path);
            assert.equal(new URL(page.url()).pathname, path);
        };
        await open('/contract/1/project-bom/workbench');
        for (const tab of [1, 6, 0]) {
            const button = page.locator('#tabs [data-a="tab:' + tab + '"]');
            await button.click();
            await page.locator('#tabs [data-a="tab:' + tab + '"].active').waitFor();
        }
        await capture('project-bom');
        for (const linked of [true, false]) {
            await open('/sales/shipments/' + (linked ? '1/' : '') + 'kye/booking');
            const form = page.locator('#kyeBooking');
            assert.equal(await form.count(), 1);
            assert.equal(await form.getAttribute('data-existing'), linked ? '1' : '0');
            assert.equal((await form.innerText()).includes('SYN-DELIVERY-1'), linked);
            const name = form.locator('[name=order_name]');
            await name.fill('12');
            await name.press('End');
            await page.keyboard.type('3');
            assert.equal(await name.inputValue(), '123');
            await name.press('Tab');
            assert.equal(await name.inputValue(), '123');
            await capture(linked ? 'linked-booking' : 'independent-booking');
        }
    } finally {
        await fixture.close();
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
