"""Exercise the actual connector in the extension's existing synthetic browser fixtures."""
import ast
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _fixture(prefix):
    tree = ast.parse(Path(__file__).with_name('test_hll_audit_fixes.py').read_text(encoding='utf8'))
    fn = next(f for f in tree.body if getattr(f, 'name', '').startswith(prefix))
    return next(ast.literal_eval(s.value) for s in fn.body
                if isinstance(s, ast.Assign) and s.targets[0].id == 'js')


@pytest.mark.parametrize('phase', ['creating', 'navigated', 'login_changed', 'login_reused'])
def test_relay_tab_ownership_during_cancel(phase):
    prefix, separator, _ = _fixture('test_hll11_').partition('for (let round')
    assert separator
    js = 'const phase = "' + phase + '";\n' + prefix + r"""
    const begin = {type:'begin', relay:true, scope:'123', start:'2026-12-14', end:'2026-12-14'};
    const wms = port('wms', 3, origin + '/sales/shipments/hll');
    await runtime.onConnect.fire(wms);
    let url = site, resume, poll, updates = [];
    ctx.setInterval = fn => { poll = fn; return 5; };
    tabs.get = async id => ({id, url});
    tabs.update = async (id, opts) => { updates.push({id, url: opts.url}); return {id}; };
    if (phase === 'creating') {
        tabs.create = () => new Promise(r => { resume = r; });
        const pending = wms.onMessage.fire(begin);
        await wms.onDisconnect.fire();
        openTabs.add(100);
        resume({id:100, url:site});
        await pending;
        await new Promise(r => setImmediate(r));
        assert.deepEqual(removed,[100], 'cancel during creation must reclaim the owned tab');
    } else {
        await wms.onMessage.fire(begin);
        if (phase.startsWith('login_')) {
            tabs.sendMessage = async () => ({login:true});
            poll();
            await new Promise(r => setImmediate(r));
            if (phase === 'login_changed') url = 'https://example.invalid/user-page';
            const next = port('wms', 3, origin + '/sales/shipments/hll');
            await runtime.onConnect.fire(next);
            await next.onMessage.fire(begin);
            await next.onDisconnect.fire();
            if (phase === 'login_reused') {
                await new Promise(r => setImmediate(r));
                assert.deepEqual(updates, [{id:101, url:undefined}], 'reuse login without reloading credentials');
                assert.deepEqual(removed,[101]);
                return;
            }
            assert.deepEqual(updates, [], 'do not overwrite a repurposed login tab');
        } else {
            url = 'https://example.invalid/user-page';
            await wms.onDisconnect.fire();
        }
        await new Promise(r => setImmediate(r));
        assert.ok(openTabs.has(101), 'do not remove a tab after it changed ownership');
    }
})().catch(e => { process.stderr.write(String(e.stack)); process.exit(1); });
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=15)


def test_relay_rejects_switched_company_on_empty_page():
    js = _fixture('test_review06_')
    assert 'false, false, true, true)' in js
    js = js.replace('false, false, true, true)', 'false, true, true, true)')
    assert 'spin = 1;' in js
    js = js.replace('spin = 1;', "spin = 1; company = '123456789';")
    js = js.replace('const start = vm.runInNewContext(code, ctx);', """
let company = '688038784';
const read = document.querySelectorAll.bind(document);
document.querySelectorAll = s => s === '[data-company-id]'
    ? [{getClientRects: () => [1], getAttribute: () => company}] : read(s);
const start = vm.runInNewContext(code, ctx);""")
    js = js.replace("task.error.includes('未核验企业身份')", "company === '123456789' && task.code === 'company_mismatch'")
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=15)
