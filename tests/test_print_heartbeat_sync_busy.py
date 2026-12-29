"""BUG-2026-12-29-402 真实双连接写锁覆盖心跳同步查询及提交。"""
from contextlib import closing
import logging
import secrets
import sqlite3

import pytest
from sqlalchemy import event

import app as w
import local_print_agent as agent
from models import PrintDevice, PrintWorkstation
from routes.print_queue import hash_access_token
from tests.test_native_request_concurrent import unseeded_file_case


@pytest.mark.parametrize('channel', ['builtin', 'api'])
def test_heartbeat_printer_sync_busy(unseeded_file_case, channel, monkeypatch, caplog):
    engine, path = unseeded_file_case
    synthetic = secrets.token_urlsafe(24)
    printers = [{'system_name': 'N4-SIM', 'status': 'ready', 'is_default': True}]
    monkeypatch.setattr(agent, 'enumerate_local_printers', lambda: printers)
    with w.app.app_context():
        w.db.session.add(PrintWorkstation(code=agent.BUILTIN_WS_CODE, device_id='synthetic',
                                          name='隔离模拟站', auth_token=hash_access_token(synthetic)))
        w.db.session.commit()

    def short_wait(conn, record):
        conn.execute('PRAGMA busy_timeout=100')

    event.listen(engine, 'connect', short_wait)
    client = w.app.test_client()
    endpoint = '/print_queue/api/v1/heartbeat'
    state = {}

    def beat(expected):
        if channel == 'builtin':
            with w.app.app_context():
                assert agent._heartbeat(state) is expected
        else:
            r = client.post(endpoint, json={'printers': printers},
                            headers={'Authorization': 'Bearer ' + synthetic})
            assert r.status_code == (200 if expected else 500)
            assert r.is_json and r.json['status'] == ('success' if expected else 'error')
            if not expected:
                assert r.json['msg'] == '心跳处理失败，请稍后重试'

    try:
        if channel == 'api':
            assert client.post(endpoint, json={'printers': printers}).status_code == 401
        with caplog.at_level(logging.WARNING), closing(sqlite3.connect(path)) as locker:
            locker.execute('BEGIN IMMEDIATE')
            for _ in range(3):
                beat(False)
            if channel == 'builtin':
                assert sum('心跳写库被占用' in r.message for r in caplog.records) == 1
            locker.rollback()
        with w.app.app_context():
            assert PrintWorkstation.query.one().last_heartbeat is None
            assert PrintDevice.query.count() == 0
        beat(True)
        assert not state.get('lock_warned')
        with w.app.app_context():
            assert PrintWorkstation.query.one().last_heartbeat is not None
            assert PrintDevice.query.one().system_name == 'N4-SIM'
    finally:
        event.remove(engine, 'connect', short_wait)
