"""Offline repair of the reviewed WMS nullable references. Never run on startup."""
import argparse
from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / folder) for folder in ('app', 'scripts', 'tools')]
from db import db
import models  # noqa: F401 -- register metadata, without app startup
from runtime_guard import acquire_database_lease
from restore_backup import _db_locked
from run_scheduled_ledger_check import compute_reconciliation_summary
from schema_upgrade import plan_schema_upgrade
del sys.path[:3]  # Do not change module resolution for other tests or tools.


# BUG-2026-12-12-007. This is an allowlist, never generate new repairs from drift.
LINKS = (
    ('employee', 'department_id', 'department'),
    ('in_order', 'source_project_requisition_id', 'production_requisition'),
    ('in_order', 'source_sales_order_id', 'sales_order'),
    ('in_order', 'source_work_order_id', 'work_order'),
    ('in_order_item', 'source_sales_order_item_id', 'sales_order_item'),
    ('inventory_check_item', 'counted_by', 'user'),
    ('inventory_check_scan', 'check_id', 'inventory_check'),
    ('opening_stock', 'doc_id', 'opening_stock_doc'),
    ('opening_stock', 'warehouse_id', 'warehouse'),
    ('opening_stock_doc', 'operator_id', 'user'),
    ('opening_stock_doc', 'warehouse_id', 'warehouse'),
    ('out_order', 'source_in_order_id', 'in_order'),
    ('out_order', 'supplier_id', 'supplier'),
    ('out_order_item', 'sales_equipment_id', 'sales_equipment'),
    ('out_order_item', 'source_in_order_item_id', 'in_order_item'),
    ('production_requisition', 'project_bom_revision_id', 'project_bom_revision'),
    ('production_requisition', 'work_order_id', 'work_order'),
    ('purchase_order_item', 'confirmed_warehouse_id', 'warehouse'),
    ('purchase_request_item', 'project_bom_revision_id', 'project_bom_revision'),
    ('purchase_request_item', 'project_warehouse_id', 'warehouse'),
    ('sales_equipment', 'receipt_item_id', 'in_order_item'),
    ('stock_transaction', 'warehouse_id', 'warehouse'),
)


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _q(name):
    return '"' + name.replace('"', '""') + '"'


def _read(path):
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=3)
    conn.execute('PRAGMA query_only=ON')
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('BEGIN')
    return conn


def _check(conn):
    _require(conn.execute('PRAGMA integrity_check').fetchall() == [('ok',)], '完整性检查失败')
    _require(conn.execute('PRAGMA foreign_key_check').fetchone() is None, '存在外键违规')


