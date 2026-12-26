"""存量 SQLite 维护，仅由显式调用执行。"""
import os

from sqlite_startup import _maintenance_logger, _resolve_sqlite_db_path


def ensure_stock_transaction_warehouse_id_column(db_path: str | None = None):
    """启动期无条件补齐 stock_transaction.warehouse_id 列（BUG-2026-08-28-004）。

    背景：BUG-2026-08-27-005 把台账/月报/库存汇总的仓库过滤切换到
    ``StockTransaction.warehouse_id`` 外键精确命中，列只在
    ``auto_migrate_database()`` 里 ADD COLUMN。而
    ``start_wms_offline.bat``/``start_wms_auto.bat`` 默认设置
    ``WMS_NO_DB_TOUCH=1``，``auto_migrate_database()`` 与
    ``backfill_stock_txn_warehouse_id()`` 都被
    ``startup_db_upgrade_disabled()`` 跳过——存量生产库重启也无法补列，
    ``_warehouse_scoped_txn_condition`` 构造 SQL 使用 ``warehouse_id``
    时报 ``sqlite3.OperationalError: no such column: stock_transaction.warehouse_id``，
    库存台账 / 仓库月报 / 库存汇总按仓库查询 500。

    本函数仿照 ``ensure_print_job_columns``：用独立 sqlite 连接、独立于
    迁移开关无条件执行、幂等（PRAGMA table_info 判断列存在则不 ALTER），
    列片段与 ``auto_migrate_database()`` 的 ALTER 语句保持一致
    （SQLite ALTER 不支持外键，仅加 INTEGER 列 + 索引；F3.1 起全走
    ``auto_migrate_database()``，Alembic 已废弃）。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            # 全新部署：库文件还没建，交给 initialize_database/create_all 建全量表
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')
        exists = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_transaction'"
        ).fetchone()
        if not exists:
            # 表不存在 → 全新库，交给 create_all 建表
            return
        cur.execute("PRAGMA table_info(stock_transaction)")
        cols = {r['name'] for r in cur.fetchall()}
        if 'warehouse_id' not in cols:
            cur.execute('ALTER TABLE stock_transaction ADD COLUMN warehouse_id INTEGER')
            conn.commit()
            _maintenance_logger().info(
                '[DB] stock_transaction 已补 warehouse_id 列（BUG-2026-08-28-004）')
        # 索引始终幂等创建（已有则不动）
        cur.execute(
            'CREATE INDEX IF NOT EXISTS idx_stock_txn_warehouse_id '
            'ON stock_transaction(warehouse_id)'
        )
        conn.commit()
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_stock_transaction_warehouse_id_column 补列失败: {e}',
                exc_info=True)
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


def ensure_inventory_check_columns(db_path: str | None = None):
    """启动期无条件补齐盘点域迁移列（BUG-2026-09-05-001）。

    背景：INV-BATCH-001-A / INV-BATCH-002 引入的批次冻结与行级盘点归属列
    （inventory_check.frozen_at、inventory_check_item.counted_by /
    counted_at / area、inventory_check_scan.check_id、
    inventory_check_scan_item.area）只在 ``auto_migrate_database()`` 里
    ADD COLUMN。而 ``start_wms_offline.bat`` 等启动脚本默认
    ``WMS_NO_DB_TOUCH=1``，``auto_migrate_database()`` 被
    ``startup_db_upgrade_disabled()`` 跳过，``fix_db_columns.py`` 又完全不含
    盘点表补列——存量生产库重启也补不上，物料编辑保存时级联统计查询
    ``InventoryCheckItem.query.filter_by(material_id=id)`` 命中缺列直接
    ``sqlite3.OperationalError: no such column:
    inventory_check_item.counted_by`` → 编辑物料 500。

    本函数仿照 ``ensure_print_job_columns`` /
    ``ensure_stock_transaction_warehouse_id_column``：独立 sqlite 连接、
    独立于迁移开关无条件执行、幂等（PRAGMA table_info 判断已存在则不
    ALTER），列片段与 ``auto_migrate_database()`` 的 ALTER 语句逐字一致。

    R6：该根因（迁移列只在 auto_migrate_database 里 ADD）已实证复发 4 次
    （print_job / stock_transaction / excel_print_template / 本处），故此处
    一次性覆盖盘点域全部新增列，而非只补报错的那一列。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            # 全新部署：库文件还没建，交给 initialize_database/create_all 建全量表
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')
        # (表名, 列信息语句, ((列名, ALTER 语句), ...))
        # 表名/列名均为本文件固定白名单标识符（非用户输入），无注入风险。
        _check_column_migrations = (
            ('inventory_check', 'PRAGMA table_info(inventory_check)', (
                ('frozen_at',
                 'ALTER TABLE inventory_check ADD COLUMN frozen_at DATETIME'),
            )),
            ('inventory_check_item', 'PRAGMA table_info(inventory_check_item)', (
                ('counted_by',
                 'ALTER TABLE inventory_check_item ADD COLUMN counted_by INTEGER'),
                ('counted_at',
                 'ALTER TABLE inventory_check_item ADD COLUMN counted_at DATETIME'),
                ('area',
                 "ALTER TABLE inventory_check_item ADD COLUMN area VARCHAR(100) DEFAULT ''"),
            )),
            ('inventory_check_scan', 'PRAGMA table_info(inventory_check_scan)', (
                ('check_id',
                 'ALTER TABLE inventory_check_scan ADD COLUMN check_id INTEGER'),
            )),
            ('inventory_check_scan_item', 'PRAGMA table_info(inventory_check_scan_item)', (
                ('area',
                 "ALTER TABLE inventory_check_scan_item ADD COLUMN area VARCHAR(100) DEFAULT ''"),
                ('batch_item_id',
                 'ALTER TABLE inventory_check_scan_item ADD COLUMN batch_item_id INTEGER REFERENCES inventory_check_item(id) ON DELETE SET NULL'),
                ('created_batch_item',
                 'ALTER TABLE inventory_check_scan_item ADD COLUMN created_batch_item BOOLEAN'),
            )),
        )
        added_cols = []
        for _tbl, _pragma, _col_stmts in _check_column_migrations:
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
                '[DB] 盘点域已补缺列（BUG-2026-09-05-001）: %s' % ', '.join(added_cols))
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_inventory_check_columns 补列失败: {e}', exc_info=True)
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


