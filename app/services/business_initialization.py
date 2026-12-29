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
from models.documents import (
    AdjustmentOrder, AfterSaleOutOrder, InOrder, InventoryCheck, InventoryCheckScan,
    OutOrder, ProductionRequisition, PurchaseOrder, PurchaseRequest, SalesOrder,
    SubcontractIssue, SubcontractOrder, SubcontractProgress, SubcontractReceive, TransferOrder,
)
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


def _revert_completed_to_pending():
    """将全部 completed 单据改为 pending，模拟「人工反提交后单据回到草稿」。

    AGENTS.md 硬规则：禁止直接删除已完成单据 → 必须先反提交 → 单据回到草稿 → 再删除草稿。
    库存回退通过下方 _zero_all_material_stock 一次性归零（语义等价于逐张反提交）。
    """
    # 业务单据主表：completed -> pending
    completed_models = [
        InOrder, OutOrder, TransferOrder, AdjustmentOrder,
        InventoryCheck, InventoryCheckScan, SubcontractOrder, SubcontractIssue,
        SubcontractReceive, SubcontractProgress, ProductionRequisition,
        PurchaseRequest, PurchaseOrder, SalesOrder, AfterSaleOutOrder,
    ]
    reverted_count = 0
    for model_cls in completed_models:
        try:
            count = model_cls.query.filter_by(status='completed').update(
                {model_cls.status: 'pending'},
                synchronize_session=False,
            )
            reverted_count += count
        except Exception as exc:
            raise RuntimeError(f'重置单据状态失败: {model_cls.__name__}') from exc
    return reverted_count


def _bind_initialization_cleanup(app):
    def _zero_all_material_stock():
        """把所有物料的 stock 设为 0；失败必须抛出，不能静默留下 ①≠③。"""
        try:
            from services.stock_maintenance import StockMaintenance
            from services.warehouse_stock_service import apply_stock_delta
            ok, count = apply_stock_delta(None, 0, transaction_type=StockMaintenance.RESET)
            if not ok:
                raise ValueError(count)
            return count
        except Exception as exc:
            app.logger.error('zero stock failed: %s', exc)
            raise RuntimeError(f'物料总账归零失败: {exc}') from exc

    def _bulk_delete_model(model_cls):
        """单表全量删除，返回删除条数（失败只告警，供非关键表使用）。"""
        try:
            count = model_cls.query.delete(synchronize_session=False)
            return count
        except Exception as exc:
            app.logger.warning('delete %s failed: %s', model_cls.__name__, exc)
            db.session.rollback()
            return 0

    return _zero_all_material_stock, _bulk_delete_model


def _bulk_delete_model_required(model_cls, label):
    """关键账务表删除：失败立即回滚并中止初始化，绝不允许"①已归零、③还在"。"""
    try:
        query = model_cls.query
        if model_cls is SystemSetting:
            from models.core import USER_ID_HIGH_WATER
            query = query.filter(SystemSetting.key != USER_ID_HIGH_WATER)
        return query.delete(synchronize_session=False)
    except Exception as exc:
        db.session.rollback()
        raise RuntimeError(f'清理 {label} 失败，已中止初始化: {exc}') from exc


def _init_business_data_keep_users_and_settings(include_master_data=False, *,
                                                  revert, zero_stock, delete_required):
    """执行核心清理逻辑（由调用方统一提交，失败整体回滚）。

    注意（SYS-AUDIT-001）：函数名中的 keep_users_and_settings 是历史命名，
    SystemSetting 在 INIT_LOG_TABLES 中被删除；调用方在同一事务中
    恢复默认值，任何清理、设置恢复或审计失败均整体回滚。

    1. 全部 completed 单据先变 pending（模拟人工反提交）
    2. 删除库存流水、下推和期初
    3. 物料库存归零（等价于回退全部库存）
    4. 按依赖顺序删除业务明细和主表
    5. 删除日志表（业务日志/通知/登录/Token/微信分享，含 SystemSetting）
    6. 删除全部 AI 子表
    7. 可选：删除主数据（物料/分类/单位/供应商/客户/仓库/部门/员工/合同/BOM/模板/字段配置）
    8. 保留 User、当前管理员自身（SystemSetting 由调用方恢复默认值）
    9. OperationAudit 历史保留；调用方备份、写入本次审计并统一提交
    """
    deleted = {
        'reverted_to_pending': 0,
        'zeroed_materials': 0,
        'business': 0,
        'business_items': 0,
        'inventory': 0,
        'logs': 0,
        'ai': 0,
        'master': 0,
    }

    # 1. 已完成单据先变 pending
    deleted['reverted_to_pending'] = revert()

    # 2. 先删库存账（流水/库位/期初），成功后才归零总账。
    # BUG-2026-10-17-012-F04：旧顺序是"先归零①再删③"，且删除失败被 _bulk_delete_model
    # 吞掉仍报成功——一旦删表失败就留下 ①=0 / ③≠0 的永久账实分裂（审计 §4.4）。
    try:
        for label, model_cls in INIT_INVENTORY_TABLES:
            deleted['inventory'] += delete_required(model_cls, label)
    except RuntimeError:
        db.session.rollback()
        raise

    # 3. 库存归零（此时 ③ 已确认清空；失败同样中止）
    deleted['zeroed_materials'] = zero_stock()

    # 4. 按依赖顺序先删业务明细，再删主表。
    for label, model_cls in INIT_BUSINESS_ITEM_TABLES:
        deleted['business_items'] += delete_required(model_cls, label)
    for label, model_cls in INIT_BUSINESS_TABLES:
        deleted['business'] += delete_required(model_cls, label)

    # 5. 日志
    for label, model_cls in INIT_LOG_TABLES:
        deleted['logs'] += delete_required(model_cls, label)

    # 6. AI 子表
    for label, model_cls in INIT_AI_TABLES:
        deleted['ai'] += delete_required(model_cls, label)

    # 7. 可选主数据
    if include_master_data:
        for label, model_cls in INIT_MASTER_TABLES:
            deleted['master'] += delete_required(model_cls, label)

    return deleted
