# -*- coding: utf-8 -*-
"""冻结的历史启动期 SQLite 迁移模块（自 app/app.py 原样迁出）。

本模块仅供存量 SQLite 数据库向后兼容，已冻结禁止新增列或新 DDL。
新增数据库结构变更统一走 scripts/upgrade_schema.py 与对应无条件 ensure_* 自愈函数。
"""
import logging
import os
import re
import sqlite3


def auto_migrate_database():
    """自动迁移数据库，添加缺失的字段"""
    # 每次读取当前入口的依赖，避免缓存前一次调用的库路径解析器。
    # 直接启动时入口为 __main__，不得重新导入 app 执行第二次初始化。
    deps = globals()
    if '_resolve_sqlite_db_path' not in deps:
        import sys
        entry = sys.modules.get('app') or sys.modules['__main__']
        deps = vars(entry)
    _resolve_sqlite_db_path = deps['_resolve_sqlite_db_path']
    conn = None
    try:
        # 优先使用 Flask config 中的数据库路径，避免与 SQLAlchemy 实际使用的数据库不一致
        db_path = _resolve_sqlite_db_path()
        if db_path is None:
            return
        if not os.path.exists(db_path):
            return

        app = deps['app']
        _create_opening_stock_doc_table = deps['_create_opening_stock_doc_table']
        _backfill_opening_stock_docs = deps['_backfill_opening_stock_docs']
        _opening_stock_legacy_unique_index = deps['_opening_stock_legacy_unique_index']
        _opening_stock_rebuild_table = deps['_opening_stock_rebuild_table']
        _location_inventory_rebuild_table = deps['_location_inventory_rebuild_table']

        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        cursor = conn.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA busy_timeout=60000')
        # Serialize startup schema inspection and DDL across worker processes.
        # Without this transaction two workers can both observe a missing column
        # and then race to execute the same ALTER TABLE statement.
        cursor.execute('BEGIN EXCLUSIVE')
        if cursor.execute(
            "SELECT 1 FROM sqlite_temp_master WHERE name COLLATE NOCASE IN (?, ?) LIMIT 1",
            ('opening_stock', 'location_inventory'),
        ).fetchone():
            raise RuntimeError('库存表被临时对象遮蔽，拒绝迁移')

        modified = False
        from sqlite_schema_checkpoint import SchemaOnlyCheckpoint
        schema_checkpoint = SchemaOnlyCheckpoint(conn)

        # BUG-2026-07-29-001: 全新空库上 out_order / in_order 等表还不存在，
        # PRAGMA table_info 返回空 columns 仍会进入 ALTER 分支并崩溃。
        # 用 SELECT name FROM sqlite_master 守卫，缺失表交给 db.create_all() 处理。
        def _table_exists(tbl):
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (tbl,),
            )
            return cursor.fetchone() is not None

        # AI-WMS-FILTER-003：查询性能索引（幂等）。
        # 新库由 db.create_all() 依 __table_args__ 建；老库在这里补，两边索引名一致，
        # CREATE INDEX IF NOT EXISTS 保证重复启动不会报错也不会重复建。
        # 说明：这些索引服务 JOIN / 排序 / 区间过滤，模糊搜索的 LIKE '%kw%'
        # 因前置通配符走不了 B-tree，不在优化范围内。
        _PERF_INDEX_DDL = (
            ('location_inventory', 'CREATE INDEX IF NOT EXISTS idx_location_inventory_wh_material ON location_inventory (warehouse_id, material_id)'),
            ('material', 'CREATE INDEX IF NOT EXISTS idx_material_supplier ON material (supplier_id)'),
            ('material', 'CREATE INDEX IF NOT EXISTS idx_material_unit ON material (unit_id)'),
            ('material', 'CREATE INDEX IF NOT EXISTS idx_material_created ON material (created_at)'),
            ('supplier', 'CREATE INDEX IF NOT EXISTS idx_supplier_created ON supplier (created_at)'),
            ('customer', 'CREATE INDEX IF NOT EXISTS idx_customer_created ON customer (created_at)'),
        )
        for _tbl, _ddl in _PERF_INDEX_DDL:
            if not _table_exists(_tbl):
                continue
            try:
                cursor.execute(_ddl)
                modified = True
            except Exception as _idx_exc:
                app.logger.warning('[DB] 索引创建失败（已跳过，不影响启动）: %s' % _idx_exc)

        # ===== ARCH-OS-DOC-01（2026-09-15）：期初库存多单据化迁移（幂等） =====
        # 需求：期初库存要能"做几张单"（多仓库/多物料/多仓管），导入的单据要能改日期，
        # 并支持 首/上/下/末 单据导航。原模型是"每 (物料,仓库) 一条余额"的扁平台账，
        # 无单据概念，本次升级为"单据头 opening_stock_doc + 明细行 opening_stock.doc_id"。
        # 三条不变量：
        #   1) 迁移只加"归属"，不改任何 quantity/price/amount，Material.stock 不变；
        #   2) 幂等：重复启动不重复建表/不重复建单/不重复回填；
        #   3) 老库已有 (material_id, warehouse_id) 全局唯一约束时必须移除，否则多单撞约束。
        # 位置约束（重要）：本块必须放在下方 "out_order 字段迁移" 的
        # `if not _table_exists('out_order'): return` 之前——那个守卫会在缺少 out_order
        # 表的库上直接结束整个迁移，寄生其后的迁移块永远不会执行（本块初次落地时
        # 就踩了这个坑，测试全红才发现）。期初库存的迁移只依赖 opening_stock/material，
        # 不应被其它业务表的守卫连坐。
        if _table_exists('opening_stock') or _table_exists('material'):
            # --- Step 1: 单据头表（新库由 db.create_all() 依模型建；老库在此补） ---
            # DDL 与启动兜底 ensure_opening_stock_doc_table() 共用
            # _create_opening_stock_doc_table（BUG-2026-09-16-006，防 R6 漂移）。
            if not _table_exists('opening_stock_doc'):
                _create_opening_stock_doc_table(cursor)
                modified = True

            if _table_exists('opening_stock'):
                # --- Step 2: 明细行加 doc_id 列 ---
                cursor.execute("PRAGMA table_info(opening_stock)")
                _os_cols = [row[1] for row in cursor.fetchall()]
                if _os_cols and 'doc_id' not in _os_cols:
                    cursor.execute("ALTER TABLE opening_stock ADD COLUMN doc_id INTEGER")
                    modified = True

                # --- Step 3: 移除 AI-OS-MW-001 全局唯一约束（SQLite 只能重建表） ---
                # 先物理备份，重建后比对行数；不一致直接抛异常让整个迁移回滚。
                _legacy_uq = _opening_stock_legacy_unique_index(cursor)
                if _legacy_uq:
                    _log = logging.getLogger(__name__)
                    if not _table_exists('opening_stock_backup_mw001'):
                        cursor.execute(
                            "CREATE TABLE opening_stock_backup_mw001 AS SELECT * FROM opening_stock")
                        _log.warning(
                            'ARCH-OS-DOC-01：检测到期初库存全局唯一约束 %s，已备份原表到 '
                            'opening_stock_backup_mw001 后重建（多单据化必须移除该约束）',
                            _legacy_uq,
                        )
                    cursor.execute("SELECT COUNT(*) FROM opening_stock")
                    _before = cursor.fetchone()[0]
                    _opening_stock_rebuild_table(cursor)
                    cursor.execute("SELECT COUNT(*) FROM opening_stock")
                    _after = cursor.fetchone()[0]
                    if _after != _before:
                        raise RuntimeError(
                            f'ARCH-OS-DOC-01 期初库存表重建行数不一致 {_before} -> {_after}，已回滚迁移')
                    _log.warning('ARCH-OS-DOC-01：期初库存表重建完成，%s 行数据无丢失', _after)
                    modified = True
                    cursor.execute("PRAGMA table_info(opening_stock)")
                    _os_cols = [row[1] for row in cursor.fetchall()]

                # --- Step 4: 单据内唯一索引（替代原全局唯一） ---
                # SQLite 的 UNIQUE 视含 NULL 的元组互不相等，故 doc_id 为 NULL 的历史
                # 直连行不参与约束，保持兼容。
                cursor.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uix_opening_stock_line_doc "
                    "ON opening_stock (material_id, warehouse_id, doc_id)"
                )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_opening_stock_doc ON opening_stock(doc_id)")

                # --- Step 5: 按 (建账日期, 仓库) 回填历史单据 ---
                # 用户确认口径：同一天同一仓库的历史记录归成一张单；同一天不同仓库各自一张
                # （单据头有 warehouse_id，"一个仓库一张单"更符合直觉）。
                # date 为 NULL 的行保守不归单，留 doc_id 为 NULL 等人工处理。
                # 实现与启动兜底 ensure_opening_stock_doc_table() 共用
                # _backfill_opening_stock_docs（BUG-2026-09-16-006，防 R6 漂移）。
                _backfilled_docs = _backfill_opening_stock_docs(cursor)
                if _backfilled_docs:
                    modified = True
                    logging.getLogger(__name__).warning(
                        'ARCH-OS-DOC-01：历史期初库存已按 (建账日期, 仓库) 归集为 %s 张单据；'
                        '未归单行（日期为空）保留 doc_id 为空', _backfilled_docs,
                    )

        # material 停用列（2026-09-25）
        # 必须放在下面 out_order 的「空库跳过」守卫之前：那段一 return 就整段
        # 退出，放在它后面会在全新库上漏掉本列（全新库同样要走到这里建表）。
        if _table_exists('material'):
            cursor.execute("PRAGMA table_info(material)")
            _mat_cols = [row[1] for row in cursor.fetchall()]
            if 'status' not in _mat_cols:
                cursor.execute(
                    "ALTER TABLE material ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'active'")
                modified = True
            # 回填：历史行 status 为 NULL 或空串时按启用处理，避免下拉把老物料全过滤掉
            cursor.execute(
                "UPDATE material SET status='active' WHERE status IS NULL OR TRIM(status)=''")
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_material_status ON material(status)")

        # out_order 字段迁移
        if not _table_exists('out_order'):
            conn.commit()
            conn.close()
            return  # 全新空库：所有目标表都不存在，跳过迁移
        cursor.execute("PRAGMA table_info(out_order)")
        columns = [row[1] for row in cursor.fetchall()]
        if 'department_id' not in columns:
            cursor.execute("ALTER TABLE out_order ADD COLUMN department_id INTEGER")
            modified = True
        if 'business_type' not in columns:
            cursor.execute("ALTER TABLE out_order ADD COLUMN business_type VARCHAR(50)")
            modified = True
        if 'warehouse' not in columns:
            cursor.execute("ALTER TABLE out_order ADD COLUMN warehouse VARCHAR(100)")
            modified = True
        if 'customer' not in columns:
            cursor.execute("ALTER TABLE out_order ADD COLUMN customer VARCHAR(100)")
            modified = True
        if 'picker' not in columns:
            cursor.execute("ALTER TABLE out_order ADD COLUMN picker VARCHAR(50)")
            modified = True
        if 'source_sales_order_id' not in columns:
            cursor.execute("ALTER TABLE out_order ADD COLUMN source_sales_order_id INTEGER")
            modified = True
            # 回填：从 purpose 字符串 '来源销售订单 {order_no}' 解析并关联到 sales_order.id
            try:
                cursor.execute("""
                    UPDATE out_order
                    SET source_sales_order_id = (
                        SELECT s.id FROM sales_order s
                        WHERE s.order_no = REPLACE(REPLACE(out_order.purpose, '来源销售订单 ', ''), '来源销售订单', '')
                          AND out_order.purpose LIKE '来源销售订单%'
                    )
                    WHERE out_order.source_sales_order_id IS NULL
                      AND out_order.purpose LIKE '来源销售订单%'
                """)
            except Exception:
                pass  # 回填失败不阻塞启动，sync 函数仍有 purpose 字符串兜底
        if 'location' not in columns:
            cursor.execute("ALTER TABLE out_order ADD COLUMN location VARCHAR(100) NOT NULL DEFAULT ''")
            modified = True

        # in_order 字段迁移
        cursor.execute("PRAGMA table_info(in_order)")
        in_columns = [row[1] for row in cursor.fetchall()]
        if in_columns and 'warehouse' not in in_columns:
            cursor.execute("ALTER TABLE in_order ADD COLUMN warehouse VARCHAR(100)")
            modified = True
        if in_columns and 'source_purchase_order_id' not in in_columns:
            cursor.execute("ALTER TABLE in_order ADD COLUMN source_purchase_order_id INTEGER")
            modified = True
        if in_columns and 'auto_push_requisition' not in in_columns:
            cursor.execute("ALTER TABLE in_order ADD COLUMN auto_push_requisition BOOLEAN NOT NULL DEFAULT 0")
            modified = True
        if in_columns and 'location' not in in_columns:
            cursor.execute("ALTER TABLE in_order ADD COLUMN location VARCHAR(100) NOT NULL DEFAULT ''")
            modified = True
        cursor.execute("PRAGMA table_info(user)")
        user_columns = [row[1] for row in cursor.fetchall()]
        if user_columns and 'must_change_password' not in user_columns:
            cursor.execute("ALTER TABLE user ADD COLUMN must_change_password BOOLEAN DEFAULT 0")
            modified = True
        if user_columns and 'login_lock_ip' not in user_columns:
            cursor.execute("ALTER TABLE user ADD COLUMN login_lock_ip VARCHAR(50)")
            modified = True
        if user_columns and 'login_ip_failed_count' not in user_columns:
            cursor.execute("ALTER TABLE user ADD COLUMN login_ip_failed_count INTEGER DEFAULT 0")
            modified = True
        if user_columns and 'login_ip_locked_until' not in user_columns:
            cursor.execute("ALTER TABLE user ADD COLUMN login_ip_locked_until DATETIME")
            modified = True
        # BUG-F02-06 修复：用户自助资料编辑所需的扩展列迁移
        if user_columns and 'email' not in user_columns:
            cursor.execute("ALTER TABLE user ADD COLUMN email VARCHAR(200)")
            modified = True
        if user_columns and 'phone' not in user_columns:
            cursor.execute("ALTER TABLE user ADD COLUMN phone VARCHAR(30)")
            modified = True
        if user_columns and 'bio' not in user_columns:
            cursor.execute("ALTER TABLE user ADD COLUMN bio VARCHAR(500)")
            modified = True
        if in_columns and 'business_type' not in in_columns:
            cursor.execute("ALTER TABLE in_order ADD COLUMN business_type VARCHAR(50)")
            cursor.execute("""
                UPDATE in_order
                SET business_type = CASE
                    WHEN order_no LIKE 'PI%' OR purpose LIKE '%产品入库%' THEN '产品入库'
                    ELSE '采购入库'
                END
                WHERE business_type IS NULL OR business_type = ''
            """)
            modified = True
        elif in_columns and 'business_type' in in_columns:
            cursor.execute("""
                UPDATE in_order
                SET business_type = CASE
                    WHEN order_no LIKE 'PI%' OR purpose LIKE '%产品入库%' THEN '产品入库'
                    ELSE '采购入库'
                END
                WHERE business_type IS NULL OR business_type = ''
            """)
            if cursor.rowcount and cursor.rowcount > 0:
                modified = True

        cursor.execute("PRAGMA table_info(in_order_item)")
        in_item_columns = [row[1] for row in cursor.fetchall()]
        if in_item_columns and 'source_purchase_order_item_id' not in in_item_columns:
            cursor.execute("ALTER TABLE in_order_item ADD COLUMN source_purchase_order_item_id INTEGER")
            modified = True
        if in_item_columns and 'remark' not in in_item_columns:
            cursor.execute("ALTER TABLE in_order_item ADD COLUMN remark VARCHAR(500)")
            modified = True

        # out_order_item / after_sale_out_order_item / transfer_order_item 新增行备注
        cursor.execute("PRAGMA table_info(out_order_item)")
        out_item_columns = [row[1] for row in cursor.fetchall()]
        if out_item_columns and 'source_sales_order_item_id' not in out_item_columns:
            cursor.execute("ALTER TABLE out_order_item ADD COLUMN source_sales_order_item_id INTEGER")
            modified = True
        if out_item_columns and 'remark' not in out_item_columns:
            cursor.execute("ALTER TABLE out_order_item ADD COLUMN remark VARCHAR(500)")
            modified = True

        # BUG-MENU-2026-07-29-A2: opening_stock 表缺 warehouse_id 字段。
        # 旧库直接访问 /opening_stock 会因 SQLAlchemy joinedload 找不到列而 500。
        # 旧记录允许 warehouse_id 为 NULL（历史未指定仓库），AI-OS-MW-001 的
        # UniqueConstraint(material_id, warehouse_id) 兼容 NULL。
        if _table_exists('opening_stock'):
            cursor.execute("PRAGMA table_info(opening_stock)")
            op_columns = [row[1] for row in cursor.fetchall()]
            if op_columns and 'warehouse_id' not in op_columns:
                cursor.execute("ALTER TABLE opening_stock ADD COLUMN warehouse_id INTEGER")
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_opening_stock_warehouse "
                    "ON opening_stock(warehouse_id)"
                )
                modified = True
            # AI-OS-APP-001：期初建账日期；旧记录回填为 2023-01-01（建账首日）
            # 防御：op_columns 为空时（PRAGMA 异常/表刚创建）直接补列，避免静默跳过
            if (not op_columns) or ('date' not in op_columns):
                try:
                    cursor.execute("ALTER TABLE opening_stock ADD COLUMN date DATE")
                    cursor.execute("UPDATE opening_stock SET date = '2023-01-01' WHERE date IS NULL")
                    modified = True
                except Exception:
                    # 列已存在时 ALTER 报错，忽略
                    pass
            # BUG-2026-08-16-002：期初库位列（开启库位管理时同步库位账）
            if (not op_columns) or ('location' not in op_columns):
                try:
                    cursor.execute("ALTER TABLE opening_stock ADD COLUMN location VARCHAR(100) NOT NULL DEFAULT ''")
                    modified = True
                except Exception:
                    # 列已存在时 ALTER 报错，忽略
                    pass

        # BUG-2026-08-16-001：委外发料/收货单库位列（开启库位管理时同步库位账）
        for sc_table in ('subcontract_issue', 'subcontract_receive'):
            if _table_exists(sc_table):
                cursor.execute(f"PRAGMA table_info({sc_table})")
                sc_columns = [row[1] for row in cursor.fetchall()]
                if (not sc_columns) or ('location' not in sc_columns):
                    try:
                        cursor.execute(
                            f"ALTER TABLE {sc_table} ADD COLUMN location VARCHAR(100) NOT NULL DEFAULT ''")
                        modified = True
                    except Exception:
                        # 列已存在时 ALTER 报错，忽略
                        pass
        if out_item_columns:
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_out_order_item_sales_source "
                "ON out_order_item(source_sales_order_item_id)"
            )
            # Only backfill a source row when the sales order has exactly one
            # line for the material. Ambiguous historical rows remain visible
            # for manual reconciliation instead of being guessed.
            cursor.execute("""
                SELECT oi.id, oi.material_id, oo.source_sales_order_id, oo.purpose
                FROM out_order_item oi
                JOIN out_order oo ON oo.id = oi.out_order_id
                WHERE oi.source_sales_order_item_id IS NULL
                  AND oo.business_type = '销售出库'
            """)
            unresolved = 0
            backfilled = 0
            for item_id, material_id, source_order_id, purpose in cursor.fetchall():
                if not source_order_id:
                    match = re.search(r'来源销售订单\s+([^\s]+)', purpose or '')
                    if match:
                        row = cursor.execute(
                            "SELECT id FROM sales_order WHERE order_no = ?",
                            (match.group(1),),
                        ).fetchone()
                        source_order_id = row[0] if row else None
                if not source_order_id:
                    unresolved += 1
                    continue
                candidates = cursor.execute(
                    "SELECT id FROM sales_order_item "
                    "WHERE sales_order_id = ? AND material_id = ? ORDER BY id",
                    (source_order_id, material_id),
                ).fetchall()
                if len(candidates) == 1:
                    cursor.execute(
                        "UPDATE out_order_item SET source_sales_order_item_id = ? WHERE id = ?",
                        (candidates[0][0], item_id),
                    )
                    backfilled += 1
                else:
                    unresolved += 1
            if backfilled or unresolved:
                modified = True if backfilled else modified
                logging.getLogger(__name__).warning(
                    '销售出库行级来源迁移：已回填 %s 行，%s 行因无来源或多行同物料未自动绑定',
                    backfilled, unresolved,
                )

        cursor.execute("PRAGMA table_info(after_sale_out_order_item)")
        aso_item_columns = [row[1] for row in cursor.fetchall()]
        if aso_item_columns and 'remark' not in aso_item_columns:
            cursor.execute("ALTER TABLE after_sale_out_order_item ADD COLUMN remark VARCHAR(500)")
            modified = True

        cursor.execute("PRAGMA table_info(after_sale_out_order)")
        after_sale_columns = [row[1] for row in cursor.fetchall()]
        if after_sale_columns:
            for column, definition in (
                ('source_sales_order_id', 'INTEGER'),
                ('source_out_order_id', 'INTEGER'),
                ('responsibility', 'VARCHAR(100)'),
                ('customer_feedback', 'VARCHAR(500)'),
            ):
                if column not in after_sale_columns:
                    cursor.execute(f"ALTER TABLE after_sale_out_order ADD COLUMN {column} {definition}")
                    modified = True
            # P1-BUGFIX: 售后出库补 location 列（AGENTS.md 规则二，开启库位管理时必填）
            if 'location' not in after_sale_columns:
                cursor.execute(
                    "ALTER TABLE after_sale_out_order ADD COLUMN location VARCHAR(100) DEFAULT ''"
                )
                modified = True

        # P0-BUGFIX: subcontract 三张表补 warehouse 列（AGENTS.md: 仓库始终必填）
        for _sc_tbl in ('subcontract_order', 'subcontract_issue', 'subcontract_receive'):
            cursor.execute(f"PRAGMA table_info({_sc_tbl})")
            _sc_cols = [row[1] for row in cursor.fetchall()]
            if _sc_cols and 'warehouse' not in _sc_cols:
                cursor.execute(f"ALTER TABLE {_sc_tbl} ADD COLUMN warehouse VARCHAR(100) DEFAULT ''")
                modified = True

        cursor.execute("PRAGMA table_info(transfer_order_item)")
        tf_item_columns = [row[1] for row in cursor.fetchall()]
        if tf_item_columns and 'remark' not in tf_item_columns:
            cursor.execute("ALTER TABLE transfer_order_item ADD COLUMN remark VARCHAR(500)")
            modified = True

        # material 新增 remark 字段
        cursor.execute("PRAGMA table_info(material)")
        material_columns = [row[1] for row in cursor.fetchall()]
        if material_columns and 'brand' not in material_columns:
            cursor.execute("ALTER TABLE material ADD COLUMN brand VARCHAR(100)")
            modified = True
        if material_columns and 'remark' not in material_columns:
            cursor.execute("ALTER TABLE material ADD COLUMN remark VARCHAR(500)")
            modified = True
        if material_columns and 'storage_location' not in material_columns:
            cursor.execute("ALTER TABLE material ADD COLUMN storage_location VARCHAR(100)")
            modified = True

        # material_category 新增 code 字段
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ai_material_alias (
                id INTEGER PRIMARY KEY,
                alias VARCHAR(100) NOT NULL,
                alias_key VARCHAR(120) UNIQUE NOT NULL,
                material_id INTEGER NOT NULL,
                source VARCHAR(50),
                use_count INTEGER DEFAULT 0,
                created_by INTEGER,
                created_at DATETIME,
                updated_at DATETIME
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ai_material_alias_material ON ai_material_alias(material_id)")

        # AI_TASK: AI-R07 新增：ai_material_alias 软删除字段（修复 revoke_alias bug）
        cursor.execute("PRAGMA table_info(ai_material_alias)")
        alias_columns = [row[1] for row in cursor.fetchall()]
        if 'disabled' not in alias_columns:
            cursor.execute("ALTER TABLE ai_material_alias ADD COLUMN disabled BOOLEAN DEFAULT 0")
            modified = True
        if 'disabled_reason' not in alias_columns:
            cursor.execute("ALTER TABLE ai_material_alias ADD COLUMN disabled_reason VARCHAR(100) DEFAULT ''")
            modified = True

        # AI_TASK: AI-R17-F01 ai_tool_call 扩展字段（灰度拒绝审计：用户/角色/原因/来源/阶段）
        cursor.execute("PRAGMA table_info(ai_tool_call)")
        ai_tc_columns = [row[1] for row in cursor.fetchall()]
        if ai_tc_columns:
            if 'user_id' not in ai_tc_columns:
                cursor.execute("ALTER TABLE ai_tool_call ADD COLUMN user_id INTEGER")
                modified = True
            if 'role' not in ai_tc_columns:
                cursor.execute("ALTER TABLE ai_tool_call ADD COLUMN role VARCHAR(20)")
                modified = True
            if 'denied_reason' not in ai_tc_columns:
                cursor.execute("ALTER TABLE ai_tool_call ADD COLUMN denied_reason VARCHAR(300)")
                modified = True
            if 'source' not in ai_tc_columns:
                cursor.execute("ALTER TABLE ai_tool_call ADD COLUMN source VARCHAR(20)")
                modified = True
            if 'denied_stage' not in ai_tc_columns:
                cursor.execute("ALTER TABLE ai_tool_call ADD COLUMN denied_stage VARCHAR(20)")
                modified = True
            # 单项失败不应吞掉原因或阻止同组其余索引；迁移依旧不因此阻断启动。
            for _index_name, _index_ddl in (
                ('idx_ai_tool_call_denied', 'CREATE INDEX IF NOT EXISTS idx_ai_tool_call_denied ON ai_tool_call(permission_allowed, created_at)'),
                ('idx_ai_tool_call_user_source', 'CREATE INDEX IF NOT EXISTS idx_ai_tool_call_user_source ON ai_tool_call(user_id, source, created_at)'),
            ):
                try:
                    cursor.execute(_index_ddl)
                except Exception as _index_exc:
                    try:
                        logging.getLogger(__name__).warning(
                            '[DB] 迁移索引创建失败（表 ai_tool_call，索引 %s）: %s',
                            _index_name, _index_exc,
                        )
                    except Exception:
                        pass  # 日志故障不得改变迁移原有的不阻断启动行为
        # AI_TASK: AI-R17-F01 新表：回滚事件、人工降级任务、灰度审计
        # （SQLAlchemy db.create_all() 会在启动时创建缺失的表，这里只补索引兜底）
        # AI_TASK: AI-R17-F02 新表：每日验收快照、七天证据包
        # （SQLAlchemy db.create_all() 会在启动时创建缺失的表，这里只补索引兜底）
        for _index_table, _index_name, _index_ddl in (
            ('ai_acceptance_daily_snapshot', 'idx_ai_acceptance_snapshot_created', 'CREATE INDEX IF NOT EXISTS idx_ai_acceptance_snapshot_created ON ai_acceptance_daily_snapshot(created_at)'),
            ('ai_acceptance_evidence_package', 'idx_ai_evidence_package_dates', 'CREATE INDEX IF NOT EXISTS idx_ai_evidence_package_dates ON ai_acceptance_evidence_package(start_date, end_date)'),
            ('ai_acceptance_evidence_package', 'idx_ai_evidence_package_decision', 'CREATE INDEX IF NOT EXISTS idx_ai_evidence_package_decision ON ai_acceptance_evidence_package(go_no_go_decision)'),
        ):
            try:
                cursor.execute(_index_ddl)
            except Exception as _index_exc:
                # 新库的相关表可由后续 create_all 建立，缺表属于预期路径。
                if (isinstance(_index_exc, sqlite3.OperationalError)
                        and str(_index_exc).lower() in (
                            f'no such table: {_index_table}', f'no such table: main.{_index_table}',
                        )):
                    continue
                try:
                    logging.getLogger(__name__).warning(
                        '[DB] 迁移索引创建失败（表 %s，索引 %s）: %s',
                        _index_table, _index_name, _index_exc,
                    )
                except Exception:
                    pass  # 日志故障不得改变迁移原有的不阻断启动行为

        cursor.execute("PRAGMA table_info(material_category)")
        cat_columns = [row[1] for row in cursor.fetchall()]
        if 'code' not in cat_columns:
            cursor.execute("ALTER TABLE material_category ADD COLUMN code VARCHAR(50)")
            cursor.execute("UPDATE material_category SET code = 'CAT-' || id WHERE code IS NULL OR code = ''")
            modified = True
        if 'parent_id' not in cat_columns:
            cursor.execute("ALTER TABLE material_category ADD COLUMN parent_id INTEGER")
            modified = True

        # unit 新增 code 字段
        cursor.execute("PRAGMA table_info(unit)")
        unit_columns = [row[1] for row in cursor.fetchall()]
        if 'code' not in unit_columns:
            cursor.execute("ALTER TABLE unit ADD COLUMN code VARCHAR(50)")
            cursor.execute("UPDATE unit SET code = 'U-' || id WHERE code IS NULL OR code = ''")
            modified = True

        # supplier 新增 code 字段
        cursor.execute("PRAGMA table_info(supplier)")
        sup_cols = [row[1] for row in cursor.fetchall()]
        if 'code' not in sup_cols:
            cursor.execute("ALTER TABLE supplier ADD COLUMN code VARCHAR(50)")
            cursor.execute("UPDATE supplier SET code = 'SUP-' || id WHERE code IS NULL OR code = ''")
            modified = True

        # customer master data table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS customer (
                id INTEGER PRIMARY KEY,
                code VARCHAR(50) UNIQUE NOT NULL,
                name VARCHAR(100) UNIQUE NOT NULL,
                contact VARCHAR(50),
                phone VARCHAR(20),
                address VARCHAR(200),
                created_at DATETIME
            )
        """)
        cursor.execute("SELECT id FROM customer LIMIT 1")
        has_customer_rows = cursor.fetchone() is not None
        if not has_customer_rows:
            names = []
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='out_order'")
            if cursor.fetchone():
                cursor.execute("SELECT DISTINCT customer FROM out_order WHERE customer IS NOT NULL AND TRIM(customer) <> ''")
                names.extend(row[0].strip() for row in cursor.fetchall() if row and row[0])
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='after_sale_out_order'")
            if cursor.fetchone():
                cursor.execute("SELECT DISTINCT customer FROM after_sale_out_order WHERE customer IS NOT NULL AND TRIM(customer) <> ''")
                names.extend(row[0].strip() for row in cursor.fetchall() if row and row[0])
            seen = set()
            next_no = 1
            for name in names:
                key = name.lower()
                if key in seen:
                    continue
                seen.add(key)
                cursor.execute(
                    "INSERT OR IGNORE INTO customer (code, name, created_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                    (f"CUS-{next_no:03d}", name)
                )
                next_no += 1
            if seen:
                modified = True

        # purchase_request_item 新增 supplier_name 字段，保存手工输入的推荐供应商
        cursor.execute("PRAGMA table_info(purchase_request_item)")
        purchase_request_item_cols = [row[1] for row in cursor.fetchall()]
        if purchase_request_item_cols and 'supplier_name' not in purchase_request_item_cols:
            cursor.execute("ALTER TABLE purchase_request_item ADD COLUMN supplier_name VARCHAR(100)")
            cursor.execute("""
                UPDATE purchase_request_item
                SET supplier_name = (
                    SELECT supplier.name
                    FROM supplier
                    WHERE supplier.id = purchase_request_item.supplier_id
                )
                WHERE supplier_id IS NOT NULL
            """)
            modified = True

        # transfer_order_item 新增价格/金额字段，兼容调拨详情页的明细显示和编辑
        cursor.execute("PRAGMA table_info(transfer_order_item)")
        transfer_item_cols = [row[1] for row in cursor.fetchall()]
        if transfer_item_cols:
            if 'price' not in transfer_item_cols:
                cursor.execute("ALTER TABLE transfer_order_item ADD COLUMN price FLOAT DEFAULT 0")
                modified = True
            if 'amount' not in transfer_item_cols:
                cursor.execute("ALTER TABLE transfer_order_item ADD COLUMN amount FLOAT DEFAULT 0")
                modified = True

        # 微信分享配置字段
        cursor.execute("PRAGMA table_info(wechat_share_config)")
        wechat_share_cols = [row[1] for row in cursor.fetchall()]
        if wechat_share_cols and 'auto_send' not in wechat_share_cols:
            cursor.execute("ALTER TABLE wechat_share_config ADD COLUMN auto_send BOOLEAN DEFAULT 0")
            modified = True

        # sales_order 字段扩展：业务员、项目号、币别、结算方式、未税/税额/已发货/未发货金额
        cursor.execute("PRAGMA table_info(sales_order)")
        sales_order_cols = [row[1] for row in cursor.fetchall()]
        if sales_order_cols:
            if 'warehouse' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN warehouse VARCHAR(100)")
                sales_order_cols.append('warehouse')
                modified = True
            if 'warehouse_id' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN warehouse_id INTEGER")
                modified = True
                # Legacy values are copied only when they uniquely identify a
                # warehouse name/code. Unmatched values remain for manual review.
                warehouse_table = cursor.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='warehouse'"
                ).fetchone()
                if warehouse_table:
                    cursor.execute("""
                        UPDATE sales_order SET warehouse_id = (
                            SELECT MIN(w.id) FROM warehouse w
                            WHERE TRIM(sales_order.warehouse) IN (w.name, w.code)
                            HAVING COUNT(*) = 1
                        )
                        WHERE warehouse_id IS NULL AND TRIM(COALESCE(warehouse, '')) <> ''
                    """)
                    unresolved = cursor.execute(
                        "SELECT COUNT(*) FROM sales_order WHERE warehouse_id IS NULL "
                        "AND warehouse IS NOT NULL AND TRIM(warehouse) <> ''"
                    ).fetchone()[0]
                    if unresolved:
                        logging.getLogger(__name__).warning(
                            '销售订单仓库来源迁移：%s 条历史记录未能按名称/编码匹配仓库，保留人工处理', unresolved
                        )
            if 'salesperson_id' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN salesperson_id INTEGER")
                modified = True
            if 'project_no' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN project_no VARCHAR(100)")
                modified = True
            if 'currency' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN currency VARCHAR(20) DEFAULT 'CNY'")
                modified = True
            if 'settlement_method' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN settlement_method VARCHAR(50)")
                modified = True
            if 'untaxed_amount' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN untaxed_amount FLOAT DEFAULT 0")
                modified = True
            if 'tax_amount' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN tax_amount FLOAT DEFAULT 0")
                modified = True
            if 'shipped_amount' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN shipped_amount FLOAT DEFAULT 0")
                modified = True
            if 'remaining_amount' not in sales_order_cols:
                cursor.execute("ALTER TABLE sales_order ADD COLUMN remaining_amount FLOAT DEFAULT 0")
                modified = True

        # sales_order_item 字段扩展：税率、未税单价/未税金额/税额/含税金额、批次号、序列号
        cursor.execute("PRAGMA table_info(sales_order_item)")
        sales_item_cols = [row[1] for row in cursor.fetchall()]
        if sales_item_cols:
            if 'tax_rate' not in sales_item_cols:
                cursor.execute("ALTER TABLE sales_order_item ADD COLUMN tax_rate FLOAT DEFAULT 0.13")
                modified = True
            if 'untaxed_price' not in sales_item_cols:
                cursor.execute("ALTER TABLE sales_order_item ADD COLUMN untaxed_price FLOAT DEFAULT 0")
                modified = True
            if 'untaxed_amount' not in sales_item_cols:
                cursor.execute("ALTER TABLE sales_order_item ADD COLUMN untaxed_amount FLOAT DEFAULT 0")
                modified = True
            if 'tax_amount' not in sales_item_cols:
                cursor.execute("ALTER TABLE sales_order_item ADD COLUMN tax_amount FLOAT DEFAULT 0")
                modified = True
            if 'tax_included_amount' not in sales_item_cols:
                cursor.execute("ALTER TABLE sales_order_item ADD COLUMN tax_included_amount FLOAT DEFAULT 0")
                modified = True
            if 'batch_no' not in sales_item_cols:
                cursor.execute("ALTER TABLE sales_order_item ADD COLUMN batch_no VARCHAR(100)")
                modified = True
            if 'serial_no' not in sales_item_cols:
                cursor.execute("ALTER TABLE sales_order_item ADD COLUMN serial_no VARCHAR(200)")
                modified = True
            # 旧数据补齐：amount 已存在，把 tax_included_amount=amount, tax_rate=0.13, 反推 untaxed_amount/tax_amount
            cursor.execute("""
                UPDATE sales_order_item
                SET tax_included_amount = amount,
                    untaxed_amount = ROUND(amount / (1 + COALESCE(tax_rate, 0.13)), 2),
                    tax_amount = ROUND(amount - amount / (1 + COALESCE(tax_rate, 0.13)), 2),
                    untaxed_price = CASE WHEN quantity > 0 THEN ROUND(amount / (1 + COALESCE(tax_rate, 0.13)) / quantity, 4) ELSE 0 END
                WHERE tax_included_amount IS NULL OR tax_included_amount = 0
            """)
            if cursor.rowcount and cursor.rowcount > 0:
                modified = True

        # 修复物料空分类/单位：设默认值
        default_unit_id = None
        default_cat_id = None
        cursor.execute("SELECT id FROM unit WHERE name='个' LIMIT 1")
        row = cursor.fetchone()
        if row:
            default_unit_id = row[0]
        if not default_unit_id:
            cursor.execute("SELECT id FROM unit LIMIT 1")
            row = cursor.fetchone()
            if row:
                default_unit_id = row[0]
        cursor.execute("SELECT id FROM material_category WHERE name='默认分类' LIMIT 1")
        row = cursor.fetchone()
        if row:
            default_cat_id = row[0]
        if not default_cat_id:
            cursor.execute("SELECT id FROM material_category LIMIT 1")
            row = cursor.fetchone()
            if row:
                default_cat_id = row[0]
        if default_unit_id:
            cursor.execute("UPDATE material SET unit_id = ? WHERE unit_id IS NULL OR unit_id = 0", (default_unit_id,))
            modified = True
        if default_cat_id:
            cursor.execute("UPDATE material SET category_id = ? WHERE category_id IS NULL OR category_id = 0", (default_cat_id,))
            modified = True

        # ===== 合同/工程档案主数据 + 4 类单据合同字段迁移 =====
        # 1. 创建 contract 表（精简档案：合同编号 + 工程名称 + 状态 + 备注）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS contract (
                id INTEGER PRIMARY KEY,
                contract_no VARCHAR(50) NOT NULL UNIQUE,
                project_name VARCHAR(200) NOT NULL,
                status VARCHAR(20) DEFAULT 'active',
                remark VARCHAR(500),
                created_at DATETIME
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_contract_no ON contract(contract_no)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_contract_status ON contract(status)")
        # 2. 合同/工程属于单据明细行；表头字段仅保留用于兼容旧数据。
        # 冗余文本字段保证合同档案后续编辑或停用时历史单据保留原始值
        for _tbl in ('in_order', 'out_order', 'purchase_order', 'sales_order'):
            cursor.execute(f"PRAGMA table_info({_tbl})")
            _existing = [row[1] for row in cursor.fetchall()]
            if not _existing:
                continue
            if 'contract_id' not in _existing:
                cursor.execute(f"ALTER TABLE {_tbl} ADD COLUMN contract_id INTEGER")
                modified = True
            if 'contract_no' not in _existing:
                cursor.execute(f"ALTER TABLE {_tbl} ADD COLUMN contract_no VARCHAR(50)")
                modified = True
            if 'project_name' not in _existing:
                cursor.execute(f"ALTER TABLE {_tbl} ADD COLUMN project_name VARCHAR(200)")
                modified = True
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{_tbl}_contract_id ON {_tbl}(contract_id)"
            )
        cursor.execute("PRAGMA table_info(in_order)")
        _in_order_columns = [row[1] for row in cursor.fetchall()]
        if _in_order_columns and 'customer_id' not in _in_order_columns:
            cursor.execute("ALTER TABLE in_order ADD COLUMN customer_id INTEGER")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_in_order_customer_id ON in_order(customer_id)")
            modified = True
        if _in_order_columns and 'location' not in _in_order_columns:
            cursor.execute("ALTER TABLE in_order ADD COLUMN location VARCHAR(100) NOT NULL DEFAULT ''")
            modified = True
        for _tbl in ('in_order_item', 'out_order_item', 'purchase_order_item', 'sales_order_item'):
            cursor.execute(f"PRAGMA table_info({_tbl})")
            _existing = [row[1] for row in cursor.fetchall()]
            if not _existing:
                continue
            for _column, _definition in (
                ('contract_id', 'INTEGER'),
                ('contract_no', 'VARCHAR(50)'),
                ('project_name', 'VARCHAR(200)'),
            ):
                if _column not in _existing:
                    cursor.execute(f"ALTER TABLE {_tbl} ADD COLUMN {_column} {_definition}")
                    modified = True
            cursor.execute(f"CREATE INDEX IF NOT EXISTS idx_{_tbl}_contract_id ON {_tbl}(contract_id)")
        cursor.execute("PRAGMA table_info(in_order_item)")
        _in_order_item_columns = [row[1] for row in cursor.fetchall()]
        if _in_order_item_columns and 'is_customer_supplied' not in _in_order_item_columns:
            cursor.execute("ALTER TABLE in_order_item ADD COLUMN is_customer_supplied BOOLEAN NOT NULL DEFAULT 0")
            # Before line-level ownership existed, an other-inbound document
            # with a customer represented customer-supplied material in full.
            cursor.execute("""
                UPDATE in_order_item
                   SET is_customer_supplied = 1
                 WHERE in_order_id IN (
                       SELECT id FROM in_order
                        WHERE business_type = '其他入库' AND customer_id IS NOT NULL
                 )
            """)
            modified = True
        # P1-5 销售退货入库（CI-ENV 批次后续）：in_order 补来源销售订单列。
        # SQLite ALTER 无法带外键约束（与 stock_txn.warehouse_id 同法，仅加 INTEGER 列），
        # 新库由 db.Model 建表自带外键。存量退货单据（若有）历史归属留空不猜——INVENTORY_TRUTH §3。
        if _table_exists('in_order'):
            cursor.execute("PRAGMA table_info(in_order)")
            _in_order_cols_p15 = [row[1] for row in cursor.fetchall()]
            for _column, _definition in (
                ('source_sales_order_id', 'INTEGER'),
                ('source_sales_order_no', 'VARCHAR(50)'),
            ):
                if _column not in _in_order_cols_p15:
                    cursor.execute(f"ALTER TABLE in_order ADD COLUMN {_column} {_definition}")
                    modified = True
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_in_order_source_sales_order_id ON in_order(source_sales_order_id)"
            )
        if _table_exists('in_order_item'):
            cursor.execute("PRAGMA table_info(in_order_item)")
            _in_order_item_cols_p15 = [row[1] for row in cursor.fetchall()]
            if 'source_sales_order_item_id' not in _in_order_item_cols_p15:
                cursor.execute("ALTER TABLE in_order_item ADD COLUMN source_sales_order_item_id INTEGER")
                modified = True
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_in_order_item_source_sales_item ON in_order_item(source_sales_order_item_id)"
            )
        # P1-7 采购退货出库：out_order 补来源采购入库单列（与 P1-5 销售退货入库同构）。
        # SQLite ALTER 无法带外键约束（仅加列），新库由 db.Model 建表自带外键。
        # 静态字面 ALTER：与 ensure_purchase_return_source_columns 的兜底逐字一致，
        # 在 R6 守卫（tests/test_r6_startup_migration_column_guard.py）里互相抵消，
        # 不进 KNOWN_GAP、不改 KNOWN_DYNAMIC_ALTERS。存量单据历史归属留空不猜——INVENTORY_TRUTH §3。
        if _table_exists('out_order'):
            cursor.execute("PRAGMA table_info(out_order)")
            _out_order_cols_p17 = [row[1] for row in cursor.fetchall()]
            if 'source_in_order_id' not in _out_order_cols_p17:
                cursor.execute("ALTER TABLE out_order ADD COLUMN source_in_order_id INTEGER")
                modified = True
            if 'source_in_order_no' not in _out_order_cols_p17:
                cursor.execute("ALTER TABLE out_order ADD COLUMN source_in_order_no VARCHAR(50)")
                modified = True
            if 'supplier_id' not in _out_order_cols_p17:
                cursor.execute("ALTER TABLE out_order ADD COLUMN supplier_id INTEGER")
                modified = True
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_out_order_source_in_order_id ON out_order(source_in_order_id)"
            )
        if _table_exists('out_order_item'):
            cursor.execute("PRAGMA table_info(out_order_item)")
            _out_order_item_cols_p17 = [row[1] for row in cursor.fetchall()]
            if 'source_in_order_item_id' not in _out_order_item_cols_p17:
                cursor.execute("ALTER TABLE out_order_item ADD COLUMN source_in_order_item_id INTEGER")
                modified = True
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_out_order_item_source_in_item ON out_order_item(source_in_order_item_id)"
            )
        # P0 批次/有效期捕获：入库明细行级批次号与有效期列。
        # 只加可空列，不动存量数据；与 ensure_in_order_item_batch_columns()
        # / fix_db_columns.py 的 ALTER 逐字一致（tests 断言防漂移）。
        if _table_exists('in_order_item'):
            cursor.execute("PRAGMA table_info(in_order_item)")
            _in_order_item_cols_p0 = [row[1] for row in cursor.fetchall()]
            for _column, _definition in (
                ('batch_no', 'VARCHAR(50)'),
                ('expiry_date', 'DATE'),
            ):
                if _column not in _in_order_item_cols_p0:
                    cursor.execute(f"ALTER TABLE in_order_item ADD COLUMN {_column} {_definition}")
                    modified = True
        # Existing documents had one header-level contract. Copy it to every line once.
        for _header, _item, _fk in (
            ('in_order', 'in_order_item', 'in_order_id'),
            ('out_order', 'out_order_item', 'out_order_id'),
            ('purchase_order', 'purchase_order_item', 'purchase_order_id'),
            ('sales_order', 'sales_order_item', 'sales_order_id'),
        ):
            cursor.execute(f"""
                UPDATE {_item}
                   SET contract_id = (SELECT contract_id FROM {_header} WHERE {_header}.id = {_item}.{_fk}),
                       contract_no = (SELECT contract_no FROM {_header} WHERE {_header}.id = {_item}.{_fk}),
                       project_name = (SELECT project_name FROM {_header} WHERE {_header}.id = {_item}.{_fk})
                 WHERE contract_id IS NULL AND (contract_no IS NULL OR contract_no = '')
                   AND EXISTS (SELECT 1 FROM {_header} WHERE {_header}.id = {_item}.{_fk}
                               AND ({_header}.contract_id IS NOT NULL OR {_header}.contract_no IS NOT NULL))
            """)

        # 子表外键索引补建：order.items 关系加载、_check_in_order_anomalies
        # 的 material_id IN(...) 查询、StockTransaction/LocationInventory 的
        # material_id 查询都依赖这些索引。无索引时全表扫描，入库单明细越多越慢。
        for _idx_sql in (
            "CREATE INDEX IF NOT EXISTS idx_in_order_item_in_order_id ON in_order_item(in_order_id)",
            "CREATE INDEX IF NOT EXISTS idx_in_order_item_material_id ON in_order_item(material_id)",
            "CREATE INDEX IF NOT EXISTS idx_out_order_item_out_order_id ON out_order_item(out_order_id)",
            "CREATE INDEX IF NOT EXISTS idx_out_order_item_material_id ON out_order_item(material_id)",
            "CREATE INDEX IF NOT EXISTS idx_stock_transaction_material_id ON stock_transaction(material_id)",
            "CREATE INDEX IF NOT EXISTS idx_stock_transaction_ref ON stock_transaction(reference_type, reference_id)",
            "CREATE INDEX IF NOT EXISTS idx_location_inventory_material_id ON location_inventory(material_id)",
            "CREATE INDEX IF NOT EXISTS idx_location_inventory_loc ON location_inventory(material_id, location)",
        ):
            try:
                cursor.execute(_idx_sql)
            except Exception:
                pass  # 表可能尚未创建，跳过

        if _table_exists('location_inventory') and _table_exists('warehouse'):
            cursor.execute("PRAGMA table_info(location_inventory)")
            _location_inventory_columns = [row[1] for row in cursor.fetchall()]
            if 'warehouse_id' not in _location_inventory_columns:
                cursor.execute("ALTER TABLE location_inventory ADD COLUMN warehouse_id INTEGER")
                modified = True
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_location_inventory_warehouse "
                "ON location_inventory(warehouse_id)"
            )
            cursor.execute(
                """
                UPDATE location_inventory
                   SET warehouse_id = (
                       SELECT warehouse.id
                         FROM warehouse
                        WHERE warehouse.name = TRIM(location_inventory.location)
                           OR warehouse.code = TRIM(location_inventory.location)
                   )
                 WHERE warehouse_id IS NULL
                   AND TRIM(COALESCE(location_inventory.location, '')) <> ''
                   AND 1 = (
                       SELECT COUNT(*)
                         FROM warehouse
                        WHERE warehouse.name = TRIM(location_inventory.location)
                           OR warehouse.code = TRIM(location_inventory.location)
                   )
                   AND NOT EXISTS (
                       SELECT 1
                       FROM location_inventory known JOIN warehouse w
                         ON TRIM(known.location) IN (w.name, w.code)
                       WHERE known.material_id = location_inventory.material_id
                         AND TRIM(known.location) = TRIM(location_inventory.location)
                         AND known.warehouse_id <> w.id
                   )
                   AND NOT EXISTS (
                       SELECT 1 FROM location_inventory other
                       WHERE other.material_id = location_inventory.material_id
                         AND other.location = location_inventory.location
                         AND other.id <> location_inventory.id
                   )
                """
            )
            if cursor.rowcount and cursor.rowcount > 0:
                modified = True

            # INV-AUDIT-002 修复：重建唯一约束。
            # 旧库 location_inventory 表创建时使用 (material_id, location) 唯一约束
            # （名为 uix_material_location，或表定义内联 UNIQUE）。SQLite 不支持
            # ALTER TABLE DROP CONSTRAINT，必须按官方推荐流程重建表：
            #   1) 检测旧唯一约束是否存在（按名或按 sql 模式）
            #   2) 创建带新约束的 _new 表
            #   3) INSERT INTO _new SELECT 列映射
            #   4) DROP 旧表 + RENAME _new -> location_inventory
            #   5) 重建索引
            # 整个流程包在事务里，失败回滚不破坏原表。
            _location_rebuild_savepoint = False
            try:
                # 按实际唯一键列识别，而不是依据名称猜测；新旧约束可同时存在。
                _need_rebuild = False
                for _index in cursor.execute('PRAGMA main.index_list(location_inventory)').fetchall():
                    if not _index[2]:
                        continue
                    _key_names = [row[0] for row in cursor.execute(
                        'SELECT name FROM pragma_index_xinfo(?, \'main\') '
                        'WHERE "key"=1 ORDER BY seqno', (_index[1],),
                    ).fetchall()]
                    if _key_names == ['material_id', 'location']:
                        _need_rebuild = True
                        break

                if _need_rebuild:
                    # SQLite 12 步表重建：begin -> create _new -> insert -> drop -> rename -> index
                    # 独立保存点保证失败后旧表和数据整体恢复；清理临时表不能代替回滚。
                    if not conn.in_transaction:
                        raise RuntimeError('库位库存重建缺少外层事务，拒绝执行')
                    if cursor.execute('PRAGMA foreign_keys').fetchone()[0]:
                        raise RuntimeError('外键约束已启用，拒绝重建库位库存表')
                    # 无法证明同名对象属于本次迁移，不得 DROP；TEMP 名称还可能遮蔽主库表。
                    if cursor.execute(
                        "SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE "
                        "UNION ALL SELECT 1 FROM sqlite_temp_master WHERE name=? COLLATE NOCASE LIMIT 1",
                        ('location_inventory_rebuild_tmp', 'location_inventory_rebuild_tmp'),
                    ).fetchone():
                        raise RuntimeError('库位库存重建临时对象已存在，请先人工核对')
                    cursor.execute("SAVEPOINT wms_location_inventory_rebuild")
                    _location_rebuild_savepoint = True
                    _location_inventory_rebuild_table(cursor)
                    cursor.execute("RELEASE SAVEPOINT wms_location_inventory_rebuild")
                    _location_rebuild_savepoint = False
                    modified = True
                    logging.getLogger(__name__).info(
                        'INV-AUDIT-002: location_inventory 唯一约束已重建为 '
                        '(material_id, warehouse_id, location)'
                    )
            except Exception as _rebuild_err:
                schema_checkpoint.cancel()
                # 重建失败不阻塞启动；旧约束继续生效，调用方仍会写入 warehouse_id，
                # 但跨仓同名库位会因旧约束冲突报错——由人工介入处理。
                if not conn.in_transaction:
                    raise
                if _location_rebuild_savepoint:
                    # 若回滚保存点失败必须向外抛出，让外层回滚整个迁移事务。
                    cursor.execute("ROLLBACK TO SAVEPOINT wms_location_inventory_rebuild")
                    cursor.execute("RELEASE SAVEPOINT wms_location_inventory_rebuild")
                logging.getLogger(__name__).warning(
                    'location_inventory 唯一约束重建失败，旧约束保留: %s', _rebuild_err
                )

        # material_image 表补建：移动端物料档案多图功能依赖此表，
        # 旧版本数据库可能没有这张表，导致上传/搜索 500。
        try:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS material_image (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    material_id INTEGER NOT NULL,
                    image VARCHAR(200) NOT NULL,
                    sort_order INTEGER DEFAULT 0,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (material_id) REFERENCES material(id)
                )
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_material_image_material ON material_image(material_id)")
        except Exception:
            pass  # 表可能已存在或创建失败，跳过

        # Generic inbound-to-outbound push trace. One row represents one
        # source line allocation and remains as audit evidence after release.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS document_push_line (
                id INTEGER PRIMARY KEY,
                source_document_type VARCHAR(30) NOT NULL,
                source_document_id INTEGER NOT NULL,
                source_document_no VARCHAR(50) NOT NULL,
                source_item_id INTEGER NOT NULL,
                target_document_type VARCHAR(30) NOT NULL,
                target_document_id INTEGER NOT NULL,
                target_document_no VARCHAR(50) NOT NULL,
                target_item_id INTEGER,
                pushed_quantity FLOAT NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'active',
                request_id VARCHAR(100) NOT NULL,
                created_by INTEGER NOT NULL,
                created_at DATETIME,
                released_at DATETIME,
                release_reason VARCHAR(200),
                UNIQUE(created_by, source_document_type, source_document_id, request_id, source_item_id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_push_source_item_status ON document_push_line(source_document_type, source_document_id, source_item_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_push_target_status ON document_push_line(target_document_type, target_document_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_push_request ON document_push_line(created_by, source_document_type, source_document_id, request_id)")

        cursor.execute("PRAGMA table_info(after_sale_out_order)")
        _after_sale_cols = [row[1] for row in cursor.fetchall()]
        if _after_sale_cols:
            for _column, _definition in (
                ('customer_id', 'INTEGER'),
                ('warehouse', 'VARCHAR(100)'),
            ):
                if _column not in _after_sale_cols:
                    cursor.execute(f"ALTER TABLE after_sale_out_order ADD COLUMN {_column} {_definition}")
                    modified = True
        cursor.execute("PRAGMA table_info(after_sale_out_order_item)")
        _after_sale_item_cols = [row[1] for row in cursor.fetchall()]
        if _after_sale_item_cols:
            for _column, _definition in (
                ('contract_id', 'INTEGER'),
                ('contract_no', 'VARCHAR(50)'),
                ('project_name', 'VARCHAR(200)'),
                ('replacement_box_no', 'VARCHAR(100)'),
            ):
                if _column not in _after_sale_item_cols:
                    cursor.execute(f"ALTER TABLE after_sale_out_order_item ADD COLUMN {_column} {_definition}")
                    modified = True

        # M-03：warehouse.is_default 默认仓标识迁移
        cursor.execute("PRAGMA table_info(warehouse)")
        _warehouse_cols = [row[1] for row in cursor.fetchall()]
        if _warehouse_cols and 'is_default' not in _warehouse_cols:
            cursor.execute("ALTER TABLE warehouse ADD COLUMN is_default BOOLEAN DEFAULT 0 NOT NULL")
            modified = True

        # M-04：employee.code + department_id 迁移
        cursor.execute("PRAGMA table_info(employee)")
        _employee_cols = [row[1] for row in cursor.fetchall()]
        if _employee_cols:
            if 'code' not in _employee_cols:
                cursor.execute("ALTER TABLE employee ADD COLUMN code VARCHAR(64)")
                modified = True
            if 'department_id' not in _employee_cols:
                cursor.execute("ALTER TABLE employee ADD COLUMN department_id INTEGER")
                modified = True
            # 已存在员工自动补 code（EMP + 6 位补零），避免唯一约束在后续写入时碰撞
            if 'code' in [row[1] for row in cursor.execute("PRAGMA table_info(employee)").fetchall()]:
                cursor.execute("SELECT id FROM employee WHERE code IS NULL OR code = '' ORDER BY id")
                for (emp_id,) in cursor.fetchall():
                    candidate = f'EMP{emp_id:06d}'
                    cursor.execute("UPDATE employee SET code = ? WHERE id = ? AND (code IS NULL OR code = '')", (candidate, emp_id))
                    if cursor.rowcount:
                        modified = True

        # BUG-2026-08-02-012: transfer_order / inventory_check / adjustment_order
        # 三个模型原本无 warehouse 字段，违反 AGENTS.md 仓库必填规则。
        # 迁移策略：
        #   - transfer_order.from_location / to_location 历史存的是仓库名，
        #     回填到 from_warehouse / to_warehouse；from_location / to_location
        #     保留原值，后续作为库位字段使用（开启库位管理时由前端覆盖）。
        #   - inventory_check / adjustment_order 仅单仓时为存量数据回填默认仓库名
        #     （取 warehouse 表 is_default=True 的第一条；无默认仓库时留 NULL，
        #     路由层必填校验会阻止后续无仓库单据保存）。
        if _table_exists('transfer_order'):
            cursor.execute("PRAGMA table_info(transfer_order)")
            tf_cols = [row[1] for row in cursor.fetchall()]
            if tf_cols:
                if 'from_warehouse' not in tf_cols:
                    cursor.execute("ALTER TABLE transfer_order ADD COLUMN from_warehouse VARCHAR(100)")
                    # 从 from_location 回填仓库名（历史 from_location 存的就是仓库名）
                    cursor.execute("UPDATE transfer_order SET from_warehouse = from_location WHERE from_warehouse IS NULL AND from_location IS NOT NULL AND from_location != ''")
                    modified = True
                if 'to_warehouse' not in tf_cols:
                    cursor.execute("ALTER TABLE transfer_order ADD COLUMN to_warehouse VARCHAR(100)")
                    cursor.execute("UPDATE transfer_order SET to_warehouse = to_location WHERE to_warehouse IS NULL AND to_location IS NOT NULL AND to_location != ''")
                    modified = True

        if _table_exists('inventory_check'):
            cursor.execute("PRAGMA table_info(inventory_check)")
            ic_cols = [row[1] for row in cursor.fetchall()]
            if ic_cols and 'warehouse' not in ic_cols:
                cursor.execute("ALTER TABLE inventory_check ADD COLUMN warehouse VARCHAR(100)")
                # 仅单仓时为存量数据回填默认仓库名
                try:
                    cursor.execute("SELECT name FROM warehouse WHERE is_default = 1 AND status = 'active' AND (SELECT COUNT(*) FROM warehouse) = 1")
                    row = cursor.fetchone()
                    if row:
                        cursor.execute("UPDATE inventory_check SET warehouse = ? WHERE warehouse IS NULL OR warehouse = ''", (row[0],))
                except Exception:
                    pass
                modified = True

        if _table_exists('adjustment_order'):
            cursor.execute("PRAGMA table_info(adjustment_order)")
            adj_cols = [row[1] for row in cursor.fetchall()]
            if adj_cols and 'warehouse' not in adj_cols:
                cursor.execute("ALTER TABLE adjustment_order ADD COLUMN warehouse VARCHAR(100)")
                # 仅单仓时为存量数据回填默认仓库名
                try:
                    cursor.execute("SELECT name FROM warehouse WHERE is_default = 1 AND status = 'active' AND (SELECT COUNT(*) FROM warehouse) = 1")
                    row = cursor.fetchone()
                    if row:
                        cursor.execute("UPDATE adjustment_order SET warehouse = ? WHERE warehouse IS NULL OR warehouse = ''", (row[0],))
                except Exception:
                    pass
                modified = True

        # BUG-2026-08-11-021：扫码盘点单补仓库列，仅单仓时为存量数据回填默认仓库名
        if _table_exists('inventory_check_scan'):
            cursor.execute("PRAGMA table_info(inventory_check_scan)")
            ics_cols = [row[1] for row in cursor.fetchall()]
            if ics_cols and 'warehouse' not in ics_cols:
                cursor.execute("ALTER TABLE inventory_check_scan ADD COLUMN warehouse VARCHAR(100)")
                # 仅单仓时为存量数据回填默认仓库名
                try:
                    cursor.execute("SELECT name FROM warehouse WHERE is_default = 1 AND status = 'active' AND (SELECT COUNT(*) FROM warehouse) = 1")
                    row = cursor.fetchone()
                    if row:
                        cursor.execute("UPDATE inventory_check_scan SET warehouse = ? WHERE warehouse IS NULL OR warehouse = ''", (row[0],))
                except Exception:
                    pass
                modified = True

        # INV-BATCH-001-A：盘点批次化补列——批次冻结时点、行级盘点归属、
        # 扫码盘点单挂钩批次。全部为可空列，存量数据无需回填（NULL =
        # 未冻结/未归属/未挂批次，语义与旧行为一致）。
        if _table_exists('inventory_check'):
            cursor.execute("PRAGMA table_info(inventory_check)")
            ic_cols = [row[1] for row in cursor.fetchall()]
            if ic_cols and 'frozen_at' not in ic_cols:
                cursor.execute("ALTER TABLE inventory_check ADD COLUMN frozen_at DATETIME")
                modified = True
        if _table_exists('inventory_check_item'):
            cursor.execute("PRAGMA table_info(inventory_check_item)")
            ici_cols = [row[1] for row in cursor.fetchall()]
            if ici_cols and 'counted_by' not in ici_cols:
                cursor.execute("ALTER TABLE inventory_check_item ADD COLUMN counted_by INTEGER")
                modified = True
            if ici_cols and 'counted_at' not in ici_cols:
                cursor.execute("ALTER TABLE inventory_check_item ADD COLUMN counted_at DATETIME")
                modified = True
        if _table_exists('inventory_check_scan'):
            cursor.execute("PRAGMA table_info(inventory_check_scan)")
            ics_cols = [row[1] for row in cursor.fetchall()]
            if ics_cols and 'check_id' not in ics_cols:
                cursor.execute("ALTER TABLE inventory_check_scan ADD COLUMN check_id INTEGER")
                modified = True

        # 盘点区域（area）：同物料分多处（区/货架）时按物料+区域分行盘点。
        # 可空，默认空串=未分区单行，存量与不填区域的盘点行为完全不变。
        if _table_exists('inventory_check_item'):
            cursor.execute("PRAGMA table_info(inventory_check_item)")
            _ici_cols = [row[1] for row in cursor.fetchall()]
            if _ici_cols and 'area' not in _ici_cols:
                cursor.execute("ALTER TABLE inventory_check_item ADD COLUMN area VARCHAR(100) DEFAULT ''")
                modified = True
        if _table_exists('inventory_check_scan_item'):
            cursor.execute("PRAGMA table_info(inventory_check_scan_item)")
            _icsi_cols = [row[1] for row in cursor.fetchall()]
            if _icsi_cols and 'area' not in _icsi_cols:
                cursor.execute("ALTER TABLE inventory_check_scan_item ADD COLUMN area VARCHAR(100) DEFAULT ''")
                modified = True
            if _icsi_cols and 'batch_item_id' not in _icsi_cols:
                cursor.execute('ALTER TABLE inventory_check_scan_item ADD COLUMN batch_item_id INTEGER REFERENCES inventory_check_item(id) ON DELETE SET NULL')
                modified = True
            if _icsi_cols and 'created_batch_item' not in _icsi_cols:
                cursor.execute('ALTER TABLE inventory_check_scan_item ADD COLUMN created_batch_item BOOLEAN')
                modified = True

        # BUG-2026-08-05-008：工单领料单补仓库列，仅单仓时为存量数据回填默认仓库名
        if _table_exists('production_requisition'):
            cursor.execute("PRAGMA table_info(production_requisition)")
            pr_cols = [row[1] for row in cursor.fetchall()]
            if pr_cols and 'warehouse' not in pr_cols:
                cursor.execute("ALTER TABLE production_requisition ADD COLUMN warehouse VARCHAR(100)")
                try:
                    cursor.execute("SELECT name FROM warehouse WHERE is_default = 1 AND status = 'active' AND (SELECT COUNT(*) FROM warehouse) = 1")
                    row = cursor.fetchone()
                    if row:
                        cursor.execute("UPDATE production_requisition SET warehouse = ? WHERE warehouse IS NULL OR warehouse = ''", (row[0],))
                except Exception:
                    pass
                modified = True
            # 领料人字段（表头）
            if 'picker' not in pr_cols:
                cursor.execute("ALTER TABLE production_requisition ADD COLUMN picker VARCHAR(50)")
                modified = True
            # P1-BUGFIX: 工单领料单补 location 列（AGENTS.md 规则二，开启库位管理时必填）
            if 'location' not in pr_cols:
                cursor.execute(
                    "ALTER TABLE production_requisition ADD COLUMN location VARCHAR(100) DEFAULT ''"
                )
                modified = True

        # PRINT-ROUTING-F01-P1：既有打印任务补齐定向工作站、打印机和路由规则字段。
        if _table_exists('print_job'):
            cursor.execute("PRAGMA table_info(print_job)")
            _print_job_cols = [row[1] for row in cursor.fetchall()]
            if 'workstation_id' not in _print_job_cols:
                cursor.execute("ALTER TABLE print_job ADD COLUMN workstation_id INTEGER")
                modified = True
            if 'printer_id' not in _print_job_cols:
                cursor.execute("ALTER TABLE print_job ADD COLUMN printer_id INTEGER")
                modified = True
            if 'route_rule_id' not in _print_job_cols:
                cursor.execute("ALTER TABLE print_job ADD COLUMN route_rule_id INTEGER")
                modified = True
            if 'source_event' not in _print_job_cols:
                cursor.execute("ALTER TABLE print_job ADD COLUMN source_event VARCHAR(30) DEFAULT 'manual'")
                modified = True
            # BUG-2026-08-19-010：僵尸回收判定字段（认领时间）
            if 'printing_started_at' not in _print_job_cols:
                cursor.execute("ALTER TABLE print_job ADD COLUMN printing_started_at DATETIME")
                modified = True
            if 'lease_token' not in _print_job_cols:
                cursor.execute("ALTER TABLE print_job ADD COLUMN lease_token VARCHAR(128)")
                modified = True
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_print_job_workstation_status ON print_job(workstation_id, status)")

        # PRINT-ROUTING-F01-P3：工作站补令牌与心跳字段（Windows 打印代理鉴权与在线判定）。
        if _table_exists('print_workstation'):
            cursor.execute("PRAGMA table_info(print_workstation)")
            _print_ws_cols = [row[1] for row in cursor.fetchall()]
            if 'auth_token' not in _print_ws_cols:
                cursor.execute("ALTER TABLE print_workstation ADD COLUMN auth_token VARCHAR(128)")
                modified = True
            if 'last_heartbeat' not in _print_ws_cols:
                cursor.execute("ALTER TABLE print_workstation ADD COLUMN last_heartbeat DATETIME")
                modified = True
            cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_print_workstation_auth_token ON print_workstation(auth_token)")

        # api_token.last_used_at：记录 token 最近使用时间，用于滑动过期与清理长期未使用 Token
        if _table_exists('api_token'):
            cursor.execute("PRAGMA table_info(api_token)")
            _api_token_cols = [row[1] for row in cursor.fetchall()]
            if 'last_used_at' not in _api_token_cols:
                cursor.execute("ALTER TABLE api_token ADD COLUMN last_used_at DATETIME")
                modified = True

        # BUG-2026-08-27-004 治本 B1：库存流水补仓库外键列。SQLite ALTER 无法带外键
        # 约束（与 workstation_id 等列同法，仅加 INTEGER 列）；F3.1 起全走
        # auto_migrate_database()（Alembic 已废弃，机制唯一）。历史行 warehouse_id 由
        # backfill_stock_txn_warehouse_id() 启动幂等回填，此处只补列+索引。
        if _table_exists('stock_transaction'):
            cursor.execute("PRAGMA table_info(stock_transaction)")
            _stock_txn_cols = [row[1] for row in cursor.fetchall()]
            if 'warehouse_id' not in _stock_txn_cols:
                cursor.execute("ALTER TABLE stock_transaction ADD COLUMN warehouse_id INTEGER")
                modified = True
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_stock_txn_warehouse_id ON stock_transaction(warehouse_id)"
            )

        if modified or schema_checkpoint.persist_additions():
            conn.commit()
    except Exception as e:
        # 迁移失败必须记录日志，避免管理员无法感知迁移异常导致后续运行时才暴露问题
        try:
            logging.getLogger(__name__).error(f'auto_migrate_database 迁移失败: {e}', exc_info=True)
        except Exception:
            pass
        # Explicitly rollback any partial transaction before closing.
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        # 连接关闭必须放在 finally，避免中途异常导致 sqlite3 连接泄漏（WAL 锁、备份失败）
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
