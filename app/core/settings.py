#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 系统设置与业务开关底座（零 app / routes 反向依赖）。
#
# 约束：
# - 绝不导入 app 或 routes；仅依赖标准库、flask、sqlalchemy、db 与 models。
# - 请求内通过 flask.g._system_setting_cache 缓存读取，set_system_setting 同步回写缓存，
#   保证同请求内写后读一致，避免批量过账触发重复 system_setting 查询（BUG-2026-08-23-002）。
from __future__ import annotations

from datetime import datetime

from flask import current_app, g, has_app_context, has_request_context, request
from sqlalchemy.exc import OperationalError

from db import db

DEFAULT_MAX_LOGIN_FAILURES = 5
DEFAULT_ACCOUNT_LOCK_MINUTES = 30

_SYSTEM_SETTING_GROUPS: list[dict] = []
_SYSTEM_SETTING_DEFINITIONS: dict[str, dict] = {}
SYSTEM_SETTING_GROUPS = _SYSTEM_SETTING_GROUPS
SYSTEM_SETTING_DEFINITIONS = _SYSTEM_SETTING_DEFINITIONS


def register_system_setting_groups(groups: list[dict], definitions: dict[str, dict] | None = None) -> dict[str, dict]:
    """注册系统设置分组定义并返回扁平化的 key -> definition 映射。

    若调用方传入 groups / definitions 容器，则绑定为共享引用，避免二次赋值破坏静态契约，
    同时保证后续通过 core.settings.SYSTEM_SETTING_GROUPS 增补配置时所有调用方立即可见。
    """
    global _SYSTEM_SETTING_GROUPS, _SYSTEM_SETTING_DEFINITIONS
    global SYSTEM_SETTING_GROUPS, SYSTEM_SETTING_DEFINITIONS
    if groups is not _SYSTEM_SETTING_GROUPS:
        _SYSTEM_SETTING_GROUPS = groups
        SYSTEM_SETTING_GROUPS = groups
    if definitions is not None:
        _SYSTEM_SETTING_DEFINITIONS = definitions
        SYSTEM_SETTING_DEFINITIONS = definitions
    else:
        _SYSTEM_SETTING_DEFINITIONS.clear()
        for group in _SYSTEM_SETTING_GROUPS:
            for setting in group.get('settings', ()):
                _SYSTEM_SETTING_DEFINITIONS[setting['key']] = setting
    return _SYSTEM_SETTING_DEFINITIONS


def _get_request_setting_cache():
    """返回绑定到当前 Request 对象的缓存容器，避免外层 app_context 下跨请求复用 flask.g 导致脏读。"""
    if not has_request_context():
        return None, None
    req = request._get_current_object()
    cache = getattr(req, '_wms_system_setting_cache', None)
    if cache is None:
        cache = {}
        req._wms_system_setting_cache = cache
        req._wms_system_setting_cache_loaded = False
        # 同步挂到 flask.g 保持既有代码/测试对 g._system_setting_cache 的向后兼容
        g._system_setting_cache = cache
    return req, cache


def get_system_setting(key, default=''):
    """读取系统设置项（每次 HTTP 请求内首次一次性预载全表到 Request 级缓存，避免同请求十余次零碎查表）。"""
    req, cache = _get_request_setting_cache()
    if cache is not None:
        if key in cache:
            value = cache[key]
            return default if value is None else value
        if getattr(req, '_wms_system_setting_cache_loaded', False):
            return default
    from core.setting_record import SystemSetting

    # 真实 SQLAlchemy 请求上下文：1 次查全表（仅十余行）装满本次请求缓存，零跨请求脏读
    if (
        cache is not None
        and not getattr(req, '_wms_system_setting_cache_loaded', False)
        and callable(getattr(SystemSetting.query, 'all', None))
    ):
        try:
            rows = SystemSetting.query.all()
            if all(hasattr(r, 'key') and hasattr(r, 'value') for r in rows):
                for row in rows:
                    cache[row.key] = row.value
                req._wms_system_setting_cache_loaded = True
                value = cache.get(key)
                return default if value is None else value
        except OperationalError as exc:
            db.session.rollback()
            if 'system_setting' in str(exc):
                if has_app_context():
                    current_app.logger.warning('System settings table is missing; using default for %s.', key)
                return default
            raise

    try:
        setting = SystemSetting.query.filter_by(key=key).first()
    except OperationalError as exc:
        db.session.rollback()
        if 'system_setting' in str(exc):
            if has_app_context():
                current_app.logger.warning('System settings table is missing; using default for %s.', key)
            return default
        raise
    value = setting.value if setting and setting.value is not None else None
    if cache is not None:
        cache[key] = value
    return default if value is None else value


def set_system_setting(key, value):
    """写入系统设置项（加行锁防并发覆盖，并同步更新当前请求级缓存）。"""
    from core.setting_record import SystemSetting

    try:
        # SYS-AUDIT-011：加行锁防止并发保存 last-write-wins
        # SQLite 忽略 with_for_update（no-op），MySQL/PostgreSQL 生效
        setting = SystemSetting.query.filter_by(key=key).with_for_update().first()
    except OperationalError as exc:
        db.session.rollback()
        if 'system_setting' in str(exc):
            raise RuntimeError('系统设置表不存在；当前为不改数据库更新模式，不能保存该设置') from exc
        raise
    if not setting:
        setting = SystemSetting(key=key)
        db.session.add(setting)
    setting.value = str(value)
    setting.updated_at = datetime.now()
    # BUG-2026-08-23-002 / BUG-2026-12-16-009：同步当前 Request 级缓存，保证同请求写后读一致且跨请求隔离
    if has_request_context():
        _, cache = _get_request_setting_cache()
        cache[key] = setting.value
    return setting


