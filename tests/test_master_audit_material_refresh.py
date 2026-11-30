from pathlib import Path
import subprocess


def test_material_lookup_uses_latest_server_data_and_ignores_slow_replies():
    asset = Path(__file__).resolve().parents[1] / 'app/static/js/material-cache.js'
    script = r"""
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const assert = require('node:assert/strict');
const pending = [];
const callbacks = [];
const input = {value: 'old', isConnected: true};
const warehouse = {value: '7', selectedOptions: [{textContent: '合成仓'}]};
const window = {
    setTimeout: callback => callback(),
    WMS: {api: {getRaw(url) {
        return new Promise(resolve => pending.push({url, resolve}));
    }}},
};
runInNewContext(readFileSync(process.argv[1], 'utf8'), {
    window, document: {activeElement: input, querySelector: () => warehouse},
});
const cache = window.WMS.materialCache;
const materials = [{id: 12, code: 'M-1', name: '现有物料', unit: '旧单位'}];
const render = rows => callbacks.push(rows);
const old = cache.search(materials, input, render);
async function exercise() {
    await Promise.resolve();
    input.value = 'new';
    const newer = cache.search(materials, input, render);
    await Promise.resolve();
    assert.match(pending[1].url, /kw=new.*warehouse=/);
    const latest = {id: 12, code: 'M-1', name: '现有物料', unit: '新单位'};
    const added = {id: 13, code: 'M-2', name: '新建物料', unit: '件'};
    pending[1].resolve({status: 'success', data: [latest, added]});
    await newer;
    pending[0].resolve({status: 'success', data: [{...latest, unit: '旧单位'}]});
    await old;
    assert.equal(callbacks.length, 1);
    assert.deepEqual(materials, [latest, added]);
}
exercise().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(['node', '-e', script, str(asset)], capture_output=True,
                            encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
