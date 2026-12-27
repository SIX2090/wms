#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 通用鉴权、访问令牌与重定向安全辅助底座（零 app / routes 反向依赖）。
#
# 约束：
# - 绝不导入 app 或 routes；仅依赖标准库、flask、flask_login、db、models 与 session_csrf。
# - 提供可注入 bearer_user_resolver 的装饰器工厂（make_*），默认直连本模块 get_bearer_user，
#   同时允许 app.py 薄绑定其命名空间以 100% 兼容历史 monkeypatch 测试。
from __future__ import annotations

from datetime import datetime, timedelta
from functools import wraps
import hashlib
import os
from urllib.parse import urljoin, urlparse

from flask import flash, jsonify, redirect, request, url_for
from flask_login import current_user

from db import db

# Bearer Token 续期与 last_used_at 刷新策略（BUG-2026-08-13-005）：
# - LAST_USED_FLUSH_SECONDS：last_used_at 最多每 5 分钟写一次
# - RENEW_THRESHOLD_SECONDS：仅当剩余有效期 < 1 天才顺延 7 天
# - TOKEN_TTL_DAYS：每次续期固定 7 天
LAST_USED_FLUSH_SECONDS = 300
RENEW_THRESHOLD_SECONDS = 24 * 3600
TOKEN_TTL_DAYS = 7

# ==================== 访问令牌哈希存储（BUG-2026-09-19-004） ====================
TOKEN_HASH_PREFIX = 'sha256:'


def hash_access_token(plaintext):
    """访问令牌 -> 数据库存储形式（sha256 哈希，带前缀标识）。"""
    return TOKEN_HASH_PREFIX + hashlib.sha256(plaintext.encode('utf-8')).hexdigest()


def is_hashed_access_token(stored):
    """数据库存储值是否已是哈希格式（区分存量明文行）。"""
    return isinstance(stored, str) and stored.startswith(TOKEN_HASH_PREFIX)


def wants_json_error_response():
    """判断当前请求是否期望 JSON 格式错误响应（API / AJAX / JSON 请求体）。"""
    if (request.path.startswith('/api/')
            or request.path.startswith('/mobile/api/')
            or request.path.startswith('/report/api/')):
        return True
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return True
    if request.is_json:
        return True
    accept = request.headers.get('Accept', '') or ''
    if 'application/json' in accept and 'text/html' not in accept:
        return True
    return False


def get_next_target():
    if request.query_string:
        return f'{request.path}?{request.query_string.decode("utf-8")}'
    return request.path


def is_safe_redirect_target(target):
    if not target:
        return False

    ref_url = urlparse(request.host_url)
    test_url = urlparse(urljoin(request.host_url, target))

    if test_url.scheme not in {'http', 'https'}:
        return False
    if test_url.netloc != ref_url.netloc:
        return False
    if test_url.path in {url_for('login'), url_for('logout')}:
        return False
    return True


def resolve_redirect_target(target, default_endpoint='index'):
    if is_safe_redirect_target(target):
        return target
    return url_for(default_endpoint)


def get_bearer_user():
    """解析请求头中的 Bearer Token，校验有效性与账号状态，并按策略升级旧明文令牌与续期。"""
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None
    token_value = auth.split(' ', 1)[1].strip()
    if not token_value:
        return None
    from models import ApiToken

    token = ApiToken.query.filter_by(token=hash_access_token(token_value), revoked=False).first()
    token_migrated = False
    if not token:
        legacy = ApiToken.query.filter_by(token=token_value, revoked=False).first()
        if legacy:
            token = legacy
            token_migrated = True
    if not token or token.expires_at < datetime.now():
        return None
    user = token.user
    # B4: reject before migration/last-used renewal; password events revoke in their own transaction.
    if not user or not user.is_active or getattr(user, 'must_change_password', False):
        return None
    if token_migrated:
        token.token = hash_access_token(token_value)
    now = datetime.now()
    need_flush_last_used = (
        token.last_used_at is None
        or (now - token.last_used_at).total_seconds() >= LAST_USED_FLUSH_SECONDS
    )
    need_renew = (token.expires_at - now).total_seconds() < RENEW_THRESHOLD_SECONDS
    if token_migrated or need_flush_last_used or need_renew:
        try:
            if need_flush_last_used:
                token.last_used_at = now
            if need_renew:
                token.expires_at = now + timedelta(days=TOKEN_TTL_DAYS)
            db.session.commit()
        except Exception:
            db.session.rollback()
    return token.user if token.user and token.user.is_active and not getattr(token.user, 'must_change_password', False) else None


def make_api_required(bearer_user_resolver=None):
    """构造 Bearer 认证装饰器，默认使用本模块 get_bearer_user。"""
    resolver = bearer_user_resolver or get_bearer_user

    # no-test:reason=装饰器返回函数，由 api_required / make_api_required 专项测试覆盖
    def decorator(f):
        # no-test:reason=装饰器内部包装函数，由外层单测覆盖
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user = resolver()
            if not user:
                return jsonify({'status': 'error', 'msg': 'Bearer Token 无效或已过期'}), 401
            return f(user, *args, **kwargs)
        return decorated_function

    return decorator


def make_api_role_required(bearer_user_resolver=None):
    """构造按业务角色校验的 Bearer 认证装饰器工厂。"""
    resolver = bearer_user_resolver or get_bearer_user

    # no-test:reason=装饰器工厂内部函数，由 make_api_role_required 测试覆盖
    def factory(*roles):
        allowed = set(roles or ())

        # no-test:reason=装饰器内部函数，由外层单测覆盖
        def decorator(f):
            # no-test:reason=装饰器内部包装函数，由外层单测覆盖
            @wraps(f)
            def decorated_function(*args, **kwargs):
                user = resolver()
                if not user:
                    return jsonify({'status': 'error', 'msg': 'Bearer Token 无效或已过期'}), 401
                if user.role != 'admin' and user.role not in allowed:
                    return jsonify({'status': 'error', 'msg': '当前账号没有权限执行该操作'}), 403
                return f(user, *args, **kwargs)
            return decorated_function
        return decorator

    return factory


