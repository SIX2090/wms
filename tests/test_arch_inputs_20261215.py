"""Pure and extracted-view tests. No application import or database."""
import ast
from pathlib import Path
import sys
import unittest

from flask import Flask, abort, request

ROOT = Path(__file__).resolve().parents[1]


def _route(filename, name):
    tree = ast.parse((ROOT / filename).read_text(encoding='utf-8-sig'))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


class InputContracts(unittest.TestCase):
    def test_load_synthetic_test_app(self):
        source = (ROOT / 'scripts/verify_db_guard.py').read_text(encoding='utf8')
        fn = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)
                  and n.name == 'load_synthetic_test_app')
        calls = [n.value.func.id for n in fn.body if isinstance(n, ast.Expr)
                 and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name)]
        self.assertEqual(calls, ['require_synthetic_memory_database', 'require_isolated_test_runtime'])
        first_import = next(n for n in fn.body if isinstance(n, ast.Import) and n.names[0].name == 'app')
        self.assertLess(fn.body[3].lineno, first_import.lineno)

    def test_batch_documents_invalid_shape(self):
        flask = Flask(__name__)
        for name in ('batch_print_in_order', 'batch_export_in_order'):
            node = _route('app/routes/in_order.py', name)
            # Execute exactly the parsing prefix, before any database/model access.
            node.decorator_list = []
            node.body = [s for s in node.body if not isinstance(s, ast.ImportFrom) or s.module != 'app']
            stop = next(i for i, s in enumerate(node.body) if isinstance(s, ast.If)
                        and ast.unparse(s.test).startswith('len(ids) >'))
            node.body = node.body[:stop] + ast.parse('return ids').body
            ns = dict(request=request, api_error=lambda message: (message, 400))
            exec(compile(ast.Module([node], []), name, 'exec'), ns)
            for bad in ([1], {'ids': '12'}, {'ids': [1, False]}, {'ids': ['²']}, {'ids': []}):
                with flask.test_request_context(method='POST', json=bad):
                    self.assertEqual(ns[name]()[1], 400)
            with flask.test_request_context(method='POST', data={'ids': ['12', '3']}):
                self.assertEqual(ns[name](), [12, 3])

    def test_register_stock_query_routes(self):
        from flask_login import LoginManager, login_required
        node = _route('app/routes/stock_query.py', 'register_stock_query_routes')
        ns = dict(login_required=login_required)
        exec(compile(ast.Module([node], []), 'stock-query', 'exec'), ns)
        app = Flask(__name__)
        LoginManager(app).user_loader(lambda uid: None)
        ns[node.name](app)
        urls = {r.endpoint: r.rule for r in app.url_map.iter_rules()}
        self.assertEqual(urls['stock_query'], '/stock_query')
        self.assertEqual(urls['stock_query_print_not_implemented'], '/stock_query/print')
        self.assertEqual(app.test_client().get('/stock_query').status_code, 401)

    def test_register_in_order_routes(self):
        registration = _route('app/routes/in_order.py', 'register_in_order_routes')
        views = {n.name: list(map(ast.unparse, n.decorator_list)) for n in registration.body
                 if isinstance(n, ast.FunctionDef)}
        for name, path in [('add_in_order', '/in_order/add'), ('complete_in_order', '/in_order/<int:id>/complete'),
                           ('batch_print_in_order', '/in_order/batch_print'),
                           ('batch_export_in_order', '/in_order/batch_export')]:
            self.assertEqual(views[name][:3], [f"app.route('{path}', methods=['POST'])",
                                                "require_role('warehouse')", 'login_required'])
        self.assertIn('web_document_idempotent', views['add_in_order'])

    def test_debug_in_order(self):
        node = _route('app/routes/in_order.py', 'debug_in_order')
        self.assertEqual([ast.unparse(d) for d in node.decorator_list],
                         ["app.route('/debug/in_order/<order_no>')", 'login_required'])
        app = Flask(__name__)
        from flask_login import LoginManager
        manager = LoginManager(app)
        manager.user_loader(lambda uid: None)
        from flask_login import login_required
        exec(compile(ast.Module([node], []), 'debug', 'exec'),
             dict(app=app, login_required=login_required, abort=abort))
        with app.test_client() as client:
            self.assertEqual(client.get('/debug/in_order/IN01').status_code, 401)
            from flask_login import UserMixin
            manager.request_loader(lambda req: UserMixin())
            self.assertEqual(client.get('/debug/in_order/IN01').status_code, 404)

    def test_material_query(self):
        from services.lookup_input import MaterialSearch, MaterialInfo, MaterialList
        from pydantic import ValidationError
        for key in ('kw', 'keyword', 'code', 'q'):
            self.assertEqual(getattr(MaterialSearch(**{key: 'A'}), key), 'A')
            with self.assertRaises(ValidationError):
                MaterialSearch(**{key: 'A\x00B'})
        self.assertEqual(MaterialSearch(warehouse_id='2').warehouse_id, '2')
        self.assertEqual(MaterialInfo(id='').id, '')
        self.assertEqual(MaterialList().include_inactive, '')
        with self.assertRaises(ValidationError):
            MaterialInfo(check_id='1' * 30)


if __name__ == '__main__':
    sys.path.insert(0, str(ROOT / 'app'))
    unittest.main()
