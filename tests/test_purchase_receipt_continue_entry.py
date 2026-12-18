"""Execute the completion callbacks: only explicit continuous entry opens a fresh form."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from jinja2 import Template
from tests.frontend_page_source import page_source


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('page', ['add', 'detail'])
@pytest.mark.parametrize('kind', ['采购入库', '产品入库', '其他入库'])
@pytest.mark.parametrize('status', ['success', 'error', 'warning'])
@pytest.mark.parametrize('continuous', [True, False])
def test_completion_navigation(page, kind, status, continuous):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required to execute browser completion callbacks')
    source = page_source(ROOT / f'app/templates/in_order_{page}.html')
    if page == 'add':
        callback = source.split('.then(completeRes => {', 1)[1].split('\n            });', 1)[0]
        action = f'clearDraft(); const completeRes = response; (() => {{{callback}}})();'
    else:
        function = source.split('function completeOrder(id, force) {', 1)[1].split('\nfunction showAnomalyWarning', 1)[0]
        function = Template(function).render(order={'business_type': kind, 'auto_push_requisition': False})
        from tests.template_config import detail_script
        config = detail_script('in', order=dict(id=7, business_type=kind, status='pending', auto_push_requisition=False))
        action = config + 'function completeOrder(id, force) {' + function + '\ncompleteOrder(7, false);'
    helper = (ROOT / 'app/static/js/document-action.js').read_text(encoding='utf-8')
    script = '''
let cleared = 0, reloaded = 0, warned = 0, issues = [];
const window = {location: {href: 'original'}, document: {querySelectorAll() {return [];}}};
const location = {reload() {reloaded++;}};
function clearDraft() {cleared++;}
function showToast() {}
function showDocumentSavedToast(message) {showToast(message);}
function showDocumentCompletionIssue(url,result) {issues.push({url,result});}
function alert() {}
function setTimeout(fn) {fn();}
function showAnomalyWarning() {warned++;}
function showConfirm() {return Promise.resolve(true);}
function csrfFetch() {return Promise.resolve({json: () => Promise.resolve(response)});}
const data = {id: 7};
const saveAndNew = ''' + json.dumps(continuous) + ''';
const returnAddUrl = ''' + json.dumps('/in_order/add' if kind == '采购入库' else '/in_order/add?type=product') + ''';
''' + f'const businessType = {json.dumps(kind)}; const response = {json.dumps(dict(status=status, anomalies=[]))};\n' + helper + '\nconst WMS = window.WMS; WMS.api = {postRaw: () => Promise.resolve(response)};\n' + action + '''
setImmediate(() => process.stdout.write(JSON.stringify({url: window.location.href, cleared, reloaded, warned, issues})));
'''
    result = subprocess.run([node, '-e', script], text=True, encoding='utf-8', capture_output=True, check=True)
    actual = json.loads(result.stdout)
    if status == 'success' and kind == '采购入库' and page == 'add' and continuous:
        assert actual['url'] == '/in_order/add'
        assert actual['cleared'] == (1 if page == 'add' else 0)
    elif page == 'add':
        target = '/in_order/add?type=product' if continuous else '/in_order/7'
        assert actual['url'] == (target if status == 'success' else 'original')
        assert actual['cleared'] == 1
        if status != 'success':
            assert len(actual['issues']) == 1
            assert actual['issues'][0]['url'] == '/in_order/7'
            assert actual['issues'][0]['result']['status'] == status
    else:
        assert actual['url'] == 'original'
        assert actual['reloaded'] == (1 if status == 'success' else 0)
        assert actual['warned'] == (1 if status == 'warning' else 0)
