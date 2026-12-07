#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""进程内滑动窗口限流器（F2.2 / S3：登录失败单 IP 全局限流）。

设计取舍：
- **进程内**：WMS 以单进程多线程（waitress）运行，进程内计数足够；不引入 Redis 等
  新依赖做跨进程共享。
- **滑动窗口**：用 deque 保存窗口内事件时间戳，天然过期，避免固定窗口的边界突发。
- **标准库**：仅 threading + time + collections。
"""
from __future__ import annotations

import threading
import time
from collections import deque

_LOCK = threading.Lock()
_BUCKETS: "dict[str, deque]" = {}
_MAX_BUCKETS = 10000

CRASH_REPORT_WINDOW_SECONDS = 60
_CRASH_REPORT_IP_LIMIT = 10
_CRASH_REPORT_TOTAL_LIMIT = 60
_CRASH_REPORTS: deque[tuple[float, str]] = deque()


def _prune(bucket: deque, cutoff: float) -> None:
    """丢弃窗口外（<= cutoff）的时间戳。"""
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()


def _evict_if_oversized(cutoff: float) -> None:
    """AUD-031：回收空桶与过期桶，并在键数超上限时淘汰最老键，防止内存无限增长。"""
    if len(_BUCKETS) <= _MAX_BUCKETS:
        return
    expired_keys = []
    for k, b in list(_BUCKETS.items()):
        _prune(b, cutoff)
        if not b:
            expired_keys.append(k)
    for k in expired_keys:
        _BUCKETS.pop(k, None)
    if len(_BUCKETS) > _MAX_BUCKETS:
        # 按最新时间戳升序淘汰最旧桶，回落至上限 80%
        target_remove = len(_BUCKETS) - int(_MAX_BUCKETS * 0.8)
        oldest = sorted(_BUCKETS.items(), key=lambda kv: kv[1][-1] if kv[1] else 0.0)[:target_remove]
        for k, _ in oldest:
            _BUCKETS.pop(k, None)


def is_rate_limited(key: str, limit: int, window_seconds: float, now: float | None = None) -> bool:
    """当前窗口内该 key 的事件数是否已达上限（只读，不记录）。"""
    if limit <= 0:
        return False
    ts = time.monotonic() if now is None else now
    with _LOCK:
        bucket = _BUCKETS.get(key)
        if not bucket:
            return False
        _prune(bucket, ts - window_seconds)
        if not bucket:
            _BUCKETS.pop(key, None)
            return False
        return len(bucket) >= limit


def record_failure(key: str, window_seconds: float, now: float | None = None) -> int:
    """记录一次事件，返回窗口内累计事件数。"""
    ts = time.monotonic() if now is None else now
    cutoff = ts - window_seconds
    with _LOCK:
        bucket = _BUCKETS.get(key)
        if bucket is None:
            # AUD-031：内联回收空桶与超限淘汰（兼容 AST 独立函数抽取沙箱）
            max_buckets = globals().get('_MAX_BUCKETS', 10000)
            if len(_BUCKETS) >= max_buckets:
                for k, b in list(_BUCKETS.items()):
                    _prune(b, cutoff)
                    if not b:
                        _BUCKETS.pop(k, None)
                if len(_BUCKETS) >= max_buckets:
                    target_remove = len(_BUCKETS) - int(max_buckets * 0.8)
                    oldest = sorted(_BUCKETS.items(), key=lambda kv: kv[1][-1] if kv[1] else 0.0)[:target_remove]
                    for k, _ in oldest:
                        _BUCKETS.pop(k, None)
            bucket = deque()
            _BUCKETS[key] = bucket
        _prune(bucket, cutoff)
        bucket.append(ts)
        return len(bucket)


def allow_crash_report(client_ip: str, now: float | None = None) -> bool:
    """Reserve one slot atomically across the client and process quotas."""
    with _LOCK:
        ts = time.monotonic() if now is None else now
        cutoff = ts - CRASH_REPORT_WINDOW_SECONDS
        while _CRASH_REPORTS and _CRASH_REPORTS[0][0] <= cutoff:
            _CRASH_REPORTS.popleft()
        if len(_CRASH_REPORTS) >= _CRASH_REPORT_TOTAL_LIMIT:
            return False
        if sum(ip == client_ip for _, ip in _CRASH_REPORTS) >= _CRASH_REPORT_IP_LIMIT:
            return False
        _CRASH_REPORTS.append((ts, client_ip))
        return True


def reset(key: str | None = None) -> None:
    """清空限流状态（测试 / 运维用）。"""
    with _LOCK:
        if key is None:
            _BUCKETS.clear()
            _CRASH_REPORTS.clear()
        else:
            _BUCKETS.pop(key, None)
