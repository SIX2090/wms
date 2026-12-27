"""AI-R12 / AI-R13. Version transitions and competing writers on a synthetic database."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Barrier, Event

import pytest
from sqlalchemy import event

import app as w
from ai.agents.budget_control import BudgetConfig, acquire_concurrency_lock
from ai.knowledge_lifecycle import KnowledgeVersion, publish_knowledge_version, rollback_knowledge_version
from ai.ops.agent_run_store import _ai_bc_acquire_lock
from models.ai import AIAgentRunLock
from tests.test_native_request_concurrent import file_case


@pytest.mark.parametrize('action', ['publish', 'rollback'])
def test_knowledge_transition_stops_on_failure(file_case, action):
    from ai.knowledge_store import _ai_kv_to_dataclass, _ai_kv_update_status
    from models.ai import AIKnowledgeVersion
    with w.app.app_context():
        ids = []
        for n, state in enumerate(['published', 'draft'], 1):
            row = AIKnowledgeVersion(knowledge_key='isolated', version=n, status=state, title='synthetic',
                                     summary='x', content='x', rule='x')
            w.db.session.add(row)
            w.db.session.flush()
            ids.append(row.id)
        w.db.session.commit()
        old, new = [_ai_kv_to_dataclass(w.db.session.get(AIKnowledgeVersion, i)) for i in ids]
        attempts = []

        def transition(*args):
            attempts.append(args[0])
            if args[0] == old.id:
                raise RuntimeError('private-diagnostic')
            return _ai_kv_update_status(*args)

        now = datetime.now()
        if action == 'publish':
            result = publish_knowledge_version(new, published_by=1, published_at=now,
                                               update_status=transition, query_published_by_key=lambda _: old)
        else:
            result = rollback_knowledge_version(new, current_published=old, rolled_back_by=1,
                                                rolled_back_at=now, update_status=transition)
        w.db.session.remove()
        published = [v.id for v in AIKnowledgeVersion.query.filter_by(status='published')]
        assert (result.success, attempts, published) == (False, [old.id], [old.id])
        assert 'private-diagnostic' not in result.reason


def test_knowledge_lookup_failure_cannot_proceed():
    now = datetime.now().isoformat()
    draft = KnowledgeVersion(2, 'isolated', 2, 'title', '', '', '', '', '', (), 'manual',
                             'draft', (), None, None, now, now, None)
    attempts = []

    def failed(key):
        raise LookupError('private-diagnostic')

    def update(*args):
        attempts.append(args)
        return replace(draft, status='published')

    result = publish_knowledge_version(draft, published_by=1, published_at=now,
                                       update_status=update, query_published_by_key=failed)
    assert not result.success and not attempts and 'private-diagnostic' not in result.reason


@pytest.mark.parametrize('fault', ['no-writer', 'query', 'write'])
def test_acquire_concurrency_lock(fault):
    attempts = []

    def lookup(key):
        if fault == 'query':
            raise RuntimeError('private-diagnostic')

    def write(key, run_id, until):
        attempts.append(key)
        if fault == 'write':
            raise RuntimeError('private-diagnostic')
        return True

    ok, lock, reason = acquire_concurrency_lock(BudgetConfig(concurrency_key='job'), 'run',
        query_fn=lookup, acquire_fn=None if fault == 'no-writer' else write)
    assert not ok and lock is None and 'private-diagnostic' not in reason
    assert attempts == (['job'] if fault == 'write' else [])


def test_agent_lock_two_connections_same_key(file_case):
    with w.app.app_context():
        engine = w.db.engine
    start, other_insert = Barrier(2), Event()
    inserts = []

    def pause_first(conn, cursor, statement, params, context, many):
        if statement.lower().startswith('insert into ai_agent_run_lock'):
            inserts.append(id(conn))
            if len(inserts) == 1:
                other_insert.wait(2)
            else:
                other_insert.set()

    def attempt(actor):
        with w.app.app_context():
            conn = w.db.session.connection().connection.driver_connection
            start.wait(timeout=15)
            until = (datetime.now() + timedelta(minutes=5)).isoformat()
            return id(conn), _ai_bc_acquire_lock('same-key', actor, until)

    event.listen(engine, 'before_cursor_execute', pause_first)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ('first', 'second')))
    finally:
        event.remove(engine, 'before_cursor_execute', pause_first)
    assert len({identity for identity, _ in results}) == 2
    with w.app.app_context():
        holders = AIAgentRunLock.query.filter_by(concurrency_key='same-key', status='held').all()
        assert sum(ok for _, ok in results) == len(holders) == 1
        assert holders[0].holder_run_id == ('first' if results[0][1] else 'second')
