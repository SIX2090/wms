"""Regression checks for visible actions and real document picker events."""
from pathlib import Path
import subprocess

import pytest
import app as w
from tests.test_menu_document_regressions import menu_documents, soup


@pytest.mark.parametrize('role,visible', [('production', False), ('admin', True), ('purchase', True)])
def test_can_print_document(menu_documents, role, visible):
    clients, _ = menu_documents
    with w.app.app_context():
        pr = w.PurchaseRequest(request_no='PR-PERM', status='pending')
        w.db.session.add(pr)
        w.db.session.commit()
        url = f'/purchase_request/{pr.id}'
    client = clients(role)
    response = client.get(url)
    assert response.status_code == 200
    action = soup(response).select_one('[data-wms-document-print][data-document-code="purchase_request"]')
    assert bool(action) == visible
    options = client.get(url + '/print_options', headers={'X-Requested-With':'XMLHttpRequest'})
    assert options.status_code == (200 if visible else 403)
    if not visible:
        assert '没有权限' in options.json['msg']
        assert client.get(url + '/print_options').status_code == 302


def test_sales_detail_controls(menu_documents):
    clients, ids = menu_documents
    page = soup(clients('admin').get('/sales/' + str(ids['sales'])))
    assert page.select_one('script[src*="sales-order-shared.js"]')
    assert any('attachColumnControls(' in script.get_text() for script in page.select('script'))


@pytest.mark.parametrize('status', [0, 403, 503])
def test_picker_failure_and_retry(status):
    source = (Path(__file__).resolve().parents[1] / 'app/static/js/document-material-picker.js').read_text(encoding='utf8')
    program = r"""
const assert = require('node:assert/strict'), vm=require('node:vm');
const events={}, input={value:'AB',addEventListener:(k,f)=>events[k]=f};
const dropdown={style:{},classList:{add(){},remove(){}},addEventListener(){},querySelectorAll(){return []}};
const ctx={setTimeout,clearTimeout,URLSearchParams};vm.createContext(ctx);
vm.runInContext(require('fs').readFileSync(0,'utf8'),ctx);
let retry=false;
ctx.WMS.MaterialPicker.create({input,dropdown,debounceMs:0,fetchMaterials:()=>retry?[]:Promise.reject({status:Number(process.argv[1])})});
events.input();
setTimeout(()=>{
 assert.equal(input.value,'AB');assert.equal(dropdown.style.display,'block');
 assert.match(dropdown.innerHTML,Number(process.argv[1])===403?/权限/:Number(process.argv[1])===503?/服务/:/网络/);
 retry=true;events.input();setTimeout(()=>assert.match(dropdown.innerHTML,/未找到/),10);
},10);
"""
    subprocess.run(['node', '-e', program, str(status)], input=source, check=True, encoding='utf8', timeout=15)
