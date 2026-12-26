'use strict';
// Uses the authenticated, isolated page from document_workspace_browser.cjs.
const assert = require('node:assert/strict');

module.exports = async function verifyScriptPolicy(page, origin) {
    const pairs = [
        ['/in_order?type=product', '/in_order/add?type=product'],
        ['/in_order?type=purchase_in', '/in_order/add'],
        ['/other_in_order', '/other_in_order/add'],
        ['/out_order', '/out_order/add'],
        ['/other_out_order', '/other_out_order/add'],
        ['/out_order?type=purchase_return', '/out_order/add?type=purchase_return'],
        ['/after_sale_out', '/after_sale_out/add']
    ];
    // Keep violations across both in-place transitions and legacy navigations.
    const violations = [];
    await page.exposeFunction('recordSheetScriptBlock', directive => violations.push(directive));
    await page.addInitScript(() => {
        window.scriptBlocks = [];
        document.addEventListener('securitypolicyviolation', e => {
            if (e.disposition === 'enforce' && e.effectiveDirective.startsWith('script-src')) {
                window.scriptBlocks.push(e.effectiveDirective);
                window.recordSheetScriptBlock(e.effectiveDirective);
            }
        });
    });
    const embedded = path => path + (path.includes('?') ? '&' : '?') + 'embedded=1';
    for (const [source,target] of pairs) {
        const response = await page.goto(origin + embedded(source));
        assert.match(await response.headerValue('content-security-policy'), /script-src-attr 'none'/);
        await page.evaluate(() => { window.sheetSourceDocument = document; });
        await page.locator('#wmsLookupBody a[href="' + target + '"]').first().click();
        const table = page.locator('#wmsDocumentBody:not([inert]) #materialTableBody');
        await table.waitFor({state:'attached'});
        assert.equal(page.url(), origin + embedded(target));
        assert.equal(await page.evaluate(() => WmsWorkspace.source()), embedded(source));
        const rows = table.locator('tr');
        // The new document attaches its empty tbody before the controller builds the rows.
        await rows.first().waitFor({state:'visible'});
        const before = await rows.count();
        assert.ok(before > 0, target + ' missing initial rows');
        assert.equal(await page.evaluate(() => window.sheetSourceDocument === document), true, target);
        if (target === '/after_sale_out/add') {
            await page.locator('[data-aso-add]').click();
        } else {
            await page.locator('button[data-order-click="insert"]').first().click();
        }
        assert.deepEqual(await page.evaluate(() => window.scriptBlocks), [], target);
        if (target === '/after_sale_out/add') assert.equal(await rows.count(), before + 1);
        else assert.ok(await table.evaluate(el => el.contains(document.activeElement)), target);
    }

    for (const [list,number] of [[pairs[0][0],'BROWSER-IN-2'],[pairs[4][0],'BROWSER-OUT-2']]) {
        await page.goto(origin + embedded(list));
        await page.locator('#wmsLookupBody a:visible').filter({hasText:number}).first().click();
        await page.waitForFunction(expected =>
            document.querySelector('#wmsDocumentPage')?.dataset.number === expected &&
            document.querySelector('#wmsDocumentMode')?.textContent === '查看', number);
        assert.deepEqual(violations, [], number);
    }

    const [source,target] = pairs[0];
    await page.goto(origin + embedded(source));
    await page.locator('#wmsLookupBody a[href="' + target + '"]').first().click();
    const remark = page.locator('textarea[name=remark]:visible').first();
    // The shell is visible but inert while external controllers are mounting.
    await page.locator('#wmsDocumentBody:not([inert]) textarea[name=remark]:visible').first().waitFor();
    await remark.fill('待确认');
    assert.equal(await remark.inputValue(), '待确认');
    await page.waitForFunction(() => !!window.WmsDocumentBrowse);
    assert.equal(await page.evaluate(() => WmsDocumentBrowse.hasUnsavedChanges()), true);
    await page.waitForLoadState('load');
    assert.equal(await page.evaluate(() => WmsDocumentBrowse.hasUnsavedChanges()), true);
    const back = page.locator('a[data-wms-back]:visible').first();
    await back.click();
    await page.locator('dialog.wms-turn-dialog button[value=stay]').click();
    assert.equal(await remark.inputValue(), '待确认');
    await back.click();
    await page.locator('dialog.wms-turn-dialog button[value=discard]').click();
    await page.locator('#inOrderTable').waitFor();
    assert.equal(page.url(), origin + embedded(source));
    assert.equal(await page.evaluate(() => WmsWorkspace.source()), undefined);
    assert.equal(await page.locator('script[src*="/js/pages/material-shell-actions.js"]').count(), 1);
    assert.deepEqual(await page.evaluate(() => window.scriptBlocks), []);

    // Keep the real controller pending until the user has typed and tried to go back.
    await page.waitForLoadState('load');
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    const script = origin + '/static/js/document-browse.js*';
    const hold = async route => {
        await pending;
        await route.fulfill({path:require('node:path').join(__dirname, '../app/static/js/document-browse.js')});
    };
    await page.locator('#wmsLookupBody a[href="' + target + '"]').first().click();
    await page.waitForFunction(() => !!window.WmsDocumentBrowse);
    assert.equal(await page.evaluate(() => WmsWorkspace.source()), embedded(source));
    await page.route(script, hold, {times:1});
    try {
        // A manual refresh still exposes the early Back link before document-browse loads.
        await page.reload({waitUntil:'commit'});
        await remark.fill('提前输入');
        assert.equal(await page.evaluate(() => !!window.WmsDocumentBrowse), false);
        await back.click({noWaitAfter:true});
        await back.click({noWaitAfter:true});
    } finally {
        release();
    }
    const stay = page.locator('dialog.wms-turn-dialog button[value=stay]');
    await stay.click();
    assert.equal(await remark.inputValue(), '提前输入');
    await back.click();
    await page.locator('dialog.wms-turn-dialog button[value=discard]').click();
    await page.locator('#inOrderTable').waitFor();
    assert.equal(page.url(), origin + embedded(source));
    assert.deepEqual(violations, []);
};
