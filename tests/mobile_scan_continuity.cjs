'use strict';
// Run with the isolated document_workspace_browser.cjs driver, including its server identity check.
const assert = require('node:assert/strict');

module.exports = async function scanContinuity(browser, repo, server, login, capture = async () => {}) {
    const fixture = await server(repo, 'scan-continuity');
    const context = await browser.newContext({isMobile: true, hasTouch: true, viewport: {width: 390, height: 844}});
    const failures = [];
    const check = (key, data, passed) => {
        console.log('OBS', JSON.stringify({key, data, passed}));
        if (!passed) failures.push(key);
    };
    try {
        await context.route('**/*', route => route.request().url().startsWith(fixture.origin + '/') ?
            route.continue() : route.abort());
        const page = await login(context, fixture, 'browser-a');
        const errors = [], writes = [];
        page.on('pageerror', e => errors.push(e.message));
        page.on('request', req => {
            if (req.method() !== 'GET') writes.push(new URL(req.url()).pathname);
        });
        page.setDefaultTimeout(12000);
        const warehouse = page.locator('#warehouseInput');
        const go = mode => page.goto(fixture.origin + '/mobile/scan?mode=' + mode);
        const lookup = async () => {
            await page.locator('#scanCode').fill('SYN-M');
            const [response] = await Promise.all([
                page.waitForResponse(r => r.url().includes('/mobile/api/stock_lookup?')),
                page.locator('#lookupBtn').click()
            ]);
            assert.equal(response.status(), 200);
            await page.waitForFunction(() => /成功|带出/.test(document.querySelector('#scanStatus').textContent));
            assert.equal(await page.locator('#materialStock').innerText(), '5');
        };
        const reenter = async mode => {
            await page.locator('[data-mobile-tab=home]').click();
            await page.locator('[data-scan-tab=' + mode + ']').click();
            await warehouse.waitFor();
            // The select precedes the scanner script. Record both parse-time and initialized values.
            const early = await warehouse.evaluate(el => [document.readyState, el.value]);
            await page.waitForLoadState('domcontentloaded');
            const ready = await warehouse.inputValue();
            console.log('WAREHOUSE_READY', mode, JSON.stringify({early, ready}));
            if (early[0] !== 'loading') assert.equal(early[1], ready);
            return ready;
        };
        for (const [width, height] of [[320,740],[375,740],[414,740],[360,800],[390,844],[430,932],[768,1024]]) {
            await page.setViewportSize({width, height});
            await go('query');
            assert.equal(await warehouse.locator('option:not([value=""])').count(), 4);
            await warehouse.selectOption('合成乙仓');
            await lookup();
            // Wait for layout and entrance animations. No scrolling or Playwright click auto-scroll.
            await page.waitForTimeout(600);
            const bounds = await page.locator('#submitBtn').evaluate(btn => {
                const rect = btn.getBoundingClientRect();
                const nav = document.querySelector('.h5-app-nav').getBoundingClientRect();
                const fractions = [.1, .5, .9];
                const points = fractions.flatMap(x => fractions.map(y => btn.contains(document.elementFromPoint(
                    rect.x + rect.width * x, rect.y + rect.height * y))));
                return {points, nav: nav.top, bottom: rect.bottom, x: rect.x + rect.width / 2,
                    y: rect.y + rect.height / 2, scroll: scrollY};
            });
            check('repeat-' + width, bounds, bounds.points.every(Boolean) && bounds.bottom <= bounds.nav);
            await capture(page, 'query-' + width);
            if (bounds.points[4] && bounds.bottom <= bounds.nav) {
                const [res] = await Promise.all([
                    page.waitForResponse(r => r.url().includes('/mobile/api/stock_lookup?')),
                    page.touchscreen.tap(bounds.x, bounds.y)
                ]);
                assert.equal(res.status(), 200);
                assert.equal(new URL(res.url()).searchParams.get('warehouse'), '合成乙仓');
            }
            const value = await reenter('query');
            check('return-' + width, value, value === '合成乙仓');
            if (width === 390) await capture(page, 'return-390');
        }
        for (const mode of ['in', 'out']) {
            await page.setViewportSize({width: 390, height: 844});
            await go(mode);
            await warehouse.selectOption('合成乙仓');
            const value = await reenter(mode);
            check(mode + '-return', value, value === '合成乙仓');
            await warehouse.selectOption('合成乙仓');
            await page.locator('#batchMode').check();
            for (const qty of ['4', '3']) {
                await lookup();
                await page.locator('#quantityInput').fill(qty);
                await page.locator('#submitBtn').click();
                await page.waitForFunction(n => document.querySelector('#batchCount').textContent === n,
                    qty === '4' ? '1' : '2');
            }
            const panel = page.locator('#batchPanel');
            await panel.evaluate(el => el.scrollIntoView({block: 'center', behavior: 'instant'}));
            const shown = await panel.innerText();
            check(mode + '-sum', shown, /累计\s*7(?![\d.])/.test(shown) &&
                await panel.locator('.mobile-batch-row').count() === 2);
            await capture(page, mode + '-sum');
            const remove = panel.locator('.mobile-batch-row button');
            await remove.last().click();
            const remaining = await panel.innerText();
            check(mode + '-remove', remaining, /累计\s*4(?![\d.])/.test(remaining) && !/累计\s*7/.test(remaining));
            await remove.click();
        }
        await go('in&warehouse=BW-A');
        assert.equal(await warehouse.inputValue(), '合成甲仓');
        await warehouse.selectOption('合成乙仓');
        assert.deepEqual(errors, []);
        assert.deepEqual(writes, []);
        await page.locator('[data-mobile-tab=me]').click();
        await page.locator('.h5-profile a[href="/logout"]').click();
        await page.waitForURL(url => url.pathname === '/login');
        await login(context, fixture, 'browser-b', '管理员', page);
        await go('in');
        check('switch', await warehouse.inputValue(), await warehouse.inputValue() === '合成甲仓');
        const state = await (await page.request.get(fixture.origin + '/__lab/state',
            {headers: {'X-Lab-Instance': fixture.instance}})).json();
        check('balances', state, state.stock === 25 && state.location_stock === 25 &&
            state.transaction_stock === 25 && JSON.stringify(state.warehouses) === '[[1,20],[2,5]]');
        assert.deepEqual(failures, []);
    } finally {
        await context.close();
        await fixture.close();
    }
};
