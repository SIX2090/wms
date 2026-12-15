"""Warehouse selection and complete print ordering on synthetic SQLite."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

import sqlalchemy as sa
from sqlalchemy.orm import Session, declarative_base, relationship
from werkzeug.datastructures import MultiDict

APP = Path(__file__).resolve().parents[1] / 'app'


class StockFilterContracts(unittest.TestCase):
    def test_base_query(self):
        service = APP / 'services/stock_query_filters.py'
        path = service
        names = {'get_stock_query_filters', 'build_stock_material_query'}
        nodes = [n for n in ast.parse(path.read_text(encoding='utf8')).body
                 if isinstance(n, ast.FunctionDef) and n.name in names]
        self.assertEqual({n.name for n in nodes}, names)
        ns = dict(db=sa)
        exec(compile(ast.Module(nodes, []), 'stock-filter', 'exec'), ns)
        base = declarative_base()

        class Tag(base):
            __tablename__ = 'tag'
            id = sa.Column(sa.Integer, primary_key=True)

        class Material(base):
            __tablename__ = 'materials'
            id = sa.Column(sa.Integer, primary_key=True)
            code = sa.Column(sa.String)
            tag_id = sa.Column(sa.ForeignKey('tag.id'))
            unit = relationship(Tag)
            category = relationship(Tag, viewonly=True)
            supplier = relationship(Tag, viewonly=True)

        engine = sa.create_engine('sqlite:///:memory:')
        base.metadata.create_all(engine)
        deps = SimpleNamespace(Material=Material, Supplier=Tag, MaterialCategory=Tag, Unit=Tag,
                               inventory_alert_enabled=lambda: False, _alert_status_for=None)
        try:
            with Session(engine) as session:
                Material.query = session.query(Material)
                session.add_all(Material(id=i, code=f'M{i:03}') for i in range(1, 104))
                session.commit()
                filters = ns['get_stock_query_filters'](MultiDict({'sort': 'stock', 'order': 'desc'}),
                                                        inventory_alert_enabled=deps.inventory_alert_enabled)
                for winner in (1, 103):
                    query = ns['build_stock_material_query'](filters, {winner: 9, 51: -1},
                                                             models=deps, alert_status=None, category_clause=None)
                    ids = [m.id for m in query.all()]
                    pages = [m.id for i in range(0, 103, 20) for m in query.offset(i).limit(20)]
                    self.assertEqual(pages, ids)
                    self.assertEqual(len(set(ids)), 103)
                    self.assertEqual((ids[0], ids[-1]), (winner, 51))
                invalid = ns['get_stock_query_filters'](MultiDict({'order': 'bad', 'sort': 'bad'}),
                                                        inventory_alert_enabled=deps.inventory_alert_enabled)
                self.assertEqual((invalid['sort'], invalid['order']), ('code', 'asc'))
        finally:
            engine.dispose()


if __name__ == '__main__':
    unittest.main()
