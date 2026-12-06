#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 受控显式迁移脚本：仅幂等创建移动端扫码出库微信确认所需的 2 张独立新表，
# 绝不修改任何既有业务表结构，绝不调用全库 db.create_all()。
# 用法：
#   python scripts/migrate_outbound_qr_confirm.py --db <sqlite_path> --dry-run
#   python scripts/migrate_outbound_qr_confirm.py --db <sqlite_path> --apply
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

TARGET_TABLES = ('picker_device_binding', 'outbound_confirm_token')

MIGRATION_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS picker_device_binding (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        device_token_hash VARCHAR(64) NOT NULL UNIQUE,
        employee_id INTEGER NOT NULL,
        employee_name VARCHAR(50) NOT NULL,
        department_id INTEGER,
        bound_by_user_id INTEGER NOT NULL,
        first_bound_order_id INTEGER,
        device_label VARCHAR(120),
        is_active BOOLEAN NOT NULL DEFAULT 1,
        last_confirmed_at DATETIME,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(employee_id) REFERENCES employee (id),
        FOREIGN KEY(department_id) REFERENCES department (id),
        FOREIGN KEY(bound_by_user_id) REFERENCES user (id),
        FOREIGN KEY(first_bound_order_id) REFERENCES out_order (id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_picker_device_token_hash ON picker_device_binding (device_token_hash)",
    "CREATE INDEX IF NOT EXISTS idx_picker_device_employee_active ON picker_device_binding (employee_id, is_active)",
    """
    CREATE TABLE IF NOT EXISTS outbound_confirm_token (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        out_order_id INTEGER NOT NULL,
        token_hash VARCHAR(64) NOT NULL UNIQUE,
        confirm_mode VARCHAR(20) NOT NULL DEFAULT 'wechat_qr',
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        preset_employee_id INTEGER,
        preset_picker_name VARCHAR(50),
        confirmed_employee_id INTEGER,
        confirmed_by VARCHAR(50),
        confirmed_department_id INTEGER,
        device_binding_id INTEGER,
        fallback_reason VARCHAR(200),
        client_ip VARCHAR(64),
        user_agent VARCHAR(300),
        created_by INTEGER NOT NULL,
        expires_at DATETIME NOT NULL,
        confirmed_at DATETIME,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(out_order_id) REFERENCES out_order (id),
        FOREIGN KEY(preset_employee_id) REFERENCES employee (id),
        FOREIGN KEY(confirmed_employee_id) REFERENCES employee (id),
        FOREIGN KEY(confirmed_department_id) REFERENCES department (id),
        FOREIGN KEY(device_binding_id) REFERENCES picker_device_binding (id),
        FOREIGN KEY(created_by) REFERENCES user (id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_outbound_confirm_order ON outbound_confirm_token (out_order_id)",
    "CREATE INDEX IF NOT EXISTS idx_outbound_confirm_status_exp ON outbound_confirm_token (status, expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_outbound_confirm_mode_status ON outbound_confirm_token (confirm_mode, status)",
)


def inspect_outbound_qr_schema(db_path: str | Path) -> dict:
    """只读检查目标 SQLite 库中是否已存在两张新表。"""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f'数据库文件不存在：{path}')
    conn = sqlite3.connect(f'file:{path.as_posix()}?mode=ro', uri=True)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, ?)",
            TARGET_TABLES,
        ).fetchall()
        existing = sorted(r[0] for r in rows)
        missing = [t for t in TARGET_TABLES if t not in existing]
        return {
            'db_path': str(path),
            'existing_tables': existing,
            'missing_tables': missing,
            'ready': len(missing) == 0,
        }
    finally:
        conn.close()


def apply_outbound_qr_migration(db_path: str | Path, *, dry_run: bool = True) -> dict:
    """执行幂等建表迁移；dry_run=True 时仅检查不写入。"""
    before = inspect_outbound_qr_schema(db_path)
    if dry_run:
        return {
            'mode': 'dry_run',
            'applied': False,
            'before': before,
            'after': before,
        }
    path = Path(db_path)
    conn = sqlite3.connect(str(path), timeout=30.0)
    try:
        conn.execute('PRAGMA foreign_keys = ON')
        with conn:
            for sql in MIGRATION_STATEMENTS:
                conn.execute(sql)
    finally:
        conn.close()
    after = inspect_outbound_qr_schema(db_path)
    return {
        'mode': 'apply',
        'applied': True,
        'before': before,
        'after': after,
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='受控迁移：创建移动端出库微信扫码确认两张独立表')
    parser.add_argument('--db', required=True, help='目标 SQLite 数据库文件路径')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--dry-run', action='store_true', help='只读检查缺失表，不写入数据库')
    group.add_argument('--apply', action='store_true', help='幂等创建缺失的两张新表及索引')
    args = parser.parse_args(argv)
    result = apply_outbound_qr_migration(args.db, dry_run=not args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if (result['after']['ready'] or args.dry_run) else 1


if __name__ == '__main__':
    sys.exit(_main())
