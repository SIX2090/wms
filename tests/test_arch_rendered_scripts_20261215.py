"""Additional coverage for template scripts that raw JS parsers cannot interpret."""
from datetime import date
from pathlib import Path
import runpy
import json
import types
import re
from types import SimpleNamespace as Obj
import unittest

from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
LINT = runpy.run_path(str(ROOT / 'scripts/lint_no_raw_post_fetch.py'))
PAGES = """document_table_form in_order_detail opening_stock out_order_add
out_order_detail print_batch_labels report_view
subcontract subcontract_detail""".split()
CLEANED_PURE_JS_PAGES = """_autoprint_script adjustment_add after_sale_out_add
after_sale_out_detail in_order_push mobile_app_qr_landing print_routing
print_template_editor purchase_order_add purchase_request_add
purchase_request_detail report_dashboard sales_order_add sales_order_detail
sales_order_edit sales_reconciliation_report subcontract_issue
subcontract_receive work_order_add work_order_detail""".split()


def _context(active):
    flags = """batch_management_enabled can_edit_after_sale_out can_edit_products can_manage_subcontract
    can_save document_role_allowed editable_pending has_purchase_reservation is_exchange is_issue
    is_other_out is_purchase_return is_sale_order location_management_enabled price_dimension_enabled
    purchase_return_requires_order show_brand"""
    urls = """apk_download_url complete_url detail_url return_add_url return_list_url revert_url
    sales_return_url save_url"""
    data = dict.fromkeys(flags.split(), active)
    data.update(dict.fromkeys(urls.split(), '/synthetic'))
    unit = dict(id=1, name='件')
    wh = dict(id=1, name='测试仓', code='T')
    product = dict(id=1, name='物料', spec='A', code='M1', unit=unit)
    row = dict(id=1, material=product, price=12.34, amount=123.4, quantity=10, contract_no='C',
               material_id=1, project_name='P', remark='', line_id=1, location='', material_code='M1',
               material_name='物料', saved_amount=123.4, saved_price=12.34, saved_quantity=10,
               spec='A', unit='件', warehouse_id=1, warehouse_name='测试仓')
    order = Obj(id=1, warehouse='测试仓', order_no='IN1', auto_push_requisition=active, items=[row],
                status='pending' if active else 'completed', business_type='采购入库' if active else '销售出库',
                project_name='P', contract_no='C', total_amount=123.4, untaxed_amount=120, tax_amount=3.4)
    data.update(
        order=order, order_id=1, readonly=not active, current_user=Obj(role='warehouse' if active else 'finance',
                                                                     is_authenticated=True),
        request=Obj(args={'copies': '2'}), url_for=lambda name, **kwargs: '/synthetic/' + name,
        chart_data=dict(trend=[], category=[], top_stock=[], monthly_amount=[]), template_id=1,
        editing_doc=Obj(id=1, doc_no='OP1', date=date(2026, 12, 15), warehouse_id=1) if active else None,
        edit_rows=[row] if active else [], existing_items=[row], initial_items=[row], edit_items=[row],
        units=[unit], warehouses=[wh], materials=[product], material_list=[product], materials_data=[product],
        workstations=[dict(id=1, print_devices=[dict(id=1, display_name='合成设备', enabled=active)])],
        boms=[dict(id=1, bom_no='B1', product_code='M1', product_name='物料', version=1)],
        customers=[], suppliers=[], box_numbers=[], default_tax_rate=0.13, doc_label='单据',
        doc_type='in_order', out_document_label='出库', field_catalog=[], prefill={}, prefix='WMS',
        push_source=None, report_type='inventory', summary_labels=[], summary_types=[], title='库存',
    )
    return data


CONFIGS = {
    'in_order_detail': {'inGridConfig': 'orderId prices editable product salesReturn batch canEdit', 'inDetailConfig': 'orderId prices warehouse labels product other purchaseColumns salesReturn completeText revertText'},
    'out_order_detail': {'outGridConfig': 'orderId prices label allowImport', 'outDetailConfig': 'orderId prices warehouse labels hasBoxes showBrand label finish reservation canEdit'},
    'document_table_form': {'docFormConfig': 'docType saveUrl completeUrl revertUrl detailUrl readonly documentRoleAllowed hasCountedByCol requisitionLocationRequired checkLocationRequired materials units existingItems canPaste'},
    'out_order_add': {'outAddConfig': 'materials units customers suppliers isSaleOrder isOtherOut isPurchaseReturn purchaseReturnRequiresOrder returnAddUrl prefill priceDimensionEnabled editItems returnListUrl'},
    'subcontract_detail': {'subDetailConfig': 'materials canEdit showPrice orderId importUrl draftEditing'},
    'opening_stock': {'openingConfig': 'doc ids names codes showPrice locations rows'},
    'print_batch_labels': {'labelConfig': 'materials token anonymous scope template'},
    'report_view': {'reportConfig': 'type title summaryLabels summaryTypes'},
    'subcontract': {'subcontractConfig': 'batchDelete add delete batchUpdate'},
}


def controller_source(page):
    source = (ROOT / 'app/templates' / (page + '.html')).read_text(encoding='utf8')
    if page != 'out_order_add':
        return source
    # Include the real adjacent controller in both positive and mutated cases.
    # Only strip the static asset's lexical scope for the existing binding assertion.
    tag = re.compile(r'<script src="[^"\n]*js/pages/out-order-add\.js[^"\n]*"></script>')
    assert len(tag.findall(source)) == 1
    asset = (ROOT / 'app/static/js/pages/out-order-add.js').read_text(encoding='utf8').strip()
    assert asset.startswith('{') and asset.endswith('}')
    return tag.sub(lambda _: '<script>' + asset[1:-1] + '</script>', source)


