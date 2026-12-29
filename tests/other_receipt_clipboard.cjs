'use strict';
const assert = require('node:assert/strict');

// Exercise the actual paste listener. The storage-location column between code and quantity is read-only.
module.exports = async function otherReceipt(browser, repo, server, login, capture = async () => {}) {
    const fixture = await server(repo, 'other-clipboard');
    const failures = [];
    try {
        for (const count of [1000, 1001, 5000, 5001, '5000-header']) {
            const header = count === '5000-header';
            const n = header ? 5000 : count;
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
                await page.evaluate(({count, header}) => navigator.clipboard.writeText(
                    (header ? '物料编码\t数量\n' : '') +
                    Array.from({length: count}, (_, i) => 'SYN-M\t' + (i % 9 + 1)).join('\n')), {count:n, header});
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
                console.log('PASTE', count, Date.now() - start, JSON.stringify(data));
                await capture(page, 'other-' + count);
                if (data.rows !== (n > 5000 ? 0 : n) || data.mismatch ||
                    (n > 5000 && !data.notice.join('').includes('5000'))) failures.push([n, data]);
            } finally {
                await context.close();
            }
        }
        assert.deepEqual(failures, []);
        await correctOtherReceipt(browser, fixture, login);
    } finally {
        await fixture.close();
    }
};

// Keep the grid untouched until all source rows pass the second validation.
async function correctOtherReceipt(browser, fixture, login) {
    const context = await browser.newContext({viewport: {width: 1366, height: 768}});
    try {
        await context.route('**/*', r => r.request().url().startsWith(fixture.origin + '/') ?
            r.continue() : r.abort());
        await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: fixture.origin});
        const page = await login(context, fixture, 'browser-a');
        await page.goto(fixture.origin + '/other_in_order/add?embedded=1', {waitUntil: 'networkidle'});
        const text = '编码\t数量\n' + Array.from({length: 101}, (_, i) =>
            (i === 100 ? 'N3-MISSING' : 'SYN-M') + '\t' + (i + 1)).join('\n');
        const rows = page.locator('#materialTableBody tr');
        await rows.locator('.material-code:visible').first().click();
        await page.evaluate(s => navigator.clipboard.writeText(s), text);
        await page.keyboard.press('Control+v');
        const review = page.getByRole('dialog', {name: '核对其他入库明细'});
        await review.waitFor({timeout: 6000});
        assert.equal(await review.locator('tbody tr').count(), 101);
        assert.equal(await rows.locator('.material-code').first().inputValue(), '');
        const bad = review.getByLabel('源行 102 物料编码', {exact: true});
        assert.equal(await bad.inputValue(), 'N3-MISSING');
        assert.equal(await bad.evaluate(el => el === document.activeElement), true);
        await bad.fill('SYN-M');
        await review.getByText('重新校验并填入').click();
        await review.waitFor({state: 'detached'});
        const data = await rows.evaluateAll(rs => rs.map(row => [
            row.querySelector('.material-code').value, Number(row.querySelector('.material-qty').value)
        ]).filter(([code]) => code));
        assert.deepEqual(data, Array.from({length: 101}, (_, i) => ['SYN-M', i + 1]));
    } finally {
        await context.close();
    }
}

module.exports.correctOtherReceipt = correctOtherReceipt;
