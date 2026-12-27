"""Exercise production Jinja and calculation functions without starting the application."""
import ast
import decimal
import math
from pathlib import Path
from types import SimpleNamespace
import unittest

from flask import Flask, request, jsonify
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1] / 'app'


def _functions():
    ns = dict(vars(decimal), math=math, app=Flask(__name__))
    for path, names in (
        ('utils.py', ('round_money_product', 'round_to_2_decimals', 'normalize_stock_quantity',
                      'read_only_path_denied', 'is_read_only_role')),
        ('services/opening_lines.py', ('_opening_stock_saved_number', '_opening_stock_preserve_validated_line')),
        ('core/settings.py', ('price_dimension_enabled',)),
        ('core/request_hooks.py', ('enforce_read_only_role',)),
    ):
        tree = ast.parse((ROOT / path).read_text(encoding='utf8'))
        for n in tree.body:
            if isinstance(n, ast.FunctionDef) and n.name in names:
                exec(compile(ast.Module([n], []), path, 'exec'), ns)
            if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) in {
                'STOCK_COMPARE_EPSILON', 'READ_ONLY_ROLES', 'READ_ONLY_DENIED_PREFIXES',
                'READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS', 'WRITE_RESTRICTED_ROLES', 'READ_ONLY_DENY_MSG',
                'READ_ONLY_ALLOWED_POST_ENDPOINTS', 'WRITE_RESTRICTED_SELF_GATED_ENDPOINTS',
                '_LOW_PRIV_ALLOWED_ENDPOINTS', '_LOW_PRIV_FORBIDDEN_EXPORT_PATHS',
                '_USER_FORBIDDEN_REPORT_PREFIXES', '_ROLE_FORBIDDEN_EXPORT_PREFIXES',
            }:
                exec(compile(ast.Module([n], []), path, 'exec'), ns)
    return ns


class OpeningContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ops = _functions()

    def test_entry_reexports_shared_price_and_request_helpers(self):
        # The extracted functions must be the same definitions used by the application.
        entry = ast.parse((ROOT / 'app.py').read_bytes())
        for module, name in (('core.settings', 'price_dimension_enabled'),
                             ('core.auth', 'wants_json_error_response')):
            exports = [(node.module, alias.name) for node in entry.body
                       if isinstance(node, ast.ImportFrom) and not node.level
                       for alias in node.names if (alias.asname or alias.name) == name]
            layer = 'assembly.policy_setup' if module == 'core.settings' else 'assembly.session_setup'
            self.assertEqual(exports, [(layer, name)])
            setup = ast.parse((ROOT / (layer.replace('.', '/') + '.py')).read_bytes())
            exports = [(node.module, alias.name) for node in setup.body
                       if isinstance(node, ast.ImportFrom) and not node.level
                       for alias in node.names if (alias.asname or alias.name) == name]
            self.assertEqual(exports, [(module, name)])
            self.assertFalse(any(isinstance(node, ast.FunctionDef) and node.name == name
                                 for node in entry.body))
            tree = ast.parse((ROOT / (module.replace('.', '/') + '.py')).read_bytes())
            self.assertEqual(sum(isinstance(node, ast.FunctionDef) and node.name == name
                                 for node in tree.body), 1)

    def test_price_lookup_error_keeps_prices_hidden(self):
        calls = []

        def unavailable(key, default):
            calls.append((key, default))
            raise RuntimeError('synthetic setting read failure')

        ops = _functions()
        ops['get_system_setting'] = unavailable
        self.assertIs(ops['price_dimension_enabled'](), False)
        self.assertEqual(calls, [('price_dimension_enabled', '0')])

    def test_web_and_bearer_write_gate(self):
        app = self.ops['app']
        app.add_url_rule('/opening_stock', 'opening_stock_list', lambda: 'ok')
        app.add_url_rule('/opening_stock/save', 'save_opening_stock_doc', lambda: 'ok', methods=['POST'])
        ns = self.ops
        ns.update(request=request, jsonify=jsonify, wants_json_error_response=lambda: True)
        for role in ('finance', 'viewer', 'user', 'warehouse', 'admin'):
            actor = SimpleNamespace(is_authenticated=True, role=role)
            for bearer in (True, False):
                ns.update(current_user=None if bearer else actor,
                          _resolve_bearer_user_silent=lambda: actor if bearer else None)
                with app.test_request_context('/opening_stock/save', method='POST'):
                    result = ns['enforce_read_only_role']()
                    if role in ('warehouse', 'admin'):
                        self.assertIsNone(result)
                    else:
                        self.assertEqual(app.make_response(result).status_code, 403)
                if role == 'finance':
                    with app.test_request_context('/opening_stock'):
                        self.assertIsNone(ns['enforce_read_only_role']())
                    with app.test_request_context('/system_settings'):
                        self.assertEqual(app.make_response(ns['enforce_read_only_role']()).status_code, 403)

    def test_signed_rounding(self):
        calc = self.ops['round_money_product']
        for qty, price, expected in [(0, 100, 0), (1, 1.005, 1.01), (0.001, 10, 0.01), (2, 1.2345, 2.47)]:
            self.assertEqual(calc(qty, price), expected)
            self.assertEqual(calc(-qty, price), -expected)
        with self.assertRaises(ValueError):
            calc(1, 'NaN')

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
            self.assertIn('<td data-column-key="quantity">10</td>', html)
            for key in ('price', 'amount'):
                self.assertEqual(f'<td data-column-key="{key}">' in html, enabled)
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
