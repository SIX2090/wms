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
            self.assertEqual(total(lines + [row(4, '')]), '3 套 / 4 未设单位 / 3.5 米')
            self.assertEqual(total(lines, '指定报表合计'), '指定报表合计')
            self.assertEqual(total([]), 0)
            self.assertEqual(f"合计：{total([])}", "合计：0")
