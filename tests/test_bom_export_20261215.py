"""Run the actual export dispatcher with a live edited row and an empty row."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


class BomExportTests(unittest.TestCase):
    def test_export_current_bom_uses_selected_unit_and_edited_quantity(self):
        root = Path(__file__).resolve().parents[1] / 'app/static/js'
        common = (root / 'app.js').read_text(encoding='utf-8')
        dispatch = (root / 'document-share-and-visits.js').read_text(encoding='utf-8')
        script = r"""
const vm=require('node:vm'),assert=require('node:assert/strict');
const source=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const row={querySelector(key) {
    if(key==='.unit-id') return {value:'1',selectedOptions:[{textContent:'米'}]};
    return {value:({'.material-code':'M001','.material-name':'铜线','.material-spec':'X-1',
        '.line-qty':'2.75','.line-price':'12.34','.line-amount':'33.94','.line-remark':'a,b'})[key]||''};
}};
const table={querySelectorAll:key=>key==='tr'?
    [{cells:[{innerText:'删除行'},{innerText:'个 套 米'}]}]:[row,{querySelector:()=>({value:''})}]};
const document={querySelector:key=>key.includes('#docTable')?table:{value:'B001'},
    getElementById:key=>key==='docTable'?table:null};
let result;
const ctx={document,getCurrentRecordId:()=>1,isWmsListPage:()=>false,getModuleFilename:()=> 'x.csv',
    downloadBlob:data=>{result=data;},showToast:msg=>assert.fail(msg)};
vm.runInNewContext(source,ctx,{timeout:1000});
for (const enabled of [false,true]){
    table.dataset={showPrices:enabled?'1':'0'};
    ctx.exportCurrent({key:'bom'});
    assert.match(result,/B001.*M001,铜线,X-1,米,2.75/);
    assert.ok(result.includes('"a,b"'));
    assert.equal(result.includes('12.34'),enabled);
    assert.equal(result.split('\r\n').length,2);
    assert.doesNotMatch(result,/删除行|个 套 米/);
}
"""
        script_source = (common[common.index('function csvEscape('):common.index('function download', common.index('function exportVisibleTable('))]
                         + dispatch[dispatch.index('function exportCurrent('):dispatch.index('function openTemplate(')])
        node = shutil.which('node')
        self.assertIsNotNone(node)
        result = subprocess.run([node, '-e', script], input=json.dumps(script_source),
                                capture_output=True, encoding='utf-8', timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
