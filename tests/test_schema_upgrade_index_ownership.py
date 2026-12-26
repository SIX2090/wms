"""BUG-2026-12-26-011: SQLite index names share a namespace across tables."""
from contextlib import closing
import sqlite3

import pytest
from sqlalchemy import Column, Index, Integer, MetaData, Table, UniqueConstraint

from schema_upgrade import apply_schema_upgrade, plan_schema_upgrade


@pytest.mark.parametrize('scenario', ['new_table', 'new_column', 'existing_table', 'planned',
                                      'occupied_table', 'occupied_view', 'planned_table'])
def test_reserve_schema_name(scenario):
    metadata = MetaData()
    if scenario == 'planned':
        first = Table('first', metadata, Column('id', Integer))
        Index('IX_SHARED', first.c.id)
    if scenario == 'planned_table':
        Table('IX_SHARED', metadata, Column('id', Integer))
    target = Table('target', metadata, Column('id', Integer))
    if scenario == 'new_column':
        target.append_column(Column('added', Integer))
        target.append_constraint(UniqueConstraint('added', name='ix_shared'))
    else:
        Index('ix_shared', target.c.id)

    with closing(sqlite3.connect(':memory:')) as db:
        if scenario in ('new_column', 'existing_table'):
            db.execute('CREATE TABLE target(id INTEGER)')
        owner = 'first'
        if scenario == 'occupied_table':
            db.execute('CREATE TABLE IX_SHARED(id INTEGER)')
            owner = 'IX_SHARED'
        elif scenario == 'occupied_view':
            db.execute('CREATE VIEW IX_SHARED AS SELECT 1')
            owner = 'IX_SHARED'
        elif scenario == 'planned_table':
            owner = 'IX_SHARED'
        elif scenario != 'planned':
            db.execute('CREATE TABLE first(id INTEGER)')
            db.execute('CREATE INDEX ix_shared ON first(id)' if scenario == 'new_table'
                       else 'CREATE INDEX IX_SHARED ON first(id)')
        before = list(db.iterdump())
        plan = plan_schema_upgrade(db, metadata)
        assert any('ix_shared' in why and owner in why for why in plan['blocked'])
        assert list(db.iterdump()) == before
        with pytest.raises(ValueError, match='ix_shared'):
            apply_schema_upgrade(db, metadata)
        assert list(db.iterdump()) == before


def test_new_table_name_colliding_with_existing_index_is_blocked():
    metadata = MetaData()
    Table('target', metadata, Column('id', Integer))
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('CREATE TABLE other(id INTEGER)')
        db.execute('CREATE INDEX TARGET ON other(id)')
        plan = plan_schema_upgrade(db, metadata)
        assert any('target' in why and 'other' in why for why in plan['blocked'])
        with pytest.raises(ValueError, match='target'):
            apply_schema_upgrade(db, metadata)


def test_upgrade_repeated_column_names_are_legal_with_distinct_indexes():
    metadata = MetaData()
    for name in ('first', 'target'):
        table = Table(name, metadata, Column('id', Integer))
        Index('ix_' + name, table.c.id)
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('CREATE TABLE first(id INTEGER)')
        assert apply_schema_upgrade(db, metadata) == 3
        assert sorted(db.execute("SELECT name, tbl_name FROM sqlite_master WHERE type='index'")) == [
            ('ix_first', 'first'), ('ix_target', 'target')]
        assert plan_schema_upgrade(db, metadata) == {'statements': [], 'blocked': []}
