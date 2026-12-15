"""Run the real submit handler with the value semantics of a hidden date input."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from jinja2 import Template


class SalesDeliveryTests(unittest.TestCase):
    def test_amend_delivery_after_picker_changes_hidden_input(self):
        source = (Path(__file__).resolve().parents[1] / 'app/templates/sales_order_amend.html').read_text(encoding='utf-8')
        field = re.search(r'<input id="amendDelivery"[^>]+>', source).group()
        handler = source.split('<script>')[-1].split('</script>')[0]
        script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
(async () => {
    for (const [current, delta] of [['2026-12-28', {delivery_date:'2026-12-28'}],
                                    ['', {delivery_date:null}], ['2026-12-21', {}]]) {
        const delivery = {value:'2026-12-21', defaultValue:'2026-12-21', dataset:{}};
        for (const [,key,val] of input.field.matchAll(/data-([a-z]+)="([^"]*)"/g)) delivery.dataset[key]=val;
        let submit, sent;
        const form = {dataset:{url:'/amend'}, addEventListener:(type, fn)=>{submit=fn;},
                      querySelector:()=>({}), querySelectorAll:()=>[]};
        const fields = {salesAmendment:form, amendDelivery:delivery, salesAmendStatus:{}, amendReason:{value:'改期'}};
        const ctx = {document:{getElementById:id=>fields[id]}, WMS:{api:{postRaw:async (url,body)=>{
            sent=body;return {status:'success',url:'/sales/2'};
        }}},window:{location:{assign(){}}}};
        vm.runInNewContext(input.handler,ctx,{timeout:1000});
        // Flatpickr switches the original to hidden. Updating value updates defaultValue too.
        delivery.value=delivery.defaultValue=current;
        await submit.call(form,{preventDefault(){}});
        assert.deepEqual(JSON.parse(JSON.stringify(sent)),{reason:'改期',items:[],...delta});
    }
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        node = shutil.which('node')
        self.assertIsNotNone(node)
        data = dict(field=Template(field).render(order={'delivery_date': '2026-12-21'}), handler=handler)
        result = subprocess.run([node, '-e', script], input=json.dumps(data), encoding='utf-8',
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
