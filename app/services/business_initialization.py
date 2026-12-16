"""BUG-2026-10-30-002: bind destructive initialization to a recoverable snapshot."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select

from core import settings
from db import db
from models.core import OperationAudit, SystemSetting, User
from models.master_data import Material
from services.initialization_tables import (
    INIT_BUSINESS_TABLES, INIT_BUSINESS_ITEM_TABLES, INIT_INVENTORY_TABLES,
    INIT_LOG_TABLES, INIT_AI_TABLES, INIT_MASTER_TABLES,
)


class InitializationRefused(RuntimeError):
    """A failed precondition; no destructive changes may be committed."""


def initialization_enabled():
    """Enable only during an explicitly configured maintenance window."""
    return os.environ.get('WMS_ALLOW_BUSINESS_INIT', '0') == '1'


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='wms-business-init-v1')


def _database_identity():
    return hashlib.sha256(str(db.engine.url).encode()).hexdigest()


def _snapshot_fingerprint(include_master):
    """Hash every affected row, including retained materials whose stock is zeroed."""
    groups = [INIT_BUSINESS_TABLES, INIT_BUSINESS_ITEM_TABLES,
              INIT_INVENTORY_TABLES, INIT_LOG_TABLES, INIT_AI_TABLES]
    if include_master:
        groups.append(INIT_MASTER_TABLES)
    tables = {model.__table__.name: model.__table__ for group in groups for _, model in group}
    tables[Material.__table__.name] = Material.__table__
    digest = hashlib.sha256()
    for name, table in sorted(tables.items()):
        digest.update(name.encode())
        rows = db.session.execute(select(table).order_by(*table.primary_key.columns)).yield_per(500)
        for row in rows:
            payload = json.dumps(list(row), ensure_ascii=False, default=str, separators=(',', ':'))
            digest.update(payload.encode())
            digest.update(b'\n')
    return digest.hexdigest()


def prepare_preview(user_id):
    """Return signed choices from one consistent read transaction; do not write audits."""
    db.session.rollback()
    if db.engine.dialect.name != 'sqlite':
        raise InitializationRefused('当前数据库不支持网页初始化，请使用停机维护流程')
    db.session.connection().exec_driver_sql('BEGIN')
    try:
        stats = _init_business_data_preview_stats()
        if any(item.get('error') for value in stats.values() if isinstance(value, list) for item in value):
            raise InitializationRefused('预览数据读取失败，已禁止初始化')
        nonce = uuid4().hex
        tokens = {str(int(choice)): _serializer().dumps({
            'user': user_id, 'database': _database_identity(), 'master': choice,
            'fingerprint': _snapshot_fingerprint(choice), 'nonce': nonce,
        }) for choice in (False, True)}
        return stats, tokens
    finally:
        db.session.rollback()


def _create_verified_backup(nonce):
    """Back up the locked database before deletion; require an independent verified file."""
    from backup_scheduler import get_backup_dir
    folder = (get_backup_dir() / 'initialization').resolve()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f'before_init_{nonce}.db'
    # Never overwrite an earlier recovery artifact, even for a repeated request.
    with target.open('xb') as output:
        if db.engine.url.database in (None, '', ':memory:'):
            raw = db.session.connection().connection.driver_connection
            output.write(raw.serialize())
    if db.engine.url.database not in (None, '', ':memory:'):
        from sqlite_snapshot import create_snapshot
        create_snapshot(db.engine.url.database, target)
    with sqlite3.connect(target.as_uri() + '?mode=ro', uri=True, timeout=10) as backup:
        if backup.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise InitializationRefused('初始化前备份完整性校验失败，已中止')
        # The complete database includes both business logs and historical audits.
        backup.execute('SELECT count(*) FROM operation_log').fetchone()
        backup.execute('SELECT count(*) FROM operation_audit').fetchone()
    return target


def execute_initialization(token, include_master, user_id, username, *, clear_business_data):
    """Lock, compare, back up, clear and audit; commit exactly once."""
    try:
        expected = _serializer().loads(token, max_age=300)
    except (BadSignature, SignatureExpired):
        raise InitializationRefused('初始化预览已失效，请重新打开向导并确认') from None
    if (expected.get('user') != user_id or expected.get('database') != _database_identity()
            or expected.get('master') is not include_master):
        raise InitializationRefused('初始化对象或选项已改变，请重新预览确认')
    if db.engine.dialect.name != 'sqlite':
        raise InitializationRefused('当前数据库不支持网页初始化，请使用停机维护流程')
    db.session.rollback()
    try:
        db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        db.session.connection().exec_driver_sql('PRAGMA defer_foreign_keys=ON')
        marker = 'init:' + expected['nonce']
        if OperationAudit.query.filter_by(operation='init_business_data_done', target_name=marker).first():
            raise InitializationRefused('这次初始化已执行，请勿重复提交')
        if _snapshot_fingerprint(include_master) != expected.get('fingerprint'):
            raise InitializationRefused('数据已变化，已中止初始化；请重新预览并确认')
        backup = _create_verified_backup(expected['nonce'])
        stats = _init_business_data_preview_stats()
        deleted = clear_business_data(include_master_data=include_master)
        for key, definition in settings.SYSTEM_SETTING_DEFINITIONS.items():
            db.session.add(SystemSetting(key=key, value=definition.get('default', ''),
                                            remark=definition.get('remark', '')))
        # Preserve historical audits. A verified full backup contains all logs being cleared.
        db.session.add(OperationAudit(
            user_id=user_id, username=username, operation='init_business_data_done',
            target_type='system', target_id=0, target_name=marker, status='success',
            old_data=json.dumps(stats, ensure_ascii=False),
            new_data=json.dumps({'deleted': deleted, 'backup': str(backup),
                                 'include_master_data': include_master}, ensure_ascii=False),
            reason='预览指纹一致，初始化前完整备份校验通过',
        ))
        db.session.flush()
        if db.session.connection().exec_driver_sql('PRAGMA foreign_key_check').first():
            raise InitializationRefused('初始化后关联校验失败，所有清理已回滚')
        db.session.commit()
        return deleted, str(backup)
    except Exception:
        db.session.rollback()
        raise


def _init_business_data_preview_stats():
    """统计各表记录数，用于初始化前的预览。"""
    stats = {
        'business': [],
        'business_items': [],
        'inventory': [],
        'logs': [],
        'ai': [],
        'master': [],
    }

    for label, model_cls in INIT_BUSINESS_TABLES:
        try:
            stats['business'].append({'label': label, 'count': model_cls.query.count()})
        except Exception as exc:
            stats['business'].append({'label': label, 'count': 0, 'error': str(exc)})
    for label, model_cls in INIT_BUSINESS_ITEM_TABLES:
        try:
            stats['business_items'].append({'label': label, 'count': model_cls.query.count()})
        except Exception as exc:
            stats['business_items'].append({'label': label, 'count': 0, 'error': str(exc)})
    for label, model_cls in INIT_INVENTORY_TABLES:
        try:
            stats['inventory'].append({'label': label, 'count': model_cls.query.count()})
        except Exception as exc:
            stats['inventory'].append({'label': label, 'count': 0, 'error': str(exc)})
    for label, model_cls in INIT_LOG_TABLES:
        try:
            stats['logs'].append({'label': label, 'count': model_cls.query.count()})
        except Exception as exc:
            stats['logs'].append({'label': label, 'count': 0, 'error': str(exc)})
    for label, model_cls in INIT_AI_TABLES:
        try:
            stats['ai'].append({'label': label, 'count': model_cls.query.count()})
        except Exception as exc:
            stats['ai'].append({'label': label, 'count': 0, 'error': str(exc)})
    for label, model_cls in INIT_MASTER_TABLES:
        try:
            stats['master'].append({'label': label, 'count': model_cls.query.count()})
        except Exception as exc:
            stats['master'].append({'label': label, 'count': 0, 'error': str(exc)})

    # 系统提示信息
    total = sum(item.get('count', 0) for group in stats.values() for item in group)
    stats['total'] = total
    stats['user_count'] = User.query.count()
    stats['system_setting_count'] = SystemSetting.query.count()
    return stats
