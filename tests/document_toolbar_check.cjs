// Runs against the authenticated isolated fixture. No business commands are executed here.
async function assertDocumentToolbar(page) {
 const original = page.viewportSize();
 try {
  await page.locator('#wmsDocumentPage:not([hidden])').waitFor({timeout:5000});
  for (const width of [360,390,539,540,679,680,759,760,768,769,804,939,940,991,992,1146,1366,1560,1561,1682]) {
   await page.setViewportSize({width,height:800});
   await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))));
   const problems = await page.evaluate(() => {
    const issues = [];
    const shown = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
    const name = e => e.innerText.trim().replace(/\s+/g,'');
    const items = root => [...root.querySelectorAll('button,a.btn,summary')].filter(shown);
    const visible = () => items(document).filter(e=>!e.closest('.modal,tbody,.sidebar'));
    const header = document.querySelector('#wmsDocumentPage');
    const bar = document.querySelector('#wmsDocumentActions');
    const labels = visible().map(name);
    if (labels.filter(n=>n==='栏目设置').length!==1) issues.push('栏目设置数量');
    if (!bar || !bar.querySelector('[data-wms-sheet-field-settings]')) issues.push('第二行栏目入口');
    if (!header.querySelector('.wms-document-heading [data-wms-back]')) issues.push('返回位置');
    const hit = e => {
     const b=e.getBoundingClientRect();
     return [0.1,0.5,0.9].every(k=>e.contains(document.elementFromPoint(b.left+k*b.width,b.top+b.height/2)));
    };
    for (const row of document.querySelectorAll('#cbGlobalActionBar,#wmsDocumentActions,.wms-turn-bar,.tplus-toolbar')) {
     if (!shown(row)) continue;
     if (row.scrollWidth>row.clientWidth+1 || row.scrollHeight>row.clientHeight+1) issues.push('工具栏滚动 '+row.className);
     if (new Set(items(row).map(e=>Math.round(e.getBoundingClientRect().top/4))).size>2) issues.push('工具栏换行 '+row.className);
    }
    for (const button of items(header)) if (!button.disabled && !hit(button)) issues.push('按钮遮挡 '+name(button));
    if (matchMedia('(pointer:coarse)').matches) {
     for (const e of [...items(header), ...document.querySelectorAll('[data-doc-lines] .btn')]) {
      if (shown(e) && (e.offsetHeight<44 || e.offsetWidth<44)) issues.push('触控目标过小 '+name(e));
     }
    }
    const menu=header.querySelector('.wms-document-more');
    if (menu && shown(menu)) {
     const trigger=menu.querySelector('summary');
     trigger.click();
     const entries=items(menu).filter(e=>e!==trigger);
     if (!entries.length || entries.some(e=>!hit(e))) issues.push('菜单裁剪');
     if (visible().map(name).filter(n=>n==='栏目设置').length!==1) issues.push('菜单重复');
     if (menu.open) trigger.click();
    }
    return issues;
   });
   if(problems.length) throw Error('Toolbar '+width+'px: '+problems.join(', '));
  }
 } finally {await page.setViewportSize(original);}
}
module.exports = assertDocumentToolbar;
