"""存量 SQLite 维护，仅由显式调用执行。"""
import os

from sqlite_startup import _maintenance_logger, _resolve_sqlite_db_path
from sqlite_startup import _sqlite_table_has_print_job


def ensure_print_job_columns(db_path: str | None = None):
    """启动期无条件补齐 print_job 表的迁移列（BUG-2026-08-20-001）。

    start_wms_offline.bat / start_wms_auto.bat 默认设置 WMS_NO_DB_TOUCH=1，
    start_wms_offline.bat 强制先跑 fix_db_columns.py、但 fix_db_columns.py
    没有 print_job 补列，start_wms_auto.bat 连 fix_db_columns.py 都不跑；
    而 auto_migrate_database() 也被 WMS_NO_DB_TOUCH=1 跳过。三者叠加导致
    print_job 缺 printing_started_at / workstation_id / printer_id /
    route_rule_id / source_event 列的线上库即使重启也无法补列，打印代理
    claim 一直报 no such column。

    本函数仿照 backfill_empty_warehouse_documents，用独立 sqlite 连接、
    独立于 schema 迁移开关无条件执行、幂等（只补缺失列），保证
    start_wms_*.bat（WMS_NO_DB_TOUCH=1）与正常启动两种情况都能补列。
    列片段与 auto_migrate_database() 的 ALTER 语句保持一致。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            return
        if not _sqlite_table_has_print_job(db_path):
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')
        cur.execute("PRAGMA table_info(print_job)")
        cols = {r['name'] for r in cur.fetchall()}
        _print_migrations = (
            # (列名, ALTER 语句)
            ('workstation_id', 'ALTER TABLE print_job ADD COLUMN workstation_id INTEGER'),
            ('printer_id', 'ALTER TABLE print_job ADD COLUMN printer_id INTEGER'),
            ('route_rule_id', 'ALTER TABLE print_job ADD COLUMN route_rule_id INTEGER'),
            ("source_event", "ALTER TABLE print_job ADD COLUMN source_event VARCHAR(30) DEFAULT 'manual'"),
            ("printing_started_at", "ALTER TABLE print_job ADD COLUMN printing_started_at DATETIME"),
            ("lease_token", "ALTER TABLE print_job ADD COLUMN lease_token VARCHAR(128)"),
        )
        added = False
        for col, stmt in _print_migrations:
            if col not in cols:
                cur.execute(stmt)
                added = True
        if added:
            conn.commit()
            _maintenance_logger().info('[DB] print_job 已补缺列（含 printing_started_at）')
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_print_job_columns 补列失败: {e}', exc_info=True)
        except Exception:
            pass
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def ensure_excel_print_template_table(db_path: str | None = None):
    """启动期无条件创建 excel_print_template 表（BUG-2026-08-22-001）。

    ExcelPrintTemplate 模型只挂在 db.create_all()（initialize_database）里，
    而 start_wms_offline.bat / start_wms_auto.bat 默认 WMS_NO_DB_TOUCH=1 会
    跳过 initialize_database()/auto_migrate_database()，强制运行的
    fix_db_columns.py 又不含该表——功能上线前创建的存量库重启也建不出表，
    打开「Excel打印模板中心」（/print_templates）即抛
    no such table: excel_print_template → 500。

    本函数仿照 ensure_print_job_columns，用独立 sqlite 连接、独立于迁移
    开关无条件执行、幂等（CREATE TABLE/INDEX IF NOT EXISTS），已有表与
    数据一律不动。列定义与 ExcelPrintTemplate 模型保持一致。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            # 全新部署：库文件都还没有，交给 initialize_database/create_all 建全量表
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        cur = conn.cursor()
        cur.execute('PRAGMA busy_timeout=60000')
        exists = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='excel_print_template'"
        ).fetchone()
        if exists:
            return
        # 表名/列名均为固定白名单标识符（非用户输入），无注入风险。
        cur.execute(
            'CREATE TABLE IF NOT EXISTS excel_print_template ('
            'id INTEGER PRIMARY KEY, '
            'name VARCHAR(100) NOT NULL, '
            'target_type VARCHAR(30) NOT NULL, '
            'target_code VARCHAR(80) NOT NULL, '
            "template_type VARCHAR(20) NOT NULL DEFAULT 'excel', "
            'excel_template_path VARCHAR(500) NOT NULL, '
            'is_default BOOLEAN, '
            'created_at DATETIME, '
            'updated_at DATETIME)'
        )
        cur.execute(
            'CREATE INDEX IF NOT EXISTS ix_excel_print_template_target_type '
            'ON excel_print_template (target_type)'
        )
        cur.execute(
            'CREATE INDEX IF NOT EXISTS ix_excel_print_template_target_code '
            'ON excel_print_template (target_code)'
        )
        conn.commit()
        _maintenance_logger().info('[DB] excel_print_template 缺表已补建')
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_excel_print_template_table 建表失败: {e}', exc_info=True)
        except Exception:
            pass
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def ensure_department_table(db_path: str | None = None):
    """启动期无条件创建 department 表（BUG-2026-09-12，移动端领料部门/领料人）。

    Department 模型只挂在 db.create_all()（initialize_database）里，而
    start_wms_*.bat 默认 WMS_NO_DB_TOUCH=1 会跳过它，fix_db_columns.py
    又完全不含该表——功能上线前创建的存量库重启也建不出表，打开移动端
    「扫码出库」拉取部门列表（GET /api/departments）即抛
    no such table: department → 500。

    仿照 ensure_excel_print_template_table：独立 sqlite 连接、独立于迁移开关
    无条件执行、幂等（CREATE TABLE / INDEX IF NOT EXISTS），已有表与数据
    一律不动。列定义与 Department 模型保持一致。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            # 全新部署：库文件都还没有，交给 initialize_database/create_all 建全量表
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        cur = conn.cursor()
        cur.execute('PRAGMA busy_timeout=60000')
        exists = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='department'"
        ).fetchone()
        if exists:
            return
        # 表名/列名均为固定白名单标识符（非用户输入），无注入风险。
        cur.execute(
            'CREATE TABLE IF NOT EXISTS department ('
            'id INTEGER PRIMARY KEY, '
            'code VARCHAR(50) NOT NULL UNIQUE, '
            'name VARCHAR(100) NOT NULL UNIQUE, '
            'status VARCHAR(20), '
            'remark VARCHAR(200), '
            'created_at DATETIME)'
        )
        conn.commit()
        _maintenance_logger().info('[DB] department 缺表已补建（BUG-2026-09-12）')
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_department_table 建表失败: {e}', exc_info=True)
        except Exception:
            pass
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def ensure_outbound_department_columns(db_path: str | None = None):
    """启动期无条件补齐移动端领料部门/领料人相关列（BUG-2026-09-12）。

    out_order.department_id / out_order.picker 与 employee.department_id
    三列只在 auto_migrate_database() 里 ADD，WMS_NO_DB_TOUCH=1 时存量库
    重启补不上：移动端提交出库单写 department_id/picker 即
    no such column: out_order.department_id，员工按部门过滤
    （GET /api/employees?department_id=）即 no such column: employee.department_id。

    与 ensure_sales_return_source_columns 同理：独立 sqlite 连接、独立于
    迁移开关无条件执行、幂等补列，列定义与 auto_migrate_database 逐字一致。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')

        _dept_column_migrations = (
            ('out_order', 'PRAGMA table_info(out_order)', (
                ('department_id',
                 'ALTER TABLE out_order ADD COLUMN department_id INTEGER'),
                ('picker',
                 'ALTER TABLE out_order ADD COLUMN picker VARCHAR(50)'),
            )),
            ('employee', 'PRAGMA table_info(employee)', (
                ('department_id',
                 'ALTER TABLE employee ADD COLUMN department_id INTEGER'),
            )),
        )
        added_cols = []
        for _tbl, _pragma, _col_stmts in _dept_column_migrations:
            exists = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (_tbl,),
            ).fetchone()
            if not exists:
                continue
            cur.execute(_pragma)
            cols = {r['name'] for r in cur.fetchall()}
            if not cols:
                continue
            for _col, _stmt in _col_stmts:
                if _col in cols:
                    continue
                cur.execute(_stmt)
                cols.add(_col)
                added_cols.append(f'{_tbl}.{_col}')
        if added_cols:
            conn.commit()
            _maintenance_logger().info(
                '[DB] 领料部门/领料人已补缺列（BUG-2026-09-12）: %s' % ', '.join(added_cols))
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_outbound_department_columns 补列失败: {e}', exc_info=True)
        except Exception:
            pass
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
