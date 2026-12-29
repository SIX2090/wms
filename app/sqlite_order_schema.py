"""存量 SQLite 维护，仅由显式调用执行。"""
import os

from sqlite_startup import _maintenance_logger, _resolve_sqlite_db_path


def ensure_sales_return_source_columns(db_path: str | None = None):
    """启动期无条件补齐 P1-5 销售退货入库的来源销售订单列（BUG-2026-09-12，R6 第 5 次复发）。

    背景：P1-5「销售退货入库」给 ``in_order`` 加了 source_sales_order_id /
    source_sales_order_no、给 ``in_order_item`` 加了 source_sales_order_item_id，
    三列**只**在 ``auto_migrate_database()`` 里 ADD。而
    ``start_wms_offline.bat`` / ``start_wms_auto.bat`` 默认设置
    ``WMS_NO_DB_TOUCH=1``，``auto_migrate_database()`` 被
    ``startup_db_upgrade_disabled()`` 整体跳过；兜底的
    ``app/fix_db_columns.py`` 当时也没同步这三列（start_wms_auto.bat 更是连
    fix_db_columns 都不跑）。存量生产库重启后补不上，首页
    ``index()`` 一执行 ``InOrder.query.filter_by(status='pending').count()``
    即 500：
        sqlalchemy.exc.OperationalError: (sqlite3.OperationalError)
        no such column: in_order.source_sales_order_id

    仿照 ``ensure_inventory_check_columns``：独立 sqlite 连接、独立于迁移开关
    无条件执行、幂等（PRAGMA table_info 判断列存在则不 ALTER），列定义与
    ``auto_migrate_database()`` 的 ALTER 逐字一致（SQLite ALTER 不支持外键，
    仅加列；F3.1 起全走 auto_migrate_database()，Alembic 已废弃）。

    注意：本函数是**唯一能自愈存量库**的路径——fix_db_columns.py 只在
    start_wms_offline.bat 里被调用，start_wms_auto.bat 不跑它。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            # 全新部署：库文件还没建，交给 create_all 建全量表
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')

        # 显式销售表维护。WMS_NO_DB_TOUCH 下不派发，生产升级仍须离线预检。
        _sales_return_column_migrations = (
            ('sales_order_item', 'PRAGMA table_info(sales_order_item)', (
                ('delivery_date', 'ALTER TABLE sales_order_item ADD COLUMN delivery_date DATE'),
            )),
            ('in_order', 'PRAGMA table_info(in_order)', (
                ('source_sales_order_id',
                 'ALTER TABLE in_order ADD COLUMN source_sales_order_id INTEGER'),
                ('source_sales_order_no',
                 'ALTER TABLE in_order ADD COLUMN source_sales_order_no VARCHAR(50)'),
            )),
            ('in_order_item', 'PRAGMA table_info(in_order_item)', (
                ('source_sales_order_item_id',
                 'ALTER TABLE in_order_item ADD COLUMN source_sales_order_item_id INTEGER'),
            )),
        )
        added_cols = []
        for _tbl, _pragma, _col_stmts in _sales_return_column_migrations:
            exists = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (_tbl,),
            ).fetchone()
            if not exists:
                # 表不存在 → 全新库，交给 create_all 建表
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
            if 'sales_order_item.delivery_date' in added_cols:
                _maintenance_logger().info('[DB] 销售明细已补缺列: sales_order_item.delivery_date')
                added_cols.remove('sales_order_item.delivery_date')
            if added_cols:
                _maintenance_logger().info(
                    '[DB] 销售退货入库已补缺列（BUG-2026-09-12）: %s' % ', '.join(added_cols))
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_sales_return_source_columns 补列失败: {e}', exc_info=True)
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


def ensure_purchase_return_source_columns(db_path: str | None = None):
    """启动期无条件补齐 P1-7 采购退货出库的来源采购入库单列（仿 ensure_sales_return_source_columns）。

    背景：P1-7「采购退货出库」给 ``out_order`` 加了 source_in_order_id /
    source_in_order_no、给 ``out_order_item`` 加了 source_in_order_item_id，
    三列在 ``auto_migrate_database()`` 里 ADD。而
    ``start_wms_offline.bat`` / ``start_wms_auto.bat`` 默认设置
    ``WMS_NO_DB_TOUCH=1``，``auto_migrate_database()`` 被
    ``startup_db_upgrade_disabled()`` 整体跳过；兜底的
    ``app/fix_db_columns.py`` 又只在 start_wms_offline.bat 里被调用
    （start_wms_auto.bat 连它都不跑）。存量生产库重启后补不上，
    出库单详情页/列表一访问这些列即 500
    （sqlalchemy.exc.OperationalError: no such column: out_order.source_in_order_id）。

    仿照 ``ensure_sales_return_source_columns``：独立 sqlite 连接、独立于
    迁移开关**无条件执行**、幂等（PRAGMA table_info 判断列存在则不 ALTER），
    列定义与 ``auto_migrate_database()`` 的 ALTER 逐字一致（SQLite ALTER 不
    支持外键，仅加列；F3.1 起全走 auto_migrate_database()，Alembic 已废弃）。本函数是存量库唯一自愈路径。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            # 全新部署：库文件还没建，交给 create_all 建全量表
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')

        _purchase_return_column_migrations = (
            ('out_order', 'PRAGMA table_info(out_order)', (
                ('source_in_order_id',
                 'ALTER TABLE out_order ADD COLUMN source_in_order_id INTEGER'),
                ('source_in_order_no',
                 'ALTER TABLE out_order ADD COLUMN source_in_order_no VARCHAR(50)'),
                ('supplier_id',
                 'ALTER TABLE out_order ADD COLUMN supplier_id INTEGER'),
            )),
            ('out_order_item', 'PRAGMA table_info(out_order_item)', (
                ('source_in_order_item_id',
                 'ALTER TABLE out_order_item ADD COLUMN source_in_order_item_id INTEGER'),
            )),
        )
        added_cols = []
        for _tbl, _pragma, _col_stmts in _purchase_return_column_migrations:
            exists = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (_tbl,),
            ).fetchone()
            if not exists:
                # 表不存在 → 全新库，交给 create_all 建表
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
                '[DB] 采购退货出库已补缺列（P1-7）: %s' % ', '.join(added_cols))
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_purchase_return_source_columns 补列失败: {e}', exc_info=True)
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


