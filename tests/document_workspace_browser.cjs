'use strict';
// python scripts/run_ci_isolated.py -- node tests/document_workspace_browser.cjs
// The shared harness checks process isolation before loading the browser driver.
const {chromium, server, login, repo} = require('./material_browser_check.cjs');
const assert = require('node:assert/strict');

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
    await p.getByText('展开查找与批量操作',{exact:true}).click();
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
        fixture = await server(repo,'workspace');
        await require('./menu_reentry.cjs')(browser,fixture,login);
        await verify(browser,fixture);
        console.log('Single workspace browser checks passed');
    } finally {
        if (fixture) await fixture.close();
        await browser.close();
    }
})().catch(error=>{console.error(error);process.exitCode=1});
