'use strict';
// python scripts/run_ci_isolated.py -- node tests/document_workspace_browser.cjs
// The shared harness checks process isolation before loading the browser driver.
const {chromium, server, login, repo} = require('./material_browser_check.cjs');
const assert = require('node:assert/strict');

// BUG-2026-12-27-019. replaceState exposes the target address before the
// replacement document has arrived. The detached controllers cannot accept edits.
async function delayedPolicyChange(p, fixture) {
    await p.goto(fixture.origin+'/');
    await p.waitForFunction(()=>WmsTabs.getActiveFrame()?.contentDocument?.location.pathname==='/' &&
        WmsTabs.getActiveFrame().contentDocument.readyState==='complete');
    const target='/in_order/add';
    const observations=[];
    for (const from of ['/transfer/add','/transfer']) {
        const lookup=from==='/transfer';
        const ids=lookup ? ['wmsLookupPage','wmsLookupBody'] : ['wmsDocumentPage','wmsDocumentBody'];
        await p.evaluate(path=>WmsTabs.open(path,'调拨'),from);
        await p.waitForFunction(({from,ids})=>{
            const win=WmsTabs.getActiveFrame()?.contentWindow;
            return win?.location.pathname===from && win.document.readyState==='complete' &&
                win.WmsWorkspace && ids.every(id=>win.document.getElementById(id)?.inert===false);
        },{from,ids});
        let resume;
        const hold=new Promise(resolve=>{resume=resolve;});
        const pattern='**/in_order/add*';
        const intercept=async route=>{
            if (route.request().isNavigationRequest()) await hold;
            await route.continue();
        };
        await p.route(pattern,intercept);
        let blocked;
        try {
            await Promise.all([
                p.waitForRequest(r=>r.isNavigationRequest() && new URL(r.url()).pathname===target),
                p.evaluate(path=>WmsTabs.open(path,'采购入库'),target)
            ]);
            blocked=await p.evaluate(ids=>{
                const doc=WmsTabs.getActiveFrame().contentDocument;
                return {path:doc.location.pathname,locked:ids.map(id=>doc.getElementById(id)?.inert)};
            },ids);
            console.log('POLICY_WAIT',from,JSON.stringify(blocked));
        } finally {
            resume();
        }
        await p.waitForFunction(()=>{
            const win=WmsTabs.getActiveFrame()?.contentWindow;
            return win?.document.readyState==='complete' && win.WmsDocumentBrowse?.key==='in_order' &&
                win.document.querySelector('#wmsDocumentBody')?.inert===false;
        });
        await p.unroute(pattern,intercept);
        observations.push(blocked);
    }
    assert.deepEqual(observations,[{path:target,locked:[true,true]},{path:target,locked:[true,true]}]);
}

async function verifyReportSelection(page, origin) {
    const report = 'inventory_analysis';
    const select = page.locator('#warehouse_id');
    for (const [id, stock] of [['1',20], ['2',5]]) {
        const ready = page.waitForResponse(r => {
            const url = new URL(r.url());
            return url.pathname === '/report/api/' + report && url.searchParams.get('warehouse_id') === id;
        });
        if (id === '1') {
            await page.goto(origin + '/report/view/' + report + '?embedded=1');
        } else {
            await select.selectOption(id);
            await page.locator('#filterForm button[type=submit]').click();
        }
        const response = await ready;
        assert.equal(response.status(), 200);
        assert.equal(await select.inputValue(), id);
        assert.deepEqual((await response.json()).data.map(row => Number(row.stock)), [stock]);
        await page.waitForFunction(expected => [...document.querySelectorAll('#tableBody tr')].some(row =>
            row.innerText.includes('SYN-M') && [...row.cells].some(cell => Number(cell.innerText) === expected)), stock);
    }
    await select.selectOption('');
    assert.match(await page.locator('#tableBody').innerText(), /请先选择仓库/);
    assert.equal(await page.locator('#tableBody').getByText('SYN-M').count(), 0);
    for (const suffix of ['', '?warehouse_id=']) {
        const denied = await page.request.get(origin + '/report/api/' + report + suffix);
        assert.equal(denied.status(), 400);
        assert.match((await denied.json()).msg, /请选择仓库/);
    }
    console.log('Report warehouse selection, stock 20 and 5, clear and denial passed');
}

