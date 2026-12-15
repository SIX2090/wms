"""Exercise production Jinja and calculation functions without starting the application."""
import ast
import decimal
import math
from pathlib import Path
from types import SimpleNamespace
import unittest

from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1] / 'app'


def _functions():
    ns = dict(vars(decimal), math=math)
    for path, names in (
        ('utils.py', ('round_money_product', 'round_to_2_decimals', 'normalize_stock_quantity')),
        ('app.py', ('_opening_stock_saved_number', '_opening_stock_preserve_validated_line',
                    'price_dimension_enabled')),
    ):
        tree = ast.parse((ROOT / path).read_text(encoding='utf8'))
        for n in tree.body:
            if isinstance(n, ast.FunctionDef) and n.name in names:
                exec(compile(ast.Module([n], []), path, 'exec'), ns)
            if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == 'STOCK_COMPARE_EPSILON':
                ns['STOCK_COMPARE_EPSILON'] = ast.literal_eval(n.value)
    return ns


class OpeningContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ops = _functions()

    def test_readonly_table(self):
        template = (ROOT / 'templates/opening_stock_read.html').read_text(encoding='utf8')
        table = template[template.index('<table '):template.index('</table>') + 8]
        render = Environment(autoescape=True).from_string(table).render
        line = dict(quantity=10, price=12.34, amount=123.40, material=None)
        for value, enabled in [('0', False), ('1', True), ('unknown', False), (None, False)]:
            self.ops['get_system_setting'] = lambda key, default: value
            visible = self.ops['price_dimension_enabled']()
            self.assertIs(visible, enabled)
            html = render(doc=dict(doc_no='OPEN1'), lines=[line], price_dimension_enabled=visible)
            self.assertIn('<td>10</td>', html)
            for token in ('金额', '单价', '12.34', '123.4'):
                self.assertEqual(token in html, enabled)
        self.assertEqual(line['amount'], 123.40)

    def test_opening_original_values_and_amount(self):
        preserve = self.ops['_opening_stock_preserve_validated_line']
        self.assertEqual(self.ops['round_money_product'](10, 12.34), 123.40)
        self.assertEqual(self.ops['round_money_product'](3, 0.335), 1.01)
        for raw in (None, 0, 12.3456):
            line = SimpleNamespace(id=4, quantity=10, price=raw, amount=0 if not raw else 123.456)
            item = dict(line_id=4, _raw_quantity=10, _raw_price=12.35 if raw else 0)
            kept = preserve(line, item, guarded=True)
            self.assertEqual(kept['price'], raw)
            self.assertEqual(kept['amount'], line.amount)
            changed = preserve(line, dict(item, _raw_quantity=3, quantity=3), guarded=True)
            self.assertEqual(changed['amount'], 37.04 if raw else 0)
            with self.assertRaises(ValueError):
                preserve(line, item, guarded=False)


if __name__ == '__main__':
    unittest.main()
