"""BUG-2026-10-29-020: quantity totals must be visible before saving."""
import json
from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess

import pytest
from tests.frontend_page_source import page_source

ROOT = Path(__file__).resolve().parents[1]
PAGES = ['in_order_add', 'out_order_add', 'after_sale_out_add',
         'purchase_order_add', 'purchase_request_add', 'sales_order_add',
         'sales_order_edit', 'opening_stock', 'subcontract_issue',
         'subcontract_receive', 'subcontract_detail', 'in_order_detail', 'out_order_detail']


class SummaryParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.summaries = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'data-quantity-summary' in attrs:
            self.summaries.append(attrs)


@pytest.mark.parametrize('page', PAGES)
def test_actual_entry_summary_updates_without_save(page):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    source = (ROOT / f'app/templates/{page}.html').read_text(encoding='utf-8')
    parent = {'sales_order_edit': 'sales_order_add', 'subcontract_detail': 'subcontract',
              'in_order_detail': 'in_order_add', 'out_order_detail': 'out_order_add'}.get(page)
    frame = source
    if parent:
        assert re.search(r'''{%\s*extends\s+["']''' + parent + r'''\.html["']\s*%}''', source)
        frame = (ROOT / f'app/templates/{parent}.html').read_text(encoding='utf-8')
    summaries = SummaryParser(frame).summaries
    if page in ('in_order_add', 'out_order_add', 'in_order_detail', 'out_order_detail'):
        # Both modes are declared in the common template but only one branch
        # appears in each response. Exercise the selector for this mode.
        assert len(summaries) == 2
        read = page.endswith('_detail')
        summaries = [attr for attr in summaries
                     if ('[data-field=quantity]' in attr['data-quantity-selector']) == read]
    assert len(summaries) == 1, 'The effective page needs one summary for this mode'
    summary = summaries[0]
    table = summary['data-quantity-summary']
    assert f'id="{table}"' in frame
    assert 'data-quantity-value aria-live="polite"' in frame + source
    if page in ['in_order_detail', 'out_order_detail']:
        assert '{% if order.items %}\n                <tfoot>' not in source
    else:
        tail = frame[frame.index('</table>', frame.index(f'id="{table}"')):]
        assert 'data-quantity-summary' in tail
    base = (ROOT / 'app/templates/base.html').read_text(encoding='utf-8')
    assert base.index("filename='js/quantity-summary.js'") < base.index('{% block extra_js %}')
    # Import/restore/bulk edit assign .value directly. Their established calculation
    # entry point must refresh quantities even when no DOM input event fires.
    funcs = {'purchase_request_add': 'updateTotals', 'sales_order_add': 'recalc',
             'sales_order_edit': 'recalc', 'subcontract_detail': 'calcInlineProductAmount',
             'opening_stock': 'updateTotal', 'in_order_detail': 'calcInlineRowAmount',
             'out_order_detail': 'calcInlineRowAmount'}
    if page not in ['subcontract_issue', 'subcontract_receive']:
        runtime = page_source(ROOT / f'app/templates/{page}.html')
        name = funcs.get(page, 'calcTotal')
        body = re.search(r'function ' + name + r'\([^)]*\)\s*\{([\s\S]*?)\n\s*\}', runtime).group(1)
        assert f"refreshQuantityTotals('{table}')" in body
    # Load the exact owned script without Node's entry-path realpath traversal.
    program = ('(function(__dirname){\n'
               + (ROOT / 'tests/frontend_quantity_summary.cjs').read_text(encoding='utf-8')
               + '\n})(' + json.dumps(str(ROOT / 'tests')) + ');')
    result = subprocess.run([node, '-e', program],
                            input=json.dumps(summary), text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
