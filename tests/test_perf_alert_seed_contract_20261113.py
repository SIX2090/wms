"""Run actual seed/feature functions on a no-I/O model, not a WMS runtime."""
import ast
from contextlib import nullcontext
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def deny(*args, **kwargs):
    raise AssertionError('database, network and children forbidden in the seed model')


def function(path, name):
    tree = ast.parse((ROOT / path).read_text(encoding='utf-8-sig'))
    return next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)


class AlertSeedSourceContract(unittest.TestCase):
    def check_seed(self, material_count):
        settings = {}
        guard_calls = []

        class Query:
            def filter_by(self, **kwargs):
                return self

            def first(self):
                return None

            def count(self):
                return material_count

        class Row:
            query = Query()

            def __init__(self, **values):
                self.id = 1
                self.__dict__.update(values)

        app_module = ModuleType('app')
        for name in ('Material', 'MaterialCategory', 'StockTransaction', 'Supplier', 'Unit', 'User', 'Warehouse'):
            setattr(app_module, name, type(name, (Row,), {}))
        app_module.set_system_setting = lambda key, value: settings.__setitem__(key, value)
        runtime = ModuleType('perf_runtime')
        runtime.require_runtime = lambda: guard_calls.append(True)
        session = SimpleNamespace(execute=lambda statement: [], add=lambda row: None,
                                  add_all=lambda rows: None, flush=lambda: None, commit=lambda: None)
        db = SimpleNamespace(engine=SimpleNamespace(url='sqlite:///:memory:'), session=session, text=lambda sql: sql)
        app = SimpleNamespace(app_context=nullcontext, config={})
        env = dict(os=os, SEED_MATERIALS=300, app=app,
                   get_system_setting=lambda key, default='': settings.get(key, default))
        entry = ast.parse((ROOT / 'app/app.py').read_bytes())
        binding, = [n for n in entry.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                    and ast.unparse(n.value.func) == '_assemble_policy_setup']
        self.assertIn('inventory_alert_enabled', [target.id for target in binding.targets[0].elts])
        stage = function('app/assembly/policy_setup.py', '_assemble_policy_setup')
        self.assertEqual(ast.unparse(binding.targets[0]), ast.unparse(stage.body[-1].value))
        alert, = [n for n in stage.body if isinstance(n, ast.FunctionDef) and n.name == 'inventory_alert_enabled']
        inputs = binding.value.args[-1].body
        policy = ast.parse((ROOT / 'app/assembly/policy_setup.py').read_bytes())
        record, = [n for n in policy.body if isinstance(n, ast.ClassDef) and n.name == 'PolicySetupInputs']
        self.assertEqual([n.target.id for n in record.body if isinstance(n, ast.AnnAssign)],
                         [arg.id for arg in inputs.args])
        env['current'] = lambda: SimpleNamespace(
            app=app, get_system_setting=env['get_system_setting'],
            _inventory_alert_enabled=env['_inventory_alert_enabled'],
        )
        nodes = [function('scripts/perf_baseline.py', '_seed_database'),
                 function('app/core/settings.py', '_inventory_alert_enabled'), alert]
        with patch.dict(sys.modules, {'app': app_module, 'perf_runtime': runtime}), \
                patch.dict(os.environ, clear=False), patch.object(sqlite3, 'connect', deny), \
                patch.object(socket.socket, 'connect', deny), patch.object(socket.socket, 'bind', deny), \
                patch.object(socket, 'getaddrinfo', deny), patch.object(subprocess, 'Popen', deny):
            exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])),
                         '<actual-perf-seed-and-alert-guard>', 'exec'), env)
            self.assertFalse(env['inventory_alert_enabled']())
            env['_seed_database'](app, db)
            self.assertTrue(guard_calls, 'The actual runtime guard call must remain before seeding')
            self.assertTrue(env['inventory_alert_enabled'](),
                            'Actual /alert guard would redirect instead of measuring the alert page')
            self.assertEqual(settings, {'inventory_alert_enabled': '1'})

    def test_fresh_synthetic_seed_enables_actual_alert_guard(self):
        self.check_seed(0)

    def test_already_seeded_memory_still_enables_actual_alert_guard(self):
        self.check_seed(300)


if __name__ == '__main__':
    unittest.main()
