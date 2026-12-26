"""Check the dependency gate on synthetic modules without executing their imports."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts import lint_architecture as gate


class ArchitectureImports(TestCase):
    def scan(self, path, source):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "app" / path
            target.parent.mkdir(parents=True)
            target.write_text(source, encoding="utf-8")
            with mock.patch.multiple(gate, ROOT=root, APP_DIR=root / "app"):
                return gate._check_dependency_direction()

    def test_package_and_relative_imports(self):
        for path, source, expected in [
            ("services/a.py", "from app.routes.sales import save as write", 0),
            ("services/a.py", "from app import routes as web", 0),
            ("routes/a.py", "def view():\n    from app import db", 1),
            ("routes/a.py", "from app import services", 1),
            ("routes/a.py", "import routes.sales as sales", 2),
            ("routes/a.py", "from routes import sales as s", 2),
            ("routes/a.py", "from .sales import register_sales, save", 2),
            ("routes/a.py", "from . import sales", 2),
            ("routes/nested/a.py", "from ..sales import save", 2),
            ("ai/agents/a.py", "from ...routes import sales", 3),
            ("models/a.py", "from .. import services", 4),
            ("models/a.py", "import app.services.sales as orders", 4),
        ]:
            with self.subTest(source=source):
                results = self.scan(path, source)
                self.assertEqual([len(v) for v in results], [int(i == expected) for i in range(5)])
                self.assertIn("a.py:", results[expected][0])

    def test_registration_and_unrelated_imports_are_allowed(self):
        for path, source in [
            ("routes/sales.py", "from .orders import register_orders as setup"),
            ("routes/sales.py", "from app.services import sales"),
            ("ai/agents/a.py", "from .routes import model"),
            ("services/sub/a.py", "from ..routes import internal"),
            ("services/a.py", "import routes_config"),
        ]:
            with self.subTest(source=source):
                self.assertFalse(any(self.scan(path, source)))
