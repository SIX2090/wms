"""Check oversized Python definitions by identity, including nested and async functions."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts import lint_architecture as gate


class ArchitectureSizeBudget(TestCase):
    def scan(self, source, limits=None):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            app = root / "app"
            app.mkdir()
            (app / "orders.py").write_text(source, encoding="utf-8")
            with mock.patch.multiple(gate, ROOT=root, APP_DIR=app):
                return gate._check_python_size(limits or {})

    def test_module_threshold_and_growth(self):
        self.assertEqual(self.scan("x = 1\n" * 1000), [])
        source = "x = 1\n" * 1001
        self.assertIn("app/orders.py", self.scan(source)[0])
        limits = {"app/orders.py": 1001}
        self.assertEqual(self.scan(source, limits), [])
        self.assertEqual(len(self.scan(source + "y = 2\n", limits)), 1)
        self.assertEqual(self.scan("x = 1\n" * 30, limits), [])

    def test_function_limits_do_not_transfer_to_another_name(self):
        code = "def load():\n" + "    pass\n" * 399
        self.assertEqual(self.scan(code), [])
        code += "    return 1\n"
        self.assertIn("app/orders.py:load", self.scan(code)[0])
        limits = {"app/orders.py:load": 401}
        self.assertEqual(self.scan(code, limits), [])
        self.assertEqual(len(self.scan(code.replace("load", "save"), limits)), 1)
        self.assertEqual(len(self.scan(code + "    pass\n", limits)), 1)

    def test_nested_async_cannot_hide_behind_outer_budget(self):
        code = "class Orders:\n    def register(self):\n        async def confirm():\n" + "            pass\n" * 400
        hits = self.scan(code, {"app/orders.py:Orders.register": 402})
        self.assertEqual(len(hits), 1)
        self.assertIn("app/orders.py:Orders.register.confirm", hits[0])

    def test_size_gate_is_active(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            app = root / "app"
            app.mkdir()
            (app / "orders.py").write_text("x = 1\n" * 1001, encoding="utf-8")
            with mock.patch.multiple(gate, ROOT=root, APP_DIR=app), \
                    mock.patch.object(gate, "_check_sqlite_pragma_order", return_value=[]), \
                    mock.patch.object(gate, "_check_upgrade_schema_models", return_value=[]), \
                    mock.patch.object(gate, "_check_templates_static_version", return_value=[]), \
                    mock.patch.object(gate, "_check_sheet_bare_nav_timeouts", return_value=[]):
                self.assertEqual(gate.main(["--full-gate"]), 1)
                (app / "orders.py").write_text("x = 1\n", encoding="utf-8")
                self.assertEqual(gate.main(["--full-gate"]), 0)
