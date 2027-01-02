"""存量 SQLite 维护，仅由显式调用执行。"""
import os

from sqlite_startup import _maintenance_logger, _resolve_sqlite_db_path
from legacy_stock_tables import _backfill_opening_stock_docs, _create_opening_stock_doc_table


def ensure_opening_stock_doc_table(db_path: str | None = None):
    """启动期无条件创建 opening_stock_doc 单据头表并回填历史单据（BUG-2026-09-16-006）。

    背景：ARCH-OS-DOC-01 期初库存多单据化引入单据头表 ``opening_stock_doc``，
    建表只发生在 ``db.create_all()`` / ``auto_migrate_database()``（Step 1），
    历史行归单只在 ``auto_migrate_database()``（Step 5）。而
    ``start_wms_offline.bat`` / ``start_wms_auto.bat`` 默认 ``WMS_NO_DB_TOUCH=1``
    会把迁移整体跳过；``ensure_opening_stock_doc_columns()`` 只补了
    ``opening_stock.doc_id`` **列**、没建**表**。于是「功能上线前建的存量库 +
    WMS_NO_DB_TOUCH=1 重启」叠加态下表根本不存在，打开期初库存单据列表
    （/opening_stock）、首/上/下/末导航、单据新增/编辑/删除等所有消费点即抛
    ``no such table: opening_stock_doc`` → 500。R6 同根因历史：
    BUG-2026-08-22-001（缺 excel_print_template 表）、BUG-2026-09-12（缺
    department 表）——均为"建表只在迁移里、迁移被开关跳过"。

    仿照 ``ensure_excel_print_template_table``：独立 sqlite 连接、独立于迁移
    开关无条件执行、幂等。要点：
    - 建表 DDL 与历史回填均复用 ``auto_migrate_database()`` 抽出的公共函数
      （``_create_opening_stock_doc_table`` / ``_backfill_opening_stock_docs``），
      两处同一实现，避免口径漂移（R6）；
    - 必须回填：只建空表会让单据列表"能打开但空空如也"，用户的历史期初在
      界面上等同于消失（数据没丢，但会误认丢失而重复录入）；
    - 老库 ``UNIQUE(material_id, warehouse_id)`` 的 12 步重建仍属
      ``auto_migrate_database()`` 职责（天然要求迁移开关未开），这里不碰；
      同理 ``uix_opening_stock_line_doc`` 唯一索引只由迁移创建——极端脏数据
      （同 (日期,仓库) 下重复 (物料,仓库) 行）会让建唯一索引失败，若在兜底
      路径创建会连累建表整体回滚、500 依旧；
    - 失败仅记日志不阻断启动（R4：busy_timeout=60000，锁冲突下次启动重试）。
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

        def _tbl_exists(name):
            return cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (name,),
            ).fetchone() is not None

        changed = False
        # --- 1) 单据头表（与迁移同一 DDL，幂等） ---
        if not _tbl_exists('opening_stock_doc'):
            _create_opening_stock_doc_table(cur)
            changed = True

        if _tbl_exists('opening_stock'):
            # --- 2) doc_id 列兜底（与 ensure_opening_stock_doc_columns 同口径，
            #        使本函数独立可用、与注册顺序无关） ---
            cur.execute('PRAGMA table_info(opening_stock)')
            os_cols = {r['name'] for r in cur.fetchall()}
            if os_cols and 'doc_id' not in os_cols:
                cur.execute('ALTER TABLE opening_stock ADD COLUMN doc_id INTEGER')
                os_cols.add('doc_id')
                changed = True
            if 'doc_id' in os_cols:
                # --- 3) 明细行 doc_id 查询索引（非唯一，与迁移同名幂等） ---
                cur.execute(
                    'CREATE INDEX IF NOT EXISTS idx_opening_stock_doc '
                    'ON opening_stock(doc_id)')
                # --- 4) 历史行按 (建账日期, 仓库) 归单（与迁移同一实现，幂等） ---
                backfilled = _backfill_opening_stock_docs(cur)
                if backfilled:
                    changed = True
                    _maintenance_logger().warning(
                        '[DB] 期初库存历史已按 (建账日期, 仓库) 归集为 %s 张单据'
                        '（BUG-2026-09-16-006 兜底）；未归单行（日期为空）保留 doc_id 为空',
                        backfilled,
                    )
        if changed:
            conn.commit()
            _maintenance_logger().info(
                '[DB] opening_stock_doc 缺表已补建/历史已归单（BUG-2026-09-16-006）')
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_opening_stock_doc_table 建表/回填失败: {e}', exc_info=True)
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


def cleanup_dangling_opening_stock_transactions(db_path: str | None = None):
    """启动期无条件清理指向已删除期初明细行的悬挂库存流水（BUG-2026-09-16-007）。

    背景：BUG-2026-09-16-007 之前，删除期初单据/明细行走的是"追加一条
    quantity=-N 回冲流水"，明细行物理删除后，其 +N/-N 流水仍留在
    stock_transaction 里——库存台账继续显示单据编号 opening_stock-<id>
    指向不存在明细行的记录（用户原话：期初库存被我删除了怎么还有单据，
    搞得乱七八糟的）。新口径"删除了就没有流水"只约束此后的删除路径，
    历史遗留的悬挂流水必须由本函数统一清一次。

    口径：reference_type='opening_stock' 且 reference_id 已不在
    opening_stock 表中的流水一律物理删除（幂等，存量清完后每次启动 0 条）。

    唯一例外（误删防护）：routes/material.py「新增物料带初始库存」的审计流水
    复用 reference_type='opening_stock'，但 reference_id 是 **material.id**
    而非明细行 id（remark='新增物料初始库存'），物料还在、流水合法，必须按
    remark 排除——仅靠 id 域无法区分（material.id 与 opening_stock.id 可能
    撞号）。

    仿 ensure_* 系列：独立 sqlite 连接、独立于迁移开关无条件执行、幂等、
    busy_timeout=60000，失败仅记日志不阻断启动（R4）。
    """
    conn = None
    try:
        if db_path is None:
            db_path = _resolve_sqlite_db_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            # 全新部署：库文件还没建，无历史悬挂流水可清
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        cur = conn.cursor()
        cur.execute('PRAGMA busy_timeout=60000')
        for tbl in ('stock_transaction', 'opening_stock'):
            exists = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (tbl,),
            ).fetchone()
            if not exists:
                return
        # 这里独立于应用连接池。启用新表的删除级联，避免悬挂期初的旧映射被复用流水号误认。
        if cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_transaction_trace'").fetchone():
            cur.execute('PRAGMA foreign_keys=ON')
        cur.execute(
            "DELETE FROM stock_transaction "
            "WHERE reference_type = 'opening_stock' "
            "AND (remark IS NULL OR remark != '新增物料初始库存') "
            "AND reference_id NOT IN (SELECT id FROM opening_stock)"
        )
        removed = cur.rowcount or 0
        if removed:
            conn.commit()
            _maintenance_logger().info(
                '[DB] 期初库存已清理 %s 条指向已删除明细行的悬挂流水'
                '（BUG-2026-09-16-007）', removed)
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'cleanup_dangling_opening_stock_transactions 清理失败: {e}',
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


def ensure_opening_stock_doc_columns(db_path: str | None = None):
    """启动期无条件补齐 ARCH-OS-DOC-01 的 opening_stock.doc_id 列。

    背景：期初库存多单据化给 ``opening_stock`` 加了 ``doc_id``（指向单据头
    ``opening_stock_doc``），该列原本**只**在 ``auto_migrate_database()`` 里
    ADD。而 ``start_wms_offline.bat`` / ``start_wms_auto.bat`` 默认设置
    ``WMS_NO_DB_TOUCH=1``，``auto_migrate_database()`` 被
    ``startup_db_upgrade_disabled()`` 整体跳过；兜底的
    ``app/fix_db_columns.py`` 也不含这一列（start_wms_auto.bat 更是连
    fix_db_columns 都不跑）。存量生产库重启后补不上，打开期初库存页 /
    首上下末导航一查 ``opening_stock.doc_id`` 即 500：
        sqlalchemy.exc.OperationalError: (sqlite3.OperationalError)
        no such column: opening_stock.doc_id

    仿照 ``ensure_sales_return_source_columns``：独立 sqlite 连接、独立于迁移
    开关无条件执行、幂等（PRAGMA table_info 判断列存在则不 ALTER），列定义与
    ``auto_migrate_database()`` 的 ALTER 一致（SQLite ALTER 不支持外键，仅
    加列；F3.1 起全走 auto_migrate_database()，Alembic 已废弃）。

    注意：这里只补**列**。旧库还带 ``UNIQUE(material_id, warehouse_id)`` 约束，
    需要重建表（auto_migrate_database 里的 12 步重建），那条路径天然要求
    ``WMS_NO_DB_TOUCH`` 未开启，不在本函数职责内。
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

        added_cols = []
        _migrations = (
            ('opening_stock', 'PRAGMA table_info(opening_stock)', (
                ('doc_id', 'ALTER TABLE opening_stock ADD COLUMN doc_id INTEGER'),
            )),
        )
        for _tbl, _pragma, _col_stmts in _migrations:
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
                '[DB] 期初库存单据已补缺列（ARCH-OS-DOC-01）: %s' % ', '.join(added_cols))
    except Exception as e:
        try:
            _maintenance_logger().error(
                f'ensure_opening_stock_doc_columns 补列失败: {e}', exc_info=True)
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
