"""BUG-2026-12-27-024. Execute the lookup path at measured H5 viewport boundaries."""
import json
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize('mode,bottom', [('in', 756), ('out', 844), ('query', 844), ('check', 844)])
def test_scan_actions_clear_bottom_navigation(mode, bottom):
    html = (Path(__file__).resolve().parents[1] / 'app/templates/mobile_scan.html').read_text('utf8')
    code = html[html.index('    function lookupMaterial()'):html.index('    function stopBarcodeScanner()')]
    script = r"""
const assert = require('node:assert/strict');
const {mode,bottom,code} = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
let scroll=0,lookupVersion=0,selectedMaterial=null,focused=false,resize;
const window={innerHeight:740,visualViewport:{offsetTop:0,height:740,
 addEventListener(event,fn){if(event==='resize')resize=fn;}},
 scrollBy:({top})=>{scroll+=top;}};
const nav={getBoundingClientRect:()=>({top:674})};
const document={querySelector:q=>q==='.h5-app-nav'?nav:null};
const scanCode={value:'AUTO_MAT'},warehouseInput={value:'A'},matchList={},materialCard={};
const submitBtn={getBoundingClientRect:()=>({bottom:bottom-scroll})};
const quantityInput={focus(){focused=true;document.activeElement=this;},select(){},
 getBoundingClientRect:()=>({top:bottom-245-scroll})};
const batchMode=mode==='in'||mode==='out'?{}:null;
const setStatus=()=>{},renderMaterial=data=>{selectedMaterial=data};
const WMS={api:{getRaw:async()=>({status:'success',data:{code:scanCode.value}})}};
eval(code);
(async()=>{
  assert.equal((await lookupMaterial()).code,scanCode.value);
  assert.equal(focused,mode!=='query');
  if (!batchMode) return assert.equal(scroll,0);
  assert.ok(submitBtn.getBoundingClientRect().bottom<=674,'submit hidden by nav');
  assert.ok(quantityInput.getBoundingClientRect().top>=0);
  const previous=scroll;
  await lookupMaterial();
  assert.equal(scroll,previous,'visible actions must not move again');
  window.visualViewport.height=480;
  resize();
  assert.ok(submitBtn.getBoundingClientRect().bottom<=480,'keyboard occludes actions');
  assert.ok(quantityInput.getBoundingClientRect().top>=0);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(['node', '-e', script], input=json.dumps(dict(code=code, mode=mode, bottom=bottom)),
                            capture_output=True, text=True, encoding='utf8', timeout=20)
    assert result.returncode == 0, result.stderr
