'use strict';
// Loaded by document_workspace_browser.cjs, after the Linux isolation preflight.
// 2027-01-02 专项整改：最新业务要求废止“重复点击业务菜单保留原单”旧规则，
// 改为同类型空白新单独立多开（带①②序号且内容隔离）、已完成/只读单据后再点菜单独立打开、
// 已有单据按模块+ID唯一去重、保留15标签上限与未保存关闭确认保护、保留手机端窄屏导航。
const assert = require('node:assert/strict');
const opening = '/opening_stock';
const sales = '/sales/outbound_selection';
const entries = [
    ['/adjustment', '/adjustment/add'], ['/requisition', '/requisition/add'],
    ['/bom','/bom/add'], ['/sales/quotes','/sales/quotes/new'], ['/transfer','/transfer/add'],
    ['/in_order/add'], ['/in_order/add?type=product'], ['/other_in_order/add'],
    ['/out_order/add'], ['/other_out_order/add'], ['/out_order/add?type=purchase_return'],
    ['/after_sale_out/add'], ['/purchase_request/add'], ['/purchase_order/add'],
    ['/sales/shipments','/sales/shipments/new'], ['/work_order','/work_order/add'],
    ['/subcontract','/subcontract?mode=new'], ['/check','/check/add?warehouse_id=2'],
    ['/mrp','/mrp/1']
];

async function menu(page, href) {
    const link = page.locator('.sidebar .flyout-link:is([href="' + href + '"],[data-document-list="' + href + '"])').first();
    if (!await link.isVisible()) {
        await link.locator('xpath=ancestor::li[contains(@class,"module-menu")]').locator('button.module-toggle').click();
    }
    await link.locator('.menu-link-main').click();
}

