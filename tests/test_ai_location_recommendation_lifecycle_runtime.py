"""Exercise location recommendation responses in the actual page script."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));
const fields = new Map();
const requests = [];
const toasts = [];

function field(id) {
    if (!fields.has(id)) fields.set(id, {visible: false, disabled: false});
    return fields.get(id);
}

const document = {querySelector: () => ({content: 'location-qa-csrf'})};
function $(target) {
    if (target === document) return {ready(fn) { fn(); }, on() {}};
    const state = field(target);
    return {
        on() {}, removeClass() {},
        val(value) { state.value = value; },
        text(value) { state.text = value; },
        html(value) { state.html = value; },
        show() { state.visible = true; },
        hide() { state.visible = false; },
        prop(name, value) { state[name] = value; },
    };
}

const ctx = {
    document, $, FormData: class {}, showToast: (...args) => toasts.push(args),
    fetch: (url, options) => new Promise((resolve, reject) => {
        assert.equal(url, '/api/ai/recommend_location');
        assert.equal(options.method, 'POST');
        assert.equal(options.headers['X-CSRFToken'], 'location-qa-csrf');
        requests.push({body: JSON.parse(options.body), resolve, reject});
    }),
};
ctx.window = ctx;
let bypasses = 0;
ctx.csrfFetch = () => { bypasses++; return Promise.reject(new Error('legacy')); };
vm.createContext(ctx);
vm.runInContext(payload.escape + '\n' + payload.api, ctx);
const api = ctx.WMS.api;
if (payload.scenario === 'component_missing') delete ctx.WMS.api;
vm.runInContext(payload.script, ctx);

const flush = () => new Promise(resolve => setImmediate(resolve));
function respond(request, body) {
    request.resolve({ok: true, status: 200, json: async () => body});
    return flush();
}
function recommendation(code) {
    return {status: 'success', material: {code, name: code},
        turnover: {total: 1, level: '低', description: '近期无出库'}};
}
function choose(id) {
    ctx.selectMaterial(id, `M${id}`, `Material ${id}`);
}
function generate(id) {
    const before = requests.length;
    ctx.generateRecommendation();
    assert.equal(requests.length, before + 1, 'generation must issue the real request');
    const request = requests.at(-1);
    assert.deepEqual(request.body, {material_id: id});
    return request;
}
function expectResult(code) {
    assert.equal(field('#statCode').text, code);
    assert.equal(field('#resultArea').visible, true);
    assert.equal(field('#loadingArea').visible, false);
    assert.equal(field('#generateBtn').disabled, false);
}

(async () => {
    if (payload.scenario === 'component_missing') {
        await flush();
        assert.equal(requests.length, 0);
        assert.equal(bypasses, 0);
        assert.equal(toasts.length, 1);
        assert.match(toasts[0][0], /刷新/);
        choose(7);
        ctx.generateRecommendation();
        await flush();
        assert.equal(field('#loadingArea').visible, false);
        assert.equal(field('#resultArea').visible, false);
        assert.equal(toasts.length, 2);
        assert.match(toasts[1][0], /刷新/);
        assert.equal(bypasses, 0);
        assert.equal(requests.length, 0);
        ctx.WMS.api = api;
        await respond(generate(7), recommendation('M7'));
        expectResult('M7');
        return;
    }
    const initial = requests.shift();
    assert.deepEqual(initial.body, {});
    await respond(initial, {status: 'success', materials: []});
    choose(7);
    const old = generate(7);
    assert.equal(field('#loadingArea').visible, true);

    switch (payload.scenario) {
    case 'normal':
        await respond(old, recommendation('M7'));
        expectResult('M7');
        break;
    case 'same_bin_in_two_warehouses': {
        const locations = [
            {warehouse_id: 1, warehouse_name: '甲仓', location: 'A-01', quantity: 1, score: 81},
            {warehouse_id: 2, warehouse_name: '乙仓', location: 'A-01', quantity: 2, score: 68},
        ];
        await respond(old, {...recommendation('M7'), current_locations: locations, recommendations: locations});
        expectResult('M7');
        for (const section of ['#currentLocations', '#recommendationsArea']) {
            assert.match(field(section).html, /甲仓 \/ A-01/);
            assert.match(field(section).html, /乙仓 \/ A-01/);
        }
        break;
    }
    case 'switch_after_success':
        await respond(old, recommendation('M7'));
        expectResult('M7');
        choose(8);
        assert.equal(field('#resultArea').visible, false, 'changing the selected material hides older results');
        break;
    case 'switch_pending':
    case 'clear_pending':
        if (payload.scenario === 'switch_pending') choose(8);
        else ctx.clearSelection();
        const loadingAfterSelection = field('#loadingArea').visible;
        await respond(old, recommendation('M7'));
        assert.equal(field('#resultArea').visible, false, 'obsolete recommendation must remain hidden');
        assert.equal(loadingAfterSelection, false, 'changing the selection clears the prior spinner');
        assert.equal(field('#loadingArea').visible, false);
        assert.equal(field('#generateBtn').disabled, payload.scenario === 'clear_pending');
        break;
    case 'late_success':
    case 'late_business_error':
    case 'late_network_error': {
        choose(8);
        const current = generate(8);
        if (payload.scenario === 'late_success') await respond(old, recommendation('M7'));
        if (payload.scenario === 'late_business_error') await respond(old, {status: 'error', msg: 'obsolete'});
        if (payload.scenario === 'late_network_error') { old.reject(new Error('obsolete')); await flush(); }
        assert.equal(field('#loadingArea').visible, true, 'obsolete response must not hide the active spinner');
        assert.equal(field('#resultArea').visible, false, 'obsolete response must not show results');
        assert.deepEqual(toasts, [], 'obsolete response must not show an error');
        await respond(current, recommendation('M8'));
        expectResult('M8');
        break;
    }
    case 'same_material_reselected':
    case 'same_material_requested_again': {
        if (payload.scenario === 'same_material_reselected') choose(7);
        const current = generate(7);
        await respond(current, recommendation('M7-CURRENT'));
        await respond(old, recommendation('M7-OLD'));
        expectResult('M7-CURRENT');
        break;
    }
    case 'failure_then_retry':
        old.reject(new Error('offline'));
        await flush();
        assert.equal(field('#loadingArea').visible, false);
        assert.equal(field('#resultArea').visible, false);
        assert.deepEqual(toasts, [['请求失败：offline', 'danger']]);
        toasts.length = 0;
        await respond(generate(7), recommendation('M7'));
        expectResult('M7');
        break;
    default:
        assert.fail(`Unexpected test case ${payload.scenario}`);
    }
    assert.deepEqual(toasts, []);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''


@pytest.mark.parametrize('scenario', [
    'normal', 'same_bin_in_two_warehouses', 'switch_after_success', 'switch_pending', 'clear_pending',
    'late_success', 'late_business_error', 'late_network_error',
    'same_material_reselected', 'same_material_requested_again', 'failure_then_retry', 'component_missing',
])
def test_location_recommendation_request_lifecycle(scenario):
    node = shutil.which('node')
    assert node, 'Node.js required for actual page runtime'
    template = (ROOT / 'app/templates/ai_location_recommendation.html').read_text(encoding='utf-8')
    script = template.split('<script>', 1)[1].split('</script>', 1)[0]
    shared = (ROOT / 'app/static/js/app.js').read_text(encoding='utf-8')
    start = shared.index('function escapeHtml(')
    escape = shared[start:shared.index('\n}', start) + 2]
    payload = dict(script=script, api=(ROOT / 'app/static/js/api.js').read_text(encoding='utf-8'),
                   escape=escape, scenario=scenario)
    proc = subprocess.run([node, '--max-old-space-size=64', '-e', PROGRAM], input=json.dumps(payload),
                          text=True, capture_output=True, encoding='utf-8', timeout=20)
    assert proc.returncode == 0, proc.stdout + proc.stderr
