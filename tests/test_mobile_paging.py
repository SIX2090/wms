"""SQL and in-memory mobile reports follow the same bounds without losing totals."""
from unittest import TestCase

from sqlalchemy import Column, Integer, MetaData, Table, create_engine
from sqlalchemy.orm import Session

from services import mobile_paging


class MobilePaging(TestCase):
    def test_mobile_page_bounds(self):
        for page, size, expected in [
            (None, None, (1, 20)), (0, 0, (1, 20)), (-2, -3, (1, 1)),
            (3, 150, (3, 100)), (20, 4, (20, 4)),
        ]:
            self.assertEqual(mobile_paging.mobile_page_bounds(page, size, 20, 100), expected)

    def test_mobile_page_count(self):
        for total, expected in [(0, 0), (1, 1), (20, 1), (21, 2), (40, 2)]:
            self.assertEqual(mobile_paging.mobile_page_count(total, 20), expected)

    def test_mobile_query_page(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        rows = Table('sample', MetaData(), Column('id', Integer, primary_key=True))
        rows.create(engine)
        with Session(engine) as session:
            query = session.query(rows.c.id).order_by(rows.c.id)
            self.assertEqual(mobile_paging.mobile_query_page(query, 1, None, 2, 3),
                             dict(items=[], total=0, page=1, page_size=2, total_pages=0))
            session.execute(rows.insert(), [{'id': i} for i in range(7)])
            for page, size, expected_ids, pages in [
                (1, None, [0, 1], 4), (2, 20, [3, 4, 5], 3),
                (3, 3, [6], 3), (4, 3, [], 3),
            ]:
                result = mobile_paging.mobile_query_page(query, page, size, 2, 3)
                self.assertEqual([row.id for row in result.pop('items')], expected_ids)
                self.assertEqual(result, dict(total=7, page=page, page_size=2 if size is None else 3,
                                              total_pages=pages))