module.exports = async function checkMenus(browser, fixture, login) {
    const failures = [];
    const report = (name, value) => console.log('MENU', name, JSON.stringify(value));
    async function run(name, step) {
        try { await step(); }
        catch (error) {
            failures.push(name);
            console.log('FAIL_MENU',name,error.stack);
        }
    }
    for (const role of ['admin','finance']) {
        const context = await browser.newContext({viewport:{width:1540,height:880}});
        await context.route('**/*', r=>r.request().url().startsWith(fixture.origin+'/') ? r.continue() : r.abort());
        const page = await login(context, fixture, role==='admin'?'browser-a':'browser-finance',
            role==='admin'?'管理员':'业务账号');
        page.setDefaultTimeout(10000);
        await page.addInitScript(()=>{ if (window.top===window) localStorage.removeItem('wms_open_tabs'); });
        const requests = [], errors = [];
        let readingSubcontract = false;
        page.on('pageerror',e=>errors.push(e.message));
        page.on('request',r=>{
            const url = new URL(r.url());
            if (r.method()!=='GET') {
                if (readingSubcontract && r.method()==='POST' && url.pathname==='/api/material/all')
                    report('candidate-read',url.pathname);
                else errors.push(r.method()+' '+url.pathname);
            }
            if (['document','fetch','xhr'].includes(r.resourceType()))
                requests.push(r.method()+' '+url.pathname+url.search);
        });
        page.on('response',r=>{
            const path = new URL(r.url()).pathname;
            if (r.status()>=400) errors.push([r.status(),path]);
            if (!path.startsWith('/static/') && ['document','fetch','xhr'].includes(r.request().resourceType()) &&
                (r.headers()['x-wms-isolated-test']!==fixture.instance || r.headers()['x-lab-role']!==role))
                errors.push(['identity',path]);
        });
        async function state() {
            const r = await page.request.get(fixture.origin+'/__lab/state',
                {headers:{'X-Lab-Instance':fixture.instance},maxRedirects:0});
            assert.equal(r.headers()['x-lab-role'], role);
            return r.json();
        }
        const before = await state();
        assert.deepEqual(before.warehouses,[[1,20],[2,5]]);
        assert.deepEqual(before.ledger,[[1,1,20],[2,2,5]]);
        const frame = page.frameLocator('#tabFrameWrap iframe:visible').last();
        const shot = async name=>{
            if (process.argv.includes('--evidence'))
                console.log('PNG',name,(await page.screenshot()).toString('base64'));
        };
        async function start() {
            await page.goto(fixture.origin+'/');
            await page.waitForFunction(()=>WmsTabs.getActiveFrame()?.contentDocument?.location.pathname==='/' &&
                WmsTabs.getActiveFrame().contentDocument.readyState==='complete');
        }
        async function ready(path) {
            await page.waitForFunction(expected=>{
                const win = WmsTabs.getActiveFrame()?.contentWindow;
                const target=new URL(expected,location.origin);
                return win?.location.pathname===target.pathname && win.document.readyState==='complete' &&
                    [...target.searchParams].every(([key,value])=>new URL(win.location.href).searchParams.get(key)===value) &&
                    win.WmsDocumentBrowse && win.document.querySelector('#wmsDocumentBody')?.inert===false;
            },path);
            await frame.locator('#wmsDocumentPage:visible').waitFor();
        }
        const settled = () => page.waitForFunction(()=>{
            const win = WmsTabs.getActiveFrame()?.contentWindow;
            return win?.document.readyState==='complete' &&
                win.document.querySelector('#wmsDocumentBody')?.inert===false &&
                win.WmsDocumentBrowse?.isBusy()===false;
        });
        const open = url=>page.evaluate(path=>WmsTabs.open(path,'原单'),url);
        const remember = () => page.evaluateHandle(()=>{
            const frame=WmsTabs.getActiveFrame();
            return {frame,doc:frame.contentDocument,url:frame.contentWindow.location.href};
        });
        async function retained(tab, active) {
            assert.deepEqual(await tab.evaluate(({frame,doc,url})=>[
                frame.isConnected,frame.contentDocument===doc,frame.contentWindow?.location.href===url,
                WmsTabs.getActiveFrame()===frame
            ]),[true,true,true,active]);
        }

        if (role==='admin') {
            await run('blank-multi-open-and-isolation',async()=>{
                await start();
                await menu(page,opening);
                await ready('/opening_stock/add');
                await frame.locator('#openingGrid').waitFor();
                await frame.locator('#headerWarehouse').selectOption('2');
                await frame.locator('[onclick="addRow()"]:visible').click();
                await frame.locator('[data-field=material_code]').first().fill('SYN-M');
                await frame.locator('.material-menu-item:visible').filter({hasText:'SYN-M'}).first().click();
                const qty=frame.locator('#openingGridBody [data-field=quantity]').first();
                await qty.fill('13');
                const draftA = await remember();
                await shot('blank-start');

                // 再次点击期初库存菜单，必须独立新开第二张空白单 B，原单 A 完整保留，B 不继承 A 的内容
                await menu(page,opening);
                await ready('/opening_stock/add');
                await settled();
                const draftB = await remember();
                await retained(draftA, false);
                await retained(draftB, true);
                const titles = await page.locator('#tabBar .tab-title').allTextContents();
                assert.ok(titles.some(t=>t.includes('①')), '第一张空白单应带①标识: ' + titles.join(','));
                assert.ok(titles.some(t=>t.includes('②')), '第二张空白单应带②标识: ' + titles.join(','));
                assert.equal(await frame.locator('#headerRemark').inputValue(), '');

                // 切回 A，A 的录入内容完整保留，且关闭 A 仍触发未保存确认保护
                await page.locator('#tabBar .tab-title').filter({hasText:'①'}).first().click();
                await retained(draftA, true);
                assert.equal(await frame.locator('#headerWarehouse').inputValue(),'2');
                assert.equal(Number(await qty.inputValue()),13);
                const close=page.locator('#tabBar .tab-item.active .tab-close');
                await close.click();
                await page.locator('#cbConfirmCancel').filter({hasText:'继续编辑'}).click();
                await retained(draftA,true);
                await close.click();
                await page.locator('#cbConfirmOk').filter({hasText:'放弃修改'}).click();
                await retained(draftB,true);
                assert.equal(await draftA.evaluate(({frame})=>frame.isConnected),false);
                report('blank-multi-open', titles);
            });
            await run('sales',async()=>{
                await start();
                await menu(page,sales);
                await ready('/out_order/add?type=sale');
                assert.equal(await frame.locator('[name=business_type]').first().inputValue(),'销售出库');
                await shot('sales-start');
                await frame.locator('[data-wms-select-order]:visible').first().click();
                await frame.locator('#manualSalesOutboundLink').waitFor();
                await frame.locator('#manualSalesOutboundLink').click();
                await ready('/out_order/add?type=sale');
                report('selection','explicit');
            });
        }
        await run(role+'-view-and-menu',async()=>{
            await start();
            await open('/opening_stock/1');
            await ready('/opening_stock/1');
            const detail = await remember();
            const mode = frame.locator('#wmsDocumentMode');
            assert.equal(await mode.textContent(),'查看');
            assert.match(await frame.locator('.opening-doc').innerText(),/BROWSER-OPEN|SYN-M/);
            if (role==='finance') {
                assert.equal(await frame.locator('[data-doc-edit]:visible,[data-doc-create]:visible,[onclick="saveDocument()"]').count(),0);
                assert.equal(await frame.locator('#headerWarehouse').isDisabled(),true);
                await menu(page,opening);
                await frame.locator('#openingStockRegisterTable').waitFor();
                await retained(detail,false);
            } else {
                // 已打开历史单后再点业务菜单，应独立新开空白单，原单保留
                await menu(page,opening);
                await ready('/opening_stock/add');
                await retained(detail,false);
                assert.equal(await page.locator('#tabFrameWrap iframe').count(),3);
                // 切回原单可进入编辑并保留同一标签
                await open('/opening_stock/1');
                await retained(detail,true);
                const view=await page.evaluate(()=>WmsTabs.getActiveFrame().id);
                await frame.locator('[data-doc-edit]').click();
                await frame.locator('#wmsDocumentMode').filter({hasText:'编辑'}).waitFor();
                assert.equal(await page.evaluate(()=>WmsTabs.getActiveFrame().id),view);
            }
        });
        if (role==='admin') {
            await run('nested',async()=>{
                await start();
                await open(opening);
                await frame.locator('#openingStockRegisterTable').waitFor();
                const list=await remember();
                await frame.locator('a[href="/opening_stock/add"]:visible').first().click();
                await ready('/opening_stock/add');
                await retained(list,false);
                const blank=await remember();
                await frame.locator('a[data-wms-back]:visible').first().click();
                await frame.locator('#openingStockRegisterTable').waitFor();
                await retained(list,true);
                await frame.locator('#openingStockRegisterTable a[href="/opening_stock/1"]:visible').first().click();
                await ready('/opening_stock/1');
                await retained(list,false);
                const detail=await remember();
                // 从原单点工具栏「新增」必须独立新开一张空白单，不覆写已有 blank 也不丢原单
                await frame.locator('[data-doc-create]:visible,[data-doc-native-create]:visible').first().click();
                await ready('/opening_stock/add');
                const blank2=await remember();
                await retained(blank,false);
                await retained(detail,false);
                await retained(blank2,true);
                await frame.locator('#headerRemark').fill('返回前录入');
                const back=frame.locator('a[data-wms-back]:visible').first();
                await back.click();
                await retained(detail,true);
                await back.click();
                await frame.locator('#openingStockRegisterTable').waitFor();
                await retained(list,true);
                report('restored',['/opening_stock/1','lookup']);
            });
            await run('document-links',async()=>{
                await start();
                await open('/in_order?type=product');
                const table=frame.locator('#inOrderTable');
                await table.waitFor();
                const list=await remember();
                const tabs=page.locator('#tabFrameWrap iframe');
                const docs=new Map();
                for (const id of [1,2,1]) {
                    await table.locator('a:visible').filter({hasText:'BROWSER-IN-'+id}).first().click();
                    await ready('/in_order/'+id);
                    assert.equal(await frame.locator('#wmsDocumentPage').getAttribute('data-number'),'BROWSER-IN-'+id);
                    await retained(list,false);
                    if (!docs.has(id)) docs.set(id,await remember());
                    await retained(docs.get(id),true);
                    assert.equal(await tabs.count(),2+docs.size);
                    await frame.locator('a[data-wms-back]:visible').first().click();
                    await table.waitFor();
                    await retained(list,true);
                }
                await open('/out_order/2');
                await ready('/out_order/2');
                assert.equal(await frame.locator('#wmsDocumentPage').getAttribute('data-number'),'BROWSER-OUT-2');
                for (const doc of docs.values()) await retained(doc,false);
                assert.equal(await tabs.count(),5);
                assert.equal(context.pages().length,1);
            });
            // 15 标签上限保护：满 15 个标签时明确提示并拒绝新开，不替换已有标签
            const sheetLimit=15-1;
            for (const [index,[href,path=href]] of entries.entries()) await run(path,async()=>{
                const sheets=index%sheetLimit+1;
                if (sheets===1) await start();
                await open(path);
                await ready(path);
                if (sheets===sheetLimit) {
                    const beforeFrames=await page.evaluateHandle(()=>[...document.querySelectorAll('#tabFrameWrap iframe')]);
                    const current=await remember();
                    await open('/opening_stock/1');
                    await page.locator('.cb-toast-body').filter({hasText:/15.*关闭/}).first().waitFor();
                    await retained(current,true);
                    assert.equal(await page.locator('#tabFrameWrap iframe').count(),15);
                    assert.equal(await beforeFrames.evaluate(frames=>frames.length===15 && frames.every(f=>f.isConnected)),true);
                }
            });
            for (const op of ['issue','receive']) await run('subcontract-'+op,async()=>{
                await start();
                readingSubcontract = true;
                try {
                    await open('/subcontract_'+op+'?mode=new');
                    await ready('/subcontract_'+op+'?mode=new');
                    await settled();
                    const blank=await remember();
                    await open('/subcontract/'+op);
                    await page.waitForFunction(path=>WmsTabs.getActiveFrame().contentWindow.location.pathname===path &&
                        !!WmsTabs.getActiveFrame().contentDocument.getElementById('wmsLookupPage'),'/subcontract/'+op);
                    await page.waitForFunction(()=>WmsTabs.getActiveFrame().contentDocument
                        .querySelector('#wmsLookupBody')?.inert===false);
                    await retained(blank,false);
                    report('subcontract-'+op,'explicit list');
                } finally {
                    readingSubcontract=false;
                }
            });
            await run('explicit',async()=>{
                await start();
                await menu(page,'/sales/add');
                await ready('/sales/add');
                const order=await remember();
                await menu(page,'/sales/returns/new');
                await ready('/sales/returns/new');
                const salesReturn=await remember();
                await open('/opening_stock/list?warehouse_id=1');
                await frame.locator('#openingStockRegisterTable').waitFor();
                assert.equal(await frame.locator('body').evaluate(()=>new URLSearchParams(location.search).get('warehouse_id')),'1');
                await retained(order,false);
                await retained(salesReturn,false);
                report('explicit',['/sales/add','/sales/returns/new','/opening_stock/list?warehouse_id=1']);
            });
        }
        const after=await state();
        assert.deepEqual(after,before);
        report(role,{errors,stock:after.stock,warehouses:after.warehouses,ledger:after.ledger});
        await run(role+'-network',async()=>assert.deepEqual(errors,[]));
        await context.close();
    }
    await run('phone-denial',async()=>{
        const denied = await browser.newContext({viewport:{width:375,height:740},hasTouch:true});
        try {
            await denied.route('**/*',r=>r.request().url().startsWith(fixture.origin+'/') ? r.continue() : r.abort());
            const page = await login(denied,fixture,'browser-finance','业务账号');
            await page.waitForLoadState('networkidle');
            for (const path of ['/employee/export','/user','/ai/inventory_health']) {
                const result = await page.goto(fixture.origin+path,{waitUntil:'networkidle'});
                assert.equal(await result.headerValue('x-lab-role'),'finance');
                assert.equal(await result.headerValue('x-wms-isolated-test'),fixture.instance);
                const refusal = await result.request().redirectedFrom().response();
                assert.equal(refusal.status(),302);
                const notice = page.locator('#accessDeniedNotice');
                assert.ok(await notice.isVisible(),path);
                assert.match(await notice.innerText(),/没有权限.*管理员/);
                const direct = await page.request.get(fixture.origin+path,
                    {headers:{'X-Requested-With':'XMLHttpRequest'},maxRedirects:0});
                assert.equal(direct.status(),403);
                assert.match((await direct.json()).msg,/没有权限/);
                await notice.locator('button').tap();
                await page.waitForURL(u=>u.pathname==='/mobile');
                assert.equal(await notice.count(),0);
                report('phone-denial',path);
            }
        } finally {
            await denied.close();
        }
    });
    const touch = await browser.newContext({viewport:{width:390,height:844},hasTouch:true});
    await touch.route('**/*', r=>r.request().url().startsWith(fixture.origin+'/') ? r.continue() : r.abort());
    const signedIn = await login(touch,fixture,'browser-a');
    await signedIn.close();
    for (const href of ['/other_in_order/add','/out_order/add']) {
        await run('touch '+href,async()=>{
            const mobile=await touch.newPage();
            try {
                const errors=[], requests=[];
                mobile.on('pageerror',e=>errors.push(e.message));
                mobile.on('request',r=>{
                    if (r.method()!=='GET') errors.push(r.method()+' '+r.url());
                    if (['document','fetch','xhr'].includes(r.resourceType())) requests.push(r.url());
                });
                const response=await mobile.goto(fixture.origin+href);
                assert.equal(await response.headerValue('x-wms-isolated-test'),fixture.instance);
                assert.equal(await response.headerValue('x-lab-role'),'admin');
                const qty=mobile.locator('#materialTableBody .material-qty:visible').first();
                await qty.click();
                await qty.fill('12');
                await mobile.waitForFunction(()=>document.readyState==='complete' &&
                    document.querySelector('#wmsDocumentBody')?.inert===false &&
                    window.WmsDocumentBrowse?.isBusy()===false);
                const before=requests.length;
                await mobile.locator('#mobileMenuToggle').tap();
                const link=mobile.locator('.sidebar .flyout-link[href="'+href+'"]').first();
                if (!await link.isVisible()) {
                    await link.locator('xpath=ancestor::li[contains(@class,"module-menu")]').locator('button.module-toggle').tap();
                }
                await link.tap();
                await mobile.keyboard.type('3');
                assert.equal(await qty.inputValue(),'123');
                assert.equal(await mobile.locator('.mobile-sidebar-open,dialog[open]').count(),0);
                assert.deepEqual(requests.slice(before),[]);
                assert.deepEqual(errors,[]);
                report('touch',href);
            } finally { await mobile.close(); }
        });
    }
    await touch.close();
    assert.deepEqual(failures,[]);
};
