"""Zero risk indicators and the two template center forms."""
from pathlib import Path
import subprocess
import unittest

from bs4 import BeautifulSoup
from jinja2 import Template

ROOT = Path(__file__).resolve().parents[1] / 'app'


class TestBusinessControls(unittest.TestCase):
    def test_zero_is_neutral_without_losing_positive_alerts(self):
        text = (ROOT / 'templates/sales_exceptions.html').read_text(encoding='utf8')
        keys = ['overdue', 'shortage', 'over_shipped', 'missing_source', 'price']
        cards = Template(text[text.index('<div class="row g-3 mb-3">'):text.index('{{ total_count }}')])
        for number in (0, 3):
            for prices in (True, False):
                view = cards.render(counts=dict.fromkeys(keys, number), price_dimension_enabled=prices,
                                    kind='shortage', url_for=lambda *a, **kw: '/sales/exceptions')
                soup = BeautifulSoup(view, 'html.parser')
                fields = [x for x in soup.find_all('strong') if x.get_text().strip()]
                self.assertEqual(len(fields), 5 if prices else 4)
                for i, field in enumerate(fields):
                    tone = 'text-danger' if i < 3 else 'text-warning'
                    self.assertEqual(str(number), field.get_text())
                    self.assertIn(tone if number else 'text-muted', field['class'])
                self.assertIn('缺少销售来源', soup.get_text())

    def test_material_label_suggestion_preserves_manual_values(self):
        text = (ROOT / 'templates/print_template_center.html').read_text(encoding='utf8')
        self.assertEqual(text.count('data-code-source required'), 2)
        js = text[text.index('function refreshCodeList('):text.index('async function setDefault(')]
        code = """
const assert=require('node:assert/strict');
const CODE_OPTIONS={document:[{code:'out_order'}],label:[{code:'material_label',label:'物料标签'}]};
const fields=['', 'manual'].map(value=>({value,dataset:{},getAttribute(){return 'sample'},addEventListener(k,f){this[k]=f}}));
const selects=fields.map(x=>({value:'label',closest:()=>({querySelector:()=>x}),addEventListener(k,f){this[k]=f}}));
const document={getElementById:()=>({appendChild(){}}),createElement:()=>({}),querySelectorAll:()=>selects};
""" + js + """
assert.deepEqual(fields.map(x=>x.value),['material_label','manual']);
for(const el of selects){el.value='document';el.change();}
assert.deepEqual(fields.map(x=>x.value),['','manual']);
selects[0].value='label';selects[0].change();
assert.equal(fields[0].value,'material_label');
fields[0].value='custom';fields[0].input();
selects[0].value='document';selects[0].change();
assert.equal(fields[0].value,'custom');
"""
        subprocess.run(['node', '-e', code], check=True, timeout=10)
