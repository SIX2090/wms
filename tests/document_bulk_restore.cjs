'use strict';
const assert = require('node:assert/strict');

module.exports = async function verifyBulkRestore(browser, repo, server, login) {
    const fixture = await server(repo, 'draft-restore');
    console.log('DRAFT_BROWSER', browser.version());
    try {
        for (const route of ['/in_order/add', '/out_order/add']) {
            for (const n of [100, 500, 1000]) {
                const context = await browser.newContext({viewport: {width: 1440, height: 900}});
                try {
                    await context.route('**/*', r => r.request().url().startsWith(fixture.origin + '/') ? r.continue() : r.abort());
                    const page = await login(context, fixture, 'browser-a');
                    const errors = [], writes = [];
                    page.on('dialog', d => d.accept());
                    page.on('pageerror', e => errors.push(e.message));
                    page.on('request', r => {
                        if (r.method() !== 'GET') writes.push([r.method(), new URL(r.url()).pathname]);
                    });
                    await page.goto(fixture.origin + route + '?embedded=1', {waitUntil: 'networkidle'});
                    const warehouse = page.locator('select[name=warehouse_id]').first();
                    assert.equal(await warehouse.inputValue(), '1');
                    await warehouse.selectOption('2');
                    await page.waitForLoadState('networkidle');
                    await page.getByRole('button', {name: /粘贴导入/}).first().click();
                    const data = Array.from({length: n}, (_, i) => 'SYN-M\t' + (i + 1) + '\t2.25');
                    await page.locator('#pasteArea').fill(data.join('\n'));
                    await page.evaluate(() => globalThis.parsePastedData());
                    await page.locator('textarea[name=remark]').first().fill('draft-' + n);
                    const capture = () => page.evaluate(() => {
                        const rows = [...document.querySelectorAll('#materialTableBody .material-code')]
                            .filter(e => e.value.trim()).map(e => {
                                const tr = e.closest('tr');
                                return [e.value, Number(tr.querySelector('.material-qty').value),
                                    Number(tr.querySelector('.material-price').value)].join('\t');
                            });
                        return {rows, remark: document.querySelector('textarea[name=remark]').value,
                            warehouse: document.querySelector('[name=warehouse_id]').value};
                    });
                    await page.waitForFunction(count => Object.keys(localStorage).some(key => {
                        if (!key.startsWith('wms:doc_draft:v1:')) return false;
                        const draft = JSON.parse(localStorage.getItem(key));
                        return draft.rows.length >= count && Object.values(draft.header).includes('draft-' + count);
                    }), n);
                    const before = await capture();
                    assert.equal(before.warehouse, '2');
                    assert.deepEqual(before.rows, data);
                    assert.equal(before.remark, 'draft-' + n);
                    await page.reload({waitUntil: 'networkidle'});
                    assert.equal((await capture()).rows.length, 0);
                    const start = Date.now();
                    await page.locator('.wms-doc-draft-restore').click();
                    await page.waitForLoadState('networkidle');
                    const restored = await capture();
                    console.log('DRAFT_RESULT', JSON.stringify({route, n, recovered: restored.rows.length,
                        ms: Date.now() - start, remark: restored.remark, warehouse: restored.warehouse,
                        differences: data.filter((r, i) => restored.rows[i] !== r).length, errors, writes}));
                    assert.deepEqual(restored, before);
                    assert.deepEqual(errors, []);
                    assert.deepEqual(writes, []);
                } finally {
                    await context.close();
                }
            }
        }
    } finally {
        await fixture.close();
    }
};