def get_system_setting_bool(key, default=False, *, _getter=None):
    reader = _getter or get_system_setting
    fallback = '1' if default else '0'
    return reader(key, fallback) == '1'


def get_system_setting_int(key, default=0, *, _getter=None):
    reader = _getter or get_system_setting
    try:
        value = int(reader(key, str(default)))
    except (TypeError, ValueError):
        return default
    definition = _SYSTEM_SETTING_DEFINITIONS.get(key) or {}
    min_value = definition.get('min')
    max_value = definition.get('max')
    if min_value is not None:
        value = max(int(min_value), value)
    if max_value is not None:
        value = min(int(max_value), value)
    return value


def get_system_setting_float(key, default=0.0, *, _getter=None):
    reader = _getter or get_system_setting
    try:
        return float(reader(key, str(default)))
    except (TypeError, ValueError):
        return default


def resolve_document_batch_no(value, previous=None, *, _get_bool=None):
    """停用时保留原行批号，拒绝新增或改写批号。"""
    number = (value or '').strip() or None
    if number == previous or (_get_bool or get_system_setting_bool)('batch_management_enabled'):
        return number, None
    if not number:
        return previous, None
    return None, '批次管理已停用，请清空批次号或先在系统设置中启用'


def _inventory_alert_enabled(config, getter):
    default = '1' if config.get('INVENTORY_ALERT_ENABLED', False) else '0'
    return getter('inventory_alert_enabled', default) == '1'


def inventory_alert_enabled():
    config = current_app.config if has_app_context() else {}
    return _inventory_alert_enabled(config, get_system_setting)


def location_management_enabled():
    return get_system_setting('location_management_enabled', '0') == '1'


def github_auto_update_enabled():
    """Whether startup should pull from GitHub. Default off (AI-DEPLOY-F01-FIX-01)."""
    return get_system_setting_bool('github_auto_update_enabled', False)


def price_dimension_enabled():
    """价格/成本维度是否启用（审计 §3.6，默认关闭）。"""
    try:
        return (get_system_setting('price_dimension_enabled', '0') or '0').strip().lower() in (
            '1', 'true', 'yes', 'on'
        )
    except Exception:
        return False


def _shipment_freight_enabled():
    """发货运费默认可见。提交时须读取写锁内的当前值，不能复用请求缓存。"""
    from core.setting_record import SystemSetting
    row = db.session.query(SystemSetting.value).filter_by(key='shipment_freight_enabled').first()
    return row is None or (row.value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def max_login_failures():
    return get_system_setting_int('max_login_failures', DEFAULT_MAX_LOGIN_FAILURES)


def account_lock_minutes():
    return get_system_setting_int('account_lock_minutes', DEFAULT_ACCOUNT_LOCK_MINUTES)


def material_code_editable():
    return get_system_setting_bool('material_code_editable', True)


def allow_negative_stock():
    return get_system_setting_bool('allow_negative_stock', False)


def allow_negative_location_stock():
    return get_system_setting_bool('allow_negative_location_stock', False)


def location_available_stock_control():
    return get_system_setting_bool('location_available_stock_control', True)


def location_required_on_save():
    return get_system_setting_bool('location_required_on_save', True)


def purchase_in_order_requires_order():
    # Permanent business rule: purchase orders are an optional receipt source.
    return False


def purchase_return_requires_order(*, _get_bool=None):
    # P1-7 采购退货出库：默认必须关联来源采购入库单（配置 purchase_return_requires_order，默认 1）。
    return (_get_bool or get_system_setting_bool)('purchase_return_requires_order', True)


def sales_outbound_requires_order():
    # 已设置的严格模式继续约束新建和完成；关联单据始终按来源校验并回写。
    return get_system_setting_bool('sales_outbound_requires_order')


def purchase_receipt_strict_order():
    return get_system_setting_bool('purchase_receipt_strict_order', True)


def purchase_over_receive_control_mode():
    return get_system_setting('purchase_over_receive_control_mode', 'forbid')


def purchase_order_to_in_order_enabled():
    return get_system_setting_bool('purchase_order_to_in_order_enabled', True)


def import_max_rows():
    return get_system_setting_int('import_max_rows', 3000)


def export_max_rows():
    return get_system_setting_int('export_max_rows', 5000)


def get_grouped_system_settings():
    """按分组返回全部系统设置定义及当前值（密钥字段脱敏，仅返回 has_value）。"""
    config = current_app.config if has_app_context() else {}
    grouped = []
    for group in _SYSTEM_SETTING_GROUPS:
        items = []
        for definition in group['settings']:
            key = definition['key']
            raw_value = get_system_setting(key, definition.get('default', ''))
            item = dict(definition)
            item['value'] = raw_value
            if item.get('type') == 'bool':
                item['checked'] = raw_value == '1'
            elif item.get('type') == 'secret':
                env_key = definition.get('config_key')
                item['has_value'] = bool(raw_value or (env_key and config.get(env_key)))
                item['value'] = ''
            items.append(item)
        grouped.append({
            'key': group['key'],
            'title': group.get('display_title', group['title']),
            'icon': group.get('icon', 'bi-gear'),
            'description': group.get('description', ''),
            'settings': items,
        })
    return grouped


def ensure_default_system_settings():
    """为缺失的已注册系统设置补齐默认值（幂等）。"""
    from core.setting_record import SystemSetting

    changed = False
    for key, definition in _SYSTEM_SETTING_DEFINITIONS.items():
        if SystemSetting.query.filter_by(key=key).first():
            continue
        db.session.add(SystemSetting(
            key=key,
            value=definition.get('default', ''),
            remark=definition.get('remark', ''),
        ))
        changed = True
    if changed:
        db.session.commit()
