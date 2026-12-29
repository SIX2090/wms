'use strict';
// Loaded by document_workspace_browser.cjs, after the Linux isolation preflight.
// Independent route pairs from the sidebar and the corresponding document forms.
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
            // The two explicit subcontract forms prefetch candidates through a read-only POST.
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
            // Let the real delayed tab restore finish before dispatching an explicit target.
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
        // The shell can have unrelated requests in progress. Observe the
        // active controller and its live body after ready() checks the route.
        const settled = () => page.waitForFunction(()=>{
            const win = WmsTabs.getActiveFrame()?.contentWindow;
            return win?.document.readyState==='complete' &&
                win.document.querySelector('#wmsDocumentBody')?.inert===false &&
                win.WmsDocumentBrowse?.isBusy()===false;
        });
        const open = url=>page.evaluate(path=>WmsTabs.open(path,'原单'),url);
        // Retain the actual frame and document: replacing either with a fresh
        // copy of the same URL would still lose the operator's input.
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
        async function repeat(name, href, {otherTab=false,alias=false,focus=false,supplierResponse,sheets=1}={}) {
            if (supplierResponse) {
                // The initial supplier request and the actual choices must both
                // be ready. Other shell traffic does not indicate dropdown state.
                assert.equal(await supplierResponse.finished(), null);
                const choices = frame.locator('#supplierDropdown [data-id]:visible');
                await choices.filter({hasText:'合成供应商甲'}).waitFor();
                await choices.filter({hasText:'合成供应商乙'}).waitFor();
            }
            await settled();
            const previous = await page.evaluate(()=>{
                const win=WmsTabs.getActiveFrame().contentWindow, doc=win.document;
                const readNodes=()=>[doc,...doc.querySelectorAll('#wmsDocumentPage,#wmsDocumentBody,.opening-doc,#openingGrid,'+
                    '#wmsDocumentBody form,#wmsDocumentBody [data-sheet-lines],#openingGridBody tr:first-child')];
                const refs=readNodes();
                const grid=doc.querySelector('#detailView');
                const state=()=>[win.location.href,win.WmsWorkspace.source(),doc.title,
                    doc.querySelector('#wmsDocumentMode')?.textContent,doc.querySelector('#headerDocNo')?.textContent,
                    doc.querySelector('#headerWarehouse')?.value,
                    ...Array.from(doc.querySelectorAll('#openingGridBody tr:first-child input'),input=>input.value),
                    ...Array.from(doc.querySelectorAll('#openingGrid .doc-grid-cell-selected'),cell=>[cell.parentNode.rowIndex,cell.cellIndex]),
                    win.scrollY,grid?.scrollTop,grid?.scrollLeft];
                const field=doc.activeElement;
                window.checkLiveSheet=()=>({same:WmsTabs.getActiveFrame().contentDocument===doc &&
                    refs.every((node,index)=>node.isConnected && node===readNodes()[index]), focus:field===doc.activeElement && doc.hasFocus(),state:state()});
                return state();
            });
            const tabsBefore=await page.locator('#tabFrameWrap iframe').count();
            if (otherTab) {
                await page.locator('#tabBar .tab-title').filter({hasText:'首页'}).first().click();
                await page.waitForFunction(()=>{
                    const doc = WmsTabs.getActiveFrame().contentDocument;
                    return doc.location.pathname==='/' && doc.readyState==='complete';
                });
            }
            const offset=requests.length;
            if (alias) await page.evaluate(path=>WmsTabs.open(path,'期初库存','menu'),href);
            else await menu(page,href);
            // Include the 200 ms material autocomplete debounce in the no-request assertion.
            await page.waitForTimeout(name==='material'?550:220);
            const now=await page.evaluate(()=>window.checkLiveSheet());
            const delta=requests.slice(offset);
            const tabs=await page.locator('#tabFrameWrap iframe').count();
            report(name,{path:new URL(previous[0]).pathname,same:now.same,focus:now.focus,requests:delta,tabs});
            if (['blank','sales','edit','typed','finance'].includes(name)) await shot(name+'-end');
            assert.deepEqual(delta,[],name);
            assert.equal(now.same,true,name);
            assert.deepEqual(now.state,previous,name);
            if (focus) assert.equal(now.focus,true,name+' input focus');
            assert.equal(context.pages().length,1);
            assert.equal(tabs,tabsBefore);
            assert.equal(await page.evaluate(()=>[...document.querySelectorAll('#tabFrameWrap iframe')]
                .filter(f=>f.contentDocument.querySelector('#wmsDocumentPage,#wmsLookupPage')).length),sheets);
            assert.equal(await frame.locator('dialog[open],.modal.show').count(),0);
        }

        if (role==='admin') {
            await run('blank',async()=>{
                await start();
                await menu(page,opening);
                await ready('/opening_stock/add');
                await frame.locator('#openingGrid').waitFor();
                await shot('blank-start');
                await repeat('blank',opening);
                await repeat('legacy',opening+'/list',{alias:true});
                await repeat('again',opening);
            });
            // Return through the real creation link after switching away. A
            // locator action after returning would hide a lost keyboard focus.
            await run('return-remark',async()=>{
                await start();
                await menu(page,opening);
                await ready('/opening_stock/add');
                const remark=frame.locator('#headerRemark');
                await remark.fill('AB');
                await page.keyboard.press('End');
                await repeat('return-remark',opening,{otherTab:true,focus:true});
                await page.keyboard.type('C');
                assert.equal(await remark.inputValue(),'ABC');
                report('continued-remark','ABC');
            });
            await run('typed',async()=>{
                await start();
                await open('/opening_stock/add');
                await ready('/opening_stock/add');
                await page.setViewportSize({width:1250,height:800});
                await frame.locator('#headerWarehouse').selectOption('2');
                await frame.locator('[onclick="addRow()"]:visible').click();
                await frame.locator('[data-field=material_code]').first().fill('SYN-M');
                await frame.locator('.material-menu-item:visible').filter({hasText:'SYN-M'}).first().click();
                const qty=frame.locator('#openingGridBody [data-field=quantity]').first();
                await qty.click();
                await qty.fill('13');
                await qty.focus();
                await frame.locator('#detailView').evaluate(g=>{g.scrollLeft=60});
                assert.ok(await frame.locator('#detailView').evaluate(g=>g.scrollLeft>0));
                assert.ok(await qty.evaluate(input=>input===document.activeElement));
                assert.ok(await qty.evaluate(input=>input.closest('td').classList.contains('doc-grid-cell-selected')));
                await shot('typed-start');
                await repeat('typed',opening,{focus:true});
                // Keyboard events go to the browser's current focus. A locator action would refocus it.
                await page.keyboard.press('End');
                await page.keyboard.type('7');
                assert.equal(await qty.inputValue(),'137');
                await page.keyboard.press('Backspace');
                await repeat('tab',opening,{otherTab:true,focus:true});
                assert.equal(await frame.locator('#headerWarehouse').inputValue(),'2');
                assert.equal(Number(await qty.inputValue()),13);
                const draft=await remember();
                await menu(page,'/transfer');
                await ready('/transfer/add');
                await retained(draft,false);
                assert.equal(await frame.locator('#wmsLookupPage').count(),0);
                await repeat('transfer-new','/transfer',{sheets:2});
                const transfer=await remember();
                await menu(page,opening);
                await ready('/opening_stock/add');
                await retained(draft,true);
                await retained(transfer,false);
                assert.equal(await frame.locator('#headerWarehouse').inputValue(),'2');
                assert.equal(Number(await qty.inputValue()),13);
                // Switching tabs does not discard changes. Closing one still requires confirmation.
                const close=page.locator('#tabBar .tab-item.active .tab-close');
                await close.click();
                await page.locator('#cbConfirmCancel').filter({hasText:'继续编辑'}).click();
                await retained(draft,true);
                assert.equal(Number(await qty.inputValue()),13);
                await close.click();
                await page.locator('#cbConfirmOk').filter({hasText:'放弃修改'}).click();
                await ready('/transfer/add');
                await retained(transfer,true);
                assert.equal(await draft.evaluate(({frame})=>frame.isConnected),false);
                report('leave',['preserved',13,'stay',13,'discard','/transfer/add']);
            });
            await page.setViewportSize({width:1540,height:880});
            await run('material',async()=>{
                await start();
                await open('/opening_stock/add');
                await ready('/opening_stock/add');
                await frame.locator('[onclick="addRow()"]:visible').click();
                const code=frame.locator('#openingGridBody [data-field=material_code]').first();
                await code.fill('SYN-M');
                const match=frame.locator('.material-menu-item:visible').filter({hasText:'SYN-M'}).first();
                await match.waitFor();
                await repeat('material',opening,{focus:true});
                await match.click();
                assert.equal(await code.inputValue(),'SYN-M');
            });
            await run('sales',async()=>{
                await start();
                await menu(page,sales);
                await ready('/out_order/add?type=sale');
                assert.equal(await frame.locator('[name=business_type]').first().inputValue(),'销售出库');
                await shot('sales-start');
                await repeat('sales',sales);
                await frame.locator('[data-wms-select-order]:visible').first().click();
                await frame.locator('#manualSalesOutboundLink').waitFor();
                await frame.locator('#manualSalesOutboundLink').click();
                await ready('/out_order/add?type=sale');
                report('selection','explicit');
            });
            for (const phase of ['pending','mounting']) await run(phase,async()=>{
                await start();
                const path = url=>url.pathname==='/opening_stock/add';
                let resume;
                const wait=new Promise(resolve=>resume=resolve);
                await page.route(path,async route=>{
                    if (phase==='pending') { await wait; await route.continue(); }
                    else await route.continue({headers:{...route.request().headers(),'X-Lab-Pause':fixture.instance}});
                },{times:1});
                try {
                    assert.equal(await page.locator('#tabFrameWrap iframe').count(),1);
                    await Promise.all([page.waitForRequest(r=>path(new URL(r.url()))),open('/opening_stock/add')]);
                    if (phase==='mounting') {
                        await page.waitForFunction(()=>!!WmsTabs.getActiveFrame().contentWindow.WmsWorkspace);
                        assert.ok(await page.evaluate(()=>!WmsTabs.getActiveFrame().contentWindow.WmsDocumentBrowse));
                    }
                    const offset=requests.length;
                    await menu(page,opening);
                    resume();
                    if (phase==='mounting') {
                        const response=await page.request.get(fixture.origin+'/__lab/resume-sheet',
                            {headers:{'X-Lab-Instance':fixture.instance}});
                        assert.equal(response.status(),204);
                    }
                    await page.waitForFunction(()=>WmsTabs.getActiveFrame().contentDocument.readyState==='complete' &&
                        WmsTabs.getActiveFrame().contentWindow.location.pathname.startsWith('/opening_stock'));
                    await ready('/opening_stock/add');
                    await settled();
                    const lookups=requests.slice(offset).filter(s=>/^GET \/opening_stock(?:\?|$)/.test(s));
                    report(phase,lookups);
                    assert.deepEqual(lookups,[]);
                    await ready('/opening_stock/add');
                } finally { resume(); await page.unroute(path); }
            });
        }
        await run(role+'-view',async()=>{
            await start();
            await open('/opening_stock/1');
            await ready('/opening_stock/1');
            const mode = frame.locator('#wmsDocumentMode');
            assert.equal(await mode.textContent(),'查看');
            assert.match(await frame.locator('.opening-doc').innerText(),/BROWSER-OPEN|SYN-M/);
            await repeat(role==='finance'?'finance':'view',opening);
            if (role==='finance') {
                assert.equal(await frame.locator('[data-doc-edit]:visible,[data-doc-create]:visible,[onclick="saveDocument()"]').count(),0);
                assert.equal(await frame.locator('#headerWarehouse').isDisabled(),true);
            } else {
                const view=await page.evaluate(()=>WmsTabs.getActiveFrame().id);
                await frame.locator('[data-doc-edit]').click();
                await frame.locator('#wmsDocumentMode').filter({hasText:'编辑'}).waitFor();
                assert.equal(await page.evaluate(()=>WmsTabs.getActiveFrame().id),view);
                await frame.locator('#headerRemark').fill('编辑保留');
                await repeat('edit',opening,{focus:true});
                assert.equal(await frame.locator('#headerRemark').inputValue(),'编辑保留');
            }
        });
        if (role==='admin') {
            for (const [name,path,href,field] of [
                ['supplier-order','/purchase_order/add','/purchase_order/add','#supplierName'],
                ['supplier-receipt','/in_order/add','/in_order/add','#supplierSearch']
            ]) await run(name,async()=>{
                await start();
                await open(path);
                await ready(path);
                // Initial dropdown lookup must finish before the repeat-click request counter starts.
                const [supplierResponse] = await Promise.all([
                    page.waitForResponse(r=>new URL(r.url()).pathname==='/api/suppliers' && r.ok()),
                    frame.locator(field).click()]);
                await repeat(name,href,{supplierResponse});
            });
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
                await frame.locator('[data-doc-create]:visible').first().click();
                await ready('/opening_stock/add');
                await retained(blank,true);
                await retained(detail,false);
                await frame.locator('#headerRemark').fill('返回前录入');
                await repeat('nested',opening,{focus:true,sheets:3});
                const back=frame.locator('a[data-wms-back]:visible').first();
                await back.click();
                await frame.locator('.wms-turn-dialog [value=discard]').click();
                await ready('/opening_stock/1');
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
                    assert.equal(await tabs.count(),2+docs.size); // home, list and distinct documents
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
            // The home tab occupies one slot. At the limit, reject a new
            // document without replacing even a clean tab, then start fresh.
            const sheetLimit=15-1;
            for (const [index,[href,path=href]] of entries.entries()) await run(path,async()=>{
                const sheets=index%sheetLimit+1;
                if (sheets===1) await start();
                await open(path);
                await ready(path);
                await repeat(path,href,{sheets});
                if (sheets===sheetLimit) {
                    const before=await page.evaluateHandle(()=>[...document.querySelectorAll('#tabFrameWrap iframe')]);
                    const current=await remember();
                    await open('/opening_stock/1');
                    await page.locator('.cb-toast-body').filter({hasText:/15.*关闭/}).first().waitFor();
                    await retained(current,true);
                    assert.equal(await page.locator('#tabFrameWrap iframe').count(),15);
                    assert.equal(await before.evaluate(frames=>frames.length===15 && frames.every(f=>f.isConnected)),true);
                }
            });
            for (const [href] of entries.filter(([url])=>/^\/(?:other_)?(?:in|out)_order\/add|^\/after_sale_out\/add/.test(url))) {
                await run('quantity '+href,async()=>{
                    await start();
                    await menu(page,href);
                    await ready(href);
                    assert.equal(await frame.locator('#wmsLookupPage').count(),0);
                    if (href==='/in_order/add' || href==='/out_order/add') {
                        assert.equal(await frame.locator('[name=business_type]').first().inputValue(),
                            href==='/in_order/add'?'采购入库':'领料单');
                    }
                    const qty=frame.locator('#materialTableBody .material-qty:visible').first();
                    await qty.click();
                    await qty.fill('12');
                    await repeat('quantity '+href,href,{focus:true});
                    const offset=requests.length;
                    await page.keyboard.type('3');
                    assert.equal(await qty.inputValue(),'123');
                    assert.deepEqual(requests.slice(offset),[]);
                    report('continued',href);
                });
            }
            // BUG-2026-12-27-018. The sidebar must not blur an editor or
            // normalize a partial value before the click reaches keepsMenu.
            for (const [href, selector, selection, path=href+'/add'] of [
                ['/adjustment', '.adjust-qty', false],
                ['/transfer', 'textarea[name=remark]', true],
                ['/requisition', '[name=production_order]', false],
                ['/adjustment', '.material-code', false],
                ['/sales/add', '[name=project_no]', false, '/sales/add'],
                ['/sales/returns/new', '[name=search]', false, '/sales/returns/new']
            ]) await run('editor '+selector,async()=>{
                await start();
                await open(path);
                await ready(path);
                const field=frame.locator('#wmsDocumentBody '+selector+':visible').first();
                await field.click();
                await field.fill(selection ? '124' : '12');
                if (selection) await field.evaluate(el=>el.setSelectionRange(2,3));
                // Allow the initial material suggestion lookup to finish.
                if (selector==='.material-code') await page.waitForTimeout(550);
                await repeat('editor '+selector,href,{focus:true});
                if (selection) assert.deepEqual(await field.evaluate(el=>[el.selectionStart, el.selectionEnd]),[2,3]);
                await page.keyboard.type('3');
                assert.equal(await field.inputValue(),'123',selector);
            });
            await run('visible receipt date', async()=>{
                await start();
                await menu(page,'/in_order/add');
                await ready('/in_order/add');
                const field = frame.locator('#wmsDocumentBody input[name=date] + input:visible').first();
                await field.click();
                const date = await field.inputValue();
                assert.ok(date);
                await repeat('receipt date','/in_order/add',{focus:true});
                assert.equal(await field.inputValue(),date);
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
                    report(op,[requests.slice(-6),await frame.locator('body').evaluate(()=>[location.pathname,
                        document.querySelector('dialog[open],.toast.show')?.textContent?.trim().slice(0,140)])]);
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
    // A narrow home page must let the operator read a server denial before entering H5.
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