async function verify(browser, fixture) {
    const context = await browser.newContext({viewport:{width:1366,height:768}});
    await context.route('**/*', route => route.request().url().startsWith(fixture.origin + '/') ?
        route.continue() : route.abort());
    const p = await login(context, fixture, 'browser-a');
    const errors = [];
    const writes = [];
    p.on('pageerror', error => errors.push(error.message));
    p.on('request', r => {
        if (r.method() !== 'GET') writes.push(new URL(r.url()).pathname);
    });
    p.on('response', r => {
        if (r.status() >= 400) errors.push(new URL(r.url()).pathname);
    });
    p.setDefaultTimeout(12000);
    const go = url => p.goto(fixture.origin + url);
    // replaceState can expose the destination while the previous document
    // is still live. A lookup cannot be evidence that a sheet is ready.
    const wait = (path, {lookup=false, number}={}) => p.waitForFunction(target => {
        const body = document.querySelector(target.lookup ? '#wmsLookupBody' : '#wmsDocumentBody');
        return location.pathname === target.path && body?.inert === false &&
            (!target.number || document.querySelector('#wmsDocumentPage')?.dataset.number === target.number);
    }, {path,lookup,number});
    const turn = async (direction,path) => {
        await p.locator('[data-turn=' + direction + ']').click();
        await wait(path);
    };

    await verifyReportSelection(p, fixture.origin);
    await delayedPolicyChange(p,fixture);
    await require('./workspace_script_policy.cjs')(p,fixture.origin);
    await go('/in_order?type=product&embedded=1');
    assert.match(await p.title(), /产品入库明细表/);
    assert.deepEqual(await p.locator('#inOrderTable tbody .check-item').evaluateAll(rows =>
        rows.map(row=>row.value).sort()), ['1','2']);
    await p.locator('a.btn-primary[href="/in_order/add?type=product"]').first().click();
    await wait('/in_order/add');
    assert.equal(await p.locator('[name=business_type]').first().inputValue(),'产品入库');

    await go('/in_order/add?type=product_in&embedded=1');
    assert.equal(await p.evaluate(()=>window.WmsWorkspace.source()),undefined);
    await turn('prev','/in_order/2');
    await p.waitForFunction(()=>document.getElementById('wmsTurnPosition')?.textContent.includes('第'));
    assert.equal(await p.evaluate(()=>window.WmsWorkspace.blankOrigin()?.path), '/in_order/add');
    assert.equal(await p.locator('[data-turn=next]').isEnabled(), true);
    assert.equal(await p.evaluate(()=>history.state?.wmsSheets?.browse), undefined);
    const copied = p.url();
    await turn('prev','/in_order/1');
    await turn('next','/in_order/2');
    await turn('next','/in_order/add');
    assert.equal(await p.locator('[name=business_type]').first().inputValue(),'产品入库');
    await p.goto(copied);
    await p.waitForFunction(()=>document.getElementById('wmsTurnPosition')?.textContent.includes('第'));
    assert.equal(await p.locator('[data-turn=next]').isDisabled(),true);
    assert.equal(await p.evaluate(()=>window.WmsWorkspace.blankOrigin()), null);

    await go('/in_order/2?embedded=1');
    await p.locator('[data-doc-create]').click();
    await wait('/in_order/add');
    await p.waitForFunction(()=>history.state?.wmsSheets?.points?.length === 1);
    await p.reload();
    await p.locator('a[data-wms-back]:visible').first().click();
    await wait('/in_order/2');
    await p.locator('[data-turn=search]').click();
    await p.locator('.modal.show .modal-dialog').waitFor();
    await p.waitForFunction(()=>!document.querySelector('.modal.show')?.getAnimations({subtree:true})
        .some(a=>a.playState==='running' && a.effect.getTiming().iterations !== Infinity));
    assert.equal(await p.getByText('展开查找与批量操作',{exact:true}).count(),0);
    assert.equal(await p.locator('.cb-doc-search-row').count(),0);
    await p.locator('#cbDocumentSearchInput').fill('BROWSER-IN-2');
    await p.locator('.cb-doc-search-row').filter({hasText:'BROWSER-IN-2'}).first().waitFor();
    await p.locator('#cbDocumentSearchInput').clear();
    assert.equal(await p.locator('.cb-doc-search-row').count(),0);
    await p.locator('#cbDocumentSearchModal .btn-close').click();
    await p.locator('#cbDocumentSearchModal').waitFor({state:'hidden'});
    await p.locator('[data-doc-more] summary').click();
    await p.getByText('批量操作',{exact:true}).click();
    await p.locator('#inOrderTable').waitFor();
    assert.equal(new URL(p.url()).searchParams.get('type'),'product_in');

    // Start with the original inline script in global scope, then load a different controller.
    await go('/in_order/2?embedded=1');
    await p.evaluate(()=>window.WmsWorkspace.open('/out_order/2'));
    await wait('/out_order/2');
    assert.equal(await p.locator('#wmsDocumentPage').getAttribute('data-kind'),'其他出库');

    await p.setViewportSize({width:390,height:880});
    await go('/in_order?type=product_in&mobile=1');
    const request = p.waitForRequest(r=>new URL(r.url()).pathname==='/in_order/2');
    await p.locator('a[href^="/in_order/2"]:visible').filter({hasText:'BROWSER-IN-2'}).first().click();
    assert.equal(new URL((await request).url()).searchParams.get('mobile'),'1');
    await wait('/in_order/2', {number:'BROWSER-IN-2'});
    for (const reload of [false,true]) {
        if (reload) await p.reload();
        assert.equal(new URL(p.url()).searchParams.get('mobile'),'1');
        assert.equal(await p.locator('body.mobile-app-page header:visible').count(),1);
        const header = p.locator('.h5-app-page-title:visible');
        assert.equal((await header.innerText()).trim(), (await p.title()).replace(/^WMS · /, '').trim());
        assert.match(await header.innerText(), /BROWSER-IN-2/);
    }
    await p.locator('a[data-wms-back]:visible').first().click();
    await wait('/in_order', {lookup:true});
    assert.equal(new URL(p.url()).searchParams.get('type'),'product_in');
    assert.equal(new URL(p.url()).searchParams.get('mobile'),'1');
    assert.equal(context.pages().length,1);
    assert.deepEqual(errors,[]);
    assert.deepEqual(writes,[]);
}

(async()=>{
    const browser = await chromium.launch({executablePath:'/usr/bin/chromium',headless:true});
    let fixture;
    try {
        await require('./document_bulk_restore.cjs')(browser, repo, server, login);
        fixture = await server(repo,'workspace');
        await require('./menu_reentry.cjs')(browser,fixture,login);
        await verify(browser,fixture);
        await require('./mobile_scan_continuity.cjs')(browser, repo, server, login);
        await require('./other_receipt_clipboard.cjs')(browser, repo, server, login);
        console.log('Single workspace browser checks passed');
    } finally {
        if (fixture) await fixture.close();
        await browser.close();
    }
})().catch(error=>{console.error(error);process.exitCode=1});