def make_web_or_api_required(bearer_user_resolver=None):
    """构造 Web 会话或 Bearer 双通道认证装饰器（会话写请求同步做 CSRF 校验）。"""
    resolver = bearer_user_resolver or get_bearer_user

    # no-test:reason=装饰器返回函数，由 make_web_or_api_required 测试覆盖
    def decorator(f):
        # no-test:reason=装饰器内部包装函数，由外层单测覆盖
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if current_user.is_authenticated:
                from session_csrf import validate_session_write
                error = validate_session_write()
                if error is not None:
                    return error
                return f(*args, **kwargs)
            if resolver():
                return f(*args, **kwargs)
            return jsonify({'status': 'error', 'success': False, 'msg': '未登录或 Bearer Token 无效'}), 401
        return decorated_function

    return decorator


def make_web_or_api_role_required(bearer_user_resolver=None):
    """构造按角色校验的 Web 会话或 Bearer 双通道认证装饰器工厂。"""
    resolver = bearer_user_resolver or get_bearer_user

    # no-test:reason=装饰器工厂内部函数，由 make_web_or_api_role_required 测试覆盖
    def factory(*roles):
        allowed = set(roles or ())

        # no-test:reason=装饰器内部函数，由外层单测覆盖
        def decorator(f):
            # no-test:reason=装饰器内部包装函数，由外层单测覆盖
            @wraps(f)
            def decorated_function(*args, **kwargs):
                user = current_user if current_user.is_authenticated else None
                if user is None:
                    user = resolver()
                if user is None:
                    return jsonify({'status': 'error', 'success': False, 'msg': '未登录或 Bearer Token 无效'}), 401
                if user.role != 'admin' and user.role not in allowed:
                    return jsonify({'status': 'error', 'success': False, 'msg': '当前账号没有权限执行该操作'}), 403
                from session_csrf import validate_session_write
                error = validate_session_write()
                if error is not None:
                    return error
                return f(*args, **kwargs)
            return decorated_function
        return decorator

    return factory


def role_required(*roles):
    """Require one of the given roles for page access."""
    # no-test:reason=装饰器内部函数，由 test_role_required 专项测试覆盖
    def decorator(f):
        # no-test:reason=装饰器内部包装函数，由 test_role_required 专项测试覆盖
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not current_user.is_authenticated:
                flash('请先登录后再继续', 'warning')
                return redirect(url_for('login', next=get_next_target()))
            if current_user.role != 'admin' and current_user.role not in roles:
                flash('当前账号没有权限访问该页面', 'danger')
                return redirect(url_for('index'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


api_required = make_api_required()
api_role_required = make_api_role_required()
web_or_api_required = make_web_or_api_required()
web_or_api_role_required = make_web_or_api_role_required()


def _resolve_bearer_user_silent():
    """AUD-022 / AUD-037：无副作用解析 Bearer Token 对应活跃用户，供只读总闸与操作日志复用。"""
    from flask import g
    from models import ApiToken, User

    cached = getattr(g, '_wms_bearer_user', None)
    if cached is not None:
        return cached
    auth_header = (request.headers.get('Authorization') or '').strip()
    if not auth_header.lower().startswith('bearer '):
        return None
    raw_token = auth_header[7:].strip()
    if not raw_token:
        return None
    try:
        token_hash = hash_access_token(raw_token)
        record = ApiToken.query.filter(
            ApiToken.revoked.is_(False),
            db.or_(ApiToken.token == token_hash, ApiToken.token == raw_token),
        ).first()
        if not record:
            return None
        if record.expires_at and record.expires_at <= datetime.now():
            return None
        user = db.session.get(User, record.user_id)
        if not user or not user.is_active:
            return None
        g._wms_bearer_user = user
        return user
    except Exception:
        return None


def load_user(user_id):
    """AUD-008：校验 user_id 与 session_version，改密/重置/禁用/降权后旧 Session 与记住我立即失效。"""
    from models import User

    raw = str(user_id or '').strip()
    if not raw:
        return None
    if ':' in raw:
        uid_part, ver_part = raw.split(':', 1)
        if not uid_part.isdigit() or not ver_part.isdigit():
            return None
        uid, expected_ver = int(uid_part), int(ver_part)
    elif raw.isdigit():
        # 兼容历史纯数字测试夹具会话（所有真实登录/记住我 Cookie 均由 User.get_id() 带 :session_version 签发）
        uid, expected_ver = int(raw), None
    else:
        return None
    user = db.session.get(User, uid)
    if not user or not user.is_active:
        return None
    if expected_ver is not None and int(getattr(user, 'session_version', 1) or 1) != expected_ver:
        return None
    return user


def _bind_password_strength(app):
    def validate_password_strength(password):
        """Validate password strength rules.

        策略：最小长度 6 位（可通过环境变量 PASSWORD_MIN_LENGTH 覆盖）。
        """
        if not password:
            return False, '密码不能为空'
        raw_min_length = os.environ.get('PASSWORD_MIN_LENGTH')
        min_length = int(raw_min_length) if raw_min_length not in (None, '') else int(app.config.get('PASSWORD_MIN_LENGTH', 6))
        if len(password) < min_length:
            return False, f'密码长度不能少于 {min_length} 位'
        return True, None

    return validate_password_strength