def ensure_material_status_column(db_path: str | None = None):
    """启动期无条件补齐 material.status（停用功能，2026-09-25）。

    为什么必须单独有一个 ensure 函数、不能只写在 auto_migrate_database() 里：
    ``start_wms_offline.bat`` / ``start_wms_auto.bat`` 默认设置
    ``WMS_NO_DB_TOUCH=1``，``auto_migrate_database()`` 会被
    ``startup_db_upgrade_disabled()`` 整体跳过。只写在里面，存量生产库重启后
    补不上这一列，物料列表一查 status 就 500（no such column: material.status）。
    这个根因在仓里已经复发过 5 次（in_order.source_sales_order_id、
    print_job、stock_transaction.warehouse_id、inventory_check_*…），
    注释里都留了记录，别再踩第 6 次。

    仿照 ensure_inventory_check_columns：独立 sqlite 连接、独立于迁移开关
    无条件执行、幂等（PRAGMA table_info 判断列存在则不 ALTER），列定义与
    auto_migrate_database() 里的 ALTER 逐字一致。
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

        exists = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='material'"
        ).fetchone()
        if not exists:
            return  # 全新库，交给 create_all 建表
        cur.execute('PRAGMA table_info(material)')
        cols = {r['name'] for r in cur.fetchall()}
        if not cols:
            return
        added = False
        added_location = False
        if 'status' not in cols:
            cur.execute(
                "ALTER TABLE material ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'active'")
            added = True
        if 'storage_location' not in cols:
            cur.execute(
                "ALTER TABLE material ADD COLUMN storage_location VARCHAR(100)")
            added_location = True
        cur.execute(
            "UPDATE material SET status='active' WHERE status IS NULL OR TRIM(status)=''")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_material_status ON material(status)")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_material_storage_location ON material(storage_location)")
        conn.commit()
        if added:
            _maintenance_logger().info('[DB] 已补 material.status 列（物料停用功能）')
        if added_location:
            _maintenance_logger().info('[DB] 已补 material.storage_location 列（物料存放库位，选填）')
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_material_status_column 补列失败: {e}', exc_info=True)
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


def ensure_material_dedupe_unique_index(db_path: str | None = None):
    """建「一个物料只允许一个物料编号」的数据库级唯一索引。

    返回 (ok, conflicts)：
      ok=True  —— 索引已存在或刚建好，数据库层已物理杜绝一物两码
      ok=False —— 存量还有一物两码，索引建不上；conflicts 列出冲突组，先去合并

    为什么选唯一索引而不是 CHECK / 触发器：CHECK 约束不能跨行聚合（做不到
    "全表里这个键只出现一次"）；触发器每次写入都要 SUM 全表，且存量脏数据未知，
    会把整库写锁死。唯一索引是数据库原生、写入零额外成本、且可即时验证的做法。

    与 ensure_material_status_column 同一套范式：独立 sqlite 连接、独立于迁移
    开关无条件执行、幂等（IF NOT EXISTS）。存量库还有重复时**不报错**，只是
    建不上 —— 等合并完再建，否则一启动就炸。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return False, []
        if not os.path.exists(db_path):
            return False, []
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')
        exists = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='material'"
        ).fetchone()
        if not exists:
            return False, []
        from services.material_lookup import MATERIAL_DEDUPE_CONFLICT_SQL, MATERIAL_DEDUPE_UNIQUE_INDEX_DDL
        conflicts = [dict(r) for r in cur.execute(
            MATERIAL_DEDUPE_CONFLICT_SQL.format(limit=50)).fetchall()]
        if conflicts:
            _maintenance_logger().warning(
                '[DB] 存量仍有 %d 组一物多码，未建 material 判重唯一索引；'
                '合并后再启动会自动补建', len(conflicts))
            return False, conflicts
        cur.execute(MATERIAL_DEDUPE_UNIQUE_INDEX_DDL)
        conn.commit()
        return True, []
    except Exception as e:  # noqa: BLE001
        try:
            _maintenance_logger().error(
                f'ensure_material_dedupe_unique_index 失败: {e}', exc_info=True)
        except Exception:  # noqa: BLE001
            pass
        if conn is not None:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
        return False, []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
