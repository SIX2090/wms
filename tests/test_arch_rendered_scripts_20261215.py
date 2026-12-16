"""Additional coverage for template scripts that raw JS parsers cannot interpret."""
from datetime import date
from pathlib import Path
import runpy
from types import SimpleNamespace as Obj
import unittest

from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
LINT = runpy.run_path(str(ROOT / 'scripts/lint_no_raw_post_fetch.py'))
PAGES = """adjustment_add after_sale_out_add
document_table_form in_order_detail in_order_push opening_stock out_order_add
out_order_detail print_batch_labels print_routing purchase_order_add
purchase_request_add report_view sales_order_add
sales_order_edit subcontract subcontract_detail
subcontract_issue subcontract_receive""".split()
CLEANED_PURE_JS_PAGES = """_autoprint_script after_sale_out_detail mobile_app_qr_landing
print_template_editor purchase_request_detail report_dashboard sales_order_detail
sales_reconciliation_report work_order_add work_order_detail""".split()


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


class RenderedScripts(unittest.TestCase):
    def test_jinja_inline_scripts(self):
        env = Environment(autoescape=True, undefined=StrictUndefined)
        count = 0
        for page in PAGES:
            source = (ROOT / 'app/templates' / (page + '.html')).read_text(encoding='utf8')
            found = 0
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
            self.assertGreater(found, 0, page)
            count += found
        self.assertGreaterEqual(count, 21)
        for page in CLEANED_PURE_JS_PAGES:
            tpl_path = ROOT / 'app/templates' / (page + '.html')
            self.assertEqual(LINT['scan_template_file'](tpl_path, ROOT), [], page)


if __name__ == '__main__':
    unittest.main()
