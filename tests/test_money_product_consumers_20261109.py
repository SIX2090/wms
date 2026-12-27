"""Run selected real money expressions on synthetic input, without importing WMS."""
import ast
from decimal import Decimal, ROUND_HALF_UP, localcontext
import math
from pathlib import Path
import socket
import sqlite3
import subprocess
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {
    'app/app.py': 25,
    'app/routes/after_sale_out.py': 3,
    'app/routes/batch_import.py': 3,
    'app/routes/bom.py': 4,
    'app/routes/in_order.py': 11,
    'app/routes/sales_return.py': 1,
    'app/routes/mobile.py': 6,
    'app/routes/native_api.py': 6,
    'app/routes/out_order.py': 4,
    'app/routes/purchase_order.py': 4,
    'app/routes/purchase_request.py': 3,
    'app/routes/sales.py': 5,
    'app/routes/subcontract.py': 5,
    'app/routes/transfer.py': 5,
    'app/services/sales_report_print.py': 2,
}


def deny(*_args, **_kwargs):
    raise AssertionError('database, network and subprocess are forbidden')


class MoneyConsumerTests(unittest.TestCase):
    def setUp(self):
        for guard in (patch.object(socket.socket, 'connect', deny),
                      patch.object(socket.socket, 'connect_ex', deny),
                      patch.object(socket, 'getaddrinfo', deny),
                      patch.object(sqlite3, 'connect', deny),
                      patch.object(subprocess, 'Popen', deny)):
            guard.start()
            self.addCleanup(guard.stop)
        tree = ast.parse((ROOT / 'app/utils.py').read_text(encoding='utf-8-sig'))
        funcs = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in ('round_to_2_decimals', 'round_money_product', 'normalize_stock_quantity')]
        self.assertEqual(len(funcs), 3)
        self.env = {'Decimal': Decimal, 'ROUND_HALF_UP': ROUND_HALF_UP,
                    'localcontext': localcontext, 'math': math, 'STOCK_COMPARE_EPSILON': 1e-6}
        exec(compile(ast.fix_missing_locations(ast.Module(body=funcs, type_ignores=[])),
                     '<synthetic-real-money-functions>', 'exec'), self.env)
        class MoneyRow(types.SimpleNamespace):
            def __getitem__(self, key):
                return getattr(self, key)
        item = MoneyRow(quantity=1.15, price=3.5, shipped_quantity=1.15, unit_cost=3.5)
        item.material = item
        self.env.update({name: 1.15 for name in ('quantity', 'qty', 'current_stock', 'receive_qty',
                        'suggested_qty', 'remain_qty', 'order_qty', 'received_qty',
                        'remaining_qty', 'remaining_quantity', 'remaining', 'new_qty', 'new_quantity')})
        self.env.update(price=3.5, prc=3.5, estimated_price=3.5, unit_cost=3.5, cost=3.5, new_price=3.5,
                        item=item, order_item=item, in_item=item, line=item,
                        source_item=types.SimpleNamespace(quantity=1.15, material=item),
                        material=types.SimpleNamespace(stock=1.15, price=3.5),
                        row={'suggested_qty': 1.15}, prepared={'quantity': 1.15, 'unit_cost': 3.5})

    def test_selected_real_money_consumers_use_exact_decimal_product(self):
        checked = 0
        for path, minimum in TARGETS.items():
            with self.subTest(path=path):
                tree = ast.parse((ROOT / path).read_text(encoding='utf-8-sig'))
                calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                         and isinstance(node.func, ast.Name) and node.func.id == 'round_money_product']
                # 保留原消费组的完整下限，逐函数核对迁出调用，不能靠其他模块补足数量。
                moved = {
                    'app/app.py': [
                        ('services/purchase_fulfillment.py', 'update_purchase_order_status', 1),
                        ('services/sales_fulfillment.py', 'recalculate_sales_order', 2),
                        ('routes/purchase_order_lookup.py',
                         'register_purchase_order_lookup_routes.api_purchase_order_selectable', 1),
                        ('routes/subcontract_quick.py',
                         'register_subcontract_quick_routes.api_subcontract_quick_receive', 1),
                        ('services/opening_lines.py', '_opening_stock_payload_from_request', 1),
                        ('services/opening_lines.py', '_opening_stock_preserve_validated_line', 1),
                        ('services/opening_lines.py', '_opening_stock_normalize_items', 1),
                        ('services/purchase_receipt_draft.py', '_create_in_order_from_purchase_order_core', 1),
                        ('services/bom_values.py', 'calculate_bom_cost_value', 1),
                        ('services/inventory_analysis_report.py', '_inventory_analysis_page._to_row', 1),
                        ('services/sales_dispatch.py', 'build_sales_outbound_draft', 1),
                        ('routes/sales_order_lookup.py',
                         'register_sales_order_lookup_routes.api_sales_order_selectable', 1),
                        ('services/customer_reconciliation_report.py', '_customer_statement_rows', 1),
                        ('services/purchase_order_execution_report.py', '_purchase_execution_row', 3),
                        ('ai/analysis/inventory_health.py', '_ai_inventory_health_report', 1),
                        ('ai/analysis/replenishment.py', '_ai_smart_replenishment_report', 1),
                        ('ai/documents/purchase_prompts.py', '_purchase_request_estimate', 1),
                        ('ai/documents/confirmed_draft.py',
                         '_bind_confirmed_draft._ai_create_confirmed_document_draft', 2),
                        ('ai/documents/receipt_issue_drafts.py',
                         '_bind_receipt_issue_drafts._ai_create_in_order_draft', 1),
                        ('ai/documents/receipt_issue_drafts.py',
                         '_bind_receipt_issue_drafts._ai_create_out_order_draft', 1),
                        ('ai/documents/stock_drafts.py', '_bind_stock_drafts._ai_create_transfer_draft', 1),
                    ],
                    'app/routes/sales.py': [
                        ('services/sales_fulfillment.py', '_sales_edit_financial_values', 1),
                    ],
                }
                for module, qualified_name, count in moved.get(path, ()):
                    source = ROOT / 'app' / module
                    scope = ast.parse(source.read_text(encoding='utf8'))
                    for name in qualified_name.split('.'):
                        functions = [fn for fn in scope.body
                                     if isinstance(fn, ast.FunctionDef) and fn.name == name]
                        self.assertEqual(len(functions), 1, f'{module}:{qualified_name}')
                        scope = functions[0]
                    migrated = [node for node in ast.walk(scope) if isinstance(node, ast.Call)
                                and isinstance(node.func, ast.Name) and node.func.id == 'round_money_product']
                    self.assertEqual(len(migrated), count)
                    calls.extend(migrated)
                self.assertGreaterEqual(len(calls), minimum)
                for call in calls:
                    for nested in ast.walk(call):
                        if isinstance(nested, ast.Call):
                            self.assertIsInstance(nested.func, ast.Name)
                            self.assertIn(nested.func.id, ('round_money_product', 'round_to_2_decimals',
                                                          'normalize_stock_quantity'))
                    expression = ast.fix_missing_locations(ast.Expression(body=call))
                    actual = eval(compile(expression, '<synthetic-money-consumer>', 'eval'), self.env)
                    self.assertEqual(actual, 4.03, f'{path}:{call.lineno}')
                    checked += 1
        self.assertGreater(checked, 60)

    def test_bom_new_line_constructor_cost_uses_prepared_quantity(self):
        tree = ast.parse((ROOT / 'app/routes/bom.py').read_text(encoding='utf-8-sig'))
        route = next(node for node in ast.walk(tree)
                     if isinstance(node, ast.FunctionDef) and node.name == 'add_bom_item')
        constructors = [node for node in ast.walk(route) if isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name) and node.func.id == 'BOMItem']
        self.assertEqual(len(constructors), 1)
        fields = {keyword.arg: keyword.value for keyword in constructors[0].keywords}
        self.assertTrue({'quantity', 'unit_cost', 'total_cost'} <= fields.keys())
        # The actual constructor must store and price the same prepared new row;
        # using the raw 1.005 here would produce 3.52 instead of 3.54.
        self.env.update(quantity=1.005, unit_cost=3.5, prepared={'quantity': 1.01, 'unit_cost': 3.5})
        expression = ast.Expression(body=ast.Dict(
            keys=[ast.Constant(value=name) for name in ('quantity', 'unit_cost', 'total_cost')],
            values=[fields[name] for name in ('quantity', 'unit_cost', 'total_cost')]))
        actual = eval(compile(ast.fix_missing_locations(expression), '<synthetic-bom-constructor>', 'eval'), self.env)
        self.assertEqual(actual, {'quantity': 1.01, 'unit_cost': 3.5, 'total_cost': 3.54})
        self.assertEqual(self.env['round_money_product'](self.env['quantity'], self.env['unit_cost']), 3.52)


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(MoneyConsumerTests)
    if suite.countTestCases() != 2:
        raise SystemExit('synthetic test list must be explicit and nonempty')
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
