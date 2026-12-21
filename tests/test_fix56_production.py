"""BUG-2026-12-14-018/019/020: production forms and real script behaviours."""
import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from textwrap import dedent
from types import SimpleNamespace
import shutil
import subprocess
import unittest
from pathlib import Path

from jinja2 import Template


TEMPLATES = Path(__file__).resolve().parents[1] / 'app' / 'templates'


def template(name):
    return (TEMPLATES / (name + '.html')).read_text(encoding='utf-8')


def node(script):
    result = subprocess.run([shutil.which('node'), '-e', script], encoding='utf-8',
                            capture_output=True, timeout=12)
    assert not result.returncode, result.stderr


class ProductionPages(unittest.TestCase):
    def test_mrp_readable_numeric_and_date_columns(self):
        detail = template('mrp_detail')
        self.assertRegex(detail, r'<table [^>]*data-disable-auto-resize="true"')
        self.assertRegex(detail, r'\.mrp-push-qty\s*\{[^}]*min-width:\s*1[2-9]\dpx')
        self.assertIn('mrp-dates', detail)
        self.assertIn('step="any"', detail)

    def test_mrp_pr_preserves_quantity_before_money_rounding(self):
        # Exercise the real route calculation with its production decimal helpers.
        routes = (TEMPLATES.parent / 'routes/mrp.py').read_text(encoding='utf-8')
        utils = (TEMPLATES.parent / 'utils.py').read_text(encoding='utf-8')
        env = dict(math=math, Decimal=Decimal, ROUND_HALF_UP=ROUND_HALF_UP, localcontext=localcontext)
        for name in ('round_to_2_decimals', 'round_money_product'):
            start = utils.index('def ' + name + '(')
            exec(utils[start:utils.index('\ndef ', start)], env)
        block = routes.split('mat = mrp_it.material\n', 1)[1].split('sup = mat.supplier', 1)[0]
        for qty in (1.235, 12.345, 1234.567, 0.0001):
            env.update(row={'quantity': qty}, mat=SimpleNamespace(price=100), total_amount=0.0)
            exec(dedent(block), env)
            self.assertEqual(env['qty'], qty)
            self.assertEqual(env['est_amount'], round(qty * 100, 2))
            self.assertEqual(env['total_amount'], env['est_amount'])
        self.assertRegex(routes, r'PurchaseRequestItem\([^)]*quantity=qty,')

    def test_purchase_execution_preserves_fractional_remainder(self):
        purchase = (TEMPLATES.parent / 'services/purchase_execution.py').read_text(encoding='utf-8')
        app = (TEMPLATES.parent / 'services/purchase_monitor.py').read_text(encoding='utf-8')
        utils = (TEMPLATES.parent / 'utils.py').read_text(encoding='utf-8')
        env = dict(math=math, Decimal=Decimal, ROUND_HALF_UP=ROUND_HALF_UP,
                   InvalidOperation=InvalidOperation, STOCK_COMPARE_EPSILON=1e-6)
        for source, name in [(utils, 'format_quantity'), (utils, 'round_to_2_decimals'),
                             (purchase, 'build_purchase_request_execution'), (app, 'build_purchase_order_execution')]:
            start = source.index('def ' + name + '(')
            exec(source[start:].split('\ndef ', 1)[0], env)
        for qty in (1.235, 12.345, 1234.567, 0.0001):
            line = SimpleNamespace(id=None, quantity=qty, received_quantity=0)
            req = env['build_purchase_request_execution']([line])[None]
            self.assertEqual(req['remaining_to_order'], qty)
            order = SimpleNamespace(status='pending', items=[line])
            self.assertEqual(env['build_purchase_order_execution'](order)[None]['remaining_to_push'], qty)
        for item, text in [(1.235, '1.235'), (0, '0.00'), (2.5, '2.50'), (0.0001, '0.0001')]:
            self.assertEqual(env['format_quantity'](item, 2), text)
        for name in ('purchase_request', 'purchase_request_detail', 'purchase_order', 'purchase_order_detail'):
            self.assertIn('|quantity(2)', template(name))
        self.assertIn('step="0.0001"', template('purchase_request_detail'))

    def test_po_receipt_never_silently_rounds_a_precise_source(self):
        source = template('purchase_order_detail')
        block = re.search(r'^function createInOrder\(.*?^\}', source, re.M | re.S)
        self.assertIsNotNone(block)
        node(block.group(0) + """
const assert = require('node:assert/strict');
const input={value:'1.235',getAttribute:()=> '1.235',focus(){}};
const document = {getElementById:()=>({value:'仓库'}),
  querySelectorAll:()=>[{dataset:{itemId:'77'}}], querySelector:()=>input};
let calls=0, notice;
const WMS = {withActionLock:()=>calls++};
function showToast(m){notice=m}
createInOrder(7);assert.equal(calls,0);assert.match(notice,/两位/);
input.value='1.23';createInOrder(7);assert.equal(calls,1);
input.hasAttribute=k=>k==='data-legacy-quantity';
input.value='1.235';createInOrder(7);assert.equal(calls,2);
input.value='1.236';createInOrder(7);assert.equal(calls,2);assert.match(notice,/不能大于/);
input.hasAttribute=()=>false;input.value='1.225';
WMS.reviewedQuantity=()=> '1.23';createInOrder(7);assert.equal(calls,3);
""")

    def test_subcontract_close_and_reopen_keep_detail(self):
        source = template('subcontract_detail')
        self.assertEqual(source.count('onsubmit="submitSubcontractStatus(event)"'), 2)
        block = re.search(r'^function submitSubcontractStatus\(.*?^\}', source, re.M | re.S)
        self.assertIsNotNone(block)
        node(block.group(0) + """
const assert = require('node:assert/strict');
let count = 0, reloads = 0, notices = [], ok = false;
const form = {action:'/subcontract/1/revert'};
class FormData { constructor(source) {assert.equal(source, form);} }
const location = {reload:()=>reloads++};
const showToast = m => notices.push(m);
const WMS = {withActionLock:(key,btn,cb)=>cb(), api:{post:async(url,body)=>{
  assert.equal(url,form.action); assert.ok(body instanceof FormData);
  count++; if(!ok) throw Error('请先处理草稿'); return {status:'success'};
}}};
(async()=>{
  const e={currentTarget:form,submitter:{},preventDefault(){},defaultPrevented:true};
  await submitSubcontractStatus(e);assert.equal(count,0);
  e.defaultPrevented=false;
  await submitSubcontractStatus(e);assert.equal(reloads,0);assert.deepEqual(notices,['请先处理草稿']);
  ok=true;await submitSubcontractStatus(e);assert.equal(reloads,1);assert.equal(count,2);
})().catch(e=>{process.stderr.write(e.stack);process.exitCode=1;});
""")

    def test_work_order_status_in_mrp(self):
        source = template('mrp_workbench')
        self.assertNotIn('{{ wo.status }}', source)
        self.assertIn("{% with kind='work_order', candidates=work_page.items %}", source)
        self.assertEqual(source.count("{% include '_mrp_candidates.html' %}"), 2)
        candidates = template('_mrp_candidates')
        self.assertNotIn('{{ wo.status }}', candidates)
        self.assertIn('work_order_status_label(wo.status)', candidates)
        from jinja2 import Environment, FileSystemLoader, StrictUndefined
        env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined)
        env.filters['quantity'] = str
        import runpy
        codes = runpy.run_path(str(TEMPLATES.parent / 'services/work_order_service.py'))
        wo = SimpleNamespace(id=7, status='draft', work_order_no='WO-7', material=None,
                             planned_quantity=2, completed_quantity=0, issue_warehouse=None, planned_end_date=None)
        row = env.get_template('_mrp_candidates.html').render(
            candidates=[wo], kind='work_order', work_order_status_label=codes['work_order_status_label'],
            url_for=lambda endpoint, id: f'/{endpoint}/{id}')
        self.assertIn('<td>草稿</td>', row)
        self.assertNotIn('<td>draft</td>', row)
        self.assertIn('work_order_status_label=work_order_status_label',
                      (TEMPLATES.parent / 'routes/mrp.py').read_text(encoding='utf-8'))
        self.assertIn('data-disable-auto-resize="true"', source)

    def test_work_order_bom_selection_and_preview(self):
        source = template('work_order_add')
        self.assertNotIn("' (v' + b.version", source)
        self.assertIn('woBomPreview', source)
        self.assertIn('item.material_code', source)
        self.assertIn('item.per_set_qty', source)
        self.assertIn('warehouse_id', source)
        self.assertIn('row-cols-md-5', template('work_order_list'))
        self.assertNotIn('库存变仍', template('work_order_list'))

    def test_subcontract_operations_match_roles_and_status(self):
        src = template('subcontract_detail')
        permissions = src[src.index('{% set can_manage_subcontract'):src.index('{% block title')]
        from jinja2 import Environment, FileSystemLoader
        html = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True).from_string(
            "{% from '_page_chrome.html' import wms_more_dropdown %}\n" + permissions + src[src.index('<!-- 单据头部 -->'):src.index('<!-- 单据信息 -->')]
        )
        for role in ['admin', 'production', 'warehouse', 'finance']:
            for status in ['pending', 'processing', 'completed', 'cancelled']:
                text = html.render(current_user={'role': role}, order={'id': 4, 'status': status},
                                   document_print_menu=lambda *_: '', filtered_list_return=str,
                                   url_for=lambda *_, **kw: '')
                active = role != 'finance' and status in ('pending', 'processing')
                self.assertEqual(text.count('onclick="issueMaterial()"'), int(active), (role, status))
                self.assertEqual(text.count('id="openBomIssueDraftBtn"'), int(active), (role, status))
                self.assertEqual('onclick="receiveProduct()"' in text, active and status == 'processing')
                self.assertEqual('onclick="deleteOrder(' in text,
                                 role in ('admin', 'production') and status == 'pending')

    def test_subcontract_quick_receive_has_order_balance(self):
        src = template('subcontract_detail')
        modal = src.split('id="receiveModal"', 1)[1].split('<!-- 按 BOM', 1)[0]
        self.assertIn('本单产品', modal)
        html = Template(modal).render(reconciliation={'products': [
            dict(code='A', name='主产品', remaining_qty=4, pending_receive_qty=1.2, planned_qty=10),
            dict(code='B', name='另一产品', remaining_qty=0, pending_receive_qty=0, planned_qty=2)]})
        self.assertIn('主产品', html)
        self.assertIn('2.8', html)
        self.assertNotIn('另一产品', html)
        self.assertIn('receiveOrderProduct', src)

    def test_bom_row_controls_and_kitting(self):
        grid = template('document_table_form')
        self.assertIn('onclick="deleteRow(this)"', grid)
        self.assertIn('子件行数', grid)
        self.assertIn("docType === 'bom' ? 1", grid)
        bom = template('bom')
        self.assertRegex(bom, r'id="bomTable"[^>]*data-disable-auto-resize="true"')
        self.assertIn('bom-actions', bom)
        self.assertIn('#bomKittingModal .modal-dialog', bom)

    def test_bom_validates_rate_without_treating_five_as_five_percent(self):
        source = template('document_table_form')
        match = re.search(r'^function normalizeBomScrapRate\(.*?^\}', source, flags=re.M | re.S)
        self.assertIsNotNone(match)
        node(match.group(0) + """
const assert = require('node:assert/strict');
for (const [s, expected] of [['5%', '0.05'], ['0.05', '0.05'], ['5', null],
                             ['100%', null], ['-1%', null], ['', ''], ['0', '0'], ['0.001', '0.001']]) {
  assert.equal(normalizeBomScrapRate(s), expected, s);
}
""")


if __name__ == '__main__':
    unittest.main()
