# -*- coding: utf-8 -*-
"""请求 IP 解析与操作日志审计底座（零 app / 零 routes 依赖）。

从 app/app.py 抽离通用请求 IP（可信代理链）解析与操作日志写入能力，
供服务层与路由层统一复用，消除服务对 app.py 的反向导入。
app/app.py 原位保留薄重导出别名以 100% 兼容历史调用方与测试。
"""
from __future__ import annotations

import ipaddress

from flask import current_app, request
from flask_login import current_user

from db import db
from models import LoginLog, OperationLog


def _resolve_bearer_user_silent():
    """静默尝试解析 Bearer 令牌用户（用于无 Session 场景的操作审计回退）。"""
    try:
        from core.auth import get_bearer_user
        return get_bearer_user()
    except Exception:
        return None


def get_request_ip():
    """Resolve XFF from the trusted peer toward the first untrusted hop."""
    remote_addr = request.remote_addr or ''
    if '%' in remote_addr:
        return remote_addr
    try:
        remote_ip = ipaddress.ip_address(remote_addr)
    except ValueError:
        return remote_addr
    trusted = set()
    for configured_ip in current_app.config.get('TRUSTED_PROXIES', []) or []:
        try:
            configured_ip = configured_ip.strip()
            if '%' not in configured_ip:
                trusted.add(ipaddress.ip_address(configured_ip))
        except (AttributeError, ValueError):
            continue
    if remote_ip not in trusted:
        return remote_addr
    forwarded_for = request.headers.get('X-Forwarded-For', '')
    if not forwarded_for:
        return remote_addr
    try:
        parts = [part.strip() for part in forwarded_for.split(',')]
        if any('%' in part for part in parts):
            return remote_addr
        chain = [ipaddress.ip_address(part) for part in parts]
    except ValueError:
        return remote_addr
    # 按追加顺序从最近的代理开始；遇到第一个不可信地址即停止。
    candidate = remote_ip
    for hop in reversed(chain):
        if candidate not in trusted:
            break
        candidate = hop
    return str(candidate)


def log_operation(operation_type, operation_content, target_type=None, target_id=None, *, occurred_at=None, commit=True):
    """Write an operation log record (AUD-037: supports Bearer token actor fallback)."""
    try:
        actor = None
        if current_user and current_user.is_authenticated:
            actor = current_user
        else:
            resolver = globals().get('_resolve_bearer_user_silent')
            if callable(resolver):
                actor = resolver()
        if actor is None:
            return

        log = OperationLog(
            user_id=actor.id,
            operation_type=operation_type or '其他操作',
            operation_content=operation_content or '',
            target_type=target_type,
            target_id=target_id,
            ip_address=get_request_ip() if request else None
        )
        if occurred_at is not None:
            log.created_at = occurred_at
        db.session.add(log)
        if not commit:
            return
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            target_app = globals().get('current_app') or globals().get('app')
            if target_app is not None and hasattr(target_app, 'logger'):
                try:
                    target_app.logger.error(f'数据库操作失败: {e}')
                except Exception:
                    pass
    except Exception as e:
        if not commit:
            raise
        db.session.rollback()
        target_app = globals().get('current_app') or globals().get('app')
        if target_app is not None and hasattr(target_app, 'logger'):
            try:
                target_app.logger.error(f'log_operation failed: {e}')
            except Exception:
                pass


__all__ = [
    '_resolve_bearer_user_silent',
    'get_request_ip',
    'log_operation',
]


def _add_login_log(status, username, user=None, fail_reason=None, *, session, request_ip):
    session.add(LoginLog(
        user_id=user.id if user else None,
        username=username,
        login_ip=request_ip(),
        user_agent=request.headers.get('User-Agent', '')[:500],
        status=status,
        fail_reason=fail_reason
    ))
