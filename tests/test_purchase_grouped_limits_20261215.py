"""Exercise the real purchase validator and return aggregation inside BEGIN IMMEDIATE."""
import ast
from decimal import Decimal, ROUND_HALF_UP
import math
from pathlib import Path
import statistics
import sys
from time import perf_counter
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.orm import Session, declarative_base

ROOT = Path(__file__).resolve().parents[1] / 'app'
Base = declarative_base()


class Receipt(Base):
    __tablename__ = 'incoming'
    id = sa.Column(sa.Integer, primary_key=True)
    in_order_id = sa.Column(sa.Integer)
    source_purchase_order_item_id = sa.Column(sa.Integer, index=True)
    quantity = sa.Column(sa.Float)


class Return(Base):
    __tablename__ = 'outgoing'
    id = sa.Column(sa.Integer, primary_key=True)
    status = sa.Column(sa.String)
    business_type = sa.Column(sa.String)
    purchase_return_disposition = sa.Column(sa.String)


class ReturnLine(Base):
    __tablename__ = 'outgoing_line'
    id = sa.Column(sa.Integer, primary_key=True)
    out_order_id = sa.Column(sa.Integer)
    source_in_order_item_id = sa.Column(sa.Integer)
    quantity = sa.Column(sa.Float)


def _extract(file, name):
    fn = next(n for n in ast.parse((ROOT / file).read_text(encoding='utf8')).body
              if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = dict(math=math, Decimal=Decimal, ROUND_HALF_UP=ROUND_HALF_UP)
    exec(compile(ast.Module([fn], []), file, 'exec'), ns)
    return ns[name]


def _run(count, *, repeat=1, strict=True, qty=2, linked=8, received=0, disposition=None,
         duplicate=False, no_source=False):
    engine = sa.create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    check = _extract('services/in_order_completion.py', 'check_purchase_over_receive_for_order')
    totals = _extract('services/purchase_fulfillment.py', 'purchase_return_disposition_totals')
    rounding = _extract('utils.py', 'round_to_2_decimals')
    order = Obj(id=2, items=[])
    rows = []
    for i in range(count, 0, -1):
        source = Obj(quantity=10, received_quantity=received)
        item = Obj(source_purchase_order_item_id=i, source_purchase_order_item=source,
                   material=Obj(code=f'M{i}'), quantity=qty)
        if no_source:
            item.source_purchase_order_item_id = None
        order.items.append(item)
        if duplicate:
            order.items.append(item)
        rows.extend([Receipt(id=i, source_purchase_order_item_id=i, in_order_id=1, quantity=linked),
                     Receipt(id=i+count, source_purchase_order_item_id=i, in_order_id=2, quantity=qty)])
    if disposition:
        rows.extend([Return(id=4, status='completed', business_type='采购退货出库',
                            purchase_return_disposition=disposition),
                     ReturnLine(id=1, out_order_id=4, source_in_order_item_id=1, quantity=2)])
    statements, times = [], []
    try:
        with Session(engine) as session:
            session.add_all(rows)
            session.commit()
            sa.event.listen(engine, 'before_cursor_execute',
                            lambda conn, cur, sql, *args: statements.append(sql))
            w = Obj(InOrderItem=Receipt, OutOrder=Return, OutOrderItem=ReturnLine,
                    db=Obj(session=session, func=sa.func), STOCK_COMPARE_EPSILON=1e-6,
                    round_to_2_decimals=rounding, should_block_purchase_over_receive=lambda: strict)
            totals.__globals__.update(vars(w))
            modules = {'models': w, 'db': w, 'utils': w,
                       'services.purchase_fulfillment': Obj(purchase_return_disposition_totals=totals,
                                                            should_block_purchase_over_receive=w.should_block_purchase_over_receive)}
            with patch.dict(sys.modules, modules):
                for _ in range(repeat):
                    statements.clear()
                    session.execute(sa.text('BEGIN IMMEDIATE'))
                    start = perf_counter()
                    result = check(order)
                    session.rollback()
                    times.append((perf_counter() - start) * 1000)
        selects = sum(s.startswith('SELECT') for s in statements)
        return result, selects, round(statistics.median(times), 3), round(sorted(times)[math.ceil(.95*repeat)-1], 3)
    finally:
        engine.dispose()


class PurchaseLimits(unittest.TestCase):
    def test_grouped_limit(self):
        for count in (1, 10, 100, 401):
            result, selects, _, _ = _run(count)
            self.assertEqual(result, (True, None))
            self.assertLessEqual(selects, 2 * math.ceil(count / 400))

    def test_reserved_and_replacements(self):
        self.assertEqual(_run(1, no_source=True)[:2], ((True, None), 0))
        self.assertEqual(_run(1, strict=False, qty=12)[:2], ((True, None), 0))
        self.assertEqual(_run(1, duplicate=True, qty=1)[0], (True, None))
        self.assertFalse(_run(1, duplicate=True, qty=1.005)[0][0])
        self.assertTrue(_run(1, linked=None)[0][0])
        self.assertFalse(_run(1, received=11)[0][0])
        self.assertTrue(_run(1, linked=10, disposition='replace')[0][0])
        self.assertFalse(_run(1, linked=10, disposition='terminate')[0][0])
        self.assertIn('M3 ', _run(3, qty=3)[0][1])


if __name__ == '__main__':
    if '--benchmark' in sys.argv:
        for size in (1, 10, 100, 401):
            print(size, _run(size, repeat=21))
        print('same source', _run(1, duplicate=True, qty=1, repeat=21))
    else:
        unittest.main()
