"""BUG-2026-12-26-017 无 Flask 上下文时保留 AI 只读回调的异常降级。"""
import logging
from unittest import TestCase

import pytest
from flask import has_app_context

import app as w


@pytest.mark.parametrize('lookup,args,expected,warning', [
    (w._ai_kv_query_all_versions, (), [], '查询知识版本异常'),
    (w._ai_kv_query_published, (), [], '查询已发布知识异常'),
    (w._ai_kv_query_published_by_key, ('key',), None, '按 key 查询已发布知识异常'),
    (w._ai_kv_query_versions_by_key, ('key',), [], '按 key 查询知识版本异常'),
    (w._ai_ff_query_feedback_records, (), [], '查询字段反馈记录异常'),
    (w._ai_bc_query_lock, ('key',), None, '查询并发锁异常'),
    (w._ai_bc_query_retry_records, ('run',), [], '查询重试记录异常'),
    (w._ai_bc_query_human_confirmation, ('run',), None, '查询人工确认请求异常'),
    (w._ai_dr_query_expired, ('tasks', '2026-01-01T00:00:00'), [], '查询过期记录异常'),
    (w._ai_dr_query_logs, (), [], '查询清理日志异常'),
])
def test_read_callbacks_log_without_app_context(lookup, args, expected, warning):
    assert not has_app_context()
    with TestCase().assertLogs('app', level=logging.WARNING) as captured:
        assert lookup(*args) == expected
    assert any(warning in record.getMessage() for record in captured.records)
    assert not has_app_context()