def _objects(conn):
    return {(kind, name): (owner, sql) for kind, name, owner, sql in
            conn.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema')}


def _table_body(name, ddl):
    # Preserve the full original definition, including defaults, extra columns and CHECKs.
    pattern = rf'CREATE TABLE (?:{name}|"{name}"|\[{name}\]|`{name}`)\s*(\(.*\))\s*'
    match = re.fullmatch(pattern, ddl, re.S | re.I)
    _require(match and not re.search(r'--|/\*|\bDEFERRABLE\b', ddl, re.I),
             f'{name} 不是已支持的标准表定义')
    return match[1]


def _plan(conn):
    _check(conn)
    base = plan_schema_upgrade(conn, db.metadata)
    _require(not base['blocked'] and not base['statements'], '请先核对常规结构升级预览')
    objects = _objects(conn)
    issues, report, missing = [], [], defaultdict(list)
    fks = {t: list(conn.execute(f'PRAGMA foreign_key_list({_q(t)})')) for t in db.metadata.tables}
    info = {t: {r[1]: r for r in conn.execute(f'PRAGMA table_xinfo({_q(t)})')}
            for t in db.metadata.tables}
    for table, col, parent in LINKS:
        src, dst = info[table], info[parent]
        key = f'{table}.{col}'
        column = db.metadata.tables[table].c[col]
        expected_delete = 'SET NULL' if key == 'sales_equipment.receipt_item_id' else 'NO ACTION'
        _require(column.nullable and str(column.type) == 'INTEGER' and len(column.foreign_keys) == 1, f'{key} 模型变化')
        fk = next(iter(column.foreign_keys))
        _require(fk.target_fullname == parent + '.id' and (fk.ondelete or 'NO ACTION') == expected_delete
                 and not fk.onupdate and not fk.deferrable, f'{key} 模型外键规则变化')
        for columns in (src, dst):
            _require([n for n, row in columns.items() if row[5]] == ['id']
                     and columns['id'][2].upper() == 'INTEGER', f'{key} 主键不符')
        _require(src[col][2].upper() == 'INTEGER' and not src[col][3]
                 and not any(row[6] for row in src.values()), f'{key} 列不兼容')
        refs = [r for r in fks[table] if r[3].lower() == col]
        state = 'present'
        if not refs:
            state = 'missing'
            clause = f'FOREIGN KEY ({_q(col)}) REFERENCES {_q(parent)} ("id")'
            if expected_delete != 'NO ACTION':
                clause += ' ON DELETE ' + expected_delete
            missing[table].append(clause)
        elif (len(refs) != 1 or refs[0][2:7] != (parent, col, 'id', 'NO ACTION', expected_delete)
              or sum(r[0] == refs[0][0] for r in fks[table]) != 1):
            issues.append(key + ' 外键定义冲突')
            state = 'conflict'
        total, used, valid = conn.execute(
            f'SELECT COUNT(*), COUNT(s.{_q(col)}), COUNT(p.id) FROM {_q(table)} s '
            f'LEFT JOIN {_q(parent)} p ON p.id=s.{_q(col)}').fetchone()
        if used != valid:
            issues.append(f'{key} 存在 {used-valid} 个孤立引用')
        report.append(dict(source=key, target=parent + '.id', state=state, rows=total,
                           nulls=total-used, valid=valid, orphans=used-valid, on_delete=expected_delete))
    for table in db.metadata.tables.values():
        for fk in table.foreign_keys:
            target = fk.column.table.name
            if (table.name, fk.parent.name, target) not in LINKS and not any(
                    row[2:5] == (target, fk.parent.name, fk.column.name) for row in fks[table.name]):
                issues.append(f'{fk.parent} 另有未列入本次清单的缺失外键')
    for table in missing:
        _table_body(table, objects['table', table][1])
        _require(('table', '_fk22_' + table) not in objects, '临时表名冲突')
    return dict(links=report, blocked=issues, rebuild=dict(missing))


def _rebuild(conn, table, clauses):
    name = _q(table)
    tmp = _q('_fk22_' + table)
    objects = _objects(conn)
    body = _table_body(table, objects['table', table][1])
    new_body = body[:-1] + ', ' + ', '.join(clauses) + ')'
    columns = ','.join(_q(r[1]) for r in conn.execute(f'PRAGMA table_info({name})'))
    # DROP TABLE also removes ANALYZE results. The same indexes and rows are restored.
    stats = []
    if ('table', 'sqlite_stat1') in objects:
        stats = conn.execute('SELECT tbl,idx,stat FROM sqlite_stat1 WHERE tbl=?', (table,)).fetchall()
    seq = None
    if ('table', 'sqlite_sequence') in objects:
        seq = conn.execute('SELECT seq FROM sqlite_sequence WHERE name=?', (table,)).fetchone()
    conn.execute(f'CREATE TABLE {tmp} {new_body}')
    conn.execute(f'INSERT INTO {tmp} ({columns}) SELECT {columns} FROM {name}')
    conn.execute(f'DROP TABLE {name}')
    conn.execute(f'ALTER TABLE {tmp} RENAME TO {name}')
    if ('table', 'sqlite_sequence') in objects:
        conn.execute('DELETE FROM sqlite_sequence WHERE name=?', (table,))
    if seq:
        conn.execute('INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)', (table, seq[0]))
    for (kind, _), (owner, sql) in objects.items():
        if owner == table and kind in ('index', 'trigger') and sql:
            conn.execute(sql)
    if stats:
        conn.executemany('INSERT INTO sqlite_stat1(tbl,idx,stat) VALUES (?,?,?)', stats)
    _require(_table_body(table, _objects(conn)['table', table][1]) == new_body,
             f'{table} 表定义意外变化')


def _compare(before, after, changed):
    original, current = _objects(before), _objects(after)
    _require(original.keys() == current.keys(), '数据库对象清单变化')
    counts = {}
    for (kind, name), definition in original.items():
        if kind != 'table' or name not in changed:
            _require(current[kind, name] == definition, f'{name} 结构变化')
        if kind == 'view':
            after.execute(f'SELECT * FROM {_q(name)} LIMIT 0')
        if kind != 'table':
            continue
        # Include SQLite storage types in the comparison, not just numeric equality.
        fields = [r[1] for r in before.execute(f'PRAGMA table_xinfo({_q(name)})')]
        columns = ','.join(_q(col) for col in fields)
        types = ','.join(f'typeof({_q(col)})' for col in fields)
        order = 'id' if 'id' in fields else columns
        sql = f'SELECT {columns},{types} FROM {_q(name)} ORDER BY {order}'
        left, right = before.execute(sql), after.execute(sql)
        count = 0
        while True:
            rows = left.fetchmany(128)
            _require(rows == right.fetchmany(128), f'{name} 原记录变化')
            if not rows:
                break
            count += len(rows)
        counts[name] = count
    return counts


def _space(target, backup, size):
    required = defaultdict(int)
    for folder, factor in ((target.parent, 3), (backup.parent, 2)):
        device = folder.stat().st_dev
        required[device] += factor * size + 16 * 1024**2
        _require(shutil.disk_usage(folder).free >= required[device], '磁盘空间不足')


def _backup(source, backup):
    with backup.open('xb'):
        pass
    with closing(sqlite3.connect(backup)) as copy:
        source.backup(copy)
        _check(copy)
        _compare(source, copy, set())


def _migrate(conn, original, plan):
    # Only this disposable offline connection may suspend FK execution during DROP.
    conn.execute('PRAGMA foreign_keys=ON')
    _require(conn.execute('PRAGMA foreign_keys').fetchone() == (1,), '数据库不支持外键')
    try:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute('PRAGMA legacy_alter_table=ON')
        conn.execute('BEGIN EXCLUSIVE')
        _require(_plan(conn) == plan, '备份后结构或引用数量发生变化')
        _compare(original, conn, set())
        for name, clauses in plan['rebuild'].items():
            _rebuild(conn, name, clauses)
        result = _plan(conn)
        _require(not result['blocked'] and not result['rebuild'], '约束复核失败')
        counts = _compare(original, conn, plan['rebuild'])
        conn.commit()
        return counts
    finally:
        if conn.in_transaction:
            conn.rollback()
        conn.execute('PRAGMA legacy_alter_table=OFF')
        conn.execute('PRAGMA foreign_keys=ON')
        _require(conn.execute('PRAGMA foreign_keys').fetchone() == (1,), '外键未恢复')


def _apply(target, backup):
    _require(backup and backup.is_absolute() and backup.parent.is_dir(), '请提供新备份绝对路径')
    _require(not backup.is_symlink() and backup.resolve() == backup, '备份路径不可包含链接或别名')
    _require(not any(os.path.lexists(str(backup) + s) for s in ('', '-journal', '-shm', '-wal')),
             '备份或其旁文件已存在')
    _require(str(backup).casefold() not in {str(target).casefold() + s for s in ('-wal', '-journal', '-shm')},
             '不能使用数据库旁文件作为备份')
    _require(backup != target.with_name('.' + target.name + '.wms.lock'), '备份路径与运行锁冲突')
    with acquire_database_lease(target):
        _require(not _db_locked(target), '数据库仍被占用')
        with closing(_read(target)) as source:
            plan = _plan(source)
            if plan['blocked'] or not plan['rebuild']:
                return plan
            size = source.execute('PRAGMA page_count').fetchone()[0] * source.execute('PRAGMA page_size').fetchone()[0]
            _space(target, backup, size)
            _backup(source, backup)
        ledger = compute_reconciliation_summary(backup)[2]
        _require(not any(ledger[key] for key in ('global_diff', 'warehouse_diff', 'bin_diff', 'source_diff')),
                 '备份账务存在差异，请人工核对')
        _require(not _db_locked(target), '备份后数据库被占用')
        with closing(_read(backup)) as original:
            with closing(sqlite3.connect(target.as_uri() + '?mode=rw', uri=True, timeout=0)) as conn:
                counts = _migrate(conn, original, plan)
            # The commit is durable now. A failure here requires offline review, not a blind retry.
            try:
                with closing(_read(target)) as check:
                    _require(check.execute('PRAGMA foreign_keys').fetchone() == (1,), '新连接外键未启用')
                    final = _plan(check)
                    _require(not final['blocked'] and not final['rebuild'], '提交后约束不完整')
                    _compare(original, check, plan['rebuild'])
                _require(compute_reconciliation_summary(target)[2] == ledger, '提交后账务变化')
            except Exception as exc:
                raise RuntimeError('已提交，复验异常，保持停服并核对备份恢复方案') from exc
        return dict(**plan, after=final['links'], unchanged_rows=counts, ledger=ledger,
                    integrity_check='ok', foreign_key_check=0, committed=True)


def main(argv=None):
    """test: tests/test_repair_wms_foreign_keys.py::test_full_repair_and_repeat"""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup', type=Path)
    args = parser.parse_args(argv)
    start = time.monotonic()
    try:
        _require(args.db.is_absolute() and args.db.is_file() and args.db.resolve() == args.db
                 and args.db.stat().st_nlink == 1, '必须指定独立数据库文件的真实绝对路径')
        if args.apply:
            result = _apply(args.db, args.backup)
        else:
            with closing(_read(args.db)) as source:
                result = _plan(source)
        result.update(mode='apply' if args.apply else 'preview', seconds=round(time.monotonic()-start, 3))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result['blocked'] else 0
    except (OSError, RuntimeError, ValueError, sqlite3.Error, KeyError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