class RenderedScripts(unittest.TestCase):
    def check_config(self, env, page, source, name, fields):
        data_id = name + 'Data'
        blocks = list(LINT['_SCRIPT_BLOCK'].finditer(source))
        matches = [i for i, m in enumerate(blocks) if f'id="{data_id}"' in m[0].split('>', 1)[0]]
        self.assertEqual(len(matches), 1, data_id)
        i, = matches
        self.assertIn('type="application/json"', blocks[i][0].split('>', 1)[0])
        script = blocks[i + 1][1]
        bind = f"const {name} = JSON.parse(document.getElementById('{data_id}').textContent);"
        self.assertTrue(script.lstrip().startswith(bind), page)
        self.assertEqual(set(re.findall(r'\b' + name + r'\.(\w+)', script)), set(fields.split()))
        self.assertNotRegex(script, r'\{(?:\{|%|#)')
        self.assertEqual(list(LINT['_fetch_positions'](script)), [])
        for active in (True, False):
            with self.subTest(page=page, config=name, active=active):
                ctx = _context(active)
                sentinel = '中文<&></script>"'
                ctx.update(title=sentinel, label_scope={'warehouse_id': 2} if active else {},
                           materials_data=[{'name': sentinel}] if active else [])
                text = env.from_string(blocks[i][1]).render(**ctx)
                self.assertNotIn('</script>', text)
                data = json.loads(text)
                self.assertEqual(set(data), set(fields.split()))
                if name == 'labelConfig':
                    self.assertEqual(data['materials'], ctx['materials_data'])
                    self.assertEqual(data['scope'], ctx['label_scope'])
                elif name == 'openingConfig':
                    self.assertEqual(data['showPrice'], active)
                    self.assertEqual(data['locations'], active)
                    self.assertEqual(data['rows'], ctx['edit_rows'])
                    self.assertEqual(data['doc'] is not None, active)
                elif name == 'docFormConfig':
                    self.assertEqual(data['readonly'], not active)
                elif name == 'subDetailConfig':
                    self.assertEqual(data['canEdit'], active)
                    self.assertEqual(data['showPrice'], active)
                    self.assertIs(data['draftEditing'], False)
                    for mode, expected in (('edit', True), ('view', False)):
                        request = types.SimpleNamespace(args={'mode': mode})
                        rendered = env.from_string(blocks[i][1]).render(**dict(ctx, request=request))
                        self.assertIs(json.loads(rendered)['draftEditing'], expected)
                elif name == 'outAddConfig':
                    self.assertEqual(data['priceDimensionEnabled'], active)
                    self.assertEqual(data['isSaleOrder'], active)
                elif name in ('inDetailConfig', 'outDetailConfig', 'inGridConfig', 'outGridConfig'):
                    self.assertEqual(data['prices'], active)
                    self.assertEqual(data['orderId'], ctx['order'].id)
                    if 'canEdit' in data:
                        self.assertEqual(data['canEdit'], active)
                elif name == 'reportConfig':
                    self.assertEqual(data['title'], sentinel)
                    self.assertEqual(data['type'], 'inventory')
                elif name == 'subcontractConfig':
                    self.assertEqual(data['add'], '/synthetic/add_subcontract')
                    self.assertEqual(data['batchDelete'], '/synthetic/batch_delete_subcontract')

    def test_config_integrity(self):
        env = Environment(autoescape=True, undefined=StrictUndefined)
        for page, configs in CONFIGS.items():
            source = controller_source(page)
            for name, fields in configs.items():
                for broken in (source.replace(name + 'Data"', name + 'Missing"'),
                               source.replace(name + '.', 'missing.'),
                               source.replace('const ' + name + ' = ', 'const other = ')):
                    with self.assertRaises(AssertionError):
                        self.check_config(env, page, broken, name, fields)
        self.assertTrue(list(LINT['_fetch_positions']("fetch('/submit', {method: 'POST'})")))

    def test_jinja_inline_scripts(self):
        env = Environment(autoescape=True, undefined=StrictUndefined)
        count = 0
        for page in PAGES:
            source = controller_source(page)
            found = 0
            for name, fields in CONFIGS.get(page, {}).items():
                self.check_config(env, page, source, name, fields)
                found += 1
            if page in CONFIGS:
                self.assertEqual(LINT['scan_template_file'](ROOT / 'app/templates' / (page + '.html'), ROOT), [])
            for block in LINT['_SCRIPT_BLOCK'].finditer(source):
                if 'application/json' in block[0].split('>', 1)[0].lower():
                    continue
                if not any(mark in block[1] for mark in ('{{', '{%', '{#')):
                    continue
                found += 1
                for active in (True, False):
                    with self.subTest(page=page, block=found, active=active):
                        script = env.from_string(block[1]).render(**_context(active))
                        self.assertEqual(list(LINT['_fetch_positions'](script)), [])
            self.assertEqual(found, 2 if page in ('in_order_detail', 'out_order_detail') else 1, page)
            count += found
        self.assertGreaterEqual(count, 11)
        for page in CLEANED_PURE_JS_PAGES:
            tpl_path = ROOT / 'app/templates' / (page + '.html')
            self.assertEqual(LINT['scan_template_file'](tpl_path, ROOT), [], page)


if __name__ == '__main__':
    unittest.main()
