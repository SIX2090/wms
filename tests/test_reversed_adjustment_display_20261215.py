"""Reversed drafts remain protected, and modal errors do not inherit old selection hints."""
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest

from jinja2 import Template

ROOT = Path(__file__).resolve().parents[1] / 'app'


class AdjustmentAndModal(unittest.TestCase):
    def test_pending_with_posted_history_has_distinct_label(self):
        doc = SimpleNamespace(id=91, status='pending')
        for name in ['adjustment.html', 'adjustment_add.html']:
            lines = (ROOT / 'templates' / name).read_text(encoding='utf8').splitlines()
            line = next(s for s in lines if '草稿' in s and ('badge bg-warning' in s or 'adjustment.status' in s))
            label = Template(line)
            for posted in (True, False):
                actual = label.render(adjustment=doc, posted_ids={91} if posted else set(), has_stock_history=posted)
                self.assertIn('草稿', actual)
                self.assertEqual('已冲回' in actual, posted)

    def test_modal_clears_only_stale_delete_selection(self):
        js = (ROOT / 'static/js/app.js').read_text(encoding='utf8')
        # Run the real registration inside the page bootstrap, up to embedded navigation.
        part = js.split("document.addEventListener('DOMContentLoaded', function() {", 1)[1]
        event = part.split('initDialogEvents();', 1)[1].split('if (isWmsEmbeddedPage())', 1)[0]
        code = """
const assert=require('node:assert/strict');
const removed=[], events={};
const document={addEventListener:(name,fn)=>events[name]=fn,querySelectorAll:selector=>{
    assert.equal(selector,'#cbToastStack .cb-toast-warning .cb-toast-body');
    return ['请选择要删除的记录','请选择要删除的项','仓库库存不足'].map(textContent=>({
       textContent, closest:()=>({remove:()=>removed.push(textContent)})
    }));
}};
""" + event + """
if(events['show.bs.modal']) events['show.bs.modal']();
assert.deepEqual(removed,['请选择要删除的记录','请选择要删除的项']);
"""
        subprocess.run(['node', '-e', code], check=True, timeout=10)
