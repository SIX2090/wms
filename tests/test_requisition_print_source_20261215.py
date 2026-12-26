"""Linked work order on a requisition and safe initial state during page loading."""
from pathlib import Path
from types import SimpleNamespace
import subprocess
import unittest

from jinja2 import Template
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1] / 'app'


class RequisitionPrintSource(unittest.TestCase):
    def test_display_production_order(self):
        from models.documents import ProductionRequisition
        template = (ROOT / 'templates/requisition_print.html').read_text(encoding='utf8')
        line = Template(next(s for s in template.splitlines() if '工单：</span>' in s))
        for value, source, expected in [(None, 'GD102', 'GD102'), ('原工单', 'GD102', '原工单'),
                                        ('  ', 'GD123', 'GD123'), ('手填', None, '手填'), ('', None, '-')]:
            req = SimpleNamespace(production_order=value,
                                  work_order=SimpleNamespace(work_order_no=source) if source else None)
            if hasattr(ProductionRequisition, 'display_production_order'):
                req.display_production_order = ProductionRequisition.display_production_order.fget(req)
            self.assertIn('工单：</span>' + expected + '</div>', line.render(requisition=req))

    def test_revert_button_is_unavailable_before_handler(self):
        page = (ROOT / 'templates/out_order_detail.html').read_text(encoding='utf8')
        buttons = [BeautifulSoup(line, 'html.parser').button for line in page.splitlines()
                   if '<button' in line and 'onclick="revertOrder(' in line]
        self.assertEqual(len(buttons), 2)
        for button in buttons:
            self.assertTrue(button.has_attr('disabled') and button.has_attr('data-revert-ready'))
        code = next(s for s in page.splitlines() if "querySelectorAll('[data-revert-ready]')" in s)
        self.assertGreater(page.index(code), page.index('function revertOrder('))
        subprocess.run(['node', '-e', "const b={disabled:true};const document={querySelectorAll:s=>s==='[data-revert-ready]'?[b]:[]};"
                        + code + ";require('assert').strictEqual(b.disabled,false);"], check=True, timeout=10)

    def test_readonly_requisition_displays_source_without_writing_back(self):
        form = (ROOT / 'templates/document_table_form.html').read_text(encoding='utf8')
        line = Template(next(s for s in form.splitlines() if 'name="production_order"' in s))
        for readonly, typed, expected in [(True, '', 'GD102'), (False, '', ''), (True, '原值', '原值')]:
            html = line.render(header={'production_order': typed}, readonly=readonly,
                               g={'requisition_source_number': 'GD102'})
            self.assertEqual(BeautifulSoup(html, 'html.parser').input['value'], expected)

    def test_source_picker_enter_starts_first_page_once(self):
        text = (ROOT / 'static/js/pages/after-sale-out-add.js').read_text(encoding='utf8')
        start = text.index('let sourcePickerKind')
        setup = text[start:text.index('function clearSourcePicker', start)]
        code = """
const calls=[],assert=require('node:assert/strict'),events={};
const document={getElementById:id=>id==='sourcePickerSearch'?{addEventListener:(k,v)=>events[k]=v}:null};
function loadSourcePicker(n){calls.push(n);}
""" + setup + """
let blocked=0;
for(const [key,isComposing,keyCode] of [['Enter',true,13],['a',false,65],['Enter',false,229],['Enter',false,13]]) {
    if(events.keydown) events.keydown({key,isComposing,keyCode,preventDefault(){blocked++},stopPropagation(){}});
}
assert.deepEqual(calls,[1]);assert.equal(blocked,1);
"""
        subprocess.run(['node', '-e', code], check=True, timeout=10)
