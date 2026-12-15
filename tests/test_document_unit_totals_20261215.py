"""Exercise the real template filler with only approved scalar display paths."""
import unittest

from print_fill import _Filler


class DocumentQuantityTotals(unittest.TestCase):
    def test_mixed_unit_totals_and_single_unit_number(self):
        for key in ('material.unit.name', 'unit.name', 'unit_name', 'unit'):
            def row(quantity, label):
                value = label
                for part in reversed(key.split('.')):
                    value = {part: value}
                return dict(value, quantity=quantity)

            lines = [row(2.25, '米'), row(3, '套'), row(1.25, '米')]
            fields = frozenset(('quantity', key))

            def total(items, override=None):
                return _Filler({}, items, '2026-12-15', order_fields=frozenset(),
                               item_fields=fields, total_quantity=override).order_value('total_quantity')

            self.assertEqual(total(lines), '3 套 / 3.5 米')
            self.assertEqual(total(lines[::2]), 3.5)
            self.assertEqual(total(lines[::2] + [row('', '')] * 18), 3.5)
            self.assertEqual(total(lines + [row('', '')]), '3 套 / 3.5 米')
            self.assertEqual(total(lines + [row(0, '')]), '3 套 / 0 未设单位 / 3.5 米')
            self.assertEqual(total(lines + [row(4, '')]), '3 套 / 4 未设单位 / 3.5 米')
            self.assertEqual(total(lines, '指定报表合计'), '指定报表合计')
            self.assertEqual(total([]), 0)
            self.assertEqual(f"合计：{total([])}", "合计：0")


    def test_out_order_print_quantity(self):
        from routes.out_order import _build_out_order_excel
        from types import SimpleNamespace as NS
        from openpyxl import load_workbook

        for kind, signature in [('领料单', '领料：'), ('其他出库', '领用人：'), ('采购退货出库', '供方签收：')]:
            for prices in (True, False):
                lines = [NS(material=NS(unit=NS(name=u)), quantity=q) for u, q in [('米', 1.5), ('套', 1), ('米', 2)]]
                doc = NS(business_type=kind, order_no='OU-016', warehouse='黑仓', items=lines)
                wb = load_workbook(_build_out_order_excel(doc, show_price=prices))
                text = ' '.join(str(c.value) for row in wb.active for c in row if c.value)
                wb.close()
                self.assertIn('单号 OU-016', text)
                self.assertIn('仓库：黑仓', text)
                self.assertIn('数量合计：3.5 米 / 1 套', text)
                self.assertIn(signature, text)
                self.assertEqual('单价' in text, prices)

    def test_adjustment_print_labels(self):
        from types import SimpleNamespace as NS
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from openpyxl import load_workbook
        import doc_print_excel as docs

        flags = NS(price_dimension_enabled=lambda: False, _print_status_label=lambda status: '已完成')
        with TemporaryDirectory() as root, patch.dict('sys.modules', {'app': flags}), \
                patch.object(docs, 'resolve_excel_template', return_value=None):
            for key, label in [('surplus', '盘盈'), ('loss', '盘亏')]:
                doc = NS(adjustment_no='TZ1', adjustment_type=key, status='completed', items=[])
                output, _ = docs.render_doc_excel_print('adjustment', doc, static_folder=root)
                wb = load_workbook(output)
                values = [cell.value for row in wb.active for cell in row]
                wb.close()
                self.assertIn(label, values)
                self.assertNotIn(key, values)