def ensure_in_order_item_batch_columns(db_path: str | None = None):
    """启动期无条件补齐 P0 入库明细批次/有效期列（仿 ensure_sales_return_source_columns）。

    背景：P0 给 ``in_order_item`` 加了 batch_no / expiry_date，列在
    ``auto_migrate_database()`` 负责 ADD（Alembic 已废弃，F3.1），但
    ``start_wms_offline.bat`` / ``start_wms_auto.bat`` 默认
    ``WMS_NO_DB_TOUCH=1`` 会整体跳过 ``auto_migrate_database()``，
    且 start_wms_auto.bat 连 fix_db_columns.py 都不跑。存量生产库
    重启后补不上，入库单详情页一渲染 item.batch_no 即 500
    （no such column: in_order_item.batch_no）。

    独立 sqlite 连接、独立于迁移开关无条件执行、幂等（PRAGMA table_info
    判断列存在则不 ALTER）。列定义与 auto_migrate_database() /
    fix_db_columns.py 逐字一致（tests 断言防漂移）。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            # 全新部署：库文件还没建，交给 create_all 建全量表
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')

        _batch_column_migrations = (
            ('in_order_item', 'PRAGMA table_info(in_order_item)', (
                ('batch_no',
                 'ALTER TABLE in_order_item ADD COLUMN batch_no VARCHAR(50)'),
                ('expiry_date',
                 'ALTER TABLE in_order_item ADD COLUMN expiry_date DATE'),
            )),
        )
        added_cols = []
        for _tbl, _pragma, _col_stmts in _batch_column_migrations:
            exists = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (_tbl,),
            ).fetchone()
            if not exists:
                # 表不存在 → 全新库，交给 create_all 建表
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
                '[DB] 入库明细批次/有效期已补缺列（P0）: %s' % ', '.join(added_cols))
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_in_order_item_batch_columns 补列失败: {e}', exc_info=True)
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
