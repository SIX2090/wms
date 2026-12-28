'use strict';
const assert = require('node:assert/strict');

// Exercise the actual paste listener. The storage-location column between code and quantity is read-only.
module.exports = async function otherReceipt(browser, repo, server, login, capture = async () => {}) {
    const fixture = await server(repo, 'scan-continuity');
    const failures = [];
    try {
        for (const n of [1000, 1001, 5000, 5001]) {
            const context = await browser.newContext({viewport: {width: 1920, height: 1080}});
            try {
                await context.route('**/*', r => r.request().url().startsWith(fixture.origin + '/') ?
                    r.continue() : r.abort());
                await context.grantPermissions(['clipboard-read','clipboard-write'], {origin: fixture.origin});
                const page = await login(context, fixture, 'browser-a');
                page.on('pageerror', e => failures.push([n, e.message]));
                await page.goto(fixture.origin + '/other_in_order/add?embedded=1', {waitUntil: 'networkidle'});
                assert.equal(await page.locator('[name=business_type]').first().inputValue(), '其他入库');
                const cell = page.locator('#materialTableBody .material-code:visible').first();
                await cell.click();
                await page.evaluate(count => navigator.clipboard.writeText(
                    Array.from({length: count}, (_, i) => 'SYN-M\t' + (i % 9 + 1)).join('\n')), n);
                const start = Date.now();
                await page.keyboard.press('Control+v');
                await page.waitForFunction(() => document.querySelectorAll('#materialTableBody tr').length > 500 ||
                    /粘贴未执行|粘贴失败/.test(document.body.innerText), null, {timeout: 90000});
                const data = await page.evaluate(() => {
                    const rows = [...document.querySelectorAll('#materialTableBody tr')]
                        .filter(r => r.querySelector('.material-code')?.value);
                    const values = rows.map(r => [r.querySelector('.material-code').value,
                        r.querySelector('.material-qty').value]);
                    return {rows: rows.length, first: values[0], last: values.at(-1),
                        mismatch: values.filter(([code, qty], i) => code !== 'SYN-M' || Number(qty) !== i % 9 + 1).length,
                        notice: document.body.innerText.split('\n').filter(s => /粘贴/.test(s)).slice(-2)};
                });
                console.log('PASTE', n, Date.now() - start, JSON.stringify(data));
                await capture(page, 'other-' + n);
                if (data.rows !== (n > 5000 ? 0 : n) || data.mismatch ||
                    (n > 5000 && !data.notice.join('').includes('5000'))) failures.push([n, data]);
            } finally {
                await context.close();
            }
        }
        assert.deepEqual(failures, []);
    } finally {
        await fixture.close();
    }
};
